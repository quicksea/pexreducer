# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Optional pre-layout CDL/SPICE reader: cell masters, their pin order, and the instance -> master / pin -> net map
of the leaf cells under the top subckt. Used for naming and the schematics; never required.

Hierarchy: a subckt that instantiates other subckts (X lines) is a hierarchical block; one with only devices (or
not defined in the file: a library cell) is a leaf. inst_master / inst_pins hold the LEAF cells, flattened from the
top with '/'-joined paths and nets as an extractor names them in a flat DSPF: XPE0_0/XBCK0, net XPE0_0/ck0 inside
the block, the parent's net on a block port. subckts / blocks keep the hierarchy for the hierarchical drawings."""
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Tuple


@dataclass
class CdlInfo:
    masters: Dict[str, List[str]] = field(default_factory=dict)          # master -> pin order
    inst_master: Dict[str, str] = field(default_factory=dict)            # INST (upper) -> master
    inst_pins: Dict[str, Dict[str, str]] = field(default_factory=dict)   # INST -> {pin: net}
    devices: Dict[str, List[tuple]] = field(default_factory=dict)        # master -> [(name, d, g, s, b, model, params)]
    top: str = ''
    subckts: Dict[str, List[tuple]] = field(default_factory=dict)        # subckt -> [(inst, master, [nets])] (X lines)
    blocks: Dict[str, str] = field(default_factory=dict)                 # hierarchical instance path -> its subckt

    def is_block(self, master: str) -> bool:
        """a subckt made of other subckts (drawn as a box, flattened into its leaf cells)"""
        return bool(self.subckts.get(self.canon(master)))

    def canon(self, master: str) -> str:
        if master in self.masters:
            return master
        return next((k for k in self.masters if k.upper() == master.upper()), master)

    def short(self, master: str) -> str:
        return master.split('_')[0]


def read(path, top: str) -> CdlInfo:
    lines, cur = [], ''
    for raw in Path(path).read_text(errors='replace').splitlines():
        if raw.lstrip().startswith('+'):                    # a continuation, also when indented
            cur += ' ' + raw.lstrip()[1:]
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
    cur = None
    for l in lines:                                   # second pass: X instances of every subckt
        tok = l.split()
        if tok and tok[0].upper() == '.SUBCKT':
            cur = tok[1]
            info.subckts.setdefault(cur, [])
            continue
        if tok and tok[0].upper().startswith('.ENDS'):
            cur = None
            continue
        if cur and tok and tok[0][:1].upper() == 'X':
            pins, master = x_inst(tok[1:])
            if master:
                info.subckts[cur].append((tok[0], master, pins))
    info.top = info.canon(top)
    _flatten(info, info.top, '', {}, 0)
    return info


def x_inst(tok: List[str]) -> Tuple[List[str], str]:
    """tokens of a CDL X line (after the name) -> (pins, master): an inline comment / $-parameters end the line
    ('$ text', '$PINS ..', '$X=..'), k=v parameters are not pins, the master may be '/INV' or '/ INV'"""
    args = []
    for t in tok:
        if t.startswith('$') or t.startswith('//'):
            break
        if '=' not in t:
            args.append(t)
    if '/' in args:                                    # 'pins / MASTER'
        i = args.index('/')
        return args[:i], (args[i + 1] if i + 1 < len(args) else '')
    if not args:
        return [], ''
    return args[:-1], args[-1].lstrip('/').strip()


SUPPLIES = {'VDD', 'VSS', 'VCC', 'GND', 'VNW', 'VPW', '0'}


def _flatten(info: CdlInfo, master: str, prefix: str, netmap: Dict[str, str], depth: int) -> None:
    """leaf cells of `master` instantiated at `prefix` into inst_master / inst_pins; netmap: port (upper) -> net"""
    if depth > 50:
        raise ValueError(f'CDL hierarchy deeper than 50 levels at {prefix!r} (recursive subckt?)')

    def net(n: str) -> str:
        u = n.upper()
        if u in netmap:
            return netmap[u]
        if u in SUPPLIES:
            return n
        return prefix + n
    for inst, child, nets in info.subckts.get(master, []):
        path = prefix + inst
        child = info.canon(child)
        mapped = [net(n) for n in nets]
        pins = info.masters.get(child, [])
        if info.is_block(child):
            info.blocks[path.upper()] = child
            _flatten(info, child, path + '/', {p.upper(): m for p, m in zip(pins, mapped)}, depth + 1)
        else:
            info.inst_master[path.upper()] = child
            info.inst_pins[path.upper()] = dict(zip(pins, mapped))
