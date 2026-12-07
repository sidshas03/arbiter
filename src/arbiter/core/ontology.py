"""Entity resolution over a small, explicit ontology.

The failure this prevents is the false contradiction: two claims that look like
they disagree but are actually about different (or differently scoped) entities
-- "customer data" vs "employee data" both called "personal information". If a
term resolves to more than one non-equivalent concept we do NOT guess; we report
ambiguous scope and let a human disambiguate, because comparing unrelated
entities manufactures conflicts that don't exist.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Concept:
    canonical: str
    aliases: set[str] = field(default_factory=set)


class Ontology:
    def __init__(self):
        self._concepts: dict[str, Concept] = {}

    def add_concept(self, canonical: str, aliases: list[str] | None = None) -> None:
        self._concepts[canonical] = Concept(canonical, set(aliases or []) | {canonical})

    @property
    def concepts(self) -> dict[str, Concept]:
        """Read-only view for display/introspection (e.g. the web demo)."""
        return dict(self._concepts)

    def resolve(self, term: str) -> tuple[str | None, list[str]]:
        """Return (canonical, candidates).

        canonical is set only when exactly one concept claims the term; otherwise
        candidates lists every concept that does (len 0 = unknown term, kept as
        its own entity; len > 1 = ambiguous).
        """
        term = term.lower()
        matches = [c.canonical for c in self._concepts.values()
                   if term == c.canonical.lower() or term in {a.lower() for a in c.aliases}]
        if len(matches) == 1:
            return matches[0], matches
        if not matches:
            return term, []  # unknown terms are treated as literal, distinct entities
        return None, sorted(matches)

    def same_entity(self, a: str, b: str) -> bool:
        ca, _ = self.resolve(a)
        cb, _ = self.resolve(b)
        return ca is not None and ca == cb
