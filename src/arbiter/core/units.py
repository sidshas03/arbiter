"""Unit normalization into a canonical base per physical dimension.

Everything the constraint solver sees is in base units, so '3 months' and '90
days' are the same number before Z3 ever runs. The month=30 / year=365
approximation is wrong on a calendar and right here: retention and threshold
rules are authored in round units and we are reasoning about their logical
relationship, not scheduling a cron. Unknown units raise -- a silently
mis-normalized quantity is a wrong contradiction verdict waiting to happen.
"""
from __future__ import annotations

# unit -> (dimension, factor to base). Base units: duration=day, rate=per_second,
# money=major currency unit, ratio=fraction.
_UNITS: dict[str, tuple[str, float]] = {
    # duration (base: day)
    "day": ("duration", 1.0), "days": ("duration", 1.0),
    "week": ("duration", 7.0), "weeks": ("duration", 7.0),
    "month": ("duration", 30.0), "months": ("duration", 30.0),
    "year": ("duration", 365.0), "years": ("duration", 365.0),
    # rate (base: per second)
    "rps": ("rate", 1.0), "per_second": ("rate", 1.0),
    "rpm": ("rate", 1.0 / 60.0), "per_minute": ("rate", 1.0 / 60.0),
    "rph": ("rate", 1.0 / 3600.0), "per_hour": ("rate", 1.0 / 3600.0),
    # money (base: major unit)
    "usd": ("money", 1.0), "dollars": ("money", 1.0), "eur": ("money", 1.0),
    # dimensionless count
    "count": ("count", 1.0), "requests": ("count", 1.0),
}


class UnknownUnit(ValueError):
    pass


def normalize(magnitude: float, unit: str) -> tuple[float, str]:
    """Return (base_magnitude, dimension). Raises on unknown units."""
    u = unit.lower()
    if u not in _UNITS:
        raise UnknownUnit(f"unknown unit {unit!r}; add it to units._UNITS deliberately")
    dim, factor = _UNITS[u]
    return magnitude * factor, dim


def dimension_of(unit: str) -> str:
    u = unit.lower()
    if u not in _UNITS:
        raise UnknownUnit(f"unknown unit {unit!r}")
    return _UNITS[u][0]
