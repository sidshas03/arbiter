"""Console entrypoint for Arbiter 2.0.

  arbiter ask      --entity E --attribute A [--context k=v]... [--as-of DATE]
  arbiter compile  [--kb FILE]
  arbiter prove    --entity E --attribute A [--out proof.json] ...
  arbiter verify   proof.json [--kb FILE]
  arbiter check    --entity E --attribute A --observed "30 days" [--context k=v]...
  arbiter simulate --remove ID | --add 'claim ...;' ... --ask E A [--context k=v]...

Exit code is 2 when a question abstains (contradiction / unresolved authority /
insufficient evidence / ambiguous scope), so pipelines can gate on "no reliable
answer" without parsing text.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import replace
from datetime import date
from importlib.resources import files
from pathlib import Path

from . import counterfactual as cf
from .decide import Decision
from .dsl import parse
from .engine import Engine, load
from .ir import Quantity
from .proof import Proof
from .proof import build as build_proof
from .proof import verify as verify_proof

# Default to NARA's published GRS CSV (real public dataset), not a hand-written KB.
_DEFAULT_KB = Path(str(files("arbiter").joinpath("data/nara_grs.csv")))


def _ctx(pairs: list[str] | None) -> dict[str, str]:
    out = {}
    for p in pairs or []:
        if "=" not in p:
            raise SystemExit(f"bad --context '{p}', expected key=value")
        k, v = p.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _print_decision(d: Decision) -> None:
    print(f"question:  {d.attribute} of {d.entity}")
    print(f"context:   {d.context or '{}'}   as_of_valid={d.as_of_valid}  as_of_tx={d.as_of_tx}")
    print(f"outcome:   {d.outcome.value.upper()}")
    print(f"answer:    {d.answer if d.answer is not None else '(abstained)'}")
    print(f"why:       {d.reasoning}")
    if d.applicable_ids:
        print(f"applicable: {', '.join(d.applicable_ids)}   binding: {', '.join(d.binding_ids) or '-'}")
    if d.conflicting_ids:
        print(f"conflict:  {', '.join(d.conflicting_ids)}")
    if d.defeated:
        print(f"defeated:  {', '.join(f'{k}<-{v}' for k, v in sorted(d.defeated.items()))}")
    if d.excluded:
        print("excluded:")
        for cid, why in sorted(d.excluded.items()):
            print(f"  - {cid}: {why}")
    if d.candidates:
        print(f"candidates: {', '.join(d.candidates)}")


def _decision_json(d: Decision) -> dict:
    return {
        "entity": d.entity, "attribute": d.attribute, "context": d.context,
        "as_of_valid": d.as_of_valid.isoformat(), "as_of_tx": d.as_of_tx.isoformat(),
        "outcome": d.outcome.value, "answer": d.answer, "reasoning": d.reasoning,
        "applicable": d.applicable_ids, "binding": d.binding_ids,
        "conflicting": d.conflicting_ids, "defeated": d.defeated,
        "excluded": d.excluded, "candidates": d.candidates,
        "snapshot_hash": d.snapshot_hash,
    }


def _cmd_ask(args) -> int:
    eng = Engine(load(args.kb))
    d = eng.ask(args.entity, args.attribute, _ctx(args.context),
                args.as_of, args.as_of_tx)
    if args.json:
        print(json.dumps(_decision_json(d), indent=2))
    else:
        _print_decision(d)
        if args.verify:
            ok, msg = verify_proof(eng.kb, build_proof(eng.kb, d))
            print(f"proof:     {'OK' if ok else 'FAIL'} - {msg}")
    return 2 if d.abstained else 0


def _cmd_compile(args) -> int:
    path = Path(args.kb)
    if path.suffix.lower() == ".csv":
        from .grs_import import load_grs_csv
        prog = load_grs_csv(path)
        print(f"dataset: NARA GRS CSV ({path.name})")
    else:
        prog = parse(path.read_text())
    print(f"concepts ({len(prog.concepts)}):")
    for canonical, aliases in prog.concepts[:12]:
        print(f"  {canonical}  aka {', '.join(aliases) or '-'}")
    if len(prog.concepts) > 12:
        print(f"  … {len(prog.concepts) - 12} more")
    print(f"authority overrides ({len(prog.overrides)}):")
    for h, low, scope in prog.overrides:
        print(f"  {h} overrides {low}" + (f" when {scope}" if scope else ""))
    print(f"claims ({len(prog.claims)}):")
    for c in prog.claims[:20]:
        cond = f"  when {'; '.join(str(x) for x in c.conditions)}" if c.conditions else ""
        print(f"  {c}  [auth {c.authority}]{cond}  src={c.source}")
    if len(prog.claims) > 20:
        print(f"  … {len(prog.claims) - 20} more")
    return 0


def _cmd_check(args) -> int:
    eng = Engine(load(args.kb))
    mag, unit = args.observed.split()
    observed = Quantity.of(float(mag), unit)
    incident = eng.check_compliance(args.entity, args.attribute, observed,
                                    _ctx(args.context), args.as_of, args.as_of_tx)
    if incident is None:
        print(f"COMPLIANT: {args.attribute} of {args.entity} observed {observed} satisfies policy")
        return 0
    print(f"INCIDENT [{incident.severity}] {incident.attribute} of {incident.entity}")
    print(f"  required: {incident.required}")
    print(f"  observed: {incident.observed}")
    print(f"  reason:   {incident.reason}")
    return 2


def _cmd_prove(args) -> int:
    eng = Engine(load(args.kb))
    d = eng.ask(args.entity, args.attribute, _ctx(args.context),
                args.as_of, args.as_of_tx)
    proof = build_proof(eng.kb, d)
    payload = json.dumps(proof.to_dict(), indent=2)
    if args.out:
        Path(args.out).write_text(payload + "\n")
        print(f"wrote proof for '{d.attribute} of {d.entity}' "
              f"(outcome {d.outcome.value}, answer {d.answer}) -> {args.out}")
    else:
        print(payload)
    # a proof over an abstention is legitimate (it certifies the refusal),
    # but still signal it so a pipeline can notice there is no concrete answer.
    return 2 if d.abstained else 0


def _cmd_verify(args) -> int:
    try:
        proof = Proof.from_dict(json.loads(Path(args.proof).read_text()))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"could not read proof {args.proof!r}: {exc}")
        return 2
    eng = Engine(load(args.kb))
    ok, msg = verify_proof(eng.kb, proof)
    print(f"proof:   {proof.attribute} of {proof.entity} "
          f"(outcome {proof.outcome}, answer {proof.answer})")
    print(f"against: {args.kb}")
    print(f"result:  {'PASS' if ok else 'FAIL'} - {msg}")
    return 0 if ok else 2


def _cmd_simulate(args) -> int:
    kb = load(args.kb)
    edits: list[cf.Edit] = []
    for rid in args.remove or []:
        edits.append(cf.Edit("remove", claim_id=rid))
    for text in args.add or []:
        claim = parse(text).claims[0]
        edits.append(cf.Edit("add", claim=claim))
    entity, attribute = args.ask
    q = cf.QuerySpec(entity, attribute, _ctx(args.context), args.as_of, args.as_of_tx)
    diffs, broken = cf.simulate(kb, edits, [q])
    for diff in diffs:
        tag = "CHANGED" if diff.changed else "same"
        print(f"[{tag}] {diff.query}")
        print(f"   base: {diff.base_outcome}  {diff.base_answer}")
        print(f"   hypo: {diff.hypo_outcome}  {diff.hypo_answer}")
    if broken:
        print(f"newly broken: {', '.join(d.query for d in broken)}")
    return 2 if broken else 0


def _serve_config(args):
    """Env config with CLI flags layered on top (flags win when given)."""
    from .config import Config
    cfg = Config.from_env()
    over = {}
    if getattr(args, "db", None) is not None:
        over["db_path"] = Path(args.db).expanduser()
    if getattr(args, "require_auth", False):
        over["require_auth"] = True
    if getattr(args, "auth_db", None) is not None:
        over["auth_db_path"] = Path(args.auth_db).expanduser()
    if getattr(args, "rate_limit", None) is not None:
        over["rate_limit_rpm"] = args.rate_limit
    return replace(cfg, **over).validate() if over else cfg


def _cmd_serve(args) -> int:
    try:
        import uvicorn

        from ..web.app import create_app
    except ImportError:
        print("the web demo needs the optional extra:  pip install '.[web]'")
        return 1
    config = _serve_config(args)
    app = create_app(args.kb, config)
    mode = "durable" if config.db_path else "in-memory"
    gate = "auth required" if config.require_auth else "open"
    rl = f", {config.rate_limit_rpm} rpm" if config.rate_limit_rpm else ""
    print(f"Arbiter on http://{args.host}:{args.port}  (kb: {args.kb}; {mode}; {gate}{rl})")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def _cmd_apikey(args) -> int:
    from .auth import AuthStore
    from .config import Config
    path = Path(args.auth_db).expanduser() if args.auth_db else Config.from_env().resolved_auth_db_path()
    if path is None:
        print("no key store configured: pass --auth-db PATH or set "
              "ARBITER_AUTH_DB_PATH / ARBITER_DB_PATH")
        return 1
    store = AuthStore(path)
    try:
        if args.action == "create":
            token = store.create(args.name)
            print(f"created key '{args.name}' in {path}")
            print("this token is shown ONCE -- copy it now:")
            print(f"  {token}")
        elif args.action == "list":
            rows = store.list_keys()
            if not rows:
                print("(no keys)")
            for r in rows:
                state = "active" if r["active"] else "revoked"
                print(f"{r['created_at']}  {state:8}  {r['name']}")
        elif args.action == "revoke":
            n = store.revoke(args.name)
            print(f"revoked {n} key(s) named '{args.name}'")
    finally:
        store.close()
    return 0


def _date(s: str) -> date:
    return date.fromisoformat(s)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="arbiter",
                                 description="Temporal knowledge consistency & decision engine.")
    ap.add_argument("--kb", default=_DEFAULT_KB, help="knowledge program (.arb)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    common_time = argparse.ArgumentParser(add_help=False)
    common_time.add_argument("--as-of", dest="as_of", type=_date, default=None,
                             help="valid-time point (YYYY-MM-DD)")
    common_time.add_argument("--as-of-tx", dest="as_of_tx", type=_date, default=None,
                             help="transaction-time point (YYYY-MM-DD)")
    common_time.add_argument("--context", action="append", help="k=v, repeatable")

    a = sub.add_parser("ask", parents=[common_time])
    a.add_argument("--entity", required=True)
    a.add_argument("--attribute", required=True)
    a.add_argument("--verify", action="store_true")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=_cmd_ask)

    c = sub.add_parser("compile")
    c.set_defaults(func=_cmd_compile)

    p = sub.add_parser("prove", parents=[common_time],
                       help="answer a question and emit a proof-carrying decision")
    p.add_argument("--entity", required=True)
    p.add_argument("--attribute", required=True)
    p.add_argument("--out", help="write the proof JSON here (default: stdout)")
    p.set_defaults(func=_cmd_prove)

    v = sub.add_parser("verify",
                       help="re-check a proof against a knowledge base (fails on drift/tamper)")
    v.add_argument("proof", help="proof JSON file produced by 'arbiter prove'")
    v.set_defaults(func=_cmd_verify)

    sv = sub.add_parser("serve", help="launch the web demo (needs the '.[web]' extra)")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--db", default=None,
                    help="durable claim DB path (overrides ARBITER_DB_PATH)")
    sv.add_argument("--require-auth", dest="require_auth", action="store_true",
                    help="require an API key on /api/ask and /api/verify")
    sv.add_argument("--auth-db", dest="auth_db", default=None,
                    help="API-key store path (default: beside --db)")
    sv.add_argument("--rate-limit", dest="rate_limit", type=int, default=None,
                    metavar="RPM", help="per-caller requests/minute (0 disables)")
    sv.set_defaults(func=_cmd_serve)

    ak = sub.add_parser("apikey", help="manage API keys for the authenticated API")
    ak.add_argument("--auth-db", dest="auth_db", default=None,
                    help="key store path (default: ARBITER_AUTH_DB_PATH / beside ARBITER_DB_PATH)")
    aksub = ak.add_subparsers(dest="action", required=True)
    akc = aksub.add_parser("create", help="mint a new key (prints the token once)")
    akc.add_argument("--name", required=True, help="human label for the key")
    aksub.add_parser("list", help="list keys (never prints tokens)")
    akr = aksub.add_parser("revoke", help="deactivate every key with this name")
    akr.add_argument("--name", required=True)
    ak.set_defaults(func=_cmd_apikey)

    ck = sub.add_parser("check", parents=[common_time])
    ck.add_argument("--entity", required=True)
    ck.add_argument("--attribute", required=True)
    ck.add_argument("--observed", required=True, help='e.g. "30 days"')
    ck.set_defaults(func=_cmd_check)

    s = sub.add_parser("simulate", parents=[common_time])
    s.add_argument("--remove", action="append", help="claim id to drop, repeatable")
    s.add_argument("--add", action="append", help="DSL claim to add, repeatable")
    s.add_argument("--ask", nargs=2, metavar=("ENTITY", "ATTRIBUTE"), required=True)
    s.set_defaults(func=_cmd_simulate)

    args = ap.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
