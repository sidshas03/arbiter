"""Facade: build a knowledge base from DSL and answer questions over it.

Also hosts continuous-compliance checking, which flips Arbiter from a passive
Q&A engine into an active verifier: given a required state (what the policies
logically demand) and an observed state (what a system is actually configured to
do), it reports whether the implementation satisfies the requirement and, if
not, emits a structured incident.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import metrics
from .authority import AuthorityGraph
from .config import Config
from .decide import Decision, Outcome, decide
from .dsl import Program, parse
from .grs_import import load_grs_csv
from .ir import Quantity
from .ontology import Ontology
from .proof import Proof
from .proof import build as build_proof
from .store import KnowledgeBase


def build_kb(program: Program) -> KnowledgeBase:
    auth = AuthorityGraph()
    onto = Ontology()
    for canonical, aliases in program.concepts:
        onto.add_concept(canonical, aliases)
    for higher, lower, scope in program.overrides:
        auth.add_authority(higher)
        auth.add_authority(lower)
        auth.add_override(higher, lower, scope)
    for c in program.claims:
        auth.add_authority(c.authority)
    auth.validate_acyclic()
    kb = KnowledgeBase(auth, onto)
    kb.add_all(program.claims)
    return kb


def load(path: str | Path) -> KnowledgeBase:
    path = Path(path)
    # NARA machine-implementable GRS CSV is a real public dataset; .arb is the
    # hand-authored DSL used for unit fixtures.
    if path.suffix.lower() == ".csv":
        return build_kb(load_grs_csv(path))
    return build_kb(parse(path.read_text()))


@dataclass
class ComplianceIncident:
    entity: str
    attribute: str
    severity: str
    required: str | None
    observed: str
    reason: str


class Engine:
    def __init__(self, kb: KnowledgeBase, config: Config | None = None):
        self.kb = kb
        self.config = config or Config()

    def ask(self, entity: str, attribute: str, context: dict[str, str] | None = None,
            as_of_valid: date | None = None, as_of_tx: date | None = None) -> Decision:
        with metrics.DECISION_SECONDS.time():
            d = decide(self.kb, entity, attribute, context, as_of_valid, as_of_tx,
                       timeout_ms=self.config.solver_timeout_ms)
        metrics.DECISIONS.inc(outcome=d.outcome.value)
        return d

    def prove(self, *args, **kwargs) -> tuple[Decision, Proof]:
        d = self.ask(*args, **kwargs)
        return d, build_proof(self.kb, d)

    def check_compliance(self, entity: str, attribute: str, observed: Quantity,
                         context: dict[str, str] | None = None,
                         as_of_valid: date | None = None,
                         as_of_tx: date | None = None) -> ComplianceIncident | None:
        d = self.ask(entity, attribute, context, as_of_valid, as_of_tx)
        if d.outcome not in (Outcome.VERIFIED, Outcome.CONDITIONALLY_VALID):
            return ComplianceIncident(
                entity, attribute, "blocked", d.answer, str(observed),
                f"cannot establish a required state ({d.outcome.value}); "
                f"compliance is indeterminate until that is resolved")
        res = d.result
        if res is None or res.dimension == "category":
            return None  # categorical compliance not modeled here
        ok = True
        if res.upper is not None:
            ok &= observed.base < res.upper if res.upper_strict else observed.base <= res.upper
        if res.lower is not None:
            ok &= observed.base > res.lower if res.lower_strict else observed.base >= res.lower
        if ok:
            return None
        return ComplianceIncident(
            entity, attribute, "high", d.answer, str(observed),
            f"observed value {observed} violates the required state '{d.answer}' "
            f"(binding claims: {', '.join(d.binding_ids)})")
