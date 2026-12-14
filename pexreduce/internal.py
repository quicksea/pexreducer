# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Internal event (mode: internal): a trigger and targets on nets INSIDE a block, found in the user's own simulation.

  source:  {config: <a mode: block yaml>, level: dspf | reduced, tol: 0.3}   # whose testbench makes the event
  trigger: {net: CD, edge: rise, nth: 1, window: [1n, 2n]}                    # or t: 1.2n (the edge nearest to it)
  targets: [N0P]                                                              # nets that respond
  window:  1n                                                                 # observed after the trigger
  boundary_stages: 0                                                          # 1: the trigger's driver stage too

Steps (no LLM, no guessing):
  1. source: the block testbench is run on the source level with one node per net saved (out/source/sim; cached).
  2. the trigger edge: crossings of mid-supply on the trigger net (edge, nth, in window / nearest t).
  3. the path: stages reached forward from the trigger AND backward from the targets through nets that toggle in
     [trigger, trigger + window]; load stages = stages with a gate on a path net (their input load).
  4. the cut: path + load devices with their full RC; every gate net of a kept device that no kept device drives is a
     boundary: its driver pin becomes a port, driven by a PWL replay of the source waveform at that pin. Targets
     become ports too (measured on every level). Coupling to removed nets goes to ground. Kept nets start from the
     source's values at t=0 (nodeset).
  5. the cut is run as a block (block.py): DSPF of the cut (reference), polygon, reduced tol; .measure lines =
     trigger -> target delay, target slew (glitch: its peak). The same measures on the source waveform give the
     cut error (cut DSPF vs your simulation), apart from the reduction error (each level vs the cut DSPF).
"""
from __future__ import annotations
import copy
import difflib
import json
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from . import backends as B
from . import config as C
from .ir import Cap, Circuit, Net, Node, spice_value
from .path import NetState
from .reduce import netblock
from .transform import _UF

_SPICE_KEEP = re.compile(r'^\s*\.(include|inc|lib|temp|option|options|param|global|hdl)\b', re.I)


# ------------------------------------------------------------------ names
def resolve_net(ckt: Circuit, name: str) -> str:
    """a net name as the user wrote it -> the DSPF net (case, CDL-style '.', instance pin XN0P.A -> its net)"""
    if name in ckt.nets:
        return name
    up = {k.upper(): k for k in ckt.nets}
    for v in (name, name.replace('.', '/'), name.replace(':', '/')):
        if v.upper() in up:
            return up[v.upper()]
    n = ckt.net_of(name)
    if n:
        return n
    sug = difflib.get_close_matches(name.upper(), list(up), n=5, cutoff=0.6)
    raise ValueError(f'net {name} is not in the DSPF' + (f' (did you mean {", ".join(up[s] for s in sug)}?)' if sug else
                                                         ' (Name lookup tab: search it)'))


def _safe(s: str) -> str:
    return re.sub(r'[^A-Za-z0-9_]', '_', s)


def pin_node(ckt: Circuit, net: str, among=None) -> Optional[Tuple[str, str, str]]:
    """the net's driver pin: (device, term, node) of the first device (by name) with a drain / source on it"""
    best = None
    for d in ckt.devices:
        if among is not None and d.name not in among:
            continue
        for t in ('d', 's'):
            nd = d.terms.get(t)
            if nd is not None and (ckt.net_of(nd) or nd) == net:
                if best is None or (d.name, t) < best[:2]:
                    best = (d.name, t, nd)
    return best


# ------------------------------------------------------------------ waveforms
def _tran_file(d: Path) -> Optional[Path]:
    """the transient result written by the last simulation in d (sim/spectre.tran_file)"""
    from .sim import spectre
    return spectre.tran_file(d)


def driver_pins(ckt: Circuit, sup: Set[str]) -> Dict[str, Tuple[str, str, str]]:
    """{net: (device, term, node)}: the drain / source pin of the first device (by name) on each non-supply net, in one
    pass over the devices (pin_node per net scans every device: quadratic on a large DSPF)"""
    best: Dict[str, Tuple[str, str, str]] = {}
    for d in ckt.devices:
        for t in ('d', 's'):
            nd = d.terms.get(t)
            if nd is None:
                continue
            n = ckt.net_of(nd) or nd
            if n.upper() in sup:
                continue
            b = best.get(n)
            if b is None or (d.name, t) < b[:2]:
                best[n] = (d.name, t, nd)
    return best


def port_map(ckt: Circuit) -> Dict[str, str]:
    """net (upper) -> the block port of that name, when the port is a node of the DSPF"""
    return {p.upper(): p for p in ckt.ports if p in ckt.nodes or (ckt.net_of(p) or '') == p}


def crossings(t: List[float], v: List[float], th: float, rising: Optional[bool]) -> List[float]:
    out = []
    for i in range(1, len(t)):
        a, b = v[i - 1] - th, v[i] - th
        up = a < 0 <= b
        dn = a >= 0 > b
        if (up and rising is not False) or (dn and rising is not True):
            f = a / (a - b) if a != b else 0.0
            out.append(t[i - 1] + f * (t[i] - t[i - 1]))
    return out


def pick_edge(t, v, th, spec: dict) -> float:
    rising = spec.get('edge', 'rise') == 'rise'
    xs = crossings(t, v, th, rising)
    w = spec.get('window')
    if w:
        a, b = spice_value(str(w[0])), spice_value(str(w[1]))
        xs = [x for x in xs if a <= x <= b]
    if not xs:
        up, dn = crossings(t, v, th, True), crossings(t, v, th, False)
        al = sorted([(x, 'rise') for x in up] + [(x, 'fall') for x in dn])
        raise ValueError(f"trigger {spec['net']}: no {spec.get('edge', 'rise')} edge" +
                         (f' in window {w}' if w else '') + ' in the source simulation; its edges: ' +
                         (', '.join(f'{e} {x * 1e9:.4g}n' for x, e in al[:10]) or 'none (it does not cross mid-supply)'))
    if spec.get('t') is not None:
        tq = spice_value(str(spec['t']))
        return min(xs, key=lambda x: abs(x - tq))
    n = int(spec.get('nth', 1))
    if n > len(xs):
        raise ValueError(f"trigger {spec['net']}: edge {n} asked, the source has {len(xs)} {spec.get('edge', 'rise')} "
                         f'edge(s)' + (f' in window {w}' if w else '') + f" at {', '.join(f'{x * 1e9:.4g}n' for x in xs[:8])}")
    return xs[n - 1]


def guard(t, v, mid, t_trig, margin=50e-12) -> float:
    """the measure start (td) for one signal: margin before the trigger, but after its previous crossing of `mid`
    (so the measure cannot pick an earlier edge); never below 0"""
    prev = [x for x in crossings(t, v, mid, None) if x < t_trig - 1e-13]
    ta = t_trig - margin
    return max(0.0, max(ta, (prev[-1] + t_trig) / 2) if prev else ta)


def _first(xs, a, b=None):
    return next((x for x in xs if x >= a and (b is None or x <= b)), None)


def slew_start(t, v, kind, x50, lo, hi) -> float:
    """the td of a slew measure: before the transition's own 10 % (90 %) crossing, after that level's previous one"""
    r = kind == 'rise'
    lv = lo + (0.1 if r else 0.9) * (hi - lo)
    a = [x for x in crossings(t, v, lv, r) if x <= x50]
    return guard(t, v, lv, a[-1]) if a else max(0.0, x50 - 50e-12)


def measure(t, v, tt, vt, kind, t_trig, t_end, lo, hi, rising_trig, ta=None, tb=None, up=None, ts=None
            ) -> Dict[str, Optional[float]]:
    """the measures the cut's testbench writes, on waveforms (the source's), with the same windows: every crossing
    in [td, t_end] (the cut is simulated to t_end); slew on the same transition (td = ts); glitch: max if `up`"""
    span, mid = hi - lo, (lo + hi) / 2
    ta = t_trig - 1e-12 if ta is None else ta          # trigger's measure start
    tb = ta if tb is None else tb                       # target's
    out: Dict[str, Optional[float]] = {}
    if kind in ('rise', 'fall'):
        r = kind == 'rise'
        x0 = _first(crossings(t, v, mid, rising_trig), ta, t_end)
        x1 = _first(crossings(tt, vt, mid, r), tb, t_end)
        out['d'] = x1 - x0 if x0 is not None and x1 is not None else None
        ts = (min(tb, slew_start(tt, vt, kind, x1, lo, hi)) if x1 is not None else tb) if ts is None else ts
        a = _first(crossings(tt, vt, lo + (0.1 if r else 0.9) * span, r), ts, t_end)
        b = _first(crossings(tt, vt, lo + (0.9 if r else 0.1) * span, r), a, t_end) if a is not None else None
        out['s'] = b - a if a is not None and b is not None else None
    else:
        w = [x for tq, x in zip(tt, vt) if tb <= tq <= t_end]
        if up is None:
            up = vt[max(0, next((i for i, tq in enumerate(tt) if tq >= tb), 0) - 1)] < mid
        out['pk'] = (max(w) if up else min(w)) if w else None
    return out


def first_edge(t, v, lo: float, hi: float, t0: float, t_end: float) -> Optional[Tuple[str, float, Optional[float]]]:
    """a target's first full edge in [t0, t_end]: it crosses mid-supply and goes on to 90 % (rise) / 10 % (fall).
    -> (kind, its 50 % time, the time it crosses mid-supply back inside the window, or None); None when it makes no
    full edge (a glitch). A pulse (WL0 up while CLK is high, down again in the window) is its first edge, not a glitch."""
    mid = (lo + hi) / 2
    xs = sorted([(x, True) for x in crossings(t, v, mid, True)] + [(x, False) for x in crossings(t, v, mid, False)])
    xs = [(x, r) for x, r in xs if t0 <= x <= t_end]
    k0 = max(0, next((i for i, tq in enumerate(t) if tq >= t0), len(t)) - 1)
    away = v[k0] < mid                                   # the edge leaves the level the target starts from
    for i, (x1, r) in enumerate(xs):                     # the first crossing that goes on to 90 % (10 %) before it
        if r != away:
            continue
        back = next((x for x, rr in xs[i + 1:] if rr != r), None)        # crosses mid-supply back: a glitch past
        far = _first(crossings(t, v, lo + (0.9 if r else 0.1) * (hi - lo), r), x1, back if back is not None else t_end)
        if far is not None:                                              # 50 % that turns before 90 % is skipped
            return ('rise' if r else 'fall'), x1, back
    return None


def edge_window(t, v, kind: str, lo: float, hi: float, t0: float, t_end: float):
    """one waveform's own measure window for a target edge: -> (t_from, x50, ts) where t_from is past any glitch
    before the edge (0.0: none), x50 the edge's 50 % time, ts the slew start (None: the edge has no 10 % / 90 %
    crossing of its own after the glitch, so its slew is not measured). Each waveform (source, cut levels, full
    DSPF, CDL) is judged on its own: a glitch at a different time on another netlist is skipped there."""
    mid = (lo + hi) / 2
    r = kind == 'rise'
    fe = first_edge(t, v, lo, hi, t0, t_end)
    back = None                                          # the skipped glitch's return across mid-supply
    if fe is None or fe[0] != kind:                      # no full edge: one that is still going at the window end
        xo = [x for x in crossings(t, v, mid, not r) if t0 <= x <= t_end]     # counts (it reaches 50 %); one that
        x50 = next((x for x in crossings(t, v, mid, r) if t0 <= x <= t_end    # turns back is a glitch, no edge
                    and not any(y > x for y in xo)), None)
        t_from = 0.0
        skipped = [x for x in crossings(t, v, mid, None) if x50 is not None and t0 <= x < x50]
        if skipped:                                      # a glitch before that edge: skipped as for a full edge
            back = skipped[-1]
            t_from = (back + x50) / 2
    else:
        x50 = fe[1]
        skipped = [x for x in crossings(t, v, mid, None) if t0 <= x < x50]
        back = skipped[-1] if skipped else None
        t_from = (back + x50) / 2 if skipped else 0.0
    if x50 is None:
        return t_from, None, None
    lv = lo + (0.1 if r else 0.9) * (hi - lo)
    own = [x for x in crossings(t, v, lv, r) if max(t0, back) <= x <= x50] if back is not None else \
        [x for x in crossings(t, v, lv, r) if x <= x50]
    if back is not None and not own:                    # past a glitch the edge starts above 10 % (below 90 %)
        return t_from, x50, None
    ts = guard(t, v, lv, own[-1]) if own else max(0.0, x50 - 50e-12)
    return t_from, x50, (max(ts, back) if back is not None else ts)   # slew: from the glitch's return, not t_from


def _upto(t, v, t_end) -> Tuple[List[float], List[float]]:
    """the samples up to t_end, with the value at t_end interpolated (a ramp across t_end keeps its slope)"""
    import bisect
    k = bisect.bisect_right(t, t_end)
    tt, vv = list(t[:k]), list(v[:k])
    if k < len(t) and (not tt or tt[-1] < t_end):
        t0, t1, v0, v1 = t[k - 1] if k else t[0], t[k], v[k - 1] if k else v[0], v[k]
        f = (t_end - t0) / (t1 - t0) if t1 > t0 else 0.0
        tt.append(t_end)
        vv.append(v0 + f * (v1 - v0))
    return tt, vv


def edge_sampling(t, v, lo: float, hi: float, t0: float, t1: float) -> Optional[Tuple[float, int, float]]:
    """the source's sampling of the fastest 10-90 % edge of v in [t0, t1]: (edge time, points on it, largest step
    on it), or None (no full edge). The cut replays and the measures interpolate between these points."""
    a, b = lo + 0.1 * (hi - lo), lo + 0.9 * (hi - lo)
    best = None
    i, n = 1, len(t)
    while i < n:
        if t[i] < t0:
            i += 1
            continue
        if t[i - 1] > t1:
            break
        if (v[i - 1] <= a < v[i]) or (v[i - 1] >= b > v[i]):      # an edge starts: follow it to the other level
            up = v[i] > v[i - 1]
            j = i
            while j < n and (v[j] < b if up else v[j] > a):
                j += 1
            if j < n:
                steps = [t[k] - t[k - 1] for k in range(i, j + 1)]
                e = (t[j - 1] + t[j]) / 2 - (t[i - 1] + t[i]) / 2
                if best is None or e < best[0]:
                    best = (e, j - i + 1, max(steps))
            i = j
        i += 1
    return best


def pwl_lines(name: str, node: str, t, v, t_end, tol) -> List[str]:
    """a PWL source replaying v(t) up to t_end: interpolated at t_end, then decimated (error <= tol), 12 digits"""
    tt, vv = _upto(t, v, t_end)
    pts = _decimate(tt, vv, tol) or [(0.0, v[0])]
    body, last = [], None
    for a, b in pts:
        ta_ = f'{a:.12g}'
        if ta_ == last:
            continue
        last = ta_
        body.append(f'{ta_} {b:.9g}')
    out = [f'V_{_safe(name)} {node} 0 PWL(' + body[0]]
    out += ['+ ' + ' '.join(body[i:i + 6]) for i in range(1, len(body), 6)]
    return out + ['+ )']


def tran_line(scfg: dict, tb_text: str, t_end: float) -> List[str]:
    """the cut's transient: the source testbench's settings (step, max step; an event source: maxstep + errpreset),
    stopped at t_end, so the source and the cut are simulated alike"""
    tr = scfg.get('_tran')
    if tr:
        return ['simulator lang=spectre',
                f"tran tran stop={t_end:.12g} maxstep={tr['maxstep']}" +
                (f" errpreset={tr['errpreset']}" if tr.get('errpreset') else ''), 'simulator lang=spice']
    m = re.search(r'(?im)^\s*\.tran\s+(.*)$', tb_text)
    tok = [x for x in (m.group(1).split() if m else []) if '=' not in x and x.upper() not in ('UIC', 'START')]
    step = tok[0] if tok else '1p'
    extra = [x for x in (m.group(1).split() if m else []) if '=' in x]
    return [f'.tran {step} {t_end:.12g}' + (f' 0 {tok[3]}' if len(tok) >= 4 else '') +
            (' ' + ' '.join(extra) if extra else '')]


def _decimate(t, v, tol) -> List[Tuple[float, float]]:
    """the PWL points: drop a sample while the line from the last kept point stays within tol"""
    if not t:
        return []
    pts = [(t[0], v[0])]
    i0 = 0
    for i in range(2, len(t)):
        t0, v0 = t[i0], v[i0]
        ok = True
        for j in range(i0 + 1, i):
            f = (t[j] - t0) / (t[i] - t0) if t[i] > t0 else 0
            if abs(v0 + f * (v[i] - v0) - v[j]) > tol:
                ok = False
                break
        if not ok or i - i0 > 400:
            i0 = i - 1
            pts.append((t[i0], v[i0]))
    pts.append((t[-1], v[-1]))
    out = []
    for p in pts:                                         # strictly increasing time
        if not out or p[0] > out[-1][0]:
            out.append(p)
    return out


# ------------------------------------------------------------------ selection
def stages(ckt: Circuit, sup: Set[str]):
    """channel-connected stages: device -> stage id; drivers: net -> stages; gates: stage -> gate nets; outs"""
    is_sup = lambda n: n.upper() in sup
    uf = _UF()
    nets_of = {}
    for d in ckt.devices:
        nets = {k: ckt.net_of(v) or v for k, v in d.terms.items()}
        nets_of[d.name] = nets
        uf.find(d.name)
        for k in ('d', 's'):
            if not is_sup(nets[k]):
                uf.union(d.name, 'net:' + nets[k], lambda x: 0)
    sid = {}
    st_of = {}
    for d in ckt.devices:
        st_of[d.name] = sid.setdefault(uf.find(d.name), len(sid))
    members: Dict[int, List[str]] = defaultdict(list)
    drivers: Dict[str, Set[int]] = defaultdict(set)
    gates: Dict[int, Set[str]] = defaultdict(set)
    outs: Dict[int, Set[str]] = defaultdict(set)
    for dn, nets in nets_of.items():
        s = st_of[dn]
        members[s].append(dn)
        for k in ('d', 's'):
            if not is_sup(nets[k]):
                drivers[nets[k]].add(s)
                outs[s].add(nets[k])
        if not is_sup(nets['g']):
            gates[s].add(nets['g'])
    return members, drivers, gates, outs, nets_of


def select(ckt, sup, states, trig, targets, nback=0):
    members, drivers, gates, outs, nets_of = stages(ckt, sup)
    tog = lambda n: n in states and states[n].toggles
    fwd_nets, fwd = {trig}, set()
    queue = [trig]
    recv = defaultdict(set)
    for s, gs in gates.items():
        for g in gs:
            recv[g].add(s)
    while queue:                                         # forward from the trigger through toggling nets
        n = queue.pop()
        for s in recv.get(n, ()):
            if s in fwd:
                continue
            fwd.add(s)
            for o in outs[s]:
                if tog(o) and o not in fwd_nets:
                    fwd_nets.add(o)
                    queue.append(o)
    bwd, seen = set(), set(targets)
    queue = list(targets)
    while queue:                                         # backward from the targets, stopping at the trigger
        n = queue.pop()
        for s in drivers.get(n, ()):
            if s in bwd:
                continue
            bwd.add(s)
            for g in gates[s]:
                if g != trig and tog(g) and g not in seen:
                    seen.add(g)
                    queue.append(g)
    path = fwd & bwd
    up: Set[int] = set()
    front = {trig}
    for _ in range(int(nback)):                          # boundary_stages: the trigger's driver stages too
        new = {s for n in front for s in drivers.get(n, ()) if s not in path and s not in up}
        up |= new
        front = {g for s in new for g in gates[s]}
    path |= up
    path_nets = {trig, *targets}
    for s in path:
        path_nets |= {o for o in outs[s] if tog(o)}
    load = {s for s in gates if s not in path and gates[s] & path_nets}
    return dict(members=members, path=sorted(path), load=sorted(load), path_nets=path_nets, nets_of=nets_of,
                gates=gates, outs=outs, up=sorted(up), reach=sorted(fwd_nets - {trig}))


def cut(ckt: Circuit, sel: dict, sup: Set[str], trig: str, targets: List[str], name: str, nback: int,
        dp: Optional[Dict[str, Tuple[str, str, str]]] = None, ground: Optional[str] = None,
        aggr=None, min_cc: float = 0.0, agg: Optional[dict] = None):
    """the cut circuit; -> (circuit, boundary {net: port}, target ports {net: port}, notes).
    dp: driver_pins(ckt, sup), the node every signal is saved / replayed / probed at (the same in the source run)"""
    kept = {d for s in sel['path'] + sel['load'] for d in sel['members'][s]}
    nets_of = sel['nets_of']
    is_sup = lambda n: n.upper() in sup
    dp = dp if dp is not None else driver_pins(ckt, sup)
    driven = {nets_of[d][k] for d in kept for k in ('d', 's')}
    gate_nets = {nets_of[d]['g'] for d in kept}
    bulk = {nets_of[d]['b'] for d in kept if nets_of[d].get('b')}        # a switched well / back bias: replayed too
    boundary = sorted(n for n in (gate_nets | bulk) - driven if not is_sup(n))
    if trig in driven and not nback:
        raise ValueError(f'trigger {trig} is driven by a kept stage (a loop through the trigger?)')
    keep_nets = {nets_of[d][k] for d in kept for k in ('d', 's', 'g', 'b')}
    keep_nets |= set(targets)
    if hasattr(ckt, 'focus'):                            # stream: the cut's nets only, read from the DSPF now
        ckt.focus(sorted(keep_nets))
    gnd = ground or ckt.ground
    notes = []
    # aggressors (aggr given: aggressors.replay): a removed net coupled to the cut by >= min_cc in total and that
    # switches (aggr(net)) keeps its coupling, to a port of its own replayed from the source; the rest goes to ground
    inn0 = lambda node: (ckt.net_of(node) or node) in keep_nets
    cc_to: Dict[str, float] = defaultdict(float)
    for c in ckt.caps:
        if c.coupling and inn0(c.n1) != inn0(c.n2):
            m = ckt.net_of(c.n2 if inn0(c.n1) else c.n1) or (c.n2 if inn0(c.n1) else c.n1)
            if not is_sup(m):
                cc_to[m] += c.value
    aport: Dict[str, str] = {}
    ports_up = port_map(ckt)
    ren: Dict[str, str] = {}
    bport: Dict[str, str] = {}
    used_up: Dict[str, Set[str]] = defaultdict(set)      # SPICE names are case-insensitive
    for x in ckt.nodes:
        used_up[x.upper()].add(x)
    taken: Set[str] = {p.upper() for p in ckt.ports if is_sup(p)}

    def new_port(node, prefer):
        """a port name for `node` that is no other node of the cut (a clash would short the two)"""
        p = _safe(prefer)
        while p.upper() in taken or (used_up.get(p.upper(), set()) - {node}):
            p += '_p'
        taken.add(p.upper())
        return p
    for n in boundary:
        if n.upper() in ports_up:
            p = ports_up[n.upper()]                      # a block input port: driven at the port
            taken.add(p.upper())
            bport[n] = p
            continue
        pn = dp.get(n)
        if pn is None:
            notes.append(f'boundary net {n}: no driver pin in the DSPF (floating gate net?): left floating')
            continue
        bport[n] = new_port(pn[2], n)
        ren[pn[2]] = bport[n]
    tport: Dict[str, str] = {}
    probes = list(targets) + ([trig] if trig not in bport and trig not in targets else [])   # boundary_stages >= 1
    for n in probes:
        if n in bport:
            raise ValueError(f'target {n} is not driven inside the cut (it is a boundary input)')
        if n.upper() in ports_up:                         # a block port: probed at the port (the source too)
            tport[n] = ports_up[n.upper()]
            taken.add(tport[n].upper())
            notes.append(f'target {n} is a block port: the testbench load on it is not in the cut (cut error)')
            continue
        pn = dp.get(n)
        if pn is None or pn[0] not in kept:
            raise ValueError(f'target {n}: its driver pin ({pn[0] + "." + pn[1] if pn else "none"}) is not in the cut, '
                             'so the cut cannot be probed where the source was')
        tport[n] = new_port(pn[2], n)
        ren[pn[2]] = tport[n]
    for n in sorted(keep_nets):                          # block ports driven inside: ports of the cut (their load)
        if n.upper() in ports_up and n not in bport and n not in tport and not is_sup(n) and n in driven:
            tport[n] = ports_up[n.upper()]
            taken.add(tport[n].upper())
            probes.append(n)
    if aggr is not None:
        for m in sorted(cc_to):
            if cc_to[m] >= min_cc and aggr(m):
                aport[m] = new_port('', 'AGG_' + m)
    if agg is not None:                                  # what was replayed / left to ground (the residual)
        agg.update(ports=dict(aport), replayed=sum(cc_to[m] for m in aport),
                   grounded=sum(v for m, v in cc_to.items() if m not in aport),
                   grounded_nets=len([m for m in cc_to if m not in aport]))
    rn = lambda x: ren.get(x, x)
    out = Circuit(name=name, ports=[], ground=gnd, header=list(ckt.header), lines=dict(ckt.lines))
    out.devices = []
    for d in ckt.devices:
        if d.name in kept:
            dd = copy.deepcopy(d)
            dd.terms = {k: rn(v) for k, v in dd.terms.items()}
            out.devices.append(dd)
    inn = lambda node: (ckt.net_of(node) or node) in keep_nets
    for k, nd in ckt.nodes.items():
        if nd.net in keep_nets:
            if k in ren:
                out.nodes[ren[k]] = Node(ren[k], nd.net, 'port', nd.xy)
            else:
                out.nodes[k] = nd
    for k, nt in ckt.nets.items():
        if k in keep_nets:
            out.nets[k] = copy.copy(nt)
            out.nets[k].nodes = [rn(x) for x in nt.nodes]
    out.res = []
    for r in ckt.res:
        if inn(r.n1) and inn(r.n2):
            if r.n1 in ren or r.n2 in ren:
                r = copy.copy(r)
                r.n1, r.n2 = rn(r.n1), rn(r.n2)
            out.res.append(r)
    for c in ckt.caps:
        a = inn(c.n1)
        if not c.coupling:
            if a:
                out.caps.append(c if c.n1 not in ren else Cap(c.name, rn(c.n1), c.n2, c.value, c.layers, c.xy, False))
            continue
        b = inn(c.n2)
        if a and b:
            out.caps.append(c if (c.n1 not in ren and c.n2 not in ren) else
                            Cap(c.name, rn(c.n1), rn(c.n2), c.value, c.layers, c.xy, True))
        elif a or b:
            m = ckt.net_of(c.n2 if a else c.n1) or (c.n2 if a else c.n1)
            if m in aport:                               # a replayed aggressor: the coupling stays, to its port
                out.caps.append(Cap(c.name, rn(c.n1 if a else c.n2), aport[m], c.value, c.layers, c.xy, True))
            else:
                out.caps.append(Cap(c.name, rn(c.n1 if a else c.n2), gnd, c.value, c.layers, c.xy, False))
    sup_ports = [p for p in ckt.ports if is_sup(p)]
    out.ports = sup_ports + [bport[n] for n in boundary if n in bport] + [tport[n] for n in probes] + \
        [aport[m] for m in sorted(aport)]
    for m, ap in aport.items():                          # a node and a net of its own (no devices, no R)
        out.nodes[ap] = Node(ap, ap, 'port', None)
        out.nets[ap] = Net(ap, 0.0, [ap])
    seen = set()
    out.ports = [p for p in out.ports if not (p in seen or seen.add(p))]
    for p in sup_ports:
        if p not in out.nodes and p in ckt.nodes:
            out.nodes[p] = ckt.nodes[p]
    out.header = ckt.header + [f'internal event cut of {ckt.name}: trigger {trig}, targets {" ".join(targets)}; '
                               f'{len(kept)} devices, {len(bport)} boundary nets replayed']
    return out, bport, tport, notes


def _cdl_lines(text: str) -> List[str]:
    out, cur = [], None
    for ln in text.splitlines():
        if ln.lstrip().startswith('+') and cur is not None:     # indented continuations too
            cur += ' ' + ln.lstrip()[1:].strip()
            continue
        if cur is not None:
            out.append(cur)
        cur = ln
    if cur is not None:
        out.append(cur)
    return out


def cut_cdl(cdl_path, top: str, kept_devices, out_file: Path, name: str) -> Optional[Tuple[Path, str]]:
    """the pre-layout view of the cut: the source CDL with its top subckt reduced to the top-level instances that
    hold a kept transistor (whole cells), ports = the source ports they use + the nets they share with removed
    instances. For the drawing (the simulated cdl level is the cut's own transistors, ideal wires)."""
    lines = _cdl_lines(Path(cdl_path).read_text(errors='replace'))
    i0 = next((i for i, ln in enumerate(lines) if ln.split()[:2] and ln.split()[0].lower() == '.subckt'
               and len(ln.split()) > 1 and ln.split()[1].upper() == top.upper()), None)
    if i0 is None:
        return None
    i1 = next((i for i in range(i0 + 1, len(lines)) if lines[i].split()[:1] and lines[i].split()[0].lower() in
               ('.ends', '.ends.')), len(lines) - 1)
    ports = [x for x in lines[i0].split()[2:] if '=' not in x]
    want = {_inst_top(d) for d in kept_devices}
    kept, gone = [], []
    from .adapters.cdl import x_inst
    nets_of = lambda w: (x_inst(w[1:])[0] if w[0][:1].upper() == 'X' else w[1:5])
    for ln in lines[i0 + 1:i1]:
        w = ln.split()
        if not w or w[0][:1] in '*$.':
            continue
        (kept if w[0].upper() in want else gone).append((ln, {n.upper(): n for n in nets_of(w)}))
    if not kept:
        return None
    kn = {}
    for _, ns in kept:
        kn.update(ns)
    gn = {k for _, ns in gone for k in ns}
    pu = {p.upper() for p in ports}
    new_ports = [p for p in ports if p.upper() in kn] + sorted(kn[k] for k in kn if k in gn and k not in pu)
    body = lines[:i0] + lines[i1 + 1:]
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text('\n'.join(body + ['', f'* cut of {top}: {len(kept)} of {len(kept) + len(gone)} instances',
                                         f'.SUBCKT {name} ' + ' '.join(new_ports)] + [ln for ln, _ in kept] +
                                  [f'.ENDS {name}', '']))
    return out_file, name


def _inst_top(dev: str) -> str:
    """DSPF device MXFV/MM0 -> its top-level instance XFV (hierarchical MXPE0/XFA0/MM1 -> XPE0)"""
    n = dev[1:] if dev[:1] in 'Mm' else dev
    return n.split('/')[0].upper() if '/' in n else ('M' + n).upper()


# ------------------------------------------------------------------ reuse of the block run (full DSPF / CDL)
_SAVE = re.compile(r'(?i)^\s*(\.save\b|save\s|saveopts\b)')


_LANG = re.compile(r'(?i)^\s*simulator\s+lang\s*=')


def _deck_body(text: str) -> List[str]:
    """a deck without comments, save lines and the language switches around them: what decides the waveforms"""
    return [ln.rstrip() for ln in text.splitlines()
            if ln.strip() and not ln.lstrip().startswith(('*', '//')) and not _SAVE.match(ln) and not _LANG.match(ln)]


def _tran_stop(text: str) -> Optional[float]:
    """the stop time of the deck's transient (SPICE .tran step stop / Spectre tran stop=)"""
    m = re.search(r'(?im)^\s*\.tran\s+\S+\s+([^\s]+)', text)
    if m is None:
        m = re.search(r'(?im)^\s*\w+\s+tran\b[^\n]*?\bstop\s*=\s*([^\s]+)', text)
    try:
        return spice_value(m.group(1)) if m else None
    except (ValueError, TypeError):
        return None


def _includes_deep(SIM, text: str) -> List[Path]:
    """the files a deck includes, nested (a CDL drop-in wrapper, a .lib corner file; a large DSPF is not opened)"""
    if hasattr(SIM, 'include_tree'):
        return SIM.include_tree(text, Path('.'))
    return [Path(i) for i in SIM.includes(text) if Path(i).exists()]


def block_sim(SIM, bdir: Path, deck: Path, need: Set[str], what: str, log):
    """a simulation of the block run (bdir) instead of running `deck`: the same deck (save lines aside), newer than
    every file it includes, and every node in `need` saved. -> (raw file, waveforms) or None (log says why)"""
    from .sim import psf
    bd = bdir / deck.name
    raw = [f for f in [_tran_file(bdir)] if f is not None]
    if not bd.exists() or not raw:
        return None
    decks = sorted((f for f in bdir.iterdir() if f.is_file() and f.suffix.lower() in ('.sp', '.scs', '.cir', '.spi')),
                   key=lambda f: f.stat().st_mtime)
    if decks[-1].name != bd.name:                          # the result is of another (newer) deck
        log(f'   {what}: the block run last simulated {decks[-1].name} ({bdir}): not reused')
        return None
    text = bd.read_text(errors='replace')
    if _deck_body(text) != _deck_body(deck.read_text(errors='replace')):
        log(f'   {what}: the block run simulated another deck ({bdir}): not reused')
        return None
    tr = raw[0].stat().st_mtime
    if bd.stat().st_mtime > tr + 1:
        log(f'   {what}: the block run wrote its deck after its last result ({bdir}; a failed run?): not reused')
        return None
    rk = bdir / '.reuse_key'
    if hasattr(SIM, 'reuse_key') and rk.exists():         # the deck, the simulator args, every file it reads (nested,
        if SIM.reuse_key(bdir, bd.name) != rk.read_text():  # .lib corners) by content: as when it was simulated
            log(f'   {what}: a file the block run read, or the simulator arguments, changed since: not reused')
            return None
    else:
        old = [f.name for f in _includes_deep(SIM, text) if f.stat().st_mtime > tr]
        if old:
            log(f"   {what}: {', '.join(old[:3])} changed after the block run simulated it: not reused")
            return None
    if hasattr(SIM, '_linked_ok') and not SIM._linked_ok(bdir):   # its results are links into another run that
        log(f'   {what}: the block run linked its results from another run, which simulated again since: not reused')
        return None                                     # simulated again since (other PVT / inputs behind the links)
    wf = psf.read_tran(raw[0], keep=set(need), compact=True)
    stop = _tran_stop(text)
    if stop is not None and wf.get('time') and wf['time'][-1] < stop * (1 - 1e-6):
        log(f"   {what}: the block run's result ends at {wf['time'][-1] * 1e9:.4g} ns, before its stop time "
            f'{stop * 1e9:.4g} ns (stopped early): not reused')
        return None
    miss = [n for n in need if n not in wf]
    if miss:
        log(f'   {what}: the block run saved {len(need) - len(miss)} of the {len(need)} nodes needed (its testbench has '
            f'save lines; without them every node is saved): not reused')
        return None
    return raw[0], wf


# ------------------------------------------------------------------ an event config as the source
def event_source(path: str, event: Optional[str], out: Path) -> dict:
    """a mode: event config as the source: its event's stimulus (supplies, static pins, preamble, trigger edge,
    loads, temperature, models) written as a SPICE testbench with {NETLIST}; -> a block-mode config of it (the rest
    of the internal flow is the same as with a block config). The event's init is resolved later (_event_init)."""
    from .sim.spectre import _pwl, subckt_ports
    ecfg, evs = C.load(path)
    ev = next((e for e in evs if e.name == event), None) if event else (evs[0] if evs else None)
    if ev is None:
        raise SystemExit(f"source.event {event!r}: not an event of {path} ({', '.join(e.name for e in evs)})")
    nl = ecfg['input']['netlist']
    ports = subckt_ports(nl, ev.subckt)
    up = {q.upper(): q for q in ports}
    lo, hi = ev.vss, ev.vdd
    pre = {k.upper(): v for k, v in (ev.preamble or {}).items()}

    def pwl(name, wave):
        w = wave.split()
        body = [f'{w[i]} {w[i + 1]}' for i in range(0, len(w), 2)]
        return [f'V_{_safe(name)} {name} 0 PWL(' + ' '.join(body[:6])] + \
            ['+ ' + ' '.join(body[i:i + 6]) for i in range(6, len(body), 6)] + ['+ )']
    if ev.trigger_pin.upper() not in up:
        raise SystemExit(f'event {ev.name}: trigger pin {ev.trigger_pin} is not a port of {ev.subckt}')
    L = [f'* event {ev.name} of {Path(path).name} as a testbench (internal event source; {{NETLIST}} = each netlist)',
         *(f'.include "{Path(i).resolve()}"' for i in ev.includes), '.include "{NETLIST}"']
    if ev.loads_file:
        L.append(f'.include "{Path(ev.loads_file).resolve()}"')
    # as event mode's deck (sim/spectre.deck): temp = tnom, these tolerances, its maxstep + errpreset
    L += [f'.temp {ev.temp:g}', f'.option tnom={ev.temp:g} reltol=1e-4 vabstol=1e-6 iabstol=1e-12']
    for sname, v in ev.supplies.items():
        L.append(f'V_{_safe(sname)} {up.get(sname.upper(), sname)} 0 {v:g}')
    for pin, val in ev.static.items():
        q = up.get(pin.upper())
        if q is None:
            raise SystemExit(f'event {ev.name}: static pin {pin} is not a port of {ev.subckt}')
        if q.upper() == ev.trigger_pin.upper():
            continue                                     # driven by the trigger source below
        L += pwl(q, _pwl(ev, pre[pin.upper()])) if pin.upper() in pre else \
            [f'V_{_safe(q)} {q} 0 {hi if val >= 0.5 else lo:g}']
    tp = up[ev.trigger_pin.upper()]
    if tp.upper() in pre:
        L += pwl(tp, _pwl(ev, pre[tp.upper()], (ev.t_trig, 1 if ev.rising else 0)))
    else:
        v0, v1 = (lo, hi) if ev.rising else (hi, lo)
        t0 = ev.t_trig - ev.tr / 2
        L += pwl(tp, f'0 {v0:g} {t0:.6g} {v0:g} {t0 + ev.tr:.6g} {v1:g}')
    L.append(f'XDUT {" ".join(ports)} {ev.subckt}')
    for q in ports:
        sub = ev.load_for(q)
        if sub:
            L.append(f'XL_{_safe(q)} {q} {_safe(q)}_far 0 {sub}')
    stop = ev.t_trig + ev.window
    tran = dict(maxstep=ev.maxstep, errpreset=ev.errpreset)
    L += ['simulator lang=spectre', f"tran tran stop={stop:.12g} maxstep={ev.maxstep}" +
          (f' errpreset={ev.errpreset}' if ev.errpreset else ''), 'simulator lang=spice',
          f'.measure tran v_{_safe(tp).lower()}_end find v({tp}) at={stop:.12g}   $ one result: the run is complete',
          '.end']
    tb = out / 'source' / f'tb_event_{_safe(ev.name)}.sp'
    tb.parent.mkdir(parents=True, exist_ok=True)
    from .block import _write_if_changed
    _write_if_changed(tb, '\n'.join(L) + '\n')
    scfg = copy.deepcopy(ecfg)
    scfg.update(mode='block', testbench=str(tb), supplies=list(ev.supplies), init={}, _tran=tran,
                output_dir=str(Path(ecfg['output_dir']) / ev.name), _event=ev, _event_config=str(path))
    scfg['input'] = dict(scfg['input'], top=ev.subckt)
    return scfg


def _event_init(scfg: dict, ckt) -> None:
    """event source: its init (logic levels on nets) as block init (volts on nets inside XDUT)"""
    ev = scfg.get('_event')
    if ev is None or not ev.init:
        return
    from . import init as INIT
    nets, _ = INIT.resolve(ckt, ev.init, ev.supplies)
    if nets:
        scfg['init'] = dict(instance='XDUT', mode=ev.init.get('mode', 'nodeset'),
                            nets={n: ev.level(v) for n, v in nets.items()})


# ------------------------------------------------------------------ main
def _tb_head(src_cfg) -> List[str]:
    from .block import _abs_includes
    tb = Path(src_cfg['testbench'])
    if tb.suffix.lower() == '.scs':
        raise ValueError(f'internal event: the source testbench {tb.name} is Spectre syntax; a SPICE testbench '
                         '(.sp) is needed for now')
    text = _abs_includes(tb.read_text(errors='replace'), tb.parent)
    out = []
    for ln in text.splitlines():
        if _SPICE_KEEP.match(ln) and '{NETLIST}' not in ln:
            out.append(ln)
    return out


_RAILS = {'0', 'GND', 'GND!'}


def _strip_comment(ln: str) -> str:
    """a SPICE line without its trailing $ / // comment"""
    for c in (' $', '\t$', '//'):
        k = ln.find(c)
        if k >= 0:
            ln = ln[:k]
    return ln


def _tb_loads(tb_text: str, inst: str, outer: Dict[str, str], ports: List[str], sup: Set[str]):
    """the testbench loads on the block output ports in the cut: every R, C, L and subckt instance connected to such
    a port through nodes of its own (a connected component: R + C to ground, a WLPI, an inverter) or to a rail (0,
    the testbench nets of the block's supplies), with the .subckt definitions they use (copied unchanged).
    outer: every block port -> its testbench net; ports: the cut's port names to load.
    -> (lines with the port nets renamed to the cut's ports and the rails to the cut's supplies, ports loaded,
        notes on elements not copied)"""
    joined, cur = [], ''
    for ln in tb_text.splitlines() + ['']:
        if ln.startswith('+'):
            cur += ' ' + ln[1:]
            continue
        if cur:
            joined.append(cur)
        cur = ln
    subs: Dict[str, List[str]] = {}
    body, inside = [], None
    for ln in joined:
        w = _strip_comment(ln).split()
        if not w or w[0][:1] in '*;':
            continue
        if w[0].lower() == '.subckt' and len(w) > 1:
            inside = w[1].upper()
            subs[inside] = [ln]
            continue
        if inside is not None:
            subs[inside].append(ln)
            if w[0].lower() in ('.ends', '.ends.'):
                inside = None
            continue
        body.append(w)
    up = lambda x: x.upper()
    want = {up(outer[p]): p for p in ports if p in outer and p.upper() not in sup}
    rails = {up(outer[p]): p for p in outer if p.upper() in sup}
    rails.update({r: '0' for r in _RAILS})
    dut = {up(x) for x in outer.values()}
    elems = []
    for w in body:
        k = w[0][0].upper()
        if k not in 'RCLX' or up(w[0]) == up(inst):
            continue
        pos = [x for x in w[1:] if '=' not in x]
        nodes = pos[:-1] if k == 'X' else pos[:2]
        if nodes:
            elems.append((w, k, nodes))
    comp = set(want)
    taken, notes = set(), []
    changed = True
    while changed:
        changed = False
        for i, (w, k, nodes) in enumerate(elems):
            if i in taken or not any(up(n) in comp for n in nodes):
                continue
            other = [n for n in nodes if up(n) in dut and up(n) not in comp and up(n) not in rails]
            if other:
                continue
            taken.add(i)
            comp |= {up(n) for n in nodes if up(n) not in rails}
            changed = True
    for i, (w, k, nodes) in enumerate(elems):
        if i not in taken and any(up(n) in want for n in nodes):
            notes.append(f"{w[0]} not copied: it connects {', '.join(n for n in nodes if up(n) in dut)} (another "
                         'block port is not in the cut)')
    lines, used = [], set()

    def mapped(n):
        u = up(n)
        return want.get(u) or rails.get(u) or f'ld_{n}'   # the load's own nodes: private names in the cut testbench
    for i in sorted(taken):
        w, k, nodes = elems[i]
        rest = w[1 + len(nodes):]
        lines.append(' '.join([w[0]] + [mapped(n) for n in nodes] + rest))
        if k == 'X':
            sub = next((x for x in rest if '=' not in x), '')
            used.add(up(sub))
    todo = list(used)                                    # the .subckt definitions, and theirs
    while todo:
        n = todo.pop()
        for ln in subs.get(n, [])[1:]:
            w = _strip_comment(ln).split()
            if w and w[0][:1].upper() == 'X':
                q = [x for x in w[1:] if '=' not in x]
                if q and up(q[-1]) in subs and up(q[-1]) not in used:
                    used.add(up(q[-1]))
                    todo.append(up(q[-1]))
    defs = [ln for n in sorted(used) for ln in subs.get(n, [])]
    loaded = sorted({want[up(n)] for i in taken for n in elems[i][2] if up(n) in want})
    return defs + lines, loaded, notes


def _instance_nets(tb_text: str, inst: str, ports: List[str]) -> Dict[str, str]:
    cur, lines = '', []
    for ln in tb_text.splitlines() + ['']:
        if ln.startswith('+'):
            cur += ' ' + ln[1:]
            continue
        if cur:
            lines.append(cur)
        cur = ln
    for ln in lines:
        w = [x for x in ln.split() if '=' not in x]
        if w and w[0].upper() == inst.upper():
            return {p: w[1 + i] for i, p in enumerate(ports) if 1 + i < len(w) - 1}
    return {}


def main(cfg: dict, log=print) -> int:
    from . import block
    from .reduce import lossless
    from .sim import psf
    T0 = time.time()
    out = Path(cfg['output_dir'])
    out.mkdir(parents=True, exist_ok=True)
    src = cfg['source']
    scfg, _ = C.load(src['config'])
    if scfg.get('mode') in (None, 'event'):               # an event config: its stimulus as the testbench
        scfg = event_source(src['config'], src.get('event'), out)
    elif scfg.get('mode') != 'block':
        raise SystemExit(f"source.config {src['config']}: a mode: block or event config is needed")
    own = (cfg.get('_raw') or {}).get('simulator') or {}  # the internal yaml's simulator: keys win (jobs, path, ...)
    if own:
        scfg['simulator'] = dict(scfg['simulator'], **{k: cfg['simulator'][k] for k in own if k in cfg['simulator']})
    SIM = B.use(scfg)
    SIM.REUSE = bool((cfg.get('discovery') or {}).get('reuse', True))   # discovery.reuse false: simulate everything
    from .sim import reuse as REU                         # the source simulation: reused like any other (by content)
    REU.setup(SIM, cfg, [out / 'source' / 'sim'] if 'source' in (cfg.get('rerun') or []) else [], log)
    log(f"internal event {cfg['name']}: source {Path(src['config']).name}" +
        (f" event {scfg['_event'].name}" if scfg.get('_event') else '') + f" ({src['level']} level)")
    from . import stream as _STM
    _pw = _STM.plan_lines(_STM.plan(dict(scfg, mode='internal')))[1]
    if _pw:
        log(f'   WARNING: source DSPF: {_pw}')
    if C.resolve_engine(scfg)[0] == 'stream':            # a large DSPF: pass 1 only; the cut's nets read on demand
        from . import stream as STM
        ckt = STM.StreamCircuit(STM.open_index(scfg))
    else:
        ckt = B.read_netlist(scfg)
    _event_init(scfg, ckt)
    top = ckt.name
    sup = {s.upper() for s in netblock.supply_nets(ckt, scfg['supplies'] or None)}
    trig = resolve_net(ckt, cfg['trigger']['net'])
    targets = [resolve_net(ckt, t) for t in cfg['targets']]
    log(f'   read {Path(scfg["input"]["netlist"]).name}: {ckt.stats()}  ({time.time() - T0:.1f}s)')

    # ---- 1. the source simulation, one node per net saved
    lvl_ckt, lvl_nl = ckt, scfg['input']['netlist']
    bout = Path(scfg['output_dir'])                       # the block run of the source config
    bsim = bout / 'dspf' / 'sim'
    if src['level'] == 'reduced':
        tol = float(src.get('tol') or scfg['reduce']['tol'][0])
        from . import state as ST
        st = ST.load(scfg, 'block', tol)                  # the block run's reduced netlist, when still valid
        bnl = bout / f'tol{tol:g}' / f'{top}_tol{tol:g}.sp'
        if st is not None and st.get('red') is not None and bnl.exists():
            lvl_ckt, lvl_nl = st['red'], str(bnl)
            bsim = bout / f'tol{tol:g}' / 'sim'
            log(f'   source netlist: the block run\'s reduced tol {tol:g} ({bnl})')
        elif hasattr(ckt, 'focus'):
            raise SystemExit(f'source.level reduced on a large DSPF (stream engine): run the source block config first '
                             f'(its reduced tol {tol:g} netlist and state are used), or use source.level dspf')
        else:
            from .emit import spice
            red = block.reduce_level(scfg, lossless.cleanup(ckt) if scfg['reduce']['lossless'] else ckt, tol, sup)
            lvl_ckt = red
            lvl_nl = str(spice.write(red, out / 'source' / f'{top}_tol{tol:g}.sp',
                                     title=f'{top} reduced tol {tol:g} (source)'))
    tb_text = Path(scfg['testbench']).read_text(errors='replace')
    inst = (scfg.get('init') or {}).get('instance') or block.tb_instance(tb_text, top)
    if not inst:
        raise SystemExit(f'no instance of {top} found in {scfg["testbench"]}')
    outer = _instance_nets(tb_text, inst, list(ckt.ports))
    outer_up = {k.upper(): v for k, v in outer.items()}
    by = {d.name: d for d in lvl_ckt.devices}
    dp = driver_pins(ckt, sup)                            # one node per signal: saved, replayed and probed there
    pmap = port_map(ckt)
    save: Dict[str, str] = {}                             # net -> saved name
    for n in ckt.nets:
        if n.upper() in sup:
            continue
        if n.upper() in pmap and n.upper() in outer_up:   # a block port: the testbench net (the cut uses the port)
            save[n] = outer_up[n.upper()]
            continue
        pn = dp.get(n)
        if pn is not None and pn[0] in by and pn[1] in by[pn[0]].terms:
            save[n] = f'{inst}.{by[pn[0]].terms[pn[1]]}'
    for p, x in outer.items():
        if p.upper() in sup:
            save.setdefault(p, x)
    wd = out / 'source' / 'sim'
    ini = scfg.get('init') or {}
    items = []
    if ini.get('nets'):
        m = block._net_nodes(lvl_ckt, ini['nets'])
        items = [(m[n], v) for n, v in ini['nets'].items() if n in m]
    name = block._testbench(SIM, scfg, 'source ' + src['level'], lvl_nl, wd, items, sorted(set(save.values())),
                            keep_all=False)              # one node per net is all the source run needs
    T = time.time()
    got = None if ('source' in (cfg.get('rerun') or []) or not SIM.REUSE) else \
        block_sim(SIM, bsim, wd / name, set(save.values()), 'source simulation', log)
    if got is not None:                                   # the block run's simulation of the full netlist
        wd = bsim
        wf = got[1]
        log(f'   source simulation: reused the block run\'s ({len(save)} nets)  {bsim}')
    else:
        try:
            SIM.run_testbench(wd, name, depends=block._depends(lvl_nl))
        except TypeError:
            SIM.run_testbench(wd, name)
        raw = [f for f in [_tran_file(wd)] if f is not None]
        if not raw:
            raise SystemExit(f'source simulation: no transient result in {wd}/raw')
        wf = psf.read_tran(raw[0], keep=set(save.values()), compact=True)
        dt = time.time() - T
        log(f'   source simulation: {len(save)} nets saved  (' + (f'{dt:.1f}s' if dt > 0.5 else 'reused: same deck and inputs')
            + f')  {wd}')
    t = wf['time']
    W = {n: wf[x] for n, x in save.items() if x in wf}
    supv = {p: max(W[p]) for p in W if p.upper() in sup}
    if not supv:
        raise SystemExit('source simulation: the supply nets were not saved')
    hi, lo = max(supv.values()), min(supv.values())
    span = hi - lo
    gnd = min(supv, key=lambda p: max(W[p]))             # the ground rail: coupling to removed nets goes there
    if trig not in W:
        raise SystemExit(f'trigger {trig}: its waveform is not in the source simulation')

    # ---- 2. the trigger edge
    t_trig = pick_edge(t, W[trig], lo + span / 2, cfg['trigger'])
    obs = spice_value(str(cfg['window']))
    t_end = min(t[-1], t_trig + obs)
    log(f"   trigger {trig} {cfg['trigger'].get('edge', 'rise')} at {t_trig * 1e9:.4f} ns; observed to {t_end * 1e9:.4f} ns")

    # ---- 3. path
    th = float((cfg.get('discovery') or {}).get('toggle', 0.5))
    states = {}
    for n, v in W.items():
        pre_w = psf.window(t, v, t_trig - 200e-12, t_trig - 2e-12) or [v[0]]
        win = psf.window(t, v, t_trig - 2e-12, t_end) or [v[-1]]
        pre, post = sum(pre_w) / len(pre_w), win[-1]
        swing = max(win) - min(win)
        kind = 'static'
        if swing > th * span:
            kind = ('rise' if post > pre else 'fall') if abs(post - pre) > th * span else 'glitch'
        states[n] = NetState(kind, pre, post, swing)
    tnotes = []                                           # how each target is measured, when it is not a plain edge
    for n in targets:
        st = states.get(n)
        if st is None or not st.toggles or n not in W:
            continue
        fe = first_edge(t, W[n], lo, hi, guard(t, W[n], lo + span / 2, t_trig), t_end)
        sn = _safe(n).lower()
        if fe is None:
            if st.kind == 'glitch':
                tnotes.append(f'target {n} makes no full edge in the window (it moves {st.swing:.3g} V and comes '
                              f'back): its peak is measured (pk_{sn}), not a delay')
            continue
        plain = st.kind == fe[0] and fe[2] is None       # an ordinary edge: nothing to note unless a glitch is skipped
        states[n] = NetState(fe[0], st.pre, st.post, st.swing)
        t0g = guard(t, W[n], lo + span / 2, t_trig)
        skipped = [x for x in crossings(t, W[n], lo + span / 2, None) if t0g <= x < fe[1]]
        if skipped:                                      # a glitch past 50 % before the edge: every measure of this
            states[n].t_from = (skipped[-1] + fe[1]) / 2  # target starts after it (cut testbench and references)
            tnotes.append(f'target {n}: a glitch crosses mid-supply before its edge (at {skipped[0] * 1e9:.4g} ns): '
                          'skipped, the measures start after it')
        if not plain:
            tnotes.append(f'target {n} {fe[0]}s (50 % at {fe[1] * 1e9:.4g} ns) and crosses back at '
                          f'{fe[2] * 1e9:.4g} ns, inside the window: its {fe[0]} is measured (d_{sn}, s_{sn})'
                          if fe[2] is not None else f'target {n}: its {fe[0]} is measured (d_{sn}, s_{sn})')
    for n in targets:
        if not states.get(n) or not states[n].toggles:
            log(f'   WARNING: target {n} does not toggle in the window')
    sel = select(ckt, sup, states, trig, targets, cfg.get('boundary_stages', 0))
    if not sel['path']:
        tk = ', '.join(n + ' ' + (states[n].kind if n in states else '?') for n in targets)
        rc = ', '.join(sel['reach'][:20]) or 'none'
        raise SystemExit(f'no stage between trigger {trig} and the targets toggles in the window: check the trigger edge '
                         f'(nth / window) and the targets ({tk}). Nets the trigger reaches (toggling): {rc}')
    miss = [n for n in targets if n not in sel['reach']]
    if miss:
        raise SystemExit(f"target(s) {', '.join(miss)} not reached from trigger {trig} through nets that toggle in the "
                         f"window. Nets the trigger reaches: {', '.join(sel['reach'][:20]) or 'none'}")
    cname = f"{top}_{_safe(cfg['name'])}"
    ag_cfg = cfg.get('aggressors') or {}
    agg: dict = {}
    swing_ok = lambda m: m in W and (max(_upto(t, W[m], t_end)[1]) - min(_upto(t, W[m], t_end)[1])) > 0.1 * span
    cc, bport, tport, notes = cut(ckt, sel, sup, trig, targets, cname, cfg.get('boundary_stages', 0), dp,
                                  ground=next((p for p in ckt.ports if p.upper() == gnd.upper()), gnd),
                                  aggr=swing_ok if ag_cfg.get('replay') else None,
                                  min_cc=float(ag_cfg.get('min_cc', 0.0)), agg=agg)
    aport = agg.get('ports') or {}
    notes += tnotes
    if ag_cfg.get('replay'):
        notes.append(f"aggressors: {len(aport)} switching net(s) replayed ({agg['replayed'] * 1e15:.3g} fF of "
                     f"coupling); {agg['grounded'] * 1e15:.3g} fF to {agg['grounded_nets']} static / small net(s) "
                     'left to ground (the residual)')
    elif agg.get('grounded'):
        notes.append(f"coupling to removed nets: {agg['grounded'] * 1e15:.3g} fF to {agg['grounded_nets']} net(s), "
                     'to ground (aggressors: {replay: true} replays the ones that switch)')
    coarse = []                                          # edges the source samples with few points: a noise floor
    for n in [trig] + [x for x in targets if x != trig]:
        es = edge_sampling(t, W[n], lo, hi, t_trig - 50e-12, t_end) if n in W else None
        if es and es[1] < 10:
            coarse.append(f'{n} ({es[0] * 1e12:.3g} ps edge, {es[1]} points, steps up to {es[2] * 1e12:.2g} ps)')
    if coarse:
        notes.append('the source simulation samples ' + ', '.join(coarse) + ': the replay and the measures '
                     'interpolate between these points, so cut errors of a few tenths of a ps are sampling noise. '
                     'A max step in the testbench .tran (e.g. .tran 1p 2.5n 0 0.2p) lowers that floor')
    keep_w = {trig, *targets, *bport, *tport, *aport, *(n for n in cc.nets), *(p for p in W if p.upper() in sup)}
    W = {n: v for n, v in W.items() if n in keep_w}      # the other waveforms are not needed any more
    log(f"   path {len(sel['path'])} stages, load {len(sel['load'])} stages; cut {cc.stats()}; "
        f"{len(bport)} boundary nets replayed")
    from .emit import spice
    from .block import _write_if_changed
    cut_nl = out / 'cut' / f'{cname}.sp'
    cut_nl.parent.mkdir(parents=True, exist_ok=True)
    tmp = spice.write(cc, out / 'cut' / '.tmp.sp', title=f'{cname}: internal event cut (full DSPF RC of the path)')
    _write_if_changed(cut_nl, tmp.read_text())
    tmp.unlink()
    pj = json.dumps({'boundary': {p: n for n, p in bport.items()}, 'probes': {p: n for n, p in tport.items()},
                     'aggressors': {p: n for n, p in aport.items()}},
                    indent=1, sort_keys=True)                  # cut port -> DSPF net (GUI: port labels -> the net)
    _write_if_changed(out / 'cut' / 'ports.json', pj)

    # ---- 4. testbench: PWL replay at the boundary, measures trigger -> targets
    tb = out / 'cut' / f'tb_{_safe(cfg["name"])}.sp'
    L = [f'* internal event {cfg["name"]}: {top} cut between {trig} and {" ".join(targets)}',
         f'* boundary nets replayed from the source simulation ({src["level"]} level of {Path(src["config"]).name}):',
         f'*   {wd}', *(_tb_head(scfg)), '.include "{NETLIST}"', '']
    tol_v = 1e-3 * span
    for p in cc.ports:                                   # supplies: DC, or replayed when they move in the window
        if p.upper() not in sup:
            continue
        q = next((x for x in W if x.upper() == p.upper()), None)
        if q is None:
            raise SystemExit(f'supply {p}: not saved in the source simulation')
        tt, vv = _upto(t, W[q], t_end)
        if max(vv) - min(vv) > tol_v:
            L += pwl_lines(p, p, t, W[q], t_end, tol_v)
            notes.append(f'supply {p} moves in the window: replayed')
        else:
            L.append(f'V_{_safe(p)} {p} 0 {vv[-1]:.9g}')
    rev = {v: k for k, v in bport.items()}
    for p in cc.ports:
        n = rev.get(p)
        if n is None:
            continue
        if n not in W:
            raise SystemExit(f'boundary net {n}: its waveform is not in the source simulation (saved as '
                             f'{save.get(n, "nothing")}); the cut cannot be driven')
        L += pwl_lines(p, p, t, W[n], t_end, tol_v)
    for m, p in sorted(aport.items()):                   # aggressors: replayed at the coupling (not logic inputs)
        L += pwl_lines(p, p, t, W[m], t_end, tol_v)
    L.append(f'XDUT {" ".join(cc.ports)} {cname}')
    # testbench loads on the block's output ports in the cut (the cut port has the port's name)
    outs = [tport[n] for n in tport if tport[n].upper() in pmap and tport[n].upper() == n.upper()]
    lo_lines, loaded, lnotes = _tb_loads(tb_text, inst, outer, outs, sup)
    notes += lnotes
    if lo_lines:
        L.append('* the testbench loads on ' + ' '.join(loaded) + ' (copied from ' + Path(scfg['testbench']).name + ')')
        L += lo_lines
        notes[:] = [x for x in notes if not any(x.startswith(f'target {p} is a block port') for p in loaded)]
        notes.append('testbench loads copied onto ' + ', '.join(loaded))
    L += tran_line(scfg, tb_text, t_end)
    tp = bport[trig] if trig in bport else None
    rising = cfg['trigger'].get('edge', 'rise') == 'rise'
    mid = lo + span / 2
    ta = guard(t, W[trig], mid, t_trig)
    meas, ref = [], {}
    tw = W[trig]
    trig_node = f'v({tp or tport[trig]})'               # boundary_stages >= 1: the trigger's port is a probe
    g = lambda x: f'{x:.12g}'
    for n in targets:
        k = states[n].kind if n in states else 'static'
        tn = f'v({tport[n]})'
        if n not in W:
            raise SystemExit(f'target {n}: its waveform is not in the source simulation')
        vt = W[n]
        tb_ = max(guard(t, vt, mid, t_trig), getattr(states.get(n), 't_from', 0.0))   # after a skipped glitch
        s = _safe(n).lower()
        if k in ('rise', 'fall'):
            r = 'rise' if k == 'rise' else 'fall'
            x1 = _first(crossings(t, vt, mid, k == 'rise'), tb_, t_end)
            if x1 is None:
                raise SystemExit(f'target {n}: its {r} does not cross mid-supply between {tb_ * 1e9:.4g} ns and the '
                                 f'window end {t_end * 1e9:.4g} ns in the source simulation (window: longer?)')
            tf_own, _, ts_own = edge_window(t, vt, k, lo, hi, guard(t, vt, mid, t_trig), t_end)
            no_slew = ts_own is None and getattr(states.get(n), 't_from', 0.0) > 0
            if getattr(states.get(n), 't_from', 0.0) > 0 and ts_own is not None:
                ts = ts_own                              # past a skipped glitch: its own 10 % crossing after the return
            else:
                ts = min(tb_, slew_start(t, vt, k, x1, lo, hi))   # a faster level's edge (CDL) starts after tb_
            m = measure(t, tw, t, vt, k, t_trig, t_end, lo, hi, rising, ta, tb_, ts=ts)
            meas.append(f'.measure tran d_{s} trig {trig_node} val={mid:.9g} td={g(ta)} {"rise" if rising else "fall"}=1 '
                        f'targ {tn} val={mid:.9g} td={g(tb_)} {r}=1')
            ref[f'd_{s}'] = m.get('d')
            if no_slew:                                  # past the glitch the edge has no 10 % crossing of its own
                states[n].no_slew = True
                notes.append(f'target {n}: no slew measured (s_{s}): after the skipped glitch its edge starts above '
                             f'{"10" if k == "rise" else "90"} % (it never came back down)')
            else:
                a, b = (0.1, 0.9) if k == 'rise' else (0.9, 0.1)
                meas.append(f'.measure tran s_{s} trig {tn} val={lo + a * span:.9g} td={g(ts)} {r}=1 '
                            f'targ {tn} val={lo + b * span:.9g} td={g(ts)} {r}=1')
                ref[f's_{s}'] = m.get('s')
        else:
            upw = bool(states.get(n) and states[n].pre < mid)
            m = measure(t, tw, t, vt, k, t_trig, t_end, lo, hi, rising, ta, tb_, up=upw)
            meas.append(f'.measure tran pk_{s} {"max" if upw else "min"} {tn} from={g(tb_)} to={g(t_end)}')
            ref[f'pk_{s}'] = m.get('pk')
    bad = [k for k, v in ref.items() if v is None]
    if bad:
        raise SystemExit(f"measure(s) {', '.join(bad)} cannot be made on the source simulation (no matching edge in "
                         'the window): nothing to compare them with')
    L += ['', '* trigger -> target delay (d_), target slew 10-90 % (s_), glitch peak (pk_)'] + meas + ['.end']
    _write_if_changed(tb, '\n'.join(L) + '\n')
    notes.append('the path is the stages between the trigger and the targets that switch in the window: a relation in '
                 'this simulation, not a proof that the trigger alone causes the targets\' edges')
    for x in notes:
        log(f'   note: {x}')

    # ---- 5. state: the kept nets start from the source's values at t=0
    t0v = {n: W[n][0] for n in cc.nets if n in W and n.upper() not in sup and n not in bport and n not in aport}
    (out / 'internal.json').write_text(json.dumps(dict(
        source=dict(config=str(src['config']), level=src['level'], sim=str(wd)), trigger=dict(net=trig, t=t_trig,
        edge=cfg['trigger'].get('edge', 'rise')), targets=targets, t_end=t_end, supplies=supv,
        states=dict({n: states[n].kind for n in sorted(sel['path_nets']) if n in states},
                    **{trig: cfg['trigger'].get('edge', 'rise')}),
        path_devices=sorted(d for s in sel['path'] for d in sel['members'][s]),
        load_devices=sorted(d for s in sel['load'] for d in sel['members'][s]),
        boundary=bport, target_ports=tport, aggressors=aport,
        coupling=dict(replayed=agg.get('replayed', 0.0), grounded=agg.get('grounded', 0.0)),
        notes=notes, reference=ref), indent=1, default=str))

    # ---- 6. the cut as a block run
    bcfg = copy.deepcopy(scfg)
    bcfg.update(name=cfg['name'], output_dir=str(out), testbench=str(tb), supplies=sorted(p for p in cc.ports if p.upper() in sup),
                _ckt=cc, monitor=cfg.get('monitor') or [], monitor_given=bool(cfg.get('monitor_given') or cfg.get('monitor')),
                monitor_instance='XDUT', rerun=cfg.get('rerun') or [], _raw=cfg.get('_raw'),
                reuse_from=cfg.get('reuse_from') or [], reuse_external=cfg.get('reuse_external'))
    bcfg['input'] = dict(scfg['input'], netlist=str(cut_nl), top=cname,       # the source CDL: cells for the drawings
                         cdl_top=scfg['input'].get('top') or top)
    bcfg['reduce'] = dict(copy.deepcopy(cfg['reduce']), engine='memory', provenance=True)
    bcfg['discovery'] = dict(bcfg.get('discovery') or {},          # this yaml's discovery.reuse, not the source's
                             reuse=bool((cfg.get('discovery') or {}).get('reuse', True)))
    bcfg['levels'] = copy.deepcopy(cfg['levels'])
    if not scfg['input'].get('cdl'):
        bcfg['levels']['cdl'] = {'netlist': False, 'sim': False}
    else:                                                # the cut's pre-layout view (drawing): whole cells of the CDL
        try:
            got = cut_cdl(scfg['input']['cdl'], scfg['input'].get('top') or top,
                          [d.name for d in cc.devices], out / 'cut' / f'{cname}.cdl', cname + '_cdl')
        except OSError:
            got = None
        if got:
            bcfg['input']['cdl_cut'] = str(got[0])
            bcfg['input']['cdl_cut_top'] = got[1]
    bcfg['verify'] = dict(cfg['verify'], measures='all',
                          abs=dict({k: 0.02 * span for k in ref if k.startswith('pk_')}, **(cfg['verify'].get('abs') or {})))
    bcfg['init'] = dict(instance='XDUT', mode='nodeset', nets=t0v) if t0v else {}
    bcfg['internal'] = True
    bcfg['internal_config'] = str(cfg.get('_path') or '')
    bcfg['config_warnings'] = list(cfg.get('config_warnings') or [])      # not the source yaml's
    bcfg.pop('_event', None)
    save_cut(out, cc, cut_nl)                            # the cut circuit itself: reuse, explain, what-if read it
    (out / 'cut' / BLOCK_CFG).write_text(json.dumps({k: v for k, v in bcfg.items() if k != '_ckt'}, indent=1,
                                                    default=str))   # explain / what-if on this run (block_cfg)
    code = block.main(bcfg, log=log)
    if not cfg['levels']['dspf'].get('sim'):
        log('   --sim none: the cut and its netlists only (no cut error)')
        return code
    cref = None
    if cfg['levels'].get('cdl', {}).get('sim') and scfg['input'].get('cdl'):   # the full CDL next to the full DSPF
        cref = full_cdl(cfg, scfg, SIM, out, top, list(ckt.ports), inst, trig, targets, states, lo, hi, log, outer)
    if src['level'] == 'dspf':                           # the source IS the full DSPF
        full, flabel = ref, 'the full DSPF (your simulation, pre-cut)'
    else:
        full = full_dspf(cfg, scfg, SIM, out, ckt, dp, inst, outer_up, trig, targets, states, lo, hi, log)
        flabel = 'the full DSPF (pre-cut)'
    _cut_error(out, ref, log, cref, src_label=('your simulation (full DSPF)' if src['level'] == 'dspf' else
                                               f"your simulation (reduced tol {src.get('tol') or scfg['reduce']['tol'][0]:g})"),
               full=None if src['level'] == 'dspf' else full)
    tc = _two_ref(out, bcfg, full, flabel, log)
    return code if tc is None else tc


BLOCK_CFG = 'block_config.json'
CUT_CKT = 'circuit.pkl'


def _sha(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 22), b''):
            h.update(chunk)
    return h.hexdigest()


def save_cut(out: Path, cc: Circuit, cut_nl: Path) -> None:
    """cut/circuit.pkl: the cut circuit with the hash of the netlist written from it (written atomically)"""
    import os
    import pickle
    f = out / 'cut' / CUT_CKT
    tmp = f.with_name(f.name + f'.tmp{os.getpid()}')
    with open(tmp, 'wb') as fh:
        pickle.dump(dict(netlist_sha=_sha(cut_nl), ckt=cc), fh, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, f)


def load_cut(out: Path, cut_nl: Path) -> Circuit:
    """the cut circuit of a run; refused if the cut netlist changed since (run the internal event again)"""
    import pickle
    f = out / 'cut' / CUT_CKT
    if not f.exists():
        raise SystemExit(f'{f}: missing (a run before this file existed): run the internal event again')
    with open(f, 'rb') as fh:
        d = pickle.load(fh)
    if d.get('netlist_sha') != _sha(Path(cut_nl)):
        raise SystemExit(f'{cut_nl} changed after its circuit was saved: run the internal event again')
    return d['ckt']


def block_cfg(cfg: dict, event: Optional[str] = None) -> dict:
    """the block-mode config the run of this internal event used for its cut (explain / what-if work on it as on a
    block run); events: [...]: the named event's folder (default the first)"""
    out = Path(cfg['output_dir'])
    evs = cfg.get('events') or []
    if len(evs) > 1:
        name = event or evs[0]['name']
        if name not in [e['name'] for e in evs]:
            raise SystemExit(f"internal event {name!r} not in {', '.join(e['name'] for e in evs)}")
        out = out / _safe(name)
    f = out / 'cut' / BLOCK_CFG
    if not f.exists():
        raise SystemExit(f'internal event {cfg["name"]}: run it first (no {f})')
    b = json.loads(f.read_text())
    b['reduce']['tol'] = [float(x) for x in b['reduce']['tol']]
    b['_ckt'] = load_cut(out, Path(b['input']['netlist']))
    return b


def _ref_measures(cfg, scfg, SIM, wd: Path, nl: str, names: dict, items, reuse_dir: Path, what: str, label: str,
                  trig, targets, states, lo, hi, log, simulate: bool = True):
    """a reference measured with the cut's trigger edge and targets on another netlist (the full CDL, the full DSPF):
    the block run's simulation in reuse_dir when it has the nodes, else simulated in wd (simulate=False: not).
    names: {net: saved name}. -> {measure: value} or {}"""
    from . import block
    from .sim import psf
    name = block._testbench(SIM, scfg, label, nl, wd, items, sorted(names.values()), keep_all=False)
    rerun = 'source' in (cfg.get('rerun') or [])
    if rerun:                                            # --rerun source: the references of the source too (the cut's
        SIM.RERUN.add(Path(wd).resolve())                # block run reset RERUN to its own folders since)
    got = None if (rerun or not SIM.REUSE) else \
        block_sim(SIM, reuse_dir, wd / name, set(names.values()), what, log)
    if got is not None:
        wf = got[1]
        log(f"   {what}: reused the block run's simulation  {reuse_dir}")
    elif not simulate:
        log(f'   {what}: no matching simulation of the block run ({reuse_dir}): not compared '
            '(run the source block config, or source.full_reference: true)')
        return {}
    else:
        T = time.time()
        try:
            SIM.run_testbench(wd, name, depends=block._depends(nl))
        except TypeError:
            SIM.run_testbench(wd, name)
        raw = [f for f in [_tran_file(wd)] if f is not None]
        if not raw:
            log(f'   {what}: no transient result in {wd}/raw: not compared')
            return {}
        wf = psf.read_tran(raw[0], keep=set(names.values()), compact=True)
        dt = time.time() - T
        log(f'   {what}: ' + (f'simulated ({dt:.1f}s)' if dt > 0.5 else 'reused (same deck and inputs)') + f'  {wd}')
    t = wf['time']
    mid = (lo + hi) / 2
    tw = wf.get(names[trig])
    if tw is None:
        return {}
    try:
        t_trig = pick_edge(t, tw, mid, cfg['trigger'])
    except (ValueError, SystemExit) as e:
        log(f'   {what}: {e}: not compared')
        return {}
    t_end = min(t[-1], t_trig + spice_value(str(cfg['window'])))
    rising = cfg['trigger'].get('edge', 'rise') == 'rise'
    ta = guard(t, tw, mid, t_trig)
    ref = {}
    for n in targets:
        k = states[n].kind if n in states else 'static'
        vt = wf.get(names[n])
        if vt is None:
            continue
        tb_ = guard(t, vt, mid, t_trig)
        ts = None
        if k in ('rise', 'fall'):                        # this waveform's own glitch / slew window (not the source's)
            tf_own, x1, ts = edge_window(t, vt, k, lo, hi, tb_, t_end)
            tb_ = max(tb_, tf_own)
            if x1 is not None and ts is not None and not tf_own:
                ts = min(tb_, ts)                        # as before: a faster level's edge (CDL) starts after tb_
        m = measure(t, tw, t, vt, k, t_trig, t_end, lo, hi, rising, ta, tb_, ts=ts,
                    up=bool(n in states and states[n].pre < mid))
        sn = _safe(n).lower()
        if k in ('rise', 'fall'):
            ref[f'd_{sn}'] = m.get('d')
            if not getattr(states.get(n), 'no_slew', False):   # the source measured no slew: none here either
                ref[f's_{sn}'] = m.get('s') if ts is not None else None
        else:
            ref[f'pk_{sn}'] = m.get('pk')
    return ref


def full_cdl(cfg, scfg, SIM, out: Path, top: str, ports, inst, trig, targets, states, lo, hi, log, outer=None):
    """the measures of the full CDL (pre-cut, no parasitics) with the cut's trigger edge and targets: the block run's
    CDL simulation when it has the nodes, else simulated here (out/source/cdl). -> {measure: value} or {}"""
    from . import block
    from .gui import lookup as LK
    cdl = scfg['input']['cdl']
    ctop = scfg['input'].get('top') or top
    subs = LK._cached(Path(cdl), LK._cdl)
    names = {}
    for n in [trig] + list(targets):
        if outer and n in outer:                          # a block port: saved under the testbench's net name
            names[n] = outer[n]
            continue
        c = LK.cdl_net(subs, ctop, n) if subs is not None else ''
        if not c:
            log(f'   full CDL: {n} has no CDL name (Name lookup tab): not compared')
            return {}
        names[n] = f'{inst}.Xcdl.{c}'
    nl = block._cdl_dropin(cdl, ctop, top, ports, out / 'source' / 'cdl')   # from the CDL as it is now
    ini = scfg.get('init') or {}
    items = []
    if ini.get('nets'):
        from .run import _cdl_init
        items, _ = _cdl_init(cdl, ctop, ini['nets'], block._Volts)
        items = [(f'Xcdl.{n}', v) for n, v in items]
    return _ref_measures(cfg, scfg, SIM, out / 'source' / 'cdl' / 'sim', nl, names, items,
                         Path(scfg['output_dir']) / 'cdl' / 'sim', 'full CDL', 'cdl (no parasitics)',
                         trig, targets, states, lo, hi, log)


def full_dspf(cfg, scfg, SIM, out: Path, ckt, dp, inst, outer_up, trig, targets, states, lo, hi, log):
    """source.level reduced: the measures of the full DSPF (pre-cut, every parasitic) with the cut's trigger edge and
    targets, at the same nodes as the source. source.full_reference: auto (the block run's simulation only), true
    (simulated here when the block run has none), false (none). -> {measure: value} or {}"""
    from . import block
    how = str(cfg['source'].get('full_reference', 'auto')).lower()
    if how in ('false', 'no', 'off'):
        return {}
    names = {}
    for n in [trig] + list(targets):
        if n.upper() in outer_up and n.upper() in port_map(ckt):
            names[n] = outer_up[n.upper()]
        elif dp.get(n):
            names[n] = f'{inst}.{dp[n][2]}'
        else:
            return {}
    ini = scfg.get('init') or {}
    items = []
    if ini.get('nets'):
        m = block._net_nodes(ckt, ini['nets'])          # stream (no nodes in memory): device terminal nodes
        items = [(m[n], v) for n, v in ini['nets'].items() if n in m]
    return _ref_measures(cfg, scfg, SIM, out / 'source' / 'full' / 'sim', scfg['input']['netlist'], names, items,
                         Path(scfg['output_dir']) / 'dspf' / 'sim', 'full DSPF', 'dspf (full, reference)',
                         trig, targets, states, lo, hi, log, simulate=how in ('true', 'yes', 'on'))


def _cut_error(out: Path, ref: dict, log, cdl: Optional[dict] = None, src_label: str = 'your simulation (full DSPF)',
               full: Optional[dict] = None) -> None:
    """the source's measures next to the cut DSPF's: the cut error, apart from the reduction error. A reduced source
    is named so (it is not the full DSPF); full: the full DSPF's measures then (a column of their own)"""
    try:
        j = json.loads((out / 'report.json').read_text())
    except (OSError, ValueError):
        return
    d = next((L for L in j.get('levels') or [] if L['level'] == 'dspf'), {})
    got = d.get('measures') or {}
    rows, worst = [], 0.0
    for k, v in ref.items():
        g = got.get(k)
        e = None
        if isinstance(v, (int, float)) and isinstance(g, (int, float)):
            e = (g - v) if k.startswith('pk_') else (100.0 * (g - v) / v if v else None)
            if e is not None and not k.startswith('pk_'):
                worst = max(worst, abs(e))
        rows.append(dict(name=k, source=v, cut=g, err=e, full=(full or {}).get(k)))
    ccut = (next((L for L in j.get('levels') or [] if L['level'] == 'cdl'), {}).get('measures') or {})
    if cdl is not None:                                  # pre-cut CDL and the cut's CDL level, side by side
        for r in rows:
            r['cdl_full'], r['cdl_cut'] = cdl.get(r['name']), ccut.get(r['name'])
    j['source'] = dict(reference=ref, rows=rows, worst=worst, cdl=cdl is not None, label=src_label,
                       full=full is not None and bool(full))
    (out / 'report.json').write_text(json.dumps(j, indent=1, default=str))
    md = out / 'summary.md'
    fc = bool(full)
    lines = ['', '## Cut error (your simulation vs the cut DSPF)', '',
             'The cut replays the boundary nets from your simulation; this is the error of the cut alone. The table '
             'above is the reduction error (each level vs the cut DSPF).' +
             (' Your simulation here is a reduced netlist, not the full DSPF' + (': the full DSPF column is the '
              'pre-cut reference.' if fc else '.') if not src_label.endswith('(full DSPF)') else '') +
             (' Full CDL: the whole block with no parasitics (pre-cut), same trigger edge and targets.' if cdl is not None
              else ''), '',
             f'| measure | {src_label} | cut DSPF | error |' + (' full DSPF |' if fc else '') +
             (' full CDL | cut CDL |' if cdl is not None else ''),
             '|---|---|---|---|' + ('---|' if fc else '') + ('---|---|' if cdl is not None else '')]
    f = lambda x: f'{x:.4g}' if isinstance(x, (int, float)) else '—'
    for r in rows:
        unit = ' V' if r['name'].startswith('pk_') else ' %'
        e = '—' if r['err'] is None else f"{r['err']:+.3f}{unit}"
        lines.append(f"| {r['name']} | {f(r['source'])} | {f(r['cut'])} | {e} |" + (f" {f(r.get('full'))} |" if fc else '') +
                     (f" {f(r.get('cdl_full'))} | {f(r.get('cdl_cut'))} |" if cdl is not None else ''))
    try:
        md.write_text(md.read_text() + '\n'.join(lines) + '\n')
    except OSError:
        pass
    log(f'   cut error ({src_label} vs the cut DSPF): worst {worst:.3f} %' +
        ''.join(f"\n      {r['name']:16} source {f(r['source'])}  cut {f(r['cut'])}" +
                (f"  full DSPF {f(r.get('full'))}" if fc else '') +
                (f"  full CDL {f(r.get('cdl_full'))}  cut CDL {f(r.get('cdl_cut'))}" if cdl is not None else '')
                for r in rows))


def _two_ref(out: Path, bcfg: dict, full: Optional[dict], full_label: str, log) -> Optional[int]:
    """every level against both references: the cut DSPF (the reduction error: what reducing the cut changed) and
    the full DSPF before the cut (the total error: cut + reduction, what the user gets). verify.target judges the
    total when the full reference is there. -> exit code (None: no full reference, the block verdict stands)"""
    from . import block
    try:
        j = json.loads((out / 'report.json').read_text())
    except (OSError, ValueError):
        return None
    tgt = float(bcfg['verify']['target'])
    rows, failed = [], False
    if full:                                             # every measure of the cut DSPF must be in the full
        cut = next((L.get('measures') or {} for L in j.get('levels') or [] if L.get('level') == 'dspf'), {})
        full = dict(full, **{k: None for k in cut if k not in full})   # reference: absent -> 'ref failed'
    for L in j.get('levels') or []:
        got = L.get('measures') or {}
        red = L.get('result') or {}
        info = L['level'] in ('cdl', 'pi')
        st = None
        if L['level'] != 'dspf' and L.get('measures') is None:   # netlist only (not simulated): no total
            tot = dict(worst=None, err={}, bad=[]) if full else None
            st = 'not simulated' if full else None
        else:
            tot = block._compare(full, got, bcfg) if full else None
        if tot is not None and st is None:
            miss = [k for k, e in tot['err'].items() if e == 'ref failed']   # the full reference lacks a measure:
            if miss and not info:                                         # the total cannot be judged on it
                tot['bad'] = list(tot['bad']) + miss
            st = 'INFO' if info else ('PASS' if not tot['bad'] else
                                      'FAIL' + (f" (reference missing: {', '.join(miss)})" if miss else ''))
            failed = failed or st.startswith('FAIL')
        short = {'dspf': 'cut DSPF', 'cdl': 'cdl (cut, no parasitics)', 'pi': 'pi (info)'}.get(L['level'], L.get('label', L['level']))
        rows.append(dict(level=L['level'], label=short,
                         reduction=dict(worst=red.get('worst'), status=red.get('status') or
                                        ('reference' if L['level'] == 'dspf' else None), err=red.get('err')),
                         total=None if tot is None else dict(worst=tot['worst'], status=st, err=tot['err'], bad=tot['bad'])))
    j['two_ref'] = dict(full=full or None, full_label=full_label, target=tgt, rows=rows)
    (out / 'report.json').write_text(json.dumps(j, indent=1, default=str))
    f = lambda x: '—' if x is None else f'{x:.3f} %'
    lines = ['', '## Every level against both references', '',
             f'Reduction error: vs the cut DSPF (what reducing the cut changed). Total error: vs {full_label} '
             '(cut + reduction: what you get).' + (f' verify.target ({100 * tgt:g} %) judges the total.' if full else
                                                   ' No full reference here: verify.target judges the reduction.'), '',
             '| level | reduction worst | reduction | total worst | total |', '|---|---|---|---|---|']
    for r in rows:
        t = r['total'] or {}
        lines.append(f"| {r['label']} | {f(r['reduction']['worst']) if r['level'] != 'dspf' else '(reference)'} | "
                     f"{r['reduction']['status'] or '—'} | {f(t.get('worst'))} | {t.get('status') or '—'} |")
    try:
        md = out / 'summary.md'
        md.write_text(md.read_text() + '\n'.join(lines) + '\n')
    except OSError:
        pass
    log(f'   levels vs {full_label if full else "the cut DSPF only (no full reference)"}:' + ''.join(
        f"\n      {r['label'][:26]:26} reduction {f(r['reduction']['worst']) if r['level'] != 'dspf' else 'reference':>10}"
        f"  total {f((r['total'] or {}).get('worst')):>10} {(r['total'] or {}).get('status') or ''}" for r in rows))
    if not full:
        return None
    return int(bcfg['verify']['fail_exit_code']) if failed else 0


def run(cfg: dict, log=print) -> int:
    """one event: the run folder itself; events: [...]: one folder per event, summary.md lists them"""
    evs = cfg.get('events') or []
    if len(evs) <= 1 and len((cfg.get('_raw') or {}).get('events') or []) <= 1:   # --events: still its own folder
        return main(cfg, log)
    base = Path(cfg['output_dir'])
    code, rows = 0, []
    for e in evs:
        c = copy.deepcopy({k: v for k, v in cfg.items() if k != '_ckt'})
        c.update(name=e['name'], trigger=e['trigger'], targets=e['targets'], window=e['window'],
                 output_dir=str(base / _safe(e['name'])))
        for k in ('boundary_stages', 'monitor', 'aggressors'):   # per-event settings, when the event gives them
            if k in e:                                   # (config.py has parsed them: monitor is a list of names)
                c[k] = e[k]
        if 'monitor' in e:
            c['monitor_given'] = True
        log(f"=== event {e['name']}")
        try:
            rc = main(c, log)
        except (ValueError, SystemExit) as x:
            log(f"   event {e['name']}: {x}")
            rc = 1
        code = code or rc
        rows.append((e['name'], rc, Path(c['output_dir']) / 'summary.md'))
    base.mkdir(parents=True, exist_ok=True)
    (base / 'summary.md').write_text('\n'.join(
        [f"# pexreduce internal events: {cfg['name']}", '', '| event | result | summary |', '|---|---|---|'] +
        [f"| {n} | {'PASS' if rc == 0 else 'FAIL'} | `{p}` |" for n, rc, p in rows]) + '\n')
    return code
