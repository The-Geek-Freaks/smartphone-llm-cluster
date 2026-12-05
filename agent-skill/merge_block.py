#!/usr/bin/env python3
"""Put a block of text into a file between two marker lines, or replace the block that is there.

    python3 -B merge_block.py TARGET BLOCK-FILE NAME

The block is wrapped in `<!-- NAME:begin -->` and `<!-- NAME:end -->`. A second run with a
changed block replaces the old one, so an agent's file never collects two versions. Before
the first change of a day the target is copied to TARGET.bak-NAME-YYYYMMDD. Prints what it did.
"""
import os
import sys
import time
from pathlib import Path


def merge(target, block, name):
    target = Path(target)
    old = target.read_text(encoding='utf-8')
    begin, end = '<!-- ' + name + ':begin -->', '<!-- ' + name + ':end -->'
    wrapped = begin + '\n' + block.strip('\n') + '\n' + end + '\n'
    if begin in old and end in old:
        head, rest = old.split(begin, 1)
        tail = rest.split(end, 1)[1].lstrip('\n')
        new, what = head + wrapped + tail, 'replaced'
    else:
        new, what = old.rstrip('\n') + '\n\n' + wrapped, 'appended'
    if new == old:
        return 'unchanged'
    backup = target.with_name(target.name + '.bak-' + name + '-' + time.strftime('%Y%m%d'))
    if not backup.exists():
        backup.write_text(old, encoding='utf-8', newline='\n')
    temp = target.with_name(target.name + '.tmp-' + name)
    temp.write_text(new, encoding='utf-8', newline='\n')
    os.replace(temp, target)
    return what


if __name__ == '__main__':
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    print(merge(sys.argv[1], Path(sys.argv[2]).read_text(encoding='utf-8'), sys.argv[3]), sys.argv[1])
