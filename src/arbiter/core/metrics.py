"""A dependency-free, in-process metrics registry.

Just enough to answer the three questions an operator actually asks of this
service -- how many decisions by outcome, how long the solver takes, how often
it times out -- without pulling prometheus_client into the core package. The
exposition format IS Prometheus text, so a real scrape target is a drop-in later
and dashboards built against this keep working.

Scope is honest: counters and histograms are per-process and reset on restart.
That is the right granularity for a single service instance; aggregation across
instances is the scrape layer's job, not this module's.
"""
from __future__ import annotations

import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

_Labels = tuple[tuple[str, str], ...]


def _key(labels: Mapping[str, str] | None) -> _Labels:
    if not labels:
        return ()
    return tuple(sorted(labels.items()))


def _render_labels(key: _Labels) -> str:
    if not key:
        return ""
    inner = ",".join(f'{k}="{_escape(v)}"' for k, v in key)
    return "{" + inner + "}"


def _escape(v: str) -> str:
    return v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


class Counter:
    def __init__(self, name: str, help_: str):
        self.name = name
        self.help = help_
        self._values: dict[_Labels, float] = {}
        self._lock = threading.Lock()

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        key = _key(labels)
        with self._lock:
            self._values[key] = self._values.get(key, 0.0) + amount

    def value(self, **labels: str) -> float:
        with self._lock:
            return self._values.get(_key(labels), 0.0)

    def _lines(self) -> Iterator[str]:
        yield f"# HELP {self.name} {self.help}"
        yield f"# TYPE {self.name} counter"
        with self._lock:
            items = sorted(self._values.items())
        if not items:
            yield f"{self.name} 0"
        for key, val in items:
            yield f"{self.name}{_render_labels(key)} {val}"


# Default buckets in seconds: sub-millisecond solver calls up to multi-second
# pathological ones, which is the range Z3 actually spans on this corpus.
_DEFAULT_BUCKETS = (0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0, 5.0)


class Histogram:
    def __init__(self, name: str, help_: str, buckets: tuple[float, ...] = _DEFAULT_BUCKETS):
        self.name = name
        self.help = help_
        self.buckets = buckets
        self._counts: dict[_Labels, list[int]] = {}
        self._sum: dict[_Labels, float] = {}
        self._total: dict[_Labels, int] = {}
        self._lock = threading.Lock()

    def observe(self, seconds: float, **labels: str) -> None:
        key = _key(labels)
        with self._lock:
            counts = self._counts.setdefault(key, [0] * len(self.buckets))
            for i, edge in enumerate(self.buckets):
                if seconds <= edge:
                    counts[i] += 1
            self._sum[key] = self._sum.get(key, 0.0) + seconds
            self._total[key] = self._total.get(key, 0) + 1

    @contextmanager
    def time(self, **labels: str) -> Iterator[None]:
        start = time.perf_counter()
        try:
            yield
        finally:
            self.observe(time.perf_counter() - start, **labels)

    def _lines(self) -> Iterator[str]:
        yield f"# HELP {self.name} {self.help}"
        yield f"# TYPE {self.name} histogram"
        with self._lock:
            keys = sorted(self._counts)
            snap = {k: (list(self._counts[k]), self._sum[k], self._total[k]) for k in keys}
        for key in keys:
            counts, total_sum, total_n = snap[key]
            base = dict(key)
            for edge, cumulative in zip(self.buckets, counts, strict=True):
                lab = _render_labels(_key({**base, "le": _fmt(edge)}))
                yield f"{self.name}_bucket{lab} {cumulative}"
            inf_lab = _render_labels(_key({**base, "le": "+Inf"}))
            yield f"{self.name}_bucket{inf_lab} {total_n}"
            yield f"{self.name}_sum{_render_labels(key)} {total_sum}"
            yield f"{self.name}_count{_render_labels(key)} {total_n}"


def _fmt(edge: float) -> str:
    return f"{edge:g}"


class Registry:
    def __init__(self) -> None:
        self._metrics: list[Counter | Histogram] = []

    def counter(self, name: str, help_: str) -> Counter:
        c = Counter(name, help_)
        self._metrics.append(c)
        return c

    def histogram(self, name: str, help_: str) -> Histogram:
        h = Histogram(name, help_)
        self._metrics.append(h)
        return h

    def render(self) -> str:
        out: list[str] = []
        for m in self._metrics:
            out.extend(m._lines())
        return "\n".join(out) + "\n"


# The process-wide registry and the handful of series we actually record.
REGISTRY = Registry()
DECISIONS = REGISTRY.counter("arbiter_decisions_total", "Decisions produced, by outcome.")
DECISION_SECONDS = REGISTRY.histogram("arbiter_decision_seconds", "Wall-clock time per decision.")
SOLVER_CHECKS = REGISTRY.counter("arbiter_solver_checks_total", "Consistency checks run.")
SOLVER_TIMEOUTS = REGISTRY.counter("arbiter_solver_timeouts_total", "Checks the solver left undecided.")
SOLVER_SECONDS = REGISTRY.histogram("arbiter_solver_seconds", "Wall-clock time per solver check.")
JOURNAL_WRITES = REGISTRY.counter("arbiter_journal_writes_total", "Durable writes, by kind.")
