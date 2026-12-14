# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Spectre psfascii transient reader + waveform measurements (simulator-neutral helpers)."""
from __future__ import annotations
import re
from pathlib import Path
from typing import Dict, List, Optional

_ROW = re.compile(r'^"([^"]+)"\s+(\S+)', re.M)


def read_tran(path, keep=None, compact: bool = False) -> Dict[str, List[float]]:
    """keep: only these signal names (and 'time'); None = all. compact: array('d') columns (a quarter of the memory;
    index, slice, len, min / max, zip as a list; not JSON)"""
    from array import array
    cols: Dict[str, List[float]] = {}
    new = (lambda: array('d')) if compact else list
    on, bad = False, set()
    with open(path, errors='replace') as f:             # streamed: a full-node file can be GBs
        for ln in f:
            if not on:
                on = ln.startswith('VALUE')
                continue
            m = _ROW.match(ln)
            if not m:
                continue
            key = m.group(1)
            if keep is not None and key != 'time' and key not in keep:
                continue
            try:
                x = float(m.group(2))
            except ValueError:                           # a non-numeric value: the trace is not used at all (a
                bad.add(key)                             # dropped sample would shift it against time)
                continue
            c = cols.get(key)
            if c is None:
                c = cols[key] = new()
            c.append(x)
    for k in bad:
        cols.pop(k, None)
    return cols


def signal_names(path) -> List[str]:
    """the TRACE names of a psfascii file (header only, the values are not read)"""
    names, on = [], False
    with open(path, errors='replace') as f:
        for ln in f:
            if ln.startswith('VALUE'):
                break
            if ln.startswith('TRACE'):
                on = True
                continue
            m = _ROW.match(ln) if on else None
            if m:
                names.append(m.group(1))
    return names


def cross(t: List[float], v: List[float], th: float, t0: float = 0.0, rising: Optional[bool] = None) -> Optional[float]:
    """First crossing of th after t0 (rising=None: either direction)."""
    for i in range(1, len(t)):
        if t[i] < t0:
            continue
        a, b = v[i - 1], v[i]
        up = a < th <= b
        dn = a > th >= b
        if (rising is None and (up or dn)) or (rising is True and up) or (rising is False and dn):
            x = t[i - 1] + (th - a) * (t[i] - t[i - 1]) / (b - a)
            if x >= t0:                                  # the interpolated crossing itself after t0, not only
                return x                                 # the sample that ends its interval
    return None


def window(t: List[float], v: List[float], t0: float, t1: float) -> List[float]:
    """the samples with t0 <= t <= t1 (t ascending: found by bisection)"""
    import bisect
    return list(v[bisect.bisect_left(t, t0):bisect.bisect_right(t, t1)])


def at(t: List[float], v: List[float], tq: float) -> float:
    if t and tq <= t[0]:                                 # before the first sample: its value (no extrapolation)
        return v[0]
    for i in range(1, len(t)):
        if t[i] >= tq:
            a = (tq - t[i - 1]) / (t[i] - t[i - 1]) if t[i] > t[i - 1] else 0.0
            return v[i - 1] + a * (v[i] - v[i - 1])
    return v[-1]
