# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Exact structural transforms on the IR (used for ablations and as reduction building blocks).

All transforms return a new Circuit; the input is not modified.
"""
from __future__ import annotations
import copy
from typing import Callable, Dict

from .ir import Cap, Circuit, Res

# NOTE: no layer names live in the tool. Layer names come from the extractor's layer map
# (carried on each element as-is); any grouping (e.g. device-level vs interconnect) comes
# from a per-PDK profile file, see pexreduce/pdk.py and profiles/*.yaml.


class _UF:
    def __init__(self):
        self.p: Dict[str, str] = {}

    def find(self, a: str) -> str:
        p = self.p
        while p.get(a, a) != a:
            p[a] = p.get(p[a], p[a])
            a = p[a]
        return a

    def union(self, a: str, b: str, keep: Callable[[str], int]) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if keep(rb) > keep(ra):          # higher priority survives as representative
            ra, rb = rb, ra
        self.p[rb] = ra


def _priority(ckt: Circuit) -> Callable[[str], int]:
    ports = set(ckt.ports)
    def keep(n: str) -> int:
        if n in ports or n == ckt.ground:
            return 3
        node = ckt.nodes.get(n)
        if node is not None and node.kind == 'devterm':
            return 2
        return 1
    return keep


def short_resistors(ckt: Circuit, pred: Callable[[Res], bool]) -> Circuit:
    """Replace every R with pred(R) True by a short (nodes merged)."""
    uf = _UF()
    keep = _priority(ckt)
    for r in ckt.res:
        if pred(r):
            uf.union(r.n1, r.n2, keep)
    out = copy.deepcopy(ckt)
    f = uf.find
    out.res = [Res(r.name, f(r.n1), f(r.n2), r.value, r.layer, r.meta)
               for r in ckt.res if not pred(r) and f(r.n1) != f(r.n2)]
    caps = []
    for c in ckt.caps:
        a, b = f(c.n1), f(c.n2)
        if a != b:
            caps.append(Cap(c.name, a, b, c.value, c.layers, c.xy, c.coupling))
    out.caps = caps
    for d in out.devices:
        d.terms = {k: f(v) for k, v in d.terms.items()}
    return out


def drop_caps(ckt: Circuit, pred: Callable[[Cap], bool]) -> Circuit:
    out = copy.deepcopy(ckt)
    out.caps = [c for c in ckt.caps if not pred(c)]
    return out


def ground_coupling(ckt: Circuit, pred: Callable[[Cap], bool] = lambda c: True,
                    miller: float = 1.0) -> Circuit:
    """Replace coupling caps (pred True) by ground caps of miller*Cc on each side."""
    out = copy.deepcopy(ckt)
    caps = []
    for c in ckt.caps:
        if c.coupling and pred(c):
            if miller > 0:
                caps.append(Cap(c.name + '_a', c.n1, ckt.ground, miller * c.value, c.layers, c.xy))
                caps.append(Cap(c.name + '_b', c.n2, ckt.ground, miller * c.value, c.layers, c.xy))
        else:
            caps.append(c)
    out.caps = caps
    return out


def ideal_wire(ckt: Circuit) -> Circuit:
    """All R shorted, all C dropped: the device netlist with ideal interconnect."""
    return drop_caps(short_resistors(ckt, lambda r: True), lambda c: True)
