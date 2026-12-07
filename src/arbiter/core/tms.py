"""Incremental truth maintenance.

Decisions depend on the claims that were in force and applicable when they were
made. When a claim changes we must invalidate exactly the decisions that used
it -- not recompute the world. For a corpus of any size, "recompute everything
on every edit" is the lazy answer that stops scaling; tracking the dependency
edges and invalidating the affected subset is the one that doesn't.
"""
from __future__ import annotations

from collections import defaultdict

from .decide import Decision


class TruthMaintenance:
    def __init__(self):
        self._claim_to_decisions: dict[str, set[str]] = defaultdict(set)
        self._decision_claims: dict[str, set[str]] = {}
        self._valid: dict[str, bool] = {}

    def register(self, decision_id: str, decision: Decision) -> None:
        # a decision depends on what it used AND on what it excluded: adding back
        # an excluded claim, or changing it, can flip the outcome too.
        deps = set(decision.applicable_ids) | set(decision.excluded.keys())
        self._decision_claims[decision_id] = deps
        for cid in deps:
            self._claim_to_decisions[cid].add(decision_id)
        self._valid[decision_id] = True

    def invalidate_for(self, changed_claim_ids: list[str]) -> set[str]:
        affected: set[str] = set()
        for cid in changed_claim_ids:
            affected |= self._claim_to_decisions.get(cid, set())
        for did in affected:
            self._valid[did] = False
        return affected

    def is_valid(self, decision_id: str) -> bool:
        return self._valid.get(decision_id, False)

    def stale(self) -> set[str]:
        return {d for d, ok in self._valid.items() if not ok}
