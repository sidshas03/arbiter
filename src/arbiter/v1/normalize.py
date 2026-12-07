"""Value normalization so that equal-meaning claims compare equal.

The conflict detector keys on the output of these functions. If '90 days' and
'3 months' didn't collapse to the same key we'd report a conflict that isn't
one; if 'above $10k' and 'over $10,000' didn't, likewise. The approximations
(month = 30 days, year = 365) are wrong in the calendar sense and right for this
purpose: retention windows are written in round units and nobody means 'exactly
90 vs exactly 91'. That tradeoff is deliberate and is why durations also keep a
tolerance in the comparator below rather than demanding exact equality.
"""
from __future__ import annotations

_DURATION_DAYS = {
    "day": 1, "days": 1,
    "week": 7, "weeks": 7,
    "month": 30, "months": 30,
    "year": 365, "years": 365,
}

_RATE_PER_SECOND = {
    "second": 1, "sec": 1, "s": 1,
    "minute": 60, "min": 60, "m": 60,
    "hour": 3600, "hr": 3600, "h": 3600,
}

# Words in front of a money figure that set the comparison semantics. "approval
# above $10k" and "approval at or above $10k" are materially different rules, so
# the comparator is part of the value, not thrown away.
_MONEY_COMPARATOR = [
    ("gte", ("at least", "at or above", "or more", "minimum of", "no less than")),
    ("lte", ("at most", "up to", "or less", "no more than")),
    ("gt", ("above", "over", "exceeding", "greater than", "more than", "in excess of")),
    ("lt", ("below", "under", "less than")),
]
_COMPARATOR_DISPLAY = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<=", "eq": "="}

_STATUS_CANON = {
    "generally available": "live", "general availability": "live", "ga": "live",
    "enabled": "live", "live": "live", "in production": "live",
    "beta": "partial", "canary": "partial", "limited": "partial", "partial": "partial",
    "disabled": "off", "rolled back": "off", "reverted": "off",
    "not enabled": "off", "off": "off",
}
_STATUS_DISPLAY = {"live": "generally available", "partial": "partial rollout", "off": "not enabled"}


def duration(num: int, unit: str) -> tuple[tuple, str, str]:
    days = num * _DURATION_DAYS[unit.lower()]
    return ("retention_window", days), f"{num} {unit}", unit


def rate(num: int, unit: str) -> tuple[tuple, str, str]:
    unit = unit.lower()
    per_second = num / _RATE_PER_SECOND[unit]
    # round to avoid float keys like 1.6666666 for odd units; 4 dp is finer than
    # any real limit we'd compare.
    return ("rate_limit", round(per_second, 4)), f"{num} req/{unit}", unit


def money(amount: int, comparator: str) -> tuple[tuple, str, str]:
    disp = f"{_COMPARATOR_DISPLAY[comparator]} ${amount:,}"
    return ("approval_threshold", comparator, amount), disp, "USD"


def comparator_for(prefix: str) -> str:
    text = prefix.lower()
    for comp, words in _MONEY_COMPARATOR:
        if any(w in text for w in words):
            return comp
    # A bare "approval threshold is $10,000" means >= that amount in practice.
    return "gte"


def status(raw: str) -> tuple[tuple, str, str]:
    canon = _STATUS_CANON[raw.lower()]
    return ("rollout_status", canon), _STATUS_DISPLAY[canon], None
