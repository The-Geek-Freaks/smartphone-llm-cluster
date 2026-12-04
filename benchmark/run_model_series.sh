#!/bin/sh
# Evaluates several models one after another on one phone with run_shell_eval.sh, each from a cool start.
# usage: run_model_series.sh DEVICE SERVER_ON_PHONE LOG "MODEL_FILE|LABEL|OUT_PREFIX|THREADS|MASK" ...
HERE="$(cd "$(dirname "$0")" && pwd)"
D="$1"; BIN="$2"; LOG="$3"; shift 3
: > "$LOG"
for entry in "$@"; do
  model=${entry%%|*}; rest=${entry#*|}; label=${rest%%|*}; rest=${rest#*|}; out=${rest%%|*}; rest=${rest#*|}; th=${rest%%|*}; mask=${rest#*|}
  echo "#### $label ($model) $(date +%T)" >> "$LOG"
  sh "$HERE/run_shell_eval.sh" "$D" "$BIN" "$model" "$label" "$out" "$th" "$mask" >> "$LOG" 2>&1
done
echo "#### series done $(date +%T)" >> "$LOG"
