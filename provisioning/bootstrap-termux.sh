#!/data/data/com.termux/files/usr/bin/bash
# Run inside an existing Termux session after reviewing README.md.
set -euo pipefail
if [ "${PREFIX:-}" != /data/data/com.termux/files/usr ] || [ "${HOME:-}" != /data/data/com.termux/files/home ]; then
  echo 'Run inside the standard Termux app as its normal user.' >&2; exit 1
fi
if [ "$#" -ne 1 ] || [ ! -f "$1" ] || [ ! -r "$1" ]; then
  echo 'Usage: bash bootstrap-termux.sh /path/to/authorized-public-key.pub' >&2; exit 2
fi
key=$1
case "$key" in *.pub) ;; *) echo 'Supply a public key file ending in .pub, never a private key.' >&2; exit 2;; esac
if ! command -v pkg >/dev/null; then echo 'Termux pkg not found.' >&2; exit 1; fi
printf 'Installing required packages from the currently configured Termux repositories.\n'
pkg install -y openssh python git curl busybox termux-api
if ! ssh-keygen -lf "$key" >/dev/null; then echo 'Invalid or unsupported public key file.' >&2; exit 2; fi
printf '\nPublic key fingerprint:\n'
ssh-keygen -lf "$key"
printf '\nIdentity: '; id -un
printf 'Android API: '; getprop ro.build.version.sdk
printf 'ABI list: '; getprop ro.product.cpu.abilist
printf '\nExisting sshd processes, if visible:\n'
ps -A 2>/dev/null | grep '[s]shd' || true
printf '\nNo SSH configuration, authorized_keys, or running services were changed.\n'
printf 'Follow README.md to inspect and add the public key and start SSH safely.\n'
