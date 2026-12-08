"""The storage seam: any backend satisfying the StorageBackend contract can
back the KB, open_kb picks one by config, and database_url routes to Postgres.

These run without Postgres. The Postgres backend's own behaviour is in
tests/test_postgres.py, gated on ARBITER_TEST_DATABASE_URL.
"""
from __future__ import annotations

from importlib.resources import files

import pytest

from arbiter.core.config import Config
from arbiter.core.errors import StorageError
from arbiter.core.persistence import ClaimJournal, StorageBackend, open_kb

_SRC = str(files("arbiter").joinpath("data/nara_grs.csv"))


def test_claimjournal_satisfies_the_backend_contract(tmp_path):
    j = ClaimJournal(tmp_path / "k.db")
    try:
        assert isinstance(j, StorageBackend)
    finally:
        j.close()


def test_a_minimal_non_sqlite_backend_also_satisfies_it():
    class FakeBackend:
        SCHEMA_VERSION = 1

        def is_empty(self): return True
        def seed(self, kb): ...
        def hydrate(self): ...
        def on_add(self, claim): ...
        def on_correct(self, old_id, tx_to, new_claim): ...
        def close(self): ...

    # runtime_checkable Protocol: the seam is structural, not SQLite-specific.
    assert isinstance(FakeBackend(), StorageBackend)


def test_open_kb_is_in_memory_with_no_backend_configured():
    kb = open_kb(Config(), _SRC)
    assert len(kb.claims) > 0
    assert getattr(kb, "_journal", None) is None  # nothing durable bound


def test_open_kb_seeds_then_hydrates_sqlite(tmp_path):
    cfg = Config(db_path=tmp_path / "k.db")
    first = open_kb(cfg, _SRC)
    n = len(first.claims)
    assert n > 0
    second = open_kb(cfg, _SRC)       # journal now populated -> hydrate path
    assert len(second.claims) == n


def test_database_url_routes_to_the_postgres_backend():
    # psycopg/Postgres are absent here, so routing to the backend surfaces a
    # StorageError -- which is the proof that database_url selects arbiter.core.pg
    # rather than the SQLite journal.
    cfg = Config(database_url="postgresql://127.0.0.1:1/does-not-exist")
    with pytest.raises(StorageError):
        open_kb(cfg, _SRC)
