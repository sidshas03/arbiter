"""Shared pytest/Hypothesis configuration.

Hypothesis enforces a per-example wall-clock deadline (200ms by default). Our
property tests assert *logical* invariants -- solver soundness and bitemporal
membership -- not latency, so on a slow or loaded machine an example that stalls
on I/O or GC turns a correct result into a spurious failure. We disable the
deadline and fix the example budget so the suite is reproducible regardless of
host speed. Guarded so the suite still collects when the optional `hypothesis`
dependency is absent.
"""
from __future__ import annotations

try:
    from hypothesis import HealthCheck, settings
except ImportError:  # hypothesis is an optional dev extra
    pass
else:
    settings.register_profile(
        "arbiter",
        deadline=None,
        max_examples=200,
        suppress_health_check=[HealthCheck.too_slow],
    )
    settings.load_profile("arbiter")
