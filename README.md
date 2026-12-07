# arbiter

A decision engine for operational knowledge that disagrees with itself. You give
it claims — retention windows, rate limits, rollout states — each with an
authority, a time window, and the context it applies in. You ask a question. It
tells you one of a few things: the sources agree and here is the answer; they
technically differ but are compatible and here is the binding one; they genuinely
contradict and here is why it refuses to pick; or the question is ambiguous or
unsupported and it abstains. Every non-abstaining answer comes with a proof you
can re-check.

The point is the refusals. A system that always answers is easy. A system that
knows *when not to* — and can show its work — is the hard part, and it's the part
that matters when the answer feeds a compliance gate or a deploy.

## Why the obvious approach fails

The naive version is "collect the relevant statements, if they match return it."
Three things break that, and each one is a different kind of wrong answer:

1. **Different is not contradictory.** "Retention ≤ 90 days" and "retention ≤ 30
   days" are not a conflict — the tighter one binds and both hold. "≥ 60 days"
   and "≤ 30 days" *are* a conflict — nothing satisfies both. String comparison
   can't tell these apart; you need something that actually reasons about the
   constraints. Arbiter hands both cases to an SMT solver (Z3) and asks whether a
   satisfying value exists.

2. **Conflicts are often fine, if you can rank the sources.** Two live rules can
   disagree and still have a determinate answer, because one source outranks the
   other *in this context*. EU compliance overrides global ops, but only when the
   jurisdiction is EU. Authority is a context-dependent partial order, not a
   number, and "newest wins" / "highest tier wins" both give wrong answers.

3. **The same words can mean different things.** "personal_information" might
   refer to customer data or employee data, which have different rules. Answering
   as if it's one of them is a quiet, confident error. If the term is ambiguous,
   the honest output is "ambiguous," not a guess.

Naive retrieval collapses all of these into "here's a number." The job is to keep
them apart and to abstain loudly on the ones that can't be resolved.

## Architecture

This is a **modular monolith**, on purpose. The spec sketched Kafka, Postgres,
Neo4j, and a service mesh; none of that earns its keep at this size, and premature
extraction would bury the actual logic under transport. The seams are drawn so
that if load ever justified it, the store, the solver, and the DSL front-end could
be pulled out without rewriting the reasoning. They haven't, so they aren't.

```
core/units.py         dimensional normalization (days/weeks/months -> base unit)
core/ir.py            typed claim IR: op, quantity|category, bitemporal window,
                      context conditions, provenance (evidence hash)
core/dsl.py           Lark LALR grammar + transformer -> typed Program
                      (concept / authority-override / claim statements)
core/ontology.py      term -> concept resolution; multi-candidate = ambiguous
core/authority.py     defeasible override graph (networkx), context-scoped,
                      cycle-checked
core/store.py         bitemporal knowledge base; corrections close tx-time,
                      queries are point-in-time; content-hash snapshots
core/constraints.py   the solver layer: Z3 over reals (numeric) or ints
                      (categorical); SAT => binding interval, UNSAT => minimal
                      unsat core = the claims actually in conflict
core/decide.py        outcome logic: VERIFIED / CONDITIONALLY_VALID /
                      CONTRADICTION / UNRESOLVED_AUTHORITY / AMBIGUOUS_SCOPE /
                      INSUFFICIENT_EVIDENCE, with authority defeasance on conflict
core/proof.py         build + verify proof-carrying decisions
core/tms.py           truth maintenance: which cached decisions a change invalidates
core/counterfactual.py  what-if over an isolated clone of the KB
core/engine.py        orchestration: ask / prove / check_compliance / simulate
core/cli.py           `arbiter ask|compile|check|simulate`; abstain -> exit 2
```

### Key design calls and the reasoning

- **The solver decides consistency, not the code.** `constraints.check` asserts
  every applicable claim into Z3 with `assert_and_track` and either reads a model
  (and derives the binding interval from the claims, not from an arbitrary witness
  value) or pulls the **unsat core**. The core is why the refusals are precise: of
  three claims, it names the two that actually can't coexist and leaves the
  innocent one out. `test_unsat_core_is_minimal` pins this.

- **Contradiction and unresolved-authority are different outcomes.** When the
  solver says UNSAT, Arbiter tries to *defease*: drop claims that are dominated in
  the current context and re-check. If the survivors are consistent, that's a
  VERIFIED answer with a recorded `defeated` map (this is how EU wins in-EU). If
  nothing can be dropped because the authorities are incomparable here, that's
  `UNRESOLVED_AUTHORITY` — escalate, don't guess. If they're the *same* authority,
  that's a flat `CONTRADICTION` — the source contradicts itself. These three get
  different exit behavior because they mean different things operationally.

- **Compatible maxima are a first-class good outcome.** `≤ 90` plus an EU-only
  `≤ 30` returns `CONDITIONALLY_VALID` with answer `≤ 30` and the condition
  stated. It is neither a conflict nor an unconditional fact, and flattening it to
  either loses real information.

- **Bitemporal, because corrections are not edits.** Every claim carries valid
  time (when it's true of the world) and transaction time (when we recorded it).
  A retroactive correction closes the old record's transaction window and opens a
  new one; querying `as_of_tx` in the past reproduces what we *believed then*.
  This is what makes an answer auditable after the fact instead of silently
  overwritten. `test_transaction_time_retroactive_correction` walks it.

- **Proofs over trust.** A decision ships with the snapshot hash of the claims it
  used and their individual evidence hashes; `proof.verify` re-runs the decision
  and checks the snapshot still matches. Change one claim's wording and the proof
  fails loudly rather than drifting.

- **Abstention is machine-readable.** `ask` and `check` exit `2` whenever the
  engine declines to answer (contradiction, unresolved authority, ambiguity,
  insufficient evidence). A deploy gate or compliance job can branch on "the
  knowledge base can't give a clean answer" without parsing prose.

## What actually broke in testing

- **The LALR grammar fought back.** The first DSL returned a bare list of claims;
  folding in `concept` and `authority ... overrides ... when` statements caused
  reduce/reduce conflicts until the clause list was made explicitly terminated
  (every clause set ends at `;`) and keywords were pinned as terminals rather than
  inferred.
- **Z3 over-blamed.** An early version reported every asserted claim as conflicting
  on UNSAT, because it read the full assertion set instead of the unsat core. The
  minimal-core test exists specifically because the first cut failed it.
- **Binding value came out wrong from the model.** Reading the satisfying value
  straight from Z3's model gave arbitrary witnesses (e.g. 17 for "≤ 90"). The
  binding interval is now derived from the claim bounds themselves; the solver is
  only asked *whether* a value exists, not *which*.
- **Months bit twice.** `month = 30 days` is wrong on a calendar and right for
  retention windows written in round units; stating it as a deliberate
  approximation in `units.py` is the honest version, not pretending it's exact.

## Known limits

- The DSL is the only input path; there is no NL extraction here (that lives in
  the v1 retrieval front-end, kept as a separate module). That's deliberate —
  reasoning over claims you *trust* is a different problem from deciding which
  claims exist.
- `month≈30`, `year≈365`. Fine for policy windows, wrong for anything date-exact.
- Categorical reasoning handles equality / inequality over symbols, not arbitrary
  taxonomic subsumption. Good enough for rollout states; not a general ontology
  reasoner.

## Run it

Two commands show everything:

```bash
make test     # the full test suite
make demo     # narrated walk through every outcome + the proof verifier
```

`make demo` runs [`scripts/demo.sh`](scripts/demo.sh); the annotated walkthrough
of what each step proves is in [`docs/DEMO.md`](docs/DEMO.md).

### Visual demo (web UI)

For a clickable version — query builder, color-coded outcomes, the conflicting
and defeated claims highlighted, and a live "verify proof / tamper the KB"
toggle — install the optional web extra and serve it:

```bash
pip install '.[web]'
arbiter serve                 # http://127.0.0.1:8000  (API docs at /api/docs)
```

The browser talks to a thin FastAPI layer (`src/arbiter/web/`) that adds no
reasoning of its own — it just renders what `arbiter.core` decides.

Individual commands:

```bash
python3 -m venv .venv && .venv/bin/pip install ./arbiter   # from the repo root

# compatible maxima -> conditionally valid
arbiter ask --entity customer_data --attribute retention_window --context jurisdiction=EU --as-of 2024-06-01

# authority resolves the conflict in-jurisdiction; abstains (exit 2) outside it
arbiter ask --entity telemetry --attribute retention_window --context jurisdiction=EU --as-of 2024-06-01
arbiter ask --entity telemetry --attribute retention_window --as-of 2024-06-01 ; echo "exit=$?"

# self-contradiction, proof-carrying answer, compliance gate, what-if
arbiter ask --entity audit_log --attribute retention_window --as-of 2024-06-01
arbiter ask --entity customer_data --attribute retention_window --as-of 2024-06-01 --verify --json
arbiter check --entity customer_data --attribute retention_window --observed "90 days" --context jurisdiction=EU --as-of 2024-06-01
arbiter simulate --add "claim H: retention_window of customer_data >= 120 days authority global_ops valid from 2024-01-01 ;" \
                 --ask customer_data retention_window --as-of 2024-06-01

# proof-carrying decision: issue a proof, then re-verify it (fails loudly if the KB drifts)
arbiter prove  --entity customer_data --attribute retention_window --as-of 2024-06-01 --out proof.json
arbiter verify proof.json
```

Tests (no install needed; `conftest.py` puts `src/` on the path):

```bash
cd arbiter && ../.venv/bin/python -m pytest
```

## Resume bullets

- Built a knowledge-consistency engine that uses an SMT solver (Z3) to tell
  compatible claims apart from genuine contradictions, returning minimal unsat
  cores so refusals name exactly the conflicting sources.
- Modeled authority as a context-dependent defeasible override graph, so the
  engine auto-resolves conflicts when one source outranks another in context and
  escalates (rather than guessing) when it can't — six distinct, machine-readable
  outcomes including explicit abstention.
- Made decisions auditable with bitemporal storage (point-in-time queries,
  non-destructive retroactive corrections) and proof-carrying results verified
  against content-hashed snapshots; shipped as a modular monolith with service
  seams left un-extracted until load justifies it.
