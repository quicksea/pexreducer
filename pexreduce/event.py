# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Event configuration: one trigger pin edge + early-settled static pins + supplies + user loads.

YAML example (pin names match subckt ports, case-insensitive):

subckt: WLDEC6
includes: [/path/models.pm]          # model cards etc. (SPICE syntax)
temp: 25
supplies: {VDD: 0.7, VSS: 0}
trigger:  {pin: CLK, edge: rise, t: 1n, tr: 20p}
static:   {CEN: 0}
buses:    [{bits: [A5, A4, A3, A2, A1, A0], value: 42}]
loads:    {file: loads.sp, map: {"WL*": WLPI}}   # subckt ports: (pin, far, gnd)
outputs:  auto                       # or a list of pins
window:   1n                         # observation time after the trigger
thresholds: {toggle: 0.5, settle: 0.1}   # fractions of the supply swing
"""
from __future__ import annotations
import fnmatch
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .ir import spice_value


@dataclass
class Event:
    subckt: str
    supplies: Dict[str, float]
    trigger_pin: str
    rising: bool
    t_trig: float
    tr: float
    static: Dict[str, float]          # pin -> logic value (0/1)
    includes: List[str] = field(default_factory=list)
    temp: float = 25.0
    loads_file: Optional[str] = None
    loads_map: Dict[str, str] = field(default_factory=dict)
    outputs: Optional[List[str]] = None   # None = auto
    window: float = 1e-9
    th_toggle: float = 0.5
    th_settle: float = 0.1
    name: str = 'event'
    maxstep: str = '2p'               # simulator transient settings
    errpreset: str = 'conservative'
    settle_window: float = 200e-12
    # conditioning: pin -> [(time, logic level)] steps before the trigger (edges of width tr centred on time)
    preamble: Dict[str, List[Tuple[float, float]]] = field(default_factory=dict)
    # state init spec (resolved per netlist by pexreduce.init): {'mode': nodeset|ic, 'nets': {...}, 'bistable': {...}}
    init: Dict = field(default_factory=dict)

    def level(self, logic: float) -> float:
        return self.vdd if logic >= 0.5 else self.vss

    @property
    def vdd(self) -> float:
        return max(self.supplies.values())

    @property
    def vss(self) -> float:
        return min(self.supplies.values())

    def high_supply(self) -> str:
        return max(self.supplies, key=self.supplies.get)

    def low_supply(self) -> str:
        return min(self.supplies, key=self.supplies.get)

    def load_for(self, pin: str) -> Optional[str]:
        for pat, sub in self.loads_map.items():
            if fnmatch.fnmatchcase(pin.upper(), pat.upper()):
                return sub
        return None


def _v(x) -> float:
    return x if isinstance(x, (int, float)) else spice_value(str(x))


def load(path, base: Optional[Path] = None, **override) -> Event:
    import yaml
    path = Path(path)
    d = yaml.safe_load(path.read_text())
    d.update(override)
    base = base or path.parent
    static = {k: float(v) for k, v in (d.get('static') or {}).items()}
    for bus in d.get('buses') or []:
        bits = bus['bits']                      # MSB first
        val = int(bus['value'])
        for i, b in enumerate(reversed(bits)):
            static[b] = float((val >> i) & 1)
    tr = d['trigger']
    loads = d.get('loads') or {}
    lf = loads.get('file')
    th = d.get('thresholds') or {}
    outs = d.get('outputs', 'auto')
    if tr.get('edge', 'rise') not in ('rise', 'fall'):
        raise ValueError(f"trigger.edge must be rise or fall, got {tr.get('edge')!r}")
    return Event(
        subckt=d['subckt'], supplies={k: float(v) for k, v in d['supplies'].items()},
        trigger_pin=tr['pin'], rising=tr.get('edge', 'rise') == 'rise',
        t_trig=_v(tr.get('t', '1n')), tr=_v(tr.get('tr', '20p')), static=static,
        includes=[str((base / p).resolve()) if not Path(p).is_absolute() else p for p in d.get('includes', [])],
        temp=float(d.get('temp', 25)),
        loads_file=str((base / lf).resolve()) if lf and not Path(lf).is_absolute() else lf,
        loads_map=loads.get('map') or {}, outputs=None if outs == 'auto' else list(outs),
        window=_v(d.get('window', '1n')), th_toggle=float(th.get('toggle', 0.5)),
        th_settle=float(th.get('settle', 0.1)), name=d.get('name', path.stem))
