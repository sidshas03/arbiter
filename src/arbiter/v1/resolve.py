"""Turn a set of claims on one attribute into an answer, a conflict, or a refusal.

The decision tree, in priority order:

  no claims                      -> NO_DATA
  claims exist, none current     -> PENDING_ONLY (future) or NO_DATA (all stale)
  one current value              -> RESOLVED (agreement)
  several current values, but a
    single highest-authority one  -> RESOLVED (authority breaks the tie; dissent
                                     is surfaced, not silently dropped)
  several current values tied at
    the top authority tier        -> CONFLICT (refuse to pick; surface both)

That last branch is the reason this module exists. Naive retrieval answers it
with whichever doc ranked first.
"""
from __future__ import annotations

from .claims import extract
from .models import (
    CONFLICT, CURRENT, NO_DATA, PENDING, PENDING_ONLY, RESOLVED, SUPERSEDED,
    AttributeResolution, Doc, Position, ValueCluster,
)

_LIFECYCLE_RANK = {CURRENT: 0, PENDING: 1, SUPERSEDED: 2}


def resolve_attribute(attribute: str, docs: list[Doc],
                      lifecycle_map: dict[str, str]) -> AttributeResolution:
    doc_by_id = {d.doc_id: d for d in docs}
    clusters: dict[tuple, ValueCluster] = {}
    claims_per_doc: dict[str, set[tuple]] = {}

    for d in docs:
        for c in extract(d, attribute):
            claims_per_doc.setdefault(d.doc_id, set()).add(c.value_key)
            cl = clusters.get(c.value_key)
            if cl is None:
                cl = ValueCluster(c.value_key, c.display)
                clusters[c.value_key] = cl
            cl.positions.append(Position(
                doc_id=d.doc_id, title=d.title, source_type=d.source_type,
                authority=d.authority, effective_date=d.effective_date,
                display=c.display, lifecycle=lifecycle_map[d.doc_id],
                evidence=c.evidence, span=c.span, confidence=c.confidence,
            ))

    flags: list[str] = []
    for doc_id, keys in claims_per_doc.items():
        if len(keys) > 1:
            # one doc asserting two different values for the same attribute is an
            # internal contradiction worth flagging on its own.
            flags.append(f"internal_inconsistency:{doc_id}")

    if not clusters:
        return AttributeResolution(attribute, NO_DATA, None, None,
                                   "no document in the topic asserts this attribute", [], flags)

    for cl in clusters.values():
        cl.positions.sort(key=lambda p: (_LIFECYCLE_RANK.get(p.lifecycle, 9),
                                         -p.authority, _neg_date(p)))

    current_clusters = [cl for cl in clusters.values() if cl.has_current]

    if not current_clusters:
        pending_exists = any(p.lifecycle == PENDING for cl in clusters.values() for p in cl.positions)
        ordered = _order(list(clusters.values()), answer_key=None)
        if pending_exists:
            return AttributeResolution(
                attribute, PENDING_ONLY, None, None,
                "no value is in effect yet; the only matching documents take effect "
                "in the future", ordered, flags)
        return AttributeResolution(
            attribute, NO_DATA, None, None,
            "every matching document has been superseded and no current source was "
            "found in the topic", ordered, flags)

    if len(current_clusters) == 1:
        winner = current_clusters[0]
        conf = _agreement_confidence(winner)
        stale_diff = [cl for cl in clusters.values()
                      if cl is not winner and cl.value_key != winner.value_key]
        reasoning = "all current documents agree"
        if stale_diff:
            reasoning += "; earlier differing values were superseded"
        return AttributeResolution(attribute, RESOLVED, winner.display, conf,
                                   reasoning, _order(list(clusters.values()), winner.value_key), flags)

    # several current values -> try authority
    def current_authority(cl: ValueCluster) -> int:
        return max((p.authority for p in cl.positions if p.lifecycle == CURRENT), default=0)

    top_auth = max(current_authority(cl) for cl in current_clusters)
    top = [cl for cl in current_clusters if current_authority(cl) == top_auth]

    if len(top) == 1:
        winner = top[0]
        conf = round(_agreement_confidence(winner) * 0.7, 2)  # relying on tiering, not consensus
        flags = flags + ["authority_resolved"]
        reasoning = (f"current documents disagree, but the highest-authority source "
                     f"(tier {top_auth}) is internally consistent; lower-authority dissent "
                     f"is surfaced as context, not treated as blocking")
        return AttributeResolution(attribute, RESOLVED, winner.display, conf,
                                   reasoning, _order(list(clusters.values()), winner.value_key), flags)

    ids = ", ".join(sorted(p.doc_id for cl in top for p in cl.positions if p.lifecycle == CURRENT))
    flags = flags + ["unresolved_conflict"]
    reasoning = (f"unresolved conflict: {len(top)} current documents of comparable authority "
                 f"(tier {top_auth}: {ids}) assert different values and none supersedes the "
                 f"others; refusing to pick")
    return AttributeResolution(attribute, CONFLICT, None, None, reasoning,
                               _order(list(clusters.values()), answer_key=None), flags)


def _neg_date(p: Position):
    return (-p.effective_date.toordinal(),)


def _agreement_confidence(cluster: ValueCluster) -> float:
    # the answer is only as trustworthy as its weakest supporting extraction,
    # nudged up slightly when several independent current docs corroborate it
    current = [p for p in cluster.positions if p.lifecycle == CURRENT]
    base = min((p.confidence for p in current), default=0.5)
    corroboration = min(0.1, 0.03 * (len(current) - 1))
    return round(min(1.0, base + corroboration), 2)


def _order(clusters: list[ValueCluster], answer_key) -> list[ValueCluster]:
    def rank(cl: ValueCluster):
        is_answer = 0 if cl.value_key == answer_key else 1
        return (is_answer, 0 if cl.has_current else 1, -cl.max_authority)
    return sorted(clusters, key=rank)
