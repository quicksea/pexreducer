# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Intermediate representation (IR) shared by every adapter, transform and emitter.

The IR is format-neutral: adapters (xACT DSPF now; StarRC SPF / HSPICE later) fill it,
emitters write it back out. Node names are strings; each node belongs to at most one net.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
import re

_SUFFIX = {'t': 1e12, 'g': 1e9, 'meg': 1e6, 'k': 1e3, 'm': 1e-3, 'u': 1e-6,
           'n': 1e-9, 'p': 1e-12, 'f': 1e-15, 'a': 1e-18}
_NUM = re.compile(r'^([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)(meg|[tgkmunpfa])?', re.I)


def spice_value(text: str) -> float:
    """'0.0114f' -> 1.14e-17, '9.27' -> 9.27, '2e-08' -> 2e-8 (trailing units ignored)."""
    m = _NUM.match(text.strip())
    if not m:
        raise ValueError(f'not a SPICE number: {text!r}')
    v = float(m.group(1))
    if m.group(2):
        v *= _SUFFIX[m.group(2).lower()]
    return v


@dataclass
class Res:
    name: str
    n1: str
    n2: str
    value: float                 # ohm
    layer: str = '?'             # physical layer name, '?' if unknown
    meta: Dict[str, str] = field(default_factory=dict)   # $-attributes (bbox, w, l, ...)


@dataclass
class Cap:
    name: str
    n1: str
    n2: str                      # ground net name for ground caps
    value: float                 # farad
    layers: Tuple[str, ...] = ()
    xy: Optional[Tuple[float, float]] = None
    coupling: bool = False       # True: n1 and n2 are both signal nodes


@dataclass
class Device:
    name: str
    kind: str                    # 'M' (MOSFET); room for 'X' subckt devices later
    terms: Dict[str, str]        # role -> node  (d, g, s, b for MOS)
    model: str
    params: Dict[str, str] = field(default_factory=dict)
    meta: Dict[str, object] = field(default_factory=dict)   # e.g. {'tied': {'g': 'SEL10'}}


@dataclass
class Node:
    name: str
    net: str
    kind: str = 'sub'            # 'port' | 'devterm' | 'sub'
    xy: Optional[Tuple[float, float]] = None
    inst: Optional[str] = None   # devterm: device name (e.g. XWN0/MM3)
    term: Optional[str] = None   # devterm: g/d/s/b


@dataclass
class Net:
    name: str
    total_c: float = 0.0         # as reported by the extractor (F)
    nodes: List[str] = field(default_factory=list)


@dataclass
class Circuit:
    name: str
    ports: List[str]
    nets: Dict[str, Net] = field(default_factory=dict)
    nodes: Dict[str, Node] = field(default_factory=dict)
    res: List[Res] = field(default_factory=list)
    caps: List[Cap] = field(default_factory=list)
    devices: List[Device] = field(default_factory=list)
    ground: str = 'VSS'          # node ground caps refer to
    header: List[str] = field(default_factory=list)   # informational comments
    lines: Dict[str, int] = field(default_factory=dict)   # element name -> line number in the source file
    prov: Dict[str, list] = field(default_factory=dict)   # polygon level: element -> [(original name, weight)]

    # ---------------------------------------------------------------- queries
    def net_of(self, node: str) -> Optional[str]:
        n = self.nodes.get(node)
        return n.net if n else (node if node in self.nets else None)

    def stats(self) -> Dict[str, int]:
        return dict(nets=len(self.nets), nodes=len(self.nodes), R=len(self.res),
                    C=len(self.caps), Cc=sum(c.coupling for c in self.caps),
                    devices=len(self.devices))

    def total_cap(self) -> Dict[str, float]:
        """Total C seen by each net (ground + all coupling, as the extractor reports)."""
        tot: Dict[str, float] = {}
        for c in self.caps:
            for n in ((c.n1, c.n2) if c.coupling else (c.n1,)):
                net = self.net_of(n) or n
                tot[net] = tot.get(net, 0.0) + c.value
        return tot
