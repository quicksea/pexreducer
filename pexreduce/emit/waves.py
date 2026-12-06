# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Path waterfall and neighbour waveform charts (full-DSPF simulation, pure-Python SVG).

pick()       which nets to show and which full-DSPF node to save for each:
             chain = trigger + path nets that are a gate input of a kept device + outputs (stage boundaries);
             neighbours = nets that couple to a chain net and move in discovery (top by Cc).
waterfall()  one row per chain net, sorted by its first 50 % crossing after the trigger: waveform, crossing dot,
             arrival time and the step from the input that switched it (the latest-arriving gate input of
             its driving stage); bold rows = the critical chain back from the slowest output.
neighbours() one small panel per (victim, aggressor) pair: both waveforms, the victim's 10-90 % edge shaded, Cc,
             how the cut treats the cap (kept as Cc / grounded x1), dV_aggressor / dV_victim over the edge and the
             Miller factor k = 1 - dV_a / dV_v it implies (shown for information; the tool does not apply k).
Read-only: nothing here changes a netlist or a result.
"""
from __future__ import annotations
from collections import defaultdict
from html import escape
from pathlib import Path
from typing import Dict, List, Optional

BLUE, ORANGE, RED, INK, MUTE, GRID, AXIS = '#257de0', '#f47230', '#ec4647', '#191919', '#666666', '#e7e7e7', '#c2c2c2'
FONT = 'font-family="DejaVu Sans, Arial, sans-serif"'


def _save_node(ckt, net: str, prefer: set) -> Optional[str]:
    """a node of `net` that exists in the full DSPF: the port, else a d/s pin of a preferred device, else any pin"""
    if net in ckt.ports:
        return net
    best = None
    for n in (ckt.nets[net].nodes if net in ckt.nets else []):
        nd = ckt.nodes.get(n)
        if nd is None or nd.kind != 'devterm':
            continue
        if nd.term in ('d', 's') and ('M' + nd.inst in prefer or nd.inst in prefer):
            return n
        best = best or n
    return best


def pick(ckt, sel, states, ev, kept_nets, max_nb: int = 8, min_frac: float = 0.01) -> dict:
    kept_dev = sel.path_devices | sel.load_devices
    gate_nets = set()
    for d in ckt.devices:
        if d.name in kept_dev:
            g = ckt.net_of(d.terms['g'])
            if g:
                gate_nets.add(g)
    trig = ckt.net_of(ev.trigger_pin) or ev.trigger_pin
    chain = [trig] + sorted(n for n in sel.path_nets if n in gate_nets and n != trig and n not in sel.outputs) \
        + list(sel.outputs)
    nodes = {}
    for n in chain:
        s = _save_node(ckt, n, sel.path_devices)
        if s:
            nodes[n] = s
    # neighbours: coupling from a chain net to a net that moves
    tot = defaultdict(float)
    cc = defaultdict(float)
    chain_set = set(nodes)
    for c in ckt.caps:
        a, b = ckt.net_of(c.n1) or c.n1, ckt.net_of(c.n2) or c.n2
        if a in chain_set:
            tot[a] += c.value
        if c.coupling and b in chain_set:
            tot[b] += c.value
        if not c.coupling or a == b:
            continue
        for v, o in ((a, b), (b, a)):
            if v in chain_set and v != trig and o != trig and states.get(o) is not None and states[o].toggles:
                cc[(v, o)] += c.value
    pairs = []
    for (v, o), val in sorted(cc.items(), key=lambda x: -x[1]):
        if val < min_frac * tot[v]:
            continue
        if o in chain_set and (o, v) in [(p['victim'], p['aggr']) for p in pairs]:
            continue                                   # the same pair seen from the other side
        node = nodes.get(o) or _save_node(ckt, o, kept_dev)
        if not node:
            continue
        pairs.append(dict(victim=v, aggr=o, cc=val, frac=val / tot[v] if tot[v] else 0.0,
                          kept=o in kept_nets, kind=states[o].kind, node=node))
        if len(pairs) >= max_nb:
            break
    for p in pairs:
        nodes.setdefault(p['aggr'], p['node'])
    keep_chain = [n for n in chain if n in nodes]
    cs = set(keep_chain)
    drivers = defaultdict(set)                          # net -> gate nets of the stage devices driving it
    for d in ckt.devices:
        if d.name not in sel.path_devices:
            continue
        g = ckt.net_of(d.terms['g'])
        for k in ('d', 's'):
            n = ckt.net_of(d.terms[k])
            if n in cs and g in cs and g != n:
                drivers[n].add(g)
    return dict(chain=keep_chain, nodes=nodes, pairs=pairs, drivers={k: sorted(v) for k, v in drivers.items()})


def saves(picked: dict, ports) -> List[str]:
    return [n if n in ports else f'XDUT.{n}' for n in picked['nodes'].values()]


def _wave(wf, picked, net, ports):
    n = picked['nodes'].get(net)
    if n is None:
        return None
    return wf.get(n if n in ports else f'XDUT.{n}')


def _crossings(t, v, th):
    out = []
    for i in range(1, len(t)):
        a, b = v[i - 1] - th, v[i] - th
        if a * b < 0 or (b == 0 and a != 0):
            f = a / (a - b) if a != b else 0.0
            out.append((t[i - 1] + f * (t[i] - t[i - 1]), v[i] > v[i - 1]))
    return out


def _at(t, v, x):
    for i in range(1, len(t)):
        if t[i] >= x:
            f = (x - t[i - 1]) / (t[i] - t[i - 1]) if t[i] != t[i - 1] else 0.0
            return v[i - 1] + f * (v[i] - v[i - 1])
    return v[-1]


def _poly(t, v, x0, x1, X, Y, n=400):
    """downsample (t, v) inside [x0, x1] to an SVG polyline through the mapping functions X, Y"""
    pts, step = [], max(1, len(t) // (n * 4))
    last = None
    for i in range(0, len(t), step):
        if t[i] < x0 or t[i] > x1:
            continue
        p = (round(X(t[i]), 1), round(Y(v[i]), 1))
        if p != last:
            pts.append(p)
            last = p
    return ' '.join(f'{a},{b}' for a, b in pts)


def waterfall(wf, picked, ev, ports, stage_of: Dict[str, str], moves: List[tuple], title: str,
              outputs=()) -> str:
    t = wf['time']
    lo, hi = ev.vss, ev.vdd
    mid = (lo + hi) / 2
    trig = picked['chain'][0]
    tv = _wave(wf, picked, trig, ports)
    tc = next((x for x, _ in _crossings(t, tv, mid) if x >= ev.t_trig - ev.tr), ev.t_trig) if tv else ev.t_trig
    rows = []
    for net in picked['chain']:
        v = _wave(wf, picked, net, ports)
        if v is None:
            continue
        xs = [(x, r) for x, r in _crossings(t, v, mid) if x >= tc - ev.tr]
        rows.append(dict(net=net, v=v, xs=xs, first=xs[0][0] if xs else None))
    rows.sort(key=lambda r: (r['first'] is None, r['first'] or 0))
    first = {r['net']: r['first'] for r in rows}
    drv = picked.get('drivers', {})
    for r in rows:                                     # the input that switched last before this net: its cause
        ins = [(first[g], g) for g in drv.get(r['net'], []) if first.get(g) is not None and r['first'] is not None
               and first[g] <= r['first']]
        r['from'] = max(ins)[1] if ins else None
    crit = set()
    outs = [r for r in rows if r['net'] in outputs and r['first'] is not None]
    if outs:                                           # walk back from the slowest output
        n = max(outs, key=lambda r: r['first'])['net']
        byname = {r['net']: r for r in rows}
        while n and n not in crit:
            crit.add(n)
            n = byname[n]['from'] if n in byname else None
    last_x = max([x for r in rows for x, _ in r['xs']] + [tc + 100e-12] + [m[1] for m in moves])
    x0, x1 = tc - 40e-12, min(ev.t_trig + ev.window, last_x + 80e-12)
    lab_w, num_w, plot_w, row_h, top = 210, 230, 600, 30, 74
    W = lab_w + plot_w + num_w + 20
    H = top + row_h * len(rows) + 30
    X = lambda x: lab_w + (x - x0) / (x1 - x0) * plot_w
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" {FONT}>',
         f'<rect width="{W}" height="{H}" fill="#fff"/>',
         f'<text x="10" y="20" font-size="14" font-weight="700" fill="{INK}">{escape(title)}</text>',
         f'<text x="10" y="36" font-size="11" fill="{MUTE}">full DSPF simulation · one row per path net, sorted by '
         f'its first 50 % crossing · blue = rising, orange = falling</text>',
         f'<text x="10" y="51" font-size="11" fill="{MUTE}">right: time after the trigger (+step from the input that '
         f'switched it) · bold with a bar = critical chain back from the slowest output</text>']
    span = x1 - x0
    tick = next((s for s in (5e-12, 10e-12, 20e-12, 50e-12, 100e-12, 200e-12, 500e-12, 1e-9, 2e-9, 5e-9, 10e-9,
                             20e-9, 50e-9, 100e-9, 200e-9, 500e-9, 1e-6) if span / s <= 10), span / 10)
    tlab = (lambda x: f'{x * 1e9:.3g} ns') if tick >= 1e-9 else (lambda x: f'{x * 1e12:.0f} ps')
    k = int((x0 - tc) / tick) - 1
    while True:
        x = tc + k * tick
        k += 1
        if x < x0:
            continue
        if x > x1:
            break
        o.append(f'<line x1="{X(x):.1f}" y1="{top - 6}" x2="{X(x):.1f}" y2="{H - 26}" stroke="{GRID}"/>')
        o.append(f'<text x="{X(x):.1f}" y="{H - 12}" font-size="10" fill="{MUTE}" text-anchor="middle">'
                 f'{tlab(x - tc)}</text>')
    for name, tm in moves:                               # input pins that move after the trigger
        if x0 <= tm <= x1:
            o.append(f'<line x1="{X(tm):.1f}" y1="{top - 10}" x2="{X(tm):.1f}" y2="{H - 26}" stroke="{RED}" '
                     f'stroke-dasharray="5 3" stroke-width="1.5"><title>{escape(name)} moves at {tm * 1e9:.3f} ns'
                     f'</title></line>')
            o.append(f'<text x="{X(tm) + 3:.1f}" y="{top - 12}" font-size="10" fill="{RED}">{escape(name)} moves</text>')
    for i, r in enumerate(rows):
        y0 = top + i * row_h
        Y = lambda v, y0=y0: y0 + row_h - 6 - (v - lo) / (hi - lo) * (row_h - 12)
        if i % 2:
            o.append(f'<rect x="0" y="{y0}" width="{W}" height="{row_h}" fill="#f7f8fa"/>')
        st = stage_of.get(r['net'].upper(), '')
        lab = r['net'] if len(r['net']) <= 24 else r['net'][:23] + '…'
        cr = r['net'] in crit
        fw = ' font-weight="700"' if cr else ''
        if cr:
            o.append(f'<rect x="0" y="{y0 + 3}" width="4" height="{row_h - 6}" fill="{INK}"/>')
        o.append(f'<text x="10" y="{y0 + row_h / 2 + 4}" font-size="11" fill="{INK}"'
                 f'{fw}>{escape(lab)}<title>{escape(r["net"])}</title></text>')
        if st:
            o.append(f'<text x="{lab_w - 8}" y="{y0 + row_h / 2 + 4}" font-size="10" fill="{MUTE}" '
                     f'text-anchor="end">{escape(st)}</text>')
        rising = r['xs'][0][1] if r['xs'] else r['v'][-1] > r['v'][0]
        col = BLUE if rising else ORANGE
        o.append(f'<polyline points="{_poly(t, r["v"], x0, x1, X, Y)}" fill="none" stroke="{col}" stroke-width="2"/>')
        for j, (x, rr) in enumerate(r['xs']):
            if x0 <= x <= x1:
                o.append(f'<circle cx="{X(x):.1f}" cy="{Y(mid):.1f}" r="{4 if j == 0 else 3}" fill="#fff" '
                         f'stroke="{BLUE if rr else ORANGE}" stroke-width="2"><title>{escape(r["net"])} '
                         f'{"rises" if rr else "falls"} through 50 % at {(x - tc) * 1e12:.1f} ps</title></circle>')
        if r['first'] is not None:
            a = (r['first'] - tc) * 1e12
            src = r.get('from')
            d = '' if src is None else f' (+{a - (first[src] - tc) * 1e12:.1f} from {src if len(src) <= 12 else src[:11] + "…"})'
            extra = f' ×{len(r["xs"])}' if len(r['xs']) > 1 else ''
            o.append(f'<text x="{lab_w + plot_w + 10}" y="{y0 + row_h / 2 + 4}" font-size="11" fill="{INK}"'
                     f'{fw}>{a:.1f} ps<tspan fill="{MUTE}" font-weight="400">{escape(d)}'
                     f'</tspan><tspan fill="{RED}">{extra}</tspan></text>')
        else:
            o.append(f'<text x="{lab_w + plot_w + 10}" y="{y0 + row_h / 2 + 4}" font-size="11" fill="{MUTE}">'
                     f'no 50 % crossing</text>')
    o.append('</svg>')
    return '\n'.join(o)


def neighbours(wf, picked, ev, ports, title: str) -> tuple:
    """-> (svg or '', rows for a table)"""
    t = wf['time']
    lo, hi = ev.vss, ev.vdd
    sw = hi - lo
    panels, rows = [], []
    for p in picked['pairs']:
        vv, va = _wave(wf, picked, p['victim'], ports), _wave(wf, picked, p['aggr'], ports)
        if vv is None or va is None:
            continue
        a = next((x for x, _ in _crossings(t, vv, lo + 0.1 * sw) if x >= ev.t_trig - ev.tr), None)
        b = next((x for x, _ in _crossings(t, vv, lo + 0.9 * sw) if x >= ev.t_trig - ev.tr), None)
        if a is not None and b is not None and b < a:
            a, b = b, a
        if a is None or b is None:
            dvv = dva = k = None
        else:
            dvv = _at(t, vv, b) - _at(t, vv, a)
            dva = _at(t, va, b) - _at(t, va, a)
            k = max(0.0, min(2.0, 1 - dva / dvv)) if abs(dvv) > 1e-9 else None
        p.update(t10=a, t90=b, dvv=dvv, dva=dva, k=k)
        panels.append((p, vv, va))
        rows.append([p['victim'], p['aggr'], f"{p['cc'] * 1e15:.3f} fF", f"{100 * p['frac']:.1f} %",
                     'kept as Cc (exact)' if p['kept'] else 'grounded ×1 (Miller 1)',
                     '' if dva is None else f'{dva * 1e3:+.0f} / {dvv * 1e3:+.0f} mV',
                     '' if k is None else f'{k:.2f}'])
    if not panels:
        return '', rows
    pw, ph, gap, cols = 330, 120, 16, 3
    W = cols * pw + (cols - 1) * gap + 20
    nrow = (len(panels) + cols - 1) // cols
    H = 50 + nrow * (ph + 52)
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" {FONT}>',
         f'<rect width="{W}" height="{H}" fill="#fff"/>',
         f'<text x="10" y="20" font-size="14" font-weight="700" fill="{INK}">{escape(title)}</text>',
         f'<text x="10" y="38" font-size="11" fill="{MUTE}">blue = path net (victim), orange = coupled net that '
         f'moves (aggressor); gray band = the victim\'s 10–90 % edge; k = 1 − ΔV_aggr / ΔV_victim over that band '
         f'(information only)</text>']
    for i, (p, vv, va) in enumerate(panels):
        cx, cy = 10 + (i % cols) * (pw + gap), 50 + (i // cols) * (ph + 52)
        ends = [x for x in (p['t10'], p['t90']) if x is not None]
        xa = [x for x, _ in _crossings(t, va, lo + 0.5 * sw)]
        c = (sum(ends) / len(ends)) if ends else ev.t_trig
        half = max(80e-12, 2.5 * abs(p['t90'] - p['t10']) if len(ends) == 2 else 80e-12)
        if xa:
            near = min(xa, key=lambda x: abs(x - c))
            if abs(near - c) < 400e-12:
                half = max(half, abs(near - c) + 40e-12)
        x0, x1 = c - half, c + half
        X = lambda x, cx=cx, x0=x0, x1=x1: cx + 6 + (x - x0) / (x1 - x0) * (pw - 12)
        Y = lambda v, cy=cy: cy + 24 + (1 - (v - lo) / sw) * (ph - 34)
        o.append(f'<rect x="{cx}" y="{cy}" width="{pw}" height="{ph + 40}" rx="6" fill="#fff" stroke="{GRID}"/>')
        if len(ends) == 2:
            o.append(f'<rect x="{X(p["t10"]):.1f}" y="{cy + 22}" width="{max(1, X(p["t90"]) - X(p["t10"])):.1f}" '
                     f'height="{ph - 30}" fill="#eceef2"/>')
        o.append(f'<line x1="{cx + 6}" y1="{Y(lo):.1f}" x2="{cx + pw - 6}" y2="{Y(lo):.1f}" stroke="{AXIS}"/>')
        o.append(f'<polyline points="{_poly(t, va, x0, x1, X, Y)}" fill="none" stroke="{ORANGE}" stroke-width="2"/>')
        o.append(f'<polyline points="{_poly(t, vv, x0, x1, X, Y)}" fill="none" stroke="{BLUE}" stroke-width="2"/>')
        vic = p['victim'] if len(p['victim']) <= 20 else p['victim'][:19] + '…'
        agg = p['aggr'] if len(p['aggr']) <= 20 else p['aggr'][:19] + '…'
        o.append(f'<text x="{cx + 8}" y="{cy + 15}" font-size="11" fill="{INK}"><tspan fill="{BLUE}" '
                 f'font-weight="700">{escape(vic)}</tspan> ← <tspan fill="{ORANGE}" font-weight="700">'
                 f'{escape(agg)}</tspan><title>{escape(p["victim"])} ← {escape(p["aggr"])}</title></text>')
        how = 'kept as Cc' if p['kept'] else 'grounded ×1'
        ktxt = '' if p['k'] is None else f' · k {p["k"]:.2f}'
        o.append(f'<text x="{cx + 8}" y="{cy + ph + 6}" font-size="10" fill="{MUTE}">Cc {p["cc"] * 1e15:.3f} fF '
                 f'({100 * p["frac"]:.1f} % of victim C) · {how}{ktxt}</text>')
        o.append(f'<text x="{cx + 8}" y="{cy + ph + 20}" font-size="10" fill="{MUTE}">window {(x1 - x0) * 1e12:.0f} ps '
                 f'around the victim edge</text>')
    o.append('</svg>')
    return '\n'.join(o), rows
