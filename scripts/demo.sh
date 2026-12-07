#!/usr/bin/env bash
#
# Narrated end-to-end demo of Arbiter 2.0.
#
# Walks every outcome the engine can produce, in a story order, then shows the
# proof-carrying decision surviving verification and failing loudly under
# tampering. Each step prints the command it runs so the terminal is the
# documentation.
#
# Usage:
#   ./scripts/demo.sh
# Override the binary if it isn't on PATH:
#   ARBITER="../projects/.venv/bin/arbiter" ./scripts/demo.sh
#
# Note: we do NOT 'set -e'. Several commands are *supposed* to exit non-zero
# (an abstention or a compliance incident is exit 2); that is the point, not a
# failure, so we print the exit code instead of aborting on it.

set -uo pipefail

cd "$(dirname "$0")/.."
ARBITER="${ARBITER:-arbiter}"
KB="src/arbiter/data/knowledge.arb"   # use the in-repo KB, not the installed copy
PROOF="$(mktemp -t arbiter-proof-XXXX.json)"
TAMPERED="$(mktemp -t arbiter-tampered-XXXX.arb)"
trap 'rm -f "$PROOF" "$TAMPERED"' EXIT

step() {
  printf '\n\033[1m── %s\033[0m\n' "$1"
  printf '   expect: %s\n\n' "$2"
}
run() {
  printf '$ %s\n' "$*"
  "$@"
  printf '   [exit %s]\n' "$?"
}

ask()  { run "$ARBITER" --kb "$KB" ask "$@" --as-of 2024-06-01; }

cat <<'BANNER'
============================================================
 Arbiter 2.0 - knowledge consistency & decision engine
 A system that answers only when it can justify one, and
 abstains with a reason when it cannot.
============================================================
BANNER

step "1. Compile the knowledge base" \
     "11 claims, 2 concepts, 2 authority overrides - type-checked"
run "$ARBITER" --kb "$KB" compile

step "2. Compatible maxima are NOT a contradiction" \
     "<=90 and <=30 (EU) both hold; the tighter one binds -> CONDITIONALLY_VALID <= 30"
ask --entity customer_data --attribute retention_window --context jurisdiction=EU

step "3. Same claims, condition not met" \
     "outside the EU the <=30 rule drops out -> VERIFIED <= 90"
ask --entity customer_data --attribute retention_window

step "4. A real conflict that authority resolves in context" \
     "in the EU, eu_compliance outranks global_ops -> VERIFIED <= 30 (T1 defeated)"
ask --entity telemetry --attribute retention_window --context jurisdiction=EU

step "5. Same conflict, no ranking available" \
     "outside the EU neither source outranks the other -> UNRESOLVED_AUTHORITY, exit 2"
ask --entity telemetry --attribute retention_window

step "6. A source that contradicts itself" \
     ">=60 and <=30 under one authority -> CONTRADICTION, refuses to pick, exit 2"
ask --entity audit_log --attribute retention_window

step "7. Ambiguous scope" \
     "'personal_information' maps to two concepts -> AMBIGUOUS_SCOPE, exit 2"
ask --entity personal_information --attribute retention_window

step "8. Nothing on record" \
     "no in-force claim -> INSUFFICIENT_EVIDENCE, exit 2"
ask --entity widget --attribute retention_window

step "9. Bitemporal: the answer depends on when you ask" \
     "billing_record cap is <=90 in 2024 and <=120 from 2025"
run "$ARBITER" --kb "$KB" ask --entity billing_record --attribute retention_window --as-of 2024-06-01
run "$ARBITER" --kb "$KB" ask --entity billing_record --attribute retention_window --as-of 2025-06-01

step "10. Compliance gate" \
     "observed 90 days vs EU-required <=30 -> INCIDENT [high], exit 2"
run "$ARBITER" --kb "$KB" check --entity customer_data --attribute retention_window \
    --observed "90 days" --context jurisdiction=EU --as-of 2024-06-01

step "11. Counterfactual: what would a new rule break?" \
     "hypothetically add >=120 to customer_data -> it contradicts the <=90 cap"
run "$ARBITER" --kb "$KB" simulate \
    --add "claim H: retention_window of customer_data >= 120 days authority global_ops valid from 2024-01-01 ;" \
    --ask customer_data retention_window --as-of 2024-06-01

step "12. Proof-carrying decision + verifier" \
     "issue a proof, verify it, then tamper with the KB and watch verification FAIL"
run "$ARBITER" --kb "$KB" prove --entity customer_data --attribute retention_window \
    --as-of 2024-06-01 --out "$PROOF"
echo
echo "   re-verify against the unchanged KB:"
run "$ARBITER" --kb "$KB" verify "$PROOF"
echo
echo "   now someone quietly edits the 90-day cap to 45 and we re-verify the SAME proof:"
sed 's/customer_data <= 90 days/customer_data <= 45 days/' "$KB" > "$TAMPERED"
run "$ARBITER" --kb "$TAMPERED" verify "$PROOF"

printf '\n\033[1mDone.\033[0m The engine never guessed: it answered when a value was\n'
printf 'justified and abstained (exit 2) with a reason when it was not.\n\n'
