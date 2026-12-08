"""PostgreSQL storage backend -- the multi-writer path.

SQLite (``ClaimJournal``) is the default and is single-writer: in-process
locking serialises writes and it cannot coordinate across processes. When a
deployment needs several writer processes (horizontal scale, rolling restarts
with overlap), point ``ARBITER_DATABASE_URL`` at Postgres and this backend takes
over as the system of record. It implements the same ``StorageBackend`` contract
as ``ClaimJournal`` -- ``on_add`` / ``on_correct`` / ``seed`` / ``hydrate`` /
``is_empty`` / ``close`` -- so nothing upstream changes.

The append-only, bitemporal model is identical: ``on_correct`` closes the old
row's transaction window and inserts the new version in one transaction.
Postgres' own MVCC and row locking make that safe across concurrent writers,
which is the entire reason to choose it over SQLite here.

Dependencies and verification: this needs ``psycopg`` (the ``[postgres]`` extra)
and a reachable Postgres. Its behaviour is covered by ``tests/test_postgres.py``,
which runs only when ``ARBITER_TEST_DATABASE_URL`` points at a disposable
database and is skipped otherwise.
"""
from __future__ import annotations

import threading
from datetime import date

from .errors import StorageError
from .ir import BiTemporal, Claim
from .persistence import (
    _CLAIM_COLS,
    _dump_conds,
    _dump_value,
    _load_conds,
    _load_value,
    _now,
)
from .store import KnowledgeBase

try:  # psycopg is an optional extra; import errors become a clear StorageError
    import psycopg
    from psycopg.rows import dict_row
except ImportError as exc:  # pragma: no cover - exercised only without the extra
    raise StorageError(
        "the Postgres backend needs the 'postgres' extra: pip install '.[postgres]'"
    ) from exc

from .authority import AuthorityGraph  # noqa: E402  (after the optional import guard)
from .ontology import Ontology  # noqa: E402

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS claims (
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
CREATE TABLE IF NOT EXISTS authorities (name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS overrides (
    higher     TEXT NOT NULL,
    lower      TEXT NOT NULL,
    scope_json TEXT NOT NULL,
    PRIMARY KEY (higher, lower)
);
CREATE TABLE IF NOT EXISTS concepts (canonical TEXT PRIMARY KEY, aliases_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tx_log (
    seq      BIGSERIAL PRIMARY KEY,
    ts       TEXT NOT NULL,
    kind     TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    detail   TEXT NOT NULL
);
"""

_INSERT_CLAIM = (
    f"INSERT INTO claims ({_CLAIM_COLS}) VALUES ("
    + ", ".join(["%s"] * 15)
    + ") ON CONFLICT (claim_id) DO NOTHING"
)


def _claim_params(c: Claim) -> tuple:
    return (
        c.claim_id, c.entity, c.attribute, c.op.value, _dump_value(c.value), c.authority,
        c.temporal.valid_from.isoformat(), c.temporal.valid_to.isoformat(),
        c.temporal.tx_from.isoformat(), c.temporal.tx_to.isoformat(),
        _dump_conds(c.conditions), _dump_conds(c.exceptions),
        c.source, c.evidence, c.raw,
    )


def _row_to_claim(row: dict) -> Claim:
    from .ir import Op
    _op = {o.value: o for o in Op}
    return Claim(
        claim_id=row["claim_id"], entity=row["entity"], attribute=row["attribute"],
        op=_op[row["op"]], value=_load_value(row["value_json"]), authority=row["authority"],
        temporal=BiTemporal(
            date.fromisoformat(row["valid_from"]), date.fromisoformat(row["valid_to"]),
            date.fromisoformat(row["tx_from"]), date.fromisoformat(row["tx_to"])),
        conditions=_load_conds(row["conditions_json"]),
        exceptions=_load_conds(row["exceptions_json"]),
        source=row["source"], evidence=row["evidence"], raw=row["raw"],
    )


class PostgresJournal:
    """Append-only durable backing for a KnowledgeBase, on PostgreSQL."""

    SCHEMA_VERSION = 1

    def __init__(self, dsn: str):
        self.dsn = dsn
        self._lock = threading.Lock()
        try:
            self._conn = psycopg.connect(dsn, autocommit=False, row_factory=dict_row)
        except psycopg.Error as exc:
            raise StorageError(f"cannot connect to Postgres: {exc}") from exc
        self._ensure_schema()

    # -- schema -----------------------------------------------------------
    def _ensure_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(_SCHEMA)
            row = self._conn.execute(
                "SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO meta(key, value) VALUES ('schema_version', %s)",
                    (str(self.SCHEMA_VERSION),))
            elif int(row["value"]) != self.SCHEMA_VERSION:
                from .errors import SchemaVersionError
                raise SchemaVersionError(
                    f"database is schema v{row['value']}; this build reads "
                    f"v{self.SCHEMA_VERSION}")

    # -- write-through hooks ---------------------------------------------
    def on_add(self, claim: Claim) -> None:
        with self._lock, self._conn:
            self._conn.execute(_INSERT_CLAIM, _claim_params(claim))
            self._log("add", claim.claim_id, "")

    def on_correct(self, old_id: str, tx_to: date, new_claim: Claim) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE claims SET tx_to = %s WHERE claim_id = %s",
                               (tx_to.isoformat(), old_id))
            self._conn.execute(_INSERT_CLAIM, _claim_params(new_claim))
            self._log("correct", new_claim.claim_id, f"supersedes {old_id}")

    def _log(self, kind: str, claim_id: str, detail: str) -> None:
        self._conn.execute(
            "INSERT INTO tx_log(ts, kind, claim_id, detail) VALUES (%s, %s, %s, %s)",
            (_now(), kind, claim_id, detail))

    # -- seeding and hydration -------------------------------------------
    def is_empty(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM claims").fetchone()
        return row is None or int(row["n"]) == 0

    def seed(self, kb: KnowledgeBase) -> None:
        import json
        with self._lock, self._conn:
            for name in kb.authority.nodes():
                self._conn.execute(
                    "INSERT INTO authorities(name) VALUES (%s) ON CONFLICT DO NOTHING", (name,))
            for higher, lower, scope in kb.authority.overrides():
                self._conn.execute(
                    "INSERT INTO overrides(higher, lower, scope_json) VALUES (%s, %s, %s) "
                    "ON CONFLICT (higher, lower) DO UPDATE SET scope_json = EXCLUDED.scope_json",
                    (higher, lower, json.dumps({k: sorted(v) for k, v in scope.items()})))
            for concept in kb.ontology.concepts.values():
                self._conn.execute(
                    "INSERT INTO concepts(canonical, aliases_json) VALUES (%s, %s) "
                    "ON CONFLICT (canonical) DO UPDATE SET aliases_json = EXCLUDED.aliases_json",
                    (concept.canonical, json.dumps(sorted(concept.aliases))))
            for claim in kb.claims.values():
                self._conn.execute(_INSERT_CLAIM, _claim_params(claim))
            self._log("seed", "", f"{len(kb.claims)} claims")

    def hydrate(self) -> KnowledgeBase:
        import json
        with self._lock:
            auth = AuthorityGraph()
            for row in self._conn.execute("SELECT name FROM authorities").fetchall():
                auth.add_authority(row["name"])
            for row in self._conn.execute(
                    "SELECT higher, lower, scope_json FROM overrides").fetchall():
                scope = {k: set(v) for k, v in json.loads(row["scope_json"]).items()}
                auth.add_override(row["higher"], row["lower"], scope)
            onto = Ontology()
            for row in self._conn.execute(
                    "SELECT canonical, aliases_json FROM concepts").fetchall():
                onto.add_concept(row["canonical"], json.loads(row["aliases_json"]))
            kb = KnowledgeBase(auth, onto)
            for row in self._conn.execute(f"SELECT {_CLAIM_COLS} FROM claims").fetchall():
                claim = _row_to_claim(row)
                kb.claims[claim.claim_id] = claim
                auth.add_authority(claim.authority)
        auth.validate_acyclic()
        kb.bind(self)
        return kb

    def close(self) -> None:
        with self._lock:
            self._conn.close()
