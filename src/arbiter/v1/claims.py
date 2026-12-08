"""Extract every asserted claim for an attribute, with provenance.

Deliberately regex + sentence-scoped context, not an LLM extractor. For a fixed
set of operational attributes the patterns are stable and, more importantly,
auditable and deterministic: the same corpus always yields the same claims, and
a reviewer can see exactly which span produced a value. The real cost is recall
on phrasings we didn't anticipate -- and that cost is the safe direction. A
claim we fail to extract is simply absent (we never assert that position); a
hallucinated claim would be the dangerous failure, so the design biases hard
against it.

Two things here are more than a toy:
  - we extract ALL matches in a doc, not the first, so a doc stating two values
    (an error worth surfacing) isn't silently reduced to one;
  - context is checked per sentence, so a duration in a runbook ("escalate after
    10 minutes") or a stray "flags default to off" doesn't get mistaken for a
    retention window or a rollout status.
"""
from __future__ import annotations

import re
from collections.abc import Callable

from . import normalize
from .models import Claim, Doc

ATTRIBUTES = ["rate_limit", "retention_window", "approval_threshold", "rollout_status"]

_QUERY_ROUTES = [
    (re.compile(r"rate.?limit|requests? per|throttl|\brps\b", re.I), "rate_limit"),
    (re.compile(r"retention|retain|how long.*(keep|store)|purge|delete[d]? after", re.I), "retention_window"),
    (re.compile(r"approval|approve|sign.?off|authoriz|threshold", re.I), "approval_threshold"),
    (re.compile(r"roll.?out|launch status|general(ly)? available|\bga\b|beta|canary|in production", re.I),
     "rollout_status"),
]

# Sentence = run of text with no period or newline. Crude, but invoices and
# runbooks aren't prose; it gives tight, quotable evidence windows.
_SENTENCE_RX = re.compile(r"[^.\n]+")

_RETENTION_CTX = re.compile(r"retention|retain|purge|delete[d]?\b|kept for|stored? for|keep .*(data|records|pii)", re.I)
_APPROVAL_CTX = re.compile(r"approv|sign.?off|authoriz", re.I)
_ROLLOUT_CTX = re.compile(r"roll.?out|launch|general(ly)? available|availability", re.I)

_RATE_RX = re.compile(r"(\d[\d,]*)\s*(?:requests?|reqs?|calls?)?\s*(?:per|/)\s*"
                      r"(second|sec|s|minute|min|hour|hr|h)\b", re.I)
_RATE_RPS_RX = re.compile(r"(\d[\d,]*)\s*rps\b", re.I)
_DURATION_RX = re.compile(r"(\d[\d,]*)\s*(day|days|week|weeks|month|months|year|years)\b", re.I)
_MONEY_RX = re.compile(r"\$\s?(\d[\d,]*)")
_STATUS_RX = re.compile(
    r"\b(generally available|general availability|ga|enabled|live|in production|"
    r"beta|canary|limited|partial|disabled|rolled back|reverted|not enabled|off)\b", re.I)


def attributes_for_query(query: str) -> list[str]:
    out: list[str] = []
    for rx, attr in _QUERY_ROUTES:
        if rx.search(query) and attr not in out:
            out.append(attr)
    return out


def _int(s: str) -> int:
    return int(s.replace(",", ""))


def _sentences(body: str):
    for m in _SENTENCE_RX.finditer(body):
        text = m.group(0)
        if text.strip():
            yield text, m.start()


def _rate_claims(doc: Doc, sent: str, base: int) -> list[Claim]:
    out = []
    for m in _RATE_RX.finditer(sent):
        key, disp, unit = normalize.rate(_int(m.group(1)), m.group(2))
        out.append(_claim(doc, "rate_limit", key, disp, unit, m, base, sent, 0.9))
    for m in _RATE_RPS_RX.finditer(sent):
        key, disp, unit = normalize.rate(_int(m.group(1)), "s")
        out.append(_claim(doc, "rate_limit", key, disp, unit, m, base, sent, 0.9))
    return out


def _retention_claims(doc: Doc, sent: str, base: int) -> list[Claim]:
    if not _RETENTION_CTX.search(sent):
        return []
    out = []
    for m in _DURATION_RX.finditer(sent):
        key, disp, unit = normalize.duration(_int(m.group(1)), m.group(2))
        out.append(_claim(doc, "retention_window", key, disp, unit, m, base, sent, 0.85))
    return out


def _approval_claims(doc: Doc, sent: str, base: int) -> list[Claim]:
    if not _APPROVAL_CTX.search(sent):
        return []
    out = []
    for m in _MONEY_RX.finditer(sent):
        prefix = sent[max(0, m.start() - 40):m.start()]
        comp = normalize.comparator_for(prefix)
        key, disp, unit = normalize.money(_int(m.group(1)), comp)
        # lower confidence when the comparator had to be defaulted: the amount is
        # solid but the rule semantics were inferred, and the reader should know.
        conf = 0.9 if comp != "gte" or "gte" in prefix.lower() or any(
            w in prefix.lower() for w in ("least", "or above")) else 0.75
        out.append(_claim(doc, "approval_threshold", key, disp, unit, m, base, sent, conf))
    return out


def _rollout_claims(doc: Doc, sent: str, base: int) -> list[Claim]:
    if not _ROLLOUT_CTX.search(sent):
        return []
    out = []
    for m in _STATUS_RX.finditer(sent):
        key, disp, unit = normalize.status(m.group(1))
        out.append(_claim(doc, "rollout_status", key, disp, unit, m, base, sent, 0.8))
    return out


_EXTRACTORS: dict[str, Callable] = {
    "rate_limit": _rate_claims,
    "retention_window": _retention_claims,
    "approval_threshold": _approval_claims,
    "rollout_status": _rollout_claims,
}


def _claim(doc, attr, key, disp, unit, m, base, sent, conf) -> Claim:
    span = (base + m.start(), base + m.end())
    return Claim(doc.doc_id, attr, key, disp, unit, span, sent.strip(), conf)


def extract(doc: Doc, attribute: str) -> list[Claim]:
    """All claims for one attribute in one doc, deduped by normalized value.

    Dedup keeps the highest-confidence claim per value so a value restated twice
    in a doc counts once, but two *different* values in one doc are both kept --
    that internal inconsistency is exactly what we want to show, not hide.
    """
    fn = _EXTRACTORS[attribute]
    found: list[Claim] = []
    for sent, base in _sentences(doc.body):
        found.extend(fn(doc, sent, base))

    best: dict[tuple, Claim] = {}
    for c in found:
        cur = best.get(c.value_key)
        if cur is None or c.confidence > cur.confidence:
            best[c.value_key] = c
    return list(best.values())
