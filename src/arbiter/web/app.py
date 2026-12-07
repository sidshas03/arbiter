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

from datetime import date
from importlib.resources import files
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from ..core import counterfactual as cf
from ..core.decide import Decision
from ..core.dsl import DSLError, parse
from ..core.engine import Engine, load
from ..core.proof import Proof, build as build_proof, verify as verify_proof
from ..core.store import KnowledgeBase

_DEFAULT_KB = Path(str(files("arbiter").joinpath("data/knowledge.arb")))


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
            clone.claims.pop(e.claim_id, None)
        else:  # add | replace
            clone.claims.pop(e.claim_id, None)
            clone.claims[e.claim.claim_id] = e.claim
    return clone


# --- app --------------------------------------------------------------------

def create_app(kb_path: str | Path = _DEFAULT_KB) -> FastAPI:
    base = Engine(load(kb_path))
    app = FastAPI(title="Arbiter", docs_url="/api/docs", openapi_url="/api/openapi.json")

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
        return {
            "claims": claims,
            "entities": sorted({c["entity"] for c in claims}),
            "attributes": sorted({c["attribute"] for c in claims}),
            "concepts": concepts,
            "overrides": [
                {"higher": h, "lower": l, "scope": {k: sorted(v) for k, v in (s or {}).items()}}
                for h, l, s in kb.authority.overrides()
            ],
        }

    @app.post("/api/ask")
    def ask(req: AskModel) -> dict:
        kb = _with_edits(base.kb, req.edits) if req.edits else base.kb
        d = Engine(kb).ask(req.entity, req.attribute, req.context,
                           _parse_date(req.as_of_valid), _parse_date(req.as_of_tx))
        view = _decision_view(kb, d)
        # a proof is only meaningful when there is a concrete decision to pin
        view["proof"] = build_proof(kb, d).to_dict()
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
