"""Orchestrate a query into per-attribute resolutions.

The non-obvious step is which documents the resolver sees. It is NOT the top-k
relevance results. Top-k is tuned for relevance, and a contradicting document
can rank below k or use different words than the query. If you only resolve over
top-k you will confidently answer from one doc while a current, contradicting doc
sits at rank k+3 -- the exact failure this project targets.

So: use relevance retrieval to report "what matched," but resolve over the
*topical* set (generous recall, bounded to the query topic). The claim extractor
then prunes that set to docs that actually assert the attribute. This makes
conflict detection recall-complete within the topic without dragging in
unrelated features' claims.
"""
from __future__ import annotations

from datetime import date

from .claims import attributes_for_query
from .models import Doc, QueryResult
from .resolve import resolve_attribute
from .retrieval import Retriever
from .staleness import lifecycle, superseded_ids


def answer_query(query: str, docs: list[Doc], as_of: date,
                 retriever: Retriever | None = None) -> QueryResult:
    retriever = retriever or Retriever(docs)
    stale = superseded_ids(docs)
    lifecycle_map = {d.doc_id: lifecycle(d, as_of, stale) for d in docs}

    relevant = retriever.relevant(query)
    topical = retriever.topical(query)

    result = QueryResult(
        query=query, as_of=as_of,
        routed_attributes=attributes_for_query(query),
        topical_doc_ids=[d.doc_id for d in relevant],
    )
    for attr in result.routed_attributes:
        result.resolutions.append(resolve_attribute(attr, topical, lifecycle_map))
    return result
