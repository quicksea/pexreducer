# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Event discovery, device classification and cut (M1).

discover():  simulate the ideal-wire netlist (R shorted, C dropped) under the event;
             each net -> rise / fall / static(0|1) / glitch, plus settle check.
classify():  group devices into channel-connected components (CCC = one logic stage:
             devices joined through source/drain, supplies excluded). Trace back from the
             responding outputs through toggling gate nets -> PATH stages. Stages not on the
             path whose gates hang on path nets -> LOAD stages. Everything else -> REMOVED.
cut():       keep PATH + LOAD devices and the full RC of their nets; settled gate nets
             driven by removed stages are tied to the matching supply; coupling caps to
             removed or tied nets become ground caps on the kept side (Miller 1: exact
             for settled nets, which are AC ground).
"""
from __future__ import annotations
import copy
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Set, Tuple

from .event import Event
from .ir import Cap, Circuit
from .emit import spice
from .sim import psf
from . import backends as B
from .transform import _UF, _priority


# ------------------------------------------------------------------ discovery
@dataclass
class NetState:
    kind: str          # 'rise' | 'fall' | 'static' | 'glitch'
    pre: float
    post: float
    swing: float
    settled: bool = True

    @property
    def toggles(self) -> bool:
        return self.kind in ('rise', 'fall', 'glitch')


def ideal_wire_with_map(ckt: Circuit) -> Tuple[Circuit, Dict[str, str]]:
    if getattr(ckt, '_ix', None) is not None:            # reduce.engine stream: one pass over the DSPF
        from . import stream
        return stream.ideal_wire(ckt._ix)
    uf = _UF()
    keep = _priority(ckt)
    for r in ckt.res:
        uf.union(r.n1, r.n2, keep)
    f = uf.find
    out = copy.deepcopy(ckt)
    out.res, out.caps = [], []
    for d in out.devices:
        d.terms = {k: f(v) for k, v in d.terms.items()}
    rep = {}
    for name, net in ckt.nets.items():
        reps = {f(n) for n in net.nodes} or {name}
        rep[name] = sorted(reps, key=lambda n: (-keep(n), n))[0]
    return out, rep


def check_init(wf, keys_targets, t, span, tol=0.15) -> List[str]:
    """[(waveform key, target volts)] -> list of failures at time t."""
    tt = wf['time']
    bad = []
    for key, target in keys_targets:
        v = wf.get(key)
        if v is None:
            bad.append(f'{key}: not saved')
            continue
        x = psf.at(tt, v, t)
        if abs(x - target) > tol * span:
            bad.append(f'{key}: {x:.3f} V, wanted {target:.3f} V')
    return bad


def discover(ckt: Circuit, event: Event, workdir, init_nets: Dict[str, int] = None,
             init_report: list = None) -> Dict[str, NetState]:
    workdir = Path(workdir)
    iw, rep = ideal_wire_with_map(ckt)
    nl = spice.write(iw, workdir / 'ideal_wire.sp', title=f'{ckt.name} ideal wire (discovery)')
    init_nodes = [(rep[n], event.level(v)) for n, v in (init_nets or {}).items() if n in rep]
    sim = B.sim()
    sim.deck(nl, event, workdir, save_all=True, init_nodes=init_nodes)
    sim.run(workdir)
    wf = sim.waveforms(workdir)
    t = wf['time']
    span = event.vdd - event.vss
    if init_report is not None and init_nodes:
        ports_ = set(ckt.ports)
        init_report.extend(check_init(wf, [(n if n in ports_ else f'XDUT.{n}', v) for n, v in init_nodes],
                                      event.t_trig - event.tr, span))
    ts0, ts1 = event.t_trig - event.settle_window, event.t_trig - event.tr
    tw1 = event.t_trig + event.window
    ports = set(ckt.ports)
    states = {}
    for net, node in rep.items():
        key = node if node in ports else f'XDUT.{node}'
        v = wf.get(key)
        if v is None:
            continue
        pre_w = psf.window(t, v, ts0, ts1) or [v[0]]
        win = psf.window(t, v, event.t_trig - event.tr, tw1)
        pre, post = sum(pre_w) / len(pre_w), win[-1]
        swing = max(win) - min(win)
        settled = (max(pre_w) - min(pre_w)) < event.th_settle * span
        if swing > event.th_toggle * span:
            if abs(post - pre) > event.th_toggle * span:
                kind = 'rise' if post > pre else 'fall'
            else:
                kind = 'glitch'
        else:
            kind = 'static'
        states[net] = NetState(kind, pre, post, swing, settled)
    return states


# ------------------------------------------------------------------ classification
@dataclass
class Selection:
    path_devices: Set[str] = field(default_factory=set)
    load_devices: Set[str] = field(default_factory=set)
    path_nets: Set[str] = field(default_factory=set)
    outputs: List[str] = field(default_factory=list)
    tie: Dict[str, str] = field(default_factory=dict)        # net -> supply
    warnings: List[str] = field(default_factory=list)
    stages: Dict[int, List[str]] = field(default_factory=dict)
    path_stages: List[int] = field(default_factory=list)


def _net(ckt: Circuit, node: str) -> str:
    return ckt.net_of(node) or node


def classify(ckt: Circuit, event: Event, states: Dict[str, NetState]) -> Selection:
    sup = {s.upper() for s in event.supplies}
    is_sup = lambda n: n.upper() in sup
    # stages (CCC)
    uf = _UF()
    dev_nets = {}
    for d in ckt.devices:
        nets = {k: _net(ckt, v) for k, v in d.terms.items()}
        dev_nets[d.name] = nets
        a, b = nets['d'], nets['s']
        uf.find(d.name)
        for n in (a, b):
            if not is_sup(n):
                uf.union(d.name, 'net:' + n, lambda x: 0)
    stage_of = {d.name: uf.find(d.name) for d in ckt.devices}
    ids = {s: i for i, s in enumerate(sorted(set(stage_of.values())))}
    stages: Dict[int, List[str]] = defaultdict(list)
    for dn, s in stage_of.items():
        stages[ids[s]].append(dn)
    drivers: Dict[str, Set[int]] = defaultdict(set)          # net -> stages driving it (d/s)
    gates: Dict[int, Set[str]] = defaultdict(set)            # stage -> its gate nets
    for dn, nets in dev_nets.items():
        st = ids[stage_of[dn]]
        for k in ('d', 's'):
            if not is_sup(nets[k]):
                drivers[nets[k]].add(st)
        if not is_sup(nets['g']):
            gates[st].add(nets['g'])

    sel = Selection(stages=dict(stages))
    tog = lambda n: n in states and states[n].toggles
    # responding outputs
    skip = {event.trigger_pin.upper()} | {p.upper() for p in event.static} | sup
    cand = event.outputs or [p for p in ckt.ports if p.upper() not in skip]
    sel.outputs = [p for p in cand if tog(p)]
    for n, s in states.items():
        if not s.settled and not tog(n):
            sel.warnings.append(f'net {n} not settled before trigger')
    # backward trace
    path_st: Set[int] = set()
    queue = list(sel.outputs)
    sel.path_nets.update(queue)
    trig_net = ckt.net_of(event.trigger_pin) or event.trigger_pin
    sel.path_nets.add(trig_net)
    while queue:
        net = queue.pop()
        for st in drivers.get(net, ()):
            if st in path_st:
                continue
            path_st.add(st)
            for g in gates[st]:
                if tog(g) and g not in sel.path_nets:
                    sel.path_nets.add(g)
                    queue.append(g)
    sel.path_stages = sorted(path_st)
    sel.path_devices = {dn for st in path_st for dn in stages[st]}
    # path nets also include every toggling net inside path stages
    for st in path_st:
        for dn in stages[st]:
            for k in ('d', 's'):
                n = dev_nets[dn][k]
                if tog(n):
                    sel.path_nets.add(n)
    # load stages: not on path, some gate on a path net
    load_st = {st for st in stages if st not in path_st and gates[st] & sel.path_nets}
    sel.load_devices = {dn for st in load_st for dn in stages[st]}
    # tie settled gate nets of kept devices that no kept stage drives
    kept = sel.path_devices | sel.load_devices
    kept_ds = {dev_nets[dn][k] for dn in kept for k in ('d', 's')}
    hi, lo = event.high_supply(), event.low_supply()
    mid = (event.vdd + event.vss) / 2
    for dn in kept:
        g = dev_nets[dn]['g']
        if is_sup(g) or g in kept_ds or g == event.trigger_pin or g in sel.path_nets:
            continue
        s = states.get(g)
        if s is None:
            continue
        if s.toggles:
            sel.warnings.append(f'gate net {g} toggles but is not on the path; tied to its pre-trigger value')
        # a static PORT is tied to the port itself: the testbench drives it with its static value or its
        # preamble, so the state the preamble builds is reproduced. Internal static nets go to a rail.
        port = next((p for p in ckt.ports if p.upper() == g.upper()), None)
        sel.tie[g] = port if port else (hi if s.pre > mid else lo)
    return sel


# ------------------------------------------------------------------ cut
def keep_nets(ckt: Circuit, sel: Selection, event: Event) -> Set[str]:
    """the nets cut() keeps: every non-tied net on a kept device's terminal, the trigger net, the outputs"""
    kept = sel.path_devices | sel.load_devices
    out: Set[str] = set()
    for d in ckt.devices:
        if d.name not in kept:
            continue
        for node in d.terms.values():
            n = _net(ckt, node)
            if n not in sel.tie and n in ckt.nets:
                out.add(n)
    out.add(ckt.net_of(event.trigger_pin) or event.trigger_pin)
    out.update(sel.outputs)
    return out


def cut(ckt: Circuit, sel: Selection, event: Event) -> Circuit:
    kept = sel.path_devices | sel.load_devices
    out = copy.deepcopy(ckt)
    out.devices = [d for d in out.devices if d.name in kept]
    keep_nets: Set[str] = set()
    for d in out.devices:
        for k, node in list(d.terms.items()):
            n = _net(ckt, node)
            if n in sel.tie:
                d.terms[k] = sel.tie[n]
                d.meta.setdefault('tied', {})[k] = n
            elif n in ckt.nets:
                keep_nets.add(n)
    keep_nets.add(ckt.net_of(event.trigger_pin) or event.trigger_pin)
    keep_nets.update(o for o in sel.outputs)
    inn = lambda node: _net(ckt, node) in keep_nets
    out.res = [r for r in ckt.res if inn(r.n1) and inn(r.n2)]
    caps = []
    for c in ckt.caps:
        a = inn(c.n1)
        if not c.coupling:
            if a:
                caps.append(c)
            continue
        b = inn(c.n2)
        if a and b:
            caps.append(c)
        elif a or b:
            node = c.n1 if a else c.n2
            caps.append(Cap(c.name, node, ckt.ground, c.value, c.layers, c.xy, False))
    out.caps = caps
    out.nets = {k: v for k, v in ckt.nets.items() if k in keep_nets}
    out.nodes = {k: v for k, v in ckt.nodes.items() if v.net in keep_nets}
    out.header = ckt.header + [f'cut for event {event.name}: {len(sel.path_devices)} path + '
                               f'{len(sel.load_devices)} load devices; outputs {" ".join(sel.outputs)}']
    return out
