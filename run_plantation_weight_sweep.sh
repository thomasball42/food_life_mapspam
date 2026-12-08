#!/usr/bin/env bash
# Plantation-weight sweep: for each weight, sequentially, compute the weighted AOHs then the
# weighted delta-P (each step only starts once the previous one has finished), then copy every
# weight's 12 scaled delta-P maps - plus the existing unweighted (w1.0) run's - into
# ../outputs_shared/deltap_plantation_weight/w<W>/.
#
# Stops at the first failing step; rerunning skips steps whose outputs are complete, and a
# failed step can be resumed with that driver's --resume --force.
#
# Launch inside a memory-capped cgroup so the whole sweep (every littlejohn worker included)
# can never use more than 25% of the machine's RAM, e.g.:
#
#   systemd-run --user --unit=plantation-weight-sweep \
#       -p MemoryHigh=23% -p MemoryMax=25% -p MemorySwapMax=0 -p Nice=10 -p LimitNOFILE=1048576 \
#       --working-directory="$PWD" \
#       -p StandardOutput=append:"$PWD/data/data_dirs/2010/plantation_weight/logs/sweep.log" \
#       -p StandardError=append:"$PWD/data/data_dirs/2010/plantation_weight/logs/sweep.log" \
#       bash run_plantation_weight_sweep.sh
#
# Weights default to "0.6 0.7 0.8 0.9"; override with WEIGHTS="..." in the environment.
set -euo pipefail

cd "$(dirname "$0")"
source ../.venv/bin/activate

WEIGHTS="${WEIGHTS:-0.6 0.7 0.8 0.9}"
LOG_DIR=data/data_dirs/2010/plantation_weight/logs
mkdir -p "$LOG_DIR"

for w in $WEIGHTS; do
    echo "=== w=$w AOHs start $(date -Is)"
    python3 -u _run_plantation_aohs.py --plantation-weight "$w" >> "$LOG_DIR/aohs_w$w.log" 2>&1
    echo "=== w=$w delta-P start $(date -Is)"
    python3 -u _run_plantation_deltap.py --plantation-weight "$w" >> "$LOG_DIR/deltap_w$w.log" 2>&1
    echo "=== w=$w done $(date -Is)"
done

echo "=== collect start $(date -Is)"
# shellcheck disable=SC2086
python3 -u _collect_weighted_deltap.py --weights 1.0 $WEIGHTS
echo "=== sweep done $(date -Is)"
