"""What-if analysis over an isolated hypothetical knowledge state.

Clone the store, apply hypothetical edits (add / remove / replace a claim),
re-run the same questions, and diff the outcomes. This answers "if the max
retention dropped to 15 days, what breaks?" by reporting the questions that
newly become contradictions and the answers that change -- without touching the
real knowledge base.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .decide import Outcome, decide
from .ir import Claim
from .store import KnowledgeBase


@dataclass
class Edit:
    kind: str                 # "add" | "remove" | "replace"
    claim_id: str | None = None
    claim: Claim | None = None


@dataclass
class QuerySpec:
    entity: str
    attribute: str
    context: dict[str, str] = field(default_factory=dict)
    as_of_valid: date | None = None
    as_of_tx: date | None = None


@dataclass
class Diff:
    query: str
    base_outcome: str
    base_answer: str | None
    hypo_outcome: str
    hypo_answer: str | None

    @property
    def changed(self) -> bool:
        return (self.base_outcome, self.base_answer) != (self.hypo_outcome, self.hypo_answer)


def _clone(kb: KnowledgeBase) -> KnowledgeBase:
    # authority graph and ontology are treated as fixed under a policy what-if;
    # only claims are perturbed. Shallow-copy the claim dict so edits don't leak.
    clone = KnowledgeBase(authority=kb.authority, ontology=kb.ontology)
    clone.claims = dict(kb.claims)
    return clone


def simulate(kb: KnowledgeBase, edits: list[Edit], queries: list[QuerySpec]):
    hypo = _clone(kb)
    for e in edits:
        if e.kind == "remove":
            assert e.claim_id is not None
            hypo.claims.pop(e.claim_id, None)
        elif e.kind == "add":
            assert e.claim is not None
            hypo.claims[e.claim.claim_id] = e.claim
        elif e.kind == "replace":
            assert e.claim_id is not None and e.claim is not None
            hypo.claims.pop(e.claim_id, None)
            hypo.claims[e.claim.claim_id] = e.claim
        else:
            raise ValueError(f"unknown edit kind {e.kind!r}")

    diffs: list[Diff] = []
    for q in queries:
        b = decide(kb, q.entity, q.attribute, q.context, q.as_of_valid, q.as_of_tx)
        h = decide(hypo, q.entity, q.attribute, q.context, q.as_of_valid, q.as_of_tx)
        diffs.append(Diff(f"{q.attribute} of {q.entity}", b.outcome.value, b.answer,
                          h.outcome.value, h.answer))

    newly_broken = [d for d in diffs
                    if d.hypo_outcome in (Outcome.CONTRADICTION.value, Outcome.UNRESOLVED_AUTHORITY.value)
                    and d.base_outcome not in (Outcome.CONTRADICTION.value, Outcome.UNRESOLVED_AUTHORITY.value)]
    return diffs, newly_broken
