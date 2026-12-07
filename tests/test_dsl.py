import pytest

from arbiter.core.dsl import DSLError, parse


def test_parses_all_three_statement_kinds():
    prog = parse("""
        concept customer_data aka consumer_records ;
        authority eu_compliance overrides global_ops when jurisdiction = EU ;
        claim R1: retention_window of customer_data <= 90 days
            authority global_ops valid from 2024-01-01 ;
    """)
    assert len(prog.concepts) == 1 and prog.concepts[0][0] == "customer_data"
    assert prog.overrides == [("eu_compliance", "global_ops", {"jurisdiction": {"EU"}})]
    assert len(prog.claims) == 1 and prog.claims[0].value.base == 90.0


def test_unknown_unit_is_rejected_at_compile_time():
    with pytest.raises(DSLError):
        parse("claim X: retention_window of d <= 5 fortnights authority a ;")


def test_categorical_rejects_ordering_operator():
    with pytest.raises(DSLError):
        parse("claim X: rollout_status of f <= live authority a ;")


def test_claim_requires_authority():
    with pytest.raises(DSLError):
        parse("claim X: retention_window of d <= 5 days ;")


def test_duplicate_claim_ids_rejected():
    with pytest.raises(DSLError):
        parse("""claim X: retention_window of d <= 5 days authority a ;
                 claim X: retention_window of d <= 6 days authority a ;""")


def test_empty_valid_interval_rejected():
    with pytest.raises(DSLError):
        parse("""claim X: retention_window of d <= 5 days authority a
                 valid from 2025-01-01 to 2024-01-01 ;""")


def test_evidence_hash_tracks_wording():
    a = parse('claim X: retention_window of d <= 5 days authority a evidence "one" ;').claims[0]
    b = parse('claim X: retention_window of d <= 5 days authority a evidence "two" ;').claims[0]
    assert a.evidence_hash != b.evidence_hash
