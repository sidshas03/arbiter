from arbiter.cli import main


def test_cli_exit_code_signals_conflict(capsys):
    # a live conflict should be machine-detectable via exit code, not text parsing
    code = main(["--query", "pii retention window after account closure", "--as-of", "2024-08-01"])  # noqa: F841
    out = capsys.readouterr().out
    assert code == 2
    assert "CONFLICT" in out


def test_cli_clean_query_exit_zero(capsys):
    code = main(["--query", "refund approval threshold", "--as-of", "2024-08-01"])
    assert code == 0
    assert "> $10,000" in capsys.readouterr().out


def test_cli_json_is_wellformed(capsys):
    import json
    main(["--json", "--query", "api rate limit", "--as-of", "2024-08-01"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["resolutions"][0]["attribute"] == "rate_limit"
    assert payload["resolutions"][0]["answer"] == "200 req/second"
