# Arbiter 2.0 — demo walkthrough

This is the script to run (and the story to tell) when you want to show what the
engine actually does. The whole thing is one command:

```bash
make demo            # or:  ARBITER=../projects/.venv/bin/arbiter ./scripts/demo.sh
```

Every step prints the command it runs and its exit code, so the terminal is the
demo. Below is what each step proves and why it matters. Dates are fixed so the
output is deterministic.

The one idea behind all of it: **a naive system always returns a value; Arbiter
returns one only when it can justify it, and abstains with a reason (exit code
`2`) when it can't.** The interesting steps are the refusals.

---

## The scenarios

The sample knowledge base (`src/arbiter/data/knowledge.arb`) encodes a handful of
deliberately awkward situations. Each `ask` lands on a different outcome.

| # | Command (abridged) | Outcome | Point |
|---|---|---|---|
| 2 | `customer_data` + `jurisdiction=EU` | `CONDITIONALLY_VALID` `<= 30` | Two maxima (`<=90`, EU `<=30`) are **compatible**, not a conflict. The tighter one binds; it's tagged conditional because it only holds in the EU. |
| 3 | `customer_data`, no context | `VERIFIED` `<= 90` | Same KB, condition not met → the EU rule drops out. |
| 4 | `telemetry` + `jurisdiction=EU` | `VERIFIED` `<= 30` | A genuine conflict (`>=60` vs `<=30`) that **authority resolves in context**: in the EU, `eu_compliance` outranks `global_ops`, so the loser (`T1`) is defeated. |
| 5 | `telemetry`, no context | `UNRESOLVED_AUTHORITY` (exit 2) | Same conflict, but outside the EU neither source outranks the other. It **escalates instead of guessing**. |
| 6 | `audit_log` | `CONTRADICTION` (exit 2) | One authority asserts `>=60` and `<=30`. No ranking can save a source that contradicts itself. |
| 7 | `personal_information` | `AMBIGUOUS_SCOPE` (exit 2) | The term maps to two concepts (customer vs employee data). Answering as if it were one would be a quiet, confident error. |
| 8 | `widget` | `INSUFFICIENT_EVIDENCE` (exit 2) | Nothing on record. "I don't know" is a valid, distinct answer. |
| 9 | `billing_record` at 2024 vs 2025 | `<= 90` then `<= 120` | **Bitemporal**: the answer depends on the date you ask about, not when you ask. |

Steps 4 and 6 are the crux. Both are conflicts; one is resolvable and one isn't,
and the engine tells them apart **mathematically** (via the SMT solver) rather
than by a heuristic.

---

## Compliance gate (step 10)

```bash
arbiter check --entity customer_data --attribute retention_window \
  --observed "90 days" --context jurisdiction=EU --as-of 2024-06-01
```

Asks "is 90 days allowed?" against the EU-required `<= 30`. Answer: `INCIDENT
[high]`, exit `2`. This is the shape a CI/CD or data-governance job branches on —
it doesn't have to parse prose, it reads the exit code.

If the engine *can't* determine a required state (e.g. the policy itself
contradicts), compliance returns a `blocked` incident rather than a false pass —
you never get a green light from an indeterminate rule.

---

## Counterfactual (step 11)

```bash
arbiter simulate \
  --add "claim H: retention_window of customer_data >= 120 days authority global_ops valid from 2024-01-01 ;" \
  --ask customer_data retention_window --as-of 2024-06-01
```

"If we added a 120-day floor, what breaks?" → it would contradict the existing
`<= 90` cap. The simulation runs on an isolated clone, so the real knowledge base
is untouched. Useful for "can we safely add this policy?" before you commit it.

---

## Proof-carrying decisions (step 12) — the "verifier"

This is the part people ask about. There are two separate guarantees:

1. **The solver (Z3)** decides *consistency* on every `ask`. It's not string
   matching — it asks a theorem prover whether any value satisfies all claims at
   once, and on failure returns the **minimal** set that conflicts.

2. **The proof/verifier** gives *reproducibility*. `prove` emits a decision plus
   a fingerprint (snapshot hash) of exactly the claims it used:

   ```bash
   arbiter prove --entity customer_data --attribute retention_window \
     --as-of 2024-06-01 --out proof.json
   arbiter verify proof.json                      # PASS
   ```

   Then someone edits the 90-day cap to 45 and we re-verify the **same** proof:

   ```bash
   arbiter verify --kb tampered.arb proof.json    # FAIL: answer changed '<= 90 days' -> '<= 45 days', exit 2
   ```

   The verifier doesn't silently accept the new world — it fails loudly and names
   exactly what drifted. That's what makes a historical decision auditable: you
   can hand someone an answer plus its proof, and they can independently confirm
   it still holds against the current evidence, or see precisely why it no longer
   does.

---

## Running it against your own data

Point `--kb` at any `.arb` file. Start from the sample and `arbiter compile` it to
type-check (unknown units, empty time windows, categorical ordering, duplicate
ids, and missing authorities all fail at compile time, not at query time).
