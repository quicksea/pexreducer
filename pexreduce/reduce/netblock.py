# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""M2: per-net compact RC blocks (transistors untouched).

For every net of the cut circuit:
  * driver node D   = the net's source/drain device terminals (the driving stage), or the
                      port node if no device drives it (trigger input);
  * receiver hubs   = gate terminals grouped per receiving instance (path or load gate);
                      an output port is a receiver too;
  * exact electrical data from the extracted RC: Ginv = inverse of the conductance matrix
    with D as reference. Ginv[j,j] = DC resistance D->j; Ginv[i,j] = resistance shared by
    the D->i and D->j paths (exact for RC trees);
  * the receiver tree is rebuilt from the shared resistances (agglomerative: branch point
    height = shared resistance), then compressed: trunk nodes closer than tol*Rmax merge,
    load receivers with small ribs sit directly on the trunk; the path receiver keeps its rib;
  * every original capacitance is placed on the D->receiver path at its own resistance
    height (linear split between the two bracketing compact nodes): total C exact, Elmore
    to every receiver preserved before compression;
  * coupling between two toggling nets stays explicit (mapped to compact nodes, summed per
    node pair); coupling to a static net becomes ground C (static nets are AC ground).
Nets without receivers (stage-internal stack nodes, outputs of load gates) become one
node with their total C.
"""
from __future__ import annotations
import copy
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

import numpy as np

from ..ir import Cap, Circuit, Node, Net, Res


def _inst(dev_name: str) -> str:
    n = dev_name[1:] if dev_name[:1] in 'MmXx' else dev_name
    return n.rsplit('/', 1)[0] if '/' in n else n


@dataclass
class _TNode:
    name: str
    height: float
    parent: Optional['_TNode'] = None
    leaf: Optional[str] = None        # receiver key for leaves
    is_path: bool = False


def compact(ckt: Circuit, path_devices: Set[str], toggling: Set[str], tol: float = 0.05,
            report: Optional[list] = None, r_floor: float = 0.0, keep_cc: bool = True) -> Circuit:
    """tol: merge threshold as a fraction of each net's Rmax; r_floor (ohm, >0): never merge across
    more than this absolute resistance; keep_cc False: all coupling becomes ground C."""
    sup = {ckt.ground}
    devs = ckt.devices
    # device terminals per net
    term_role: Dict[str, List[Tuple[str, str]]] = defaultdict(list)    # node -> [(dev, role)]
    for d in devs:
        for role, n in d.terms.items():
            term_role[n].append((d.name, role))
    net_nodes: Dict[str, List[str]] = defaultdict(list)
    for n, nd in ckt.nodes.items():
        net_nodes[nd.net].append(n)
    res_by_net: Dict[str, List[Res]] = defaultdict(list)
    for r in ckt.res:
        res_by_net[ckt.net_of(r.n1)].append(r)
    gcap: Dict[str, float] = defaultdict(float)
    gcap_src: Dict[str, List[Tuple[str, float]]] = defaultdict(list)     # node -> [(original cap, value)]
    cc_keep: List[Cap] = []
    for c in ckt.caps:
        if not c.coupling:
            gcap[c.n1] += c.value
            gcap_src[c.n1].append((c.name, c.value))
            continue
        a, b = ckt.net_of(c.n1), ckt.net_of(c.n2)
        if keep_cc and a in toggling and b in toggling and a != b:
            cc_keep.append(c)
        else:                                    # static side = AC ground
            gcap[c.n1] += c.value
            gcap[c.n2] += c.value
            gcap_src[c.n1].append((c.name, c.value))
            gcap_src[c.n2].append((c.name, c.value))
    prov_c: Dict[str, List[Tuple[str, float]]] = defaultdict(list)       # compact node -> [(cap, F)]
    prov_r: Dict[str, List[Tuple[str, float, List[str]]]] = {}           # reduced R -> [(clean R, drop, originals)]

    ports = set(ckt.ports)
    rename: Dict[str, str] = {}                  # original node -> compact node
    cmap: Dict[str, List[Tuple[str, float]]] = {}  # original node -> [(compact node, weight)]
    new_res: List[Res] = []
    new_cap: Dict[str, float] = defaultdict(float)
    new_nodes: Dict[str, Node] = {}

    for net in sorted(ckt.nets):
        nodes = net_nodes.get(net, [])
        if not nodes:
            continue
        drv = [n for n in nodes if any(r in ('d', 's') for _, r in term_role.get(n, ()))]
        port_nodes = [n for n in nodes if n in ports]
        rx: Dict[str, List[str]] = defaultdict(list)          # receiver key -> its nodes
        rx_path: Dict[str, bool] = {}
        for n in nodes:
            for dn, role in term_role.get(n, ()):
                if role == 'g':
                    key = f'{net}:{_inst(dn)}'
                    if n not in rx[key]:
                        rx[key].append(n)
                    rx_path[key] = rx_path.get(key, False) or dn in path_devices
        if not drv and port_nodes:
            drv = [port_nodes[0]]                            # input port drives the net
            for p in port_nodes[1:]:
                rx[p] = [p]; rx_path[p] = True
        else:
            for p in port_nodes:                             # output port = receiver
                rx[p] = [p]; rx_path[p] = True
        dname = port_nodes[0] if (port_nodes and drv == [port_nodes[0]]) else f'{net}:drv'
        totc = sum(gcap.get(n, 0.0) for n in nodes)

        if not drv or not rx:
            # lumped: one node carries all of the net's C
            lump = port_nodes[0] if port_nodes else f'{net}:n'
            for n in nodes:
                rename[n] = lump
                cmap[n] = [(lump, 1.0)]
            new_cap[lump] += totc
            for n in nodes:
                prov_c[lump] += gcap_src.get(n, [])
            new_nodes[lump] = Node(lump, net, 'port' if lump in ports else 'sub')
            if report is not None:
                report.append(dict(net=net, kind='lumped', C=totc))
            continue

        # ---- index map with merged groups (D, receiver hubs)
        idx: Dict[str, int] = {}
        for n in drv:
            idx[n] = 0
        keys = sorted(rx, key=lambda k: (not rx_path[k], k))
        for i, k in enumerate(keys, start=1):
            for n in rx[k]:
                if n not in idx:
                    idx[n] = i
        nxt = len(keys) + 1
        for n in nodes:
            if n not in idx:
                idx[n] = nxt; nxt += 1
        N = nxt
        G = np.zeros((N, N))
        for r in res_by_net.get(net, ()):
            a, b = idx.get(r.n1), idx.get(r.n2)
            if a is None or b is None or a == b:
                continue
            g = 1.0 / max(r.value, 1e-6)
            G[a, a] += g; G[b, b] += g; G[a, b] -= g; G[b, a] -= g
        c = np.zeros(N)
        for n in nodes:
            c[idx[n]] += gcap.get(n, 0.0)
        # connectivity from D (index 0)
        reach = {0}; stack = [0]
        nz = [np.nonzero(G[i])[0] for i in range(N)]
        while stack:
            i = stack.pop()
            for j in nz[i]:
                if j not in reach:
                    reach.add(j); stack.append(j)
        sub = sorted(reach - {0})
        Ginv = np.zeros((N, N))
        if sub:
            Gr = G[np.ix_(sub, sub)]
            Ginv[np.ix_(sub, sub)] = np.linalg.inv(Gr)
        leaves = [i for i in range(1, len(keys) + 1)]
        # unreachable receivers attach to D directly (zero R)
        Rmax = max([Ginv[i, i] for i in leaves] + [1e-9])

        # ---- agglomerative receiver tree
        tn: Dict[int, _TNode] = {}
        clusters: List[Tuple[_TNode, List[int]]] = []
        for i in leaves:
            k = keys[i - 1]
            leaf_name = k if k in ports else k
            t = _TNode(leaf_name, Ginv[i, i], leaf=k, is_path=rx_path[k])
            tn[i] = t
            clusters.append((t, [i]))
        cnt = 0
        while len(clusters) > 1:
            best = None
            for a in range(len(clusters)):
                for b in range(a + 1, len(clusters)):
                    s = np.mean([Ginv[i, j] for i in clusters[a][1] for j in clusters[b][1]])
                    if best is None or s > best[0]:
                        best = (s, a, b)
            s, a, b = best
            (ta, ma), (tb, mb) = clusters[a], clusters[b]
            h = max(0.0, min(s, ta.height, tb.height))
            t = _TNode(f'{net}:t{cnt}', h); cnt += 1
            ta.parent = t; tb.parent = t
            clusters = [cl for i, cl in enumerate(clusters) if i not in (a, b)] + [(t, ma + mb)]
        root = clusters[0][0]
        droot = _TNode(dname, 0.0)
        root.parent = droot
        seen = {}
        for t in tn.values():
            x = t
            while x is not None and id(x) not in seen:
                seen[id(x)] = x
                x = x.parent
        alln: List[_TNode] = list(seen.values())
        # ---- compression: bin trunk nodes into taps. A node merges into the tap of its parent only if
        # it lies within thr of that TAP'S OWN height (not of its immediate parent), so merges never
        # cascade: the trunk stays a chain of taps <= thr apart and every rib absorbs < thr of trunk R.
        thr = tol * Rmax if r_floor <= 0 else min(tol * Rmax, r_floor)
        rep: Dict[int, _TNode] = {}
        for t in sorted(alln, key=lambda x: x.height):
            p = t.parent
            if p is None:
                rep[id(t)] = t
                continue
            pr = rep[id(p)]
            mergeable = (t.leaf is None) or (not t.is_path)
            rep[id(t)] = pr if (mergeable and t.height - pr.height < thr) else t
        for t in alln:
            r = rep[id(t)]
            if r is not t:
                t.merged_into = r  # type: ignore[attr-defined]
        for t in alln:
            if getattr(t, 'merged_into', None) is None and t.parent is not None:
                t.parent = rep[id(t.parent)]
        def node_of(t: _TNode) -> _TNode:
            return getattr(t, 'merged_into', None) or t
        # ---- emit resistors
        kept = [t for t in alln if node_of(t) is t]
        leaf_of = {}                                  # kept node -> a representative leaf index below it
        for i in leaves:
            x = node_of(tn[i])
            path_leaf = tn[i].is_path
            while x is not None:
                if id(x) not in leaf_of or (path_leaf and not leaf_of[id(x)][1]):
                    leaf_of[id(x)] = (i, path_leaf)
                x = x.parent
        net_res = res_by_net.get(net, ())
        for t in kept:
            if t.parent is None:
                continue
            p = t.parent
            r = t.height - p.height
            if r <= 0:
                r = 1e-3
            rname = f'R_{_safe(net)}_{_safe(t.name.split(":")[-1])}'
            if id(t) in leaf_of:                      # unit current D -> leaf: drops inside [p.height, t.height]
                j = leaf_of[id(t)][0]
                shares = []
                for rr in net_res:
                    a_, b_ = idx.get(rr.n1), idx.get(rr.n2)
                    if a_ is None or b_ is None:
                        continue
                    va, vb = Ginv[a_, j], Ginv[b_, j]
                    drop, mid = abs(va - vb), (va + vb) / 2
                    if drop > 1e-12 and p.height - 1e-9 <= mid <= t.height + 1e-9:
                        # power share I^2 R = drop^2 / R: sums to the effective R even with parallel paths
                        shares.append((rr.name, drop * drop / max(rr.value, 1e-9), list(rr.meta.get('orig', [rr.name]))))
                prov_r[rname] = shares
            new_res.append(Res(rname, p.name, t.name, r,
                               'block', {'note': f'net {net}: {"rib" if t.leaf else "trunk"} '
                                                 f'(DC-exact from driver: {t.height:.1f} ohm at end)'}))
        for t in kept:
            new_nodes[t.name] = Node(t.name, net, 'port' if t.name in ports else 'sub')
        # ---- renames: driver terminals -> D, receiver terminals -> hub
        for n in drv:
            rename[n] = dname
        for i, k in enumerate(keys, start=1):
            hub = node_of(tn[i]).name
            for n in rx[k]:
                rename[n] = hub
        # ---- capacitance placement
        # path from D to each leaf (compact nodes, heights)
        def chain(t: _TNode) -> List[_TNode]:
            out = []
            x = node_of(t)
            while x is not None:
                out.append(x); x = x.parent
            return out[::-1]
        chains = {i: chain(tn[i]) for i in leaves}
        for n in nodes:
            k = idx[n]
            if k == 0 or k not in reach:
                cmap[n] = [(dname, 1.0)]
            else:
                j = max(leaves, key=lambda j: Ginv[k, j])
                h = Ginv[k, j]
                ch = chains[j]
                w = [(ch[-1].name, 1.0)]
                for a_, b_ in zip(ch, ch[1:]):
                    if a_.height <= h <= b_.height:
                        f = 0.0 if b_.height == a_.height else (h - a_.height) / (b_.height - a_.height)
                        w = [(a_.name, 1 - f), (b_.name, f)]
                        break
                else:
                    if h <= ch[0].height:
                        w = [(ch[0].name, 1.0)]
                cmap[n] = w
            for cn, f in cmap[n]:
                new_cap[cn] += f * gcap.get(n, 0.0)
                prov_c[cn] += [(nm, f * v) for nm, v in gcap_src.get(n, [])]
        if report is not None:
            report.append(dict(net=net, kind='block', C=totc, Rmax=Rmax, receivers=len(keys),
                               path_rx=sum(rx_path.values()), nodes=len(kept),
                               R=sum(1 for t in kept if t.parent is not None)))

    # ---- assemble
    out = copy.deepcopy(ckt)
    out.res = new_res
    caps = [Cap(f'C_{_safe(n)}', n, ckt.ground, v) for n, v in sorted(new_cap.items()) if v > 0]
    # coupling between two toggling nets: ONE cap per net pair, placed at the compact node of each net
    # that carries most of that pair's coupling (physically: where the two nets run side by side).
    pair_val: Dict[Tuple[str, str], float] = defaultdict(float)
    pair_pos: Dict[Tuple[str, str], Dict[str, Dict[str, float]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    for c in cc_keep:
        na, nb = ckt.net_of(c.n1), ckt.net_of(c.n2)
        key = tuple(sorted((na, nb)))
        pair_val[key] += c.value
        for n, net_ in ((c.n1, na), (c.n2, nb)):
            for cn, f in cmap.get(n, [(n, 1.0)]):
                pair_pos[key][net_][cn] += f * c.value
    prov_cc: Dict[str, List[Tuple[str, float]]] = defaultdict(list)
    for c in cc_keep:
        key = tuple(sorted((ckt.net_of(c.n1), ckt.net_of(c.n2))))
        prov_cc[f'Cc_{_safe(key[0])}__{_safe(key[1])}'].append((c.name, c.value))
    for key in sorted(pair_val):
        a = max(pair_pos[key][key[0]].items(), key=lambda kv: kv[1])[0]
        b = max(pair_pos[key][key[1]].items(), key=lambda kv: kv[1])[0]
        caps.append(Cap(f'Cc_{_safe(key[0])}__{_safe(key[1])}', a, b, pair_val[key], coupling=True))
    out.caps = caps
    for d in out.devices:
        d.terms = {k: rename.get(v, v) for k, v in d.terms.items()}
    out.nodes = new_nodes
    for net in out.nets.values():
        net.nodes = [n for n, nd in new_nodes.items() if nd.net == net.name]
    out.header = ckt.header + [f'M2 compact RC blocks, tol={tol}']
    if report is not None:
        report.append(dict(net='__provenance__', kind='provenance',
                           R=prov_r, C={f'C_{_safe(n)}': v for n, v in prov_c.items()}, Cc=dict(prov_cc)))
    return out


def _safe(s: str) -> str:
    return ''.join(ch if ch.isalnum() or ch in '_' else '_' for ch in s)
