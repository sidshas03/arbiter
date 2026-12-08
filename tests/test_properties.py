"""Property tests for the two claims that are easy to get subtly wrong: that the
solver's "consistent" verdict is sound (a witness in the reported feasible
region really does satisfy every claim), and that bitemporal in-force membership
is exactly "inside both windows".

Both are expressed as invariants over a generated input space. The exhaustive
variants use only the standard library so they run anywhere; the Hypothesis
variants (skipped when hypothesis is not installed) fuzz a wider space in CI.
"""
from __future__ import annotations

import itertools
import random
from datetime import date

from arbiter.core import constraints
from arbiter.core.ir import BiTemporal, Claim, Op, Quantity
from arbiter.core.store import KnowledgeBase

# NE is excluded on purpose: it punches a hole in the feasible interval, so a
# single [lower, upper] witness is not a valid soundness check for it.
_OPS = (Op.LE, Op.GE, Op.LT, Op.GT, Op.EQ)
_VALUES = (10, 30, 90)


def _satisfies(value: float, c: Claim) -> bool:
    b = c.value.base
    return {
        Op.LE: value <= b, Op.GE: value >= b, Op.LT: value < b,
        Op.GT: value > b, Op.EQ: value == b, Op.NE: value != b,
    }[c.op]


def _witness(res: constraints.ConsistencyResult) -> float:
    """A point that must satisfy every claim if the set is truly consistent.

    Day values map to base units that are multiples of 86400, so nudging a
    strict bound by 1 stays on the correct side and the midpoint of any
    non-empty interval lies strictly inside it.
    """
    lo, hi = res.lower, res.upper
    if lo is None and hi is None:
        return 0.0
    if lo is None:
        return hi - (1 if res.upper_strict else 0)
    if hi is None:
        return lo + (1 if res.lower_strict else 0)
    a = lo + (1 if res.lower_strict else 0)
    b = hi - (1 if res.upper_strict else 0)
    return (a + b) / 2.0


def _claims(spec) -> list[Claim]:
    return [Claim(f"c{i}", "e", "a", op, Quantity.of(val, "days"), "auth")
            for i, (op, val) in enumerate(spec)]


def _check_soundness(spec) -> None:
    claims = _claims(spec)
    res = constraints.check(claims)
    assert not res.indeterminate  # unbounded budget: must decide
    if res.consistent:
        w = _witness(res)
        assert all(_satisfies(w, c) for c in claims), (spec, res)
    else:
        assert res.conflicting, spec
        assert set(res.conflicting) <= {c.claim_id for c in claims}


def test_solver_soundness_all_pairs():
    options = list(itertools.product(_OPS, _VALUES))
    for spec in itertools.product(options, repeat=2):
        _check_soundness(spec)


def test_solver_soundness_sampled_triples():
    options = list(itertools.product(_OPS, _VALUES))
    rng = random.Random(1234)
    for _ in range(300):
        spec = [rng.choice(options) for _ in range(3)]
        _check_soundness(spec)


def test_tighter_strict_bound_wins_on_value_tie():
    # '<= 10 days' and '< 10 days' together: the binding upper bound must be the
    # strict one, because 10 itself is excluded. Regression for a feasible-region
    # tie-break that reported an inclusive '<= 10' and so mislabelled the answer.
    res = constraints.check(_claims([(Op.LE, 10), (Op.LT, 10)]))
    assert res.consistent
    assert res.upper == Quantity.of(10, "days").base
    assert res.upper_strict is True


_DATES = [date(2020, 1, 1), date(2022, 6, 1), date(2024, 1, 1),
          date(2026, 1, 1), date(2028, 1, 1)]


def test_in_force_iff_inside_both_windows():
    window = BiTemporal(date(2022, 1, 1), date(2026, 1, 1),
                        date(2023, 1, 1), date(2027, 1, 1))
    kb = KnowledgeBase()
    kb.add(Claim("c", "e", "a", Op.GE, Quantity.of(1, "days"), "auth", temporal=window))
    for qv in _DATES:
        for qt in _DATES:
            got = bool(kb.in_force("e", "a", qv, qt))
            expected = (window.valid_from <= qv < window.valid_to
                        and window.tx_from <= qt < window.tx_to)
            assert got == expected, (qv, qt)


# --- Hypothesis variants (CI). Guarded so the stdlib tests above still run
# when hypothesis is not installed; a module-level importorskip would skip the
# whole file. ---------------------------------------------------------------
try:
    import hypothesis as hyp
    import hypothesis.strategies as st
    _HAS_HYPOTHESIS = True
except ImportError:
    _HAS_HYPOTHESIS = False

if _HAS_HYPOTHESIS:
    _a_date = st.dates(min_value=date(2000, 1, 1), max_value=date(2035, 1, 1))

    @hyp.given(st.lists(st.tuples(st.sampled_from(_OPS),
                                  st.integers(min_value=0, max_value=365)),
                        min_size=1, max_size=6))
    @hyp.settings(max_examples=300, deadline=None)
    def test_solver_soundness_fuzzed(spec):
        _check_soundness(spec)

    @hyp.given(_a_date, _a_date, _a_date, _a_date, _a_date, _a_date)
    @hyp.settings(max_examples=300, deadline=None)
    def test_in_force_iff_inside_both_windows_fuzzed(vf, vt, tf, tt, qv, qt):
        hyp.assume(vf < vt and tf < tt)
        kb = KnowledgeBase()
        kb.add(Claim("c", "e", "a", Op.GE, Quantity.of(1, "days"), "auth",
                     temporal=BiTemporal(vf, vt, tf, tt)))
        got = bool(kb.in_force("e", "a", qv, qt))
        expected = (vf <= qv < vt) and (tf <= qt < tt)
        assert got == expected
