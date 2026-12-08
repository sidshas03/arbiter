from dataclasses import replace
from datetime import date

import pytest

from arbiter.core.config import Config
from arbiter.core.engine import Engine
from arbiter.core.errors import SchemaVersionError
from arbiter.core.ir import Quantity
from arbiter.core.persistence import ClaimJournal, open_kb

PROG = """
concept logs aka access_logs ;
authority eu overrides global when jurisdiction = EU ;
claim A: retention_window of logs >= 30 days authority eu ;
claim B: retention_window of logs <= 90 days authority global ;
"""


def _seed(tmp_path):
    src = tmp_path / "rules.arb"
    src.write_text(PROG)
    return src


def test_seed_then_hydrate_gives_identical_decisions(tmp_path):
    src = _seed(tmp_path)
    cfg = Config(db_path=tmp_path / "kb.db")

    kb1 = open_kb(cfg, src)                 # builds from source, seeds the journal
    d1 = Engine(kb1).ask("logs", "retention_window")

    kb2 = open_kb(cfg, src)                 # journal is populated -> hydrate, ignore source
    d2 = Engine(kb2).ask("logs", "retention_window")

    assert d1.outcome == d2.outcome
    assert d1.answer == d2.answer
    assert d1.snapshot_hash == d2.snapshot_hash
    # the override graph survived the round-trip
    assert kb2.authority.dominates("eu", "global", {"jurisdiction": "EU"})
    assert not kb2.authority.dominates("eu", "global", {"jurisdiction": "US"})


def test_correction_is_durable(tmp_path):
    src = _seed(tmp_path)
    cfg = Config(db_path=tmp_path / "kb.db")

    kb = open_kb(cfg, src)
    old = kb.claims["A"]
    new = replace(old, claim_id="A2", value=Quantity.of(60, "days"))
    kb.correct("A", new, date(2026, 1, 1))

    reopened = open_kb(cfg, src)
    assert "A2" in reopened.claims
    assert reopened.claims["A2"].value.magnitude == 60
    # the superseded version had its transaction-time window closed
    assert reopened.claims["A"].temporal.tx_to == date(2026, 1, 1)


def test_in_memory_config_does_not_create_a_file(tmp_path):
    src = _seed(tmp_path)
    kb = open_kb(Config(db_path=None), src)
    assert kb.claims
    assert not (tmp_path / "kb.db").exists()


def test_schema_version_mismatch_is_loud(tmp_path):
    db = tmp_path / "kb.db"
    ClaimJournal(db).close()

    import sqlite3
    con = sqlite3.connect(db)
    con.execute("UPDATE meta SET value='999' WHERE key='schema_version'")
    con.commit()
    con.close()

    with pytest.raises(SchemaVersionError):
        ClaimJournal(db)
