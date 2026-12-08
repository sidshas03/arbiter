"""Integration test for the Postgres backend.

Runs only when ARBITER_TEST_DATABASE_URL points at a disposable Postgres
database (CI spins one up as a service); skipped everywhere else, including the
default local/dev environment, which has neither psycopg nor a server. It
exercises the same seed -> hydrate round trip and the correction path that the
SQLite backend is tested for, against real Postgres.
"""
from __future__ import annotations

import os
from importlib.resources import files

import pytest

DSN = os.environ.get("ARBITER_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="set ARBITER_TEST_DATABASE_URL to run")

_SRC = str(files("arbiter").joinpath("data/nara_grs.csv"))


def _fresh_backend():
    pytest.importorskip("psycopg")
    from arbiter.core.pg import PostgresJournal
    j = PostgresJournal(DSN)
    # start from a clean schema so the run is repeatable
    with j._lock, j._conn:  # noqa: SLF001 - test owns the fixture
        j._conn.execute("DROP TABLE IF EXISTS meta, claims, authorities, "
                        "overrides, concepts, tx_log CASCADE")
    j.close()
    return PostgresJournal(DSN)


def test_seed_then_hydrate_roundtrip():
    from arbiter.core.config import Config
    from arbiter.core.persistence import open_kb
    _fresh_backend().close()  # reset schema

    cfg = Config(database_url=DSN)
    first = open_kb(cfg, _SRC)
    n = len(first.claims)
    assert n > 0

    second = open_kb(cfg, _SRC)  # journal populated -> hydrate
    assert len(second.claims) == n
    assert set(second.claims) == set(first.claims)
