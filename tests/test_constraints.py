"""The heart of the system: compatible vs. genuinely contradictory, via Z3."""
from datetime import date

from arbiter.core.constraints import check
from arbiter.core.ir import BiTemporal, Categorical, Claim, Op, Quantity


def _num(cid, op, mag, unit="days", auth="a"):
    return Claim(cid, "d", "retention_window", op, Quantity.of(mag, unit), auth)


def _cat(cid, op, sym, auth="a"):
    return Claim(cid, "f", "rollout_status", op, Categorical(sym), auth)


def test_two_maxima_are_compatible_not_contradictory():
    r = check([_num("A", Op.LE, 90), _num("B", Op.LE, 30)])
    assert r.consistent
    assert r.upper == 30.0           # binding is the tighter cap
    assert r.binding == ["B"]


def test_floor_above_ceiling_is_contradiction():
    r = check([_num("A", Op.GE, 60), _num("B", Op.LE, 30)])
    assert not r.consistent
    assert set(r.conflicting) == {"A", "B"}


def test_unsat_core_is_minimal():
    # an unrelated loose cap must NOT be blamed for the real 60-vs-30 conflict
    r = check([_num("A", Op.GE, 60), _num("B", Op.LE, 30), _num("C", Op.LE, 1000)])
    assert not r.consistent
    assert set(r.conflicting) == {"A", "B"}
    assert "C" not in r.conflicting


def test_equality_pins_a_point():
    r = check([_num("A", Op.EQ, 45)])
    assert r.consistent and r.lower == 45.0 and r.upper == 45.0


def test_unit_equivalence_months_vs_days():
    # 3 months (=90d) max and 90 days max are the same constraint, still consistent
    r = check([_num("A", Op.LE, 3, "months"), _num("B", Op.LE, 90, "days")])
    assert r.consistent and r.upper == 90.0


def test_categorical_two_different_eq_conflict():
    r = check([_cat("A", Op.EQ, "live"), _cat("B", Op.EQ, "beta")])
    assert not r.consistent and set(r.conflicting) == {"A", "B"}


def test_categorical_eq_and_ne_same_symbol_conflict():
    r = check([_cat("A", Op.EQ, "live"), _cat("B", Op.NE, "live")])
    assert not r.consistent


def test_categorical_eq_with_compatible_ne_pins():
    r = check([_cat("A", Op.EQ, "live"), _cat("B", Op.NE, "beta")])
    assert r.consistent and r.pinned_symbol == "live"


def test_mixed_dimensions_on_one_attribute_is_flagged():
    r = check([_num("A", Op.LE, 30), _cat("B", Op.EQ, "live")])
    assert not r.consistent
