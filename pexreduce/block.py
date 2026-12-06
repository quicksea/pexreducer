# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Block mode of `pexreduce run` (config `mode: block`): no trigger, no path cut.

Every level is the whole extracted netlist (all devices, all nets): polygon (one R per layer shape) and reduced
(netblock, per tol). Each is written as a drop-in netlist (same subckt name and port order as the DSPF). The user's
own testbench is run once per level with {NETLIST} replaced by that level's netlist; its .measure results (.mt0)
are compared with the full DSPF run: PASS when every measure is within verify.target (relative) or within its
verify.abs tolerance. Start state: init.nets are written as nodeset / ic on nodes inside init.instance.
"""
from __future__ import annotations
import csv
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional

from . import backends as B
from .emit import spice
from .reduce import lossless, netblock
from .sim import spectre as SP                          # subckt_ports: netlist text only


class _Volts:                                            # init values are volts already (run._cdl_init wants .level)
    @staticmethod
    def level(v):
        return float(v)


class BlockSel:
    """stand-in for path.Selection in block mode: every transistor is kept (drawn as a path cell), nothing is tied"""
    def __init__(self, ckt, outputs):
        self.path_devices = {d.name for d in ckt.devices}
        self.load_devices: set = set()
        self.tie: dict = {}
        self.outputs = list(outputs)
        self.warnings: list = []


class BlockEvent:
    """stand-in for event.Event in block mode: no trigger; every input port is a source (drawings, stage order).
    Ports driven from inside the block (a drain / source on the port net) are outputs, the other signal ports inputs."""
    def __init__(self, ckt, supplies):
        sup = {s.upper() for s in supplies}
        driven = set()
        for d in ckt.devices:
            for t in ('d', 's'):
                n = ckt.net_of(d.terms[t]) or d.terms[t]
                driven.add(str(n).upper())
        sig = [p for p in ckt.ports if p.upper() not in sup]
        self.outputs = [p for p in sig if p.upper() in driven]
        self.sources = [p for p in sig if p.upper() not in driven]
        self.name = 'block'
        self.subckt = ckt.name
        self.trigger_pin = self.sources[0] if self.sources else ''
        self.supplies = {s: 0.0 for s in supplies}
        self.init = None
        self.static: dict = {}
        self.preamble: dict = {}

    @staticmethod
    def level(v):
        return float(v)


def stand_ins(ckt, supplies):
    ev = BlockEvent(ckt, supplies)
    return ev, BlockSel(ckt, ev.outputs)


def reduce_level(cfg: dict, clean, tol: float, supplies, report=None):
    """the reduced level of a block run: netblock on every device and net (also used by explain / whatif)"""
    return netblock.compact(clean, {d.name for d in clean.devices}, set(clean.nets), tol=tol, r_floor=spice_r(cfg),
                            report=report, keep_cc=bool(cfg['reduce']['coupling']['explicit_between_toggling']),
                            **netblock.limits(cfg, sorted(supplies)))


def _net_nodes(ckt, nets) -> Dict[str, str]:
    """net -> one node of that net in this netlist (the node named like the net if there is one)"""
    want = {n.upper(): n for n in nets}
    out: Dict[str, str] = {}
    for n, nd in ckt.nodes.items():
        net = nd.net if nd.net is not None else n
        k = want.get(str(net).upper())
        if k is None:
            continue
        if k not in out or n.upper() == k.upper():
            out[k] = n
    return out


def _cdl_dropin(cdl, cdl_top: str, top: str, ports: List[str], wd: Path) -> str:
    """the CDL as a drop-in for the testbench: a copy in the run folder whose top subckt is renamed <top>__cdl,
    and a wrapper <top> with the DSPF's port order (ports matched by name, case-insensitive). input.cdl is not changed."""
    import re
    text = Path(cdl).read_text(errors='replace')
    cports = SP.subckt_ports(cdl, cdl_top) if re.search(r'(?im)^\.subckt\s+' + re.escape(cdl_top) + r'\s', text) else None
    if cports is None:
        raise SystemExit(f'input.cdl: subckt {cdl_top} not found')
    up = {p.upper(): p for p in cports}
    miss = [p for p in ports if p.upper() not in up]
    if miss:
        raise SystemExit(f'input.cdl: {cdl_top} has no port(s) {", ".join(miss[:6])} of the DSPF')
    new = f'{top}__cdl'
    text = re.sub(r'(?im)^(\.subckt\s+)' + re.escape(cdl_top) + r'(\s)', lambda m: m.group(1) + new + m.group(2), text)
    text = re.sub(r'(?im)^(\.ends\s+)' + re.escape(cdl_top) + r'\s*$', lambda m: m.group(1) + new, text)
    wd.mkdir(parents=True, exist_ok=True)
    _write_if_changed(wd / f'{Path(cdl).stem}__cdl.sp', text)
    extra = [p for p in cports if p.upper() not in {q.upper() for q in ports}]
    w = [f'* drop-in wrapper: {top} with the DSPF port order around the CDL ({Path(cdl).name}, top renamed {new})',
         f'.include "{(wd / (Path(cdl).stem + "__cdl.sp")).resolve()}"',
         f'.subckt {top} ' + ' '.join(ports),
         f'Xcdl ' + ' '.join(up[p.upper()] if p.upper() in {q.upper() for q in ports} else p for p in
                             [next((q for q in ports if q.upper() == c.upper()), c) for c in cports]) + f' {new}',
         f'.ends {top}', '']
    if extra:
        w.insert(1, f'* CDL ports not in the DSPF (left floating): {" ".join(extra)}')
    f = wd / f'{top}_cdl_dropin.sp'
    _write_if_changed(f, '\n'.join(w))
    return str(f)


def _abs_includes(text: str, base: Path) -> str:
    """relative .include / .inc / .lib / include paths -> absolute, from the testbench's own folder"""
    def fix(m):
        f = m.group(4)
        if Path(f).is_absolute() or f.startswith(('$', '~')):
            return m.group(0)
        q = m.group(3) or '"'
        return f'{m.group(1)}{m.group(2)}{q}{(base / f).resolve()}{m.group(5) or q}'
    return SP.INCLUDE.sub(fix, text)


def _write_if_changed(p: Path, text: str) -> None:
    """keep the file time when nothing changed (the simulation cache looks at it)"""
    if not p.exists() or p.read_text(errors='replace') != text:
        p.write_text(text)


def _depends(netlist: str) -> List[str]:
    """the netlist and the files it includes (one level: the CDL wrapper includes the renamed CDL copy)"""
    p = Path(netlist)
    out = [str(p)]
    try:
        for inc in SP.includes(p.read_text(errors='replace')[:200000]):
            out.append(inc if Path(inc).is_absolute() else str(p.parent / inc))
    except OSError:
        pass
    return out


def pin_order_warning(tb_text: str, top: str, ports: List[str]) -> str:
    """the testbench instance of `top` connected by the port NAMES but in another order than the DSPF -> a warning
    (xACT and other extractors write the ports in their own order; the instance must follow the netlist's order)"""
    lines, cur = [], ''
    for ln in tb_text.splitlines():
        if ln.startswith('+'):
            cur += ' ' + ln[1:]
        else:
            if cur:
                lines.append(cur)
            cur = ln
    lines.append(cur)
    P = [p.upper() for p in ports]
    for ln in lines:
        w = ln.split()
        if len(w) < 3 or not w[0][:1].upper() == 'X' or w[-1].upper() != top.upper():
            continue
        pins = [x.upper() for x in w[1:-1]]
        if len(pins) != len(P):
            return (f'{w[0]}: {len(pins)} pins, the {top} netlist has {len(P)} ports')
        if pins != P and sorted(pins) == sorted(P):
            k = next(i for i, (a, b) in enumerate(zip(pins, P)) if a != b)
            return (f'{w[0]} uses the port names in another order than the {top} netlist (pin {k + 1}: {w[1 + k]} '
                    f'on port {ports[k]}); write the instance in the DSPF order: {" ".join(ports[:10])}'
                    f'{" ..." if len(ports) > 10 else ""}')
    return ''


def _testbench(SIM, cfg, level: str, netlist: str, wd: Path, init_items) -> str:
    tb = Path(cfg['testbench'])
    text = tb.read_text(errors='replace')
    if '{NETLIST}' not in text:
        raise SystemExit(f'testbench {tb}: no {{NETLIST}} placeholder (e.g. .include "{{NETLIST}}")')
    text = text.replace('{NETLIST}', str(Path(netlist).resolve()))
    text = _abs_includes(text, tb.parent)              # the copy runs elsewhere: relative includes from tb's folder
    spice_lang = tb.suffix.lower() in getattr(SIM, 'SPICE_EXT', SP.SPICE_EXT)
    if init_items:
        ini = cfg['init']
        lines = SIM.init_lines(ini['instance'], init_items, ini.get('mode', 'nodeset'), spice_lang)
        import re
        m = list(re.finditer(r'(?im)^\s*\.end\s*$', text)) if spice_lang else []
        at = m[-1].start() if m else len(text)
        text = text[:at].rstrip('\n') + '\n* pexreduce init (' + level + ')\n' + '\n'.join(lines) + '\n' + text[at:]
    wd.mkdir(parents=True, exist_ok=True)
    name = tb.name
    _write_if_changed(wd / name, text)
    return name


def _compare(ref: Dict[str, Optional[float]], got: Dict[str, Optional[float]], cfg) -> dict:
    v = cfg['verify']
    tgt = float(v['target'])
    names = sorted(ref) if v['measures'] == 'all' else v['measures']
    per, worst, bad = {}, 0.0, []
    for n in names:
        r, g = ref.get(n), got.get(n)
        if r is None:
            per[n] = 'ref failed'
            continue
        if g is None:
            per[n] = 'failed'; bad.append(n)
            continue
        ab = v['abs'].get(n)
        e = 100.0 * (g - r) / abs(r) if r != 0 else (0.0 if g == 0 else float('inf'))
        ok = abs(g - r) <= ab if ab is not None else abs(e) <= 100 * tgt
        per[n] = e
        if ab is None:
            worst = max(worst, abs(e))
        if not ok:
            bad.append(n)
    return dict(err=per, worst=worst, bad=bad)


def _fmt(x) -> str:
    return x if isinstance(x, str) else f'{x:+.3f}'


def main(cfg: dict, log=print) -> int:
    import yaml
    out = Path(cfg['output_dir'])
    out.mkdir(parents=True, exist_ok=True)
    (out / 'config.resolved.yaml').write_text(yaml.safe_dump(cfg, sort_keys=False))
    SIM = B.use(cfg)
    miss = [f for f in ('run_testbench', 'measures', 'init_lines') if not hasattr(SIM, f)]
    if miss:
        raise SystemExit(f"simulator.backend {cfg['simulator']['backend']}: block mode needs {', '.join(miss)} "
                         '(see docs/PORT_HANDOFF.md)')
    SIM.REUSE = bool(cfg['discovery']['reuse'])
    LV = cfg['levels']
    t0 = time.time()
    if cfg['reduce'].get('engine', 'memory') == 'stream':
        from . import stream as STM
        ckt, levels, notes, sup = STM.block_netlists(cfg, out, log)
        top, ports = ckt.name, list(ckt.ports)
        return _after_netlists(cfg, out, SIM, LV, t0, ckt, top, sup, ports, levels, notes, log)
    ckt = B.read_netlist(cfg)
    top = ckt.name
    clean = lossless.cleanup(ckt) if cfg['reduce']['lossless'] else ckt
    full = ckt.stats()
    log(f'read {Path(cfg["input"]["netlist"]).name}: {full}  ({time.time() - t0:.1f}s)')
    log(f'block mode: whole netlist, testbench {Path(cfg["testbench"]).name}')
    for w in cfg.get('config_warnings') or []:
        log(f'warning: {w}')
    sup = netblock.supply_nets(ckt, cfg['supplies'] or None)
    ports = list(ckt.ports)

    # ---- netlists
    levels: List[dict] = [dict(level='dspf', label='DSPF (full, the reference)', netlist=cfg['input']['netlist'],
                               ckt=ckt, sim=LV['dspf']['sim'])]
    notes: List[str] = []
    for tol in [float(x) for x in cfg['reduce']['tol']]:
        T = time.time()
        rep: List[dict] = []
        red = reduce_level(cfg, clean, tol, sup, report=rep)
        for b in rep:
            if b.get('kind') in ('kept', 'lumped') and b.get('note'):
                notes.append(f"tol {tol:g}: net {b.get('net')}: {b['note']}")
        f = spice.write(red, out / f'tol{tol:g}' / f'{top}_tol{tol:g}.sp', title=f'{top} reduced tol {tol:g} (block)')
        with open(out / f'tol{tol:g}' / 'blocks.json', 'w') as fj:      # written in pieces: same text, no copy
            json.dump(rep, fj, indent=1, default=str)
        levels.append(dict(level=f'tol{tol:g}', label=f'reduced tol {tol:g}', netlist=str(f), ckt=red,
                           sim=LV['reduced']['sim'], tol=tol, rep=rep))
        log(f'   tol {tol:<5g} {red.stats()}  ({time.time() - T:.1f}s)')
    del clean                                            # not needed after the reduced levels (memory)
    # polygon after the reduced levels: the cleaned copy is freed before the polygon working set is built
    if LV['polygon']['netlist'] or LV['polygon']['sim']:
        from .reduce import polygon
        T = time.time()
        pg = polygon.build(ckt)
        f = spice.write(pg, out / 'polygon' / f'{top}_polygon.sp', title=f'{top} polygon level (block)')
        levels.insert(1, dict(level='polygon', label='polygon', netlist=str(f), ckt=pg, sim=LV['polygon']['sim']))
        log(f'   polygon   {pg.stats()}  ({time.time() - T:.1f}s)')
    return _after_netlists(cfg, out, SIM, LV, t0, ckt, top, sup, ports, levels, notes, log)


def _after_netlists(cfg, out, SIM, LV, t0, ckt, top, sup, ports, levels, notes, log) -> int:
    """block run after the netlists are written (both engines): schematics / state, drop-in check, simulations,
    report"""
    for n in notes[:10]:
        log(f'   warning: {n}')
    if len(notes) > 10:
        log(f'   warning: {len(notes) - 10} more nets not reduced, see tol*/blocks.json')
    extras = _extras(cfg, out, ckt, sup, levels, log)
    if cfg['input'].get('cdl') and LV['cdl']['sim']:
        levels.append(dict(level='cdl', label='cdl (no parasitics)', ckt=None, sim=True,
                           netlist=_cdl_dropin(cfg['input']['cdl'], cfg['input'].get('top') or top, top, ports,
                                               out / 'cdl')))
    for L in levels:                                     # drop-in: same subckt name and port order
        if L['level'] in ('dspf', 'cdl'):
            continue
        got = SP.subckt_ports(L['netlist'], top)
        if [p.upper() for p in got] != [p.upper() for p in ports]:
            raise SystemExit(f'{L["label"]}: port order differs from the DSPF ({got[:6]} vs {ports[:6]})')

    # ---- simulate
    if not LV['dspf']['sim']:
        log('no simulation (levels.dspf.sim is off): netlists only')
        _write(out, cfg, levels, None, {})
        _report(out, cfg, levels, None, {}, {}, notes, time.time() - t0, 0, extras)
        return 0
    pw = pin_order_warning(Path(cfg['testbench']).read_text(errors='replace'), top, ports)
    if pw:
        log(f'   WARNING: testbench: {pw}')
        notes.insert(0, f'testbench: {pw}')
    ini = cfg.get('init') or {}
    inets = ini.get('nets') or {}
    jobs = {}
    for L in levels:
        if not L['sim']:
            continue
        wd = out / L['level'] / 'sim'
        items, miss = [], []
        if inets:
            if L['level'] == 'cdl':
                from .run import _cdl_init
                items, miss = _cdl_init(cfg['input']['cdl'], cfg['input'].get('top') or top, inets, _Volts)
                items = [(f'Xcdl.{n}', v) for n, v in items]      # inside the drop-in wrapper
            else:
                m = _net_nodes(L['ckt'], inets)
                items = [(m[n], v) for n, v in inets.items() if n in m]
                miss = [n for n in inets if n not in m]
            if miss:
                log(f"   {L['label']}: {len(miss)} init net(s) not found: {', '.join(miss[:5])}")
        L['init'] = len(items)
        jobs[L['level']] = (wd, _testbench(SIM, cfg, L['label'], L['netlist'], wd, items))
    if inets:
        log(f"   init ({ini.get('mode', 'nodeset')}) on {ini['instance']}: {len(inets)} nets")

    deps = {L['level']: _depends(L['netlist']) for L in levels if L['level'] in jobs}
    import inspect
    has_dep = 'depends' in inspect.signature(SIM.run_testbench).parameters

    def go(k):
        wd, name = jobs[k]
        T = time.time()
        if has_dep:
            SIM.run_testbench(wd, name, depends=deps[k])
        else:                                            # a backend without depends=: its own cache rule
            SIM.run_testbench(wd, name)
        return k, time.time() - T, SIM.measures(wd, name)
    res: Dict[str, tuple] = {}
    try:
        with ThreadPoolExecutor(max(1, int(cfg['simulator']['jobs']))) as ex:
            for k, dt, m in ex.map(go, list(jobs)):
                res[k] = (dt, m)
    except RuntimeError as e:                            # simulator failed / measure file refused: say it plainly
        raise SystemExit(f'block run stopped: {e}')
    ref = res['dspf'][1]
    if not ref:
        raise SystemExit(f'the testbench wrote no .measure results for the full DSPF ({jobs["dspf"][0]}); '
                         'add .measure lines (they land in <testbench>.mt0)')
    rfail = [n for n, x in ref.items() if x is None]
    if rfail and len(rfail) == len(ref):
        raise SystemExit(f'every .measure failed on the full DSPF ({jobs["dspf"][0]}): nothing can be compared. '
                         'Check the testbench: the instance pin order (DSPF order: ' + ' '.join(ports[:8]) +
                         (' ...' if len(ports) > 8 else '') + '), the supplies, the stimulus timing and the measure '
                         'lines (see spectre.log and the .mt0 there)')
    if rfail:
        log(f"   warning: {len(rfail)} measure(s) failed on the full DSPF, not compared on any level: "
            f"{', '.join(rfail[:8])}{' ...' if len(rfail) > 8 else ''} (fix them in the testbench)")
        notes.insert(0, f"measures that failed on the full DSPF (not compared): {', '.join(rfail)}")
    log(f"\nfull DSPF: {len(ref)} measures ({res['dspf'][0]:.0f}s): " +
        '  '.join(f'{k}={v:.4g}' if v is not None else f'{k}=failed' for k, v in list(ref.items())[:8]) +
        (' ...' if len(ref) > 8 else ''))
    cmp = {}
    failed = False
    for L in levels:
        if L['level'] == 'dspf' or L['level'] not in res:
            continue
        c = _compare(ref, res[L['level']][1], cfg)
        info = L['level'] in ('cdl',)
        c['status'] = 'INFO' if info else ('PASS' if not c['bad'] else 'FAIL')
        if c['status'] == 'FAIL' and L['level'].startswith('tol'):
            failed = True
        cmp[L['level']] = c
        nf = sum(1 for x in c['err'].values() if x == 'failed')
        log(f"   {L['label']:20} " + (f"worst {c['worst']:7.3f} %" if nf < len(c['err']) else 'all measures failed') +
            f"  {c['status']}"
            f"{'  out of tolerance: ' + ', '.join(c['bad'][:6]) if c['bad'] else ''}  sim {res[L['level']][0]:.0f}s")
    _write(out, cfg, levels, res, cmp)
    # ---- waveform charts from the full-DSPF run, as in event mode
    try:
        extras['waves'] = _waves(out, ckt, sup, jobs['dspf'][0], extras.get('stages') or [], log)
        if extras['waves'].get('waterfall'):
            log(f"   waveform charts: {Path(extras['waves']['waterfall']).parent}")
    except Exception as e:
        log(f'   waveform charts skipped ({type(e).__name__}: {e})')
        extras['waves'] = {}
    rj = out / 'report' / 'run.json'
    try:
        j = json.loads(rj.read_text())
        j['events'][0]['waves'] = extras['waves']
        rj.write_text(json.dumps(j, indent=1, default=str))
    except Exception:
        pass
    code = int(cfg['verify']['fail_exit_code']) if failed else 0
    rp = _report(out, cfg, levels, res, cmp, jobs, notes, time.time() - t0, code, extras)
    log(f'report:  {rp}')
    log(f'summary: {out / "summary.md"}   ({time.time() - t0:.0f}s)   exit {code}')
    return code


def _extras(cfg: dict, out: Path, ckt, sup, levels: List[dict], log) -> dict:
    """for explain / whatif / the GUI: saved state per tol, gate-level schematics (reduced + pre-layout CDL) and the
    stage table (report/run.json). Never stops the run."""
    from . import state as ST
    from .adapters import cdl as CDL
    res = dict(schematic='', prelayout='', stages=[])
    inp = cfg['input']
    try:
        cinfo = CDL.read(inp['cdl'], inp.get('top') or ckt.name) if inp.get('cdl') else None
    except Exception as e:
        log(f'   warning: CDL not read ({e}): no schematic, no stage list')
        cinfo = None
    ev, sel = stand_ins(ckt, sup)
    tog = set(ckt.nets)
    pg = next((L['ckt'] for L in levels if L['level'] == 'polygon'), None)
    sch = (cfg.get('emit') or {}).get('schematic') or {}
    first = True
    for L in levels:
        if not L['level'].startswith('tol'):
            continue
        red, tol = L['ckt'], L['tol']
        try:
            ST.save(cfg, 'block', tol, ckt=ckt, cinfo=cinfo, sel=sel, tog=tog, red=red, rep=L.get('rep') or [],
                    pg=pg)
        except Exception as e:
            log(f'   warning: state not saved ({e}): explain / whatif rebuild it')
        if not first or cinfo is None:
            continue
        first = False
        from .run import _stage_table
        res['stages'] = _stage_table(red, sel, ev, cinfo, tog)
        if sch.get('enable', True):
            try:
                from .emit import svg_schem
                title = [f"{cfg['name']}: block, reduced tol {tol:g} (whole netlist, {len(red.devices)} MOSFETs)",
                         f"inputs: {' '.join(ev.sources)}   outputs: {' '.join(ev.outputs)}   "
                         '[sK] = stage K (cells in logic-depth order); RC per net from the reduced netlist']
                r = svg_schem.draw_reduced(red, sel, ev, cinfo, tog, title, out / L['level'] / 'schematic',
                                           level=sch.get('level', 'gate'))
                res['schematic'] = str(out / L['level'] / 'schematic' / 'index.html')
                log(f"   schematic: {res['schematic']}" + (f"  ({len(r.get('warnings') or [])} warnings)"
                                                            if r.get('warnings') else ''))
            except Exception as e:
                log(f'   warning: schematic not drawn: {e}')
            if sch.get('prelayout', True):
                try:
                    from .emit import svg_schem
                    svg_schem.draw_cdl(inp['cdl'], inp.get('top') or ckt.name, out / 'schematic_prelayout',
                                       level=sch.get('level', 'gate'))
                    res['prelayout'] = str(out / 'schematic_prelayout' / 'index.html')
                except Exception as e:
                    log(f'   warning: pre-layout schematic not drawn: {e}')
    (out / 'report').mkdir(parents=True, exist_ok=True)
    (out / 'report' / 'run.json').write_text(json.dumps(dict(mode='block', events=[dict(
        name='block', stages=res['stages'], schematic=res['schematic'], prelayout=res['prelayout'])]),
        indent=1, default=str))
    return res


MAX_WAVE_BYTES = 1_000_000_000      # larger waveform files are not read for the charts


def _waves(out: Path, ckt, sup, sim_dir: Path, stages: List[dict], log, max_rows: int = 60) -> dict:
    """the full-DSPF run of your testbench as the event-mode charts: waves/waterfall.svg (one row per net that switches:
    inputs, stage nets, outputs; sorted by the first 50 % crossing after the first input edge) and waves/neighbours.svg
    (coupled nets that move). Reads only what the testbench saved (Spectre default: every node). Never stops the run."""
    from types import SimpleNamespace as NS
    from .emit import waves as W
    from .sim import psf
    raw = sorted(f for f in (sim_dir / 'raw').glob('*.tran*') if f.is_file()) if (sim_dir / 'raw').is_dir() else []
    if not raw:
        return {}
    raw = raw[0]
    if raw.stat().st_size > MAX_WAVE_BYTES:
        log(f'   waveform charts skipped: {raw.name} is {raw.stat().st_size / 1e9:.1f} GB (every node saved); '
            'save only the nets you want to see in the testbench (Spectre: save=selected + save lines)')
        return {}
    names = psf.signal_names(raw)
    have = set(names)
    ev, sel = stand_ins(ckt, sup)
    devs = sel.path_devices
    node = {n: W._save_node(ckt, n, devs) for n in ckt.nets}
    node.update({p: p for p in ckt.ports})
    pre = None                                           # the instance path of the block in the testbench (XDUT.)
    for n, nd in node.items():
        if nd and nd not in ckt.ports:
            hit = next((x for x in names if x.endswith('.' + nd)), None)
            if hit:
                pre = hit[:-len(nd)]
                break
    key = {n: (nd if nd in ckt.ports else (pre + nd if pre else None)) for n, nd in node.items() if nd}
    key = {n: k for n, k in key.items() if k in have}
    if not any(p in key for p in ev.sources):
        log('   waveform charts skipped: the testbench saved no input port of the block')
        return {}
    wf0 = psf.read_tran(raw, set(key.values()))
    wf = {'time': wf0['time']}
    for n, k in key.items():                             # waves.py reads ports by name, inside nodes as XDUT.<node>
        if k in wf0:
            wf[n if n in ckt.ports else 'XDUT.' + node[n]] = wf0[k]
    t = wf['time']
    rails = [wf0[key[s]] for s in sup if s in key]
    lo = min([v[-1] for v in rails] + [0.0])
    hi = max([v[-1] for v in rails] or [max(max(wf0[key[p]]) for p in ckt.ports if p in key)])
    mid = (lo + hi) / 2
    xs = {}
    for n in key:
        v = wf.get(n if n in ckt.ports else 'XDUT.' + node[n])
        if v is not None:
            xs[n] = [x for x, _ in W._crossings(t, v, mid) if x > t[0]]
    src = [(xs[p][0], p) for p in ev.sources if xs.get(p)]
    if not src:
        log('   waveform charts skipped: no input port crosses 50 % in the testbench')
        return {}
    tc, trig = min(src)
    rising = W._at(t, wf[trig], tc + 1e-15) > mid
    stage_of = {str(s['net']).upper(): f"stage {s['stage']}" for s in stages}
    moving = [n for n in xs if xs[n] and any(x >= tc for x in xs[n]) and n not in sup]
    order = {str(s['net']).upper(): s['stage'] for s in stages}
    inner = sorted((n for n in moving if n not in ckt.ports), key=lambda n: (order.get(n.upper(), 10 ** 6),
                                                                            min(x for x in xs[n] if x >= tc)))
    path_nets = [p for p in ev.sources if p in moving] + inner[:max_rows]
    states = {n: NS(toggles=bool(xs.get(n)), kind='signal') for n in ckt.nets}
    states.update({p: NS(toggles=bool(xs.get(p)), kind='input' if p in ev.sources else 'signal') for p in ckt.ports})
    psel = NS(path_devices=devs, load_devices=set(), path_nets=set(path_nets),
              outputs=[p for p in ev.outputs if p in key])
    evw = NS(name='block', trigger_pin=trig, vss=lo, vdd=hi, t_trig=tc, tr=1e-12, window=t[-1] - tc, rising=rising,
             preamble={})
    picked = W.pick(ckt, psel, states, evw, set(ckt.nets))
    picked['nodes'] = {n: node[n] for n in picked['nodes']}
    grp: List[list] = []                                 # inputs that move together (within 5 ps): one label
    for x, p in sorted((x, p) for p in ev.sources if p != trig for x in xs.get(p, []) if x > tc):
        if grp and x - grp[-1][0] <= 5e-12:
            grp[-1][1].append(p)
        else:
            grp.append([x, [p]])
    moves = [(' '.join(ps[:3]) + (f' +{len(ps) - 3}' if len(ps) > 3 else ''), x) for x, ps in grp]
    d = out / 'waves'
    d.mkdir(parents=True, exist_ok=True)
    outs = [n for n in picked['chain'] if n in ev.outputs]
    title = (f"block: waterfall from your testbench (full DSPF), first input edge {trig} "
             f"{'rise' if rising else 'fall'} at {tc * 1e9:.3f} ns -> {len(outs)} output{'s' if len(outs) != 1 else ''}"
             f" ({', '.join(outs[:4])}{' …' if len(outs) > 4 else ''})")
    res = {'moves': moves, 'trigger': trig, 't0': tc}
    (d / 'waterfall.svg').write_text(W.waterfall(wf, picked, evw, ckt.ports, stage_of, moves, title, outputs=outs))
    res['waterfall'] = str(d / 'waterfall.svg')
    svg, rows = W.neighbours(wf, picked, evw, ckt.ports, 'block: switching nets and the coupled nets that move')
    if svg:
        (d / 'neighbours.svg').write_text(svg)
        res['neighbours'] = str(d / 'neighbours.svg')
    res['rows'] = rows
    left = len(inner) - max_rows
    if left > 0:
        res['note'] = f'{left} more switching nets not drawn (first {max_rows} in stage order)'
    return res


def _report(out, cfg, levels, res, cmp, jobs, notes, total, code, extras=None):
    import sys
    from . import report
    ref = (res or {}).get('dspf', (0, {}))[1]
    names = sorted(ref) if cfg['verify']['measures'] == 'all' else cfg['verify']['measures']
    rl = []
    for L in levels:
        k = L['level']
        rl.append(dict(level=k, label=L['label'], netlist=L['netlist'],
                       stats=L['ckt'].stats() if L.get('ckt') is not None else None,
                       sim_dir=str(jobs[k][0]) if k in jobs else None, testbench=jobs[k][1] if k in jobs else '',
                       measures=res[k][1] if res and k in res else None, result=cmp.get(k),
                       time_s=res[k][0] if res and k in res else None))
    return report.block_report(out, cfg, sys.argv[1:] or ['run', cfg['name']], rl, ref, names, total, code, notes,
                               extras)


def spice_r(cfg) -> float:
    from .ir import spice_value
    return spice_value(str(cfg['reduce'].get('r_floor', 0) or 0))


def _write(out: Path, cfg: dict, levels: List[dict], res, cmp) -> None:
    ref = (res or {}).get('dspf', (0, {}))[1]
    names = sorted(ref) if cfg['verify']['measures'] == 'all' else cfg['verify']['measures']
    rows = []
    for L in levels:
        st = L['ckt'].stats() if L.get('ckt') is not None else dict(R=0, C=0, Cc=0, devices='')
        r = dict(event='block', tol=L['level'].replace('tol', '') if L['level'].startswith('tol') else L['level'],
                 R=st['R'], C=st['C'] - st['Cc'], Cc=st['Cc'], MOSFET=st['devices'], netlist=L['netlist'])
        m = (res or {}).get(L['level'], (None, {}))[1]
        for n in names:
            r[f'{n}'] = m.get(n) if m else ''
        c = cmp.get(L['level'])
        if L['level'] == 'dspf':
            r.update(**{'worst_err%': ''}, status='REFERENCE' if res else 'NOT SIMULATED')
        elif c:
            ab = cfg['verify']['abs']
            for n in names:
                r[f'{n}:err%'] = _fmt(c['err'].get(n, ''))
                if n in ab and isinstance(m.get(n), float) and isinstance(ref.get(n), float):
                    r[f'{n}:diff'] = f'{m[n] - ref[n]:+.3g}'          # judged on the difference, not on %
            r.update(**{'worst_err%': f"{c['worst']:.3f}"}, status=c['status'])
        else:
            r.update(**{'worst_err%': ''}, status='NOT SIMULATED')
        if res and L['level'] in res:
            r['sim_s'] = f"{res[L['level']][0]:.1f}"
        rows.append(r)
    keys: List[str] = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(out / 'summary.csv', 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, '') for k in keys})
    v = cfg['verify']
    lines = [f'# pexreduce run (block mode): {cfg["name"]}', '',
             f'- netlist: `{cfg["input"]["netlist"]}`',
             f'- testbench: `{cfg["testbench"]}` ({{NETLIST}} = each level)',
             f'- target: {100 * float(v["target"]):.1f}% per measure' +
             (f'; absolute: {", ".join(f"{k} {x:g}" for k, x in v["abs"].items())}' if v['abs'] else ''), '']
    head = (['level', 'R', 'C', 'Cc', 'MOSFET'] + [f'{n} {"diff" if n in v["abs"] else "err%"}' for n in names]
            + ['worst err%', 'status'])
    lines.append('| ' + ' | '.join(head) + ' |')
    lines.append('|' + '---|' * len(head))
    for L, r in zip(levels, rows):
        lines.append('| ' + ' | '.join([L['label'], *(str(r[k]) for k in ('R', 'C', 'Cc', 'MOSFET'))] +
                                       [str(r.get(f'{n}:diff', r.get(f'{n}:err%', r.get(n, ''))) if L['level'] != 'dspf'
                                            else (f'{r[n]:.4g}' if isinstance(r.get(n), float) else str(r.get(n, ''))))
                                        for n in names] + [str(r['worst_err%']), r['status']]) + ' |')
    lines += ['', 'The DSPF row shows the measured values; the other rows the error vs the DSPF in % ("err%"), or '
              'for measures with an absolute tolerance (verify.abs) the difference in their unit ("diff").', '',
              'Netlists (drop-in: same subckt name and port order):'] + [f'- {L["label"]}: `{L["netlist"]}`' for L in levels]
    (out / 'summary.md').write_text('\n'.join(lines) + '\n')
    (out / 'report.json').write_text(json.dumps(dict(
        mode='block', measures=names, reference=ref, target=float(cfg['verify']['target']), abs=cfg['verify']['abs'],
        levels=[dict(level=L['level'], label=L['label'], netlist=L['netlist'], init_nodes=L.get('init'),
                     stats=(L['ckt'].stats() if L.get('ckt') is not None else None),
                     measures=(res or {}).get(L['level'], (None, None))[1],
                     result=({k: v for k, v in cmp.get(L['level'], {}).items()} or None)) for L in levels]),
        indent=1, default=str))
