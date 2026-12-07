from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Optional

# Authority tiers. This is the lever that separates "stale" from "genuinely
# contested." Two current docs that disagree are only a *blocking* conflict when
# they sit at the same tier; a Slack thread never overrides a policy, and the
# newest doc does not automatically win. Tiers are explicit and small on purpose
# -- an org can argue about the numbers, but the ordering is the real decision.
AUTHORITY = {
    "policy": 4,
    "standard": 4,
    "runbook": 3,
    "postmortem": 2,
    "slack_export": 1,
}

# Document lifecycle states, decided per-query against an as-of date.
CURRENT = "current"
SUPERSEDED = "superseded"
PENDING = "pending"  # effective_date is in the future relative to as_of

# Attribute resolution outcomes.
RESOLVED = "resolved"
CONFLICT = "conflict"
PENDING_ONLY = "pending_only"
NO_DATA = "no_data"


@dataclass(frozen=True)
class Doc:
    doc_id: str
    title: str
    source_type: str
    effective_date: date
    version: int
    body: str
    # A doc may replace more than one predecessor (two policies merged into one).
    supersedes: tuple[str, ...] = ()

    @property
    def authority(self) -> int:
        # Unknown source types rank below everything known. Better to under-trust
        # an unrecognized source than to let it silently outrank a policy.
        return AUTHORITY.get(self.source_type, 0)


@dataclass(frozen=True)
class Claim:
    """One asserted value for one attribute, with provenance.

    value_key is the hashable normalized form used for equality (e.g. durations
    collapse to days, so '90 days' and '3 months' share a key). span/evidence
    exist so every surfaced position is traceable back to the exact text -- a
    screening/compliance reader needs the quote, not just the number.
    """
    doc_id: str
    attribute: str
    value_key: tuple
    display: str
    unit: Optional[str]
    span: tuple[int, int]
    evidence: str
    confidence: float


@dataclass
class Position:
    doc_id: str
    title: str
    source_type: str
    authority: int
    effective_date: date
    display: str
    lifecycle: str           # current | superseded | pending
    evidence: str
    span: tuple[int, int]
    confidence: float        # extraction confidence of the claim behind this position


@dataclass
class ValueCluster:
    """All docs asserting the same normalized value for an attribute."""
    value_key: tuple
    display: str
    positions: list[Position] = field(default_factory=list)

    @property
    def max_authority(self) -> int:
        return max((p.authority for p in self.positions), default=0)

    @property
    def has_current(self) -> bool:
        return any(p.lifecycle == CURRENT for p in self.positions)


@dataclass
class AttributeResolution:
    attribute: str
    status: str                      # RESOLVED | CONFLICT | PENDING_ONLY | NO_DATA
    answer: Optional[str]            # None when we refuse to pick
    answer_confidence: Optional[float]
    reasoning: str
    clusters: list[ValueCluster] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


@dataclass
class QueryResult:
    query: str
    as_of: date
    routed_attributes: list[str]
    topical_doc_ids: list[str]
    resolutions: list[AttributeResolution] = field(default_factory=list)
