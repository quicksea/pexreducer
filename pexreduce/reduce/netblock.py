# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""M2: per-net compact RC blocks (transistors untouched).

For every net of the cut circuit:
  * driver node D   = the source/drain terminals of the net's driving instance (the driving stage), or
                      the port node if no device drives it (trigger input). Source/drain terminals of
                      OTHER instances (a second driver at the far end, pass gates, the 128 access
                      transistors of a bitline) are separate leaves of the tree at their own position:
                      close ones merge back into D through the tap merge, far ones keep their wire.
                      A net with several driving instances and a port is rooted at the port.
                      Supply nets keep all driver terminals on one node (ideal rail, as before);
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
node with their total C. Nets above max_net_nodes nodes or max_leaves leaves: a signal net is kept
as extracted (warning in the report), a supply net is lumped on one node (ideal rail).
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


SUPPLY_PREFIX = ('VDD', 'VSS', 'GND', 'VCC', 'VEE')


def supply_nets(ckt: Circuit, names=None) -> Set[str]:
    """the circuit's supply nets: the ground plus the given supply names (case-insensitive), else nets named
    VDD* / VSS* / GND* / VCC* / VEE*"""
    up = {n.upper(): n for n in ckt.nets}
    up.update({p.upper(): p for p in ckt.ports if p.upper() not in up})   # supplies not extracted: port names
    out = {ckt.ground} if ckt.ground in ckt.nets else set()
    if names:
        out |= {up[n.upper()] for n in names if n.upper() in up}
    else:
        out |= {n for u, n in up.items() if u.startswith(SUPPLY_PREFIX)}
    return out


def limits(cfg: dict, supplies=None) -> dict:
    """compact() keyword arguments from a run config (reduce.max_net_nodes / max_leaves) and the supply names"""
    r = cfg.get('reduce') or {}
    cc = (r.get('coupling') or {}).get('placement', 'net_pair')
    if cc not in ('net_pair', 'distributed', 'auto'):
        raise ValueError(f"reduce.coupling.placement must be net_pair, distributed or auto, got {cc!r}")
    return dict(supplies=list(supplies or []) or None, max_net_nodes=int(r.get('max_net_nodes', 2000)),
                max_leaves=int(r.get('max_leaves', 400)), cc_placement=cc,
                cc_share=float((r.get('coupling') or {}).get('share', 0.1)))


def compact(ckt: Circuit, path_devices: Set[str], toggling: Set[str], tol: float = 0.05,
            report: Optional[list] = None, r_floor: float = 0.0, keep_cc: bool = True,
            supplies=None, max_net_nodes: int = 2000, max_leaves: int = 400,
            cc_placement: str = 'net_pair', cc_share: float = 0.1) -> Circuit:
    """tol: merge threshold as a fraction of each net's Rmax; r_floor (ohm, >0): never merge across
    more than this absolute resistance; keep_cc False: all coupling becomes ground C; supplies: supply
    names (default: by name, see supply_nets); max_net_nodes / max_leaves: larger nets are not reduced;
    cc_placement: 'net_pair' = one coupling cap per net pair at the node carrying most of it, 'distributed' =
    each coupling cap split onto the compact nodes its two ends map to (summed per node pair), 'auto' = distributed
    for net pairs whose coupling exceeds cc_share of either net's total C, net_pair for the rest."""
    sup = supply_nets(ckt, supplies)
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
    self_cc: List[Cap] = []
    for c in ckt.caps:
        if not c.coupling:
            gcap[c.n1] += c.value
            gcap_src[c.n1].append((c.name, c.value))
            continue
        a, b = ckt.net_of(c.n1), ckt.net_of(c.n2)
        if a == b and a is not None:             # both ends on one net (some extractors): kept between the
            self_cc.append(c)                    # compact nodes its ends map to (dropped where they are one node)
            continue
        if keep_cc and a in toggling and b in toggling:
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

    acc = NetAcc(rename, cmap, new_res, new_cap, new_nodes, prov_c, prov_r)
    for net in sorted(ckt.nets):
        reduce_net(acc, net, net_nodes.get(net, []), res_by_net.get(net, ()), gcap, gcap_src, term_role, ports, sup,
                   path_devices, tol, r_floor, max_net_nodes, max_leaves, report)

    return assemble(ckt, acc, cc_keep, ckt.net_of, ckt.total_cap, tol, report, cc_placement, cc_share,
                    self_cc=self_cc)


class _Sink:
    """stands in for the provenance dict when provenance is off: every list it hands out drops what is appended"""
    class _L:
        def append(self, _x):
            pass

    def __getitem__(self, _k):
        return self._L()


def assemble(base: Circuit, acc: 'NetAcc', cc_keep, net_of, total_cap, tol: float, report: Optional[list],
             cc_placement: str, cc_share: float, provenance: bool = True, self_cc=()) -> Circuit:
    """the compact circuit from what reduce_net() built over all nets: base = the circuit (name, ports, nets,
    devices, header, ground; its res / caps / nodes are not used); cc_keep = the coupling caps kept explicit
    (objects with name, n1, n2, value; iterated more than once), net_of(node) -> net, total_cap() -> {net: C}
    (only for cc_placement auto). provenance False: no provenance entry in the report (reduce.provenance, stream
    engine: explain rebuilds it per net)."""
    rename, cmap, new_res, new_cap, new_nodes, prov_c, prov_r = (acc.rename, acc.cmap, acc.new_res, acc.new_cap,
                                                                acc.new_nodes, acc.prov_c, acc.prov_r)
    # ---- assemble
    out = base.shell()                    # res, caps, nodes replaced here; devices' terms and nets' nodes below
    out.res = new_res
    caps = [Cap(f'C_{_safe(n)}', n, base.ground, v) for n, v in sorted(new_cap.items()) if v > 0]
    # coupling between two toggling nets: ONE cap per net pair, placed at the compact node of each net
    # that carries most of that pair's coupling (physically: where the two nets run side by side).
    pair_val: Dict[Tuple[str, str], float] = defaultdict(float)
    pos: Dict[tuple, float] = {}           # (net pair, net, compact node) -> C there, first appearance order
    for c in cc_keep:
        na, nb = net_of(c.n1), net_of(c.n2)
        key = tuple(sorted((na, nb)))
        pair_val[key] += c.value
        for n, net_ in ((c.n1, na), (c.n2, nb)):
            for cn, f in cmap.get(n, [(n, 1.0)]):
                k3 = (key, net_, cn)
                pos[k3] = pos.get(k3, 0.0) + f * c.value
    # per (pair, net): the node with the most coupling, the first one on a tie (as max() over the nodes in that order)
    best: Dict[tuple, list] = {}
    for (key, net_, cn), v in pos.items():
        b = best.get((key, net_))
        if b is None:
            best[(key, net_)] = [cn, v]
        elif v > b[1]:
            b[0], b[1] = cn, v
    del pos

    def top(key, net_):
        return best[(key, net_)][0]
    prov_cc = defaultdict(list) if provenance else _Sink()
    for c in (cc_keep if provenance else ()):
        key = tuple(sorted((net_of(c.n1), net_of(c.n2))))
        prov_cc[f'Cc_{_safe(key[0])}__{_safe(key[1])}'].append((c.name, c.value))
    if cc_placement in ('distributed', 'auto'):
        # auto: distribute only a pair whose coupling is a large share (> cc_share) of either net's total C (a
        # strong neighbour switching the other way: Miller); the other pairs stay one cap per pair
        tot = total_cap() if cc_placement == 'auto' else {}
        spread = {k for k, v in pair_val.items() if cc_placement == 'distributed' or
                  v > cc_share * min(tot.get(k[0], 0.0) or float('inf'), tot.get(k[1], 0.0) or float('inf'))}
        node_pair: Dict[Tuple[str, str], float] = defaultdict(float)
        prov_cc = defaultdict(list) if provenance else _Sink()
        for key in sorted(set(pair_val) - spread):
            a = top(key, key[0])
            b = top(key, key[1])
            k2 = tuple(sorted((a, b)))
            node_pair[k2] += pair_val[key]
        for c in cc_keep:
            key = tuple(sorted((net_of(c.n1), net_of(c.n2))))
            if key not in spread:
                a = top(key, key[0])
                b = top(key, key[1])
                k2 = tuple(sorted((a, b)))
                prov_cc[f'Cc_{_safe(k2[0])}__{_safe(k2[1])}'].append((c.name, c.value))
                continue
            for an, fa in cmap.get(c.n1, [(c.n1, 1.0)]):
                for bn, fb in cmap.get(c.n2, [(c.n2, 1.0)]):
                    if an == bn or fa * fb <= 1e-9:
                        continue
                    k2 = tuple(sorted((an, bn)))
                    node_pair[k2] += fa * fb * c.value
                    prov_cc[f'Cc_{_safe(k2[0])}__{_safe(k2[1])}'].append((c.name, fa * fb * c.value))
        for (a, b), v in sorted(node_pair.items()):
            caps.append(Cap(f'Cc_{_safe(a)}__{_safe(b)}', a, b, v, coupling=True))
    else:
        for key in sorted(pair_val):
            a = top(key, key[0])
            b = top(key, key[1])
            caps.append(Cap(f'Cc_{_safe(key[0])}__{_safe(key[1])}', a, b, pair_val[key], coupling=True))
    # same-net coupling (both ends on one net): a cap between the compact nodes its ends map to, by their shares;
    # the share whose ends land on one compact node is dropped (no charge moves through it)
    sp: Dict[Tuple[str, str], float] = defaultdict(float)
    for c in self_cc:
        for an, fa in cmap.get(c.n1, [(rename.get(c.n1, c.n1), 1.0)]):
            for bn, fb in cmap.get(c.n2, [(rename.get(c.n2, c.n2), 1.0)]):
                if an != bn and fa * fb > 1e-9:
                    k2 = tuple(sorted((an, bn)))
                    sp[k2] += fa * fb * c.value
                    if provenance:
                        prov_cc[f'Cs_{_safe(k2[0])}__{_safe(k2[1])}'].append((c.name, fa * fb * c.value))
    for (a, b), v in sorted(sp.items()):
        caps.append(Cap(f'Cs_{_safe(a)}__{_safe(b)}', a, b, v, coupling=True))
    out.caps = caps
    for d in out.devices:
        d.terms = {k: rename.get(v, v) for k, v in d.terms.items()}
    out.nodes = new_nodes
    by_net: Dict[str, List[str]] = defaultdict(list)
    for n, nd in new_nodes.items():
        by_net[nd.net].append(n)
    for net in out.nets.values():
        net.nodes = by_net.get(net.name, [])
    out.header = base.header + [f'M2 compact RC blocks, tol={tol}']
    if report is not None and provenance:
        report.append(dict(net='__provenance__', kind='provenance',
                           R=prov_r, C={f'C_{_safe(n)}': v for n, v in prov_c.items()}, Cc=dict(prov_cc)))
    return out


@dataclass
class NetAcc:
    """what reduce_net() builds up over the nets (see compact())"""
    rename: Dict[str, str]
    cmap: Dict[str, List[Tuple[str, float]]]
    new_res: List[Res]
    new_cap: Dict[str, float]
    new_nodes: Dict[str, Node]
    prov_c: Dict[str, List[Tuple[str, float]]]
    prov_r: Dict[str, list]


def reduce_net(acc: 'NetAcc', net: str, nodes: List[str], net_res, gcap, gcap_src, term_role, ports, sup,
               path_devices, tol: float, r_floor: float, max_net_nodes: int, max_leaves: int,
               report: Optional[list]) -> None:
    """one net of compact(): its nodes (in netlist order), its R (net_res, netlist order), ground C per node
    (gcap / gcap_src: every node of the net), the device terminals on each node (term_role: node -> [(device, role)])
    -> the compact R / C / nodes, renames and node maps added to acc (and its report entry). The streaming engine
    calls this per net as it reads the DSPF; compact() for every net of an in-memory circuit."""
    rename, cmap, new_res, new_cap, new_nodes, prov_c, prov_r = (acc.rename, acc.cmap, acc.new_res, acc.new_cap,
                                                                acc.new_nodes, acc.prov_c, acc.prov_r)
    res_by_net = {net: net_res}
    if not nodes:
        return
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
    n_drv_groups = 1
    if drv and net not in sup:
        # driver terminals per instance; the driving instance is D, the others are leaves at their position
        grp: Dict[str, List[str]] = {}
        gpath: Dict[str, bool] = {}
        for n in drv:
            ins = sorted({_inst(dn) for dn, r in term_role[n] if r in ('d', 's')})
            grp.setdefault(ins[0], []).append(n)
            gpath[ins[0]] = gpath.get(ins[0], False) or any(
                dn in path_devices for dn, r in term_role[n] if r in ('d', 's'))
        n_drv_groups = len(grp)
        if len(grp) > 1:
            order = sorted(grp, key=lambda g: (not gpath[g], -len(grp[g]), g))
            if port_nodes:                              # several drivers and a port: the port is the root
                drv, others = [port_nodes[0]], order
            else:
                drv, others = grp[order[0]], order[1:]
            for g in others:
                key = f'{net}:{g}'
                for n in grp[g]:
                    if n not in rx[key]:
                        rx[key].append(n)
                rx_path[key] = rx_path.get(key, False)  # mergeable unless it is also a path receiver
    if not drv and port_nodes:
        drv = [port_nodes[0]]                            # input port drives the net
        for p in port_nodes[1:]:
            rx[p] = [p]; rx_path[p] = True
    else:
        for p in port_nodes:                             # output port = receiver
            rx[p] = [p]; rx_path[p] = True
    if n_drv_groups > 1 and port_nodes and drv == [port_nodes[0]]:
        rx.pop(port_nodes[0], None); rx_path.pop(port_nodes[0], None)   # the root port is not a receiver
    dname = port_nodes[0] if (port_nodes and drv == [port_nodes[0]]) else f'{net}:drv'
    totc = sum(gcap.get(n, 0.0) for n in nodes)

    if drv and rx and (len(nodes) > max_net_nodes or len(rx) > max_leaves):
        if net in sup:                                  # huge supply: one node (ideal rail)
            lump = port_nodes[0] if port_nodes else f'{net}:n'
            for n in nodes:
                rename[n] = lump
                cmap[n] = [(lump, 1.0)]
                prov_c[lump] += gcap_src.get(n, [])
            new_cap[lump] += totc
            new_nodes[lump] = Node(lump, net, 'port' if lump in ports else 'sub')
            if report is not None:
                report.append(dict(net=net, kind='lumped', C=totc, note=f'supply, {len(nodes)} nodes: ideal rail'))
            return
        for n in nodes:                                 # huge signal net: kept as extracted
            rename[n] = n
            cmap[n] = [(n, 1.0)]
            new_cap[n] += gcap.get(n, 0.0)
            prov_c[n] += gcap_src.get(n, [])
            new_nodes[n] = Node(n, net, 'port' if n in ports else 'sub')
        for r in res_by_net.get(net, ()):
            new_res.append(Res(r.name, r.n1, r.n2, r.value, r.layer, dict(r.meta)))
            prov_r[r.name] = [(r.name, r.value, list(r.meta.get('orig', [r.name])))]
        if report is not None:
            report.append(dict(net=net, kind='kept', C=totc, nodes=len(nodes), receivers=len(rx),
                               note=f'{len(nodes)} nodes / {len(rx)} leaves: above max_net_nodes '
                                    f'{max_net_nodes} or max_leaves {max_leaves}, kept as extracted'))
        return

    if drv and rx and any(len(v) > 1 for v in rx.values()):
        rx, rx_path = _split_hubs(net, nodes, drv, rx, rx_path, res_by_net.get(net, ()), tol, r_floor)

    # receivers that share a node (several gates on one DSPF node: not xACT, other extractors) are one hub; a
    # receiver on a driver node sits at D. Was: the later hub had no node of its own (renamed onto D, zero R).
    drv_set = set(drv)
    order = sorted(rx, key=lambda k: (k not in ports, not rx_path[k], k))   # an output port names its hub
    pnode = {rx[k][0]: k for k in order if k in ports and rx[k] and rx[k][0] not in drv_set}   # port node -> hub
    head = {k: k for k in order}                        # union-find over the other hubs, joined by shared nodes

    def root(k):
        while head[k] != k:
            head[k] = head[head[k]]; k = head[k]
        return k
    owner: Dict[str, str] = {}
    for k in order:
        if k in ports:
            continue
        for n in rx[k]:
            if n in drv_set or n in pnode:
                continue
            if n in owner:
                a_, b_ = root(owner[n]), root(k)
                if a_ != b_:                            # the earlier hub (path receivers first) represents both
                    if order.index(a_) > order.index(b_):
                        a_, b_ = b_, a_
                    head[b_] = a_
            else:
                owner[n] = k
    merged: Dict[str, List[str]] = {k: [n] for n, k in pnode.items()}
    into: Dict[str, str] = {}                           # non-port component root -> the port hub it joins
    for k in order:
        if k in ports:
            continue
        r_ = root(k)
        for n in rx[k]:
            if n in pnode and r_ not in into:           # on an output port's node: one hub with that port
                into[r_] = pnode[n]                     # (the first port; another port keeps its own node)
    for k in order:
        if k in ports:
            continue
        r_ = root(k)
        tgt = into.get(r_, r_)
        lst = merged.setdefault(tgt, [])
        lst.extend(n for n in rx[k] if n not in drv_set and n not in pnode and n not in lst)
        if tgt != k:
            rx_path[tgt] = rx_path.get(tgt, False) or rx_path[k]
    rx = defaultdict(list, {k: v for k, v in merged.items() if v})   # only on driver nodes: a leaf at D (dropped)
    rx_path = {k: rx_path[k] for k in rx}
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
        return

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
    leaves = [i for i in range(1, len(keys) + 1)]
    # Gl[k, j-1] = (G^-1)[k, j] for every node k and leaf j: only these columns are used
    Gl = np.zeros((N, len(leaves)))
    lsub = [j for j in leaves if j in reach]
    if sub and lsub:
        pos = {k: i for i, k in enumerate(sub)}
        E = np.zeros((len(sub), len(lsub)))
        for c_, j in enumerate(lsub):
            E[pos[j], c_] = 1.0
        X = _solve(G[np.ix_(sub, sub)], E)
        for c_, j in enumerate(lsub):
            Gl[sub, j - 1] = X[:, c_]
    # unreachable receivers attach to D directly (zero R)
    Rmax = max([Gl[i, i - 1] for i in leaves] + [1e-9])

    # ---- agglomerative receiver tree
    tn: Dict[int, _TNode] = {}
    for i in leaves:
        k = keys[i - 1]
        tn[i] = _TNode(k, Gl[i, i - 1], leaf=k, is_path=rx_path[k])
    # agglomerative tree, average linkage kept incrementally (= mean shared R over member pairs)
    nl_ = len(leaves)
    S = Gl[leaves, :].copy() if nl_ else np.zeros((0, 0))
    np.fill_diagonal(S, -np.inf)
    node = [tn[i] for i in leaves]
    size = [1] * nl_
    alive = np.ones(nl_, bool)
    cnt = 0
    for _ in range(nl_ - 1):
        m = np.where(alive[:, None] & alive[None, :], S, -np.inf)
        a, b = np.unravel_index(int(np.argmax(m)), m.shape)
        a, b = int(min(a, b)), int(max(a, b))
        ta, tb = node[a], node[b]
        h = max(0.0, min(S[a, b], ta.height, tb.height))
        t = _TNode(f'{net}:t{cnt}', h); cnt += 1
        ta.parent = t; tb.parent = t
        row = (size[a] * S[a] + size[b] * S[b]) / (size[a] + size[b])
        S[a, :] = row; S[:, a] = row; S[a, a] = -np.inf
        alive[b] = False
        node[a], size[a] = t, size[a] + size[b]
    root = node[int(np.argmax(alive))]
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
    depth: Dict[int, int] = {}
    for t in alln:
        d_, x = 0, t
        while x.parent is not None:
            x = x.parent; d_ += 1
        depth[id(t)] = d_
    for t in sorted(alln, key=lambda x: (x.height, depth[id(x)])):    # parents first, also on height ties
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
                va, vb = Gl[a_, j - 1], Gl[b_, j - 1]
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
            j = max(leaves, key=lambda j: Gl[k, j - 1])
            h = Gl[k, j - 1]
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



def _split_hubs(net, nodes, drv, rx, rx_path, res, tol, r_floor):
    """A receiving instance's gate terminals (fingers) sit at different R from the driver when the gate poly is
    long: group them by that R, a new group when it differs by more than the merge threshold (tol x the
    largest receiver R). One group keeps the usual hub name NET:INST; further groups get NET:INST_f2, _f3 ..."""
    idx = {n: 0 for n in drv}
    for n in nodes:
        if n not in idx:
            idx[n] = len(idx) - len(drv) + 1
    N = max(idx.values()) + 1
    G = np.zeros((N, N))
    for r in res:
        a, b = idx.get(r.n1), idx.get(r.n2)
        if a is None or b is None or a == b:
            continue
        g = 1.0 / max(r.value, 1e-6)
        G[a, a] += g; G[b, b] += g; G[a, b] -= g; G[b, a] -= g
    cols = sorted({idx[n] for v in rx.values() for n in v} - {0})
    reach, stack = {0}, [0]
    nz = [np.nonzero(G[i])[0] for i in range(N)]
    while stack:
        i = stack.pop()
        for j in nz[i]:
            if j not in reach:
                reach.add(j); stack.append(j)
    sub = sorted(reach - {0})
    cols = [c for c in cols if c in reach]
    R = {}
    if sub and cols:
        pos = {k: i for i, k in enumerate(sub)}
        E = np.zeros((len(sub), len(cols)))
        for j, c in enumerate(cols):
            E[pos[c], j] = 1.0
        X = _solve(G[np.ix_(sub, sub)], E)
        R = {c: X[pos[c], j] for j, c in enumerate(cols)}
    rv = {n: R.get(idx[n], 0.0) for v in rx.values() for n in v}
    rmax = max(rv.values()) if rv else 0.0
    thr = tol * rmax if r_floor <= 0 else min(tol * rmax, r_floor)
    if thr <= 0:
        return rx, rx_path
    out, outp = {}, {}
    for k, v in rx.items():
        groups = []
        for n in sorted(v, key=lambda n: rv[n]):
            if groups and rv[n] - rv[groups[-1][0]] <= thr:
                groups[-1].append(n)
            else:
                groups.append([n])
        for i, g in enumerate(groups):
            kk = k if i == 0 else f'{k}_f{i + 1}'
            out[kk], outp[kk] = g, rx_path.get(k, False)
    return out, outp


def _solve(G: np.ndarray, E: np.ndarray) -> np.ndarray:
    """G X = E; sparse LU above a few hundred nodes"""
    if G.shape[0] <= 300:
        return np.linalg.solve(G, E)
    from scipy.sparse import csc_matrix
    from scipy.sparse.linalg import splu
    return splu(csc_matrix(G)).solve(E)


def _safe(s: str) -> str:
    return ''.join(ch if ch.isalnum() or ch in '_' else '_' for ch in s)
