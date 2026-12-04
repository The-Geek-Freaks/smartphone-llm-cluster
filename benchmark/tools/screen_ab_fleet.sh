#!/bin/sh
# Runs screen_ab.sh on several phones one after another and keeps only the lines that matter.
# usage: screen_ab_fleet.sh MODEL "DEVICE DEVICE ..." OUT_LOG
HERE="$(cd "$(dirname "$0")" && pwd)"
MODEL="$1"; OUT="$3"
: > "$OUT"
for D in $2; do
  echo "#### $D $(date +%T)" >> "$OUT"
  sh "$HERE/screen_ab.sh" "$D" "$MODEL" 300 3 >> "$OUT" 2>&1
done
echo "#### done $(date +%T)" >> "$OUT"
