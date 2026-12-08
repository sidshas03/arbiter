"""API authentication and rate limiting, standard library only.

Deliberately no third-party auth dependency. A key is a random URL-safe token
shown to the operator exactly once; only its SHA-256 hash is stored, so a leaked
database does not leak usable keys. Verification hashes the presented token and
looks the hash up — constant work, no plaintext at rest.

Rate limiting is a per-caller token bucket (by API key when present, else client
address). Both are process-local: correct for a single service instance, and the
honest limit is that multiple instances would each keep their own bucket. For
real multi-instance limiting you put a shared store (Redis) behind the same
RateLimiter interface; that is called out in the deploy docs.
"""
from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS api_keys (
    key_hash   TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    active     INTEGER NOT NULL DEFAULT 1
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthStore:
    """SQLite-backed API-key store. Stores key hashes, never plaintext."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        with self._lock, self._conn:
            self._conn.executescript(_SCHEMA)

    def create(self, name: str) -> str:
        """Mint a key, store its hash, and return the plaintext token ONCE."""
        token = secrets.token_urlsafe(32)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO api_keys(key_hash, name, created_at, active) VALUES (?, ?, ?, 1)",
                (_hash(token), name, _now()))
        return token

    def verify(self, token: str | None) -> dict | None:
        """Return the key record for a valid, active token, else None."""
        if not token:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT name, created_at, active FROM api_keys WHERE key_hash = ?",
                (_hash(token),)).fetchone()
        if row is None or not row["active"]:
            return None
        return {"name": row["name"], "created_at": row["created_at"]}

    def list_keys(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, created_at, active FROM api_keys ORDER BY created_at").fetchall()
        return [{"name": r["name"], "created_at": r["created_at"], "active": bool(r["active"])}
                for r in rows]

    def revoke(self, name: str) -> int:
        """Deactivate every key with this name; returns how many were affected."""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE api_keys SET active = 0 WHERE name = ? AND active = 1", (name,))
            return cur.rowcount

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class RateLimiter:
    """Per-caller token bucket. capacity == requests per minute; 0 disables it."""

    def __init__(self, rpm: int):
        self.capacity = float(rpm)
        self.refill_per_sec = rpm / 60.0
        self._state: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.capacity > 0

    def allow(self, key: str, *, now: float | None = None) -> bool:
        if not self.enabled:
            return True
        now = time.monotonic() if now is None else now
        with self._lock:
            tokens, last = self._state.get(key, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.refill_per_sec)
            if tokens >= 1.0:
                self._state[key] = (tokens - 1.0, now)
                return True
            self._state[key] = (tokens, now)
            return False


def bearer_token(headers: Mapping[str, str]) -> str | None:
    """Pull a token from 'Authorization: Bearer <t>' or 'X-API-Key: <t>'."""
    auth = headers.get("authorization")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return headers.get("x-api-key")
