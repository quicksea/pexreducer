# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Pi level: every net with resistance becomes one C1 - R - C2 (built from a reduced netlist).

Per net (a tree of R from its driver node, as the reduced level writes it):
  target  = the path receiver's pin node (the next path cell, or the output port); for a net off the path: the
            receiver farthest from the driver (in R).
  R       = the DC-exact resistance from the driver node to the target.
  caps    = every capacitor of the net (ground and coupling) is split between the two ends by its position: a cap on
            a node whose path to the driver shares resistance Rs with the driver->target path puts Rs/R of its value
            on the target end and the rest on the driver end.
  -> the total C of the net (what the driver sees) and the Elmore delay to the target are the same as in the reduced
     netlist; a receiver off the path sees the target's waveform if it sits nearer the target, else the driver's.
  Devices (receiver pins) and ports on other nodes of the net move to the nearer end (Rs/R >= 0.5: target).
Coupling caps stay coupling caps (each end split the same way); parallel caps between the same two nodes are summed.
Nets that are not a tree (a loop), or have no R, are kept as they are.
"""
from __future__ import annotations
import copy
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from ..ir import Cap, Circuit, Res


def _tree(rs: List[Res]):
    """parent / R-to-parent by walking from the root over the R graph; None if the net has a loop"""
    adj = defaultdict(list)
    for r in rs:
        adj[r.n1].append((r.n2, r.value)); adj[r.n2].append((r.n1, r.value))
    return adj


def build(red: Circuit, targets: Dict[str, str], drivers: Dict[str, str]) -> Tuple[Circuit, List[dict]]:
    """red: reduced circuit; targets: net -> target node (path receiver pin / output port); drivers: net -> driver
    node (else the root of the reduced tree: the node no R hangs below). -> (pi circuit, one info row per net)"""
    pi = copy.deepcopy(red)
    by_net = defaultdict(list)
    for r in pi.res:
        n1, n2 = pi.net_of(r.n1), pi.net_of(r.n2)
        if n1 and n1 == n2:
            by_net[n1].append(r)
    where: Dict[str, List[Tuple[str, float]]] = {}       # old node -> [(new node, weight)]
    prov: Dict[str, List[Tuple[str, float]]] = {}        # pi element -> [(reduced element, fraction of its value)]
    move: Dict[str, str] = {}                            # old node -> new node (devices, ports)
    drop, info = set(), []
    insts = {d.name.split('/')[0].upper() for d in pi.devices}     # receiver pins are NET:<instance>
    insts |= {i[1:] for i in insts if i.startswith('M')}           # device names carry an M prefix (MXRB1/MM0)
    pins = {n for n in pi.nodes if ':' in n and n.split(':', 1)[1].upper() in insts}
    ends: Dict[str, str] = {}                                      # pi node -> 'drv' | 'rx' (for element names)
    for net, rs in by_net.items():
        child = {r.n2 for r in rs}
        root = drivers.get(net)
        if root is None:
            roots = sorted({r.n1 for r in rs} - child)
            if len(roots) != 1:
                info.append(dict(net=net, kept='no single driver node')); continue
            root = roots[0]
        adj = _tree(rs)
        parent, h, order = {root: None}, {root: 0.0}, [root]
        loop = False
        for n in order:                                  # BFS from the driver: R from the driver to every node
            for m, v in adj[n]:
                if m == parent[n]:
                    continue
                if m in parent:
                    loop = True; continue
                parent[m], h[m] = n, h[n] + v
                order.append(m)
        if loop or len(order) < 2:
            info.append(dict(net=net, kept='loop in the R network' if loop else 'no R')); continue
        tgt = targets.get(net)
        if tgt not in h:
            tgt = max(order, key=lambda n: h[n])         # off the path: the farthest node
        R = h[tgt]
        if R <= 0:
            info.append(dict(net=net, kept='zero R to the target')); continue
        ports = set(pi.ports)
        inner_ports = [x for x in order if x in ports and x not in (root, tgt)]
        if inner_ports:                                  # a port must keep its node (the testbench probes it)
            info.append(dict(net=net, kept=f'port {inner_ports[0]} inside the net')); continue
        on_path, n = {}, tgt
        while n is not None:
            on_path[n] = h[n]; n = parent[n]

        def shared(n):                                   # R shared with the driver -> target path
            while n not in on_path:
                n = parent[n]
            return on_path[n]

        for n in order:
            f = shared(n) / R
            if n in (root, tgt):
                continue
            where[n] = [(root, 1 - f), (tgt, f)]
            move[n] = tgt if f >= 0.5 else root
            drop.add(n)
        path_r = [r for r in rs if (r.n1 in on_path and r.n2 in on_path)]
        for r in rs:
            pi.res.remove(r)
        name = f'R_{net}_pi'
        ends[root], ends[tgt] = 'drv', 'rx'
        prov[name] = [(r.name, 1.0) for r in path_r]
        layers = sorted({r.layer for r in rs if r.layer and r.layer != '?'})
        pi.res.append(Res(name, root, tgt, R, layer=layers[0] if len(layers) == 1 else 'mixed',
                          meta={'pi': net, 'from': ' '.join(r.name for r in rs)}))
        info.append(dict(net=net, driver=root, target=tgt, R=R, nodes=len(order), R_before=len(rs),
                         path_R=[r.name for r in path_r], off_R=[r.name for r in rs if r not in path_r],
                         to_target=sorted({n.split(':', 1)[-1] for n in order if n in move and move[n] == tgt and n in pins}),
                         to_driver=sorted({n.split(':', 1)[-1] for n in order if n in move and move[n] == root and n in pins})))

    # caps: split every end on a removed node; sum parallel caps
    acc: Dict[Tuple[str, str, bool], float] = defaultdict(float)
    src: Dict[Tuple[str, str, bool], list] = defaultdict(list)
    for c in pi.caps:
        e1 = where.get(c.n1, [(c.n1, 1.0)])
        e2 = where.get(c.n2, [(c.n2, 1.0)]) if c.coupling else [(c.n2, 1.0)]
        for a, wa in e1:
            for b, wb in e2:
                if wa * wb <= 0:
                    continue
                if c.coupling and a == b:                # both ends merged into one node: no longer a cap
                    continue
                k = (a, b, c.coupling) if not c.coupling or a <= b else (b, a, True)
                acc[k] += c.value * wa * wb
                src[k].append((c.name, wa * wb))
    pi.caps = []
    used = set()
    def tag(n):                                      # NET_drv / NET_rx for pi ends, else the node itself
        return f"{pi.net_of(n) or n}_{ends[n]}" if n in ends else n.replace(':', '_')

    for (a, b, cpl), v in acc.items():
        nm = (f'C_{tag(a)}_pi' if not cpl else f'Cc_{tag(a)}__{tag(b)}').replace('/', '_')
        base, k = nm, 2
        while nm in used:
            nm = f'{base}_{k}'; k += 1
        used.add(nm)
        pi.caps.append(Cap(nm, a, b, v, layers=('pi',), coupling=cpl))
        prov[nm] = src[(a, b, cpl)]
    # devices and ports on removed nodes move to the nearer end
    for d in pi.devices:
        d.terms = {t: move.get(n, n) for t, n in d.terms.items()}
    pi.ports = [move.get(p, p) for p in pi.ports]
    for n in drop:
        pi.nodes.pop(n, None)
    pi.prov = prov
    pi.header = list(pi.header) + ['pi level: one C1-R-C2 per net (Elmore to the path receiver and total C kept)']
    return pi, info


def node_map(info: List[dict]) -> Dict[str, str]:
    """net -> its driver node in the pi netlist (for initial conditions)"""
    return {i['net']: i['driver'] for i in info if 'driver' in i}


def targets(red: Circuit, sel, ev, cinfo, tog) -> Tuple[Dict[str, str], Dict[str, str]]:
    """net -> path receiver pin node (or the output port), net -> driver node, for every path stage"""
    from ..explain import segment_list
    outs = {o.upper() for o in sel.outputs}
    tg, dv = {}, {}
    for s in segment_list(red, sel, ev, cinfo, tog):
        net = s['net']
        for r in [r.replace('port ', '') for r in s.get('receivers') or []]:
            cand = r if r.upper() in outs else f"{net}:{r.split('.')[0]}"
            if cand in red.nodes:
                tg[net] = cand
                break
        d = s['driver'].replace('port ', '')
        dn = d if s['driver'].startswith('port') else f'{net}:drv'
        if dn in red.nodes:
            dv[net] = dn
    return tg, dv


def for_reduced(red: Circuit, sel, ev, cinfo, tog) -> Tuple[Circuit, List[dict]]:
    """the pi level of a reduced netlist (what run writes and what explain / whatif --mode pi use)"""
    tg, dv = targets(red, sel, ev, cinfo, tog)
    return build(red, tg, dv)
