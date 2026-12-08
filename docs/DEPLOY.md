# Deploying Arbiter

This is the operator's runbook: how to run Arbiter as a durable, authenticated
service, manage keys, back it up, observe it, and what its scaling envelope is.

## TL;DR (Docker Compose)

```sh
# 1. build + start (durable journal on a named volume, auth required)
docker compose up -d --build

# 2. mint an API key (one-time; the token is printed once)
docker compose run --rm arbiter \
    python -m arbiter.core.cli apikey --auth-db /data/arbiter-auth.db create --name ops

# 3. call the API
curl -s localhost:8000/api/health
curl -s -X POST localhost:8000/api/ask \
    -H "Authorization: Bearer <TOKEN>" \
    -H "Content-Type: application/json" \
    -d '{"entity":"grs_3_2_020","attribute":"retention_window"}'
```

The compose file runs with `ARBITER_REQUIRE_AUTH=1`, so `/api/ask` and
`/api/verify` return `401` until you present a valid key. `/`, `/api/health`,
`/api/metrics` and `/api/kb` stay open for the demo UI and for probes.

## Configuration

Everything is read once from the environment at startup (`core/config.py`);
nothing else in the codebase reads `os.environ`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `ARBITER_DB_PATH` | _(unset → in-memory)_ | SQLite journal path. Unset means ephemeral (fine for tests/the public demo); set it for a durable system of record. |
| `ARBITER_AUTH_DB_PATH` | _(beside `DB_PATH`)_ | API-key store path. Defaults to `<db>-auth.db`. |
| `ARBITER_REQUIRE_AUTH` | `0` | When truthy, require a key on the compute/verify endpoints. Rejected at startup if no key store is configured. |
| `ARBITER_RATE_LIMIT_RPM` | `0` | Per-caller token-bucket ceiling (requests/minute). `0` disables. |
| `ARBITER_SOLVER_TIMEOUT_MS` | `5000` | Per-check Z3 wall-clock budget. On expiry a decision is `INDETERMINATE` rather than hanging. |
| `ARBITER_MAX_CLAIMS_PER_CHECK` | `1000` | Guard against pathological corpora in one check. |
| `ARBITER_MAX_REQUEST_EDITS` | `256` | Cap on what-if edits per request (`413` over). |
| `ARBITER_MAX_DSL_BYTES` | `65536` | Cap on a single edit's DSL size (`413` over). |
| `ARBITER_LOG_LEVEL` | `INFO` | Standard logging level. |

## API keys

Keys are random URL-safe tokens. Only their SHA-256 hashes are stored, so the
key database never contains a usable credential; a leaked `*-auth.db` cannot be
replayed. A token is shown exactly once, at creation.

```sh
# inside the container (or locally with --auth-db pointing at the store)
python -m arbiter.core.cli apikey --auth-db /data/arbiter-auth.db create --name ci
python -m arbiter.core.cli apikey --auth-db /data/arbiter-auth.db list
python -m arbiter.core.cli apikey --auth-db /data/arbiter-auth.db revoke --name ci
```

Callers present the token as `Authorization: Bearer <token>` or `X-API-Key:
<token>`. Rotation is create-new → distribute → revoke-old; revocation takes
effect immediately (no cache).

## Backup & restore

The journal is a single SQLite file in WAL mode. Back it up consistently with
the online-backup API rather than copying mid-write:

```sh
docker compose exec arbiter \
    python -c "import sqlite3; s=sqlite3.connect('/data/arbiter.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d); d.close(); s.close()"
docker compose cp arbiter:/data/backup.db ./arbiter-$(date +%F).db
```

Restore by stopping the service, replacing `/data/arbiter.db` (remove the
`-wal`/`-shm` siblings), and starting again. The schema is versioned
(`ClaimJournal.SCHEMA_VERSION`); a journal written by a newer schema is refused
at startup rather than silently misread.

## Observability

- `GET /api/health` — liveness: `{status, claims, durable, schema_version}`.
  This is what the container HEALTHCHECK probes.
- `GET /api/metrics` — Prometheus text: decision counts and latency histogram,
  solver checks/timeouts/seconds, journal writes. Scrape it directly.
- Logs go to stdout at `ARBITER_LOG_LEVEL`; each decision logs its outcome.

Note: counters are process-local and reset on restart. For retention across
restarts, scrape into a time-series store (the point of `/api/metrics`).

## Scaling envelope (read this before scaling out)

Arbiter is currently a **single-writer** service. The journal is SQLite, and
in-process locking serialises writes within one instance; it does **not**
coordinate writes across processes or hosts. That means:

- **Scale reads freely**; the engine holds an immutable base KB and clones
  per request for what-ifs, so `/api/ask` and `/api/verify` are safe to run on
  many instances pointed at a read replica.
- **Do not run two writers against the same SQLite file.** For multi-writer or
  horizontal write scaling, move the journal behind a networked database. The
  storage seam is `core/persistence.py` (`ClaimJournal` + `open_kb`); a Postgres
  backend implementing the same `on_add` / `on_correct` / `hydrate` contract is
  the intended path and is sketched in `docs/DESIGN.md`. This is deliberately
  **not** claimed as done — swapping the backend is a real project, not a config
  flag.
- The rate limiter is also per-process. Behind multiple instances, enforce the
  global limit at the ingress/load balancer, or back `RateLimiter` with a shared
  store (Redis) behind the same interface.

## Local (no Docker)

```sh
make setup                      # venv + editable install with dev,web extras
ARBITER_DB_PATH=./arbiter.db \
ARBITER_REQUIRE_AUTH=1 \
  python -m arbiter.core.cli serve --rate-limit 120
# or let flags drive it:
python -m arbiter.core.cli serve --db ./arbiter.db --require-auth --rate-limit 120
```
