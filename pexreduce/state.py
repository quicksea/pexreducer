# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Saved run state for explain / whatif: the parsed DSPF, path selection, reduced and polygon circuits with their
provenance, so a call loads it (~1 s) instead of re-running discovery + reduction (~20 s on WLDEC6).

Key = DSPF / CDL (size + mtime), the settings that shape the netlists (netcache.settings: not name, output_dir,
monitor, verify, simulator), this event's entry, the tolerance and the source of the modules that
build the state (reduce/, path, adapters/, init, ...). Any change -> the key differs -> rebuilt and re-saved.
File: <output_dir>/<event>/state/tol<T>.pkl  (written by `run`, or by the first explain / whatif call).
"""
from __future__ import annotations
import hashlib
import json
import os
import pickle
from pathlib import Path

_SRC = ['ir.py', 'path.py', 'init.py', 'config.py', 'event.py', 'transform.py', 'pdk.py', 'stream.py', 'reduce',
        'adapters', 'sim', 'block.py', 'run.py', 'internal.py', 'backends.py']


def _src_hash() -> str:
    h = hashlib.sha1()
    root = Path(__file__).parent
    for s in _SRC:
        p = root / s
        for f in sorted(p.rglob('*.py')) if p.is_dir() else [p]:
            if f.exists():
                h.update(f.name.encode()); h.update(f.read_bytes())
    return h.hexdigest()


def key(cfg: dict, event_name: str, tol) -> str:
    h = hashlib.sha1()
    from . import filehash                           # by content: a rewrite in the same second is seen
    for f in (cfg['input']['netlist'], cfg['input'].get('cdl')):
        if f and os.path.exists(f):
            h.update(filehash.of(f).encode())
    from .netcache import settings, _content         # not the run-only keys: a reused run's state is valid too
    h.update(json.dumps(_content(settings(cfg)), sort_keys=True, default=str).encode())   # files named: by content
    ev = next((e for e in cfg.get('events') or [] if str(e.get('name')) == str(event_name)), None)
    h.update(json.dumps(_content(ev), sort_keys=True, default=str).encode())    # its includes / loads by content
    sim = {k: v for k, v in (cfg.get('simulator') or {}).items() if k not in ('jobs', 'reuse', 'reuse_from', 'path')}
    h.update(json.dumps(_content(sim), sort_keys=True, default=str).encode())
    h.update(f'{event_name}:{float(tol)}'.encode())
    h.update(_src_hash().encode())
    return h.hexdigest()


def path(cfg: dict, event_name: str, tol) -> Path:
    return Path(cfg['output_dir']) / event_name / 'state' / f'tol{float(tol)}.pkl'


_CHUNK = 1000


def _big(x) -> bool:
    return type(x) in (list, dict) and len(x) > _CHUNK


def _dump(x, f) -> None:
    """one independent pickle per record: pickle's memo (an entry per object written, GBs for the 8x8 MAC array
    report) never holds more than one record. A plain list / dict that is long or holds a long one is written as
    ('L', n) / ('D', n) and its items one by one; anything else as ('O', x)."""
    if type(x) is list and len(x) > _CHUNK:
        pickle.dump(('L', len(x)), f, protocol=pickle.HIGHEST_PROTOCOL)
        for v in x:
            _dump(v, f)
    elif type(x) is dict and (len(x) > _CHUNK or any(_big(v) for v in x.values())):
        pickle.dump(('D', len(x)), f, protocol=pickle.HIGHEST_PROTOCOL)
        for k, v in x.items():
            pickle.dump(('O', k), f, protocol=pickle.HIGHEST_PROTOCOL)
            _dump(v, f)
    else:
        pickle.dump(('O', x), f, protocol=pickle.HIGHEST_PROTOCOL)


def _load(f):
    kind, v = pickle.load(f)
    if kind == 'L':
        return [_load(f) for _ in range(v)]
    if kind == 'D':
        d = {}
        for _ in range(v):
            k = _load(f)
            d[k] = _load(f)
        return d
    return v


def save(cfg, event_name, tol, **obj) -> Path:
    p = path(cfg, event_name, tol)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.tmp')
    with open(tmp, 'wb') as f:
        _dump(dict(key=key(cfg, event_name, tol), **obj), f)
    os.replace(tmp, p)
    return p


def load(cfg, event_name, tol):
    p = path(cfg, event_name, tol)
    if not p.exists():
        return None
    try:
        with open(p, 'rb') as f:
            d = _load(f)
    except Exception:
        return None
    return d if d.get('key') == key(cfg, event_name, tol) else None
