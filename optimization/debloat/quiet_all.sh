#!/bin/sh
# Animations off, sound off, recent apps closed, on every reachable phone.
# Old animation values are appended to each phone's settings rollback file.
O="$HOME/.local/share/phone-cluster/optimization/debloat-20261204"
REG="$HOME/.local/share/phone-cluster/state/registry.json"
KEEP='^(com.distai.app|com.tailscale.ipn|com.herd.phoneagent|com.termux|com.android.settings|com.android.systemui)$'
for d in Pixel9Pro OnePlus8Pro Flip4 LGV30 Blackview Phone06 Phone07 Phone08 Phone09; do
  T=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$REG" "$d")
  timeout 8 adb -s "$T" shell echo up >/dev/null 2>&1 || { echo "$d: not reachable"; continue; }
  for k in window_animation_scale transition_animation_scale animator_duration_scale; do
    old=$(timeout 8 adb -s "$T" shell settings get global $k | tr -d '\r')
    if [ "$old" != "0" ] && [ "$old" != "0.0" ]; then
      echo "settings put global $k $old" >> "$O/$d-settings-rollback.sh"
      timeout 8 adb -s "$T" shell settings put global $k 0
    fi
  done
  # silent: do-not-disturb on and every volume stream to zero
  timeout 15 adb -s "$T" shell 'cmd notification set_dnd on 2>/dev/null; for s in 1 2 3 4 5; do media volume --stream $s --set 0 >/dev/null 2>&1; done' >/dev/null 2>&1
  # recent apps: stop everything that has a task and is not one of the cluster apps
  closed=0
  for p in $(timeout 20 adb -s "$T" shell 'dumpsys activity recents' | tr -d '\r' | grep -o 'A=[0-9]*:[a-zA-Z0-9_.]*' | cut -d: -f2 | sort -u | grep -v -E "$KEEP"); do
    timeout 8 adb -s "$T" shell am force-stop "$p" && closed=$((closed + 1))
  done
  timeout 10 adb -s "$T" shell 'input keyevent KEYCODE_HOME >/dev/null 2>&1; am kill-all' >/dev/null 2>&1
  a=$(timeout 8 adb -s "$T" shell 'settings get global window_animation_scale; settings get global zen_mode; grep MemAvailable /proc/meminfo' | tr -d '\r' | tr '\n' ' ')
  echo "$d: animation, do-not-disturb, available = $a| recent apps stopped: $closed"
done
