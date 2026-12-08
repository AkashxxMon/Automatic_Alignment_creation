#!/usr/bin/env bash
# Runs the ML pipeline of ml_from_landxml.md after the windows are prepared (scripts/ml/prepare_windows.py).
#   Step 3  fit_weights.py    -> profile A-v1 (CMA-ES, reproduce the engineer)
#   Step 4  train_irl.py      -> profile A-v2 (inverse RL from A-v1)
#   Step 5  train_profile.py  -> vertical profile model (file only)
#   Step 6b beat_engineer.py  -> profile B-v1 (exact cost vs the human route, from A-v2)
# Each step logs to $RUNS/<name>/log.txt; a failing step stops the pipeline. Usage: [FROM=4] scripts/ml/run_all.sh [DATA dir]  (FROM: first step to run, 3 4 5 or 6)
set -euo pipefail
cd "$(dirname "$0")/../.."
PY="${MCA_PYTHON:-../.env/bin/python}"
DATA="${1:-$HOME/MCA/data/train}"
W="$DATA/windows"
RUNS="${RUNS:-scripts/ml/runs}"   # run outputs (model, result.json, log) live in the repo
FROM="${FROM:-3}"
if [ "$FROM" -le 3 ]; then
  echo "$(date +%T) Step 3: CMA-ES -> A-v1"
  "$PY" scripts/ml/fit_weights.py --windows "$W" --out "$RUNS/A-v1" --profile A-v1
fi
if [ "$FROM" -le 4 ]; then
  echo "$(date +%T) Step 4: inverse RL -> A-v2"
  "$PY" scripts/ml/train_irl.py --windows "$W" --out "$RUNS/A-v2" --init A-v1 --profile A-v2
fi
if [ "$FROM" -le 5 ]; then
  echo "$(date +%T) Step 5: vertical profile model"
  "$PY" scripts/ml/train_profile.py --windows "$W" --out "$RUNS/profile"
fi
if [ "$FROM" -le 6 ]; then
  echo "$(date +%T) Step 6b: beat the engineer -> B-v1"
  "$PY" scripts/ml/beat_engineer.py --windows "$W" --cache "$DATA/dem_cache" --out "$RUNS/B-v1" --init A-v2 --profile B-v1
fi
echo "$(date +%T) done"
