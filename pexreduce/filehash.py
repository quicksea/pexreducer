# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Content hash of an input file (DSPF, CDL, models, testbench includes), so a copy of the same file in another
folder matches (reuse from other folders: netcache.py, sim/reuse.py). A 1.6 GB DSPF takes a few seconds once; the
result is cached by path + size + modification time in ~/.cache/pexreduce/filehash.json (another size or time:
hashed again)."""
from __future__ import annotations
import hashlib
import json
import os
import threading
from pathlib import Path

_mem: dict = {}
_lock = threading.RLock()                 # simulations / netlist builds run in threads


def _cache_file() -> Path:
    base = os.environ.get('XDG_CACHE_HOME') or os.path.join(os.path.expanduser('~'), '.cache')
    return Path(base) / 'pexreduce' / 'filehash.json'


def _load() -> dict:
    with _lock:
        return _load_locked()


def _load_locked() -> dict:
    if not _mem:
        try:
            _mem.update(json.loads(_cache_file().read_text()))
        except (OSError, ValueError):
            pass
        _mem.setdefault('', {})
    return _mem


def _save() -> None:
    f = _cache_file()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            data = json.dumps({k: v for k, v in _mem.items() if k})
        tmp = f.with_suffix('.tmp%d_%d' % (os.getpid(), threading.get_ident()))
        tmp.write_text(data)
        os.replace(tmp, f)
    except OSError:
        pass


def of(path) -> str:
    """sha256 of the file's content ('' if it cannot be read)"""
    try:
        p = os.path.realpath(str(path))
        st = os.stat(p)
    except OSError:
        return ''
    c = _load()
    with _lock:
        e = c.get(p)
    if e and e[0] == st.st_size and e[1] == st.st_mtime_ns and e[3:5] == [st.st_ctime_ns, st.st_ino]:
        return e[2]                                      # (ctime, inode: a same-size edit with mtime put back)
    h = hashlib.sha256()
    try:
        with open(p, 'rb') as f:
            for chunk in iter(lambda: f.read(1 << 22), b''):
                h.update(chunk)
    except OSError:
        return ''
    v = h.hexdigest()
    with _lock:
        c[p] = [st.st_size, st.st_mtime_ns, v, st.st_ctime_ns, st.st_ino]
    _save()
    return v
