# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Polygon-level network: one R (and the C on its ends) per layer shape, with its position.

From the path-cut DSPF (all original R/C of the kept nets):
1. dangling: a non-anchor node with one R and no C is removed with its R (carries no current).
2. series, same layer only: a non-anchor node with exactly two R of the SAME layer is removed; R = R1 + R2.
   Caps on the removed node move to the two ends by position along the run (fraction Ra/(Ra+Rb) to the far end),
   which keeps the Elmore delay of the run (a pi per shape).  Coupling caps keep their other side.
3. parallel R of the same layer (via arrays): 1/R = sum 1/Ri.  Repeat 2-3 to a fixed point; then parallel C summed.
Layer changes, branch points, ports and device terminals stay nodes, so every R is one shape (a metal run,
a via / via array, a gate or diffusion piece) and keeps: layer, bbox (union of its pieces, um), length estimate,
original R names.  Provenance: ckt.prov[name] = [(original, weight)] with weights summing to the value
(R: power share, exact through series/parallel; C: farad moved from each original).
"""
from __future__ import annotations
import copy
import re
from collections import defaultdict
from typing import Dict, List

from ..ir import Cap, Circuit, Res


def _bbox(r: Res):
    m = r.meta
    try:
        return (float(m['llx']), float(m['lly']), float(m['urx']), float(m['ury']))
    except (KeyError, TypeError, ValueError):
        return None


def _union(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _len(r: Res) -> float:
    b = r.meta.get('bbox')
    if not b:
        return 0.0
    return max(b[2] - b[0], b[3] - b[1])


_RAW_BBOX = ('llx', 'lly', 'urx', 'ury')


def _pkey(a: str, b: str, coupling: bool) -> tuple:
    """key of a node pair (order-free) + kind: one flat tuple (a nested sorted tuple per cap costs twice the memory)"""
    return (a, b, coupling) if a <= b else (b, a, coupling)


def build(cut: Circuit) -> Circuit:
    out = cut.shell()
    out.res = [Res(r.name, r.n1, r.n2, r.value, r.layer, r.meta) for r in cut.res]   # r.meta is replaced below
    out.caps = [Cap(c.name, c.n1, c.n2, c.value, c.layers, c.xy, c.coupling) for c in cut.caps]  # edited in place
    anchors = set(out.ports) | {out.ground}
    for d in out.devices:
        anchors.update(d.terms.values())
    rid = 0
    res: Dict[int, Res] = {}
    for r in out.res:
        bb = _bbox(r)
        r.meta = {k: v for k, v in r.meta.items() if k not in _RAW_BBOX}     # the bbox tuple replaces llx..ury
        r.meta['bbox'] = bb
        r.meta['parts'] = [(r.name, r.value)]           # (original, power share)
        r.meta['run'] = _len(r)
        res[rid] = r
        rid += 1
    caps: Dict[int, Cap] = {}
    # cap -> {original cap: weight}; only for caps that were moved or merged (absent = {its name: its value}: most
    # caps are never touched, and a dict per cap is the largest part of this step's memory on a big netlist)
    cprov: Dict[int, Dict[str, float]] = {}
    pair: Dict[tuple, int] = {}                      # (node, node, coupling) -> cap: parallel caps are one cap
    for i, c in enumerate(out.caps):
        caps[i] = c
        pair.setdefault(_pkey(c.n1, c.n2, c.coupling), i)
    cid = len(caps)
    adj = defaultdict(set)
    for i, r in res.items():
        adj[r.n1].add(i)
        adj[r.n2].add(i)
    capat = defaultdict(set)
    for i, c in caps.items():
        capat[c.n1].add(i)
        if c.coupling:
            capat[c.n2].add(i)

    def move_caps(n, a, b, fa):
        """caps on node n -> fraction fa to node a, 1-fa to node b"""
        nonlocal cid
        for i in list(capat.pop(n, ())):
            c = caps.pop(i)
            pv = cprov.pop(i, None) or {c.name: c.value}
            for x in (c.n1, c.n2):
                if x != n and x in capat:
                    capat[x].discard(i)
            pair.pop(_pkey(c.n1, c.n2, c.coupling), None)
            for node, f in ((a, fa), (b, 1 - fa)):
                if f <= 1e-12:
                    continue
                n1, n2 = (node, c.n2) if c.n1 == n else (c.n1, node)
                if c.coupling and n1 == n2:               # both sides on the same node: drop (shorted)
                    continue
                key = _pkey(n1, n2, c.coupling)
                j = pair.get(key)
                if j is not None and j in caps:            # parallel to an existing cap: add to it (memory stays flat)
                    pj = cprov.get(j)
                    if pj is None:                         # its provenance before its value changes
                        pj = cprov[j] = {caps[j].name: caps[j].value}
                    caps[j].value += c.value * f
                    for o, w in pv.items():
                        pj[o] = pj.get(o, 0.0) + w * f
                    continue
                caps[cid] = Cap(c.name, n1, n2, c.value * f, c.layers, c.xy, c.coupling)
                cprov[cid] = {o: w * f for o, w in pv.items()}
                pair[key] = cid
                capat[n1].add(cid)
                if c.coupling:
                    capat[n2].add(cid)
                cid += 1

    changed = True
    while changed:
        changed = False
        for n in list(adj):
            if n in anchors or n not in adj:
                continue
            ids = adj[n]
            if len(ids) == 1 and not capat.get(n):          # dangling
                (i,) = ids
                r = res.pop(i)
                o = r.n2 if r.n1 == n else r.n1
                adj[o].discard(i)
                del adj[n]
                changed = True
            elif len(ids) == 2:
                i, j = sorted(ids)
                ri, rj = res[i], res[j]
                if ri.layer != rj.layer:
                    continue
                a = ri.n2 if ri.n1 == n else ri.n1
                b = rj.n2 if rj.n1 == n else rj.n1
                if a == b:
                    continue
                res.pop(i), res.pop(j)
                adj[a].discard(i); adj[b].discard(j); del adj[n]
                tot = ri.value + rj.value
                move_caps(n, a, b, rj.value / tot if tot else 0.5)   # near a when ri is small
                m = dict(ri.meta)
                m['bbox'] = _union(ri.meta.get('bbox'), rj.meta.get('bbox'))
                m['parts'] = ri.meta['parts'] + rj.meta['parts']
                m['run'] = ri.meta['run'] + rj.meta['run']
                res[rid] = Res(ri.name, a, b, tot, ri.layer, m)
                adj[a].add(rid); adj[b].add(rid)
                rid += 1
                changed = True
        groups = defaultdict(list)                          # parallel, same layer
        for i, r in res.items():
            groups[(tuple(sorted((r.n1, r.n2))), r.layer)].append(i)
        for (key, lay), ids in groups.items():
            if len(ids) < 2:
                continue
            rs = [res.pop(i) for i in ids]
            for i in ids:
                adj[key[0]].discard(i); adj[key[1]].discard(i)
            g = sum(1 / r.value for r in rs if r.value > 0)
            req = 1 / g if g else 0.0
            m = dict(rs[0].meta)
            m['bbox'] = None
            m['parts'] = []
            for r in rs:
                m['bbox'] = _union(m['bbox'], r.meta.get('bbox'))
                k = (req / r.value) ** 2 if r.value else 0.0     # power share scaling
                m['parts'] += [(o, w * k) for o, w in r.meta['parts']]
            m['run'] = max(r.meta['run'] for r in rs)
            m['nparallel'] = len(rs)
            res[rid] = Res(rs[0].name, key[0], key[1], req, lay, m)
            adj[key[0]].add(rid); adj[key[1]].add(rid)
            rid += 1
            changed = True

    # names: R_<net>_<layer>_<k>, numbered by position (x then y) within net+layer
    by = defaultdict(list)
    for r in res.values():
        by[(out.net_of(r.n1) or r.n1, r.layer)].append(r)
    safe = lambda s: re.sub(r'[^A-Za-z0-9_]', '_', s)
    prov: Dict[str, list] = {}
    out.res = []
    for (net, lay), rs in sorted(by.items()):
        rs.sort(key=lambda r: (r.meta['bbox'] or (0, 0, 0, 0))[:2])
        for k, r in enumerate(rs):
            r.name = f'R_{safe(net)}_{safe(lay)}_{k}'
            prov[r.name] = list(r.meta['parts'])
            r.meta['orig'] = [o for o, _ in r.meta['parts']]
            r.meta.pop('parts')
            out.res.append(r)
    # parallel C: one per node pair (ground caps per node; coupling per node pair)
    cg: Dict[tuple, int] = {}
    merged: Dict[tuple, Cap] = {}
    mprov: Dict[tuple, list] = {}
    for i, c in caps.items():
        key = _pkey(c.n1, c.n2, c.coupling)
        pv = cprov.get(i)
        own = list(pv.items()) if pv is not None else [(c.name, c.value)]
        if key in merged:
            merged[key].value += c.value
            mprov[key] += own
        else:
            merged[key] = c                       # this step's own copy (made above): no second copy
            mprov[key] = own
    out.caps = []
    for k, (key, c) in enumerate(merged.items()):
        c.name = f'Cc_{k}' if c.coupling else f'Cg_{k}'
        out.caps.append(c)
        prov[c.name] = mprov[key]
    out.prov = prov
    used = anchors | {r.n1 for r in out.res} | {r.n2 for r in out.res} | {c.n1 for c in out.caps} | \
        {c.n2 for c in out.caps}
    out.nodes = {k: v for k, v in out.nodes.items() if k in used}
    for net in out.nets.values():
        net.nodes = [n for n in net.nodes if n in out.nodes]
    out.header = out.header + ['polygon level: one R per layer shape (series same-layer runs, parallel via arrays); '
                               'caps moved to shape ends by position']
    return out
