"""Durable, append-only storage for the knowledge base, backed by SQLite.

The design mirrors the in-memory model rather than fighting it. The knowledge
base is already append-only -- a correction never deletes, it closes a
transaction-time window and inserts a new version -- so the journal is literally
that: every claim version is one row, `on_add` inserts, and `on_correct` closes
the old row's tx window and inserts the new one in a single transaction. The
in-memory dict in `store` is a read cache rebuilt from these rows on startup;
SQLite is the system of record.

Why SQLite and not a dict-to-JSON dump: the bitemporal history is the asset
here, and it must survive a crash mid-write and be queryable without loading the
whole thing. WAL mode gives durable commits and lets reads proceed alongside the
single serialized writer -- which matches the store's own concurrency model
(one process, serialized writers). Cross-process writers are deliberately out of
scope; see docs/DESIGN.md.

A schema_version row guards the format: an older/newer database fails loudly
with SchemaVersionError instead of mis-reading a renamed column.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from . import metrics
from .authority import AuthorityGraph
from .errors import SchemaVersionError, StorageError
from .ir import BiTemporal, Categorical, Claim, Condition, Op, Quantity
from .ontology import Ontology
from .store import KnowledgeBase

_OP = {o.value: o for o in Op}

_SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE claims (
    claim_id        TEXT PRIMARY KEY,
    entity          TEXT NOT NULL,
    attribute       TEXT NOT NULL,
    op              TEXT NOT NULL,
    value_json      TEXT NOT NULL,
    authority       TEXT NOT NULL,
    valid_from      TEXT NOT NULL,
    valid_to        TEXT NOT NULL,
    tx_from         TEXT NOT NULL,
    tx_to           TEXT NOT NULL,
    conditions_json TEXT NOT NULL,
    exceptions_json TEXT NOT NULL,
    source          TEXT NOT NULL,
    evidence        TEXT NOT NULL,
    raw             TEXT NOT NULL
);
CREATE INDEX idx_claims_lookup ON claims(attribute, entity);

CREATE TABLE authorities (name TEXT PRIMARY KEY);

CREATE TABLE overrides (
    higher     TEXT NOT NULL,
    lower      TEXT NOT NULL,
    scope_json TEXT NOT NULL,
    PRIMARY KEY (higher, lower)
);

CREATE TABLE concepts (
    canonical    TEXT PRIMARY KEY,
    aliases_json TEXT NOT NULL
);

CREATE TABLE tx_log (
    seq      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts       TEXT NOT NULL,
    kind     TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    detail   TEXT NOT NULL
);
"""

_CLAIM_COLS = (
    "claim_id, entity, attribute, op, value_json, authority, valid_from, valid_to, "
    "tx_from, tx_to, conditions_json, exceptions_json, source, evidence, raw"
)


def _dump_value(v: object) -> str:
    if isinstance(v, Quantity):
        return json.dumps({"kind": "quantity", "magnitude": v.magnitude, "unit": v.unit,
                           "dimension": v.dimension, "base": v.base})
    if isinstance(v, Categorical):
        return json.dumps({"kind": "categorical", "symbol": v.symbol, "dimension": v.dimension})
    raise StorageError(f"cannot serialize claim value of type {type(v).__name__}")


def _load_value(s: str) -> object:
    d = json.loads(s)
    if d["kind"] == "quantity":
        return Quantity(d["magnitude"], d["unit"], d["dimension"], d["base"])
    if d["kind"] == "categorical":
        return Categorical(d["symbol"], d["dimension"])
    raise StorageError(f"unknown stored value kind {d.get('kind')!r}")


def _dump_conds(conds: tuple[Condition, ...]) -> str:
    return json.dumps([{"key": c.key, "op": c.op.value, "values": list(c.values)} for c in conds])


def _load_conds(s: str) -> tuple[Condition, ...]:
    return tuple(Condition(d["key"], _OP[d["op"]], tuple(d["values"])) for d in json.loads(s))


def _row_to_claim(row: sqlite3.Row) -> Claim:
    return Claim(
        claim_id=row["claim_id"], entity=row["entity"], attribute=row["attribute"],
        op=_OP[row["op"]], value=_load_value(row["value_json"]), authority=row["authority"],
        temporal=BiTemporal(
            date.fromisoformat(row["valid_from"]), date.fromisoformat(row["valid_to"]),
            date.fromisoformat(row["tx_from"]), date.fromisoformat(row["tx_to"])),
        conditions=_load_conds(row["conditions_json"]),
        exceptions=_load_conds(row["exceptions_json"]),
        source=row["source"], evidence=row["evidence"], raw=row["raw"],
    )


def _now() -> str:
    return datetime.now(UTC).isoformat()


@runtime_checkable
class StorageBackend(Protocol):
    """What a durable backend must provide to back a KnowledgeBase.

    ClaimJournal (SQLite, below) is the reference implementation and the
    default. PostgresJournal in arbiter.core.pg implements the same contract
    for multi-process / multi-writer deployments. open_kb depends only on
    this surface, so adding a backend never touches the engine or the API.
    """

    SCHEMA_VERSION: int

    def is_empty(self) -> bool: ...
    def seed(self, kb: KnowledgeBase) -> None: ...
    def hydrate(self) -> KnowledgeBase: ...
    def on_add(self, claim: Claim) -> None: ...
    def on_correct(self, old_id: str, tx_to: date, new_claim: Claim) -> None: ...
    def close(self) -> None: ...


class ClaimJournal:
    """Append-only durable backing for a KnowledgeBase."""

    SCHEMA_VERSION = 1

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._ensure_schema()

    # -- schema -----------------------------------------------------------
    def _ensure_schema(self) -> None:
        exists = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
        if exists is None:
            with self._lock, self._conn:
                self._conn.executescript(_SCHEMA)
                self._conn.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?)",
                                   (str(self.SCHEMA_VERSION),))
        else:
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key='schema_version'").fetchone()
            found = int(row["value"]) if row else None
            if found != self.SCHEMA_VERSION:
                raise SchemaVersionError(
                    f"{self.path} is schema v{found}; this build reads v{self.SCHEMA_VERSION}")

    # -- write-through hooks (called by KnowledgeBase under its lock) ------
    def on_add(self, claim: Claim) -> None:
        with self._lock, self._conn:
            self._insert_claim(claim)
            self._log("add", claim.claim_id, "")
        metrics.JOURNAL_WRITES.inc(kind="add")

    def on_correct(self, old_id: str, tx_to: date, new_claim: Claim) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE claims SET tx_to=? WHERE claim_id=?",
                               (tx_to.isoformat(), old_id))
            self._insert_claim(new_claim)
            self._log("correct", new_claim.claim_id, f"supersedes {old_id}")
        metrics.JOURNAL_WRITES.inc(kind="correct")

    def _insert_claim(self, c: Claim) -> None:
        placeholders = ", ".join(["?"] * 15)
        self._conn.execute(
            f"INSERT INTO claims ({_CLAIM_COLS}) VALUES ({placeholders})",
            (c.claim_id, c.entity, c.attribute, c.op.value, _dump_value(c.value), c.authority,
             c.temporal.valid_from.isoformat(), c.temporal.valid_to.isoformat(),
             c.temporal.tx_from.isoformat(), c.temporal.tx_to.isoformat(),
             _dump_conds(c.conditions), _dump_conds(c.exceptions),
             c.source, c.evidence, c.raw))

    def _log(self, kind: str, claim_id: str, detail: str) -> None:
        self._conn.execute("INSERT INTO tx_log(ts, kind, claim_id, detail) VALUES (?, ?, ?, ?)",
                           (_now(), kind, claim_id, detail))

    # -- seeding and hydration --------------------------------------------
    def is_empty(self) -> bool:
        with self._lock:
            n = self._conn.execute("SELECT COUNT(*) AS n FROM claims").fetchone()["n"]
        return int(n) == 0

    def seed(self, kb: KnowledgeBase) -> None:
        """Persist a whole in-memory KB into a fresh journal (one transaction)."""
        with self._lock, self._conn:
            for name in kb.authority.nodes():
                self._conn.execute("INSERT OR IGNORE INTO authorities(name) VALUES (?)", (name,))
            for higher, lower, scope in kb.authority.overrides():
                self._conn.execute(
                    "INSERT OR REPLACE INTO overrides(higher, lower, scope_json) VALUES (?, ?, ?)",
                    (higher, lower, json.dumps({k: sorted(v) for k, v in scope.items()})))
            for concept in kb.ontology.concepts.values():
                self._conn.execute(
                    "INSERT OR REPLACE INTO concepts(canonical, aliases_json) VALUES (?, ?)",
                    (concept.canonical, json.dumps(sorted(concept.aliases))))
            for claim in kb.claims.values():
                self._insert_claim(claim)
            self._log("seed", "", f"{len(kb.claims)} claims")
        metrics.JOURNAL_WRITES.inc(kind="seed")

    def hydrate(self) -> KnowledgeBase:
        """Rebuild a KnowledgeBase from the journal and bind it for write-through."""
        with self._lock:
            auth = AuthorityGraph()
            for row in self._conn.execute("SELECT name FROM authorities"):
                auth.add_authority(row["name"])
            for row in self._conn.execute("SELECT higher, lower, scope_json FROM overrides"):
                scope = {k: set(v) for k, v in json.loads(row["scope_json"]).items()}
                auth.add_override(row["higher"], row["lower"], scope)
            onto = Ontology()
            for row in self._conn.execute("SELECT canonical, aliases_json FROM concepts"):
                onto.add_concept(row["canonical"], json.loads(row["aliases_json"]))
            kb = KnowledgeBase(auth, onto)
            for row in self._conn.execute(f"SELECT {_CLAIM_COLS} FROM claims"):
                claim = _row_to_claim(row)
                kb.claims[claim.claim_id] = claim
                auth.add_authority(claim.authority)
        auth.validate_acyclic()
        kb.bind(self)
        return kb

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def open_kb(config, source_path: str | Path) -> KnowledgeBase:
    """Return a KnowledgeBase wired to durable storage according to `config`.

    - No db_path: an in-memory KB built from `source_path` (DSL or GRS CSV).
    - db_path to an empty/new file: build from source, seed the journal, and
      bind so later corrections persist.
    - db_path to a populated journal: hydrate from it and ignore the source,
      because the journal is the system of record once it exists.
    """
    from .engine import load  # local import avoids an engine<->persistence cycle

    journal: StorageBackend
    if config.database_url:
        from .pg import PostgresJournal  # optional dependency, imported lazily
        journal = PostgresJournal(config.database_url)
    elif config.db_path is not None:
        journal = ClaimJournal(config.db_path)
    else:
        return load(source_path)

    if journal.is_empty():
        kb = load(source_path)
        journal.seed(kb)
        kb.bind(journal)
        return kb
    return journal.hydrate()
