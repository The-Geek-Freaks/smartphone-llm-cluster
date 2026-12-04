#!/bin/sh
# Bluetooth heartbeat on the whole fleet.
#   ble_rollout.sh state                 read-only: agent version, permissions, Bluetooth, role state per phone
#   ble_rollout.sh apply APK "LISTENERS" install the agent where older than WANT (environment, default 7), grant what the phone's Android needs,
#                                        every phone sends under its registry name, the named phones also listen
#   ble_rollout.sh sightings "LISTENERS" what the listeners have heard
# Way back per phone: action com.herd.phoneagent.ble.STOP (both roles off); previous agent build:
# adb install -r -d apk/HerdPhoneAgent-wifi-guard-v6-debug.apk
set -u
ROOT="$HOME/.local/share/phone-cluster"
MODE="${1:?state|apply|sightings}"
PKG=com.herd.phoneagent
SVC="$PKG/.BleHeartbeatService"
# ONLY="Flip4 Phone06" in the environment limits every mode to the named phones.
devices() { python3 -B -c 'import json,sys
only=sys.argv[2].split()
for k,v in json.load(open(sys.argv[1])).items():
    if v and (not only or k in only): print(k, v)' "$ROOT/state/registry.json" "${ONLY:-}"; }
sh_() { T="$1"; shift; timeout 12 adb -s "$T" shell "$@" </dev/null 2>&1 | tr -d '\r'; }
state_line() {
  D="$1"; T="$2"
  api=$(sh_ "$T" getprop ro.build.version.sdk)
  ver=$(sh_ "$T" "dumpsys package $PKG 2>/dev/null | grep versionCode | head -1 | sed -E 's/.*versionCode=([0-9]+).*/\1/'")
  bt=$(sh_ "$T" settings get global bluetooth_on)
  st=$(timeout 8 adb -s "$T" exec-out run-as $PKG cat files/herd/ble-state.json </dev/null 2>/dev/null | python3 -B -c 'import json,sys
try:
    s=json.load(sys.stdin); print("sending=%s listening=%s slot=%s err=%s/%s bt=%s enable=%s x%s" % (s.get("sending"), s.get("listening"), s.get("slot"), s.get("send_error"), s.get("listen_error"), s.get("bluetooth"), s.get("bt_enable_result"), s.get("bt_enable_attempts")))
except Exception: print("no state file")')
  echo "$D | api $api | agent ${ver:-none} | bluetooth_on=$bt | $st"
}
case "$MODE" in
state)
  devices | while read -r D T; do state_line "$D" "$T"; done
  ;;
apply)
  APK="${2:?apk}"; LISTENERS=" ${3:-} "
  devices | while read -r D T; do
    api=$(sh_ "$T" getprop ro.build.version.sdk)
    ver=$(sh_ "$T" "dumpsys package $PKG 2>/dev/null | grep versionCode | head -1 | sed -E 's/.*versionCode=([0-9]+).*/\1/'")
    case "$api" in ''|*[!0-9]*) echo "$D: no answer over adb, skipped"; continue;; esac
    if [ "${ver:-0}" -lt "${WANT:-7}" ] 2>/dev/null; then echo "$D: install -> $(timeout 150 adb -s "$T" install -r "$APK" </dev/null 2>&1 | tail -1 | cut -c1-120)"; fi
    sh_ "$T" svc bluetooth enable >/dev/null
    if [ "$api" -ge 31 ]; then perms="BLUETOOTH_ADVERTISE BLUETOOTH_SCAN BLUETOOTH_CONNECT"; else perms="ACCESS_FINE_LOCATION ACCESS_COARSE_LOCATION"; fi
    for p in $perms; do
      r=$(sh_ "$T" pm grant $PKG android.permission.$p | head -1 | cut -c1-110)
      [ -n "$r" ] && echo "$D: grant $p -> $r"
    done
    sleep 3
    echo "$D: send  -> $(sh_ "$T" am start-foreground-service -n $SVC -a $PKG.ble.SEND_ON --es slot "$D" | tail -1 | cut -c1-120)"
    case "$LISTENERS" in *" $D "*) echo "$D: listen -> $(sh_ "$T" am start-foreground-service -n $SVC -a $PKG.ble.LISTEN_ON | tail -1 | cut -c1-120)";; esac
  done
  sleep 20
  devices | while read -r D T; do state_line "$D" "$T"; done
  ;;
sightings)
  for D in ${2:?listeners}; do
    T=$(python3 -B -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$D")
    echo "== heard by $D"
    timeout 8 adb -s "$T" exec-out run-as $PKG cat files/herd/ble-sightings.json </dev/null 2>/dev/null | python3 -B -c 'import json,sys
names=sys.argv[1:]
def ident(n):
    h=0x811C9DC5
    for c in n.encode(): h=((h^c)*0x01000193)&0xFFFFFFFF
    return "%04x" % (((h>>16)^h)&0xFFFF)
known={ident(n):n for n in names}
try:
    d=json.load(sys.stdin)
    for s in sorted(d.get("sightings",[]), key=lambda s: s.get("age_ms",0)):
        i=s.get("id"); i=("%04x" % i) if isinstance(i,int) else str(i)
        print("  %-12s id %s rssi %s dBm, heard %.0f s ago, counter moved %.0f s ago, battery %s" % (known.get(i,"?"), i, s.get("rssi_dbm"), s.get("age_ms",0)/1000, s.get("counter_age_ms",0)/1000, s.get("battery_pct")))
    print("  rejected packets:", d.get("rejected_packets"))
except Exception as e: print("  no sightings file:", type(e).__name__)' $(devices | cut -d' ' -f1)
  done
  ;;
*) echo "usage: $0 state | apply APK \"LISTENERS\" | sightings \"LISTENERS\""; exit 1;;
esac
