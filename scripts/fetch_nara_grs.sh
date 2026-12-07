#!/usr/bin/env bash
# Download NARA's machine-implementable General Records Schedules CSV.
# Source of truth: https://www.archives.gov/records-mgmt/grs/machine-implementable-grs
set -euo pipefail
cd "$(dirname "$0")/.."
DEST=src/arbiter/data/nara_grs.csv
URL="https://www.archives.gov/files/records-mgmt/grs/grs-csv-transmittal37.csv"
UA="arbiter/0.1 (+local; NARA GRS research)"
echo "fetching $URL ..."
curl -fsSL -A "$UA" -o "$DEST" "$URL"
wc -l "$DEST"
echo "done -> $DEST"
echo "try:  arbiter --kb $DEST ask --entity grs_3_2_020 --attribute retention_window"
