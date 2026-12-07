from datetime import date
from importlib.resources import files
from pathlib import Path

import pytest

from arbiter.core.decide import Outcome
from arbiter.core.engine import Engine, load
from arbiter.core.ir import BiTemporal, Claim, Op, Quantity

KB_PATH = Path(str(files("arbiter").joinpath("data/knowledge.arb")))
V = date(2024, 6, 1)


@pytest.fixture()
def eng():
    return Engine(load(KB_PATH))


def test_compatible_maxima_conditional(eng):
    d = eng.ask("customer_data", "retention_window", {"jurisdiction": "EU"}, V)
    assert d.outcome == Outcome.CONDITIONALLY_VALID
    assert d.answer == "<= 30 days"
    assert d.binding_ids == ["P2"]


def test_condition_not_met_excludes_eu_rule(eng):
    d = eng.ask("customer_data", "retention_window", {}, V)
    assert d.outcome == Outcome.VERIFIED
    assert d.answer == "<= 90 days"
    assert "P2" in d.excluded


def test_same_authority_contradiction(eng):
    d = eng.ask("audit_log", "retention_window", {}, V)
    assert d.outcome == Outcome.CONTRADICTION
    assert set(d.conflicting_ids) == {"A1", "A2"}
    assert d.answer is None


def test_authority_resolves_in_jurisdiction(eng):
    d = eng.ask("telemetry", "retention_window", {"jurisdiction": "EU"}, V)
    assert d.outcome == Outcome.VERIFIED
    assert d.answer == "<= 30 days"
    assert d.defeated == {"T1": "T2"}


def test_unresolved_authority_outside_jurisdiction(eng):
    d = eng.ask("telemetry", "retention_window", {}, V)
    assert d.outcome == Outcome.UNRESOLVED_AUTHORITY
    assert d.answer is None
    assert set(d.conflicting_ids) == {"T1", "T2"}


def test_categorical_authority_resolution(eng):
    d = eng.ask("falcon", "rollout_status", {}, date(2024, 8, 1))
    assert d.outcome == Outcome.VERIFIED
    assert d.answer == "live"
    assert d.defeated == {"L2": "L1"}


def test_ambiguous_scope_abstains(eng):
    d = eng.ask("personal_information", "retention_window", {}, V)
    assert d.outcome == Outcome.AMBIGUOUS_SCOPE
    assert set(d.candidates) == {"customer_data", "employee_data"}


def test_insufficient_evidence(eng):
    d = eng.ask("nonexistent", "retention_window", {}, V)
    assert d.outcome == Outcome.INSUFFICIENT_EVIDENCE


def test_valid_time_changes_answer(eng):
    assert eng.ask("billing_record", "retention_window", {}, date(2024, 6, 1)).answer == "<= 90 days"
    assert eng.ask("billing_record", "retention_window", {}, date(2025, 6, 1)).answer == "<= 120 days"


def test_transaction_time_retroactive_correction(eng):
    # record on 2024-03-01 that customer_data should have been <= 60 all along
    corrected = Claim("P1b", "customer_data", "retention_window", Op.LE,
                      Quantity.of(60, "days"), "global_ops",
                      temporal=BiTemporal(valid_from=date(2024, 1, 1), tx_from=date(2024, 3, 1)),
                      evidence="corrected: 60 day cap")
    eng.kb.correct("P1", corrected, as_of_tx=date(2024, 3, 1))

    before = eng.ask("customer_data", "retention_window", {}, V, as_of_tx=date(2024, 2, 1))
    after = eng.ask("customer_data", "retention_window", {}, V, as_of_tx=date(2024, 4, 1))
    assert before.answer == "<= 90 days"   # what we believed before the correction
    assert after.answer == "<= 60 days"    # what we believe after it


def test_compliance_incident_and_clean(eng):
    bad = eng.check_compliance("customer_data", "retention_window", Quantity.of(90, "days"),
                               {"jurisdiction": "EU"}, V)
    assert bad is not None and bad.severity == "high"
    good = eng.check_compliance("customer_data", "retention_window", Quantity.of(20, "days"),
                                {"jurisdiction": "EU"}, V)
    assert good is None


def test_compliance_blocked_when_indeterminate(eng):
    inc = eng.check_compliance("audit_log", "retention_window", Quantity.of(45, "days"), {}, V)
    assert inc is not None and inc.severity == "blocked"
