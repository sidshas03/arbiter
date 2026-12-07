from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .models import Doc


def load_docs(path: str | Path) -> list[Doc]:
    raw = json.loads(Path(path).read_text())
    docs = [_doc(d) for d in raw["docs"]]
    _validate_links(docs)
    return docs


def _doc(d: dict) -> Doc:
    s = d.get("supersedes") or d.get("supersedes_doc_id")
    if s is None:
        supersedes: tuple[str, ...] = ()
    elif isinstance(s, str):
        supersedes = (s,)
    else:
        supersedes = tuple(s)
    return Doc(
        doc_id=d["doc_id"],
        title=d["title"],
        source_type=d["source_type"],
        effective_date=date.fromisoformat(d["effective_date"]),
        version=int(d.get("version", 1)),
        body=d["body"],
        supersedes=supersedes,
    )


def _validate_links(docs: list[Doc]) -> None:
    ids = {d.doc_id for d in docs}
    for d in docs:
        for target in d.supersedes:
            if target not in ids:
                # A dangling supersede link means the corpus is inconsistent. Fail
                # loud rather than silently treating the (missing) predecessor as
                # still current, which would flip a resolved answer into a phantom.
                raise ValueError(f"{d.doc_id} supersedes unknown doc {target!r}")
            if target == d.doc_id:
                raise ValueError(f"{d.doc_id} supersedes itself")
