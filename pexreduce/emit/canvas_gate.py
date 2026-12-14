# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Gate-level Analog Canvas drawing of a reduced event path, from the CDL + the reduced circuit.

No DSPF RC network is drawn: each kept logical net gets a small RC *block* summarising its reduced elements
(C_near at the driver, R to the path receiver(s), C_far), with values from the reduced netlist.

Layout is deterministic (no LLM):
  1. levels: trigger port = 0; a cell's level = 1 + max level of its switching inputs; repeat to a fixed point.
  2. columns by level; inside a column, path cells first, then load cells, each ordered by the barycenter
     (mean y) of the drivers of their inputs, so wires run as straight as possible.
  3. per net: driver pin -> R block -> node -> receivers; wires routed by the canvas router with `avoid`.
  4. overlap check on computed bounding boxes (symbols, ground, labels, texts); on any overlap the column and
     row pitch grow by 20% and the layout is redone (up to 6 times). Remaining overlaps are reported.
Output: three action batches (place, wire, annotate) for the canvas CLI, plus a layout report.
"""
from __future__ import annotations
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# master substring -> (symbol, {CDL pin: symbol pin}, output CDL pins)
SYMBOLS = [
    ('DFFHQN', 'd-flip-flop', {'D': 'D', 'CLK': 'CK', 'QN': 'QBAR'}, ['QN']),
    ('DFF', 'd-flip-flop', {'D': 'D', 'CLK': 'CK', 'QN': 'QBAR', 'Q': 'Q'}, ['Q', 'QN']),
    ('DLL', 'd-flip-flop-q', {'D': 'D', 'CLK': 'CK', 'Q': 'Q'}, ['Q']),
    ('DHL', 'd-flip-flop-q', {'D': 'D', 'CLK': 'CK', 'Q': 'Q'}, ['Q']),
    ('NAND3', 'nand-gate-3', {'A': 'A', 'B': 'B', 'C': 'C', 'Y': 'Y'}, ['Y']),
    ('NAND2', 'nand-gate', {'A': 'A', 'B': 'B', 'Y': 'Y'}, ['Y']),
    ('NOR2', 'nor-gate', {'A': 'A', 'B': 'B', 'Y': 'Y'}, ['Y']),
    ('XNOR2', 'xnor-gate', {'A': 'A', 'B': 'B', 'Y': 'Y'}, ['Y']),
    ('XOR2', 'xor-gate', {'A': 'A', 'B': 'B', 'Y': 'Y'}, ['Y']),
    ('MAJ', 'and-gate-3', {'A': 'A', 'B': 'B', 'C': 'C', 'Y': 'Y'}, ['Y']),     # drawn as 3-input block, alias says MAJ
    ('AND2', 'and-gate', {'A': 'A', 'B': 'B', 'Y': 'Y'}, ['Y']),
    ('ICG', 'and-gate', {'CLK': 'A', 'ENA': 'B', 'GCLK': 'Y'}, ['GCLK']),
    ('INV', 'inverter', {'A': 'A', 'Y': 'Y'}, ['Y']),
    ('BUF', 'buffer', {'A': 'A', 'Y': 'Y'}, ['Y']),
]
# symbol geometry (rotation 0), from the canvas catalog: bounds (x, y, w, h) and pin offsets
GEOM = {
    'd-flip-flop': ((-42, -27, 84, 54), {'D': (-40, -10), 'CK': (-40, 10), 'Q': (40, -10), 'QBAR': (40, 10)}),
    'd-flip-flop-q': ((-42, -27, 84, 54), {'D': (-40, -10), 'CK': (-40, 10), 'Q': (40, 0)}),
    'nand-gate-3': ((-30, -15, 60, 30), {'A': (-30, -10), 'B': (-30, 0), 'C': (-30, 10), 'Y': (30, 0)}),
    'nand-gate': ((-30, -15, 60, 30), {'A': (-30, -10), 'B': (-30, 10), 'Y': (30, 0)}),
    'nor-gate': ((-30, -15, 60, 30), {'A': (-30, -10), 'B': (-30, 10), 'Y': (30, 0)}),
    'xnor-gate': ((-30, -18, 70, 36), {'A': (-30, -10), 'B': (-30, 10), 'Y': (40, 0)}),
    'xor-gate': ((-30, -18, 60, 36), {'A': (-30, -10), 'B': (-30, 10), 'Y': (30, 0)}),
    'and-gate-3': ((-30, -15, 50, 30), {'A': (-30, -10), 'B': (-30, 0), 'C': (-30, 10), 'Y': (20, 0)}),
    'and-gate': ((-30, -15, 50, 30), {'A': (-30, -10), 'B': (-30, 10), 'Y': (20, 0)}),
    'inverter': ((-30, -15, 50, 29), {'A': (-30, 0), 'Y': (20, 0)}),
    'buffer': ((-30, -14, 40, 29), {'A': (-30, 0), 'Y': (10, 0)}),
}
SUP = ('VDD', 'VSS', 'VCC', 'GND', 'VNW', 'VPW')


def _symbol(master: str):
    for key, sym, pmap, outs in SYMBOLS:
        if key in master.upper():
            return sym, pmap, outs
    return None, {}, []


def _g(v) -> int:
    """snap to the canvas placement grid (10 units)"""
    return int(round(v / 10.0) * 10)


def _fc(v):
    return f'{v * 1e15:.2f}f'


def _fr(v):
    return f'{v:.0f}'


@dataclass
class Cell:
    name: str
    master: str
    symbol: str
    pmap: Dict[str, str]
    role: str                                   # path | load
    ins: Dict[str, str] = field(default_factory=dict)    # CDL pin -> net (switching / kept)
    outs: Dict[str, str] = field(default_factory=dict)
    tied: Dict[str, str] = field(default_factory=dict)   # CDL pin -> tie target (VDD/VSS/port)
    level: int = 0
    x: int = 0
    y: int = 0
    block: str = ''                             # hierarchical block: its subckt (drawn as a box, links to its page)


@dataclass
class NetBlock:
    name: str
    r_path: float = 0.0          # DC R from the driver to the farthest path receiver (reduced tree)
    c_near: float = 0.0          # C on the driver node
    c_far: float = 0.0           # rest of the net's ground C
    cc: float = 0.0              # total coupling C (kept explicit in the netlist)
    n_r: int = 0
    n_c: int = 0


def collect(red, sel, event, cdl, toggling) -> Tuple[Dict[str, Cell], Dict[str, NetBlock], List[str]]:
    from .readable import _inst
    warns = []
    devs = defaultdict(list)
    for d in red.devices:
        devs[_inst(d.name)].append(d)
    cells: Dict[str, Cell] = {}
    up = lambda n: n.upper()
    kept_nets = {up(n) for n in red.nets}
    tie = {up(k): v for k, v in sel.tie.items()}
    ports = {up(p): p for p in red.ports}
    for inst, ds in sorted(devs.items()):
        if not inst:
            continue
        master = cdl.inst_master.get(inst.upper(), '') if cdl else ''
        pins = cdl.inst_pins.get(inst.upper(), {}) if cdl else {}
        sym, pmap, outs = _symbol(master)
        if sym is None:
            warns.append(f'{inst}: no symbol for master {master!r} (skipped)')
            continue
        role = 'path' if any(d.name in sel.path_devices for d in ds) else 'load'
        c = Cell(inst, master, sym, pmap, role)
        for pin, net in pins.items():
            if pin.upper() in SUP or pin not in pmap:
                continue
            n = up(net)
            if pin in outs:
                c.outs[pin] = n
            elif n in tie:
                c.tied[pin] = tie[n]
            else:
                c.ins[pin] = n
        cells[inst] = c
    # RC blocks from the reduced tree
    parent, rval = {}, {}
    for r in red.res:
        parent[r.n2] = r.n1
        rval[r.n2] = r.value
    def height(n):
        h, seen = 0.0, set()
        while n in parent and n not in seen:            # a net kept as extracted can hold R loops
            seen.add(n)
            h += rval[n]; n = parent[n]
        return h
    # one pass over the elements, grouped by net (was: every element scanned once per net, quadratic)
    acc: Dict[str, NetBlock] = {net: NetBlock(net) for net in red.nets}
    nodes_of: Dict[str, List[str]] = defaultdict(list)
    for n, nd in red.nodes.items():
        nodes_of[nd.net].append(n)
    for cp in red.caps:
        a = red.net_of(cp.n1)
        if cp.coupling:
            b2 = red.net_of(cp.n2)
            for x in {a, b2}:
                if x in acc:
                    acc[x].cc += cp.value
            continue
        b = acc.get(a)
        if b is None:
            continue
        b.n_c += 1
        if cp.n1.endswith(':drv') or cp.n1 == a and a.upper() in ports:
            b.c_near += cp.value
        else:
            b.c_far += cp.value
    for r in red.res:
        b = acc.get(red.net_of(r.n1))
        if b is not None:
            b.n_r += 1
    blocks: Dict[str, NetBlock] = {}
    for net in red.nets:
        b = acc[net]
        nodes = nodes_of.get(net, [])
        path_rx = [n for n in nodes if ':' in n and n.split(':', 1)[1] in cells
                   and cells[n.split(':', 1)[1]].role == 'path']
        b.r_path = max([height(n) for n in path_rx] or [max([height(n) for n in nodes] or [0.0])])
        blocks[up(net)] = b
    _inner_ports(red, cells, blocks, kept_nets, warns)
    return cells, blocks, warns


def _inner_ports(red, cells, blocks, kept_nets, warns) -> None:
    """a port that drives a node inside one cell (internal event: the trigger replayed at e.g. XFV/CLKN, the cell's
    CLK side cut away) has no pin on the symbol: draw it into the cell's cut-away input pin, with a note"""
    from .readable import _inst
    used = {n for c in cells.values() for n in list(c.ins.values()) + list(c.outs.values()) + list(c.tied.values())}
    for p in red.ports:
        P = p.upper()
        N = (red.net_of(p) or p).upper()                 # a renamed port: the net keeps its DSPF name (XFV/CLKN)
        if P in used or N in used:
            continue
        own = {_inst(d.name) for d in red.devices if any((red.net_of(t) or '').upper() == N for t in d.terms.values())}
        c = cells.get(next(iter(own))) if len(own) == 1 else None
        if c is None:
            continue
        gone = sorted(pin for pin, n in c.ins.items() if n not in kept_nets)
        if not gone:
            continue
        node = next((t for d in red.devices if _inst(d.name) == c.name for t in d.terms.values()
                     if (red.net_of(t) or '').upper() == N and '/' in t), '')
        inner = node.split('/', 1)[1].split(':')[0] if node else N
        c.ins[gone[0]] = P
        if N in blocks and P not in blocks:
            blocks[P] = blocks[N]
        warns.append(f'{p} drives the node {inner} inside {c.name} (the {gone[0]} side of the cell is cut away); '
                     f'drawn on pin {gone[0]}')


def levels(cells: Dict[str, Cell], sources) -> None:
    """sources: the trigger pin, or a list of input ports (all at level 0)."""
    if isinstance(sources, str):
        sources = [sources]
    lv = {s.upper(): 0 for s in sources}
    for _ in range(len(cells) + 2):
        changed = False
        for c in cells.values():
            known = [lv[n] for n in c.ins.values() if n in lv]
            if not known:
                continue
            L = max(known) + 1
            if L != c.level:
                c.level, changed = L, True
            for n in c.outs.values():
                if lv.get(n, -1) < L:
                    lv[n] = L
        if not changed:
            break


import re as _re
_SEQ = _re.compile(r'(?i)^(S?DFF|DHL|DLL|LATCH|DLH|DLAT|SDF|EDFF|ICG)')   # flip-flops, latches, clock gates


def levels_bfs(cells: Dict[str, Cell], sources) -> None:
    """block mode: level = the longest chain of cells from the input ports, with feedback cut (flip-flop state,
    loops): edges into flip-flops / latches are cut (they start at level 1, like a designer draws them), then a
    depth-first walk from the inputs drops every edge back into the chain being walked; the rest is a DAG.
    Cells the inputs never reach start a walk of their own (in name order)."""
    import sys
    readers: Dict[str, List[str]] = defaultdict(list)
    for c in cells.values():
        for n in c.ins.values():
            readers[n].append(c.name)
    seq = {c.name for c in cells.values() if _SEQ.search(c.master or '')}    # state elements: loops break here
    succ = {c.name: sorted({r for n in c.outs.values() for r in readers.get(n, []) if r != c.name and r not in seq})
            for c in cells.values()}
    src = {s.upper() for s in sources}
    starts = sorted({r for n in src for r in readers.get(n, [])})
    state: Dict[str, int] = {}                          # 1 on the chain being walked, 2 done
    dag: Dict[str, List[str]] = defaultdict(list)
    order: List[str] = []
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 4 * len(cells) + 100))

    def walk(u):
        state[u] = 1
        for v in succ[u]:
            if state.get(v) == 1:                       # feedback edge: cut
                continue
            dag[u].append(v)
            if v not in state:
                walk(v)
        state[u] = 2
        order.append(u)
    for u in starts + sorted(cells):
        if u not in state:
            walk(u)
    lv = {u: 1 for u in cells}
    for u in reversed(order):                           # topological order of the DAG
        for v in dag[u]:
            lv[v] = max(lv[v], lv[u] + 1)
    for c in cells.values():
        c.level = lv[c.name]


@dataclass
class Layout:
    place: List[dict] = field(default_factory=list)
    wire: List[dict] = field(default_factory=list)
    note: List[dict] = field(default_factory=list)
    alias: List[dict] = field(default_factory=list)       # applied after placement, BEFORE routing
    boxes: List[Tuple[str, Tuple[float, float, float, float]]] = field(default_factory=list)
    overlaps: List[str] = field(default_factory=list)
    colw: int = 0
    rowh: int = 0


def _abs(c: Cell, sympin: str):
    dx, dy = GEOM[c.symbol][1][sympin]
    return c.x + dx, c.y + dy


def layout(cells, blocks, inputs, outputs, title: List[str], colw=300, rowh=150, clear=20) -> Layout:
    """inputs: input port names (the trigger for an event drawing, all primary inputs for a CDL drawing)."""
    L = Layout(colw=colw, rowh=rowh)
    n = [0]

    def uid(p):
        n[0] += 1
        return f'{p}{n[0]}'

    def box(tag, x, y, w, h):
        L.boxes.append((tag, (x, y, x + w, y + h)))

    def text(x, y, s, align='start'):
        if len(s) > 250:                                  # canvas limit: 256 characters per text
            s = s[:236].rsplit(' ', 1)[0] + f' ... (+{len(s[236:].split())} more)'
        L.place.append(dict(kind='add-text', id=uid('T'), position=dict(x=int(x), y=int(y)), text=s, alignment=align))
        w = 8.5 * len(s)
        x0 = x if align == 'start' else x - w / 2 if align == 'middle' else x - w
        box(f'text:{s[:20]}', x0, y - 12, w, 16)

    def comp(sym, x, y, rot=0, value=None, alias=None, ref=None):
        i = uid(sym.split('-')[0][:3].upper())
        a = dict(kind='place-component', symbol=sym, id=i, position=dict(x=_g(x), y=_g(y)))
        if ref:
            a['reference'] = ref
        if rot:
            a['rotation'] = rot
        if value is not None:
            a.update(parameters=dict(value=value), showValue=True, showReference=False)
        L.place.append(a)
        if alias:
            L.alias.append(dict(kind='set-display-alias', instanceId=i, text=alias))
        return i

    pin = lambda i, p: dict(kind='pin', instance=i, pin=p)
    conn = lambda a, b: L.wire.append(dict(kind='connect', **{'from': a, 'to': b}))

    # ---- placement: columns by level, barycenter order inside a column
    maxlv = max([c.level for c in cells.values()] or [0])
    if isinstance(inputs, str):
        inputs = [inputs]
    ypos: Dict[str, float] = {p.upper(): k * rowh for k, p in enumerate(inputs)}
    cols = defaultdict(list)
    for c in cells.values():
        cols[c.level].append(c)
    for lv in sorted(cols):
        def bary(c):
            ys = [ypos[n] for n in c.ins.values() if n in ypos]
            return sum(ys) / len(ys) if ys else 1e9
        col = sorted(cols[lv], key=lambda c: (c.role != 'path', bary(c), c.name))
        for k, c in enumerate(col):
            c.x, c.y = _g(80 + lv * colw), _g(k * rowh)
            for net in c.outs.values():
                ypos[net] = c.y
    # ---- header
    for k, t in enumerate(title):
        text(0, -140 + 20 * k, t)
    # ---- input ports: one row each, at the first receiver's height
    drivers: Dict[str, Tuple[str, str, float, float]] = {}
    label_end: Dict[str, float] = {}                         # x where the driving cell's name label ends
    used_in_y = set()
    for p in inputs:
        first = [c for c in cells.values() if p.upper() in c.ins.values()]
        ty = _g(min([c.y for c in first] or [0]))
        while ty in used_in_y:
            ty += _g(rowh // 2)
        used_in_y.add(ty)
        tp = comp('port', 20, ty, ref=p)
        box(f'port:{p}', 10, ty - 5, 12, 10)
        drivers[p.upper()] = (tp, 'P', 20, ty)
        label_end[p.upper()] = 20
    # ---- cells
    sym_id: Dict[str, str] = {}
    for c in cells.values():
        (bx, by, bw, bh), _ = GEOM[c.symbol]
        alias = f'{c.name} {c.master.split("_")[0]}' + (' (load)' if c.role == 'load' else '')
        sym_id[c.name] = comp(c.symbol, c.x, c.y, alias=alias)
        box(f'cell:{c.name}', c.x + bx, c.y + by, bw, bh + 18)          # + alias label below
        half = 0.6 * 15.1 * len(alias) / 2                     # rendered label: font 15.1, centred under the cell
        for p, net in c.outs.items():
            x, y = _abs(c, c.pmap[p])
            drivers[net] = (sym_id[c.name], c.pmap[p], x, y)
            label_end[net] = c.x + half
        for k_t, (p, tgt) in enumerate(sorted(c.tied.items())):
            x, y = _abs(c, c.pmap[p])
            sx = x - 12 - (9.5 * max(3, len(tgt)) + 14) * k_t    # stagger by one label width per tied pin
            conn(pin(sym_id[c.name], c.pmap[p]), dict(kind='point', x=_g(sx), y=_g(y)))
            L.note.append(dict(kind='add-label', target=pin(sym_id[c.name], c.pmap[p]), text=tgt,
                               position=dict(x=_g(sx), y=_g(y))))       # pin the label at the stub end
            box(f'tie:{c.name}.{p}', sx - 30, y - 8, 30, 14)
    # ---- nets: driver -> R block -> receivers (+ output ports)
    outs_up = {o.upper(): o for o in outputs}
    recv = defaultdict(list)
    recv_cells = defaultdict(list)
    for c in cells.values():
        for p, net in c.ins.items():
            recv[net].append((sym_id[c.name], c.pmap[p]))
            recv_cells[net].append(c)
    out_x = 80 + (maxlv + 1) * colw
    used_port_y = set()
    trunk_lanes: Dict[int, int] = {}
    for net, (did, dpin, x, y) in sorted(drivers.items()):
        b = blocks.get(net)
        targets = list(recv.get(net, []))
        if net in outs_up:
            py = y
            while py in used_port_y:                            # one row per output port
                py += rowh // 2
            used_port_y.add(py)
            op = comp('port', out_x, py, rot=180, ref=outs_up[net])
            box(f'port:{net}', out_x - 2, py - 5, 12, 10)
            targets.append((op, 'P'))
        if not targets:
            continue
        node = (did, dpin)
        x = max(x, _g(label_end.get(net, x) + clear) - 10)     # RC block starts after the driver's label
        if b is not None and b.r_path > 0:
            r = comp('resistor', x + 50, y, rot=90, value=_fr(b.r_path))
            box(f'R:{net}', x + 25, y - 10, 50, 22)
            conn(pin(did, dpin), pin(r, '2'))
            node = (r, '1')
            # C_near hangs from the driver->R wire (tap), C_far from a stub right of the R: both clear the R value
            for cx, cv, side in ((x + 10, b.c_near, 'near'), (x + 90, b.c_far, 'far')):
                if cv <= 0:
                    continue
                cap = comp('capacitor', cx, y + 50, value=_fc(cv))
                g = comp('ground', cx, y + 90)
                conn(pin(cap, '2'), pin(g, '0'))
                if side == 'near':
                    L.wire.append(dict(kind='connect', **{'from': pin(cap, '1'),
                                       'to': dict(kind='wire-at', point=dict(x=_g(cx), y=_g(y)),
                                                  member=dict(instanceId=did, pinName=dpin))}))
                else:
                    L.wire.append(dict(kind='connect', **{'from': pin(cap, '1'), 'to': pin(r, '1')},
                                       via=[dict(x=_g(cx), y=_g(y))]))
                box(f'C{side}:{net}', cx - 8, y + 25, 46, 72)
        elif b is not None and (b.c_near + b.c_far) > 0:
            cap = comp('capacitor', x + 30, y + 50, value=_fc(b.c_near + b.c_far))   # lumped
            g = comp('ground', x + 30, y + 90)
            conn(pin(cap, '2'), pin(g, '0'))
            conn(pin(cap, '1'), pin(did, dpin))
            box(f'C:{net}', x + 22, y + 25, 46, 62)
        rn = dict(kind='route-net', avoid=True,
                  target=dict(kind='pins', pins=[dict(instanceId=node[0], pinName=node[1])] +
                              [dict(instanceId=i, pinName=p) for i, p in targets]))
        rc = recv_cells.get(net, [])
        if len(rc) >= 3 and len({c.level for c in rc}) == 1:
            # fanout into one column: vertical trunk left of the widest name label in that column
            def half(c):
                return 0.6 * 15.1 * len(f'{c.name} {c.master.split("_")[0]}' + (' (load)' if c.role == 'load' else '')) / 2
            tx = _g(min(c.x - half(c) for c in rc) - 20)
            lane = trunk_lanes.setdefault(rc[0].level, 0)       # one lane per fanout net into this column
            trunk_lanes[rc[0].level] = lane + 1
            tx -= 10 * lane
            ys = [_abs(c, c.pmap[p])[1] for c in rc for p, n in c.ins.items() if n == net]
            rn['trunk'] = dict(start=dict(x=tx, y=_g(min(ys))), end=dict(x=tx, y=_g(max(ys))))
        L.wire.append(rn)
        if b is not None:
            text(x + 50, y - 34, f'{net}' + (f'  Cc {_fc(b.cc)}' if b.cc > 0 else ''), align='middle')
    # ---- overlap check on computed boxes
    bx = L.boxes
    for i in range(len(bx)):
        for j in range(i + 1, len(bx)):
            a, b_ = bx[i][1], bx[j][1]
            if a[0] < b_[2] and b_[0] < a[2] and a[1] < b_[3] and b_[1] < a[3]:
                L.overlaps.append(f'{bx[i][0]} x {bx[j][0]}')
    return L


def build(red, sel, event, cdl, toggling, title, max_tries=6):
    cells, blocks, warns = collect(red, sel, event, cdl, toggling)
    levels(cells, event.trigger_pin)
    colw, rowh = 300, 150
    for attempt in range(max_tries):
        L = layout(cells, blocks, [event.trigger_pin], sel.outputs, title, colw, rowh)
        if not L.overlaps:
            break
        colw, rowh = int(colw * 1.2), int(rowh * 1.2)
    L.warns = warns  # type: ignore[attr-defined]
    L.attempts = attempt + 1  # type: ignore[attr-defined]
    return L, cells, blocks


# ------------------------------------------------------------------ post-render check (the real drawing)
BODY = {  # symbol body bounds (rotation 0): x, y, w, h
    **{k: v[0] for k, v in GEOM.items()},
    'resistor': (-5, -20, 10, 40), 'capacitor': (-8, -20, 16, 40), 'ground': (-6, -10, 13, 21),
    'port': (-10, -3, 10, 6),
}


def _body_boxes(place: List[dict]):
    out = []
    for a in place:
        if a.get('kind') != 'place-component' or a['symbol'] not in BODY:
            continue
        x, y, w, h = BODY[a['symbol']]
        rot = a.get('rotation', 0) % 360
        if rot in (90, 270):
            x, y, w, h = -y - h, x, h, w
        elif rot == 180:
            x, y = -x - w, -y - h
        px, py = a['position']['x'], a['position']['y']
        out.append((a['id'], (px + x, py + y, px + x + w, py + y + h)))
    return out


def check_svg(svg_path, place: List[dict] = (), margin: float = 1.0) -> List[str]:
    """Overlaps in the RENDERED drawing (no image, no LLM): every text box (true position, anchor, font size)
    against other texts, against the drawn wires (conductor-ink path) and against other symbols' bodies."""
    import re
    import xml.etree.ElementTree as ET
    ns = '{http://www.w3.org/2000/svg}'
    root = ET.parse(svg_path).getroot()
    texts, segs = [], []
    for e in root.iter():
        if e.tag == ns + 'text':
            s = ''.join(e.itertext()).strip()
            if not s:
                continue
            fs = float(e.get('font-size', 12))
            x, y = float(e.get('x', 0)), float(e.get('y', 0))
            w = 0.6 * fs * len(s)
            a = e.get('text-anchor', 'start')
            x0 = x if a == 'start' else x - w / 2 if a == 'middle' else x - w
            oid = e.get('data-object-id') or ''
            owner = re.sub(r'^instance-(label|value)-', '', oid)
            kind = e.get('data-kind') or ('pin' if e.get('data-pin-name') else 'text')
            texts.append((s, kind, owner, (x0, y - 0.75 * fs, x0 + w, y + 0.15 * fs)))
        elif e.tag == ns + 'path' and e.get('data-role') == 'conductor-ink':
            pts = []
            for cmd, xs, ys in re.findall(r'([ML])\s*([-\d.]+)\s+([-\d.]+)', e.get('d', '')):
                p = (float(xs), float(ys))
                if cmd == 'L' and pts:
                    a_ = pts[-1]
                    if abs(a_[0] - p[0]) + abs(a_[1] - p[1]) > 3:          # skip pin end caps
                        segs.append((a_, p))
                pts.append(p)
    bodies = _body_boxes(list(place))

    def hit(a, b, m=margin):
        return a[0] + m < b[2] and b[0] + m < a[2] and a[1] + m < b[3] and b[1] + m < a[3]
    out = []
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            if hit(texts[i][3], texts[j][3]):
                out.append(f'text/text: "{texts[i][0]}" x "{texts[j][0]}"')
    for s, kind, owner, bx in texts:
        if kind in ('pin', 'net-label'):
            continue
        for (x1, y1), (x2, y2) in segs:
            sb = (min(x1, x2) - 0.5, min(y1, y2) - 0.5, max(x1, x2) + 0.5, max(y1, y2) + 0.5)
            if hit(bx, sb):
                out.append(f'text/wire: "{s}" crosses a wire at ({x1:.0f},{y1:.0f})-({x2:.0f},{y2:.0f})')
                break
        for bid, bb in bodies:
            if bid != owner and hit(bx, bb):
                out.append(f'text/symbol: "{s}" overlaps symbol {bid}')
                break
    return out


def _render(cells, blocks, inputs, outputs, title, parent, name, warns, cli=None, version=None, svg_only=False,
            max_tries=4, log=print, extra=None):
    """extra: (create-cell actions, sub-document batches) for transistor-level cell documents."""
    """layout -> render -> check the real SVG -> on overlaps grow spacing and redraw (shared by both front ends)."""
    from . import canvas_cli
    colw, rowh, clear = 300, 150, 20
    for attempt in range(1, max_tries + 1):
        L = layout(cells, blocks, inputs, outputs, title, colw, rowh, clear)
        batches = [L.place, L.alias, L.wire, L.note] + ([extra[0]] + list(extra[1]) if extra else [])
        rep = canvas_cli.apply(batches, parent, name, title[0], **({'cli': cli} if cli else {}),
                               version=version, svg_only=svg_only)
        if rep.get('error'):
            bad = [f"canvas refused: {rep['error'].get('message', '')[:160]}"]
        else:
            bad = check_svg(Path(rep['workspace']) / 'schematic.svg', L.place)
        log(f'   canvas attempt {attempt}: column {colw}, row {rowh}: {len(bad)} overlaps in the rendered drawing')
        if not bad:
            break
        colw, rowh, clear = int(colw * 1.15) // 10 * 10, int(rowh * 1.15) // 10 * 10, clear + 20
    rep.update(attempts=attempt, overlaps=bad, warnings=warns, cells=len(cells),
               transistor_docs=len(extra[0]) if extra else 0,
               levels=sorted({c.level for c in cells.values()}),
               knobs=dict(column=colw, row=rowh, label_clearance=clear))
    if rep.get('workspace'):
        import json
        (Path(rep['workspace']) / 'canvas_report.json').write_text(json.dumps(
            dict(status='clean' if not bad else 'overlaps_remain', **{k: rep[k] for k in
                 ('attempts', 'overlaps', 'warnings', 'cells', 'levels', 'knobs')}), indent=1))
    return rep


def draw(red, sel, event, cdl, toggling, title, parent, name, cli=None, version=None, svg_only=False,
         max_tries=4, log=print, level='gate'):
    """Reduced event path (from pexreduce run): cells + per-net RC blocks (+ transistor-level cell documents)."""
    cells, blocks, warns = collect(red, sel, event, cdl, toggling)
    levels(cells, event.trigger_pin)
    extra = None
    if level == 'transistor':
        from . import canvas_xtor
        from .readable import _inst, _owner
        sup = {s.upper() for s in event.supplies}
        specs = {}
        for c in cells.values():
            devs = [d for d in red.devices if _inst(d.name) == c.name]
            def local(node, inst=c.name):
                if node.upper() in sup:
                    return node.upper()
                if _owner(node) == inst:
                    return node.split('/', 1)[1]
                return red.net_of(node) or node
            caps = [(cp.n1, cp.value) for cp in red.caps
                    if not cp.coupling and _owner(cp.n1) == c.name]
            specs[c.name] = dict(title=f'{c.name} {c.master.split("_")[0]} (transistor level, reduced: extracted MOSFETs '
                                       f'+ in-cell C)', local=local, caps=caps,
                                 devices=[(d.name, d.terms['d'], d.terms['g'], d.terms['s'], d.terms['b'], d.model,
                                           d.params) for d in devs])
        extra = canvas_xtor.documents_for(specs)
    return _render(cells, blocks, [event.trigger_pin], sel.outputs, title, parent, name, warns,
                   cli, version, svg_only, max_tries, log, extra)


# ------------------------------------------------------------------ pre-layout CDL front end
def from_cdl(cdl, top: str, static: Optional[Dict[str, int]] = None):
    """Cells, input ports and output ports from a CDL top subckt (no parasitics).
    Port directions are inferred: a port driven by a cell output is an output; a port that only feeds cell inputs is
    an input. Optional static pin values become tie labels (VDD/VSS) on the pins they feed."""
    ports = cdl.masters.get(top) or next((v for k, v in cdl.masters.items() if k.upper() == top.upper()), [])
    sup = {'VDD', 'VSS', 'VCC', 'GND', 'VNW', 'VPW'}
    static = {k.upper(): int(v) for k, v in (static or {}).items()}
    cells: Dict[str, Cell] = {}
    warns: List[str] = []
    for inst, master in sorted(cdl.inst_master.items()):
        sym, pmap, outs = _symbol(master)
        if sym is None:
            warns.append(f'{inst}: no symbol for master {master!r} (skipped)')
            continue
        c = Cell(inst, master, sym, pmap, 'path')
        for pin, net in cdl.inst_pins.get(inst, {}).items():
            if pin.upper() in sup or pin not in pmap:
                continue
            n = net.upper()
            if pin in outs:
                c.outs[pin] = n
            elif n in static:
                c.tied[pin] = 'VDD' if static[n] else 'VSS'
            else:
                c.ins[pin] = n
        cells[inst] = c
    driven = {n for c in cells.values() for n in c.outs.values()}
    used = {n for c in cells.values() for n in c.ins.values()}
    inputs = [p for p in ports if p.upper() not in sup and p.upper() in used and p.upper() not in driven]
    outputs = [p for p in ports if p.upper() not in sup and p.upper() in driven]
    return cells, inputs, outputs, warns


def block_ports(cdl, master: str, _memo=None) -> Dict[str, str]:
    """port directions of a hierarchical block from its contents: 'out' when a leaf cell output (or an 'out' port of
    a block inside) drives the port's net, else 'in' (supplies left out). Cached per subckt."""
    memo = {} if _memo is None else _memo
    master = cdl.canon(master)
    if master in memo:
        return memo[master]
    memo[master] = {}                                    # recursion guard
    driven = set()
    for inst, child, nets in cdl.subckts.get(master, []):
        child = cdl.canon(child)
        pins = cdl.masters.get(child, [])
        if cdl.is_block(child):
            d = block_ports(cdl, child, memo)
            driven |= {n.upper() for p, n in zip(pins, nets) if d.get(p) == 'out'}
        else:
            sym, pmap, outs = _symbol(child)
            driven |= {n.upper() for p, n in zip(pins, nets) if p in outs}
    memo[master] = {p: ('out' if p.upper() in driven else 'in') for p in cdl.masters.get(master, [])
                    if p.upper() not in SUP}
    return memo[master]


def instance_view(cdl, path: str):
    """block instance at `path` ('' = the top) -> (master, prefix, netmap, inputs, outputs) as level_cells and the
    drawings use them; netmap: port (upper) -> the flat net it connects to. None if the path is not a block."""
    master, prefix, netmap = cdl.top, '', {}
    ins = outs = None
    for comp in [c for c in path.split('/') if c]:
        hit = next(((i, ch, nets) for i, ch, nets in cdl.subckts.get(master, []) if i.upper() == comp.upper()), None)
        if hit is None or not cdl.is_block(hit[1]):
            return None
        inst, child, nets = hit
        child = cdl.canon(child)
        mapped = [netmap.get(n.upper()) or (n.upper() if n.upper() in SUP or n == '0' else (prefix + n).upper())
                  for n in nets]
        pins = cdl.masters.get(child, [])
        d = block_ports(cdl, child)
        netmap = {q.upper(): m for q, m in zip(pins, mapped)}
        ins = [m for q, m in zip(pins, mapped) if d.get(q) == 'in']
        outs = [m for q, m in zip(pins, mapped) if d.get(q) == 'out']
        master, prefix = child, prefix + inst + '/'
    return master, prefix, netmap, ins, outs


def level_cells(cdl, master: str, prefix: str, netmap: Dict[str, str], leaf: Optional[Dict[str, Cell]] = None):
    """the cells of ONE hierarchy level: the instances inside `master` placed at instance path `prefix` ('' = the
    top), nets named as in the flat netlist (netmap: port (upper) -> net of the parent; local nets get the prefix).
    A hierarchical child is a box (master = its subckt, pins = its ports); a leaf cell keeps its symbol, taken from
    `leaf` (flat cells by full path, e.g. from collect: role / tied kept) when given.
    -> (cells, warnings); cells are keyed by full path and carry .block = subckt name for boxes."""
    cells: Dict[str, Cell] = {}
    warns: List[str] = []
    memo: Dict[str, Dict[str, str]] = {}
    leaf_up = {k.upper(): v for k, v in (leaf or {}).items()}

    def net(n):
        u = n.upper()
        return netmap.get(u) or (u if u in SUP or u == '0' else (prefix + n).upper())
    for inst, child, nets in cdl.subckts.get(cdl.canon(master), []):
        path = prefix + inst
        child = cdl.canon(child)
        pins = cdl.masters.get(child, [])
        if cdl.is_block(child):
            d = block_ports(cdl, child, memo)
            c = Cell(path, child, 'block', {p: p for p in pins if p.upper() not in SUP}, 'path')
            for p, n in zip(pins, nets):
                if p.upper() in SUP:
                    continue
                (c.outs if d.get(p) == 'out' else c.ins)[p] = net(n)
            c.block = child
            cells[path] = c
            continue
        got = leaf_up.get(path.upper())
        if got is not None:
            cells[path] = got
            continue
        sym, pmap, outs = _symbol(child)
        if sym is None:
            warns.append(f'{path}: no symbol for master {child!r} (skipped)')
            continue
        c = Cell(path, child, sym, pmap, 'path')
        for p, n in zip(pins, nets):
            if p.upper() in SUP or p not in pmap:
                continue
            (c.outs if p in outs else c.ins)[p] = net(n)
        cells[path] = c
    return cells, warns


def draw_cdl(cdl_path, top: str, parent, name: str = 'canvas_cdl', trigger: Optional[str] = None,
             static: Optional[Dict[str, int]] = None, cli=None, version=None, svg_only=False, max_tries=4, log=print,
             level='gate'):
    """Organized gate-level drawing of a pre-layout CDL (same layout engine, plain wires)."""
    from ..adapters import cdl as CDL
    info = CDL.read(cdl_path, top)
    cells, inputs, outputs, warns = from_cdl(info, top, static)
    if trigger:                                   # order columns from one pin, other inputs follow
        inputs = [p for p in inputs if p.upper() == trigger.upper()] + \
                 [p for p in inputs if p.upper() != trigger.upper()]
    levels(cells, inputs if not trigger else [trigger])
    if trigger:                                   # cells not reached from the trigger: place by all inputs
        unplaced = [c for c in cells.values() if c.level == 0]
        if unplaced:
            levels(cells, inputs)
    title = [f'{top}: pre-layout schematic from {Path(cdl_path).name}  ({len(cells)} cells)',
             f'inputs: {" ".join(inputs)}   outputs: {" ".join(outputs)}'
             + (f'   static: {" ".join(f"{k}={v}" for k, v in sorted((static or {}).items()))}' if static else '')]
    extra = None
    if level == 'transistor':
        from . import canvas_xtor
        specs = {c.name: dict(title=f'{c.name} {c.master} (transistor level, pre-layout)',
                              devices=info.devices.get(c.master, []), local=lambda n: n)
                 for c in cells.values() if info.devices.get(c.master)}
        extra = canvas_xtor.documents_for(specs)
    rep = _render(cells, {}, inputs, outputs, title, parent, name, warns, cli, version, svg_only, max_tries, log, extra)
    rep.update(inputs=inputs, outputs=outputs)
    return rep
