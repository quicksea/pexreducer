# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Optional pre-layout CDL/SPICE reader: cell masters, their pin order, and the top-level
instance -> master / pin -> net map. Used only for naming (readable netlist); never required."""
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List


@dataclass
class CdlInfo:
    masters: Dict[str, List[str]] = field(default_factory=dict)          # master -> pin order
    inst_master: Dict[str, str] = field(default_factory=dict)            # INST (upper) -> master
    inst_pins: Dict[str, Dict[str, str]] = field(default_factory=dict)   # INST -> {pin: net}
    devices: Dict[str, List[tuple]] = field(default_factory=dict)        # master -> [(name, d, g, s, b, model, params)]

    def short(self, master: str) -> str:
        return master.split('_')[0]


def read(path, top: str) -> CdlInfo:
    lines, cur = [], ''
    for raw in Path(path).read_text(errors='replace').splitlines():
        if raw.startswith('+'):
            cur += ' ' + raw[1:]
            continue
        if cur:
            lines.append(cur)
        cur = raw.strip()
    if cur:
        lines.append(cur)
    info = CdlInfo()
    in_top = False
    for l in lines:
        tok = l.split()
        if not tok:
            continue
        if tok[0].upper() == '.SUBCKT':
            info.masters[tok[1]] = [t for t in tok[2:] if '=' not in t]
            in_top = tok[1].upper() == top.upper()
        elif tok[0].upper().startswith('.ENDS'):
            in_top = False
    cur = None
    for l in lines:                                   # MOSFETs per subckt (transistor-level drawing)
        tok = l.split()
        if not tok:
            continue
        if tok[0].upper() == '.SUBCKT':
            cur = tok[1]
            info.devices[cur] = []
        elif tok[0].upper().startswith('.ENDS'):
            cur = None
        elif cur and tok[0][:1].upper() == 'M' and len(tok) >= 6:
            params = dict(t.split('=', 1) for t in tok[6:] if '=' in t)
            info.devices[cur].append((tok[0], tok[1], tok[2], tok[3], tok[4], tok[5], params))
    for l in lines:                                   # second pass: masters are known now
        tok = l.split()
        if tok and tok[0].upper() == '.SUBCKT':
            in_top = tok[1].upper() == top.upper()
            continue
        if tok and tok[0].upper().startswith('.ENDS'):
            in_top = False
            continue
        if in_top and tok and tok[0][:1].upper() == 'X':
            args = [t for t in tok[1:] if '=' not in t and not t.startswith('$')]
            master = args[-1].lstrip('/').strip()
            nets = args[:-1]
            pins = info.masters.get(master, [])
            info.inst_master[tok[0].upper()] = master
            info.inst_pins[tok[0].upper()] = dict(zip(pins, nets))
    return info
