#!/bin/sh
# Compares thread settings for one model on one phone. For each setting: stop, start through the dashboard
# with that setting, wait until the battery is at or below START_DECI (tenths of a degree C) so that every
# setting starts equally cool, then two probes with a long prompt (prompt speed) and a short decode.
# usage: tuning_ab.sh DEVICE MODEL "CPU:BATCH:POLL CPU:BATCH:POLL ..." [ROUNDS] [START_DECI] [TOKENS]
set -u
ROOT="$HOME/.local/share/phone-cluster"
HERE="$(cd "$(dirname "$0")" && pwd)"
D="$1"; MODEL="$2"; SETTINGS="$3"; ROUNDS="${4:-2}"; START="${5:-360}"; TOKENS="${6:-24}"
DASH="python3 -B $HERE/dash.py"
T=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$D")
HOST=${T%:*}
PF="$HERE/probe_prompt_long.txt"
temp() { adb -s "$T" shell dumpsys battery </dev/null | grep -m1 temperature | tr -dc 0-9; }
r=1
while [ "$r" -le "$ROUNDS" ]; do
  for s in $SETTINGS; do
    c=${s%%:*}; rest=${s#*:}; b=${rest%%:*}; p=${rest#*:}
    $DASH post /api/cluster/stop '{}' 180 >/dev/null
    # Right after a stop the dashboard may not have fresh readings of the phone yet and refuses: try again.
    try=0; out=""
    while [ "$try" -lt 5 ]; do
      out=$($DASH post /api/cluster/start "{\"model_id\":\"$MODEL\",\"coordinator_device_id\":\"$D\",\"device_ids\":[\"$D\"],\"context_tokens\":2048,\"coordinator_tuning\":{\"cpu_threads\":$c,\"batch_threads\":$b,\"poll\":$p}}" 900)
      case "$out" in 200*) break;; esac
      try=$((try+1)); sleep 15
    done
    case "$out" in 200*) ;; *) echo "== round $r setting $s: start refused: $(echo "$out" | cut -c1-160)"; continue;; esac
    i=0; while [ "$i" -lt 60 ]; do curl -s -m 2 -o /dev/null -w '%{http_code}' "http://$HOST:8080/health" | grep -q 200 && break; i=$((i+1)); sleep 2; done
    i=0; while [ "$(temp)" -gt "$START" ] && [ "$i" -lt 60 ]; do i=$((i+1)); sleep 5; done
    for n in 1 2; do
      sh "$HERE/phone_probe.sh" "$T" "$HOST:8080" "round $r setting $s probe $n" "$TOKENS" "$PF" | grep -vE "^busiest" | tr "\n" " " | sed -E "s/pid=[0-9]+ //; s/freq_now_khz: /now: /"; echo
    done
  done
  r=$((r+1))
done
$DASH post /api/cluster/stop '{}' 180 | cut -c1-80
