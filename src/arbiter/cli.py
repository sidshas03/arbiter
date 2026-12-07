"""Console entrypoint: `arbiter --query "..."` (installed via pyproject scripts).

Text output is for humans triaging; `--json` is for piping into a review queue
or a test. Every surfaced position carries its doc id, authority tier, lifecycle,
and the exact evidence span, so an answer -- or a refusal -- is always traceable.
"""
from __future__ import annotations

import argparse
import json
from datetime import date
from importlib.resources import files
from pathlib import Path

from .corpus import load_docs
from .engine import answer_query
from .models import CONFLICT, QueryResult

# The sample corpus ships inside the package, so `arbiter --query ...` works with
# no arguments after install. Point --docs at your own corpus in real use.
_DEFAULT_DOCS = Path(str(files("arbiter").joinpath("data/docs.json")))


def _as_dict(result: QueryResult) -> dict:
    return {
        "query": result.query,
        "as_of": result.as_of.isoformat(),
        "routed_attributes": result.routed_attributes,
        "matched_docs": result.topical_doc_ids,
        "resolutions": [{
            "attribute": r.attribute,
            "status": r.status,
            "answer": r.answer,
            "answer_confidence": r.answer_confidence,
            "reasoning": r.reasoning,
            "flags": r.flags,
            "clusters": [{
                "value": c.display,
                "positions": [{
                    "doc_id": p.doc_id, "lifecycle": p.lifecycle,
                    "source_type": p.source_type, "authority": p.authority,
                    "effective_date": p.effective_date.isoformat(),
                    "value": p.display, "evidence": p.evidence, "span": list(p.span),
                } for p in c.positions],
            } for c in r.clusters],
        } for r in result.resolutions],
    }


def _print_text(result: QueryResult) -> None:
    print(f'query:  {result.query}')
    print(f'as_of:  {result.as_of.isoformat()}')
    print(f'matched: {", ".join(result.topical_doc_ids) or "(nothing)"}')
    if not result.resolutions:
        print("no known attribute (rate limit / retention / approval / rollout) matched; "
              "returning retrieval only.")
        return
    for r in result.resolutions:
        print("=" * 80)
        flag = "  [CONFLICT]" if r.status == CONFLICT else ""
        answer = r.answer if r.answer is not None else "(withheld -- genuine ambiguity)"
        conf = f"{r.answer_confidence:.2f}" if r.answer_confidence is not None else "n/a"
        print(f"attribute: {r.attribute}   status={r.status}{flag}")
        print(f"answer:    {answer}   (confidence {conf})")
        if r.flags:
            print(f"flags:     {', '.join(r.flags)}")
        print(f"why:       {r.reasoning}")
        for c in r.clusters:
            print(f"  value: {c.display}")
            for p in c.positions:
                print(f"    - {p.doc_id} [{p.lifecycle}] {p.source_type} tier {p.authority} "
                      f"({p.effective_date})  \"{p.title}\"")
                print(f"        evidence: \"{p.evidence}\"")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="arbiter",
                                 description="Contradiction- and staleness-aware retrieval.")
    ap.add_argument("--query", required=True)
    ap.add_argument("--docs", type=Path, default=_DEFAULT_DOCS)
    ap.add_argument("--as-of", dest="as_of", type=date.fromisoformat, default=date.today(),
                    help="resolve lifecycle as of this date (YYYY-MM-DD); default today")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    docs = load_docs(args.docs)
    result = answer_query(args.query, docs, as_of=args.as_of)

    if args.json:
        print(json.dumps(_as_dict(result), indent=2))
    else:
        _print_text(result)

    # exit code 2 when any attribute is a live conflict, so a CI gate / pipeline
    # can treat "the corpus contradicts itself" as a failure rather than parsing text.
    return 2 if any(r.status == CONFLICT for r in result.resolutions) else 0


if __name__ == "__main__":
    raise SystemExit(main())
