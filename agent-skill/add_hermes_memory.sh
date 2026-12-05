#!/bin/sh
# Adds one entry to a Hermes agent's own memory file (entries are separated by a line with §).
#   sh add_hermes_memory.sh ENTRY-FILE KEYWORD
# KEYWORD is a word that only this entry holds: an entry that has it is replaced, so a second
# run does not add a second copy. The file is locked the way Hermes locks it, a copy is kept as
# MEMORY.md.before-<keyword>-<date>, and the entry is refused when the file would grow past its limit.
set -eu
ENTRY="${1:?entry file}"; KEY="${2:?keyword}"
M="$HOME/.hermes/memories/MEMORY.md"
LIMIT=$(awk '/^ *memory_char_limit:/{print $2}' "$HOME/.hermes/config.yaml" 2>/dev/null | head -1)
LIMIT=${LIMIT:-2200}
[ -f "$M" ] || { echo "no memory file"; exit 1; }
flock "$M.lock" python3 -B - "$M" "$ENTRY" "$KEY" "$LIMIT" <<'PY'
import os, sys, time
path, entry_file, key, limit = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
old = open(path, encoding='utf-8').read()
entry = open(entry_file, encoding='utf-8').read().strip()
parts = [p.strip('\n') for p in old.split('\n§\n')]
kept = [p for p in parts if key not in p]
new = '\n§\n'.join(kept + [entry]) + ('\n' if old.endswith('\n') else '')
if len(new) > limit:
    print('refused: %d characters would exceed the limit of %d' % (len(new), limit)); sys.exit(2)
if new == old:
    print('unchanged'); sys.exit(0)
backup = path + '.before-' + key + '-' + time.strftime('%Y%m%d')
if not os.path.exists(backup):
    open(backup, 'w', encoding='utf-8').write(old)
tmp = path + '.tmp-' + key
open(tmp, 'w', encoding='utf-8').write(new)
os.chmod(tmp, 0o600)
os.replace(tmp, path)
print('%s: %d entries, %d of %d characters' % ('replaced' if len(kept) < len(parts) else 'added', len(kept) + 1, len(new), limit))
PY
