#!/bin/sh
# Does a dark screen cost speed? Loads one model on one phone through the dashboard and probes it in three
# states: screen off (as the cluster runs), screen on, screen on with the cluster app in front. Then puts
# the screen back as it was. usage: screen_ab.sh DEVICE MODEL [TOKENS] [PROBES]
set -u
ROOT="$HOME/.local/share/phone-cluster"
HERE="$(cd "$(dirname "$0")" && pwd)"
D="$1"; MODEL="$2"; TOKENS="${3:-300}"; PROBES="${4:-3}"
DASH="python3 -B $HERE/dash.py"
# A phone listed in state/never-wake.json has a screen that must stay dark (Pixel 9 Pro: defective panel).
if python3 -B -c 'import json,sys
try: sys.exit(0 if sys.argv[2] in json.load(open(sys.argv[1])) else 1)
except Exception: sys.exit(1)' "$ROOT/state/never-wake.json" "$D"; then echo "$D: screen must stay dark (state/never-wake.json), not touched"; exit 5; fi
T=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$D")
HOST=${T%:*}
sh_() { timeout 20 adb -s "$T" shell "$@" </dev/null 2>&1 | tr -d '\r'; }
API=$(timeout 8 adb -s "$T" shell run-as com.distai.app cat files/ports.json 2>/dev/null </dev/null | python3 -B -c 'import json,sys
try: print(json.load(sys.stdin).get("api", 8080))
except Exception: print(8080)')
cap=$($DASH get "/api/cluster/coordinator-tuning?device_id=$D" 400 | sed 's/^200 //')
tuning=$(printf '%s' "$cap" | python3 -B -c 'import json,sys
c=json.load(sys.stdin); f=c["default_cpu_threads"]
print(json.dumps({"cpu_threads": f, "batch_threads": f if f >= 4 else c["default_batch_threads"], "poll": c["default_poll"]}))')
echo "$D: api port $API, thread settings $tuning"
$DASH post /api/cluster/stop '{}' 180 >/dev/null
try=0; out=""
while [ "$try" -lt 5 ]; do
  out=$($DASH post /api/cluster/start "{\"model_id\":\"$MODEL\",\"coordinator_device_id\":\"$D\",\"device_ids\":[\"$D\"],\"context_tokens\":2048,\"coordinator_tuning\":$tuning}" 900)
  case "$out" in 200*) break;; esac
  try=$((try+1)); sleep 15
done
case "$out" in 200*) ;; *) echo "start refused: $(echo "$out" | cut -c1-160)"; exit 2;; esac
i=0; while [ "$i" -lt 60 ]; do curl -s -m 2 -o /dev/null -w '%{http_code}' "http://$HOST:$API/health" | grep -q 200 && break; i=$((i+1)); sleep 2; done
stay=$(sh_ settings get global stay_on_while_plugged_in)
front=$(sh_ "cmd package resolve-activity --brief com.distai.app | tail -1")
probes() {
  n=1; while [ "$n" -le "$PROBES" ]; do
    sh "$HERE/phone_probe.sh" "$T" "$HOST:$API" "$1 probe $n" "$TOKENS" | grep -vE "^busiest|^args" | tr "\n" " " | sed -E "s/pid=[0-9]+ //; s/thermal_status=/th=/; s/battery_decidegC=/batt=/; s/freq_cap_khz cpu0\/4\/7: /cap: /; s/freq_now_khz: /now: /"; echo
    n=$((n+1))
  done
}
probes "screen off"
sh_ "svc power stayon true; input keyevent KEYCODE_WAKEUP; sleep 1; wm dismiss-keyguard" >/dev/null; sleep 3
probes "screen on"
sh_ "am start -n $front" >/dev/null; sleep 3
echo "in front now: $(sh_ "dumpsys window windows | grep -m1 mCurrentFocus" | sed -E 's/.* ([^ ]+)\}$/\1/')"
probes "screen on, app in front"
# Fourth state: the model is loaded while the app is in front, so the app sees the cores it is allowed then.
$DASH post /api/cluster/stop '{}' 180 >/dev/null
sleep 12
sh_ "am start -n $front" >/dev/null; sleep 2
cap=$($DASH get "/api/cluster/coordinator-tuning?device_id=$D" 400 | sed 's/^200 //')
tuning2=$(printf '%s' "$cap" | python3 -B -c 'import json,sys
c=json.load(sys.stdin); f=c["default_cpu_threads"]
print(json.dumps({"cpu_threads": f, "batch_threads": f if f >= 4 else c["default_batch_threads"], "poll": c["default_poll"]}))' 2>/dev/null)
echo "allowed cores with the app in front: $(curl -s -m 4 "http://$HOST:$(timeout 8 adb -s "$T" shell run-as com.distai.app cat files/ports.json 2>/dev/null </dev/null | python3 -B -c 'import json,sys
try: print(json.load(sys.stdin).get("status", 50053))
except Exception: print(50053)')/status" | python3 -B -c 'import json,sys
s=json.load(sys.stdin); print(s.get("allowedCpus"), "mask", s.get("cpuMask"), "fast cores", s.get("bigCores"))' 2>/dev/null), thread settings ${tuning2:-unreadable}"
try=0; out=""
while [ -n "$tuning2" ] && [ "$try" -lt 5 ]; do
  out=$($DASH post /api/cluster/start "{\"model_id\":\"$MODEL\",\"coordinator_device_id\":\"$D\",\"device_ids\":[\"$D\"],\"context_tokens\":2048,\"coordinator_tuning\":$tuning2}" 900)
  case "$out" in 200*) break;; esac
  try=$((try+1)); sleep 15
done
case "$out" in
  200*) i=0; while [ "$i" -lt 60 ]; do curl -s -m 2 -o /dev/null -w '%{http_code}' "http://$HOST:$API/health" | grep -q 200 && break; i=$((i+1)); sleep 2; done
        sh_ "am start -n $front" >/dev/null; sleep 2
        probes "loaded with the app in front" ;;
  *) echo "second start refused: $(echo "$out" | cut -c1-160)" ;;
esac
sh_ "input keyevent KEYCODE_HOME; svc power stayon false; settings put global stay_on_while_plugged_in $stay; input keyevent KEYCODE_SLEEP" >/dev/null
echo "screen put back: stay_on=$(sh_ settings get global stay_on_while_plugged_in) $(sh_ "dumpsys power | grep -m1 -o 'mWakefulness=[A-Za-z]*'")"
$DASH post /api/cluster/stop '{}' 180 | cut -c1-60
