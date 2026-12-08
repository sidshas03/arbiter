# Arbiter

Policy documents contradict each other all the time. Retention says 90 days in one place, 30 days in another, and nobody notices until an audit blows up. Arbiter catches these before they become a problem.

It parses policy claims into typed rules, checks them against each other using an SMT solver (Z3), and tells you whether they can coexist or not. When they can't, it tells you exactly which two are fighting and why — not just "something is wrong somewhere."

## What it does

- **DSL for policy rules** — write claims like `retention_window of customer_data <= 90 days` with authority, validity windows, conditions, exceptions. Compiles to a typed IR via Lark.
- **Z3 consistency checking** — two upper bounds on the same thing aren't a contradiction (any value under the tighter one satisfies both). A lower bound above an upper bound is. The solver gets this right; string comparison doesn't.
- **Authority resolution** — when claims conflict, higher-authority sources defeat lower ones. Authority is context-dependent (EU compliance overrides global ops *inside the EU*, not everywhere). Incomparable authorities aren't forced into a ranking — that gets escalated.
- **Bitemporal knowledge store** — valid time (when was this rule in effect?) and transaction time (when did we learn about it?) are tracked separately. Corrections don't erase history. You can always ask what we believed at any point.
- **Proof-carrying decisions** — every answer ships with the evidence hashes and snapshot fingerprint that produced it. Re-verify later, detect tampering or drift.
- **Web demo** — `arbiter serve` starts a FastAPI app. Point it at the NARA General Records Schedules and ask questions, see proofs verified, watch tamper detection work.

## Quick start

```bash
git clone <repo-url> && cd arbiter
make setup    # creates .venv, installs everything
make test     # runs the test suite
```

To run the web demo:

```bash
make serve
# open http://localhost:8000
```

## Project layout

```
src/arbiter/
  core/           # the v2 engine — DSL, IR, Z3 solver, authority, bitemporal store
    dsl.py        # Lark grammar + compiler
    ir.py         # typed intermediate representation (Claim, Condition, BiTemporal)
    constraints.py # Z3 consistency checks with unsat core extraction
    decide.py     # decision engine — 7 outcome types including abstention
    authority.py  # context-dependent authority graph (NetworkX)
    store.py      # bitemporal knowledge base with retroactive corrections
    proof.py      # proof-carrying decisions, verification
    tms.py        # truth maintenance — invalidate only affected decisions on change
    counterfactual.py # what-if analysis over hypothetical edits
    grs_import.py # NARA General Records Schedules CSV importer
    engine.py     # orchestration layer
    cli.py        # CLI entry point (ask/serve/apikey/...)
    config.py     # runtime config from ARBITER_* env
    auth.py       # API-key store + token-bucket rate limiter (stdlib)
    metrics.py    # dependency-free Prometheus-text registry
    persistence.py # durable append-only journal (SQLite) + open_kb backend seam
    pg.py         # optional PostgreSQL backend (multi-process writers)
  web/            # FastAPI demo (optional, install with pip install '.[web]')
    app.py        # /api/ask, /api/verify, /api/health, /api/metrics; API-key gate
    static/       # single-page UI
```

The top-level `src/arbiter/*.py` files are the v1 approach (regex extraction + TF-IDF retrieval). They're kept for reference but not used by the current engine. The entry point is `arbiter.core.cli:main`.

## Why abstention matters

Most systems return a confidence number and let the caller decide. Arbiter returns a typed outcome:

- **VERIFIED** — claims are consistent, answer is pinned
- **CONDITIONALLY_VALID** — consistent under the stated context conditions
- **CONTRADICTION** — same-authority claims that can't all be true
- **UNRESOLVED_AUTHORITY** — conflicting claims whose authorities can't be ordered in this context
- **INSUFFICIENT_EVIDENCE** — no applicable claim found
- **AMBIGUOUS_SCOPE** — the entity term maps to multiple concepts
- **INDETERMINATE** — the solver hit its time budget without deciding

The last five are refusals. A wrong answer is the one failure this system exists to prevent.

## Running with real data

The web demo defaults to the NARA GRS (machine-implementable CSV, Transmittal 37). You can also write your own rules in `.arb` files:

```
concept customer_data aka consumer_records, personal_information ;
authority eu_compliance overrides global_ops when jurisdiction = EU ;

claim R1: retention_window of customer_data <= 90 days
    authority global_ops
    valid from 2024-01-01 ;

claim R2: retention_window of customer_data <= 30 days
    authority eu_compliance
    valid from 2024-01-01
    when jurisdiction = EU ;
```

## Running as a service

`arbiter serve` is a demo by default (in-memory, open). For a real deployment it
takes durable storage, API-key auth, and a per-caller rate limit — all via env
vars or flags:

```bash
# durable + authenticated, 120 requests/min per caller
arbiter serve --db ./arbiter.db --require-auth --rate-limit 120
arbiter apikey --auth-db ./arbiter-auth.db create --name ops   # prints the token once
```

Or with Docker (durable volume, auth on, container healthcheck):

```bash
docker compose up -d --build
```

- **Durable, append-only journal** — SQLite by default; set `ARBITER_DATABASE_URL`
  for the Postgres backend (multiple writer processes).
- **Observability** — `/api/health` (liveness) and `/api/metrics` (Prometheus text:
  decision counts/latency, solver checks/timeouts, journal writes).
- **Safe under load** — the solver is serialized (Z3 isn't thread-safe); scale with
  worker processes. `python scripts/loadtest.py -n 500 -c 16` reports throughput and
  p50/p95/p99 and can gate CI with `--slo-ms`.

The operator runbook — config reference, key lifecycle, backup/restore, scaling
envelope — is in [docs/DEPLOY.md](docs/DEPLOY.md).

## Tests

```bash
make test
```

Covers: DSL parsing and error cases, Z3 constraint checking (compatible maxima, genuine contradictions, unsat core minimality), decision engine (all 7 outcomes), bitemporal corrections, authority resolution, proof verification, GRS import. Plus the operational surface: API-key auth and rate limiting, Z3 concurrency safety, the storage-backend contract, durable persistence round-trips, property-based solver/bitemporal invariants, and the HTTP API.

## Tech

- Python 3.11+
- Z3 for constraint solving
- Lark for DSL parsing
- NetworkX for authority graphs
- FastAPI + Uvicorn for the web demo (optional)
- PostgreSQL via psycopg for the multi-writer backend (optional, `.[postgres]`)
