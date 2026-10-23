#!/usr/bin/env bash
# Entry point for cron: runs the report and appends its output to tracker.log next to this script.
# Extra arguments are passed through, e.g. ./run.sh --dry-run
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

# cron's PATH rarely includes conda, so look in the usual install locations.
# Set CONDA=/path/to/bin/conda in the crontab if it lives somewhere else.
if [[ -z "${CONDA:-}" ]]; then
    for candidate in "$(command -v conda || true)" "$HOME"/{miniforge3,miniconda3,anaconda3}/bin/conda /opt/{conda,miniforge3,miniconda3,anaconda3}/bin/conda; do
        if [[ -x "$candidate" ]]; then CONDA="$candidate"; break; fi
    done
fi
if [[ -z "${CONDA:-}" ]]; then
    echo "$(date '+%F %T') conda not found; set CONDA in the crontab" >> tracker.log
    exit 1
fi

{
    echo "=== $(date '+%F %T') ==="
    "$CONDA" run --no-capture-output -n onshape-tracker python -m onshape_tracker "$@"
} >> tracker.log 2>&1
