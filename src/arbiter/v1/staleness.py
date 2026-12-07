"""Decide each doc's lifecycle state against an as-of date.

Staleness is not "older date." It is "something explicitly replaced this." The
distinction matters: an old policy that was never superseded is still binding,
and a brand-new Slack message doesn't supersede anything. We also separate out
PENDING docs (effective in the future) because answering today from a doc that
takes effect next quarter is a classic, quiet error.
"""
from __future__ import annotations

from datetime import date

from .models import CURRENT, PENDING, SUPERSEDED, Doc


def superseded_ids(docs: list[Doc]) -> set[str]:
    """Doc ids that some other doc declares it replaces.

    Chains need no special handling: in A <- B <- C, both A and B are named as
    supersede targets, so both are here and only C is absent. We still walk the
    graph to detect a cycle (A replaces B, B replaces A), which is a corpus bug
    that would otherwise leave every doc in the cycle 'current' and produce a
    nonsense conflict -- so we fail loud instead.
    """
    edges = {d.doc_id: set(d.supersedes) for d in docs}
    _assert_acyclic(edges)
    out: set[str] = set()
    for targets in edges.values():
        out.update(targets)
    return out


def _assert_acyclic(edges: dict[str, set[str]]) -> None:
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in edges}

    def visit(node: str, trail: list[str]) -> None:
        color[node] = GRAY
        for nxt in edges.get(node, ()):
            if nxt not in color:
                continue  # dangling links are caught earlier in corpus loading
            if color[nxt] == GRAY:
                cycle = " -> ".join(trail + [node, nxt])
                raise ValueError(f"supersession cycle: {cycle}")
            if color[nxt] == WHITE:
                visit(nxt, trail + [node])
        color[node] = BLACK

    for n in edges:
        if color[n] == WHITE:
            visit(n, [])


def lifecycle(doc: Doc, as_of: date, stale: set[str]) -> str:
    if doc.effective_date > as_of:
        return PENDING
    if doc.doc_id in stale:
        return SUPERSEDED
    return CURRENT
