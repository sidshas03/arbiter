"""API-surface tests: health, metrics exposition, input ceilings, error envelope.

Needs the web extra plus httpx (FastAPI's TestClient transport), so the whole
module skips when either is absent -- the core suite does not depend on them.
"""
import pytest

pytest.importorskip("httpx")
pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from arbiter.core.config import Config  # noqa: E402
from arbiter.web.app import create_app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    return TestClient(create_app(config=Config(db_path=None)))


def test_health_reports_in_memory(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["durable"] is False
    assert body["claims"] > 0


def test_metrics_endpoint_renders_prometheus_text(client):
    client.post("/api/ask", json={"entity": "grs_3_2_020", "attribute": "retention_window"})
    r = client.get("/api/metrics")
    assert r.status_code == 200
    assert "arbiter_decisions_total" in r.text
    assert "# TYPE" in r.text


def test_ask_returns_an_outcome(client):
    r = client.post("/api/ask", json={"entity": "grs_3_2_020", "attribute": "retention_window"})
    assert r.status_code == 200
    assert "outcome" in r.json()


def test_too_many_edits_is_rejected():
    c = TestClient(create_app(config=Config(max_request_edits=1)))
    payload = {
        "entity": "grs_3_2_020", "attribute": "retention_window",
        "edits": [{"kind": "remove", "claim_id": "x"}, {"kind": "remove", "claim_id": "y"}],
    }
    r = c.post("/api/ask", json=payload)
    assert r.status_code == 413


def test_bad_proof_payload_is_a_clean_400(client):
    r = client.post("/api/verify", json={"proof": {}})
    assert r.status_code == 400
