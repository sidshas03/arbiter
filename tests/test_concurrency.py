"""Regression test for the Z3 thread-safety crash.

Z3's global context is not thread-safe; before the solver lock, concurrent
checks aborted the interpreter (_PyThreadState_Attach fatal error) under
FastAPI's threadpool. This drives check() from several threads at once. If the
lock were removed the interpreter would abort and take the test process with it,
so a green run here is the guarantee.
"""
from __future__ import annotations

import threading

from arbiter.core import constraints
from arbiter.core.dsl import parse

# A consistent duration set (3y <= v <= 7y) and a contradictory one (>=7, <=3).
_CONSISTENT = parse(
    "claim c1: retention_window of e >= 3 years authority nara_grs ; "
    "claim c2: retention_window of e <= 7 years authority nara_grs ;"
).claims
_CONFLICT = parse(
    "claim d1: retention_window of e >= 7 years authority nara_grs ; "
    "claim d2: retention_window of e <= 3 years authority nara_grs ;"
).claims


def test_concurrent_checks_do_not_crash_and_stay_correct():
    errors: list[BaseException] = []
    consistent_seen: list[bool] = []
    conflict_seen: list[bool] = []

    def worker() -> None:
        try:
            for _ in range(40):
                consistent_seen.append(constraints.check(_CONSISTENT, timeout_ms=2000).consistent)
                conflict_seen.append(constraints.check(_CONFLICT, timeout_ms=2000).consistent)
        except BaseException as exc:  # noqa: BLE001 -- surface any thread failure
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"solver raised under concurrency: {errors[:3]}"
    assert consistent_seen and all(consistent_seen)      # 3y..7y always satisfiable
    assert conflict_seen and not any(conflict_seen)      # >=7 and <=3 never satisfiable
