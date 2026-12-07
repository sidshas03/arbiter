from datetime import date
from importlib.resources import files
from pathlib import Path

import pytest
from arbiter.corpus import load_docs
from arbiter.engine import answer_query
from arbiter.models import (
    CONFLICT,
    CURRENT,
    NO_DATA,
    PENDING,
    PENDING_ONLY,
    RESOLVED,
    SUPERSEDED,
    Doc,
)
from arbiter.resolve import resolve_attribute
from arbiter.retrieval import Retriever
from arbiter.staleness import lifecycle, superseded_ids

DOCS_PATH = Path(str(files("arbiter").joinpath("data/docs.json")))


@pytest.fixture(scope="module")
def docs():
    return load_docs(DOCS_PATH)


def _res(result, attr):
    return next(r for r in result.resolutions if r.attribute == attr)


# --- the three headline scenarios ------------------------------------------

def test_superseded_chain_resolves_to_latest(docs):
    r = _res(answer_query("api rate limit per tenant", docs, as_of=date(2024, 8, 1)), "rate_limit")
    assert r.status == RESOLVED
    assert r.answer == "200 req/second"
    superseded = {p.doc_id for c in r.clusters for p in c.positions if p.lifecycle == SUPERSEDED}
    assert {"D001", "D005"} <= superseded


def test_genuine_same_tier_conflict_is_withheld(docs):
    r = _res(answer_query("pii retention window after account closure", docs,
                          as_of=date(2024, 8, 1)), "retention_window")
    assert r.status == CONFLICT
    assert r.answer is None
    assert "unresolved_conflict" in r.flags
    current_vals = {c.display for c in r.clusters
                    if any(p.lifecycle == CURRENT for p in c.positions)}
    assert current_vals == {"30 days", "90 days"}


def test_clean_query_answers_plainly(docs):
    r = _res(answer_query("refund approval threshold", docs, as_of=date(2024, 8, 1)),
             "approval_threshold")
    assert r.status == RESOLVED
    assert r.answer == "> $10,000"
    # the $5,000 petty-cash figure must not appear -- it has no approval context
    all_docs = {p.doc_id for c in r.clusters for p in c.positions}
    assert "F219" not in all_docs


# --- the design claim: conflicts hide beyond top-k --------------------------

def test_contradiction_beyond_topk_is_still_caught(docs):
    # A naive top-1 retrieve surfaces D100 (30 days) and would answer confidently.
    retriever = Retriever(docs)
    top1 = {d.doc_id for d in retriever.relevant("pii retention window after account closure", top_k=1)}
    assert top1 == {"D100"}
    assert "D101" not in top1  # the 90-day contradiction is not in top-1

    # arbiter resolves over the topical set, so it still finds D101 and refuses.
    r = _res(answer_query("pii retention window after account closure", docs,
                          as_of=date(2024, 8, 1)), "retention_window")
    found = {p.doc_id for c in r.clusters for p in c.positions}
    assert "D101" in found
    assert r.status == CONFLICT


# --- authority breaks a tie without flagging a blocking conflict ------------

def test_authority_resolves_policy_over_slack(docs):
    r = _res(answer_query("is feature falcon generally available rollout", docs,
                          as_of=date(2024, 8, 1)), "rollout_status")
    assert r.status == RESOLVED
    assert r.answer == "generally available"
    assert "authority_resolved" in r.flags
    dissent = [p for c in r.clusters for p in c.positions
               if p.lifecycle == CURRENT and p.source_type == "slack_export"]
    assert dissent  # slack dissent is surfaced, not dropped


# --- lifecycle is decided as-of, not by wall clock --------------------------

def test_pending_doc_is_pending_then_current_across_as_of(docs):
    before = _res(answer_query("pii retention window", docs, as_of=date(2024, 8, 1)),
                  "retention_window")
    d130_before = next(p for c in before.clusters for p in c.positions if p.doc_id == "D130")
    assert d130_before.lifecycle == PENDING

    after = _res(answer_query("pii retention window", docs, as_of=date(2026, 1, 1)),
                 "retention_window")
    d130_after = next(p for c in after.clusters for p in c.positions if p.doc_id == "D130")
    assert d130_after.lifecycle == CURRENT  # now in effect -> three-way conflict


# --- staleness graph edges ---------------------------------------------------

def test_superseded_ids_and_lifecycle():
    a = Doc("A", "t", "policy", date(2022, 1, 1), 1, "x")
    b = Doc("B", "t", "policy", date(2023, 1, 1), 2, "x", supersedes=("A",))
    c = Doc("C", "t", "policy", date(2024, 1, 1), 3, "x", supersedes=("B",))
    stale = superseded_ids([a, b, c])
    assert stale == {"A", "B"}
    assert lifecycle(c, date(2025, 1, 1), stale) == CURRENT
    assert lifecycle(a, date(2025, 1, 1), stale) == SUPERSEDED


def test_supersession_cycle_fails_loud():
    a = Doc("A", "t", "policy", date(2022, 1, 1), 1, "x", supersedes=("B",))
    b = Doc("B", "t", "policy", date(2023, 1, 1), 2, "x", supersedes=("A",))
    with pytest.raises(ValueError, match="cycle"):
        superseded_ids([a, b])


# --- resolution edge states on synthetic inputs -----------------------------

def _lifemap(docs, as_of):
    stale = superseded_ids(docs)
    return {d.doc_id: lifecycle(d, as_of, stale) for d in docs}


def test_no_data_when_nothing_asserts_attribute():
    d = Doc("A", "t", "policy", date(2024, 1, 1), 1, "unrelated prose about caching")
    r = resolve_attribute("rate_limit", [d], _lifemap([d], date(2024, 6, 1)))
    assert r.status == NO_DATA


def test_pending_only_when_the_only_claim_is_future():
    d = Doc("A", "Future Policy", "policy", date(2025, 1, 1), 1,
            "The PII retention window will be 60 days after closure.")
    r = resolve_attribute("retention_window", [d], _lifemap([d], date(2024, 6, 1)))
    assert r.status == PENDING_ONLY
    assert r.answer is None


def test_internal_inconsistency_flagged():
    d = Doc("A", "t", "policy", date(2024, 1, 1), 1,
            "The rate limit is 100 requests per second, later raised to 150 requests per second.")
    r = resolve_attribute("rate_limit", [d], _lifemap([d], date(2024, 6, 1)))
    assert any(f.startswith("internal_inconsistency:A") for f in r.flags)
    assert r.status == CONFLICT  # two live values from one doc, same tier


def test_dangling_supersede_link_fails_loud(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"docs":[{"doc_id":"A","title":"t","source_type":"policy",'
                   '"effective_date":"2024-01-01","version":2,"supersedes":"GHOST",'
                   '"body":"rate limit 10 requests per second"}]}')
    with pytest.raises(ValueError, match="unknown doc"):
        load_docs(bad)
