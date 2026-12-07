"""Compile claims into logic and ask Z3 whether they can coexist.

This is the core intellectual move of Arbiter 2.0: two different values are not
automatically a contradiction. "retention <= 90 days" and "retention <= 30 days"
are compatible -- any value <= 30 satisfies both. "retention >= 60 days" and
"retention <= 30 days" are not -- no value satisfies both. Only the SMT solver,
not value inequality, gets this right in general.

On a conflict we return the minimal conflicting subset (Z3 unsat core), so the
report blames the actual incompatible pair, not every claim in scope.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import z3

from .ir import Claim, Op

_NUMERIC_DIMS = {"duration", "rate", "money", "count"}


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


def _numeric_expr(v, c: Claim):
    b = c.value.base
    return {
        Op.LE: v <= b, Op.GE: v >= b, Op.LT: v < b,
        Op.GT: v > b, Op.EQ: v == b, Op.NE: v != b,
    }[c.op]


def _check_numeric(claims: list[Claim], dimension: str) -> ConsistencyResult:
    v = z3.Real("v")
    s = z3.Solver()
    track = {}
    for c in claims:
        lit = z3.Bool(f"sel_{c.claim_id}")
        track[lit] = c.claim_id
        s.assert_and_track(_numeric_expr(v, c), lit)

    if s.check() == z3.unsat:
        core_ids = sorted(track[lit] for lit in s.unsat_core())
        return ConsistencyResult(False, dimension, conflicting=core_ids)

    # consistent: derive the binding interval from the claims themselves
    uppers = [(c.value.base, c, c.op in (Op.LT,)) for c in claims if c.op in (Op.LE, Op.LT, Op.EQ)]
    lowers = [(c.value.base, c, c.op in (Op.GT,)) for c in claims if c.op in (Op.GE, Op.GT, Op.EQ)]

    res = ConsistencyResult(True, dimension)
    if uppers:
        b, c, strict = min(uppers, key=lambda t: t[0])
        res.upper, res.upper_strict = b, strict
        res.binding.append(c.claim_id)
    if lowers:
        b, c, strict = max(lowers, key=lambda t: t[0])
        res.lower, res.lower_strict = b, strict
        res.binding.append(c.claim_id)
    return res


def _check_categorical(claims: list[Claim]) -> ConsistencyResult:
    symbols = sorted({c.value.symbol for c in claims})
    code = {sym: i for i, sym in enumerate(symbols)}
    v = z3.Int("v")
    s = z3.Solver()
    s.add(v >= 0, v < len(symbols))
    track = {}
    for c in claims:
        lit = z3.Bool(f"sel_{c.claim_id}")
        track[lit] = c.claim_id
        expr = v == code[c.value.symbol] if c.op == Op.EQ else v != code[c.value.symbol]
        s.assert_and_track(expr, lit)

    if s.check() == z3.unsat:
        core_ids = sorted(track[lit] for lit in s.unsat_core())
        return ConsistencyResult(False, "category", conflicting=core_ids)

    model_val = s.model().eval(v).as_long()
    pinned = symbols[model_val]
    # pin only if a single symbol survives (every EQ agrees / NE excludes the rest)
    eqs = {c.value.symbol for c in claims if c.op == Op.EQ}
    res = ConsistencyResult(True, "category")
    if len(eqs) == 1:
        res.pinned_symbol = next(iter(eqs))
        res.binding = sorted(c.claim_id for c in claims if c.op == Op.EQ)
    else:
        res.pinned_symbol = pinned if not eqs else None
    return res


def check(claims: list[Claim]) -> ConsistencyResult:
    if not claims:
        return ConsistencyResult(True, "empty")
    dims = {c.dimension for c in claims}
    if len(dims) > 1:
        # mixing, say, a duration and a categorical on one attribute is a type
        # error in the corpus; call it a contradiction rather than guess.
        return ConsistencyResult(False, "mixed", conflicting=sorted(c.claim_id for c in claims))
    dim = next(iter(dims))
    if dim == "category":
        return _check_categorical(claims)
    return _check_numeric(claims, dim)
