# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""pexreduce explain: where does a reduced R / C / Cc come from?

For a reduced element: its original DSPF elements (with weights), a layer Pareto, and the original DSPF lines.
  R  : original resistors by power share I^2*R at unit current from the driver to a receiver below it (exact:
       the shares sum to the effective R even with parallel paths); a merged resistor's share is split by ohms.
  C  : original caps (ground caps and coupling caps to static nets) projected onto that node, with their weights.
  Cc : the original coupling caps of that net pair.
Segments: canonical id <net>:<driver>-><receiver> (instance.pin, CDL pin names); stage k = the output net of the k-th
path stage. Re-uses the run's cached discovery simulation; no new simulation.
"""
from __future__ import annotations
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import config as C, path as P, init as INIT
from .adapters import cdl as CDL
from .reduce import lossless, netblock
from . import backends as B


def _read_lines(ix, want: List[int]) -> Dict[int, str]:
    """stream: the DSPF lines with these numbers (as read_text().splitlines() gives them), read from the net section
    that holds each (seek by the index), never the whole file"""
    import bisect
    out: Dict[int, str] = {}
    starts = list(ix.net_line)
    rest = []
    with open(ix.path, 'rb') as f:
        k_prev = None
        for no in want:
            k = bisect.bisect_right(starts, no) - 1
            if k < 0:
                rest.append(no)
                continue
            if k != k_prev:
                f.seek(ix.net_off[k])
                cur = ix.net_line[k]
                k_prev = k
            while cur <= no:
                raw = f.readline()
                if not raw:
                    break
                if cur == no:
                    out[no] = raw.decode('utf-8', 'replace').rstrip('\n').rstrip('\r')
                cur += 1
        if rest:                                           # before the first net section (rare): one pass
            f.seek(0)
            need = set(rest)
            for i, raw in enumerate(f, 1):
                if i in need:
                    out[i] = raw.decode('utf-8', 'replace').rstrip('\n').rstrip('\r')
                if i >= max(need):
                    break
    return out


class Context:
    # reduce.engine stream: the DSPF is not in memory; self.ckt (stream.StreamCircuit) loads the nets asked for
    # (focus), the polygon level is built for those nets on demand, orig_r / orig_c cover the loaded nets
    @property
    def stream(self) -> bool:
        return hasattr(getattr(self, 'ckt', None), 'focus')

    def focus(self, nets) -> None:
        """stream: load these nets (DSPF elements, polygon level) before they are explained; else nothing"""
        if self.stream:
            self.ckt.focus([n for n in nets if n])

    def focus_element(self, name: str) -> None:
        """stream: load the net(s) of a reduced element"""
        if not self.stream:
            return
        kind, e = self.element(name)
        if e is not None:
            self.focus([self.red.net_of(e.n1)] + ([self.red.net_of(e.n2)] if kind == 'Cc' else []))

    @property
    def prov(self) -> dict:
        """provenance of the reduced elements: {'R': .., 'C': .., 'Cc': ..}. Stored by the run, or (stream engine,
        reduce.provenance false) rebuilt for the loaded nets from the DSPF, per net as the run computed it"""
        if self.__dict__.get('_prov_stored') is not None:
            return self._prov_stored
        if not self.stream:
            raise SystemExit('no provenance in this run (reduce.provenance false needs reduce.engine stream)')
        from . import stream as STM
        if '_prov' not in self.__dict__:
            self._prov, self._prov_nets = dict(R={}, C={}, Cc={}), set()
            self._provb = STM.ProvBuilder(STM._Prep(self.ckt._ix, self.ckt, self.cfg), self.tol)
        todo = set(self.ckt.loaded) - self._prov_nets
        if todo:
            got = self._provb.for_nets(sorted(todo), partners=self.ckt.loaded)
            for k in ('R', 'C', 'Cc'):
                self._prov[k].update(got[k])
            self._prov_nets |= todo
        return self._prov

    @property
    def pg(self):
        if self.stream and self.__dict__.get('_pg_mem') is None:   # block stream: built for the loaded nets; an
            return self.ckt.polygon()                                # event keeps its path-cut polygon (state)
        return self.__dict__.get('_pg_mem')

    @pg.setter
    def pg(self, v):
        self.__dict__['_pg_mem'] = v

    def _origs(self):
        """stream: name -> loaded DSPF element; extended by what focus() appended since (it only appends)"""
        res, caps = self.ckt.res, self.ckt.caps
        o = self.__dict__.get('_orig_maps')
        if o is None or o[2] > len(res) or o[3] > len(caps):
            o = ({}, {}, 0, 0)
        for r in res[o[2]:]:
            o[0][r.name] = r
        for c in caps[o[3]:]:
            o[1][c.name] = c
        self._orig_maps = o = (o[0], o[1], len(res), len(caps))
        return o

    @property
    def orig_r(self):
        return self._origs()[0] if self.stream else self.__dict__['_orig_r']

    @orig_r.setter
    def orig_r(self, v):
        self.__dict__['_orig_r'] = v

    @property
    def orig_c(self):
        return self._origs()[1] if self.stream else self.__dict__['_orig_c']

    @orig_c.setter
    def orig_c(self, v):
        self.__dict__['_orig_c'] = v

    def __init__(self, cfg_path, event: Optional[str] = None, tol: Optional[float] = None):
        self.cfg, evs = C.load(cfg_path)
        if self.cfg.get('mode') == 'internal':              # the cut, as the block run its `run` made
            from . import internal as I
            self.cfg = I.block_cfg(self.cfg, event)
        self.block = self.cfg.get('mode') == 'block'
        B.use(self.cfg).REUSE = True
        self.tol = tol if tol is not None else float(self.cfg['reduce']['tol'][0])
        inp = self.cfg['input']
        self.dspf_path = inp['netlist']
        from . import state as ST
        if self.block:                                       # whole netlist; stages = cells in logic-depth order
            st = ST.load(self.cfg, 'block', self.tol)
            if st is None:
                st = self._build_block(ST)
            self.ckt, self.cinfo, self.sel, self.tog = st['ckt'], st['cinfo'], st['sel'], st['tog']
            self.red, rep, self.pg = st['red'], st['rep'], st['pg']
            from .block import stand_ins
            from .reduce import netblock as NB
            self.ev, _ = stand_ins(self.ckt, NB.supply_nets(self.ckt, self.cfg['supplies'] or None))
            if self.pg is None and not self.stream:
                from .reduce import polygon
                self.pg = polygon.build(self.ckt)
            self.state_source = 'loaded' if st.get('_loaded', True) else 'rebuilt'
            self._finish(rep)
            return
        self.ev = next((e for e in evs if e.name == event), evs[0]) if event else evs[0]
        st = ST.load(self.cfg, self.ev.name, self.tol)
        if st is not None:                                   # saved by run / an earlier call: ~1 s
            self.ckt, self.cinfo, self.sel, self.tog = st['ckt'], st['cinfo'], st['sel'], st['tog']
            self.red, rep, self.pg = st['red'], st['rep'], st['pg']
            self.state_source = 'loaded'
        else:                                                # rebuild (discovery from its cache + reduction)
            self.ckt = B.read_netlist(self.cfg)
            clean = lossless.cleanup(self.ckt) if self.cfg['reduce']['lossless'] else self.ckt
            self.cinfo = CDL.read(inp['cdl'], inp.get('cdl_top') or inp['top']) if inp.get('cdl') else None
            init_nets, _ = INIT.resolve(self.ckt, self.ev.init, self.ev.supplies) if self.ev.init else ({}, [])
            wd = Path(self.cfg['output_dir']) / self.ev.name
            states = P.discover(self.ckt, self.ev, wd / 'discover', init_nets=init_nets)
            self.sel = P.classify(self.ckt, self.ev, states)
            self.tog = {n for n, s in states.items() if s.toggles}
            rep: list = []
            self.red = netblock.compact(P.cut(clean, self.sel, self.ev), self.sel.path_devices, self.tog, tol=self.tol,
                                        report=rep, r_floor=float(self.cfg['reduce']['r_floor']),
                                        keep_cc=bool(self.cfg['reduce']['coupling']['explicit_between_toggling']),
                                   **netblock.limits(self.cfg, self.ev.supplies))
            from .reduce import polygon
            self.pg = polygon.build(P.cut(self.ckt, self.sel, self.ev))
            ST.save(self.cfg, self.ev.name, self.tol, ckt=self.ckt, cinfo=self.cinfo, sel=self.sel, tog=self.tog,
                    red=self.red, rep=rep, pg=self.pg)
            self.state_source = 'rebuilt'
        self._finish(rep)

    def _build_block(self, ST) -> dict:
        """block mode, no saved state: read, reduce the whole netlist (as `run` does) and save it"""
        from .block import stand_ins, reduce_level
        inp = self.cfg['input']
        if self.cfg['reduce'].get('engine') == 'stream':        # the streaming build, netlists to a scratch folder
            import copy as _c
            import tempfile
            from . import stream as STM
            cfg = _c.deepcopy(self.cfg)
            cfg['reduce']['tol'] = [self.tol]
            cfg['levels']['polygon'] = {'netlist': False, 'sim': False}
            with tempfile.TemporaryDirectory(prefix='pexreduce_state_') as td:
                ckt, levels, _, sup = STM.block_netlists(cfg, Path(td), log=lambda *a: None)
            L = levels[-1]
            cinfo = CDL.read(inp['cdl'], inp.get('cdl_top') or inp.get('top') or ckt.name) if inp.get('cdl') else None
            _, sel = stand_ins(ckt, sup)
            st = dict(ckt=ckt, cinfo=cinfo, sel=sel, tog=set(ckt.nets), red=L['ckt'], rep=L['rep'], pg=None)
            ST.save(self.cfg, 'block', self.tol, **st)
            st['_loaded'] = False
            return st
        ckt = B.read_netlist(self.cfg)
        clean = lossless.cleanup(ckt) if self.cfg['reduce']['lossless'] else ckt
        sup = netblock.supply_nets(ckt, self.cfg['supplies'] or None)
        cinfo = CDL.read(inp['cdl'], inp.get('cdl_top') or inp.get('top') or ckt.name) if inp.get('cdl') else None
        rep: list = []
        red = reduce_level(self.cfg, clean, self.tol, sup, report=rep)
        _, sel = stand_ins(ckt, sup)
        from .reduce import polygon
        st = dict(ckt=ckt, cinfo=cinfo, sel=sel, tog=set(ckt.nets), red=red, rep=rep, pg=polygon.build(ckt))
        ST.save(self.cfg, 'block', self.tol, **st)
        st['_loaded'] = False
        return st

    def _finish(self, rep):
        self.blocks = {b['net']: b for b in rep if b.get('kind') in ('block', 'lumped')}
        self._prov_stored = next((b for b in rep if b.get('kind') == 'provenance'), None)
        if not self.stream:
            self.orig_r = {r.name: r for r in self.ckt.res}
            self.orig_c = {c.name: c for c in self.ckt.caps}
        self._src_lines = None
        from . import report
        report.set_run(self.cfg['output_dir'], self.ev.name)

    # ---------------------------------------------------------------- pi level (built on demand from self.red)
    @property
    def pi(self):
        if getattr(self, '_pi', None) is None:
            from .reduce import pi as PI
            self._pi, self.pi_info = PI.for_reduced(self.red, self.sel, self.ev, self.cinfo, self.tog)
        return self._pi

    def pi_contributors(self, name: str) -> Tuple[str, float, List[Tuple[str, float, str]]]:
        """a pi element -> (kind, value, [(original element, weight, layer)]) through the reduced elements it was
        built from (R: the reduced R on the driver -> receiver path; C: the shares of reduced caps it took)"""
        pi = self.pi
        e = next((x for x in list(pi.res) + list(pi.caps) if x.name == name), None)
        if e is None:
            raise KeyError(f'no pi element {name!r}')
        kind = 'R' if e in pi.res else ('Cc' if e.coupling else 'C')
        out: List[Tuple[str, float, str]] = []
        for red_name, frac in pi.prov.get(name, []):
            try:
                _, _, sub = self.contributors(red_name)
            except KeyError:
                continue
            out += [(o, w * frac, lay) for o, w, lay in sub]
        return kind, e.value, out

    # ---------------------------------------------------------------- elements
    def element(self, name: str):
        """(kind, element) of a reduced element name (the first R, else the first C of that name)"""
        red = self.red
        key = (id(red), len(red.res), len(red.caps))
        if self.__dict__.get('_elem_key') != key:          # one map per reduced circuit (was a scan per call)
            m: dict = {}
            for r in red.res:
                m.setdefault(r.name, ('R', r))
            for c in red.caps:
                m.setdefault(c.name, (('Cc' if c.coupling else 'C'), c))
            self._elem, self._elem_key = m, key
        return self._elem.get(name, (None, None))

    def contributors(self, name: str) -> Tuple[str, float, List[Tuple[str, float, str]]]:
        """-> (kind, value, [(original element, weight in ohm or F, layer)])"""
        kind, e = self.element(name)
        if kind is None:
            raise KeyError(f'no reduced element {name!r}')
        self.focus_element(name)
        out: List[Tuple[str, float, str]] = []
        if kind == 'R':
            for clean_name, drop, origs in self.prov['R'].get(name, []):
                tot = sum(self.orig_r[o].value for o in origs if o in self.orig_r) or 1.0
                for o in origs:
                    if o in self.orig_r:
                        out.append((o, drop * self.orig_r[o].value / tot, self.orig_r[o].layer))
        else:
            src = self.prov['C'].get(name, []) if kind == 'C' else self.prov['Cc'].get(name, [])
            for o, w in src:
                c = self.orig_c.get(o)
                lay = '/'.join(c.layers) if c is not None and c.layers else '?'
                if c is not None and c.coupling and kind == 'C':
                    lay += ' (Cc to static net, grounded)'
                out.append((o, w, lay))
        return kind, e.value, out

    @staticmethod
    def pareto(contrib) -> List[Tuple[str, float, float, float]]:
        agg: Dict[str, float] = defaultdict(float)
        for _, w, lay in contrib:
            agg[lay] += w
        tot = sum(agg.values()) or 1.0
        rows, cum = [], 0.0
        for lay, w in sorted(agg.items(), key=lambda kv: -kv[1]):
            cum += w
            rows.append((lay, w, 100 * w / tot, 100 * cum / tot))
        return rows

    def dspf_lines(self, names) -> List[Tuple[int, str]]:
        if self.stream:                                    # the DSPF is not read whole: only the lines asked for
            want = sorted({no for no in (self.ckt.lines.get(n) for n in names) if no})
            return sorted(_read_lines(self.ckt._ix, want).items())
        if self._src_lines is None:
            self._src_lines = Path(self.dspf_path).read_text(errors='replace').splitlines()
        out = []
        for n in names:
            no = self.ckt.lines.get(n)
            if no:
                out.append((no, self._src_lines[no - 1]))
        return sorted(out)

    # ---------------------------------------------------------------- segments
    def segments(self) -> List[dict]:
        """Event-path segments in stage order: driver output net -> path receiver."""
        return segment_list(self.red, self.sel, self.ev, self.cinfo, self.tog)

    def input_segments(self, nets) -> List[dict]:
        """input nets (a port that feeds path cells) as stage 0 segments, for --net NAME in every mode"""
        ports = {p.upper() for p in self.red.ports}
        want = [n for n in nets if n.upper() in ports]
        if not want:
            return []
        return [x for x in segment_list(self.red, self.sel, self.ev, self.cinfo, self.tog, inputs=want)
                if x['stage'] == 0 and x['net'] in {n.upper() for n in want}]

    def net_elements(self, net: str) -> List[str]:
        return net_elements(self.red, net)


def net_element_index(red) -> Dict[str, List[str]]:
    """net (upper) -> its element names, as net_elements() for every net at once (one pass over the elements;
    per net it would scan the whole netlist once per net: quadratic on a block with thousands of stages)"""
    rs, cg, cc = defaultdict(list), defaultdict(list), defaultdict(list)
    key = lambda n: (red.net_of(n) or n).upper()
    for r in red.res:
        rs[key(r.n1)].append(r.name)
    for c in red.caps:
        if not c.coupling:
            cg[key(c.n1)].append(c.name)
        else:
            for k in {key(c.n1), key(c.n2)}:
                cc[k].append(c.name)
    return {k: rs.get(k, []) + cg.get(k, []) + cc.get(k, []) for k in set(rs) | set(cg) | set(cc)}


def net_elements(red, net: str) -> List[str]:
    up = net.upper()
    ok = lambda n: (red.net_of(n) or n).upper() == up
    names = [r.name for r in red.res if ok(r.n1)]
    names += [c.name for c in red.caps if not c.coupling and ok(c.n1)]
    names += [c.name for c in red.caps if c.coupling and (ok(c.n1) or ok(c.n2))]
    return names


class PiView:
    """the pi level seen through the reduced-level interface: explain / whatif code for `reduced` runs unchanged on it
    (elements, contributors to the original DSPF elements and layers, net elements, drawings)"""

    def __init__(self, ctx):
        self._ctx = ctx
        self.red = ctx.pi

    def __getattr__(self, k):
        return getattr(self._ctx, k)

    def contributors(self, name):
        return self._ctx.pi_contributors(name)

    def element(self, name):
        for r in self.red.res:
            if r.name == name:
                return 'R', r
        for c in self.red.caps:
            if c.name == name:
                return ('Cc' if c.coupling else 'C'), c
        return None, None

    def net_elements(self, net):
        return net_elements(self.red, net)


def _pi_summary(ctx, sel_segs, off_path) -> None:
    """--mode pi: one line per stage (R, C1, C2, Cc, receivers moved), then the reduced-style report follows"""
    from . import report
    pi = ctx.pi
    info = {i['net'].upper(): i for i in ctx.pi_info}
    rows = []
    for net, seg in [(s['net'], s) for s in sel_segs] + [(n.upper(), None) for n in off_path]:
        i = info.get(net.upper(), {})
        if 'kept' in i:
            print(f"{net}: kept as reduced ({i['kept']})")
            continue
        drv, tgt = i.get('driver'), i.get('target')
        on = lambda n: (pi.net_of(n) or n).upper() == net.upper()
        r = next((x for x in pi.res if on(x.n1)), None)
        c1 = sum(c.value for c in pi.caps if not c.coupling and c.n1 == drv)
        c2 = sum(c.value for c in pi.caps if not c.coupling and c.n1 == tgt)
        cc = sum(c.value for c in pi.caps if c.coupling and (on(c.n1) or on(c.n2)))
        moved = (f"receivers at the receiver end: {', '.join(i.get('to_target') or []) or '-'}; "
                 f"at the driver end: {', '.join(i.get('to_driver') or []) or '-'}")
        print(f"pi {'stage ' + str(seg['stage']) + ' ' if seg else ''}{net}: {drv} -- R {r.value:.1f} ohm -- {tgt};  "
              f"C1 {c1 * 1e15:.3f} fF, C2 {c2 * 1e15:.3f} fF, Cc {cc * 1e15:.3f} fF;  {moved}")
        rows.append([seg['stage'] if seg else '', net, f'{r.value:.1f} ohm' if r else '', f'{c1 * 1e15:.3f} fF',
                     f'{c2 * 1e15:.3f} fF', f'{cc * 1e15:.3f} fF', moved])
    if rows:
        report.table('Pi level (one C1 - R - C2 per net)', ['stage', 'net', 'R driver -> receiver', 'C1 (driver end)',
                                                            'C2 (receiver end)', 'Cc', 'receivers'], rows,
                     f'from reduced tol {ctx.tol}; caps split by position: total C and the Elmore delay to the path '
                     'receiver are kept')
        if report.REC is not None:
            report.REC.headline = '; '.join(f'stage {r[0]}: R {r[2]}, C1 {r[3]}, C2 {r[4]}' for r in rows)


def segment_list(red, sel, ev, cinfo, tog, inputs=()) -> List[dict]:
    """Event-path segments in stage order (stage 0 = trigger net, then path cells by (level, name)). inputs: input
    nets (block mode) added as stage 0 segments: the port to its path receivers."""
    from .emit import canvas_gate
    cells, _, _ = canvas_gate.collect(red, sel, ev, cinfo, tog)
    src = getattr(ev, 'sources', None)                  # block mode: every input port is a source, no trigger stage
    if src:
        canvas_gate.levels_bfs(cells, list(src))
    else:
        canvas_gate.levels(cells, ev.trigger_pin)
    path = sorted([c for c in cells.values() if c.role == 'path'], key=lambda c: (c.level, c.name))
    recv = defaultdict(list)
    for c in path:
        for p, n in c.ins.items():
            recv[n].append(f'{c.name}.{p}')
    segs = []
    trig = ev.trigger_pin.upper()
    if not src and (trig in recv or trig in red.nets):
        segs.append(dict(stage=0, net=trig, driver=f'port {ev.trigger_pin}', receivers=recv.get(trig, [])))
    for n in inputs:
        if n.upper() in recv and not any(x['net'] == n.upper() for x in segs):
            segs.append(dict(stage=0, net=n.upper(), driver=f'port {n}', receivers=recv[n.upper()]))
    for k, c in enumerate(path, 1):
        for p, n in c.outs.items():
            rx = recv.get(n, []) or ([f'port {n}'] if n in {o.upper() for o in sel.outputs} else [])
            segs.append(dict(stage=k, net=n, driver=f'{c.name}.{p}', receivers=rx))
    idx = net_element_index(red) if len(segs) > 8 else None
    for s in segs:
        s['ids'] = [f"{s['net']}:{s['driver'].replace('port ', '')}->{r.replace('port ', '')}" for r in s['receivers']]
        s['elements'] = list(idx.get(s['net'].upper(), [])) if idx is not None else net_elements(red, s['net'])
        s['cell'] = '' if s['driver'].startswith('port') else s['driver'].split('.')[0]
    return segs


def _inst_stage(segs, inst):
    inst = inst.upper()
    hit = [s for s in segs if s['driver'].upper().startswith(inst + '.')]
    if not hit:
        raise SystemExit(f'--inst {inst}: no path segment driven by this instance; use --list')
    return hit[0]['stage']


def _listify(v):
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def select_segments(segs, stages=None, insts=None, nets=None) -> List[dict]:
    """stages / instances (the net after the instance) / path nets -> segments, in stage order, no repeats"""
    want = []
    for k in _listify(stages):
        hit = [s for s in segs if s['stage'] == int(k)]
        if not hit:
            raise SystemExit(f'no stage {k}; use explain --list')
        want += hit
    for i in _listify(insts):
        st = _inst_stage(segs, str(i))
        want += [s for s in segs if s['stage'] == st and s['driver'].upper().startswith(str(i).upper() + '.')]
    for n in _listify(nets):
        want += [s for s in segs if s['net'] == str(n).upper()]
    out, seen = [], set()
    for s in sorted(want, key=lambda s: (s['stage'], s['net'])):
        if (s['stage'], s['net']) not in seen:
            seen.add((s['stage'], s['net']))
            out.append(s)
    return out


def _overview(ctx, sel_segs, mode):
    """the reduced gate-level schematic with the explained stage(s) highlighted (generated, no hand edits)"""
    if not sel_segs or ctx.cinfo is None:
        return
    from .emit import svg_schem
    tag = '_'.join(str(s['stage']) for s in sel_segs)
    path = Path(ctx.cfg['output_dir']) / ctx.ev.name / 'explain' / f'overview_stage{tag}.svg'
    title = [f"{ctx.cfg['name']} {ctx.ev.name}: explain ({mode}) stage(s) {tag.replace('_', ', ')}",
             'red: the explained net(s); [sK] = stage; drawn from the reduced netlist (tol ' + str(ctx.tol) + ')']
    try:
        p = svg_schem.overview_svg(ctx.red, ctx.sel, ctx.ev, ctx.cinfo, ctx.tog, title, path,
                                   dict(nets={s['net']: f"stage {s['stage']}: explained" for s in sel_segs},
                                        cells={s['cell']: f"stage {s['stage']} driver" for s in sel_segs if s['cell']}))
        print(f'overview (highlighted): {p}')
    except Exception as e:
        print(f'overview failed: {e}')


def stage_summary(ctx, seg) -> list:
    """one row: stage, id, elements, R max, top R layer, Cg, top C layer, Cc"""
    rs, cs, ccs, rc, cc_ = [], [], [], [], []
    for n in seg['elements']:
        kind, val, contrib = ctx.contributors(n)
        if kind == 'R':
            rs.append(val); rc += contrib
        elif kind == 'C':
            cs.append(val); cc_ += contrib
        else:
            ccs.append(val)
    top = lambda contrib: (lambda p: f'{p[0][0]} {p[0][2]:.0f}%' if p else '')(Context.pareto(contrib))
    return [seg['stage'], ', '.join(seg['ids']) or seg['net'], len(seg['elements']),
            f'{max(rs):.1f} ohm' if rs else '', top(rc), f'{sum(cs) * 1e15:.3f} fF', top(cc_),
            f'{sum(ccs) * 1e15:.3f} fF']


STAGE_HEAD = ['stage', 'segment', 'elements', 'R max (driver->receiver)', 'top R layer', 'Cg', 'top C layer', 'Cc']


# -------------------------------------------------------------------- formatting
def _unit(kind, v):
    return f'{v:.2f} ohm' if kind == 'R' else f'{v * 1e15:.4f} fF'


def report_element(ctx: Context, name: str, lines_out=None) -> str:
    kind, value, contrib = ctx.contributors(name)
    rows = Context.pareto(contrib)
    acc = sum(w for _, w, _ in contrib)
    out = [f'{name}  ({kind}) = {_unit(kind, value)}   from {len(contrib)} original DSPF elements '
           f'(sum of contributions {_unit(kind, acc)})',
           f'  {"layer":28s} {"value":>14s} {"share":>7s} {"cum":>7s}']
    for lay, w, pc, cum in rows:
        out.append(f'  {lay:28s} {_unit(kind, w):>14s} {pc:6.1f}% {cum:6.1f}%')
    if lines_out is not None:
        lines_out.append(f'# {name} ({kind}) = {_unit(kind, value)}')
        weight = {o: w for o, w, _ in contrib}
        for no, text in ctx.dspf_lines(weight):
            nm = text.split()[0]
            lines_out.append(f'{no:>8d}  w={_unit(kind, weight.get(nm, 0))}  {text}')
        lines_out.append('')
    return '\n'.join(out)


def main(args) -> int:
    from . import report
    ctx = Context(args.config, args.event, args.tol)
    lines: Optional[list] = [] if args.lines else None
    mode = getattr(args, 'mode', 'reduced')
    if report.REC is not None:
        report.REC.mode = mode
    print(f'{ctx.cfg["name"]}: event {ctx.ev.name}, tol {ctx.tol}; reduced {ctx.red.stats()}')
    segs = ctx.segments()
    stages, insts, nets = _listify(args.stage), _listify(getattr(args, 'inst', None)), _listify(args.net)
    if args.list or not (nets or stages or insts or args.element):
        for s in segs:
            print(f"stage {s['stage']}: {', '.join(s['ids']) or s['net']}   ({len(s['elements'])} reduced elements)")
        if report.REC is not None:
            report.REC.what, report.REC.mode = 'list', ''
            report.REC.headline = f'{len(segs)} path segments'
            report.table('Path segments (stage K = the net after the K-th path cell)', STAGE_HEAD,
                         [stage_summary(ctx, s) for s in segs])
        return 0
    sel_segs = select_segments(segs, stages, insts, [n for n in nets if n.upper() in {s['net'] for s in segs}])
    off_path = [n for n in nets if n.upper() not in {s['net'] for s in segs}]
    if off_path and mode in ('polygon', 'pi'):           # an input net: the port to its receivers (stage 0)
        extra = ctx.input_segments(off_path)
        sel_segs = extra + sel_segs
        off_path = [n for n in off_path if n.upper() not in {x['net'] for x in extra}]
    ctx.focus([s['net'] for s in sel_segs] + off_path)            # stream: load these nets from the DSPF
    what = ' '.join([f'stage {s["stage"]}' for s in sel_segs] + [f'net {n}' for n in off_path]
                    + (['elements'] if args.element else []))
    if report.REC is not None:
        report.REC.what = what
    if mode == 'pi':                                     # same report as reduced, on the pi elements
        _pi_summary(ctx, sel_segs, off_path)
        ctx = PiView(ctx)
        for s in sel_segs:
            s['elements'] = ctx.net_elements(s['net'])
    if mode == 'polygon':
        from . import explain_polygon as EP
        if not sel_segs:
            raise SystemExit('--mode polygon: select path segment(s) with --stage K / --inst I (or --net of a path net)')
        rows = []
        for s in sel_segs:
            print(EP.report(ctx, s, Path(ctx.cfg['output_dir']) / ctx.ev.name / 'polygon', names=args.element))
            print()
            rows.append(EP.summary_row(ctx, s))
            if getattr(args, 'canvas', False):
                EP.canvas(ctx, s, Path(ctx.cfg['output_dir']) / ctx.ev.name / 'polygon')
        _overview(ctx, sel_segs, 'polygon')
        report.table('Polygon level, per stage', EP.SUMMARY_HEAD, rows,
                     'chain = the least-resistance physical path from the driver to one path receiver terminal')
        if report.REC is not None:
            report.REC.headline = '; '.join(f'stage {r[0]}: chain {r[4]} shapes, {r[5]}' for r in rows)
        return 0
    groups: List[tuple] = []                                 # (title, element names, segment or None)
    if args.element:
        groups.append(('elements', list(args.element), None))
    for n in off_path:
        groups.append((f'net {n.upper()}', ctx.net_elements(n), None))
    for s in sel_segs:
        groups.append((f"stage {s['stage']}: {', '.join(s['ids'])}", s['elements'], s))
    all_names: List[str] = []
    for title, names, seg in groups:
        print(f'\n=== {title}')
        totals: Dict[str, list] = defaultdict(list)
        for n in names:
            print(report_element(ctx, n, lines))
            kind, _, contrib = ctx.contributors(n)
            totals[kind] += contrib
        if len(names) > 1:
            for kind, contrib in totals.items():
                print(f'\nall {kind} of {title.split(":")[0]}, by layer:')
                rows = Context.pareto(contrib)
                for lay, w, pc, cum in rows:
                    print(f'  {lay:28s} {_unit(kind, w):>14s} {pc:6.1f}% {cum:6.1f}%')
                report.table(f'{title.split(":")[0]}: all {kind} by layer', ['layer', 'value', 'share', 'cum'],
                             [[lay, _unit(kind, w), f'{pc:.1f}%', f'{cum:.1f}%'] for lay, w, pc, cum in rows[:8]])
        if seg is not None:                               # ASCII + SVG of the segment: always
            od = Path(ctx.cfg['output_dir']) / ctx.ev.name / (f'tol{ctx.tol}' if mode != 'pi' else f'pi_tol{ctx.tol}')
            try:
                draw_segment(ctx, seg, od)
            except Exception as e:
                print(f'  (segment drawing skipped: {e})')
            if getattr(args, 'canvas', False):            # Analog Canvas document: on request
                canvas_reduced(ctx, seg, od)
        all_names += names
    if sel_segs:
        rows = [stage_summary(ctx, s) for s in sel_segs]
        if report.REC is not None:                       # summary first on the page
            report.REC.blocks.insert(0, ('table', 'Selected stages', STAGE_HEAD, rows, ''))
            if mode != 'pi':
                report.REC.headline = '; '.join(f'stage {r[0]}: R max {r[3]} ({r[4]}), Cg {r[5]} ({r[6]})' for r in rows)
        if len(sel_segs) > 1:
            print('\nsummary of the selected stages:')
            print('  ' + ' | '.join(STAGE_HEAD))
            for r in rows:
                print('  ' + ' | '.join(str(x) for x in r))
    elif report.REC is not None:
        report.table('Elements', ['element', 'kind', 'value', 'top layer'],
                     [[n, k, _unit(k, v), (lambda p: f'{p[0][0]} {p[0][2]:.0f}%' if p else '')(Context.pareto(c))]
                      for n in all_names for k, v, c in [ctx.contributors(n)]])
    _overview(ctx, sel_segs, 'reduced')
    if lines is not None:
        Path(args.lines).write_text('\n'.join(lines) + '\n')
        print(f'\nDSPF lines -> {Path(args.lines).resolve()}')
    if getattr(args, 'canvas', False) and not sel_segs:
        print('canvas: select a path segment with --stage K (or --net of a path net)')
    return 0


# -------------------------------------------------------------------- one segment: chain from driver to path receiver
def segment_chain(ctx: Context, seg: dict):
    """-> (chain nodes from the driver node to the path-receiver hub, R names on the chain, receiver hub)"""
    net = seg['net']
    parent, rname = {}, {}
    for r in ctx.red.res:
        if (ctx.red.net_of(r.n1) or '').upper() == net:
            parent[r.n2] = r.n1
            rname[r.n2] = r.name
    rx = seg['receivers'][0] if seg['receivers'] else ''
    inst = rx.split('.')[0].replace('port ', '')
    hub = next((n for n in parent if n.upper() in (f'{net}:{inst}'.upper(), inst.upper())), None)
    chain, rs = [], []
    x = hub
    while x is not None:
        chain.append(x)
        if x in rname:
            rs.append(rname[x])
        x = parent.get(x)
    if not chain:                                  # lumped net: one node
        nodes = [n for n, nd in ctx.red.nodes.items() if nd.net.upper() == net]
        chain = nodes[:1]
    return chain[::-1], rs[::-1], hub


def _top_layers(ctx, name, k=2):
    _, _, contrib = ctx.contributors(name)
    rows = Context.pareto(contrib)
    return ', '.join(f'{lay.split(" ")[0]} {pc:.0f}%' for lay, _, pc, _ in rows[:k])


def segment_items(ctx: Context, seg: dict):
    """the segment as a list: [('node', cap_or_None, node), ('R', res, None), ...] + summary lines"""
    chain, rs, hub = segment_chain(ctx, seg)
    cap_of = {c.n1: c for c in ctx.red.caps if not c.coupling}
    res_of = {r.name: r for r in ctx.red.res}
    items = []
    for k, node in enumerate(chain):
        if k > 0:
            items.append(('R', res_of[rs[k - 1]], None))
        items.append(('node', cap_of.get(node), node))
    net_elems = set(ctx.net_elements(seg['net']))
    on_chain = set(rs) | {cap_of[n].name for n in chain if n in cap_of}
    off_c = sum(c.value for c in ctx.red.caps if c.name in net_elems and not c.coupling and c.name not in on_chain)
    cc = sorted([c for c in ctx.red.caps if c.coupling and c.name in net_elems], key=lambda c: -c.value)
    summary = [f'off-chain C of this net (other receivers / branches): {off_c * 1e15:.3f} fF',
               f'coupling kept explicit: {len(cc)} caps, {sum(c.value for c in cc) * 1e15:.3f} fF total'] + \
              [f'  {c.name}: {c.value * 1e15:.3f} fF  ({_top_layers(ctx, c.name)})' for c in cc[:4]]
    return items, summary


def segment_ascii(ctx: Context, seg: dict) -> str:
    """Exact-by-construction text drawing: driver -- R -- receiver, every node's cap hanging below it."""
    items, summary = segment_items(ctx, seg)
    drv = seg['driver']
    rx = seg['receivers'][0] if seg['receivers'] else ''
    W = 26                                              # column width per node / resistor
    top, l1, l2, l3, l4 = [drv + ' ──'], [' ' * (len(drv) + 3)], [' ' * (len(drv) + 3)], [' ' * (len(drv) + 3)], [' ' * (len(drv) + 3)]
    for kind, e, *_ in items:
        if kind == 'R':
            box = f'[ {e.name} {e.value:.0f}Ω ]'
            top.append(box.center(W, '─'))
            lay = _top_layers(ctx, e.name)
            l1.append(lay.center(W)); l2.append(' ' * W); l3.append(' ' * W); l4.append(' ' * W)
        else:
            top.append('┬' if e is not None else '─')
            if e is not None:
                l1.append('│'); l2.append(f'= {e.value * 1e15:.3f}fF {e.name}'); l3.append('⏚'); l4.append(_top_layers(ctx, e.name))
            else:
                l1.append(' '); l2.append(' '); l3.append(' '); l4.append(' ')
    top.append('── ' + rx)
    # cap text goes on its own lines below, keyed by column, to avoid clipping
    out = [''.join(top), ''.join(l1)]
    col = len(drv) + 3
    caps = []
    for kind, e, *_ in items:
        if kind == 'R':
            col += W
        else:
            if e is not None:
                caps.append((col, f'│ {e.name} = {e.value * 1e15:.3f} fF   ({_top_layers(ctx, e.name)})'))
            col += 1
    for c, t in reversed(caps):                        # rightmost first so earlier columns' bars stay visible
        line = [' '] * (c + len(t) + 1)
        for c2, _ in caps:
            if c2 < c:
                line[c2] = '│'
        line[c:c + len(t)] = list(t)
        out.append(''.join(line).rstrip())
    out.append(' ' * (len(drv) + 3) + '(each "│ C = …" hangs from the ┬ above it to ground)')
    return '\n'.join([f"segment {seg['ids'][0] if seg['ids'] else seg['net']}  (stage {seg['stage']}, tol {ctx.tol})"] + out + [''] + summary)


def segment_svg(ctx: Context, seg: dict, path, mark=None) -> Path:
    """Exact-by-construction SVG of the segment (no router): every line is placed by this code. Every node
    carries its name (blue, for --insert); mark: what-if highlights (see emit/marks.py)."""
    from .emit import marks as MK
    mark = mark or {}
    hl = mark.get('elems') or {}
    items, summary = segment_items(ctx, seg)
    drv, rx = seg['driver'], (seg['receivers'][0] if seg['receivers'] else '')
    on = {e.name for kind, e, *_ in items if e is not None}
    off = [n for n in hl if n not in on]
    notes = ([f'{len(off)} changed element(s) not on this chain (other receivers / Cc): ' + ', '.join(off[:5])
              + (' ...' if len(off) > 5 else '')] if off else [])
    hel, yh = MK.header(mark, notes, 20, 72)
    nres = len(mark.get('par') or []) + len(mark.get('ser') or [])
    el, x, y = [], 160, max(150, int(yh + 15 * nres + 95))
    el += hel
    pos = {}
    first = True
    T = lambda x, y, t, a='middle', s=13: el.append(f'<text x="{x}" y="{y}" text-anchor="{a}" font-size="{s}" font-family="sans-serif">{t}</text>')
    Lw = lambda x1, y1, x2, y2: el.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="black" stroke-width="2"/>')
    T(20, 30, f"segment {seg['ids'][0] if seg['ids'] else seg['net']}  (stage {seg['stage']}, tol {ctx.tol})", 'start', 15)
    T(20, 50, 'values: reduced netlist; layer shares: pexreduce explain (power share for R, weights for C)', 'start', 12)
    T(x - 10, y + 5, drv, 'end'); el.append(f'<circle cx="{x}" cy="{y}" r="4" fill="white" stroke="black"/>')
    for kind, e, nd in items:
        if kind == 'R':
            if e.name in hl:
                el.append(MK.elem_box(x + 24, y - 14, x + 116, y + 14))
                el.append(MK._t(x + 70, y + 46, hl[e.name], 11, 'middle'))
            Lw(x, y, x + 30, y)
            pts = ' '.join(f'{x + 30 + 8 * i},{y + (-8 if i % 2 else 8) if 0 < i < 10 else y}' for i in range(11))
            el.append(f'<polyline points="{pts}" fill="none" stroke="black" stroke-width="2"/>')
            Lw(x + 110, y, x + 140, y)
            T(x + 70, y - 18, f'{e.name}  {e.value:.0f} Ω'); T(x + 70, y + 28, _top_layers(ctx, e.name), s=12)
            x += 140
        else:
            pos[nd] = (x, y)
            el.append(MK.node_name(x, y, nd, -40))
            first = False
            if e is not None and e.name in hl:
                el.append(f'<circle cx="{x}" cy="{y + 64}" r="16" fill="none" stroke="#d00" stroke-width="2"/>')
                el.append(MK._t(x + 22, y + 100, hl[e.name], 11))
            if e is not None:
                el.append(f'<circle cx="{x}" cy="{y}" r="4" fill="black"/>')
                Lw(x, y, x, y + 60); Lw(x - 16, y + 60, x + 16, y + 60); Lw(x - 16, y + 68, x + 16, y + 68)
                Lw(x, y + 68, x, y + 100)
                for i, w in enumerate((16, 10, 4)):
                    Lw(x - w, y + 100 + 5 * i, x + w, y + 100 + 5 * i)
                T(x + 22, y + 68, f'{e.name} = {e.value * 1e15:.3f} fF', 'start', 12)
                T(x + 22, y + 84, _top_layers(ctx, e.name), 'start', 11)
            Lw(x, y, x + 60, y) if True else None
            x += 60
    el.append(f'<circle cx="{x}" cy="{y}" r="4" fill="white" stroke="black"/>'); T(x + 10, y + 5, rx, 'start')
    mel, mnotes = MK.draw(pos, mark, 72)
    el += mel + MK.header({}, mnotes, 20, yh)[0]
    for k, t in enumerate(summary):
        T(20, y + 160 + 18 * k, t.replace('<', '&lt;'), 'start', 12)
    w, h = max(x + 260, 900), y + 180 + 18 * len(summary)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
                    f'<rect width="100%" height="100%" fill="white"/>{"".join(el)}</svg>\n')
    return path


def draw_segment(ctx: Context, seg: dict, out_dir, log=print, mark=None, name=None) -> dict:
    """ASCII (printed + .txt) and SVG of one segment; both exact by construction (no canvas router)."""
    out_dir = Path(out_dir)
    txt = segment_ascii(ctx, seg)
    stem = out_dir / (name or f"segment_stage{seg['stage']}")
    stem.parent.mkdir(parents=True, exist_ok=True)
    Path(str(stem) + '.txt').write_text(txt + '\n')
    svg = segment_svg(ctx, seg, str(stem) + '.svg', mark=mark)
    log('\n' + txt + f'\n\nsegment drawing: {svg}  (+ {stem}.txt)')
    return dict(svg=str(svg), txt=str(stem) + '.txt')


# -------------------------------------------------------------------- what-if: layer scaling LOCAL to one net/segment
def whatif(args) -> int:
    """Scale R/C of chosen layers only inside the selected net (never the rest of the netlist), re-reduce, compare."""
    import copy
    ctx = Context(args.config, args.event, args.tol)
    segs = ctx.segments()
    if getattr(args, 'inst', None):
        args.stage = _inst_stage(segs, args.inst)
    if args.stage is not None:
        seg = next((s for s in segs if s['stage'] == args.stage), None)
        if seg is None:
            raise SystemExit(f'no stage {args.stage}; use explain --list')
        net = seg['net']
    else:
        net = args.net.upper()
        seg = next((s for s in segs if s['net'] == net), dict(stage='-', net=net, ids=[net], receivers=[], driver=''))
    scale = {}
    for item in args.scale:                                   # LAYER.R=0.8 / LAYER.C=1.2
        k, v = item.split('=')
        lay, q = k.rsplit('.', 1)
        scale[(lay.upper(), q.upper())] = float(v)
    names = ctx.net_elements(net)
    old = {e.name: e.value for e in list(ctx.red.res) + list(ctx.red.caps)}
    if not getattr(args, 'exact', False):
        # frozen topology, local: new value = sum(contribution x scale of its layer); exact for C, first order for R
        new = dict(old)
        for n in names:
            kind, val, contrib = ctx.contributors(n)
            q = 'R' if kind == 'R' else 'C'
            tot = 0.0
            for o, w, lay in contrib:
                lays = [lay] if q == 'R' else [l for l in lay.split(' ')[0].split('/')]
                f = next((scale[(l.upper(), q)] for l in lays if (l.upper(), q) in scale), 1.0)
                tot += w * f
            acc = sum(w for _, w, _ in contrib)
            new[n] = val * (tot / acc) if acc else val
        red2 = copy.deepcopy(ctx.red)
        for e in list(red2.res) + list(red2.caps):
            e.value = new.get(e.name, e.value)
        mode = 'frozen topology, provenance-weighted (exact for C, first order for R); nothing outside the net changes'
    else:
        if ctx.stream:
            raise SystemExit('--exact: not available with reduce.engine: stream (it re-reduces the whole DSPF in '
                             'memory); without --exact the change is applied to the reduced elements')
        in_net = lambda n: (ctx.ckt.net_of(n) or n).upper() == net
        mod = copy.deepcopy(ctx.ckt)
        for r in mod.res:
            f = scale.get((r.layer.upper(), 'R'))
            if f is not None and in_net(r.n1) and in_net(r.n2):
                r.value *= f
        for c in mod.caps:
            sides = [c.n1] + ([c.n2] if c.coupling else [])
            f = next((scale[(l.upper(), 'C')] for l in c.layers if (l.upper(), 'C') in scale), None)
            if f is not None and any(in_net(x) for x in sides):
                c.value *= f
        clean = lossless.cleanup(mod) if ctx.cfg['reduce']['lossless'] else mod
        red2 = netblock.compact(P.cut(clean, ctx.sel, ctx.ev), ctx.sel.path_devices, ctx.tog, tol=ctx.tol,
                                r_floor=float(ctx.cfg['reduce']['r_floor']),
                                keep_cc=bool(ctx.cfg['reduce']['coupling']['explicit_between_toggling']),
                                   **netblock.limits(ctx.cfg, ctx.ev.supplies))
        new = {e.name: e.value for e in list(red2.res) + list(red2.caps)}
        mode = 're-reduced (exact; the tree may re-merge at tol boundaries, and grounded couplings reach neighbours)'
    print(f"what-if on {seg['ids'][0] if seg['ids'] else net} (stage {seg['stage']}), "
          + ', '.join(f'{l}.{q} x{v}' for (l, q), v in scale.items()) + f'\n  mode: {mode}')
    changed_elsewhere = [n for n in old if n not in set(names) and abs(new.get(n, 0) - old[n]) > 1e-9 * max(abs(old[n]), 1e-30)]
    print(f"  {'element':34s} {'old':>14s} {'new':>14s} {'change':>8s}")
    for n in names:
        u = (lambda v: f'{v:.2f} ohm') if n.startswith('R') else (lambda v: f'{v * 1e15:.4f} fF')
        o, w = old.get(n, 0.0), new.get(n, 0.0)
        if getattr(args, 'all', False) or abs(w - o) > 1e-9 * max(abs(o), 1e-30):
            print(f'  {n:34s} {u(o):>14s} {u(w):>14s} {100 * (w - o) / o if o else 0:+7.2f}%')
    print(f'  elements of the net unchanged (layer not present): '
          f'{sum(1 for n in names if abs(new.get(n, 0) - old.get(n, 0)) <= 1e-9 * max(abs(old.get(n, 0)), 1e-30))} '
          f'of {len(names)}')
    print(f'  elements outside the selected net that changed: {len(changed_elsewhere)}')
    if args.sim:
        from . import run as R
        from .emit import readable
        wd = Path(ctx.cfg['output_dir']) / ctx.ev.name / f'whatif_{net}'
        saves = [ctx.ev.trigger_pin] + [x for o in ctx.sel.outputs for x in (o, o + '_far')]
        res = {}
        for tag, red in (('base', ctx.red), ('whatif', red2)):
            nl = readable.write(red, wd / f'{tag}.sp', sel=ctx.sel, event=ctx.ev, toggling=ctx.tog, cdl=ctx.cinfo)
            wf, _ = R._sim(nl, ctx.ev, wd / tag, saves)
            res[tag] = R.measure(wf, ctx.ev, ctx.sel.outputs, ctx.cfg['verify']['metrics'])
        print('  simulated (reduced netlist, same stimulus):')
        for k in res['base']:
            b, w = res['base'][k], res['whatif'][k]
            print(f'    {k:22s} {b:9.2f} -> {w:9.2f} ps  ({100 * (w - b) / b:+.2f}%)')
    return 0


# -------------------------------------------------------------------- optional Analog Canvas document (--canvas)
def canvas_chain(out_dir, name, title, driver, receiver, rs, caps, log=print) -> dict:
    """Analog Canvas drawing of an RC chain (same pattern as the gate-level RC blocks: every cap wire is
    pin -> one bend point -> pin, nothing left to the router's choice).
    rs: [(label, ohm, note)]; caps: per node (len(rs)+1): None or (farad, note)."""
    from .emit import canvas_cli
    from .emit.canvas_gate import check_svg
    why = canvas_cli.available()
    if why:
        log(f'canvas document skipped: {why} (the SVG/ASCII drawings above do not need Analog Canvas)')
        return dict(skipped=why)
    g = lambda v: int(round(v / 10.0) * 10)
    pin = lambda i, p: dict(kind='pin', instance=i, pin=p)
    place, wire, note = [], [], []
    SX = 140
    place.append(dict(kind='add-text', id='T0', position=dict(x=0, y=-110), alignment='start', text=title[:250]))
    place.append(dict(kind='place-component', symbol='port', id='PDRV', reference='DRV', position=dict(x=0, y=0)))
    note.append(dict(kind='set-display-alias', instanceId='PDRV', text=driver[:60]))
    xs = [100 + SX * k for k in range(len(rs))]          # resistor centres; pins at x-20 ('2') and x+20 ('1')
    prev = ('PDRV', 'P')
    for k, (lab, ohm, nt) in enumerate(rs):
        rid = f'R{k}'
        place.append(dict(kind='place-component', symbol='resistor', id=rid, position=dict(x=g(xs[k]), y=0),
                          rotation=90, parameters=dict(value=f'{ohm:.1f}'), showValue=True, showReference=False))
        place.append(dict(kind='add-text', id=f'TR{k}', position=dict(x=g(xs[k]), y=-40 - 20 * (k % 2)),
                          alignment='middle', text=f'{lab} {nt}'.strip()[:120]))
        wire.append(dict(kind='connect', **{'from': pin(*prev), 'to': pin(rid, '2')}))
        prev = (rid, '1')
    xr = (xs[-1] if xs else 0) + 120
    place.append(dict(kind='place-component', symbol='port', id='PRX', reference='RX', position=dict(x=g(xr), y=0),
                      rotation=180))
    note.append(dict(kind='set-display-alias', instanceId='PRX', text=receiver[:60]))
    wire.append(dict(kind='connect', **{'from': pin(*prev), 'to': pin('PRX', 'P')}))
    for k, c in enumerate(caps):
        if not c or c[0] <= 0:
            continue
        fval, nt = c
        if not rs:
            continue
        if k == 0:                       # driver node: straight below R0's left pin
            cx, tgt = xs[0] - 20, pin('R0', '2')
        else:                            # node right of R(k-1): straight below its right pin
            cx, tgt = xs[k - 1] + 20, pin(f'R{k - 1}', '1')
        cid, gid = f'C{k}', f'G{k}'
        place.append(dict(kind='place-component', symbol='capacitor', id=cid, position=dict(x=g(cx), y=50),
                          parameters=dict(value=f'{fval * 1e15:.4f}f'), showValue=True, showReference=False))
        place.append(dict(kind='place-component', symbol='ground', id=gid, position=dict(x=g(cx), y=90)))
        wire.append(dict(kind='connect', **{'from': pin(cid, '2'), 'to': pin(gid, '0')}))
        wire.append(dict(kind='connect', **{'from': pin(cid, '1'), 'to': tgt}))   # straight vertical
        if nt:
            place.append(dict(kind='add-text', id=f'TC{k}', position=dict(x=g(cx), y=130 + 18 * (k % 2)),
                              alignment='middle', text=nt[:120]))
    rep = canvas_cli.apply([place, wire, note], out_dir, name, title[:80])
    if rep.get('workspace') and not rep.get('error'):
        rep['overlaps'] = check_svg(Path(rep['workspace']) / 'schematic.svg', place)
    log(f"canvas document: {rep.get('workspace')}  (overlaps {len(rep.get('overlaps') or [])})"
        + (f"  ERROR {rep['error'].get('message', '')[:200]}" if rep.get('error') else ''))
    return rep


def canvas_reduced(ctx, seg, out_dir, log=print):
    items, _ = segment_items(ctx, seg)
    rs = [(e.name, e.value, _top_layers(ctx, e.name)) for k, e, *_ in items if k == "R"]
    caps = [((e.value, f'{e.name}: {_top_layers(ctx, e.name)}') if e is not None else None)
            for k, e, *_ in items if k == "node"]
    return canvas_chain(out_dir, f"segment_stage{seg['stage']}_canvas",
                        f"segment {seg['ids'][0] if seg['ids'] else seg['net']} (stage {seg['stage']}, tol {ctx.tol}) reduced",
                        seg['driver'], seg['receivers'][0] if seg['receivers'] else '', rs, caps, log)
