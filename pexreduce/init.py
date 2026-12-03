# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""State initialization (nodeset / ic) resolved against a circuit.

Spec (config `init:`):
  mode: nodeset | ic            nodeset guides the DC solve (bistables settle there, nothing forced);
                                ic forces the initial value (for benches that skip DC)
  nets: {NET_OR_PATTERN: 0|1}   explicit storage nets (fnmatch patterns on DSPF net names)
  bistable: {auto: true, side_of: "BL*", data: 1}
                                auto-detect cross-coupled inverter pairs (e.g. 6T cells); the side whose
                                channel connects to a net matching side_of gets `data`, the partner gets
                                the complement

resolve(ckt, spec) -> {net: logic}. Node choice per netlist is done by the caller:
  full DSPF   -> a device-terminal node of the net (exists verbatim in the DSPF)
  ideal wire  -> the net's representative node
  reduced     -> the node map returned by emit.readable.write
"""
from __future__ import annotations
import fnmatch
from collections import defaultdict
from typing import Dict, List, Tuple

from .ir import Circuit


def bistable_pairs(ckt: Circuit, supplies) -> List[Tuple[str, str]]:
    """Cross-coupled inverter pairs (net_a, net_b): an NMOS+PMOS pair with gate a and drain b, and vice versa."""
    sup = {s.upper() for s in supplies}
    net = lambda n: ckt.net_of(n) or n
    inv = defaultdict(lambda: [False, False])            # (gate net, out net) -> [has nmos, has pmos]
    for d in ckt.devices:
        g = net(d.terms['g'])
        kind = 1 if 'p' in d.model.lower()[:4] else 0
        for a, b in (('d', 's'), ('s', 'd')):
            out_, src = net(d.terms[a]), net(d.terms[b])
            if src.upper() in sup and out_.upper() not in sup and g.upper() not in sup and out_ != g:
                inv[(g, out_)][kind] = True
    full = {k for k, v in inv.items() if v[0] and v[1]}
    pairs = set()
    for a, b in full:
        if (b, a) in full:
            pairs.add(tuple(sorted((a, b))))
    return sorted(pairs)


def resolve(ckt: Circuit, spec: Dict, supplies) -> Tuple[Dict[str, int], List[str]]:
    """-> ({net: logic}, warnings)"""
    out: Dict[str, int] = {}
    warn: List[str] = []
    for pat, val in (spec.get('nets') or {}).items():
        hits = [n for n in ckt.nets if fnmatch.fnmatchcase(n.upper(), str(pat).upper())]
        if not hits:
            warn.append(f'init: no net matches {pat!r}')
        for n in hits:
            out[n] = int(val)
    bs = spec.get('bistable') or {}
    if bs.get('auto'):
        pairs = bistable_pairs(ckt, supplies)
        side = str(bs.get('side_of', '')).upper()
        data = int(bs.get('data', 1))
        net = lambda n: ckt.net_of(n) or n
        touches = defaultdict(set)                       # net -> nets reached through one channel
        for d in ckt.devices:
            a, b = net(d.terms['d']), net(d.terms['s'])
            touches[a].add(b); touches[b].add(a)
        n_ok = 0
        for a, b in pairs:
            ta = any(fnmatch.fnmatchcase(x.upper(), side) for x in touches[a]) if side else False
            tb = any(fnmatch.fnmatchcase(x.upper(), side) for x in touches[b]) if side else False
            if ta == tb:
                warn.append(f'init: bistable pair {a}/{b}: side_of {side!r} does not pick one side; skipped')
                continue
            q, qb = (a, b) if ta else (b, a)
            out.setdefault(q, data)
            out.setdefault(qb, 1 - data)
            n_ok += 1
        warn.append(f'init: {len(pairs)} bistable pairs found, {n_ok} initialized')
    return out, warn


def dspf_node(ckt: Circuit, net: str) -> str:
    """A node of `net` that exists verbatim in the DSPF (prefer a device terminal)."""
    nodes = ckt.nets[net].nodes if net in ckt.nets else []
    for n in nodes:
        nd = ckt.nodes.get(n)
        if nd is not None and nd.kind == 'devterm':
            return n
    return nodes[0] if nodes else net
