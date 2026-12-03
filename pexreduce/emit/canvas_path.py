# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Analog Canvas drawing of a reduced trigger path: stages, net RC blocks, load gates.

Layout (canvas units, 10-unit grid):
  * path stages left -> right on a horizontal spine; each path net is drawn as a fishbone:
    spine = driver -> trunk taps -> path receiver (horizontal R), node caps above the spine,
    off-path branches hang below as a comb (rib R -> hub cap -> load gate with tied inputs);
  * gates: logic symbols mapped from the CDL master (no transistors drawn; they are unchanged
    in the netlist); tied inputs get VDD/VSS net labels; load-gate outputs get a lumped-C label;
  * coupling caps between path nets are drawn in a legend row and joined by net labels.
Returns three action batches (place, wire, annotate) for canvas apply_actions.
"""
from __future__ import annotations
from typing import Dict, List, Optional, Tuple

SYMBOLS = [  # (master substring, symbol, {CDL pin: symbol pin})
    ('NAND3', 'nand-gate-3', {'A': 'A', 'B': 'B', 'C': 'C', 'Y': 'Y'}),
    ('NAND2', 'nand-gate', {'A': 'A', 'B': 'B', 'Y': 'Y'}),
    ('NOR2', 'nor-gate', {'A': 'A', 'B': 'B', 'Y': 'Y'}),
    ('AND2', 'and-gate', {'A': 'A', 'B': 'B', 'Y': 'Y'}),
    ('INV', 'inverter', {'A': 'A', 'Y': 'Y'}),
    ('BUF', 'buffer', {'A': 'A', 'Y': 'Y'}),
    ('ICG', 'and-gate', {'CLK': 'A', 'ENA': 'B', 'GCLK': 'Y'}),
    ('DLL', 'd-flip-flop-q', {'D': 'D', 'CLK': 'CK', 'Q': 'Q'}),
    ('DHL', 'd-flip-flop-q', {'D': 'D', 'CLK': 'CK', 'Q': 'Q'}),
]
# symbol pin offsets (rotation 0), from the canvas catalog
PIN_XY = {
    'nand-gate-3': {'A': (-30, -10), 'B': (-30, 0), 'C': (-30, 10), 'Y': (30, 0)},
    'nand-gate': {'A': (-30, -10), 'B': (-30, 10), 'Y': (30, 0)},
    'nor-gate': {'A': (-30, -10), 'B': (-30, 10), 'Y': (30, 0)},
    'and-gate': {'A': (-30, -10), 'B': (-30, 10), 'Y': (20, 0)},
    'inverter': {'A': (-30, 0), 'Y': (20, 0)},
    'buffer': {'A': (-30, 0), 'Y': (10, 0)},
    'd-flip-flop-q': {'D': (-40, -10), 'CK': (-40, 10), 'Q': (40, 0)},
}


ROW = 130   # comb row pitch


def _sym(master: str):
    for key, sym, pmap in SYMBOLS:
        if key in master.upper():
            return sym, pmap
    return 'buffer', {}


def _san(s: str) -> str:
    return ''.join(ch if ch.isalnum() else '_' for ch in s)


def _fr(v: float) -> str:
    return f'{v:.0f}'


def _fc(v: float) -> str:
    return f'{v * 1e15:.2f}f'


class Drawing:
    def __init__(self):
        self.place: List[dict] = []
        self.direct: List[dict] = []
        self.taps: List[dict] = []
        self.note: List[dict] = []
        self.n = 0

    def uid(self, p: str) -> str:
        self.n += 1
        return f'{p}{self.n}'

    def comp(self, sym, x=None, y=None, rot=0, value=None, alias=None, anchor=None, ref=None):
        i = self.uid(sym.split('-')[0][:3].upper())
        a = dict(kind='place-component', symbol=sym, id=i)
        if ref:
            a['reference'] = ref
        if anchor:
            a['pinAnchor'] = dict(pinName=anchor[0], position=dict(x=anchor[1], y=anchor[2]))
        else:
            a['position'] = dict(x=int(x), y=int(y))
        if rot:
            a['rotation'] = rot
        if value is not None:
            a['parameters'] = dict(value=value)
            a['showValue'] = True
            a['showReference'] = False
        self.place.append(a)
        if alias:
            self.note.append(dict(kind='set-display-alias', instanceId=i, text=alias))
        return i

    def text(self, x, y, s, align='start'):
        self.place.append(dict(kind='add-text', id=self.uid('T'), position=dict(x=int(x), y=int(y)), text=s,
                               alignment=align))

    def pin(self, i, p):
        return dict(kind='pin', instance=i, pin=p)

    def at(self, x, y, member=None):
        d = dict(kind='wire-at', point=dict(x=int(x), y=int(y)))
        if member:
            d['member'] = dict(instanceId=member[0], pinName=member[1])
        return d

    def connect(self, a, b, via=None):
        w = dict(kind='connect', **{'from': a, 'to': b})
        if via:
            w['via'] = [dict(x=int(x), y=int(y)) for x, y in via]
        # taps (wire-at) must come after the wire they land on: keep direct wires first
        (self.taps if 'wire-at' in (a.get('kind'), b.get('kind')) else self.direct).append(w)

    @property
    def wire(self):
        return self.direct + self.taps

    def label(self, i, p, text, stub=None):
        if stub:
            self.connect(self.pin(i, p), dict(kind='point', x=int(stub[0]), y=int(stub[1])))
        self.note.append(dict(kind='add-label', target=self.pin(i, p), text=text))

    def cap_ground(self, x, y_node, member, above=True, value=0.0):
        """cap from node (x, y_node) to a ground symbol; above or below the node."""
        if above:
            c = self.comp('capacitor', x, y_node - 50, value=_fc(value))
            g = self.comp('ground', x, y_node - 80, rot=180)
            self.connect(self.pin(c, '1'), self.pin(g, '0'))
            self.connect(self.pin(c, '2'), self.at(x, y_node, member))
        else:
            c = self.comp('capacitor', x, y_node + 50, value=_fc(value))
            g = self.comp('ground', x, y_node + 80)
            self.connect(self.pin(c, '2'), self.pin(g, '0'))
            self.connect(self.pin(c, '1'), self.at(x, y_node, member))
        return c


def build(red, sel, event, toggling, cdl, blocks, title: List[str]) -> Drawing:
    from .readable import _inst  # same instance naming as the readable netlist
    D = Drawing()
    net_of = lambda n: red.net_of(n) or n
    sup = {s.upper() for s in event.supplies}
    # ----- instances, masters, pin<->net
    insts: Dict[str, list] = {}
    for d in red.devices:
        insts.setdefault(_inst(d.name), []).append(d)
    master = lambda i: (cdl.inst_master.get(i.upper(), '') if cdl else '')
    pins_of = lambda i: (cdl.inst_pins.get(i.upper(), {}) if cdl else {})
    tied_of: Dict[str, Dict[str, str]] = {}
    for i, devs in insts.items():
        t = {}
        for d in devs:
            for role, net in (d.meta.get('tied', {}) if isinstance(d.meta, dict) else {}).items():
                if not net.startswith(i + '/'):
                    t[net.upper()] = d.terms[role]
        tied_of[i] = t
    # ----- per-net trees
    kids: Dict[str, List[Tuple[str, float]]] = {}
    parent: Dict[str, str] = {}
    for r in red.res:
        kids.setdefault(r.n1, []).append((r.n2, r.value))
        parent[r.n2] = r.n1
    ccap: Dict[str, float] = {}
    for c in red.caps:
        if not c.coupling:
            ccap[c.n1] = ccap.get(c.n1, 0.0) + c.value
    binfo = {b['net']: b for b in blocks}
    # ----- path chain: trigger net -> inst -> net -> ... (from the readable netlist's stage logic)
    from .readable import write as _w  # noqa: F401  (ordering helper below mirrors readable)
    path_insts = {i for i, devs in insts.items() if any(d.name in sel.path_devices for d in devs)}

    def in_net(i):
        for d in insts[i]:
            n = net_of(d.terms['g'])
            if n in toggling and not n.startswith(i + '/') and n.upper() not in sup:
                yield n

    def out_net(i):
        for d in insts[i]:
            for k in ('d', 's'):
                n = net_of(d.terms[k])
                if n in toggling and not n.startswith(i + '/') and n.upper() not in sup:
                    return n
        return None
    chain = []
    net = net_of(event.trigger_pin)
    seen = set()
    while net and net not in seen:
        seen.add(net)
        nxt = [i for i in path_insts if net in set(in_net(i))]
        chain.append((net, nxt[0] if nxt else None))
        net = out_net(nxt[0]) if nxt else None

    # ----- header
    for k, line in enumerate(title):
        D.text(0, -260 + 22 * k, line)

    # ----- draw
    x, y = 40, 0
    drv_member = None                       # (instance id, pin) driving the current net
    port = D.comp('port', x, y, ref=event.trigger_pin)
    drv_member = (port, 'P')
    xd = x + 20
    sym_ids: Dict[str, str] = {}
    legend_nodes: Dict[str, str] = {}       # compact node -> label text (for coupling legend)

    def node_label(n, netname):
        return netname if (n.endswith(':drv') or n == netname) else _san(n)

    def draw_gate(inst, anchor_pin_cdl, ax, ay, load=False):
        m = master(inst)
        sym, pmap = _sym(m)
        sp = pmap.get(anchor_pin_cdl, list(PIN_XY.get(sym, {'A': 0}).keys())[0])
        short = m.split('_')[0] if m else inst
        gid = D.comp(sym, anchor=(sp, ax, ay), alias=f'{inst} {short}')
        sym_ids[inst] = gid
        ox, oy = ax - PIN_XY[sym][sp][0], ay - PIN_XY[sym][sp][1]
        # tied inputs: stub left + VDD/VSS label
        k_t = 0
        for cpin, cnet in pins_of(inst).items():
            spn = pmap.get(cpin)
            if not spn or spn == sp or cnet.upper() not in tied_of.get(inst, {}):
                continue
            px, py = ox + PIN_XY[sym][spn][0], oy + PIN_XY[sym][spn][1]
            D.label(gid, spn, tied_of[inst][cnet.upper()], stub=(px - 10 - 30 * k_t, py))
            k_t += 1
        # output
        outp = next((p for p in ('Y', 'Q', 'GCLK') if p in pmap), None)
        ox_out = oy_out = None
        if outp:
            sp_o = pmap[outp]
            ox_out, oy_out = ox + PIN_XY[sym][sp_o][0], oy + PIN_XY[sym][sp_o][1]
            if load:
                onet = pins_of(inst).get(outp, '')
                b = binfo.get(onet.upper(), {})
                D.label(gid, sp_o, _san(onet.upper()) if onet else f'{inst}_out', stub=(ox_out + 10, oy_out))
                if b:
                    D.text(ox_out + 14, oy_out - 22, f'{_fc(b.get("C", 0))} lumped')
            return gid, sp_o, ox_out, oy_out
        return gid, None, None, None

    def rx_inst(hub):
        return hub.split(':', 1)[1] if ':' in hub else None

    def draw_comb(node, nx, ny, member, netname, spine_set):
        """children of `node` (at nx,ny, on a wire identified by `member`) hang below as rows."""
        yrow, tap_y, tap_member = ny, ny, member
        for child, rv in sorted(kids.get(node, []), key=lambda kv: kv[1]):
            if child in spine_set:
                continue
            yrow += ROW
            r = D.comp('resistor', nx + 40, yrow, rot=90, value=_fr(rv))
            D.connect(D.pin(r, '2'), D.at(nx, tap_y, tap_member), via=[(nx, yrow)])
            tap_y, tap_member = yrow, (r, '2')
            hx = nx + 60
            if child in kids:                                      # internal trunk node: stub + cap, recurse
                D.connect(D.pin(r, '1'), dict(kind='point', x=hx + 40, y=yrow))
                D.cap_ground(hx + 40, yrow, (r, '1'), above=False, value=ccap.get(child, 0))
                yrow = max(yrow + 40, draw_comb(child, hx, yrow, (r, '1'), netname, spine_set))
            else:                                                  # load receiver: hub cap + gate
                D.cap_ground(hx + 10, yrow, (r, '1'), above=False, value=ccap.get(child, 0))
                inst = rx_inst(child)
                cpin = next((p for p, n in pins_of(inst).items() if n.upper() == netname), 'A')
                gid, *_ = draw_gate(inst, cpin, hx + 50, yrow, load=True)
                sym, pmap = _sym(master(inst))
                D.connect(D.pin(r, '1'), D.pin(gid, pmap.get(cpin, 'A')))
            if child in legend_need:
                legend_nodes[child] = node_label(child, netname)
                D.note.append(dict(kind='add-label', target=D.pin(r, '1'), text=legend_nodes[child]))
        return yrow

    cc = [c for c in red.caps if c.coupling and net_of(c.n1) in {n for n, _ in chain}
          and net_of(c.n2) in {n for n, _ in chain}]
    legend_need = {c.n1 for c in cc} | {c.n2 for c in cc}
    max_bottom = 0
    for k, (netname, rx) in enumerate(chain):
        b = binfo.get(netname, {})
        # spine = compact nodes from the driver to the path receiver hub (or the output port)
        target = next((n for n in parent if net_of(n) == netname and
                       ((rx and n.endswith(':' + rx)) or (not rx and n == netname))), None)
        spine = []
        t = target
        while t is not None:
            spine.append(t); t = parent.get(t)
        spine = spine[::-1]
        spine_set = set(spine)
        D.text(xd, y - 150 - 25 * (k % 2), f'net {netname}: {b.get("receivers", "?")} rx ({b.get("path_rx", 0)} path), '
                            f'C {_fc(b.get("C", 0))}, R to far rx {b.get("Rmax", 0):.0f} ohm')
        member, nx = drv_member, xd           # wire carrying the current spine node, node x
        for j, n in enumerate(spine):
            lbl_target = member
            D.cap_ground(nx, y, member, above=True, value=ccap.get(n, 0))
            if j == 0 or n in legend_need:
                legend_nodes[n] = node_label(n, netname)
                D.note.append(dict(kind='add-label', target=D.pin(*lbl_target), text=legend_nodes[n]))
            has_comb = any(c not in spine_set for c, _ in kids.get(n, []))
            bottom = draw_comb(n, nx, y, member, netname, spine_set)
            max_bottom = max(max_bottom, bottom)
            if j + 1 < len(spine):
                rv = next(v for c, v in kids[n] if c == spine[j + 1])
                rc = nx + (320 if has_comb else 140)               # R centre; pin2 = rc-20 (left)
                r = D.comp('resistor', rc, y, rot=90, value=_fr(rv))
                D.connect(D.pin(*member), D.pin(r, '2'))
                member, nx = (r, '1'), rc + 40
        # next stage gate (or the output port), 40 to the right of the last node
        gx = nx + 80
        if rx:
            m = master(rx)
            cpin = next((p for p, n in pins_of(rx).items() if n.upper() == netname), None)
            gid, sp_o, ox_o, oy_o = draw_gate(rx, cpin, gx, y)
            sym, pmap = _sym(m)
            D.connect(D.pin(*member), D.pin(gid, pmap.get(cpin, 'A')))
            D.text(gx - 30, y - 105, f'stage {k + 1}: {rx} {m.split("_")[0]}')
            drv_member = (gid, sp_o)
            xd, y = ox_o + 20, oy_o
        else:
            op = D.comp('port', gx, y, ref=netname, rot=180)
            D.connect(D.pin(*member), D.pin(op, 'P'))
            D.text(gx + 20, y + 30, 'user load: WL pi 5f - 900 ohm - 5f (testbench)')

    # ----- coupling legend
    ly = max(max_bottom, 200) + 160
    D.text(40, ly - 40, 'coupling between path nets (kept explicit; Miller-type, opposite switching):')
    lx = 60
    for c in sorted(cc, key=lambda c: -c.value):
        if c.value < 5e-18:
            continue
        a, b_ = legend_nodes.get(c.n1), legend_nodes.get(c.n2)
        if not a or not b_:
            continue
        ci = D.comp('capacitor', lx, ly + 30, value=_fc(c.value))
        D.label(ci, '1', a, stub=(lx, ly - 10))
        D.label(ci, '2', b_, stub=(lx, ly + 70))
        lx += 160
    return D
