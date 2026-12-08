"""Turn in-force, applicable claims into a typed outcome -- or an honest refusal.

Outcomes are a taxonomy, not a confidence number, because the reasons we can't
answer are genuinely different and route differently:

  VERIFIED             consistent, unconditional, answer pinned/bounded
  CONDITIONALLY_VALID  consistent but depends on the query context
  CONTRADICTION        same-authority claims are logically unsatisfiable
  UNRESOLVED_AUTHORITY incompatible claims whose authorities can't be ordered
  INSUFFICIENT_EVIDENCE no applicable claim for this entity/attribute
  AMBIGUOUS_SCOPE      the entity term resolves to multiple concepts
  INDETERMINATE        the solver ran out of time budget before deciding

Abstention (the last five) is a first-class result. A confidently wrong answer
is the one failure this system exists to avoid.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum

from . import constraints
from .ir import Claim
from .store import KnowledgeBase

_DIM_LABEL = {"duration": "days", "rate": "req/s", "money": "", "count": ""}


class Outcome(Enum):
    VERIFIED = "verified"
    CONDITIONALLY_VALID = "conditionally_valid"
    CONTRADICTION = "contradiction"
    UNRESOLVED_AUTHORITY = "unresolved_authority"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    AMBIGUOUS_SCOPE = "ambiguous_scope"
    INDETERMINATE = "indeterminate"


@dataclass
class Decision:
    entity: str
    attribute: str
    context: dict[str, str]
    as_of_valid: date
    as_of_tx: date
    outcome: Outcome
    answer: str | None = None
    reasoning: str = ""
    applicable_ids: list[str] = field(default_factory=list)
    binding_ids: list[str] = field(default_factory=list)
    conflicting_ids: list[str] = field(default_factory=list)
    defeated: dict[str, str] = field(default_factory=dict)      # claim_id -> dominating claim_id
    excluded: dict[str, str] = field(default_factory=dict)      # claim_id -> reason
    candidates: list[str] = field(default_factory=list)         # for ambiguous scope
    snapshot_hash: str = ""
    result: constraints.ConsistencyResult | None = None       # region used for the answer

    @property
    def abstained(self) -> bool:
        return self.outcome in (Outcome.CONTRADICTION, Outcome.UNRESOLVED_AUTHORITY,
                                Outcome.INSUFFICIENT_EVIDENCE, Outcome.AMBIGUOUS_SCOPE)


def _fmt_numeric(res: constraints.ConsistencyResult) -> str:
    label = _DIM_LABEL.get(res.dimension, "")

    def g(x: float) -> str:
        # Prefer whole years when the bound is an exact year multiple — NARA GRS
        # is authored in years; showing "1095 days" hides that.
        if res.dimension == "duration" and float(x).is_integer() and int(x) >= 365 and int(x) % 365 == 0:
            y = int(x) // 365
            return f"{y} year" if y == 1 else f"{y} years"
        n = int(x) if float(x).is_integer() else round(x, 4)
        return f"{n} {label}".strip()

    if res.lower is not None and res.upper is not None and res.lower == res.upper:
        return f"= {g(res.lower)}"
    parts = []
    if res.upper is not None:
        parts.append(f"{'<' if res.upper_strict else '<='} {g(res.upper)}")
    if res.lower is not None:
        parts.append(f"{'>' if res.lower_strict else '>='} {g(res.lower)}")
    return " and ".join(parts) if parts else "unconstrained"


def _answer_of(res: constraints.ConsistencyResult) -> str:
    if res.dimension == "category":
        return res.pinned_symbol if res.pinned_symbol else "undetermined (multiple admissible)"
    return _fmt_numeric(res)


def _exclusion_reason(claim: Claim, context: dict[str, str]) -> str:
    for exc in claim.exceptions:
        if exc.holds(context):
            return f"exception: {exc}"
    unmet = [str(c) for c in claim.conditions if not c.holds(context)]
    return f"condition not met: {', '.join(unmet)}" if unmet else "not applicable"


def decide(kb: KnowledgeBase, entity: str, attribute: str,
           context: dict[str, str] | None = None,
           as_of_valid: date | None = None, as_of_tx: date | None = None,
           timeout_ms: int = 0) -> Decision:
    context = context or {}
    as_of_valid = as_of_valid or date.today()
    as_of_tx = as_of_tx or date.today()

    canonical, candidates = kb.ontology.resolve(entity)
    if canonical is None:
        return Decision(entity, attribute, context, as_of_valid, as_of_tx,
                        Outcome.AMBIGUOUS_SCOPE, candidates=candidates,
                        reasoning=f"'{entity}' resolves to multiple concepts {candidates}; "
                                  f"refusing to compare possibly-different entities")

    in_force = kb.in_force(entity, attribute, as_of_valid, as_of_tx)
    snapshot = KnowledgeBase.snapshot_hash(in_force)

    applicable, excluded = [], {}
    for c in in_force:
        if c.applies_in(context):
            applicable.append(c)
        else:
            excluded[c.claim_id] = _exclusion_reason(c, context)

    base = Decision(canonical, attribute, context, as_of_valid, as_of_tx,
                    Outcome.INSUFFICIENT_EVIDENCE, snapshot_hash=snapshot,
                    excluded=excluded)
    if not applicable:
        base.reasoning = "no claim is both in force and applicable in this context"
        return base

    base.applicable_ids = [c.claim_id for c in applicable]
    result = constraints.check(applicable, timeout_ms)

    if result.indeterminate:
        base.outcome = Outcome.INDETERMINATE
        base.reasoning = ("the consistency solver did not finish within its time budget; "
                          f"{result.reason} -- retry with a narrower scope or a larger budget")
        return base

    if result.consistent:
        conditional = any(c.is_conditional for c in applicable)
        base.outcome = Outcome.CONDITIONALLY_VALID if conditional else Outcome.VERIFIED
        base.answer = _answer_of(result)
        base.binding_ids = result.binding
        base.result = result
        base.reasoning = ("applicable claims are logically consistent; "
                          + ("answer holds under the stated context conditions"
                             if conditional else "answer holds unconditionally"))
        return base

    # inconsistent: try to break it with authority
    return _resolve_conflict(kb, base, applicable, result, context, timeout_ms)


def _resolve_conflict(kb: KnowledgeBase, base: Decision, applicable: list[Claim],
                      result: constraints.ConsistencyResult, context: dict[str, str],
                      timeout_ms: int = 0) -> Decision:
    base.conflicting_ids = result.conflicting

    # drop any claim strictly dominated by another applicable claim's authority
    defeated: dict[str, str] = {}
    survivors: list[Claim] = []
    for c in applicable:
        dominator = next((d for d in applicable
                          if d.claim_id != c.claim_id
                          and kb.authority.dominates(d.authority, c.authority, context)), None)
        if dominator is not None:
            defeated[c.claim_id] = dominator.claim_id
        else:
            survivors.append(c)

    if defeated:
        survivor_result = constraints.check(survivors, timeout_ms)
        if survivor_result.indeterminate:
            base.outcome = Outcome.INDETERMINATE
            base.defeated = defeated
            base.reasoning = ("after defeating lower-authority claims the solver did not finish "
                              f"within its budget; {survivor_result.reason}")
            return base
        if survivor_result.consistent:
            conditional = any(c.is_conditional for c in survivors)
            base.outcome = Outcome.CONDITIONALLY_VALID if conditional else Outcome.VERIFIED
            base.answer = _answer_of(survivor_result)
            base.binding_ids = survivor_result.binding
            base.result = survivor_result
            base.defeated = defeated
            base.reasoning = ("claims conflicted; higher-authority sources defeated the "
                              f"lower-authority ones ({', '.join(sorted(defeated))}); "
                              "the surviving set is consistent")
            return base
        result = survivor_result  # narrow the conflict to the undefeatable core

    base.conflicting_ids = result.conflicting
    base.defeated = defeated
    conflict_authorities = {c.authority for c in applicable if c.claim_id in result.conflicting}

    if len(conflict_authorities) <= 1:
        base.outcome = Outcome.CONTRADICTION
        base.reasoning = (f"claims {result.conflicting} are logically unsatisfiable under the "
                          f"same authority; no value can satisfy them -- refusing to pick")
    else:
        base.outcome = Outcome.UNRESOLVED_AUTHORITY
        base.reasoning = (f"claims {result.conflicting} are incompatible and their authorities "
                          f"{sorted(conflict_authorities)} cannot be ordered in this context -- "
                          f"escalate; not auto-resolved")
    return base
