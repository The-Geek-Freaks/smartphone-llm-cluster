#!/bin/sh
# Installs the agent app with the Bluetooth heartbeat on a sender and a listener phone and reads the result.
# Usage: ble_canary.sh APK SENDER LISTENER     (both API 31 or newer)
# Way back: adb install -r -d apk/HerdPhoneAgent-wifi-guard-v6-debug.apk and the action com.herd.phoneagent.ble.STOP.
set -u
ROOT="$HOME/.local/share/phone-cluster"
APK="$1"; SENDER="$2"; LISTENER="$3"
transport() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$ROOT/state/registry.json" "$1"; }
prepare() {
  T=$(transport "$1")
  timeout 120 adb -s "$T" install -r "$APK" 2>&1 | tail -1
  timeout 10 adb -s "$T" shell svc bluetooth enable >/dev/null 2>&1
  for p in BLUETOOTH_ADVERTISE BLUETOOTH_SCAN BLUETOOTH_CONNECT; do timeout 8 adb -s "$T" shell pm grant com.herd.phoneagent android.permission.$p 2>&1 | head -1 | cut -c1-120; done
  sleep 4
  echo "$1: bluetooth_on=$(timeout 8 adb -s "$T" shell settings get global bluetooth_on | tr -d '\r')"
}
prepare "$SENDER"; prepare "$LISTENER"
TS=$(transport "$SENDER"); TL=$(transport "$LISTENER")
timeout 10 adb -s "$TS" shell am start-foreground-service -n com.herd.phoneagent/.BleHeartbeatService -a com.herd.phoneagent.ble.SEND_ON --es slot "$SENDER" 2>&1 | tail -1 | cut -c1-160
timeout 10 adb -s "$TL" shell am start-foreground-service -n com.herd.phoneagent/.BleHeartbeatService -a com.herd.phoneagent.ble.LISTEN_ON 2>&1 | tail -1 | cut -c1-160
sleep 25
echo "sender state:   $(timeout 8 adb -s "$TS" exec-out run-as com.herd.phoneagent cat files/herd/ble-state.json | cut -c1-400)"
echo "listener state: $(timeout 8 adb -s "$TL" exec-out run-as com.herd.phoneagent cat files/herd/ble-state.json | cut -c1-400)"
echo "sightings:      $(timeout 8 adb -s "$TL" exec-out run-as com.herd.phoneagent cat files/herd/ble-sightings.json | cut -c1-700)"
echo "wireless debugging still answers: $(timeout 8 adb -s "$TS" shell echo sender-up | tr -d '\r') $(timeout 8 adb -s "$TL" shell echo listener-up | tr -d '\r')"
