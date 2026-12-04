#!/usr/bin/env bash
# Downloads one file of a gated Hugging Face repository to models-extra/ on the controller host.
# The token is read from stdin, kept only in a mode-600 file on tmpfs and removed when the download ends.
# usage: printf '%s\n' "$TOKEN" | fetch_gated_model.sh REPO FILE
set -euo pipefail
REPO="$1"; FILE="$2"
DEST="$HOME/.local/share/phone-cluster/models-extra"; mkdir -p "$DEST"
RUN="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
[ -d "$RUN" ] || { echo "no runtime directory $RUN"; exit 2; }
HDR="$RUN/hf-auth-$$"
umask 077
IFS= read -r TOKEN
printf 'Authorization: Bearer %s\n' "$TOKEN" > "$HDR"
unset TOKEN
URL="https://huggingface.co/$REPO/resolve/main/$FILE"
code=$(curl -s -m 40 -o /dev/null -w '%{http_code}' -I -H @"$HDR" "$URL" || true)
echo "access check: HTTP $code"
case "$code" in
  200|302|307) ;;
  *) rm -f "$HDR"; exit 3 ;;
esac
LOG="/tmp/hf_dl_${FILE%.gguf}.log"
( nohup setsid bash -c '
    curl -sS -L -C - --retry 8 --retry-delay 5 -H @"$1" -o "$2.part" "$3" > "$4" 2>&1; rc=$?
    rm -f "$1"; echo "exit=$rc $(date +%T)" >> "$4"
  ' _ "$HDR" "$DEST/$FILE" "$URL" "$LOG" > /dev/null 2>&1 < /dev/null & )
echo "started, log $LOG, target $DEST/$FILE.part"
