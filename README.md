# Arbiter

Policy documents disagree with each other, and usually nobody finds out until an audit. One schedule says keep the data for 90 days, another says delete it in 30, a third one is silent, and the three were written by different teams in different years. Arbiter is a small engine that reads such rules, works out whether they can all hold at once, and answers retention-type questions only when the rules actually justify an answer. When they don't, it says so and tells you which rules are fighting.

The important design choice is that it is allowed to refuse. Most systems in this space will hand back a number and a confidence score no matter what you feed them. For a compliance decision that is the wrong default. A confidently wrong answer is the one outcome this project exists to avoid, so "I cannot answer this cleanly" is a first-class result here, not an error.

## The core idea

You write policy claims in a small DSL. Something like:

```
retention_window of customer_data <= 90 days
```

Each claim carries its authority (who said it), its validity window (from when, till when), and optional conditions and exceptions. Arbiter parses this into a typed intermediate form and then does three things with it.

First, it checks consistency with an SMT solver (Z3), not with string or value comparison. This matters more than it looks. Two upper bounds on the same quantity are not a contradiction — any value below the tighter one satisfies both. A lower bound sitting above an upper bound *is* a contradiction. A `max()` or a naive comparison gets this wrong in both directions; the solver gets it right, and when a set is unsatisfiable it pulls out the minimal subset of claims that caused it. So you get "R1 and R4 cannot both hold", not "something somewhere is off".

Second, when claims genuinely conflict, it tries to resolve them by authority. Authority is context-dependent, which is the whole point. An EU rule overrides the global operations rule *inside the EU*, not everywhere. If two authorities cannot be ordered in the given context, Arbiter does not invent a ranking to force an answer — it escalates.

Third, every answer it does give comes with a proof: the hashes of the evidence claims and a fingerprint of the in-force snapshot that produced the decision. You can re-verify that proof later. If someone edits the underlying rules, the proof stops matching, and you can see it.

## What you get back

A decision is one of seven typed outcomes, not a float:

- **VERIFIED** — the applicable claims are consistent and the answer is pinned unconditionally.
- **CONDITIONALLY_VALID** — consistent, but only under the context conditions you supplied.
- **CONTRADICTION** — same-authority claims that cannot all be true.
- **UNRESOLVED_AUTHORITY** — the claims conflict and their authorities cannot be ordered in this context. Escalate to a human.
- **INSUFFICIENT_EVIDENCE** — no claim is both in force and applicable here.
- **AMBIGUOUS_SCOPE** — the term you asked about maps to more than one concept, so comparing them would be guessing.
- **INDETERMINATE** — the solver hit its time budget and did not decide.

The last five are refusals. The CLI exits with code 2 on any of them, so a pipeline can gate on "no reliable answer" without parsing the text.

## Seeing it work

The quickest way to get the feel of it is the web demo, which loads a real public dataset — the NARA General Records Schedules (the machine-implementable CSV, 189 claims).

```bash
make setup     # creates .venv and installs the lot
make serve     # then open http://localhost:8000
```

Ask a question and you get the answer, the claim it rests on, and a proof you can re-check:

![A VERIFIED decision with its binding claim and proof](docs/screenshots/01-verified-decision.jpg)

The proof is the point. Hit "verify" and the decision reproduces against the recorded snapshot:

![The proof verifying against the live snapshot](docs/screenshots/02-proof-verified.jpg)

Now hit "tamper & re-verify" — it edits the binding claim's floor in a throwaway copy and re-checks. The snapshot hash changes and the proof fails, which is exactly what should happen:

![Tamper detected: the snapshot hash changed and the proof fails](docs/screenshots/03-tamper-detected.jpg)

Ask "what is the retention_window of GRS 3.2.020" and you get `VERIFIED, >= 3 years`, bound to a specific claim, with a proof you can re-verify from the UI. There is a "tamper and re-verify" button that lowers the binding claim's floor in a throwaway copy and re-checks — the snapshot hash changes and the proof fails, which is the behaviour you want.

The genuinely interesting cases are the conflicts, and those live in `src/arbiter/data/regulations.arb` — real rules from PCI DSS, GDPR, SOX and HIPAA, which actually contradict each other. Run the same question three ways:

```bash
# PCI says keep payment logs >= 365 days, the DPO's GDPR policy says delete in <= 90.
# No rule orders these two authorities here, so the engine refuses:
arbiter --kb src/arbiter/data/regulations.arb ask \
  --entity payment_audit_logs --attribute retention_window \
  --context jurisdiction=EU --context processes_card_data=yes
# -> UNRESOLVED_AUTHORITY, abstained

# Same question, but now legal basis is established. GDPR Art. 17(3)(b) exempts
# erasure when retention is a legal obligation, so PCI defeats the DPO cap:
arbiter --kb src/arbiter/data/regulations.arb ask \
  --entity payment_audit_logs --attribute retention_window \
  --context jurisdiction=EU --context processes_card_data=yes \
  --context basis=legal_obligation
# -> CONDITIONALLY_VALID, >= 1 year  (DPO_LOGS_90 defeated by PCI_10_5_1)
```

Same question, opposite behaviour, and the difference is one piece of context. That is the thing most rules engines cannot express.

## Writing your own rules

A `.arb` file is just concepts, authorities and claims:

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

`aka` gives a concept its synonyms, so a question about "consumer records" resolves to the same concept as "customer_data". If a term maps to two different concepts, you get AMBIGUOUS_SCOPE rather than a silent pick.

## The CLI

```
arbiter ask      --entity E --attribute A [--context k=v]... [--as-of DATE]
arbiter prove    --entity E --attribute A [--out proof.json] ...
arbiter verify   proof.json [--kb FILE]
arbiter check    --entity E --attribute A --observed "30 days" [--context k=v]...
arbiter simulate --remove ID | --add 'claim ...;' ... --ask E A
arbiter compile  [--kb FILE]
arbiter serve    [--db ...] [--require-auth] [--rate-limit N]
arbiter apikey   create|list|revoke ...
```

`--kb` is global and comes before the subcommand. `check` is handy in scripts — you give it an observed value and it tells you whether that value is consistent with the rules. `simulate` runs a what-if over hypothetical edits without touching the real store.

## Running it as a service

`arbiter serve` on its own is a demo: in-memory, no auth, open to anyone who can reach the port. For anything beyond a laptop you turn on durable storage, API-key auth and a per-caller rate limit, either through flags or `ARBITER_*` env vars.

```bash
# durable store, auth on, 120 requests/min per caller
arbiter serve --db ./arbiter.db --require-auth --rate-limit 120

# mint a key (the token is printed exactly once, only its hash is stored)
arbiter apikey --auth-db ./arbiter-auth.db create --name ops
```

Or just bring up the Docker setup, which runs with a durable volume, auth on and a container healthcheck:

```bash
docker compose up -d --build
```

A few operational notes that are worth knowing up front:

- **Storage.** SQLite append-only journal by default. Set `ARBITER_DATABASE_URL` to use the Postgres backend instead, which allows multiple writer processes. The store is append-only — a correction closes the old record's transaction window and writes a new version, so you never lose what was believed earlier.
- **Observability.** `/api/health` for liveness and `/api/metrics` for Prometheus-text metrics (decision counts and latency, solver checks and timeouts, journal writes). The metrics registry is written by hand against the stdlib, no client library pulled in.
- **Concurrency.** This one bit me, so read it before you scale. Z3's default context is not thread-safe, and FastAPI runs sync endpoints on a threadpool. Under a concurrent load test the interpreter did not just error, it crashed outright (`_PyThreadState_Attach`). The fix is a single process-wide lock that serialises all solver access; you scale out with worker processes, not threads. After that fix the same load test went from 400 of 400 requests failing to 400 of 400 passing, around 195 ms p50. `python scripts/loadtest.py -n 500 -c 16` reproduces the measurement and can gate CI with `--slo-ms`.

The full operator runbook — config reference, key lifecycle, backup and restore, the scaling envelope — is in [docs/DEPLOY.md](docs/DEPLOY.md).

## Layout

```
src/arbiter/
  core/              # the engine
    dsl.py           # Lark grammar + compiler to IR
    ir.py            # typed IR: Claim, Condition, BiTemporal
    constraints.py   # Z3 consistency checks, unsat-core extraction, the solver lock
    decide.py        # the decision engine and the seven outcomes
    authority.py     # context-dependent authority graph (NetworkX)
    store.py         # bitemporal knowledge base with retroactive corrections
    proof.py         # proof-carrying decisions and verification
    tms.py           # truth maintenance: invalidate only the decisions a change affects
    counterfactual.py# what-if over hypothetical edits
    grs_import.py    # NARA GRS CSV importer
    engine.py        # orchestration
    cli.py           # CLI entry point
    config.py        # runtime config from ARBITER_* env
    auth.py          # API-key store + token-bucket rate limiter (stdlib)
    metrics.py       # Prometheus-text registry, no deps
    persistence.py   # durable journal (SQLite) + the open_kb backend seam
    pg.py            # optional Postgres backend
  web/               # FastAPI demo, install with '.[web]'
    app.py           # /api/ask, /api/verify, /api/health, /api/metrics + the auth gate
    static/          # single-page UI
```

The `src/arbiter/*.py` files at the top level are an older v1 approach (regex extraction plus TF-IDF retrieval). They are kept for reference and are not used by the current engine. The real entry point is `arbiter.core.cli:main`.

## Tests

```bash
make test
```

The suite covers the engine properly: DSL parsing and its error cases, Z3 checking (compatible maxima, real contradictions, minimality of the unsat core), all seven decision outcomes, bitemporal corrections, authority resolution, proof verification and the GRS import. It also covers the operational surface — API-key auth and rate limiting, the Z3 concurrency fix, the storage-backend contract, durable round-trips, property-based invariants over the solver and the bitemporal store, and the HTTP API. The Postgres backend has its own tests, gated on `ARBITER_TEST_DATABASE_URL`; they skip when no test database is configured.

## Honest limitations

So you know what this is and isn't:

- The datasets are demo-scale — 189 GRS claims and a hand-written conflict file. The engine is correct on these; it has not been run against a hundred-thousand-claim corpus.
- Because the solver is serialised per process, raw throughput per process is bounded by Z3. That is a deliberate trade for correctness under concurrency, but it is a ceiling you should know about.
- The Postgres multi-writer backend is written and type-checks clean, but it has only been exercised in CI, not under a real production load.

## Stack

- Python 3.11+
- Z3 for constraint solving
- Lark for the DSL
- NetworkX for the authority graph
- FastAPI + Uvicorn for the web demo (optional, `.[web]`)
- PostgreSQL via psycopg for the multi-writer backend (optional, `.[postgres]`)
