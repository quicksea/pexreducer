# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Saved run state for explain / whatif: the parsed DSPF, path selection, reduced and polygon circuits with their
provenance, so a call loads it (~1 s) instead of re-running discovery + reduction (~20 s on WLDEC6).

Key = DSPF / CDL (size + mtime), the resolved config, the event, the tolerance and the source of the modules that
build the state (reduce/, path, adapters/, init, ...). Any change -> the key differs -> rebuilt and re-saved.
File: <output_dir>/<event>/state/tol<T>.pkl  (written by `run`, or by the first explain / whatif call).
"""
from __future__ import annotations
import hashlib
import json
import os
import pickle
from pathlib import Path

_SRC = ['ir.py', 'path.py', 'init.py', 'config.py', 'event.py', 'transform.py', 'pdk.py', 'reduce', 'adapters', 'sim']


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
    for f in (cfg['input']['netlist'], cfg['input'].get('cdl')):
        if f and os.path.exists(f):
            st = os.stat(f)
            h.update(f'{os.path.abspath(f)}:{st.st_size}:{st.st_mtime_ns}'.encode())
    h.update(json.dumps(cfg, sort_keys=True, default=str).encode())
    h.update(f'{event_name}:{float(tol)}'.encode())
    h.update(_src_hash().encode())
    return h.hexdigest()


def path(cfg: dict, event_name: str, tol) -> Path:
    return Path(cfg['output_dir']) / event_name / 'state' / f'tol{float(tol)}.pkl'


def save(cfg, event_name, tol, **obj) -> Path:
    p = path(cfg, event_name, tol)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix('.tmp')
    with open(tmp, 'wb') as f:
        pickle.dump(dict(key=key(cfg, event_name, tol), **obj), f, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, p)
    return p


def load(cfg, event_name, tol):
    p = path(cfg, event_name, tol)
    if not p.exists():
        return None
    try:
        with open(p, 'rb') as f:
            d = pickle.load(f)
    except Exception:
        return None
    return d if d.get('key') == key(cfg, event_name, tol) else None
