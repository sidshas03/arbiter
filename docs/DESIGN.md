# Arbiter — design notes

This is the "why", not the "what". The code says what it does; this file records
the decisions that are not obvious from reading it, and — more importantly — the
limits I drew on purpose. If you are evaluating whether this is production-shaped,
the limits section is the honest part to read first.

## The shape of the system

A policy is authored in a small typed DSL (or imported from NARA's GRS CSV),
compiled by a Lark grammar into a typed intermediate representation, and stored
as bitemporal claims. A question (`entity`, `attribute`, context, and two "as of"
dates) is answered by:

1. resolving the entity through an ontology (refuse if the term is ambiguous),
2. selecting the claims in force at the given valid-time and transaction-time,
3. keeping the ones applicable in the query context,
4. asking Z3 whether that set is logically consistent,
5. if not, trying to break the conflict with defeasible authority,
6. returning a typed outcome — including an honest abstention — and a proof.

Abstention is first-class. A confidently wrong answer is the failure mode this
system exists to avoid, so "I can't order these authorities" and "these claims
contradict" are real results, not exceptions.

## Decisions made in the hardening pass

### Durability: an append-only journal, not a snapshot dump

The bitemporal history *is* the asset. A correction never deletes — it closes the
transaction-time window of the old version and inserts a new one — so the store is
already append-only. The SQLite layer mirrors that exactly: `on_add` inserts a
row, `on_correct` closes the old row's `tx_to` and inserts the new row in one
transaction. The in-memory dict in `store.py` is a read cache rebuilt from these
rows on startup; SQLite is the system of record.

Why not dump the dict to JSON on each change: that loses crash-durability between
dumps and can't answer history without loading everything. WAL mode gives durable
commits and lets reads proceed alongside the single writer. A `schema_version`
row guards the format — an unreadable database fails loudly with
`SchemaVersionError` instead of mis-parsing a renamed column.

### Concurrency: single process, serialized writers

Mutations and reads take a reentrant lock on the knowledge base, so writers are
serialized and a reader sees a consistent snapshot. The close-and-insert of a
correction is one locked, journaled event — a reader never catches the old
version closed with the new one not yet landed.

This is **single-process (multi-thread) safety and nothing more.** Two processes
writing the same database is out of scope: SQLite's own locking would serialize
them, but the in-memory caches would diverge, and I did not build the invalidation
to fix that. The honest production answer for multi-writer is one writer process
(or a real database with a shared transaction log). I chose to make the boundary
explicit rather than fake distributed safety.

### Solver time budget → a first-class INDETERMINATE outcome

Z3 can return three things, not two: `sat`, `unsat`, and `unknown` (it hit its
time budget). A reasoning engine that pretends `unknown` is `sat` is worse than
one that crashes. So `check()` carries a per-call millisecond budget (from
`Config.solver_timeout_ms`), and an `unknown` becomes a ConsistencyResult flagged
`indeterminate`, which routes to `Outcome.INDETERMINATE` — "ask again with a
narrower scope or a bigger budget." It fits the abstention-first philosophy
instead of fighting it. The default budget in unit tests is 0 (unbounded) so the
solver tests stay deterministic.

### Error taxonomy: fault ownership drives the split

`ArbiterError` is the root. The subclasses exist where handling differs by *who
owns the fault*: `ParseError`/`IntegrityError` are the author's (bad input, fix
the corpus → HTTP 400), `ConfigError` is the operator's (bad env), `StorageError`
is the environment failing under us (→ HTTP 503, possibly transient). `ParseError`
and `IntegrityError` also subclass `ValueError` on purpose, so existing callers
that catch `ValueError` keep working after the taxonomy tightened.

### Config: one place that reads the environment

Everything tunable (`solver_timeout_ms`, `db_path`, API input ceilings, log level)
is read once from `ARBITER_*` variables, validated, then frozen. The rule the rest
of the codebase follows: nothing else reads `os.environ`.

### Observability: Prometheus text, dependency-free

The metrics module answers the three questions an operator actually asks —
decisions by outcome, solver latency, solver timeouts — in Prometheus exposition
format, with no `prometheus_client` dependency in the core. The format is the
lingua franca, so a real scrape target is a drop-in later. Metrics are per-process
and reset on restart; cross-instance aggregation is the scrape layer's job.

### API hardening

Attacker-controlled input is bounded (edit count and DSL byte size, from config).
`ArbiterError` maps to one JSON envelope with a stable `code`. `/api/health`
reports whether storage is durable and the schema version; `/api/metrics` exposes
the registry.

## A bug the property tests found

The feasible-region derivation picked the binding upper bound by value alone, so
`<= 10 days` and `< 10 days` together reported an *inclusive* bound of 10 — even
though 10 is excluded. Z3's consistency verdict was right; the reported answer was
wrong, which for a retention engine is a real defect (a reader would think 10 days
is allowed). The exhaustive solver-soundness property test caught it on the first
run; the fix breaks value ties toward the strict bound, and
`test_tighter_strict_bound_wins_on_value_tie` pins it. This is the whole argument
for property testing a reasoning engine in one example.

## Known limits (not built, on purpose)

- **Cross-process writers need the Postgres backend.** The default SQLite backend is single-writer (in-process locking only). The optional Postgres backend (`ARBITER_DATABASE_URL`) supports multiple writer processes via the database's MVCC and row locking; there is no distributed consensus beyond what Postgres itself provides.
- **No corpus-scale index.** The in-memory dict is fine for thousands of claims;
  a million would want a real query path. Not built.
- **Auth is API-key + rate-limit only.** Opt-in (`ARBITER_REQUIRE_AUTH`): keys are random tokens stored as SHA-256 hashes, with a per-caller token-bucket limit. There is no OAuth/OIDC, no RBAC, no multi-tenancy, no per-key quotas; for those, front it with a gateway.
- **Metrics do not persist** across restarts, and there is a schema *version
  guard* but no migration *tooling* yet — a v2 schema needs a migration written.
- **Solver budget is wall-clock per check**, not a global request budget.
- **The solver is serialized within a process.** Z3's context is not thread-safe, so consistency checks hold a process-wide lock; one process uses one core for solving. Scale solving with multiple worker processes, each with its own interpreter and Z3 context.

None of these are design flaws; they are scope lines. The reasoning core —
consistency, bitemporality, defeasible authority, proof verification — is the part
built to depth.
