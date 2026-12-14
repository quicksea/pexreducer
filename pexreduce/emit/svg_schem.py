# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Schematic drawings as plain SVG + HTML (default; no Analog Canvas, no Node, no router).

Every line is placed by this code, so a drawing can never be mis-wired or refused:
  * placement: columns by logic level from the trigger (or the inputs), barycenter order inside a column;
  * each net leaves its driver on a horizontal stub that carries the net name, the stage tag [sK] and, for a
    reduced netlist, the RC block (resistor symbol, R / C / Cc values);
  * receivers in the next column: one vertical trunk per net, in its own lane of the gap;
  * any other receiver (further away, same column, feedback) or a would-be overlap: a net-name label at the pin;
    a driver stub with no wire leaving it ends in an off-sheet connector that names its receivers ("to XPH6.A ...");
  * tied inputs: a grey label (VDD / VSS / port name) at the pin.
Hierarchy: index.html (top drawing, segment table, cell list) -> one transistor-level SVG per cell instance.
Model (cells, levels, RC blocks) is shared with the canvas drawer (canvas_gate); canvas_cli is never imported.
"""
from __future__ import annotations
import html
import json
from collections import defaultdict
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import canvas_gate as M          # model only: Cell, collect, levels, from_cdl (pure Python)

E = html.escape
FONT = 'font-family="sans-serif"'


# ------------------------------------------------------------------ cell geometry
def _shape(c) -> str:
    m = c.master.upper()
    for key, s in (('NAND', 'nand'), ('NOR', 'nor'), ('XNOR', 'xnor'), ('XOR', 'xor'), ('AND', 'and'),
                   ('INV', 'inv'), ('BUF', 'buf')):
        if key in m and not m.startswith('DFF') and not m.startswith('DLL') and not m.startswith('DHL'):
            return s
    return 'box'


def _pins(c) -> Tuple[List[str], List[str]]:
    """input-side pins (ins + tied, in CDL pin order of the symbol map) and outputs"""
    order = list(c.pmap)
    ins = [p for p in order if p in c.ins or p in c.tied]
    outs = [p for p in order if p in c.outs]
    return ins, outs


def _geom(c):
    """-> (w, h, {pin: (dx, dy)}) relative to the cell's top-left corner"""
    ins, outs = _pins(c)
    shape = _shape(c)
    w = 70 if shape == 'box' else 56
    n = max(len(ins), len(outs), 1)
    pp = 32 if getattr(c, 'block', '') else 24       # a block box: room for a net's name + RC lines at every pin
    h = max(40, pp * n + 16)
    pin = {}
    for k, p in enumerate(ins):
        pin[p] = (0, h / 2 + (k - (len(ins) - 1) / 2) * pp)
    for k, p in enumerate(outs):
        pin[p] = (w + (8 if shape in ('inv', 'nand', 'nor', 'xnor') else 0), h / 2 + (k - (len(outs) - 1) / 2) * pp)
    return w, h, pin


def _draw_cell(c, x, y, el, href=None, disp=None):
    w, h, pin = _geom(c)
    shape = _shape(c)
    s = 'fill="#fff" stroke="#000" stroke-width="1.6"'
    g = []
    if shape in ('inv', 'buf'):
        g.append(f'<path d="M{x},{y + 4} L{x + w},{y + h / 2} L{x},{y + h - 4} Z" {s}/>')
    elif shape in ('and', 'nand'):
        g.append(f'<path d="M{x},{y} L{x + w / 2},{y} A{w / 2},{h / 2} 0 0 1 {x + w / 2},{y + h} L{x},{y + h} Z" {s}/>')
    elif shape in ('nor', 'xor', 'xnor'):
        g.append(f'<path d="M{x},{y} Q{x + w * 0.65},{y} {x + w},{y + h / 2} Q{x + w * 0.65},{y + h} {x},{y + h} '
                 f'Q{x + 14},{y + h / 2} {x},{y} Z" {s}/>')
        if shape in ('xor', 'xnor'):
            g.append(f'<path d="M{x - 7},{y} Q{x + 7},{y + h / 2} {x - 7},{y + h}" fill="none" stroke="#000" stroke-width="1.6"/>')
    else:
        g.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" {s}/>')
        for p, (dx, dy) in pin.items():
            a = 'start' if dx == 0 else 'end'
            tx = x + 4 if dx == 0 else x + w - 4
            g.append(f'<text x="{tx}" y="{y + dy + 4}" font-size="10" text-anchor="{a}" {FONT}>{E(p)}</text>')
    if shape in ('inv', 'nand', 'nor', 'xnor'):
        g.append(f'<circle cx="{x + w + 4}" cy="{y + h / 2}" r="4" {s}/>')
    if shape != 'box':                                 # pin names next to the pins, small
        for p, (dx, dy) in pin.items():
            if dx == 0 and len(pin) > 2:
                g.append(f'<text x="{x + 5}" y="{y + dy - 3}" font-size="8" fill="#666" {FONT}>{E(p)}</text>')
    label = f'{disp(c.name) if disp else c.name} {c.master.split("_")[0]}' + (' (load)' if c.role == 'load' else '')
    g.append(f'<text x="{x + w / 2}" y="{y + h + 14}" font-size="11" text-anchor="middle" {FONT}>{E(label)}</text>')
    body = ''.join(g)
    if href:
        tip = f'{c.name}: open its page ({c.block})' if getattr(c, 'block', '') else f'{c.name}: open transistor level'
        body = f'<a href="{E(href)}"><title>{E(tip)}</title>{body}</a>'
    el.append(body)
    return w, h, pin


# ------------------------------------------------------------------ stage numbers (same order as explain --list)
def stages(cells, trigger) -> Dict[str, int]:
    """net -> stage: trigger net 0, then path cells sorted by (level, name), their output nets 1, 2, ..."""
    out = {trigger.upper(): 0} if trigger else {}
    path = sorted([c for c in cells.values() if c.role == 'path'], key=lambda c: (c.level, c.name))
    for k, c in enumerate(path, 1):
        for n in c.outs.values():
            out.setdefault(n, k)
    return out


# ------------------------------------------------------------------ the top drawing
def grid_of(cells) -> Optional[Dict[str, Tuple[int, int]]]:
    """a level that is a regular array of boxes (every instance a block named <stem><row>_<col>, one stem, at least
    2 x 2, each position once) -> {cell: (row, col)}; else None"""
    if not cells or not all(getattr(c, 'block', '') for c in cells.values()):
        return None
    pos, stems = {}, set()
    for name in cells:
        m = re.match(r'^(.*?)(\d+)_(\d+)$', name.rsplit('/', 1)[-1])
        if not m:
            return None
        stems.add(m.group(1).upper())
        pos[name] = (int(m.group(2)), int(m.group(3)))
    rows, cols = {r for r, _ in pos.values()}, {c for _, c in pos.values()}
    if len(stems) != 1 or len(rows) < 2 or len(cols) < 2 or len(set(pos.values())) != len(pos):
        return None
    return pos


def top_svg(cells, blocks, inputs, outputs, title: List[str], stage: Optional[Dict[str, int]] = None,
            href=None, highlight=None, disp=None, grid=None) -> Tuple[str, dict]:
    """highlight: {'cells': {name: note}, 'nets': {net: note}} -> red marks + notes (what-if / explain pages);
    disp: name shown for a net / cell / port (hierarchical pages: local names inside an instance);
    grid: {cell: (row, col)} (grid_of): the boxes placed as the array is (column = col, equal row pitch); a net
    to a box below in the same column is wired down through the gap under its driver"""
    D = disp or (lambda n: n)
    stage = stage or {}
    hl = highlight or {}
    hl_cells = {k.upper(): v for k, v in (hl.get('cells') or {}).items()}
    hl_nets = {k.upper(): v for k, v in (hl.get('nets') or {}).items()}

    def mark_text(x, y, s, anchor='start'):
        el.append(f'<text x="{x:.1f}" y="{y:.1f}" font-size="10" text-anchor="{anchor}" fill="#c00" '
                  f'font-weight="bold" {FONT}>{E(s)}</text>')
    el: List[str] = []
    texts: List[Tuple[float, float, float, float, str]] = []     # boxes for the overlap report

    def text(x, y, s, size=11, anchor='start', color='#000', weight='normal'):
        el.append(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" fill="{color}" '
                  f'font-weight="{weight}" {FONT}>{E(s)}</text>')
        w = 0.58 * size * len(s)
        x0 = x if anchor == 'start' else x - w / 2 if anchor == 'middle' else x - w
        texts.append((x0, y - size, x0 + w, y + 2, s))

    def line(pts, color='#000', width=1.6):
        el.append(f'<polyline points="{" ".join(f"{a:.1f},{b:.1f}" for a, b in pts)}" fill="none" '
                  f'stroke="{color}" stroke-width="{width}"/>')

    def dot(x, y):
        el.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="#000"/>')

    outs_up = {o.upper(): o for o in outputs}
    if grid:                                  # columns of the array (column 0 = the input ports)
        c0 = min(c for _, c in grid.values())
        for c in cells.values():
            c.level = grid[c.name][1] - c0 + 1
    maxlv = max([c.level for c in cells.values()] or [0])
    port_col = maxlv + 1
    # ---- driver info and receivers per net
    drv: Dict[str, Tuple] = {}               # net -> (kind, cell or port name, pin)
    for c in cells.values():
        for p, n in c.outs.items():
            drv[n] = ('cell', c, p)
    for p in inputs:
        drv.setdefault(p.upper(), ('port', p, None))
    rcv = defaultdict(list)                  # net -> [(cell, pin)] ; output ports as ('port', name)
    for c in cells.values():
        for p, n in c.ins.items():
            rcv[n].append((c, p))
    for n, o in outs_up.items():
        rcv[n].append(('port', o))
    cols = defaultdict(list)
    for c in cells.values():
        cols[c.level].append(c)
    geo = {c.name: _geom(c) for c in cells.values()}
    # ---- y placement: barycenter, aligned to the driving pin when possible
    ypin: Dict[str, float] = {}
    y_in = 100.0
    step = 32 if any(getattr(c, 'block', '') for c in cells.values()) else 60   # boxes: ports at the pin pitch
    for p in inputs:                                         # input ports: stacked; refined after cells
        ypin[p.upper()] = y_in
        y_in += step
    ypos_c = {}
    vert: Dict[str, list] = {}               # grid: net -> receivers (rcv entries) in the same column, rows below
    vk: Dict[str, int] = {}                  # grid: lane index of such a net at its driver
    uR: Dict[int, int] = defaultdict(int)    # grid: lanes per column
    hmax = max([g[1] for g in geo.values()] or [0])
    if grid:
        r0 = min(r for r, _ in grid.values())
        for c in sorted(cells.values(), key=lambda c: c.name):
            k = 0
            for p in _pins(c)[1]:
                n = c.outs.get(p)
                if n is None:
                    continue
                below = [t for t in rcv.get(n, []) if t[0] != 'port' and t[0].name in grid and
                         grid[t[0].name][1] == grid[c.name][1] and grid[t[0].name][0] > grid[c.name][0]]
                if below:
                    vert[n], vk[n] = below, k
                    k += 1
            uR[c.level] = max(uR[c.level], k)
        pitch = hmax + 70 + 9 * max(uR.values() or [0])
        for c in cells.values():
            w, h, pin = geo[c.name]
            y = 100.0 + (grid[c.name][0] - r0) * pitch
            ypos_c[c.name] = y
            for p, n in c.outs.items():
                ypin[n] = y + pin[p][1]
    for col in (() if grid else sorted(cols)):
        def bary(c):
            ys = [ypin[n] for n in c.ins.values() if n in ypin]
            return sum(ys) / len(ys) if ys else 1e9
        bottom = 90.0
        for c in sorted(cols[col], key=lambda c: (c.role != 'path', bary(c), c.name)):
            w, h, pin = geo[c.name]
            want = bary(c)
            ins, _ = _pins(c)
            if want < 1e8 and ins:                            # put the first driven input on its driver's y
                first = next((p for p in ins if p in c.ins and c.ins[p] in ypin), None)
                if first and getattr(c, 'block', ''):            # box: its first input on that driver's y
                    want = ypin[c.ins[first]]
                y = want - pin[first][1] if first else want - h / 2
            else:
                y = bottom
            y = max(y, bottom)
            ypos_c[c.name] = y
            bottom = y + h + 44
            for p, n in c.outs.items():
                ypin[n] = y + pin[p][1]
    def row_free(col, y):
        for c in cols.get(col, []):
            y0 = ypos_c[c.name]
            if y0 - 16 < y < y0 + geo[c.name][1] + 22:
                return False
        return True
    port_lv = {}
    for p in inputs:
        lv = [c.level for c, _ in rcv.get(p.upper(), []) if c != 'port']
        cand = max(0, min(lv) - 1) if lv else 0
        ry = [ypos_c[c.name] + geo[c.name][2][q][1] for c, q in rcv.get(p.upper(), []) if c != 'port']
        port_lv[p.upper()] = cand if cand == 0 or (ry and row_free(cand, min(ry))) else 0
    lvl_of = lambda d: port_lv[d[1].upper()] if d[0] == 'port' else d[1].level
    # ---- column widths

    def net_text(n):
        b = blocks.get(n)
        top = D(n) + (f' [s{stage[n]}]' if n in stage else '')
        bot = ''
        if b is not None and (b.r_path or b.c_near or b.c_far):
            bot = f'R {b.r_path:.0f}Ω  C {(b.c_near + b.c_far) * 1e15:.2f}f' + (f'  Cc {b.cc * 1e15:.2f}f' if b.cc else '')
        return top, bot

    stub = defaultdict(lambda: 60.0)          # column -> stub length (driver side)
    lab = defaultdict(lambda: 30.0)           # column -> label zone (receiver side)
    for n, d in drv.items():
        col = lvl_of(d)
        t, bt = net_text(n)
        stub[col] = max(stub[col], 0.6 * 11 * max(len(t), len(bt)) + 30)
    for c in cells.values():
        for p, n in list(c.ins.items()) + list(c.tied.items()):
            lab[c.level] = max(lab[c.level], 0.6 * 10 * len(D(n)) + 30)
    lab[port_col] = max([lab[port_col]] + [0.6 * 10 * len(D(o)) + 30 for o in outs_up.values()])
    lab[0] = max([lab[0]] + [0.6 * 11 * len(D(p)) - 10 for p in inputs])     # input port names left of column 0
    lanes = defaultdict(list)                  # gap after column -> nets with a trunk
    trunk_rx = {}
    for n, d in drv.items():
        col = lvl_of(d)
        adj = [r for r in rcv.get(n, []) if (r[0] == 'port' and port_col == col + 1) or
               (r[0] != 'port' and r[0].level == col + 1)]
        if adj:
            lanes[col].append(n)
            trunk_rx[n] = adj
    colx: Dict[int, float] = {}
    x = 40.0
    for col in range(0, port_col + 1):
        colx[col] = x + 7 * uR.get(col, 0) + lab[col] + (40 if col == 0 else 0)     # grid: down lanes left of it
        cw = max([geo[c.name][0] + 8 for c in cols.get(col, [])] or [16])
        x = colx[col] + cw + stub[col] + 14 * len(lanes[col]) + 9 * uR.get(col, 0) + 30
    width = x + 160
    pos = {c.name: (colx[c.level], ypos_c[c.name]) for c in cells.values()}
    height = max([pos[c][1] + geo[c][1] for c in pos] + [y_in]) + 140
    # input ports: on the y of their first receiver pin if free
    used = set()
    for p in inputs:
        rx = [(pos[c.name][1] + geo[c.name][2][q][1]) for c, q in rcv.get(p.upper(), []) if c != 'port' and c.name in pos]
        y = min(rx) if rx else ypin[p.upper()]
        while any(abs(y - u) < 20 for u in used):                # keep port names apart
            y += step
        used.add(round(y))
        ypin[p.upper()] = y
    # ---- header
    for k, t in enumerate(title):
        text(20, 24 + 18 * k, t, 13 if k == 0 else 11, weight='bold' if k == 0 else 'normal')
    # ---- cells
    pinxy = {}
    for c in cells.values():
        x0, y0 = pos[c.name]
        w, h, pin = _draw_cell(c, x0, y0, el, href(c) if href else None, D)
        for p, (dx, dy) in pin.items():
            pinxy[(c.name, p)] = (x0 + dx, y0 + dy)
        if c.name.upper() in hl_cells:
            el.append(f'<rect x="{x0 - 7:.1f}" y="{y0 - 7:.1f}" width="{w + 14:.1f}" height="{h + 30:.1f}" rx="8" '
                      f'fill="none" stroke="#e00" stroke-width="2.5" stroke-dasharray="6,3"/>')
            if hl_cells[c.name.upper()]:
                mark_text(x0 - 6, y0 - 11, hl_cells[c.name.upper()])
    # ---- input / output port symbols
    for p in inputs:
        y = ypin[p.upper()]
        xp = colx[port_lv[p.upper()]] + (0 if port_lv[p.upper()] == 0 else
                                          max([geo[c.name][0] + 8 for c in cols.get(port_lv[p.upper()], [])] or [16]))
        el.append(f'<path d="M{xp - 28},{y - 7} L{xp - 8},{y - 7} L{xp},{y} L{xp - 8},{y + 7} L{xp - 28},{y + 7} Z" '
                  f'fill="#eef" stroke="#000" stroke-width="1.2"/>')
        text(xp - 32, y + 4, D(p), 11, 'end', weight='bold')
        pinxy[('port', p.upper())] = (xp, y)
    # ---- nets
    horiz: List[Tuple[float, float, float, str]] = []         # (y, x1, x2, net) for collinear-overlap checks
    def label_at(x, y, n, color='#000', tied=False):
        line([(x - 22, y), (x, y)], '#888' if tied else '#000', 1.2)
        text(x - 25, y + 4, D(n), 10, 'end', color)
    lane_of = {}
    for col, ns in lanes.items():
        # grid: the wires to the next column go down by a pin or more, so the top driver takes the outer lane (its
        # turn is past the lower drivers' stubs, which sit on its receivers' y)
        ns.sort(key=lambda n: -_ydrv(n, drv, pinxy) if grid else _ydrv(n, drv, pinxy))
        for k, n in enumerate(ns):
            lane_of[n] = k
    for n, d in drv.items():
        el.append(f'<g data-net="{E(n)}">')               # one net's wires + labels (the GUI colours it by the run)
        col = lvl_of(d)
        xd, yd = pinxy[('port', n)] if d[0] == 'port' else pinxy[(d[1].name, d[2])]
        cw = max([geo[c.name][0] + 8 for c in cols.get(col, [])] or [16])
        x_se = colx[col] + cw + stub[col]                  # end of the driver stub
        t, bt = net_text(n)
        b = blocks.get(n)
        if b is not None and b.r_path > 0:                 # resistor symbol on the stub
            xr = x_se - 46
            line([(xd, yd), (xr, yd)])
            pts = [(xr + 3 * i, yd + (0 if i in (0, 10) else (-4 if i % 2 else 4))) for i in range(11)]
            el.append(f'<polyline class="rsym" points="{" ".join(f"{a:.1f},{b:.1f}" for a, b in pts)}" fill="none" '
                      f'stroke="#b00" stroke-width="1.6"/>')
            line([(xr + 30, yd), (x_se, yd)])
        else:
            line([(xd, yd), (x_se, yd)])
        if n.upper() in hl_nets:
            el.append(f'<polyline points="{xd:.1f},{yd:.1f} {x_se:.1f},{yd:.1f}" fill="none" stroke="#f66" '
                      f'stroke-opacity="0.45" stroke-width="9"/>')
            if hl_nets[n.upper()]:
                mark_text(xd + 6, yd + (26 if bt else 14), hl_nets[n.upper()])
        text(xd + 6, yd - 5, t, 10, color='#004' if n in stage else '#000', weight='bold' if n in stage else 'normal')
        if bt:
            text(xd + 6, yd + 13, bt, 9, color='#b00')
        horiz.append((yd, xd, x_se, n))
        done = set()
        if n in trunk_rx:
            xl = x_se + 9 * uR.get(col, 0) + 14 * (lane_of[n] + 1)     # grid: past the down lanes
            targets = []
            for r in trunk_rx[n]:
                if r[0] == 'port':
                    targets.append(('port', r[1], colx[port_col], _port_y(r[1], n, yd)))
                else:
                    px, py = pinxy[(r[0].name, r[1])]
                    targets.append(('cell', r, px, py))
            ys = [yd] + [t_[3] for t_ in targets]
            line([(x_se, yd), (xl, yd)])
            horiz.append((yd, x_se, xl, n))
            if max(ys) > min(ys):
                line([(xl, min(ys)), (xl, max(ys))])
            for kind, r, px, py in targets:
                line([(xl, py), (px, py)])
                horiz.append((py, xl, px, n))
                done.add(id(r) if kind == 'cell' else ('port', r))
            for yy in set(ys):                          # dot where 3 or more segments meet
                segs = ys.count(yy) + (yy > min(ys)) + (yy < max(ys))
                if segs >= 3:
                    dot(xl, yy)
        if n in vert and d[0] == 'cell':                  # grid: down the gap under the driver, into the left side
            k = vk[n]
            xr = x_se + 9 * (k + 1)                       # nearest the box: the next-column wires turn further out
            ych = ypos_c[d[1].name] + hmax + 24 + 9 * k
            for t_ in vert[n]:
                px, py = pinxy[(t_[0].name, t_[1])]
                xl = colx[t_[0].level] - lab[t_[0].level] - 6 - 7 * k
                line([(x_se, yd), (xr, yd), (xr, ych), (xl, ych), (xl, py), (px, py)])
                horiz.extend([(yd, x_se, xr, n), (ych, xl, xr, n), (py, xl, px, n)])
                done.add(id(t_))
        far = []                                           # receivers reached by a name label only
        for r in rcv.get(n, []):
            key = id(r) if r[0] != 'port' else ('port', r[1])
            if key in done:
                continue
            if r[0] == 'port':                             # output port far away: port symbol + label
                py = _port_y(r[1], n, yd)
                label_at(colx[port_col], py, n)
                far.append(D(r[1]))
            else:
                px, py = pinxy[(r[0].name, r[1])]
                label_at(px, py, n)
                far.append(f'{D(r[0].name)}.{r[1]}')
        if far and n not in trunk_rx:
            # no wire leaves this stub: end it with an off-sheet connector naming where the net goes, so it never
            # reads as floating (the receivers carry the net name at their pins)
            el.append(f'<path d="M{x_se:.1f},{yd - 5:.1f} L{x_se + 8:.1f},{yd - 5:.1f} L{x_se + 13:.1f},{yd:.1f} '
                      f'L{x_se + 8:.1f},{yd + 5:.1f} L{x_se:.1f},{yd + 5:.1f} Z" fill="#fff" stroke="#000" '
                      f'stroke-width="1.2"/>')
            dest = ' '.join(far[:2]) + (f' +{len(far) - 2}' if len(far) > 2 else '')
            text(x_se + 16, yd + 3, f'to {dest}', 9, color='#555')
        el.append('</g>')
    # output port symbols
    for n, o in outs_up.items():
        d = drv.get(n)
        yd = _port_y(o, n, pinxy[(d[1].name, d[2])][1] if d and d[0] == 'cell' else 0)
        xp = colx[port_col]
        el.append(f'<path d="M{xp},{yd - 7} L{xp + 20},{yd - 7} L{xp + 28},{yd} L{xp + 20},{yd + 7} L{xp},{yd + 7} Z" '
                  f'fill="#efe" stroke="#000" stroke-width="1.2"/>')
        text(xp + 32, yd + 4, D(o), 11, weight='bold')
    # tied inputs
    for c in cells.values():
        for p, tgt in c.tied.items():
            px, py = pinxy[(c.name, p)]
            label_at(px, py, tgt, '#777', tied=True)
    # ---- overlap report (text vs text, text vs cell body)
    bodies = [(pos[c][0], pos[c][1], pos[c][0] + geo[c][0], pos[c][1] + geo[c][1]) for c in pos]
    issues = []
    for i in range(len(texts)):
        a = texts[i]
        for j in range(i + 1, len(texts)):
            b = texts[j]
            if a[0] < b[2] - 1 and b[0] < a[2] - 1 and a[1] < b[3] - 1 and b[1] < a[3] - 1:
                issues.append(f'text/text: "{a[4]}" x "{b[4]}"')
        for bb in bodies:
            if a[0] < bb[2] - 1 and bb[0] < a[2] - 1 and a[1] < bb[3] - 1 and bb[1] < a[3] - 1:
                issues.append(f'text/cell: "{a[4]}"')
    for i in range(len(horiz)):                           # different nets drawn on the same line segment
        for j in range(i + 1, len(horiz)):
            a, b = horiz[i], horiz[j]
            if a[3] != b[3] and abs(a[0] - b[0]) < 0.5 and min(a[2], b[2]) - max(a[1], b[1]) > 1:
                issues.append(f'wire/wire: {a[3]} x {b[3]} at y={a[0]:.0f}')
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height:.0f}" '
           f'viewBox="0 0 {width:.0f} {height:.0f}"><rect width="100%" height="100%" fill="#fff"/>'
           + ''.join(el) + '</svg>\n')
    return svg, dict(cells=len(cells), issues=issues, width=width, height=height)


_PORT_Y: Dict[str, float] = {}


def _port_y(name, net, yd):
    """an output port's y: its driver's, moved down while another port's name is there"""
    if name not in _PORT_Y:
        y = yd
        while any(abs(y - u) < 20 for u in _PORT_Y.values()):
            y += 24
        _PORT_Y[name] = y
    return _PORT_Y[name]


def _ydrv(n, drv, pinxy):
    d = drv[n]
    return (pinxy[('port', n)] if d[0] == 'port' else pinxy[(d[1].name, d[2])])[1]


# ------------------------------------------------------------------ transistor level, one SVG per cell
def cell_svg(title: str, devices, local, caps=None) -> str:
    """PMOS row on top, NMOS row below; every terminal a short stub with its net name (no wiring)."""
    from .canvas_xtor import _group
    devs = _group(devices)
    order = lambda d: (local(d['d']), local(d['g']), d['name'])
    rows = [('pmos', sorted([d for d in devs if d['kind'] == 'pmos'], key=order)),
            ('nmos', sorted([d for d in devs if d['kind'] == 'nmos'], key=order))]
    el = [f'<text x="20" y="26" font-size="14" font-weight="bold" {FONT}>{E(title)}</text>',
          f'<text x="20" y="44" font-size="11" fill="#555" {FONT}>terminals carry their net names; '
          f'same name = same net. nfin per finger, xN = fingers</text>']
    W, ROW = 190, 190
    n = max([len(ds) for _, ds in rows] + [len(caps or [])] + [1])
    for r, (kind, ds) in enumerate(rows):
        y = 120 + r * ROW
        for k, d in enumerate(ds):
            x = 150 + k * W
            col = '#b00' if kind == 'pmos' else '#00b'
            el.append(f'<line x1="{x}" y1="{y - 22}" x2="{x}" y2="{y + 22}" stroke="#000" stroke-width="2.4"/>'
                      f'<line x1="{x - 7}" y1="{y - 16}" x2="{x - 7}" y2="{y + 16}" stroke="#000" stroke-width="1.6"/>')
            if kind == 'pmos':
                el.append(f'<circle cx="{x - 11}" cy="{y}" r="3.5" fill="#fff" stroke="#000"/>')
            top_t, bot_t = ('s', 'd') if kind == 'pmos' else ('d', 's')
            for t, (x1, y1, x2, y2, tx, ty, a) in {
                    top_t: (x, y - 16, x + 22, y - 16, x + 22, y - 40, 'middle'),
                    bot_t: (x, y + 16, x + 22, y + 16, x + 22, y + 52, 'middle'),
                    'g': (x - (14 if kind == 'pmos' else 7), y, x - 40, y, x - 44, y + 4, 'end'),
                    'b': (x, y, x + 28, y, x + 32, y + 4, 'start')}.items():
                if t in ('d', 's'):
                    el.append(f'<polyline points="{x1},{y1} {x2},{y1} {x2},{ty + (8 if ty < y else -14)}" fill="none" '
                              f'stroke="#000" stroke-width="1.4"/>')
                else:
                    el.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#000" stroke-width="1.4"/>')
                net = local(d[t])
                el.append(f'<text x="{tx}" y="{ty}" font-size="10" text-anchor="{a}" fill="{col if t != "b" else "#888"}" '
                          f'{FONT}>{E(net)}</text>')
            nf = d['params'].get('nfin') or d['params'].get('NFIN') or ''
            xm = f" x{d['m']}" if d['m'] > 1 else ''
            el.append(f'<text x="{x - 6}" y="{y + 72}" font-size="10" text-anchor="middle" {FONT}>'
                      f'{E(d["name"])} {kind} nfin={E(str(nf))}{xm}</text>')
    per = max(n if not caps else max(len(ds) for _, ds in rows), 6)
    for k, (node, val) in enumerate(caps or []):
        x, y = 150 + (k % per) * W, 120 + 2 * ROW + (k // per) * 90
        el.append(f'<line x1="{x}" y1="{y - 24}" x2="{x}" y2="{y - 4}" stroke="#000" stroke-width="1.4"/>'
                  f'<line x1="{x - 10}" y1="{y - 4}" x2="{x + 10}" y2="{y - 4}" stroke="#000" stroke-width="1.8"/>'
                  f'<line x1="{x - 10}" y1="{y + 2}" x2="{x + 10}" y2="{y + 2}" stroke="#000" stroke-width="1.8"/>'
                  f'<line x1="{x}" y1="{y + 2}" x2="{x}" y2="{y + 16}" stroke="#000" stroke-width="1.4"/>'
                  f'<line x1="{x - 8}" y1="{y + 16}" x2="{x + 8}" y2="{y + 16}" stroke="#000" stroke-width="1.4"/>'
                  f'<text x="{x}" y="{y - 28}" font-size="10" text-anchor="middle" {FONT}>{E(local(node))}</text>'
                  f'<text x="{x + 14}" y="{y + 4}" font-size="10" {FONT}>{val * 1e15:.3f} fF</text>')
    per_ = max(max(len(ds) for _, ds in rows), 6)
    w = 180 + max(max(len(ds) for _, ds in rows), min(len(caps or []), per_)) * W
    h = 120 + 2 * ROW + (90 * (-(-len(caps) // per_)) + 40 if caps else 0)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            f'<rect width="100%" height="100%" fill="#fff"/>' + ''.join(el) + '</svg>\n')


# ------------------------------------------------------------------ pages
def _safe(s):
    return ''.join(ch if ch.isalnum() or ch in '_-' else '_' for ch in s)


def _write(out_dir, cells, blocks, inputs, outputs, title, stage, specs, segments=None, notes=()) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    _PORT_Y.clear()
    href = (lambda c: f'cell_{_safe(c.name)}.svg') if specs else None
    svg, rep = top_svg(cells, blocks, inputs, outputs, title, stage, href=lambda c: href(c) if href and c.name in specs else None)
    (out / 'top.svg').write_text(svg)
    for inst, sp in (specs or {}).items():
        (out / f'cell_{_safe(inst)}.svg').write_text(cell_svg(sp['title'], sp['devices'], sp['local'], sp.get('caps')))
    rows = ''
    if segments:
        rows = ('<h2>Path segments</h2><table><tr><th>stage</th><th>segment id</th><th>R (Ω)</th><th>C (fF)</th>'
                '<th>Cc (fF)</th><th>explain</th></tr>' + ''.join(
                    f'<tr><td>{s["stage"]}</td><td><code>{E(s["id"])}</code></td><td>{s["r"]:.0f}</td>'
                    f'<td>{s["c"]:.3f}</td><td>{s["cc"]:.3f}</td><td><code>explain CONFIG --stage {s["stage"]}</code>'
                    f'</td></tr>' for s in segments) + '</table>')
    cl = ''
    if specs:
        cl = '<h2>Cells (transistor level)</h2><p>' + ' · '.join(
            f'<a href="cell_{_safe(i)}.svg">{E(i)}</a>' for i in sorted(specs)) + '</p>'
    issues = rep['issues']
    page = f"""<!doctype html><html><head><meta charset="utf-8"><title>{E(title[0][:80])}</title>
<style>body{{font-family:sans-serif;margin:16px}} table{{border-collapse:collapse;font-size:13px}}
td,th{{border:1px solid #ccc;padding:3px 8px;text-align:left}} .svg{{overflow:auto;border:1px solid #ddd}}
code{{font-size:12px}}</style></head><body>
<h1 style="font-size:18px">{E(title[0])}</h1>
{''.join(f'<p style="margin:2px 0;color:#444">{E(t)}</p>' for t in title[1:])}
{''.join(f'<p style="margin:2px 0;color:#444">{E(t)}</p>' for t in notes)}
<p style="color:#666;font-size:12px">Click a cell for its transistor level. Net labels at a pin mean "connected to
that net" (used for long, backward or crowded connections). [sK] = stage K of the event path, as in
<code>explain --list</code>. Drawing check: {len(issues)} overlap(s).</p>
<div class="svg">{svg}</div>{rows}{cl}</body></html>
"""
    (out / 'index.html').write_text(page)
    rep.update(index=str(out / 'index.html'), top=str(out / 'top.svg'), cell_pages=len(specs or {}))
    (out / 'report.json').write_text(json.dumps(dict(issues=issues, cells=rep['cells'],
                                                     cell_pages=rep['cell_pages']), indent=1))
    return rep


def _local_names(prefix: str, netmap: Dict[str, str]):
    """display names inside an instance: local names (prefix stripped); a port net shows 'PIN (net)'"""
    port_name = {}
    for pn, net in netmap.items():
        port_name.setdefault(net.upper(), pn)
    P = prefix.upper()

    def disp(n):
        u = n.upper()
        if u in port_name and port_name[u] != u:
            return f'{port_name[u]} ({n})'
        return n[len(prefix):] if prefix and u.startswith(P) else n
    return disp


def _write_hier(out_dir, cdl, leaf, blocks, inputs, outputs, title, stage, per='instance', segments=None,
                notes=()) -> dict:
    """hierarchical drawings, one page per level of the CDL hierarchy (same engine as the flat drawing):
    per='instance' (reduced netlist: each instance has its own parasitics): index.html = the top subckt's
    instances (blocks as boxes, RC on the top-level nets), inst_<path>.html for every block instance;
    per='definition' (pre-layout: instances of a subckt are identical): index.html = the top subckt,
    sub_<subckt>.html once per block subckt. A box links to its page; every page links back to its parent."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for f in list(out.glob('inst_*.html')) + list(out.glob('sub_*.html')) + list(out.glob('inst_*.svg')) + \
            list(out.glob('sub_*.svg')):
        f.unlink()                                       # pages of an earlier run
    memo: Dict[str, Dict[str, str]] = {}
    pages, issues, ncell, warns_all = [], [], 0, []
    page_of = (lambda c: f'inst_{_safe(c.name)}.html') if per == 'instance' else (lambda c: f'sub_{_safe(c.block)}.html')

    def one(master, prefix, netmap, ins, outs, fname, crumbs):
        nonlocal ncell
        cells, warns = M.level_cells(cdl, master, prefix, netmap, leaf if per == 'instance' else None)
        warns_all.extend(warns)
        M.levels_bfs(cells, ins)
        disp = _local_names(prefix, netmap)
        head = [title[0] if not prefix and per == 'instance' else
                (f'{prefix.rstrip("/")} ({master})' if per == 'instance' else f'subckt {master}'),
                f'{len(cells)} instances on this level: ' + ', '.join(x for x in (
                    f'{sum(1 for c in cells.values() if c.block)} blocks (boxes: click to open)'
                    if any(c.block for c in cells.values()) else '',
                    f'{sum(1 for c in cells.values() if not c.block)} cells'
                    if any(not c.block for c in cells.values()) else '') if x)]
        _PORT_Y.clear()
        svg, rep = top_svg(cells, blocks if per == 'instance' else {}, ins, outs, head, stage if per == 'instance' else {},
                           href=lambda c: page_of(c) if c.block else None, disp=disp, grid=grid_of(cells))
        stem = 'top' if fname == 'index.html' else fname[:-5]
        (out / f'{stem}.svg').write_text(svg)
        nav = ' / '.join(f'<a href="{E(f)}">{E(t)}</a>' for t, f in crumbs)
        issues.extend(rep['issues'])
        ncell += sum(1 for c in cells.values() if not c.block)
        pages.append((fname, head[0], len(cells)))
        return cells, svg, nav, rep, head

    def walk(master, prefix, netmap, ins, outs, fname, crumbs, depth=0):
        cells, svg, nav, rep, head = one(master, prefix, netmap, ins, outs, fname, crumbs)
        body.setdefault(fname, (svg, nav, rep, head))
        for c in sorted(cells.values(), key=lambda c: c.name):
            if not c.block or depth > 30:
                continue
            f = page_of(c)
            if per == 'definition' and any(f == x[0] for x in pages):
                continue
            d = M.block_ports(cdl, c.block, memo)
            pins = cdl.masters.get(c.block, [])
            if per == 'instance':
                nm = {p.upper(): (c.outs.get(p) or c.ins.get(p)) for p in pins if (c.outs.get(p) or c.ins.get(p))}
                nm.update({p.upper(): p.upper() for p in pins if p.upper() in M.SUP})
                cins = [c.ins[p] for p in pins if d.get(p) == 'in' and p in c.ins]
                couts = [c.outs[p] for p in pins if d.get(p) == 'out' and p in c.outs]
                walk(c.block, c.name + '/', nm, cins, couts, f, crumbs + [(c.name.rsplit('/', 1)[-1], f)], depth + 1)
            else:
                walk(c.block, '', {}, [p for p in pins if d.get(p) == 'in'], [p for p in pins if d.get(p) == 'out'],
                     f, crumbs + [(c.block, f)], depth + 1)
    body: Dict[str, tuple] = {}
    walk(cdl.top, '', {}, list(inputs), list(outputs), 'index.html', [(cdl.top, 'index.html')])
    css = ("body{font-family:sans-serif;margin:16px} table{border-collapse:collapse;font-size:13px} "
           "td,th{border:1px solid #ccc;padding:3px 8px;text-align:left} .svg{overflow:auto;border:1px solid #ddd} "
           "code{font-size:12px}")
    toc = ('<h2>Pages (CDL hierarchy)</h2><p>' + ' · '.join(
        f'<a href="{E(f)}">{E(t)}</a> ({n})' for f, t, n in pages) + '</p>') if len(pages) > 1 else ''
    rows = ''
    if segments:
        rows = ('<h2>Stages</h2><table><tr><th>stage</th><th>segment id</th><th>R (Ω)</th><th>C (fF)</th>'
                '<th>Cc (fF)</th></tr>' + ''.join(
                    f'<tr><td>{x["stage"]}</td><td><code>{E(x["id"])}</code></td><td>{x["r"]:.0f}</td>'
                    f'<td>{x["c"]:.3f}</td><td>{x["cc"]:.3f}</td></tr>' for x in segments[:2000]) + '</table>'
                + (f'<p>{len(segments) - 2000} more stages not listed.</p>' if len(segments) > 2000 else ''))
    what = ('reduced netlist, one page per instance (each instance has its own parasitics)' if per == 'instance'
            else 'pre-layout CDL, one page per subckt (its instances are identical)')
    for fname, (svg, nav, rep, head) in body.items():
        top = fname == 'index.html'
        page = f"""<!doctype html><html><head><meta charset="utf-8"><title>{E(head[0][:80])}</title>
<style>{css}</style></head><body>
<p style="font-size:13px">{nav}</p>
<h1 style="font-size:18px">{E(head[0])}</h1>
{''.join(f'<p style="margin:2px 0;color:#444">{E(t)}</p>' for t in (title[1:] if top else []) + head[1:])}
{''.join(f'<p style="margin:2px 0;color:#444">{E(t)}</p>' for t in (notes if top else []))}
<p style="color:#666;font-size:12px">Hierarchical drawing: {E(what)}. A box is a block of the CDL hierarchy: click
it to open its page. Inside an instance, names are local (the instance path is in the title); a port shows its pin
and the net it connects to. Net labels at a pin mean "connected to that net"; a stub ending in ▷ names where the net
goes. Drawing check: {len(rep['issues'])} overlap(s) on this page.</p>
<div class="svg">{svg}</div>{toc if top else ''}{rows if top else ''}</body></html>
"""
        (out / fname).write_text(page)
    res = dict(index=str(out / 'index.html'), top=str(out / 'top.svg'), cells=ncell, issues=issues,
               cell_pages=0, pages=len(pages), warnings=warns_all)
    (out / 'report.json').write_text(json.dumps(dict(issues=issues, cells=ncell, cell_pages=0, pages=len(pages),
                                                     hierarchical=per), indent=1))
    return res


def _sources(event):
    """the level-0 pins: the trigger pin (event mode), or every input port (block mode: event.sources)"""
    src = getattr(event, 'sources', None)
    return list(src) if src else [event.trigger_pin]


def _overview_hier(cells, blocks, cdl, inputs, outputs, title, stage, highlight) -> str:
    """hierarchical CDL: the overview is the level that contains everything highlighted (the deepest block instance
    common to the highlighted cells / nets), drawn like its schematic page; a highlight deeper than that level
    marks the box that contains it"""
    hl = highlight or {}
    items = list((hl.get('cells') or {}).keys()) + list((hl.get('nets') or {}).keys())
    parts = [i.upper().split('/')[:-1] for i in items]
    common = []
    for comp in zip(*parts) if parts else ():
        if len(set(comp)) != 1:
            break
        common.append(comp[0])
    while common and '/'.join(common) not in cdl.blocks:
        common.pop()
    path = '/'.join(common)
    view = M.instance_view(cdl, path) if path else (cdl.top, '', {}, list(inputs), list(outputs))
    master, prefix, netmap, ins, outs = view
    lv, _ = M.level_cells(cdl, master, prefix, netmap, cells)
    M.levels_bfs(lv, ins)
    up = {k.upper(): k for k in lv}
    hcells = {}
    for name, note in (hl.get('cells') or {}).items():          # deeper cells -> the box that holds them
        u = name.upper()
        if u in up:
            hcells[up[u]] = note
            continue
        rest = u[len(prefix):] if u.startswith(prefix.upper()) else u
        box = up.get((prefix + rest.split('/')[0]).upper())
        if box:
            hcells[box] = ((hcells.get(box) + '; ') if hcells.get(box) else '') + f'{name.rsplit("/", 1)[-1]}: {note}'
    hl2 = dict(hl, cells=hcells)
    head = list(title) + ([f'shown: instance {path} ({master}); the full drawing has one page per instance']
                          if path else [])
    _PORT_Y.clear()
    svg, _ = top_svg(lv, blocks, ins, outs, head, stage, highlight=hl2, disp=_local_names(prefix, netmap), grid=grid_of(lv))
    return svg


def overview_svg(red, sel, event, cdl, toggling, title, path, highlight=None) -> str:
    """the reduced gate-level schematic of the event path (one SVG) with highlighted nets / cells: the common
    map for explain and whatif pages at both levels"""
    cells, blocks, warns = M.collect(red, sel, event, cdl, toggling)
    (M.levels_bfs if getattr(event, 'sources', None) else M.levels)(cells, _sources(event))
    stage = stages(cells, None if getattr(event, 'sources', None) else event.trigger_pin)
    if cdl is not None and getattr(cdl, 'blocks', None) and getattr(event, 'sources', None):
        svg = _overview_hier(cells, blocks, cdl, _sources(event), sel.outputs, title, stage, highlight)
    else:
        _PORT_Y.clear()                                  # (was: port rows left over from the previous drawing)
        svg, rep = top_svg(cells, blocks, _sources(event), sel.outputs, title, stage, highlight=highlight)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(svg)
    return str(p)


def draw_reduced(red, sel, event, cdl, toggling, title, out_dir, level='gate', segments=None) -> dict:
    """reduced netlist of one event: gate level with RC blocks and stage tags (+ transistor level per cell)."""
    cells, blocks, warns = M.collect(red, sel, event, cdl, toggling)
    (M.levels_bfs if getattr(event, 'sources', None) else M.levels)(cells, _sources(event))
    stage = stages(cells, None if getattr(event, 'sources', None) else event.trigger_pin)
    specs = {}
    if level == 'transistor':
        from .readable import _inst, _owner
        sup = {s.upper() for s in event.supplies}
        for c in cells.values():
            devs = [d for d in red.devices if _inst(d.name) == c.name]

            def local(node, inst=c.name):
                if node.upper() in sup:
                    return node.upper()
                if _owner(node) == inst:
                    return node.split('/', 1)[1]
                return red.net_of(node) or node
            specs[c.name] = dict(title=f'{c.name} {c.master.split("_")[0]}: extracted MOSFETs + in-cell C (reduced)',
                                 local=local, caps=[(cp.n1, cp.value) for cp in red.caps
                                                    if not cp.coupling and _owner(cp.n1) == c.name],
                                 devices=[(d.name, d.terms['d'], d.terms['g'], d.terms['s'], d.terms['b'], d.model,
                                           d.params) for d in devs])
    if segments is None:                                   # stage table, same ids as explain --list
        rx = defaultdict(list)
        for c in sorted([c for c in cells.values() if c.role == 'path'], key=lambda c: (c.level, c.name)):
            for p_, n_ in c.ins.items():
                rx[n_].append(f'{c.name}.{p_}')
        drvs = {n_: f'{c.name}.{p_}' for c in cells.values() for p_, n_ in c.outs.items()}
        for p_ in _sources(event):
            drvs[p_.upper()] = p_
        outs_up = {o.upper(): o for o in sel.outputs}
        segments = []
        for n_, k in sorted(stage.items(), key=lambda kv: kv[1]):
            b = blocks.get(n_)
            r_ = rx.get(n_) or ([outs_up[n_]] if n_ in outs_up else [])
            segments.append(dict(stage=k, id=f"{n_}:{drvs.get(n_, '?')}->{r_[0] if r_ else '?'}",
                                 r=b.r_path if b else 0, c=(b.c_near + b.c_far) * 1e15 if b else 0,
                                 cc=b.cc * 1e15 if b else 0))
    if cdl is not None and getattr(cdl, 'blocks', None) and getattr(event, 'sources', None):
        # block mode, hierarchical CDL: one page per instance of the hierarchy (a flat page of every cell of a large
        # block is unreadable; the instances keep their own parasitics)
        rep = _write_hier(out_dir, cdl, cells, blocks, _sources(event), sel.outputs, title, stage, 'instance',
                          segments, notes=[f'warning: {w}' for w in warns])
        rep['warnings'] = warns + rep.get('warnings', [])
        return rep
    rep = _write(out_dir, cells, blocks, _sources(event), sel.outputs, title, stage, specs, segments,
                 notes=[f'warning: {w}' for w in warns])
    rep['warnings'] = warns
    return rep


def draw_cdl(cdl_path, top: str, out_dir, trigger=None, static=None, level='gate') -> dict:
    """pre-layout CDL: gate level (+ transistor level per cell from the library subckts)."""
    from ..adapters import cdl as CDL
    info = CDL.read(cdl_path, top)
    if info.blocks:                                     # hierarchical CDL: one page per subckt definition
        d = M.block_ports(info, info.top)
        ports = info.masters.get(info.top, [])
        inputs = [q for q in ports if d.get(q) == 'in']
        outputs = [q for q in ports if d.get(q) == 'out']
        title = [f'{top}: pre-layout schematic from {Path(cdl_path).name} ({len(info.inst_master)} cells in '
                 f'{len(info.blocks)} block instances)', f'inputs: {" ".join(inputs)}   outputs: {" ".join(outputs)}']
        rep = _write_hier(out_dir, info, None, {}, inputs, outputs, title, {}, 'definition')
        rep.update(inputs=inputs, outputs=outputs)
        return rep
    cells, inputs, outputs, warns = M.from_cdl(info, top, static)
    if trigger:
        inputs = [p for p in inputs if p.upper() == trigger.upper()] + [p for p in inputs if p.upper() != trigger.upper()]
    if not trigger:                                      # block mode: feedback (flip-flop loops) cut, as the reduced page
        M.levels_bfs(cells, inputs)
    else:
        M.levels(cells, [trigger])
        if any(c.level == 0 for c in cells.values()):
            M.levels(cells, inputs)
        if any(c.level > len(cells) for c in cells.values()):   # a loop kept growing the columns: cut it
            M.levels_bfs(cells, [trigger] + [p for p in inputs if p.upper() != trigger.upper()])
    title = [f'{top}: pre-layout schematic from {Path(cdl_path).name} ({len(cells)} cells)',
             f'inputs: {" ".join(inputs)}   outputs: {" ".join(outputs)}'
             + (f'   static: {" ".join(f"{k}={v}" for k, v in sorted((static or {}).items()))}' if static else '')]
    specs = {}
    if level == 'transistor':
        specs = {c.name: dict(title=f'{c.name} {c.master} (pre-layout)', devices=info.devices.get(c.master, []),
                              local=lambda n: n) for c in cells.values() if info.devices.get(c.master)}
    rep = _write(out_dir, cells, {}, inputs, outputs, title, {}, specs, notes=[f'warning: {w}' for w in warns])
    rep.update(inputs=inputs, outputs=outputs, warnings=warns)
    return rep
