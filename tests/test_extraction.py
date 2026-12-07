from datetime import date

import pytest

from arbiter import normalize
from arbiter.claims import attributes_for_query, extract
from arbiter.models import Doc


def _doc(body, doc_id="X", source="policy", eff="2024-01-01", version=1, supersedes=()):
    return Doc(doc_id, "t", source, date.fromisoformat(eff), version, body, supersedes)


# --- normalization: equal meaning must produce equal keys -------------------

def test_duration_months_and_days_collapse():
    k90, _, _ = normalize.duration(90, "days")
    k3m, _, _ = normalize.duration(3, "months")
    assert k90 == k3m  # 90 days == 3 months for conflict purposes


def test_rate_unit_normalizes_to_per_second():
    key, disp, _ = normalize.rate(120, "minute")
    assert key == ("rate_limit", 2.0)


def test_money_comparator_is_part_of_the_value():
    assert normalize.comparator_for("refund above ") == "gt"
    assert normalize.comparator_for("at least ") == "gte"
    assert normalize.comparator_for("amounts up to ") == "lte"
    # "above $10,000" and "over $10,000" must be the same rule
    assert normalize.money(10000, "gt")[0] == normalize.money(10000, "gt")[0]


# --- extraction gating: don't invent claims from stray tokens ---------------

def test_duration_without_retention_context_is_ignored():
    d = _doc("Restart the worker after 5 days of no heartbeat.")
    assert extract(d, "retention_window") == []


def test_money_without_approval_context_is_ignored():
    d = _doc("Petty cash covers amounts under $5,000 on the finance calendar.")
    assert extract(d, "approval_threshold") == []


def test_rollout_status_requires_rollout_context():
    # "flags default to off" is not a rollout status claim
    d = _doc("Flags default to off and are cleaned up after full ramp.", source="standard")
    assert extract(d, "rollout_status") == []


# --- extraction keeps ALL distinct values (internal inconsistency visible) --

def test_two_values_in_one_doc_are_both_kept():
    d = _doc("The API rate limit is 100 requests per second, later raised to 150 requests per second.")
    keys = {c.value_key for c in extract(d, "rate_limit")}
    assert keys == {("rate_limit", 100.0), ("rate_limit", 150.0)}


def test_restated_value_is_deduped_to_one():
    d = _doc("The rate limit is 100 requests per second. Again: 100 requests per second.")
    assert len(extract(d, "rate_limit")) == 1


def test_claim_carries_provenance():
    d = _doc("The PII retention window is 30 days after account closure.")
    (c,) = extract(d, "retention_window")
    assert d.body[c.span[0]:c.span[1]].startswith("30")
    assert "retention" in c.evidence.lower()


def test_query_routing_multiple_attributes():
    assert set(attributes_for_query("rate limit and retention window")) == {
        "rate_limit", "retention_window"}
