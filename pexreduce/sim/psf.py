# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Spectre psfascii transient reader + waveform measurements (simulator-neutral helpers)."""
from __future__ import annotations
import re
from pathlib import Path
from typing import Dict, List, Optional

_ROW = re.compile(r'^"([^"]+)"\s+(\S+)', re.M)


def read_tran(path) -> Dict[str, List[float]]:
    text = Path(path).read_text()
    body = text.split('\nVALUE\n', 1)[1]
    cols: Dict[str, List[float]] = {}
    for key, val in _ROW.findall(body):
        try:
            cols.setdefault(key, []).append(float(val))
        except ValueError:
            pass
    return cols


def cross(t: List[float], v: List[float], th: float, t0: float = 0.0, rising: Optional[bool] = None) -> Optional[float]:
    """First crossing of th after t0 (rising=None: either direction)."""
    for i in range(1, len(t)):
        if t[i] < t0:
            continue
        a, b = v[i - 1], v[i]
        up = a < th <= b
        dn = a > th >= b
        if (rising is None and (up or dn)) or (rising is True and up) or (rising is False and dn):
            return t[i - 1] + (th - a) * (t[i] - t[i - 1]) / (b - a)
    return None


def window(t: List[float], v: List[float], t0: float, t1: float) -> List[float]:
    return [x for tt, x in zip(t, v) if t0 <= tt <= t1]


def at(t: List[float], v: List[float], tq: float) -> float:
    for i in range(1, len(t)):
        if t[i] >= tq:
            a = (tq - t[i - 1]) / (t[i] - t[i - 1]) if t[i] > t[i - 1] else 0.0
            return v[i - 1] + a * (v[i] - v[i - 1])
    return v[-1]
