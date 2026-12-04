#!/bin/sh
# How much of a split model's time per token is network? Loads the split, counts the coordinator's WLAN
# packets and bytes during one probe and sets them against the measured round-trip time to the workers.
# usage: split_net_share.sh MODEL COORDINATOR "WORKER WORKER ..." [TOKENS]      (LAYERS as for split_probe.sh)
set -u
ROOT="$HOME/.local/share/phone-cluster"
HERE="$(cd "$(dirname "$0")" && pwd)"
MODEL="$1"; HEAD="$2"; WORKERS="$3"; TOKENS="${4:-64}"
DASH="python3 -B $HERE/dash.py"
transport() { python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$1"; }
T=$(transport "$HEAD"); HOST=${T%:*}
ids=$(for D in $HEAD $WORKERS; do printf '"%s",' "$D"; done | sed 's/,$//')
$DASH post /api/cluster/stop '{}' 180 >/dev/null
try=0; out=""
while [ "$try" -lt 8 ]; do
  out=$($DASH post /api/cluster/start "{\"model_id\":\"$MODEL\",\"coordinator_device_id\":\"$HEAD\",\"device_ids\":[$ids],\"context_tokens\":2048${LAYERS:+,\"layer_counts\":$LAYERS}}" 1200)
  case "$out" in 200*) break;; esac
  try=$((try+1)); sleep 15
done
case "$out" in 200*) ;; *) echo "start refused: $(echo "$out" | cut -c1-200)"; exit 2;; esac
i=0; while [ "$i" -lt 90 ]; do curl -s -m 2 -o /dev/null -w '%{http_code}' "http://$HOST:8080/health" | grep -q 200 && break; i=$((i+1)); sleep 2; done
counters() { timeout 10 adb -s "$T" shell "grep -E 'wlan0:' /proc/net/dev" </dev/null | awk '{print $2, $3, $10, $11}'; }
# warm-up, so that the prompt is not part of the count
curl -s -m 300 -H "Content-Type: application/json" -d '{"prompt":"Explain how rain forms in clouds.","n_predict":4,"temperature":0,"cache_prompt":true}' "http://$HOST:8080/completion" >/dev/null
before=$(counters)
result=$(curl -s -m 600 -H "Content-Type: application/json" -d "{\"prompt\":\"Explain how rain forms in clouds.\",\"n_predict\":$TOKENS,\"temperature\":0,\"cache_prompt\":true,\"ignore_eos\":true}" "http://$HOST:8080/completion")
after=$(counters)
rtts=""
for D in $WORKERS; do
  W=$(transport "$D"); WH=${W%:*}
  r=$(timeout 25 adb -s "$T" shell "ping -c 20 -i 0.2 -s 1400 $WH | tail -1" </dev/null 2>/dev/null | grep -oE '= [0-9.]+/[0-9.]+' | cut -d/ -f2)
  echo "round trip $HEAD -> $D: ${r:-?} ms (average of 20, 1400-byte packets)"
  rtts="$rtts ${r:-0}"
done
printf '%s\n%s\n%s\n%s\n' "$before" "$after" "$rtts" "$result" | python3 -B -c '
import json,sys
lines=sys.stdin.read().split("\n",3)
b=[int(x) for x in lines[0].split()]; a=[int(x) for x in lines[1].split()]
rtts=[float(x) for x in lines[2].split() if float(x)>0]
t=json.loads(lines[3])["timings"]
n=t["predicted_n"]; ms=t["predicted_ms"]/n
rx_b,rx_p,tx_b,tx_p=[(y-x)/n for x,y in zip(b,a)]
print("decode %.2f tok/s = %.0f ms per token" % (t["predicted_per_second"], ms))
print("per token on the coordinator WLAN: %.0f packets and %.0f kB sent, %.0f packets and %.0f kB received" % (tx_p, tx_b/1000, rx_p, rx_b/1000))
if rtts:
    avg=sum(rtts)/len(rtts)
    print("average round trip to the workers: %.1f ms" % avg)
    for trips in (2,4,6):
        print("  if a token needs %d request/answer exchanges per worker: %.0f ms of network waiting = %.0f %% of the token time" % (trips, trips*sum(rtts), 100*trips*sum(rtts)/ms))
'
$DASH post /api/cluster/stop '{}' 300 | cut -c1-60
