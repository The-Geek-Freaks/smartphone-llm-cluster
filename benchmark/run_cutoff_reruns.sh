#!/bin/sh
# After the model series: the tasks that were cut off at 400 tokens (the models were still thinking) are
# run again with room for 1500 tokens, each model again from a cool start. Waits for the series to end.
# usage: run_cutoff_reruns.sh DEVICE SERVER_ON_PHONE SERIES_LOG OUT_LOG
HERE="$(cd "$(dirname "$0")" && pwd)"
D="$1"; BIN="$2"; SERIES="$3"; LOG="$4"
while ! grep -q "series done" "$SERIES" 2>/dev/null; do sleep 10; done
: > "$LOG"
echo "#### Qwythos 9B Q4_K, cut-off tasks again $(date +%T)" >> "$LOG"
EVAL_ARGS="--max-tokens 1500 --timeout 1500 --only code_lesen,uebersetzen" sh "$HERE/run_shell_eval.sh" "$D" "$BIN" "Huihui-Qwythos-9B-Claude-Mythos-5-1M-abliterated-Q4_K.gguf" "Qwythos 9B Q4_K, cut-off tasks" "$HERE/series-qwythos-rerun" 4 f0 >> "$LOG" 2>&1
echo "#### Inkling-2-Mini Mix-12G, cut-off tasks again $(date +%T)" >> "$LOG"
EVAL_ARGS="--max-tokens 1500 --timeout 1500 --only textaufgabe,anweisung_genau" sh "$HERE/run_shell_eval.sh" "$D" "$BIN" "Inkling-2-Mini-abliterated-Mix-12G.gguf" "Inkling-2-Mini Mix-12G, cut-off tasks" "$HERE/series-inkling-rerun" 4 f0 >> "$LOG" 2>&1
echo "#### reruns done $(date +%T)" >> "$LOG"
