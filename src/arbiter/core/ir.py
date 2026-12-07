"""Typed intermediate representation for a claim.

This is what replaces regex strings. A claim is a machine-checkable statement:
an (entity, attribute) constrained by an operator and a typed value, scoped by
conditions/exceptions, owned by an authority, valid over a bitemporal window,
and anchored to hashed evidence. Every later stage (solver, authority,
bitemporal, proof) consumes this, nothing consumes raw text.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from enum import Enum
from typing import Optional

from . import units

DATE_MIN = date(1, 1, 1)
DATE_MAX = date(9999, 12, 31)


class Op(Enum):
    LE = "<="
    GE = ">="
    LT = "<"
    GT = ">"
    EQ = "="
    NE = "!="


@dataclass(frozen=True)
class Quantity:
    magnitude: float
    unit: str
    dimension: str
    base: float          # magnitude in canonical base units

    @staticmethod
    def of(magnitude: float, unit: str) -> "Quantity":
        base, dim = units.normalize(magnitude, unit)
        return Quantity(magnitude, unit, dim, base)

    def __str__(self) -> str:
        m = int(self.magnitude) if float(self.magnitude).is_integer() else self.magnitude
        return f"{m} {self.unit}"


@dataclass(frozen=True)
class Categorical:
    symbol: str
    dimension: str = "category"

    def __str__(self) -> str:
        return self.symbol


@dataclass(frozen=True)
class Condition:
    """A scope predicate, e.g. jurisdiction = EU, data_class in {pii, phi}."""
    key: str
    op: Op            # EQ, NE, or (reusing) membership via values tuple + EQ
    values: tuple[str, ...]

    def holds(self, context: dict[str, str]) -> bool:
        actual = context.get(self.key)
        if actual is None:
            # unknown context dimension: the condition is not satisfied, but it is
            # also not violated -- callers treat this as "not applicable here".
            return False
        if self.op == Op.NE:
            return actual not in self.values
        return actual in self.values

    def __str__(self) -> str:
        vals = self.values[0] if len(self.values) == 1 else "{" + ",".join(self.values) + "}"
        return f"{self.key} {self.op.value} {vals}"


@dataclass(frozen=True)
class BiTemporal:
    valid_from: date = DATE_MIN
    valid_to: date = DATE_MAX        # exclusive upper bound
    tx_from: date = DATE_MIN
    tx_to: date = DATE_MAX           # exclusive; closed when a correction lands

    def in_force(self, as_of_valid: date, as_of_tx: date) -> bool:
        return (self.valid_from <= as_of_valid < self.valid_to
                and self.tx_from <= as_of_tx < self.tx_to)


@dataclass(frozen=True)
class Claim:
    claim_id: str
    entity: str
    attribute: str
    op: Op
    value: object                      # Quantity | Categorical
    authority: str
    temporal: BiTemporal = field(default_factory=BiTemporal)
    conditions: tuple[Condition, ...] = ()
    exceptions: tuple[Condition, ...] = ()
    source: str = ""
    evidence: str = ""
    raw: str = ""

    @property
    def dimension(self) -> str:
        return getattr(self.value, "dimension", "category")

    @property
    def evidence_hash(self) -> str:
        # anchored to the exact evidence text; immutable per wording so a proof
        # can be checked against the snapshot that produced it.
        return hashlib.sha256((self.evidence or self.raw).encode("utf-8")).hexdigest()[:16]

    def applies_in(self, context: dict[str, str]) -> bool:
        if any(exc.holds(context) for exc in self.exceptions):
            return False
        return all(cond.holds(context) for cond in self.conditions)

    @property
    def is_conditional(self) -> bool:
        return bool(self.conditions) or bool(self.exceptions)

    def __str__(self) -> str:
        return f"{self.claim_id}: {self.attribute} of {self.entity} {self.op.value} {self.value}"
