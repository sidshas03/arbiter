import pytest

from arbiter.core.config import Config
from arbiter.core.errors import ConfigError


def test_defaults_are_valid():
    c = Config()
    assert c.solver_timeout_ms > 0
    assert c.db_path is None
    assert c.validate() is c


def test_from_env_parses_values(tmp_path):
    db = tmp_path / "kb.db"
    c = Config.from_env({
        "ARBITER_SOLVER_TIMEOUT_MS": "1234",
        "ARBITER_DB_PATH": str(db),
        "ARBITER_LOG_LEVEL": "debug",
        "ARBITER_MAX_REQUEST_EDITS": "5",
    })
    assert c.solver_timeout_ms == 1234
    assert c.db_path == db
    assert c.log_level == "DEBUG"
    assert c.max_request_edits == 5


def test_from_env_empty_uses_defaults():
    c = Config.from_env({})
    assert c == Config()


def test_non_integer_env_is_rejected():
    with pytest.raises(ConfigError):
        Config.from_env({"ARBITER_SOLVER_TIMEOUT_MS": "soon"})


def test_nonpositive_budget_is_rejected():
    with pytest.raises(ConfigError):
        Config(solver_timeout_ms=0).validate()


def test_unknown_log_level_is_rejected():
    with pytest.raises(ConfigError):
        Config.from_env({"ARBITER_LOG_LEVEL": "verbose"})
