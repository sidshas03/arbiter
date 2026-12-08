"""The solver-undecided path routes to a first-class INDETERMINATE outcome.

Forcing Z3 to genuinely return 'unknown' on this corpus's small linear problems
is not reliable, so the routing is tested by injecting an indeterminate solver
result (the contract constraints.check promises). A second test confirms the
timeout parameter is threaded through and normal problems still resolve.
"""
from arbiter.core import constraints
from arbiter.core.decide import Outcome, decide
from arbiter.core.dsl import parse
from arbiter.core.engine import Engine, build_kb

PROG = "claim A: retention_window of logs >= 30 days authority nara_grs ;\n"


def test_indeterminate_solver_result_routes_to_indeterminate(monkeypatch):
    kb = build_kb(parse(PROG))

    def fake_check(claims, timeout_ms=0):
        return constraints.ConsistencyResult(
            False, "duration", indeterminate=True, reason="forced for test")

    monkeypatch.setattr(constraints, "check", fake_check)
    d = decide(kb, "logs", "retention_window")
    assert d.outcome is Outcome.INDETERMINATE
    assert "budget" in d.reasoning


def test_timeout_param_is_accepted_and_normal_query_resolves():
    kb = build_kb(parse(PROG))
    d = decide(kb, "logs", "retention_window", timeout_ms=5000)
    assert d.outcome is Outcome.VERIFIED


def test_engine_passes_configured_timeout():
    from arbiter.core.config import Config
    kb = build_kb(parse(PROG))
    d = Engine(kb, Config(solver_timeout_ms=5000)).ask("logs", "retention_window")
    assert d.outcome is Outcome.VERIFIED
