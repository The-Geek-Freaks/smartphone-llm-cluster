#!/bin/sh
# Stops a running comparison, unloads whatever the dashboard manages on the Pixel, loads Mistral 7B and evaluates it.
# Mistral stays loaded afterwards.
set -u
ROOT="$HOME/.local/share/phone-cluster"
DASH="python3 -B $ROOT/benchmark/tools/dash.py"
OLD="Mistral-7B-Instruct-v0.3-Q4_K_M.gguf"
T=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["Pixel9Pro"])' "$ROOT/state/registry.json")
HOST=${T%:*}
for pid in $(pgrep -f '^sh run_model_compare.sh') $(pgrep -f '^python3 -B .*model_eval.py'); do kill "$pid" 2>/dev/null; done
sleep 8
current=$($DASH state | python3 -c 'import json,sys; s=json.load(sys.stdin); print(s.get("model") if s.get("state") == "active" else "")')
echo "$(date +%T) managed model: ${current:-none}"
if [ -n "$current" ] && [ "$current" != "$OLD" ]; then
  $DASH action model.unload "$current" | cut -c1-120
  $DASH wait 180 | tail -2 | cut -c1-200
fi
if [ "$current" != "$OLD" ]; then
  $DASH action model.load "$OLD" | cut -c1-120
  $DASH wait 600 | tail -2 | cut -c1-240
fi
echo "$(date +%T) evaluating $OLD"
python3 -B "$ROOT/benchmark/model_eval.py" "$HOST:8080" --label "Mistral 7B Q4_K_M" --max-tokens 400 --out "$ROOT/benchmark/eval-mistral-pixel-20261204.json" 2>&1 | cut -c1-300
echo "$(date +%T) ALL DONE"
