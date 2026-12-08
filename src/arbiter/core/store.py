"""The knowledge base: claims + authority graph + ontology, with bitemporal reads.

A correction does not mutate history. It closes the transaction-time window of
the superseded claim and inserts a new version, so the store can still answer
"what did we believe on date X" (transaction time) about "what was true on date
Y" (valid time). That bitemporal separation is the difference between an audit
trail and a lie.

Durability and concurrency are layered on without changing that model:

- A KnowledgeBase may be bound to a journal (see `persistence`). When bound,
  `add` and `correct` write through to it synchronously, so the append-only
  history survives a restart. Unbound, it is pure in-memory -- the right default
  for tests and the read-only demo.
- Mutations and reads are guarded by a reentrant lock. The in-memory dict is a
  hot read cache over an append-only log; the lock serializes writers and gives
  readers a consistent view. This is single-process (multi-thread) safety.
  Multiple writer processes would need to coordinate through the journal's own
  database locking, which is out of scope and called out in the design note.
"""
from __future__ import annotations

import hashlib
import threading
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING

from .authority import AuthorityGraph
from .errors import IntegrityError
from .ir import Claim
from .ontology import Ontology

if TYPE_CHECKING:
    from .persistence import StorageBackend


class KnowledgeBase:
    def __init__(self, authority: AuthorityGraph | None = None, ontology: Ontology | None = None):
        self.claims: dict[str, Claim] = {}
        self.authority = authority or AuthorityGraph()
        self.ontology = ontology or Ontology()
        self._lock = threading.RLock()
        self._journal: StorageBackend | None = None

    def bind(self, journal: StorageBackend) -> None:
        """Attach a durable journal; subsequent add/correct write through to it.

        Binding does not replay existing rows -- hydrate a fresh KB from a
        journal with `ClaimJournal.hydrate()` instead, which binds for you.
        """
        self._journal = journal

    def add(self, claim: Claim) -> None:
        with self._lock:
            if claim.claim_id in self.claims:
                raise IntegrityError(f"duplicate claim id {claim.claim_id}")
            self.claims[claim.claim_id] = claim
            self.authority.add_authority(claim.authority)
            if self._journal is not None:
                self._journal.on_add(claim)

    def add_all(self, claims: list[Claim]) -> None:
        for c in claims:
            self.add(c)

    def correct(self, old_id: str, new_claim: Claim, as_of_tx: date) -> None:
        """Retroactive/forward correction: close the old claim's transaction time
        at as_of_tx and insert the new version. Valid time can point into the
        past (a retroactive fix) while transaction time starts now.

        The close-and-insert is one journaled event, so a reader never sees a
        state where the old version is closed but the new one has not landed.
        """
        with self._lock:
            old = self.claims[old_id]
            if new_claim.claim_id in self.claims:
                raise IntegrityError(f"duplicate claim id {new_claim.claim_id}")
            self.claims[old_id] = replace(old, temporal=replace(old.temporal, tx_to=as_of_tx))
            self.claims[new_claim.claim_id] = new_claim
            self.authority.add_authority(new_claim.authority)
            if self._journal is not None:
                self._journal.on_correct(old_id, as_of_tx, new_claim)

    def in_force(self, entity: str, attribute: str, as_of_valid: date, as_of_tx: date) -> list[Claim]:
        with self._lock:
            canonical, _ = self.ontology.resolve(entity)
            target = canonical if canonical is not None else entity
            out = []
            for c in self.claims.values():
                if c.attribute != attribute:
                    continue
                c_entity, _ = self.ontology.resolve(c.entity)
                if (c_entity or c.entity) != target:
                    continue
                if c.temporal.in_force(as_of_valid, as_of_tx):
                    out.append(c)
            return sorted(out, key=lambda c: c.claim_id)

    @staticmethod
    def snapshot_hash(claims: list[Claim]) -> str:
        # order-independent fingerprint of the exact claim versions used, so a
        # proof is bound to the knowledge state that produced it.
        h = hashlib.sha256()
        for cid, ehash in sorted((c.claim_id, c.evidence_hash) for c in claims):
            h.update(f"{cid}:{ehash};".encode())
        return h.hexdigest()[:16]
