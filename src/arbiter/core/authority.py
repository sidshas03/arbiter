"""Context-dependent, defeasible authority.

Not a numeric ranking. Authority is a directed graph where an edge a -> b means
"a overrides b", and each edge may carry a scope (e.g. only within jurisdiction
EU, or only for subject=security). Precedence is therefore a function of the
query context, which is what lets a regional compliance policy outrank a global
operational policy inside its jurisdiction but nowhere else.

Resolution is intentionally partial: two authorities can be incomparable, or
mutually overriding (a cycle). Both cases are reported as "cannot order" rather
than forced into a total order -- forcing an order is how you silently pick a
side in a genuine standoff.
"""
from __future__ import annotations

import networkx as nx

from .errors import IntegrityError


class AuthorityGraph:
    def __init__(self):
        self._g = nx.DiGraph()

    def add_authority(self, name: str) -> None:
        self._g.add_node(name)

    def nodes(self) -> list[str]:
        """All authority names known to the graph, including isolated ones."""
        return list(self._g.nodes)

    def add_override(self, higher: str, lower: str, scope: dict[str, set[str]] | None = None) -> None:
        """higher overrides lower, optionally only when scope matches the context."""
        self._g.add_edge(higher, lower, scope=scope or {})

    def overrides(self) -> list[tuple[str, str, dict[str, set[str]]]]:
        """All override edges as (higher, lower, scope), for display/introspection."""
        return [(u, v, data.get("scope", {})) for u, v, data in self._g.edges(data=True)]

    def _active(self, context: dict[str, str]) -> nx.DiGraph:
        def scope_ok(scope: dict[str, set[str]]) -> bool:
            return all(context.get(k) in allowed for k, allowed in scope.items())
        active = nx.DiGraph()
        active.add_nodes_from(self._g.nodes)
        for u, v, data in self._g.edges(data=True):
            if scope_ok(data["scope"]):
                active.add_edge(u, v)
        return active

    def dominates(self, a: str, b: str, context: dict[str, str]) -> bool:
        """True iff a overrides b in this context and b does not override a."""
        if a == b:
            return False
        g = self._active(context)
        if a not in g or b not in g:
            return False
        a_over_b = nx.has_path(g, a, b)
        b_over_a = nx.has_path(g, b, a)
        return a_over_b and not b_over_a

    def comparable(self, a: str, b: str, context: dict[str, str]) -> bool:
        if a == b:
            return True
        return self.dominates(a, b, context) or self.dominates(b, a, context)

    def validate_acyclic(self) -> None:
        # a context-free cycle (ignoring scope) is almost always an authoring bug;
        # surface it loudly at load time rather than at a query.
        try:
            cycle = nx.find_cycle(self._g)
        except nx.NetworkXNoCycle:
            return
        raise IntegrityError(f"authority override cycle: {cycle}")
