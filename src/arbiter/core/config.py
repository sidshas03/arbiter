"""Runtime configuration, resolved once from the environment.

Everything a deployment legitimately needs to tune lives here: the solver's time
budget, where (or whether) claims are persisted, and the input ceilings the API
enforces. It is read from ARBITER_* environment variables with conservative
defaults, validated at construction, and then frozen. The rule the rest of the
codebase follows is simple -- nothing else reads os.environ, so there is exactly
one place to look for "what knob controls this".
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError

_PREFIX = "ARBITER_"

_LOG_LEVELS = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}


@dataclass(frozen=True)
class Config:
    # Per-consistency-check wall-clock budget. Z3 can run a pathological
    # constraint set for a very long time; past this it returns "unknown" and
    # the decision becomes INDETERMINATE rather than hanging a request.
    solver_timeout_ms: int = 5000
    # Upper bound on claims fed to one solver call. A query that pulls in more
    # than this many in-force claims for one (entity, attribute) is almost
    # certainly a corpus-authoring mistake, not a real question.
    max_claims_per_check: int = 1000
    # Where claims are journaled. None keeps the store purely in memory, which
    # is the right default for tests and the read-only demo.
    db_path: Path | None = None
    # API request ceilings -- caps on attacker-controlled input size.
    max_request_edits: int = 256
    max_dsl_bytes: int = 64 * 1024
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        src = os.environ if env is None else env

        def _int(name: str, default: int) -> int:
            raw = src.get(_PREFIX + name)
            if raw is None:
                return default
            try:
                return int(raw)
            except ValueError as exc:
                raise ConfigError(f"{_PREFIX}{name} must be an integer, got {raw!r}") from exc

        db_raw = src.get(_PREFIX + "DB_PATH")
        db_path = Path(db_raw).expanduser() if db_raw else None

        return cls(
            solver_timeout_ms=_int("SOLVER_TIMEOUT_MS", cls.solver_timeout_ms),
            max_claims_per_check=_int("MAX_CLAIMS_PER_CHECK", cls.max_claims_per_check),
            db_path=db_path,
            max_request_edits=_int("MAX_REQUEST_EDITS", cls.max_request_edits),
            max_dsl_bytes=_int("MAX_DSL_BYTES", cls.max_dsl_bytes),
            log_level=src.get(_PREFIX + "LOG_LEVEL", cls.log_level).upper(),
        ).validate()

    def validate(self) -> Config:
        if self.solver_timeout_ms <= 0:
            raise ConfigError(f"solver_timeout_ms must be positive, got {self.solver_timeout_ms}")
        if self.max_claims_per_check <= 0:
            raise ConfigError(f"max_claims_per_check must be positive, got {self.max_claims_per_check}")
        if self.max_request_edits <= 0:
            raise ConfigError(f"max_request_edits must be positive, got {self.max_request_edits}")
        if self.max_dsl_bytes <= 0:
            raise ConfigError(f"max_dsl_bytes must be positive, got {self.max_dsl_bytes}")
        if self.log_level not in _LOG_LEVELS:
            raise ConfigError(f"log_level {self.log_level!r} not in {sorted(_LOG_LEVELS)}")
        return self
