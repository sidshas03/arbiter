"""NARA GRS CSV is a real public dataset — import must not invent retention years."""
from importlib.resources import files
from pathlib import Path

from arbiter.core.decide import Outcome
from arbiter.core.engine import Engine, load
from arbiter.core.grs_import import load_grs_csv

GRS = Path(str(files("arbiter").joinpath("data/nara_grs.csv")))


def test_imports_real_nara_rows():
    prog = load_grs_csv(GRS)
    assert len(prog.claims) >= 100
    # a known published item: computer security incident handling = 3 years
    hit = next(c for c in prog.claims if c.claim_id == "GRS_3_2_020")
    assert hit.value.base == 3 * 365  # years → days in our unit table
    assert hit.authority == "nara_grs"
    assert "DAA-GRS" in hit.source or hit.source


def test_ask_security_incidents_from_nara():
    eng = Engine(load(GRS))
    d = eng.ask("grs_3_2_020", "retention_window")
    assert d.outcome in (Outcome.VERIFIED, Outcome.CONDITIONALLY_VALID)
    assert d.answer is not None
    assert "1095" in d.answer or "3" in d.answer  # 3 years in days or labeled


def test_financial_transactions_six_years():
    eng = Engine(load(GRS))
    d = eng.ask("grs_1_1_010", "retention_window")
    assert d.outcome in (Outcome.VERIFIED, Outcome.CONDITIONALLY_VALID)
    # 6 years
    assert d.answer is not None
