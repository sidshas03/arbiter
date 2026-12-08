"""Runtime configuration, resolved once from the environment.

Everything a deployment legitimately needs to tune lives here: the solver's time
budget, where (or whether) claims are persisted, the input ceilings the API
enforces, and the authentication / rate-limit posture. It is read from ARBITER_*
environment variables with conservative defaults, validated at construction, and
then frozen. The rule the rest of the codebase follows is simple -- nothing else
reads os.environ, so there is exactly one place to look for "what knob controls
this".
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError

_PREFIX = "ARBITER_"

_LOG_LEVELS = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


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
    # is the right default for tests and the read-only demo. A deployment sets
    # ARBITER_DB_PATH (the Docker image does) to get a durable system of record.
    db_path: Path | None = None
    # A networked database URL (e.g. postgresql://user:pw@host/db). When set
    # it replaces db_path as the system of record (see arbiter.core.pg) and
    # enables multi-process writers. Mutually exclusive with db_path.
    database_url: str | None = None
    # API request ceilings -- caps on attacker-controlled input size.
    max_request_edits: int = 256
    max_dsl_bytes: int = 64 * 1024
    log_level: str = "INFO"
    # --- API security posture ------------------------------------------------
    # When True, the write/compute endpoints require a valid API key. Off by
    # default so the local demo and the test suite stay open; the deployment
    # turns it on (ARBITER_REQUIRE_AUTH=1) together with a key database.
    require_auth: bool = False
    # Where API-key hashes live. Defaults to a file next to the claim DB, or an
    # explicit ARBITER_AUTH_DB_PATH. Required in practice when require_auth.
    auth_db_path: Path | None = None
    # Token-bucket ceiling, requests per minute per caller. 0 disables it.
    rate_limit_rpm: int = 0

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

        def _bool(name: str, default: bool) -> bool:
            raw = src.get(_PREFIX + name)
            if raw is None:
                return default
            low = raw.strip().lower()
            if low in _TRUE:
                return True
            if low in _FALSE:
                return False
            raise ConfigError(f"{_PREFIX}{name} must be a boolean, got {raw!r}")

        def _path(name: str) -> Path | None:
            raw = src.get(_PREFIX + name)
            return Path(raw).expanduser() if raw else None

        return cls(
            solver_timeout_ms=_int("SOLVER_TIMEOUT_MS", cls.solver_timeout_ms),
            max_claims_per_check=_int("MAX_CLAIMS_PER_CHECK", cls.max_claims_per_check),
            db_path=_path("DB_PATH"),
            database_url=src.get(_PREFIX + "DATABASE_URL"),
            max_request_edits=_int("MAX_REQUEST_EDITS", cls.max_request_edits),
            max_dsl_bytes=_int("MAX_DSL_BYTES", cls.max_dsl_bytes),
            log_level=src.get(_PREFIX + "LOG_LEVEL", cls.log_level).upper(),
            require_auth=_bool("REQUIRE_AUTH", cls.require_auth),
            auth_db_path=_path("AUTH_DB_PATH"),
            rate_limit_rpm=_int("RATE_LIMIT_RPM", cls.rate_limit_rpm),
        ).validate()

    def resolved_auth_db_path(self) -> Path | None:
        """Where the key store should live: the explicit path, else a file
        beside the claim DB. None only when neither is set (in-memory demo)."""
        if self.auth_db_path is not None:
            return self.auth_db_path
        if self.db_path is not None:
            return self.db_path.with_name(self.db_path.stem + "-auth.db")
        return None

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
        if self.rate_limit_rpm < 0:
            raise ConfigError(f"rate_limit_rpm must be >= 0, got {self.rate_limit_rpm}")
        if self.database_url and self.db_path is not None:
            raise ConfigError("set either db_path or database_url, not both")
        if self.require_auth and self.resolved_auth_db_path() is None:
            raise ConfigError("require_auth is set but no auth_db_path/db_path is configured")
        return self
