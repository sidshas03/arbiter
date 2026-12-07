"""Proof-carrying decisions.

A decision ships with the exact knowledge state it was computed from: the ids
and evidence hashes of every applicable claim, what was excluded and why, the
conflict/defeasance structure, and a snapshot hash binding it all together. The
verifier recomputes the decision from the current store and confirms it still
reproduces against that snapshot -- so a historical decision can be re-checked,
and tampering or drift in the underlying evidence is detectable rather than
silent.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date

from .decide import Decision, decide
from .store import KnowledgeBase

# Bumped whenever the proof wire format changes, so an old proof file is
# rejected with a clear message instead of mis-parsed.
FORMAT_VERSION = 1


@dataclass
class Proof:
    entity: str
    attribute: str
    context: dict[str, str]
    as_of_valid: date
    as_of_tx: date
    outcome: str
    answer: str | None
    snapshot_hash: str
    applicable: dict[str, str]              # claim_id -> evidence_hash
    binding: list[str]
    conflicting: list[str]
    defeated: dict[str, str]
    excluded: dict[str, str]
    reasoning: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["as_of_valid"] = self.as_of_valid.isoformat()
        d["as_of_tx"] = self.as_of_tx.isoformat()
        d["_format"] = FORMAT_VERSION
        return d

    @classmethod
    def from_dict(cls, raw: dict) -> "Proof":
        fmt = raw.get("_format")
        if fmt != FORMAT_VERSION:
            raise ValueError(f"unsupported proof format {fmt!r}; expected {FORMAT_VERSION}")
        fields = {k: v for k, v in raw.items() if k != "_format"}
        fields["as_of_valid"] = date.fromisoformat(fields["as_of_valid"])
        fields["as_of_tx"] = date.fromisoformat(fields["as_of_tx"])
        return cls(**fields)


def build(kb: KnowledgeBase, d: Decision) -> Proof:
    applicable = {cid: kb.claims[cid].evidence_hash for cid in d.applicable_ids if cid in kb.claims}
    return Proof(
        entity=d.entity, attribute=d.attribute, context=dict(d.context),
        as_of_valid=d.as_of_valid, as_of_tx=d.as_of_tx,
        outcome=d.outcome.value, answer=d.answer, snapshot_hash=d.snapshot_hash,
        applicable=applicable, binding=list(d.binding_ids),
        conflicting=list(d.conflicting_ids), defeated=dict(d.defeated),
        excluded=dict(d.excluded), reasoning=d.reasoning,
    )


def verify(kb: KnowledgeBase, proof: Proof) -> tuple[bool, str]:
    """Re-derive the decision and confirm it reproduces the proof."""
    d = decide(kb, proof.entity, proof.attribute, proof.context,
               proof.as_of_valid, proof.as_of_tx)

    if d.snapshot_hash != proof.snapshot_hash:
        return False, (f"snapshot changed: evidence used by this decision is no longer the "
                       f"in-force set ({proof.snapshot_hash} -> {d.snapshot_hash})")
    if d.outcome.value != proof.outcome:
        return False, f"outcome changed: {proof.outcome} -> {d.outcome.value}"
    if d.answer != proof.answer:
        return False, f"answer changed: {proof.answer!r} -> {d.answer!r}"
    now = {cid: kb.claims[cid].evidence_hash for cid in d.applicable_ids if cid in kb.claims}
    if now != proof.applicable:
        return False, "applicable-claim evidence hashes diverged from the proof"
    return True, "verified: decision reproduces against the recorded snapshot"
