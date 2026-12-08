"""Compile claims into logic and ask Z3 whether they can coexist.

This is the core intellectual move of Arbiter 2.0: two different values are not
automatically a contradiction. "retention <= 90 days" and "retention <= 30 days"
are compatible -- any value <= 30 satisfies both. "retention >= 60 days" and
"retention <= 30 days" are not -- no value satisfies both. Only the SMT solver,
not value inequality, gets this right in general.

On a conflict we return the minimal conflicting subset (Z3 unsat core), so the
report blames the actual incompatible pair, not every claim in scope.

Three things can come back from Z3, not two. sat and unsat are answers; unknown
means the solver hit its time budget without deciding. We surface that as a
third ConsistencyResult state (`indeterminate`) rather than guessing or hanging
-- it routes to an INDETERMINATE decision, which is an honest "ask again with a
smaller scope or a bigger budget", not a silent "consistent".
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import cast

import z3

from . import metrics
from .ir import Categorical, Claim, Op, Quantity

_NUMERIC_DIMS = {"duration", "rate", "money", "count"}

# Z3's default context is a process-global object that is NOT thread-safe:
# concurrent solves (FastAPI runs the sync endpoints in a threadpool) corrupt
# it and abort the interpreter with a fatal _PyThreadState_Attach error. Every
# Z3 interaction in this package goes through check(), so one process-wide lock
# serialises it and makes the service safe under concurrent requests. Solves are
# short and CPU-bound, so serialising them costs little; to use more than one
# core, run multiple worker processes -- each gets its own interpreter and Z3
# context (see docs/DEPLOY.md), which is how CPU-bound Python scales anyway.
_SOLVER_LOCK = threading.Lock()


def _base(c: Claim) -> float:
    return cast(Quantity, c.value).base


def _sym(c: Claim) -> str:
    return cast(Categorical, c.value).symbol


@dataclass
class ConsistencyResult:
    consistent: bool
    dimension: str
    conflicting: list[str] = field(default_factory=list)   # minimal unsat subset
    # feasible region in base units (numeric); strict flags track < vs <=
    lower: float | None = None
    upper: float | None = None
    lower_strict: bool = False
    upper_strict: bool = False
    pinned_symbol: str | None = None                       # categorical answer
    binding: list[str] = field(default_factory=list)       # claims that set the active bound
    # the solver ran out of time before deciding; neither proven nor refuted
    indeterminate: bool = False
    reason: str = ""


def _numeric_expr(v, c: Claim):
    b = _base(c)
    return {
        Op.LE: v <= b, Op.GE: v >= b, Op.LT: v < b,
        Op.GT: v > b, Op.EQ: v == b, Op.NE: v != b,
    }[c.op]


def _new_solver(timeout_ms: int) -> z3.Solver:
    s = z3.Solver()
    if timeout_ms > 0:
        # Z3 reads the per-check budget in milliseconds; on expiry check()
        # returns z3.unknown rather than blocking.
        s.set("timeout", timeout_ms)
    return s


def _indeterminate(dimension: str, timeout_ms: int) -> ConsistencyResult:
    metrics.SOLVER_TIMEOUTS.inc(dimension=dimension)
    return ConsistencyResult(
        False, dimension, indeterminate=True,
        reason=f"solver returned unknown within {timeout_ms}ms budget")


def _check_numeric(claims: list[Claim], dimension: str, timeout_ms: int) -> ConsistencyResult:
    v = z3.Real("v")
    s = _new_solver(timeout_ms)
    track = {}
    for c in claims:
        lit = z3.Bool(f"sel_{c.claim_id}")
        track[lit] = c.claim_id
        s.assert_and_track(_numeric_expr(v, c), lit)

    status = s.check()
    if status == z3.unknown:
        return _indeterminate(dimension, timeout_ms)
    if status == z3.unsat:
        core_ids = sorted(track[lit] for lit in s.unsat_core())
        return ConsistencyResult(False, dimension, conflicting=core_ids)

    # consistent: derive the binding interval from the claims themselves
    uppers = [(_base(c), c, c.op in (Op.LT,)) for c in claims if c.op in (Op.LE, Op.LT, Op.EQ)]
    lowers = [(_base(c), c, c.op in (Op.GT,)) for c in claims if c.op in (Op.GE, Op.GT, Op.EQ)]

    res = ConsistencyResult(True, dimension)
    if uppers:
        # tie-break on strictness: at equal values '< x' binds tighter than
        # '<= x', so the reported bound excludes the endpoint x really excludes.
        b, c, strict = min(uppers, key=lambda t: (t[0], 0 if t[2] else 1))
        res.upper, res.upper_strict = b, strict
        res.binding.append(c.claim_id)
    if lowers:
        b, c, strict = max(lowers, key=lambda t: (t[0], 1 if t[2] else 0))
        res.lower, res.lower_strict = b, strict
        res.binding.append(c.claim_id)
    return res


def _check_categorical(claims: list[Claim], timeout_ms: int) -> ConsistencyResult:
    symbols = sorted({_sym(c) for c in claims})
    code = {sym: i for i, sym in enumerate(symbols)}
    v = z3.Int("v")
    s = _new_solver(timeout_ms)
    s.add(v >= 0, v < len(symbols))
    track = {}
    for c in claims:
        lit = z3.Bool(f"sel_{c.claim_id}")
        track[lit] = c.claim_id
        expr = v == code[_sym(c)] if c.op == Op.EQ else v != code[_sym(c)]
        s.assert_and_track(expr, lit)

    status = s.check()
    if status == z3.unknown:
        return _indeterminate("category", timeout_ms)
    if status == z3.unsat:
        core_ids = sorted(track[lit] for lit in s.unsat_core())
        return ConsistencyResult(False, "category", conflicting=core_ids)

    model_val = s.model().eval(v).as_long()
    pinned = symbols[model_val]
    # pin only if a single symbol survives (every EQ agrees / NE excludes the rest)
    eqs = {_sym(c) for c in claims if c.op == Op.EQ}
    res = ConsistencyResult(True, "category")
    if len(eqs) == 1:
        res.pinned_symbol = next(iter(eqs))
        res.binding = sorted(c.claim_id for c in claims if c.op == Op.EQ)
    else:
        res.pinned_symbol = pinned if not eqs else None
    return res


def check(claims: list[Claim], timeout_ms: int = 0) -> ConsistencyResult:
    """Decide whether `claims` can hold together.

    timeout_ms is the per-call Z3 budget; 0 means unbounded (the default keeps
    unit tests deterministic). A positive budget is what production passes, via
    Config.solver_timeout_ms.
    """
    if not claims:
        return ConsistencyResult(True, "empty")
    dims = {c.dimension for c in claims}
    if len(dims) > 1:
        # mixing, say, a duration and a categorical on one attribute is a type
        # error in the corpus; call it a contradiction rather than guess.
        return ConsistencyResult(False, "mixed", conflicting=sorted(c.claim_id for c in claims))
    dim = next(iter(dims))
    metrics.SOLVER_CHECKS.inc(dimension=dim)
    with _SOLVER_LOCK, metrics.SOLVER_SECONDS.time(dimension=dim):
        if dim == "category":
            return _check_categorical(claims, timeout_ms)
        return _check_numeric(claims, dim, timeout_ms)
