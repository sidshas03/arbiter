"""FastAPI app exposing the engine to the single-page demo UI.

Design notes:
- No reasoning lives here. Every endpoint is a thin translation between JSON and
  the core (`decide`, `build`/`verify` proofs, `simulate`). If a rule changes,
  it changes in `core`, not here.
- The server holds one immutable base knowledge base. "Tampering" and what-ifs
  are applied to a *clone* per request (see `_with_edits`), so the demo can show
  a proof failing under edits without ever mutating shared state.
- fastapi/uvicorn are imported lazily by the caller (`create_app`) so the core
  package stays importable without the optional web extra installed.
"""
from __future__ import annotations

import logging
from datetime import date
from importlib.resources import files
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel

from ..core import auth, metrics, persistence
from ..core import counterfactual as cf
from ..core.config import Config
from ..core.decide import Decision
from ..core.dsl import DSLError, parse
from ..core.engine import Engine
from ..core.errors import ArbiterError, StorageError
from ..core.proof import Proof
from ..core.proof import build as build_proof
from ..core.proof import verify as verify_proof
from ..core.store import KnowledgeBase

log = logging.getLogger(__name__)

_DEFAULT_KB = Path(str(files("arbiter").joinpath("data/nara_grs.csv")))


def _static_dir() -> Path:
    # When run from a source checkout, serve the live files so UI edits show up
    # without a reinstall; otherwise fall back to the packaged copy.
    local = Path.cwd() / "src" / "arbiter" / "web" / "static"
    if (local / "index.html").is_file():
        return local
    return Path(str(files("arbiter").joinpath("web/static")))


_STATIC = _static_dir()


# --- request models ---------------------------------------------------------

class EditModel(BaseModel):
    kind: str                       # add | remove | replace
    claim_id: str | None = None
    dsl: str | None = None          # a single DSL claim, for add/replace


class AskModel(BaseModel):
    entity: str
    attribute: str
    context: dict[str, str] = {}
    as_of_valid: str | None = None
    as_of_tx: str | None = None
    edits: list[EditModel] = []     # optional what-if perturbation


class VerifyModel(BaseModel):
    proof: dict[str, Any]
    edits: list[EditModel] = []     # apply before verifying -> demonstrates tamper


# --- serialization ----------------------------------------------------------

def _claim_view(kb: KnowledgeBase, cid: str) -> dict | None:
    c = kb.claims.get(cid)
    if c is None:
        return None
    t = c.temporal
    return {
        "id": c.claim_id,
        "statement": str(c),
        "entity": c.entity,
        "attribute": c.attribute,
        "authority": c.authority,
        "conditions": [str(x) for x in c.conditions],
        "exceptions": [str(x) for x in c.exceptions],
        "valid_from": t.valid_from.isoformat(),
        "valid_to": t.valid_to.isoformat(),
        "source": c.source,
        "evidence_hash": c.evidence_hash,
    }


def _decision_view(kb: KnowledgeBase, d: Decision) -> dict:
    ids = set(d.applicable_ids) | set(d.conflicting_ids) | set(d.excluded) | set(d.defeated.values())
    return {
        "entity": d.entity,
        "attribute": d.attribute,
        "context": d.context,
        "as_of_valid": d.as_of_valid.isoformat(),
        "as_of_tx": d.as_of_tx.isoformat(),
        "outcome": d.outcome.value,
        "abstained": d.abstained,
        "answer": d.answer,
        "reasoning": d.reasoning,
        "applicable": d.applicable_ids,
        "binding": d.binding_ids,
        "conflicting": d.conflicting_ids,
        "defeated": d.defeated,
        "excluded": d.excluded,
        "candidates": d.candidates,
        "snapshot_hash": d.snapshot_hash,
        "claims": {cid: _claim_view(kb, cid) for cid in ids if _claim_view(kb, cid)},
    }


# --- helpers ----------------------------------------------------------------

def _parse_date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(s)
    except ValueError as exc:
        raise HTTPException(400, f"bad date {s!r}: {exc}") from exc


def _to_edits(models: list[EditModel]) -> list[cf.Edit]:
    edits: list[cf.Edit] = []
    for m in models:
        if m.kind in ("add", "replace"):
            if not m.dsl:
                raise HTTPException(400, f"edit kind {m.kind!r} needs a 'dsl' claim")
            try:
                claim = parse(m.dsl).claims[0]
            except (DSLError, IndexError) as exc:
                raise HTTPException(400, f"could not parse edit dsl: {exc}") from exc
            edits.append(cf.Edit(m.kind, claim_id=m.claim_id or claim.claim_id, claim=claim))
        elif m.kind == "remove":
            if not m.claim_id:
                raise HTTPException(400, "edit kind 'remove' needs a 'claim_id'")
            edits.append(cf.Edit("remove", claim_id=m.claim_id))
        else:
            raise HTTPException(400, f"unknown edit kind {m.kind!r}")
    return edits


def _with_edits(kb: KnowledgeBase, models: list[EditModel]) -> KnowledgeBase:
    """A per-request clone with edits applied; the base KB is never touched."""
    clone = KnowledgeBase(authority=kb.authority, ontology=kb.ontology)
    clone.claims = dict(kb.claims)
    for e in _to_edits(models):
        if e.kind == "remove":
            assert e.claim_id is not None
            clone.claims.pop(e.claim_id, None)
        else:  # add | replace
            assert e.claim_id is not None and e.claim is not None
            clone.claims.pop(e.claim_id, None)
            clone.claims[e.claim.claim_id] = e.claim
    return clone


# --- app --------------------------------------------------------------------

def create_app(kb_path: str | Path = _DEFAULT_KB, config: Config | None = None) -> FastAPI:
    config = config or Config.from_env()
    logging.basicConfig(level=config.log_level)
    base = Engine(persistence.open_kb(config, kb_path), config)
    app = FastAPI(title="Arbiter", docs_url="/api/docs", openapi_url="/api/openapi.json")
    durable = config.db_path is not None

    # --- security gate ------------------------------------------------------
    # One HTTP middleware does both rate limiting and authentication so the
    # policy lives in a single place. Rate limiting is keyed by API key when a
    # caller presents one, else by client address. Auth, when enabled, protects
    # the compute/verify endpoints; health, metrics, the KB view and the static
    # UI stay open so liveness probes and the demo work without a key.
    auth_store = None
    if config.require_auth:
        _auth_path = config.resolved_auth_db_path()
        assert _auth_path is not None  # guaranteed by Config.validate()
        auth_store = auth.AuthStore(_auth_path)
    limiter = auth.RateLimiter(config.rate_limit_rpm)
    _PROTECTED = {"/api/ask", "/api/verify"}

    @app.middleware("http")
    async def _gate(request: Request, call_next):
        token = auth.bearer_token(request.headers)
        rl_key = token or (request.client.host if request.client else "anon")
        if not limiter.allow(rl_key):
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": "1"},
                content={"error": {"code": "RateLimited", "message": "too many requests"}},
            )
        protected = config.require_auth and request.url.path in _PROTECTED
        if protected and (auth_store is None or auth_store.verify(token) is None):
            return JSONResponse(
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
                content={"error": {"code": "Unauthorized", "message": "valid API key required"}},
            )
        return await call_next(request)
    log.info("loaded %d claims from %s (durable=%s)", len(base.kb.claims), kb_path, durable)

    @app.exception_handler(ArbiterError)
    def _arbiter_error(request: Request, exc: ArbiterError) -> JSONResponse:
        # Author/operator input errors are the client's to fix (400); a storage
        # failure is ours and may be transient (503). One JSON envelope either way.
        status = 503 if isinstance(exc, StorageError) else 400
        code = type(exc).__name__
        log.warning("%s on %s: %s", code, request.url.path, exc)
        return JSONResponse(status_code=status,
                            content={"error": {"code": code, "message": str(exc)}})

    @app.get("/api/health")
    def health() -> dict:
        return {
            "status": "ok",
            "claims": len(base.kb.claims),
            "durable": durable,
            "schema_version": persistence.ClaimJournal.SCHEMA_VERSION if durable else None,
        }

    @app.get("/api/metrics", response_class=PlainTextResponse)
    def metrics_endpoint() -> str:
        return metrics.REGISTRY.render()

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (_STATIC / "index.html").read_text()

    @app.get("/api/kb")
    def kb() -> dict:
        kb = base.kb
        claims = [_claim_view(kb, cid) for cid in kb.claims]
        concepts = [
            {"canonical": c.canonical, "aliases": sorted(a for a in c.aliases if a != c.canonical)}
            for c in kb.ontology.concepts.values()
        ]
        # Curated clicks into *real* NARA GRS rows (IDs/years from the CSV).
        scenarios = [
            {"t": "IT security incidents (GRS 3.2.020)", "e": "grs_3_2_020", "a": "retention_window"},
            {"t": "system access logs (GRS 3.2.031)", "e": "grs_3_2_031", "a": "retention_window"},
            {"t": "financial transactions (GRS 1.1.010)", "e": "grs_1_1_010", "a": "retention_window"},
            {"t": "employee medical files (GRS 2.7.062)", "e": "grs_2_7_062", "a": "retention_window"},
            {"t": "visitor logs — high security (GRS 5.6.110)", "e": "grs_5_6_110", "a": "retention_window"},
            {"t": "visitor logs — other areas (GRS 5.6.111)", "e": "grs_5_6_111", "a": "retention_window"},
            {"t": "email non-capstone 7y (GRS 6.1.011)", "e": "grs_6_1_011", "a": "retention_window"},
            {"t": "email non-capstone 3y (GRS 6.1.012)", "e": "grs_6_1_012", "a": "retention_window"},
        ]
        return {
            "dataset": "NARA General Records Schedules (machine-implementable CSV, Transmittal 37)",
            "dataset_url": "https://www.archives.gov/records-mgmt/grs/machine-implementable-grs",
            "claims": claims,
            "entities": sorted({c["entity"] for c in claims if c}),
            "attributes": sorted({c["attribute"] for c in claims if c}),
            "concepts": concepts,
            "scenarios": scenarios,
            "overrides": [
                {"higher": h, "lower": low, "scope": {k: sorted(v) for k, v in (s or {}).items()}}
                for h, low, s in kb.authority.overrides()
            ],
        }

    @app.post("/api/ask")
    def ask(req: AskModel) -> dict:
        if len(req.edits) > config.max_request_edits:
            raise HTTPException(413, f"too many edits: {len(req.edits)} > {config.max_request_edits}")
        for e in req.edits:
            if e.dsl and len(e.dsl.encode("utf-8")) > config.max_dsl_bytes:
                raise HTTPException(413, f"an edit's dsl exceeds {config.max_dsl_bytes} bytes")
        kb = _with_edits(base.kb, req.edits) if req.edits else base.kb
        d = Engine(kb, config).ask(req.entity, req.attribute, req.context,
                                   _parse_date(req.as_of_valid), _parse_date(req.as_of_tx))
        view = _decision_view(kb, d)
        # a proof is only meaningful when there is a concrete decision to pin
        view["proof"] = build_proof(kb, d).to_dict()
        log.info("ask %s/%s context=%s -> %s", req.entity, req.attribute, req.context, d.outcome.value)
        return view

    @app.post("/api/verify")
    def verify(req: VerifyModel) -> dict:
        try:
            proof = Proof.from_dict(req.proof)
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, f"bad proof payload: {exc}") from exc
        kb = _with_edits(base.kb, req.edits) if req.edits else base.kb
        ok, msg = verify_proof(kb, proof)
        return {"ok": ok, "message": msg, "edited": bool(req.edits)}

    return app
