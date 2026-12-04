"""Prints what the dashboard's model profiler needs from a GGUF file, and the profiler's verdict.
usage: gguf_keys.py FILE [FILE ...]   (run on the controller host; reads only the file header)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path.home() / '.local/share/phone-cluster/cluster'))
import controller as core  # noqa: E402

for name in sys.argv[1:]:
    path = Path(name)
    print('==', path.name, path.stat().st_size, 'bytes')
    try:
        with path.open('rb') as f:
            assert core._read(f, 4) == b'GGUF'
            version = core._unpack(f, 'I')
            count, kvcount = core._unpack(f, 'Q'), core._unpack(f, 'Q')
            meta = {}
            for _ in range(kvcount):
                key = core._string(f)
                kind = core._unpack(f, 'I')
                value = core._value(f, kind)
                if value is not None:
                    meta[key] = value
        arch = meta.get('general.architecture')
        print('   architecture:', arch, '| gguf version', version, '| tensors', count)
        for key in sorted(meta):
            if key.startswith(str(arch) + '.') and not isinstance(meta[key], (list, bytes)):
                print('  ', key, '=', str(meta[key])[:60])
    except Exception as exc:
        print('   header not readable:', type(exc).__name__, exc)
    try:
        model = core.inspect_gguf(path)
        print('   profiler: ok, layers', model.get('layers'), 'sha256', str(model.get('sha256'))[:12])
    except Exception as exc:
        print('   profiler:', type(exc).__name__, exc)
