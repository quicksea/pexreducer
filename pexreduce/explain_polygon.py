# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""explain --mode polygon: the selected segment at the polygon level (one R per layer shape, with position).

  chain  : the shapes from the driver pin to the path receiver pin (least-resistance path), each with layer, R,
           length, bbox and the C on its far node; side shapes and coupling summarised.
  mapping: each reduced R / C of the net broken down by polygon shape (instead of by layer).
  drawing: <out>/segment_stageK_polygon.txt (chain) and _layout.svg (the net's shapes at their real x/y,
           coloured by layer, chain shapes outlined, driver / receiver pins marked).
"""
from __future__ import annotations
import heapq
import zlib
from collections import defaultdict
from pathlib import Path
from typing import Dict, List

from . import path as P
from .reduce import polygon

_COL = {'M1': '#1f77b4', 'M2': '#2ca02c', 'M3': '#d62728', 'M4': '#9467bd', 'M5': '#8c564b', 'M6': '#e377c2',
        'GATE_1': '#ff7f0e', 'LIG': '#bcbd22', 'LISD': '#17becf', 'N_SRC_DRN': '#7f7f7f', 'P_SRC_DRN': '#aaaaaa'}


def _color(lay: str) -> str:
    c = _COL.get(lay.upper())
    if c:
        return c
    h = zlib.crc32(lay.encode()) & 0xffffff
    return f'#{(h | 0x404040) & 0xdfdfdf:06x}'


class PolyView:
    def __init__(self, ctx):
        self.ctx = ctx
        self.pg = getattr(ctx, 'pg', None) or polygon.build(P.cut(ctx.ckt, ctx.sel, ctx.ev))
        self.r_of = {}                                       # original R -> polygon R
        for r in self.pg.res:
            for o in r.meta['orig']:
                self.r_of[o] = r.name
        self.c_of = defaultdict(list)                        # original C -> [(polygon cap, fraction)]
        for c in self.pg.caps:
            for o, w in self.pg.prov.get(c.name, []):
                ov = ctx.orig_c[o].value if o in ctx.orig_c else 0
                self.c_of[o].append((c.name, w / ov if ov else 0))
        self.res = {r.name: r for r in self.pg.res}
        self.caps = {c.name: c for c in self.pg.caps}
        self.adj = defaultdict(list)
        for r in self.pg.res:
            self.adj[r.n1].append((r.n2, r))
            self.adj[r.n2].append((r.n1, r))
        self.gname = {c.n1: c.name for c in self.pg.caps if not c.coupling}
        self.gcap = defaultdict(float)
        self.ccap = defaultdict(lambda: defaultdict(float))
        for c in self.pg.caps:
            if not c.coupling:
                self.gcap[c.n1] += c.value
            else:
                for a, b in ((c.n1, c.n2), (c.n2, c.n1)):
                    self.ccap[a][self.pg.net_of(b) or b] += c.value

    # ---------------------------------------------------------------- geometry of a segment
    def _pins(self, net, ref, recv):
        """nodes of `net` that are this pin: instance terminals (driver: d/s, receiver: g) or the port"""
        nodes = [n for n, nd in self.pg.nodes.items() if nd.net.upper() == net.upper()]
        ref = ref.replace('port ', '')
        if '.' not in ref:
            return [n for n in nodes if self.pg.nodes[n].kind == 'port'] or nodes[:1]
        inst = ref.split('.')[0].upper()
        hit = [n for n in nodes if (self.pg.nodes[n].inst or '').upper().startswith(inst + '/')
               and (self.pg.nodes[n].term or '') in (('g',) if recv else ('d', 's'))]
        if not hit:                                       # device terminals were moved to their device names
            for d in self.pg.devices:
                if d.name.upper().startswith(inst + '/'):
                    for t, n in d.terms.items():
                        if (t == 'g') == recv and n in self.pg.nodes and self.pg.nodes[n].net.upper() == net.upper():
                            hit.append(n)
        return hit

    def chain(self, seg):
        src = self._pins(seg['net'], seg['driver'], False)
        dst = set(self._pins(seg['net'], seg['receivers'][0], True)) if seg['receivers'] else set()
        dist, prev = {}, {}
        pq = [(0.0, n) for n in src]
        for n in src:
            dist[n] = 0.0
        end = None
        while pq:
            d, n = heapq.heappop(pq)
            if d > dist.get(n, 1e99):
                continue
            if n in dst:
                end = n
                break
            for m, r in self.adj[n]:
                nd = d + r.value
                if nd < dist.get(m, 1e99):
                    dist[m] = nd
                    prev[m] = (n, r)
                    heapq.heappush(pq, (nd, m))
        if end is None:
            return src[:1], [], src, dst
        nodes, rs = [end], []
        while end in prev:
            end, r = prev[end]
            nodes.append(end)
            rs.append(r)
        return nodes[::-1], rs[::-1], src, dst

    def net_shapes(self, net):
        return [r for r in self.pg.res if (self.pg.net_of(r.n1) or '').upper() == net.upper()]

    def node_label(self, n):
        rs = [r for _, r in self.adj[n]]
        nd = self.pg.nodes.get(n)
        tag = f'{nd.inst}:{nd.term}' if nd is not None and nd.inst else n
        return tag + (' (end of ' + ', '.join(r.name.split('_', 2)[-1] for r in rs[:3]) + ')' if rs else '')

    # ---------------------------------------------------------------- reduced element -> shapes
    def breakdown(self, name):
        kind, val, contrib = self.ctx.contributors(name)
        agg = defaultdict(float)
        if kind == 'R':
            for o, w, _ in contrib:
                agg[self.r_of.get(o, '(removed: dangling)')] += w
        else:
            for o, w, _ in contrib:
                for pc, f in self.c_of.get(o, [('?', 1.0)]):
                    c = self.caps.get(pc)
                    key = 'at ' + (self.node_label(c.n1) if c is not None else '?')
                    agg[key] += w * f
        return kind, val, sorted(agg.items(), key=lambda kv: -kv[1])


def _f(v):
    return f'{v * 1e15:.4f} fF'


def report(ctx, seg, out_dir, names=None) -> str:
    pv = _PV.get(id(ctx)) or PolyView(ctx)
    _PV[id(ctx)] = pv
    nodes, rs, src, dst = pv.chain(seg)
    net = seg['net']
    shapes = pv.net_shapes(net)
    L = [f"segment {seg['ids'][0] if seg['ids'] else net}  (stage {seg['stage']})  POLYGON level",
         f"net {net}: {len(shapes)} shapes, R total {sum(r.value for r in shapes):.1f} ohm, ground C "
         f"{_f(sum(pv.gcap[n] for n in pv.pg.nodes if pv.pg.nodes[n].net.upper() == net))}; "
         f"chain driver -> receiver: {len(rs)} shapes, {sum(r.value for r in rs):.1f} ohm",
         '(the chain is ONE physical path, the least-resistance one to one receiver terminal; the reduced R is the'
         ' effective R with parallel fingers/branches, so it can be smaller)', '']
    L.append(f"{seg['driver']}  ({len(src)} driver terminal node(s))")
    cum = 0.0
    for k, r in enumerate(rs):
        cum += r.value
        b = r.meta.get('bbox')
        bb = f'[{b[0]:.3f},{b[1]:.3f} .. {b[2]:.3f},{b[3]:.3f}]' if b else ''
        far = nodes[k + 1]
        cc = sum(pv.ccap[far].values())
        side = [m for m, rr in pv.adj[far] if rr is not r and (k + 1 >= len(rs) or rr is not rs[k + 1])]
        par = f" x{r.meta['nparallel']}" if r.meta.get('nparallel') else ''
        L.append(f"  │ {r.name:28s} {r.layer:10s} {r.value:8.2f} ohm  len~{r.meta.get('run', 0):.3f}um{par}  {bb}")
        L.append(f"  ┼ node {pv.node_label(far)[:52]:52s} C {_f(pv.gcap[far])}"
                 + (f" ({pv.gname[far]})" if far in pv.gname else '')
                 + (f"  Cc {_f(cc)}" if cc else '') + (f"  +{len(side)} side shape(s)" if side else '')
                 + f"   ΣR {cum:.1f}")
    L.append(f"{seg['receivers'][0] if seg['receivers'] else ''}")
    on = {r.name for r in rs}
    off = [r for r in shapes if r.name not in on]
    L += ['', f'side shapes (not on the chain): {len(off)}, R {sum(r.value for r in off):.1f} ohm; by layer: '
          + ', '.join(f'{l} {n}' for l, n in sorted(_count(off).items(), key=lambda kv: -kv[1])[:6])]
    cc_net = defaultdict(float)
    for n, nd in pv.pg.nodes.items():
        if nd.net.upper() == net:
            for other, v in pv.ccap[n].items():
                cc_net[other] += v
    L.append('coupling to switching nets (polygon level): ' + ', '.join(
        f'{o} {_f(v)}' for o, v in sorted(cc_net.items(), key=lambda kv: -kv[1])[:5]))
    L += ['', 'reduced elements of the net, by polygon shape:']
    for name in (names or ctx.net_elements(net)):
        kind, val, agg = pv.breakdown(name)
        if kind == 'Cc':
            continue
        unit = (lambda v: f'{v:.2f} ohm') if kind == 'R' else _f
        L.append(f'  {name} ({kind}) = {unit(val)}')
        tot = sum(w for _, w in agg) or 1
        for k, w in agg[:6]:
            sh = pv.res.get(k)
            L.append(f'      {k[:70]:70s} {unit(w):>14s} {100 * w / tot:5.1f}%' + (f'  {sh.layer}' if sh else ''))
        if len(agg) > 6:
            L.append(f'      ... {len(agg) - 6} more')
    txt = '\n'.join(L)
    out = Path(out_dir) / f"segment_stage{seg['stage']}_polygon"
    out.parent.mkdir(parents=True, exist_ok=True)
    Path(str(out) + '.txt').write_text(txt + '\n')
    svg = layout_svg(pv, seg, shapes, on, src, dst, str(out) + '_layout.svg')
    sch = schematic_svg(pv, seg, nodes, rs, str(out) + '_schematic.svg')
    return txt + f'\n\npolygon chain: {out}.txt\nRC schematic:   {sch}\nlayout drawing: {svg}'


def marked(pv, seg, path, mark) -> str:
    """polygon chain drawing of a segment with what-if marks (changed shapes / caps, insert points)"""
    nodes, rs, src, dst = pv.chain(seg)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    return schematic_svg(pv, seg, nodes, rs, str(path), mark=mark)


SUMMARY_HEAD = ['stage', 'segment', 'shapes on net', 'R all shapes', 'chain shapes', 'chain R', 'chain top layer',
                'ground C']


def summary_row(ctx, seg) -> list:
    pv = _PV.get(id(ctx)) or PolyView(ctx)
    _PV[id(ctx)] = pv
    nodes, rs, src, dst = pv.chain(seg)
    net = seg['net']
    shapes = pv.net_shapes(net)
    by = defaultdict(float)
    for r in rs:
        by[r.layer] += r.value
    tot = sum(by.values()) or 1
    top = max(by.items(), key=lambda kv: kv[1]) if by else ('', 0)
    gc = sum(pv.gcap[n] for n in pv.pg.nodes if pv.pg.nodes[n].net.upper() == net)
    return [seg['stage'], seg['ids'][0] if seg['ids'] else net, len(shapes), f'{sum(r.value for r in shapes):.1f} ohm',
            len(rs), f'{sum(r.value for r in rs):.1f} ohm', f'{top[0]} {100 * top[1] / tot:.0f}%', _f(gc)]


_PV: dict = {}


def _count(rs):
    c = defaultdict(int)
    for r in rs:
        c[r.layer] += 1
    return c


def layout_svg(pv, seg, shapes, on, src, dst, path) -> str:
    """The net's shapes at their extracted x/y (um), coloured by layer; chain shapes outlined and labelled."""
    boxes = [(r, r.meta['bbox']) for r in shapes if r.meta.get('bbox')]
    pts = [pv.pg.nodes[n].xy for n in list(src) + list(dst) if pv.pg.nodes.get(n) and pv.pg.nodes[n].xy]
    if not boxes:
        return '(no geometry)'
    x0 = min([b[0] for _, b in boxes] + [p[0] for p in pts]); x1 = max([b[2] for _, b in boxes] + [p[0] for p in pts])
    y0 = min([b[1] for _, b in boxes] + [p[1] for p in pts]); y1 = max([b[3] for _, b in boxes] + [p[1] for p in pts])
    W = 1100.0
    s = W / max(x1 - x0, 1e-3)
    s = min(s, 700.0 / max(y1 - y0, 1e-3))
    sy = max(s, 360.0 / max(y1 - y0, 1e-3))              # long thin nets: stretch y (noted in the drawing)
    pad, top = 40, 110
    X = lambda x: pad + (x - x0) * s
    Y = lambda y: top + (y1 - y) * sy                    # layout y up
    nl = len({r.layer for r, _ in boxes})
    w, h = max(pad * 2 + (x1 - x0) * s + 260, 760), max(top + (y1 - y0) * sy + 80, top + 18 * nl + 60)
    el = [f'<text x="{pad}" y="24" font-size="15" font-family="sans-serif">segment '
          f"{seg['ids'][0] if seg['ids'] else seg['net']}: polygon shapes at layout position (um)</text>",
          f'<text x="{pad}" y="42" font-size="12" font-family="sans-serif">outlined + labelled: chain shapes (layer R); '
          f'faint: side shapes</text>',
          f'<text x="{pad}" y="58" font-size="12" font-family="sans-serif">● driver terminal   ◆ receiver terminal(s)</text>']
    order = sorted(boxes, key=lambda rb: (rb[0].name in on, rb[0].layer))
    for r, b in order:
        bw, bh = max((b[2] - b[0]) * s, 2), max((b[3] - b[1]) * sy, 2)
        chain = r.name in on
        el.append(f'<rect x="{X(b[0]):.1f}" y="{Y(b[3]):.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="{_color(r.layer)}" '
                  f'fill-opacity="{0.75 if chain else 0.25}" stroke="{"black" if chain else "none"}" stroke-width="1.2">'
                  f'<title>{r.name}  {r.layer}  {r.value:.2f} ohm</title></rect>')
    k = 0
    for r, b in boxes:                                    # labels for chain shapes, staggered
        if r.name in on:
            cx, cy = X((b[0] + b[2]) / 2), Y((b[1] + b[3]) / 2)
            el.append(f'<text x="{cx:.1f}" y="{cy - 6 - 11 * (k % 3):.1f}" font-size="10" text-anchor="middle" '
                      f'font-family="sans-serif">{r.layer} {r.value:.0f}Ω</text>')
            k += 1
    for n in src:
        xy = pv.pg.nodes[n].xy if n in pv.pg.nodes else None
        if xy:
            el.append(f'<circle cx="{X(xy[0]):.1f}" cy="{Y(xy[1]):.1f}" r="5" fill="black"/>')
    for n in dst:
        xy = pv.pg.nodes[n].xy if n in pv.pg.nodes else None
        if xy:
            xx, yy = X(xy[0]), Y(xy[1])
            el.append(f'<path d="M{xx:.1f},{yy - 6:.1f} L{xx + 6:.1f},{yy:.1f} L{xx:.1f},{yy + 6:.1f} L{xx - 6:.1f},{yy:.1f} Z" fill="black"/>')
    lays = sorted({r.layer for r, _ in boxes})
    lx = pad * 2 + (x1 - x0) * s + 20
    for i, l in enumerate(lays):
        el.append(f'<rect x="{lx:.0f}" y="{top + 18 * i}" width="14" height="12" fill="{_color(l)}" fill-opacity="0.75"/>'
                  f'<text x="{lx + 20:.0f}" y="{top + 18 * i + 11}" font-size="12" font-family="sans-serif">{l}</text>')
    el.append(f'<text x="{pad}" y="{h - 20:.0f}" font-size="11" font-family="sans-serif">x {x0:.2f}..{x1:.2f} um, '
              f'y {y0:.2f}..{y1:.2f} um; scale {s:.0f} px/um' + (f' (y stretched x{sy / s:.0f})' if sy > s * 1.01 else '') + '</text>')
    Path(path).write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.0f}" height="{h:.0f}" '
                          f'viewBox="0 0 {w:.0f} {h:.0f}"><rect width="100%" height="100%" fill="white"/>'
                          + ''.join(el) + '</svg>\n')
    return path


def schematic_svg(pv, seg, nodes, rs, path, per_row=6, mark=None) -> str:
    """RC schematic of the polygon chain: driver -> R per shape -> receiver; node C to ground below each node;
    coupling and side shapes as notes. Rows wrap with continuation tags (A, B, ...). Placed by code: no router.
    Every node carries its name (blue, for --insert). mark: see emit/marks.py (what-if highlights)."""
    from .emit import marks as MK
    mark = mark or {}
    hl = mark.get('elems') or {}
    el = []
    T = lambda x, y, t, a='middle', s=11, c='black': el.append(
        f'<text x="{x:.0f}" y="{y:.0f}" text-anchor="{a}" font-size="{s}" fill="{c}" font-family="sans-serif">{t}</text>')
    Lw = lambda x1, y1, x2, y2: el.append(
        f'<line x1="{x1:.0f}" y1="{y1:.0f}" x2="{x2:.0f}" y2="{y2:.0f}" stroke="black" stroke-width="1.6"/>')
    dot = lambda x, y, f='black': el.append(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="3.5" fill="{f}" stroke="black"/>')
    SX, RY, X0 = 170, 200, 120
    T(20, 26, f"segment {seg['ids'][0] if seg['ids'] else seg['net']}: polygon-level RC chain "
              f"({len(rs)} shapes, ΣR {sum(r.value for r in rs):.1f} Ω)", 'start', 15)
    T(20, 46, 'one R per layer shape (name = net_layer_index); C: ground C on the node; Cc: coupling on the node '
              '(to switching nets); side: shapes branching off here; blue = node name (for --insert)', 'start', 11)
    pos = {nodes[0]: (X0, None)}
    on = {r.name for r in rs} | {pv.gname.get(n) for n in nodes}
    off = [n for n in hl if n not in on]
    hdr_notes = [f'{len(off)} changed element(s) are not on this chain (side shapes / other branches): '
                 + ', '.join(off[:5]) + (' ...' if len(off) > 5 else '')] if off else []
    hel, yh = MK.header(mark, [], 20, 68)
    Y0 = max(130, yh + 15 * (len(hdr_notes) + len(mark.get('par') or []) + len(mark.get('ser') or [])) + 80)
    rows = max(1, -(-len(rs) // per_row))
    for k, r in enumerate(rs):
        row, col = divmod(k, per_row)
        y = Y0 + row * RY
        x = X0 + col * SX
        if col == 0:
            if row == 0:
                el.append(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="4" fill="white" stroke="black"/>')
                T(x - 10, y + 4, seg['driver'], 'end', 12)
                el.append(MK.node_name(x, y, nodes[0]))
                pos[nodes[0]] = (x, y)
            else:
                T(x - 10, y + 4, f'→ {chr(64 + row)}', 'end', 13, '#b00')
        # resistor: lead, zigzag, lead (node at the right end)
        if r.name in hl:
            el.append(MK.elem_box(x + 44, y - 12, x + 126, y + 12))
            el.append(MK._t(x + 85, y + 36, hl[r.name], 10, 'middle'))
        Lw(x, y, x + 50, y)
        pts = ' '.join(f'{x + 50 + 7 * i:.0f},{y + (-6 if i % 2 else 6) if 0 < i < 10 else y:.0f}' for i in range(11))
        el.append(f'<polyline points="{pts}" fill="none" stroke="{_color(r.layer)}" stroke-width="2.2"/>')
        Lw(x + 120, y, x + SX, y)
        T(x + 85, y - 14, f"{r.name.split('_', 2)[-1]}", s=11)
        T(x + 85, y + 22, f'{r.value:.1f} Ω', s=11)
        n = nodes[k + 1]
        xn = x + SX
        last = k == len(rs) - 1
        c, cc = pv.gcap[n], sum(pv.ccap[n].values())
        side = [m for m, rr in pv.adj[n] if rr is not r and (last or rr is not rs[k + 1])]
        pos[n] = (xn, y)
        el.append(MK.node_name(xn, y, n))
        if c > 0 or cc > 0 or side:
            dot(xn, y)
        if c > 0:
            Lw(xn, y, xn, y + 40); Lw(xn - 11, y + 40, xn + 11, y + 40); Lw(xn - 11, y + 46, xn + 11, y + 46)
            Lw(xn, y + 46, xn, y + 62)
            for i, w in enumerate((10, 6, 2)):
                Lw(xn - w, y + 62 + 4 * i, xn + w, y + 62 + 4 * i)
            T(xn + 14, y + 47, f'{c * 1e15:.4f} fF', 'start', 10)
        notes = []
        if pv.gname.get(n) in hl:
            el.append(f'<circle cx="{xn:.0f}" cy="{y + 43:.0f}" r="13" fill="none" stroke="#d00" stroke-width="2"/>')
            notes.append((f'{pv.gname[n]} {hl[pv.gname[n]]}', '#d00'))
        if cc > 0:
            notes.append(f'Cc {cc * 1e15:.4f} fF')
        if side:
            notes.append(f'+{len(side)} side')
        for i, t in enumerate(notes):
            t, col_ = t if isinstance(t, tuple) else (t, '#555')
            T(xn + 14, y + 62 + 13 * i, t, 'start', 10, col_)
        if last:
            el.append(f'<circle cx="{xn + 30:.0f}" cy="{y:.0f}" r="4" fill="white" stroke="black"/>')
            Lw(xn, y, xn + 26, y)
            T(xn + 40, y + 4, seg['receivers'][0] if seg['receivers'] else '', 'start', 12)
        elif col == per_row - 1:
            T(xn + 8, y + 4, f'{chr(65 + row)} →', 'start', 13, '#b00')
    mel, mnotes = MK.draw(pos, mark)
    hel2, _ = MK.header({}, hdr_notes + mnotes, 20, yh)
    el += hel + hel2 + mel
    w = X0 + per_row * SX + 200
    h = Y0 + rows * RY
    Path(path).write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
                          f'<rect width="100%" height="100%" fill="white"/>{"".join(el)}</svg>\n')
    return path


def canvas(ctx, seg, out_dir, log=print):
    """--canvas in polygon mode: the shape chain as an Analog Canvas document (one R per shape)."""
    from .explain import canvas_chain
    pv = PolyView(ctx)
    nodes, rs, _, _ = pv.chain(seg)
    R = [(r.name.split('_', 2)[-1], r.value, '') for r in rs]
    C = []
    for n in nodes:
        cc = sum(pv.ccap[n].values())
        C.append((pv.gcap[n], f'Cc {cc * 1e15:.4f}f' if cc else '') if pv.gcap[n] > 0 else None)
    return canvas_chain(out_dir, f"segment_stage{seg['stage']}_polygon_canvas",
                        f"segment {seg['ids'][0] if seg['ids'] else seg['net']} (stage {seg['stage']}) polygon level",
                        seg['driver'], seg['receivers'][0] if seg['receivers'] else '', R, C, log)
