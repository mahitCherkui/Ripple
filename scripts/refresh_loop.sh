#!/usr/bin/env bash
# Rebuild, retrain and rescore everything on all data recorded so far, every N minutes.
# Each run (scripts/refresh_once.sh, re-read every time) builds into a fresh lake and export,
# so a failure mid-run never replaces the last good one. Every results file is also kept,
# timestamped, in docs/results/history/.
#
#   scripts/refresh_loop.sh [every_minutes=120] [runs=12]
set -uo pipefail
cd "$(dirname "$0")/.."
EVERY=${1:-120}
RUNS=${2:-12}
mkdir -p data/logs docs/results/history
for i in $(seq 1 "$RUNS"); do
  stamp=$(date -u +%Y%m%dT%H%MZ)
  log=data/logs/refresh_$stamp.log
  echo "[$stamp] refresh $i/$RUNS" | tee -a data/logs/refresh.log
  bash scripts/refresh_once.sh > "$log" 2>&1
  status=$?
  for f in arrivals arrival_ablation forecast_austin crash_impact; do
    [ -f docs/results/$f.json ] && cp docs/results/$f.json docs/results/history/${f}_$stamp.json
  done
  echo "[$stamp] exit $status ($log)" | tee -a data/logs/refresh.log
  if [ "$i" -lt "$RUNS" ]; then sleep $((EVERY * 60)); fi  # a bare && would make the loop exit 1
done
