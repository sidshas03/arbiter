"""Import NARA's machine-implementable General Records Schedules CSV.

Dataset (not authored here):
  https://www.archives.gov/files/records-mgmt/grs/grs-csv-transmittal37.csv
  documented at:
  https://www.archives.gov/records-mgmt/grs/machine-implementable-grs

Each Temporary row with a numeric Retention (Years) becomes a claim:

  retention_window of <grs_id_slug> >= <years> years
      authority nara_grs
      source "<Disposition Authority>"
      evidence "<Record Title> — <Full Disposition Instruction if present>"

Creation_Age / Event_Age both become a keep-at-least floor: the schedule says
when destruction is authorized, which means the record must be retained at
least that long. Permanent / non-numeric rows are skipped (not machine-
implementable as a day count).
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

from .dsl import Program
from .errors import ParseError
from .ir import BiTemporal, Claim, Op, Quantity

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _slug(grs_id: str) -> str:
    # "GRS 3.2.020" -> "grs_3_2_020"
    s = grs_id.strip().lower().replace(" ", "_")
    s = _NON_ALNUM.sub("_", s)
    return s.strip("_")


def _years(cell: str) -> float | None:
    cell = (cell or "").strip()
    if not cell:
        return None
    try:
        y = float(cell)
    except ValueError:
        return None
    return y if y > 0 else None


def load_grs_csv(path: str | Path) -> Program:
    path = Path(path)
    # NARA files are often Windows-1252 (curly quotes in titles).
    text = path.read_text(encoding="latin-1")
    reader = csv.DictReader(text.splitlines())
    if not reader.fieldnames:
        raise ParseError(f"empty GRS CSV: {path}")

    # Transmittal 37 ships with a blank header on the GRS-ID column.
    id_key = reader.fieldnames[0]
    claims: list[Claim] = []
    concepts: list[tuple[str, list[str]]] = []

    for row in reader:
        grs_id = (row.get(id_key) or "").strip()
        title = (row.get("Record Title") or "").strip()
        disposition = (row.get("Disposition") or "").strip()
        years = _years(row.get("Retention (Years)") or "")
        authority_code = (row.get("Disposition Authority") or "").strip()
        if not grs_id or years is None:
            continue
        if disposition and disposition.lower() not in ("temporary", ""):
            continue

        entity = _slug(grs_id)
        # short alias from title for display / fuzzy ask (first 6 tokens)
        alias_words = _NON_ALNUM.sub(" ", title.lower()).split()[:6]
        alias = "_".join(alias_words) if alias_words else entity
        concepts.append((entity, [alias, grs_id.replace(" ", "_")]))

        evidence = f"{grs_id}: {title}"
        if row.get("Full Disposition Instruction"):
            evidence = f"{evidence} — {row['Full Disposition Instruction'].strip()}"
        elif row.get("Comments"):
            evidence = f"{evidence} — {row['Comments'].strip()}"

        claims.append(Claim(
            claim_id=grs_id.replace(" ", "_").replace(".", "_"),
            entity=entity,
            attribute="retention_window",
            op=Op.GE,
            value=Quantity.of(years, "years"),
            authority="nara_grs",
            temporal=BiTemporal(),
            source=authority_code or "NARA GRS",
            evidence=evidence,
            raw=evidence,
        ))

    if not claims:
        raise ParseError(f"no machine-implementable retention rows in {path}")
    return Program(claims=claims, concepts=concepts, overrides=[])
