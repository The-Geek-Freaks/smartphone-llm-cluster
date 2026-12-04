#!/bin/sh
# Speed of a model that is split over several phones (llama.cpp RPC), loaded through the dashboard.
# Before the load the worker apps on the named phones are restarted with the app in front, so that their
# compute threads get the cores Android allows a foreground app (skipped with RESTART=no).
# usage: split_probe.sh MODEL COORDINATOR "WORKER WORKER ..." LABEL [TOKENS] [PROBES]
set -u
ROOT="$HOME/.local/share/phone-cluster"
HERE="$(cd "$(dirname "$0")" && pwd)"
MODEL="$1"; HEAD="$2"; WORKERS="$3"; LABEL="$4"; TOKENS="${5:-48}"; PROBES="${6:-3}"
DASH="python3 -B $HERE/dash.py"
transport() { python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$1"; }
never() { python3 -B -c 'import json,sys
try: sys.exit(0 if sys.argv[2] in json.load(open(sys.argv[1])) else 1)
except Exception: sys.exit(1)' "$ROOT/state/never-wake.json" "$1"; }
if [ "${RESTART:-yes}" = yes ]; then
  for D in $HEAD $WORKERS; do
    T=$(transport "$D")
    if never "$D"; then echo "$D: screen must stay dark, app restarted without bringing it to the front"; front=""; else front='a=$(cmd package resolve-activity --brief com.distai.app | tail -1); am start -n "$a" >/dev/null 2>&1; sleep 2;'; fi
    timeout 30 adb -s "$T" shell "am force-stop com.distai.app; sleep 1; $front am start-foreground-service --user 0 -n com.distai.app/.NodeService -a worker_restore >/dev/null 2>&1" </dev/null >/dev/null 2>&1
  done
  sleep 20
fi
for D in $HEAD $WORKERS; do
  T=$(transport "$D")
  echo "$D: $(timeout 12 adb -s "$T" shell 'p=$(pgrep -f rpcserver | head -1); echo "screen=$(dumpsys power | grep -o "mWakefulness=[A-Za-z]*" | head -1 | cut -d= -f2) app_in_front=$(dumpsys window | grep mCurrentFocus | grep -c com.distai.app) worker_threads=$(tr "\0" " " < /proc/$p/cmdline | grep -oE "(-t|-C) [0-9a-fx]+" | tr "\n" " ") worker_cores=$(cat /proc/$p/task/*/status 2>/dev/null | grep Cpus_allowed_list | cut -f2 | sort -u | tr "\n" " ")"' </dev/null 2>/dev/null | tr -d '\r')"
done
ids=$(for D in $HEAD $WORKERS; do printf '"%s",' "$D"; done | sed 's/,$//')
$DASH post /api/cluster/stop '{}' 180 >/dev/null
try=0; out=""
while [ "$try" -lt 8 ]; do
  # LAYERS in the environment forces the split, e.g. LAYERS='{"OnePlus8Pro":11,"Flip4":10,"Blackview":11}' (sum = layers of the model)
  out=$($DASH post /api/cluster/start "{\"model_id\":\"$MODEL\",\"coordinator_device_id\":\"$HEAD\",\"device_ids\":[$ids],\"context_tokens\":2048${LAYERS:+,\"layer_counts\":$LAYERS}}" 1200)
  case "$out" in 200*) break;; esac
  try=$((try+1)); sleep 15
done
case "$out" in 200*) ;; *) echo "start refused: $(echo "$out" | cut -c1-200)"; exit 2;; esac
echo "$out" | python3 -B -c 'import json,sys
raw=sys.stdin.read(); body=raw.split(" ",1)[1]; p=json.loads(body).get("plan") or {}
print("split:", [(a.get("device_id"), a.get("layer_start"), a.get("layer_end_exclusive")) for a in p.get("assignments",[])])'
T=$(transport "$HEAD"); HOST=${T%:*}
API=$(timeout 8 adb -s "$T" shell run-as com.distai.app cat files/ports.json 2>/dev/null </dev/null | python3 -B -c 'import json,sys
try: print(json.load(sys.stdin).get("api", 8080))
except Exception: print(8080)')
i=0; while [ "$i" -lt 90 ]; do curl -s -m 2 -o /dev/null -w '%{http_code}' "http://$HOST:$API/health" | grep -q 200 && break; i=$((i+1)); sleep 2; done
n=1; while [ "$n" -le "$PROBES" ]; do
  curl -s -m 600 -H "Content-Type: application/json" -d "{\"prompt\":\"Explain how rain forms in clouds.\",\"n_predict\":$TOKENS,\"temperature\":0,\"cache_prompt\":false,\"ignore_eos\":true}" "http://$HOST:$API/completion" | python3 -B -c '
import json,sys
try:
    t=json.load(sys.stdin)["timings"]; print("%s probe: decode tok/s %.2f (%d tokens) | prompt tok/s %.1f" % (sys.argv[1], t["predicted_per_second"], t["predicted_n"], t["prompt_per_second"]))
except Exception as e: print(sys.argv[1], "probe: no result:", type(e).__name__)' "$LABEL"
  n=$((n+1))
done
$DASH post /api/cluster/stop '{}' 300 | cut -c1-60
