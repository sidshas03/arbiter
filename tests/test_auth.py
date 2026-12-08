"""API-key store, rate limiter, and the HTTP security gate."""
from __future__ import annotations

from pathlib import Path

import pytest

from arbiter.core.auth import AuthStore, RateLimiter, bearer_token

# --- key store --------------------------------------------------------------

def test_create_then_verify(tmp_path):
    store = AuthStore(tmp_path / "keys.db")
    token = store.create("ci")
    rec = store.verify(token)
    assert rec is not None and rec["name"] == "ci"
    assert store.verify("not-a-key") is None
    assert store.verify(None) is None
    store.close()


def test_token_is_never_stored_in_plaintext(tmp_path):
    p = tmp_path / "keys.db"
    store = AuthStore(p)
    token = store.create("secret")
    store.close()
    # The raw DB file must not contain the issued token anywhere.
    assert token.encode("utf-8") not in Path(p).read_bytes()


def test_revoke_is_idempotent(tmp_path):
    store = AuthStore(tmp_path / "keys.db")
    token = store.create("temp")
    assert store.verify(token) is not None
    assert store.revoke("temp") == 1
    assert store.verify(token) is None
    assert store.revoke("temp") == 0  # already inactive
    store.close()


def test_list_keys_reports_state(tmp_path):
    store = AuthStore(tmp_path / "keys.db")
    store.create("a")
    store.create("b")
    store.revoke("b")
    by_name = {r["name"]: r for r in store.list_keys()}
    assert by_name["a"]["active"] is True
    assert by_name["b"]["active"] is False
    store.close()


def test_distinct_tokens_each_create(tmp_path):
    store = AuthStore(tmp_path / "keys.db")
    assert store.create("x") != store.create("x")
    store.close()


# --- rate limiter -----------------------------------------------------------

def test_rate_limiter_zero_disables():
    rl = RateLimiter(0)
    assert not rl.enabled
    assert all(rl.allow("c", now=0.0) for _ in range(10_000))


def test_rate_limiter_drains_and_refills():
    rl = RateLimiter(60)  # capacity 60, 1 token/sec
    assert sum(rl.allow("c", now=0.0) for _ in range(60)) == 60
    assert rl.allow("c", now=0.0) is False          # bucket empty
    assert rl.allow("c", now=1.0) is True            # one token refilled
    assert rl.allow("c", now=1.0) is False           # and spent


def test_rate_limiter_is_per_caller():
    rl = RateLimiter(1)
    assert rl.allow("a", now=0.0) is True
    assert rl.allow("a", now=0.0) is False
    assert rl.allow("b", now=0.0) is True            # independent bucket


def test_rate_limiter_never_exceeds_capacity():
    rl = RateLimiter(5)
    # Idle a long time, then burst: at most `capacity` should pass at once.
    assert sum(rl.allow("c", now=10_000.0) for _ in range(100)) == 5


# --- header parsing ---------------------------------------------------------

def test_bearer_token_sources():
    assert bearer_token({"authorization": "Bearer abc"}) == "abc"
    assert bearer_token({"authorization": "bearer xyz"}) == "xyz"   # case-insensitive scheme
    assert bearer_token({"x-api-key": "k"}) == "k"
    assert bearer_token({}) is None
    assert bearer_token({"authorization": "Basic nope"}) is None


# --- HTTP gate (needs the web extra; skipped otherwise) ---------------------

def _testclient(config):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from arbiter.web.app import create_app
    return TestClient(create_app(config=config))


def test_protected_endpoints_require_key(tmp_path):
    from arbiter.core.config import Config
    authdb = tmp_path / "keys.db"
    store = AuthStore(authdb)
    token = store.create("test")
    store.close()
    client = _testclient(Config(require_auth=True, auth_db_path=authdb).validate())

    assert client.get("/api/health").status_code == 200          # open
    body = {"entity": "grs_3_2_020", "attribute": "retention_window"}
    assert client.post("/api/ask", json=body).status_code == 401  # no key
    ok = client.post("/api/ask", json=body,
                     headers={"Authorization": f"Bearer {token}"})
    assert ok.status_code == 200
    assert ok.json()["entity"] == "grs_3_2_020"


def test_rate_limit_returns_429():
    from arbiter.core.config import Config
    client = _testclient(Config(rate_limit_rpm=1).validate())
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/health").status_code == 429
