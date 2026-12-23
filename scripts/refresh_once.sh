#!/usr/bin/env bash
# One full refresh on all data recorded so far. Called by refresh_loop.sh, re-read every run.
# Each step's duration goes to data/logs/refresh_timing.log.
set -uo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}  # containers set PY=python
# one refresh at a time: runs share data/lake.next and data/export/v1.next
# (mkdir is atomic and works on macOS, which has no flock)
LOCK=data/logs/refresh.lock
mkdir -p data/logs
if ! mkdir "$LOCK" 2>/dev/null; then
  OWNER=$(cat "$LOCK/pid" 2>/dev/null || true)
  # a killed refresh cannot clean up: take over a lock whose owner is gone, or one that was never
  # signed and is over a minute old
  if { [ -n "$OWNER" ] && ! kill -0 "$OWNER" 2>/dev/null; } ||
     { [ -z "$OWNER" ] && [ -n "$(find "$LOCK" -maxdepth 0 -mmin +1 2>/dev/null)" ]; }; then
    echo "taking over the lock of a refresh that died (pid ${OWNER:-unknown})" >&2
    rm -f "$LOCK/pid" && rmdir "$LOCK" && mkdir "$LOCK" || exit 75
  else
    echo "another refresh is running ($LOCK exists); skipping" >&2
    exit 75  # not a success: nothing was refreshed
  fi
fi
echo $$ > "$LOCK/pid"
trap 'rm -f "$LOCK/pid"; rmdir "$LOCK"' EXIT
STAMP=$(date -u +%Y%m%dT%H%MZ)

step() {  # step <name> <command...>: run, time it, stop the refresh on failure
  local name=$1; shift
  local t0=$SECONDS
  "$@"
  local rc=$?
  echo "$STAMP $name $((SECONDS - t0))s rc=$rc" >> data/logs/refresh_timing.log
  return $rc
}

rm -rf data/lake.next
step build $PY -m pipeline.build --raw data/raw --lake data/lake.next || exit 1
rm -rf data/lake.prev && { [ -d data/lake ] && mv data/lake data/lake.prev || true; }
mv data/lake.next data/lake
step score_arrivals $PY -m evaluation.score_arrivals --lake data/lake --raw data/raw --tune || exit 1
# the ablation replays everything 5 times: once every 6 hours is enough to track it
if [ $(( $(date -u +%H) % 6 )) -eq 0 ] || [ ! -f docs/results/arrival_ablation.json ]; then
  step ablation $PY -m evaluation.ablation --lake data/lake --raw data/raw || exit 1
fi
step score_live $PY -m evaluation.score_live --log data/live_log --lake data/lake || echo "score_live failed (non-fatal)"
# the engine picks the new file up by itself within a minute
step delay_model $PY -m models.delay_growth --out data/engine/delay_model.json --arrivals data/engine/arrivals.csv || echo "delay_model failed (non-fatal)"
step drift $PY -m evaluation.drift --lake data/lake || echo "drift failed (non-fatal)"
step forecast $PY -m evaluation.score_forecast --lake data/lake || exit 1
step impact $PY -m evaluation.impact_report --lake data/lake || exit 1
step export $PY -m evaluation.export --lake data/lake --raw data/raw --out data/export/v1.next || exit 1
cp docs/results/crash_impact.json data/export/v1.next/crash_impact.json
step health $PY -m evaluation.health --raw data/raw --out data/export/v1.next/health.json || exit 1
# never publish an export that breaks the schemas in schemas/: keep serving the last good one
step contract $PY -m evaluation.contract data/export/v1.next || exit 1
# keep the live 15 s arrivals (evaluation/live.py) if that loop is running: it writes them
# fresher than this hourly snapshot. The swap lock stops both moving folders at once.
SWAP=data/export/.swap.lock
GOT=0
for _ in $(seq 1 50); do mkdir "$SWAP" 2>/dev/null && { GOT=1; break; }; sleep 0.2; done
if [ "$GOT" = 0 ]; then
  echo "could not get $SWAP in 10 s; keeping the last export" >&2
  exit 1
fi
if [ -f data/export/v1/live.json ] && [ -d data/export/v1/arrivals ]; then
  rm -rf data/export/v1.next/arrivals && mv data/export/v1/arrivals data/export/v1.next/arrivals
  cp data/export/v1/live.json data/export/v1.next/live.json
fi
rm -rf data/export/v1 && mv data/export/v1.next data/export/v1
rmdir "$SWAP"
step results $PY scripts/write_results.py
