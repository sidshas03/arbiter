"""The knowledge base: claims + authority graph + ontology, with bitemporal reads.

A correction does not mutate history. It closes the transaction-time window of
the superseded claim and inserts a new version, so the store can still answer
"what did we believe on date X" (transaction time) about "what was true on date
Y" (valid time). That bitemporal separation is the difference between an audit
trail and a lie.
"""
from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import date

from .authority import AuthorityGraph
from .ir import Claim
from .ontology import Ontology


class KnowledgeBase:
    def __init__(self, authority: AuthorityGraph | None = None, ontology: Ontology | None = None):
        self.claims: dict[str, Claim] = {}
        self.authority = authority or AuthorityGraph()
        self.ontology = ontology or Ontology()

    def add(self, claim: Claim) -> None:
        if claim.claim_id in self.claims:
            raise ValueError(f"duplicate claim id {claim.claim_id}")
        self.claims[claim.claim_id] = claim
        self.authority.add_authority(claim.authority)

    def add_all(self, claims: list[Claim]) -> None:
        for c in claims:
            self.add(c)

    def correct(self, old_id: str, new_claim: Claim, as_of_tx: date) -> None:
        """Retroactive/forward correction: close the old claim's transaction time
        at as_of_tx and insert the new version. Valid time can point into the
        past (a retroactive fix) while transaction time starts now."""
        old = self.claims[old_id]
        self.claims[old_id] = replace(old, temporal=replace(old.temporal, tx_to=as_of_tx))
        self.add(new_claim)

    def in_force(self, entity: str, attribute: str, as_of_valid: date, as_of_tx: date) -> list[Claim]:
        canonical, candidates = self.ontology.resolve(entity)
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
