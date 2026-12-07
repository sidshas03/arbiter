from datetime import date
from importlib.resources import files
from pathlib import Path

import pytest

from arbiter.core import counterfactual as cf
from arbiter.core.decide import Outcome
from arbiter.core.dsl import parse
from arbiter.core.engine import Engine, load
from arbiter.core.ir import BiTemporal, Claim, Op, Quantity
from arbiter.core.proof import build as build_proof, verify as verify_proof
from arbiter.core.tms import TruthMaintenance

KB_PATH = Path(str(files("arbiter").joinpath("data/knowledge.arb")))
V = date(2024, 6, 1)


@pytest.fixture()
def eng():
    return Engine(load(KB_PATH))


# --- proofs -----------------------------------------------------------------

def test_proof_verifies_against_snapshot(eng):
    d = eng.ask("customer_data", "retention_window", {}, V)
    ok, msg = verify_proof(eng.kb, build_proof(eng.kb, d))
    assert ok, msg


def test_proof_survives_json_round_trip(eng):
    import json
    from arbiter.core.proof import Proof
    d = eng.ask("customer_data", "retention_window", {}, V)
    proof = build_proof(eng.kb, d)
    restored = Proof.from_dict(json.loads(json.dumps(proof.to_dict())))
    ok, msg = verify_proof(eng.kb, restored)
    assert ok, msg


def test_proof_rejects_unknown_format(eng):
    from arbiter.core.proof import Proof
    d = eng.ask("customer_data", "retention_window", {}, V)
    raw = build_proof(eng.kb, d).to_dict()
    raw["_format"] = 999
    with pytest.raises(ValueError):
        Proof.from_dict(raw)


def test_proof_fails_when_evidence_changes(eng):
    d = eng.ask("customer_data", "retention_window", {}, V)
    proof = build_proof(eng.kb, d)
    # tamper: same id, different evidence wording -> different hash/snapshot
    from dataclasses import replace
    eng.kb.claims["P1"] = replace(eng.kb.claims["P1"], evidence="P1 reworded")
    ok, msg = verify_proof(eng.kb, proof)
    assert not ok and "snapshot" in msg


# --- truth maintenance ------------------------------------------------------

def test_only_dependent_decisions_are_invalidated(eng):
    tms = TruthMaintenance()
    d_cust = eng.ask("customer_data", "retention_window", {}, V)
    d_audit = eng.ask("audit_log", "retention_window", {}, V)
    tms.register("cust", d_cust)
    tms.register("audit", d_audit)

    affected = tms.invalidate_for(["A1"])   # changed an audit_log claim
    assert affected == {"audit"}
    assert tms.is_valid("cust") and not tms.is_valid("audit")


def test_excluded_claim_change_also_invalidates(eng):
    # P2 was excluded (condition not met) but changing it could flip the answer,
    # so the decision must still depend on it.
    tms = TruthMaintenance()
    d = eng.ask("customer_data", "retention_window", {}, V)
    tms.register("cust", d)
    assert tms.invalidate_for(["P2"]) == {"cust"}


# --- counterfactual ---------------------------------------------------------

def test_whatif_introduces_a_contradiction(eng):
    # hypothetically require customer_data >= 120 days -> conflicts with <= 90
    add = parse("claim H1: retention_window of customer_data >= 120 days "
                "authority global_ops valid from 2024-01-01 ;").claims[0]
    q = cf.QuerySpec("customer_data", "retention_window", {}, V)
    diffs, broken = cf.simulate(eng.kb, [cf.Edit("add", claim=add)], [q])
    assert diffs[0].base_outcome == Outcome.VERIFIED.value
    assert diffs[0].hypo_outcome == Outcome.CONTRADICTION.value
    assert [d.query for d in broken] == ["retention_window of customer_data"]


def test_whatif_changes_answer_without_breaking(eng):
    add = parse("claim H2: retention_window of customer_data <= 10 days "
                "authority global_ops valid from 2024-01-01 ;").claims[0]
    q = cf.QuerySpec("customer_data", "retention_window", {}, V)
    diffs, broken = cf.simulate(eng.kb, [cf.Edit("add", claim=add)], [q])
    assert diffs[0].changed and diffs[0].hypo_answer == "<= 10 days"
    assert not broken

    # the real KB is untouched by the simulation
    assert eng.ask("customer_data", "retention_window", {}, V).answer == "<= 90 days"
