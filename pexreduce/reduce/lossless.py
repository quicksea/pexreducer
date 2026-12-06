# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Lossless (exact) cleanup: no change to the circuit's electrical behaviour.

1. dangling R: a non-anchor node with one R and no C carries no current -> remove the R.
2. series R:   a non-anchor node with exactly two R and no C -> one R = R1 + R2.
3. parallel R: R between the same node pair -> 1/R = sum 1/Ri.
4. parallel C: C between the same node pair -> sum.
Anchors (never removed): ports, ground, device terminals.
Each merged R keeps its layer composition (ohm per layer) so its physical origin stays readable.
"""
from __future__ import annotations
import copy
from collections import defaultdict
from typing import Dict, List

from ..ir import Cap, Circuit, Res


def _anchors(ckt: Circuit) -> set:
    a = set(ckt.ports) | {ckt.ground}
    for d in ckt.devices:
        a.update(d.terms.values())
    return a


def _comp(r: Res) -> Dict[str, float]:
    if 'comp' in r.meta:
        return dict(r.meta['comp'])
    return {r.layer: r.value}


def _mk(name: str, a: str, b: str, comp: Dict[str, float], parallel_of: List[Res] = None) -> Res:
    value = sum(comp.values())
    layer = max(comp, key=comp.get)          # dominant layer
    r = Res(name, a, b, value, layer, {'comp': comp})
    r.meta['note'] = composition_note(comp)
    return r


def composition_note(comp: Dict[str, float]) -> str:
    tot = sum(comp.values()) or 1.0
    parts = sorted(comp.items(), key=lambda kv: -kv[1])
    return ' '.join(f'{k}:{100 * v / tot:.0f}%' for k, v in parts[:4]) + (' ...' if len(parts) > 4 else '')


def cleanup(ckt: Circuit) -> Circuit:
    out = ckt.shell()
    out.res = [Res(r.name, r.n1, r.n2, r.value, r.layer, dict(r.meta)) for r in ckt.res]   # meta is edited below
    anchors = _anchors(out)
    capnodes = set()
    for c in out.caps:
        capnodes.add(c.n1)
        capnodes.add(c.n2)

    res: Dict[int, Res] = {i: r for i, r in enumerate(out.res)}
    for r in res.values():
        r.meta.setdefault('comp', {r.layer: r.value})
        r.meta.setdefault('orig', [r.name])
    adj: Dict[str, set] = defaultdict(set)
    for i, r in res.items():
        adj[r.n1].add(i)
        adj[r.n2].add(i)
    next_id = len(res)
    work = [n for n in adj if n not in anchors and n not in capnodes]
    while work:
        n = work.pop()
        if n in anchors or n in capnodes or n not in adj:
            continue
        ids = adj[n]
        if len(ids) == 1:                                 # dangling
            (i,) = ids
            r = res.pop(i)
            other = r.n2 if r.n1 == n else r.n1
            adj[other].discard(i)
            del adj[n]
            work.append(other)
        elif len(ids) == 2:                               # series
            i, j = sorted(ids)
            ri, rj = res.pop(i), res.pop(j)
            a = ri.n2 if ri.n1 == n else ri.n1
            b = rj.n2 if rj.n1 == n else rj.n1
            adj[a].discard(i)
            adj[b].discard(j)
            del adj[n]
            if a == b:                                    # loop collapsed onto a node
                work.append(a)
                continue
            comp = defaultdict(float)
            for k, v in list(ri.meta['comp'].items()) + list(rj.meta['comp'].items()):
                comp[k] += v
            res[next_id] = _mk(ri.name, a, b, dict(comp))
            res[next_id].meta['orig'] = ri.meta['orig'] + rj.meta['orig']
            adj[a].add(next_id)
            adj[b].add(next_id)
            next_id += 1
            work.extend([a, b])

    # parallel R
    groups: Dict[tuple, List[Res]] = defaultdict(list)
    for r in res.values():
        groups[tuple(sorted((r.n1, r.n2)))].append(r)
    new_res = []
    for (a, b), rs in groups.items():
        if len(rs) == 1:
            new_res.append(rs[0])
            continue
        g = sum(1.0 / r.value for r in rs)
        comp = defaultdict(float)                         # composition scaled to the parallel value
        for r in rs:
            w = (1.0 / r.value) / g
            for k, v in r.meta['comp'].items():
                comp[k] += v * w * (1.0 / g) / r.value
        r0 = _mk(rs[0].name, a, b, dict(comp))
        r0.meta['orig'] = [o for r in rs for o in r.meta['orig']]
        r0.meta['note'] += f' ({len(rs)} parallel)'
        new_res.append(r0)
    out.res = new_res

    # parallel C
    cg: Dict[tuple, Cap] = {}
    for c in out.caps:
        key = (tuple(sorted((c.n1, c.n2))), c.coupling)
        if key in cg:
            cg[key].value += c.value
        else:
            cg[key] = Cap(c.name, c.n1, c.n2, c.value, c.layers, c.xy, c.coupling)
    out.caps = list(cg.values())

    used = anchors | {r.n1 for r in out.res} | {r.n2 for r in out.res} | capnodes
    out.nodes = {k: v for k, v in out.nodes.items() if k in used}
    for net in out.nets.values():
        net.nodes = [n for n in net.nodes if n in out.nodes]
    return out
