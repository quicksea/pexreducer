# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""`pexreduce run <config.yaml>`: reduce -> (simulate full vs reduced) -> summary, per event x tol.

Exit code: 0 if every verified metric is within verify.target, verify.fail_exit_code otherwise
(also when an event has no responding output).
"""
from __future__ import annotations
import csv
from collections import defaultdict
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List

from . import config as C
from . import path as P
from . import init as INIT
from .adapters import cdl as CDL
from .emit import readable, spice
from .ir import spice_value
from .reduce import lossless, netblock
from .sim import psf
from . import backends as B


def measure(wf, ev, outs, metrics) -> Dict[str, float]:
    t = wf['time']
    lo, hi = ev.vss, ev.vdd
    sw = hi - lo
    tc = psf.cross(t, wf[ev.trigger_pin], lo + 0.5 * sw, ev.t_trig - ev.tr)
    m: Dict[str, float] = {}
    for o in outs:
        for spec in metrics:
            if spec['type'] == 'delay':
                th = lo + float(spec.get('th', 0.5)) * sw
                ats = spec.get('at', ['pin'])
                for at in (ats if isinstance(ats, list) else [ats]):
                    node = o if at == 'pin' else f'{o}_far'
                    if node not in wf:
                        continue
                    v = wf[node]
                    x = psf.cross(t, v, th, tc, v[-1] > psf.at(t, v, ev.t_trig - ev.tr))
                    m[f'{o}:{at}:delay_ps'] = (x - tc) * 1e12 if x is not None else float('nan')
            elif spec['type'] == 'slew':
                node = o if spec.get('at', 'pin') == 'pin' else f'{o}_far'
                v = wf[node]
                r = v[-1] > psf.at(t, v, ev.t_trig - ev.tr)
                a = psf.cross(t, v, lo + float(spec.get('lo', 0.1)) * sw, tc, r)
                b = psf.cross(t, v, lo + float(spec.get('hi', 0.9)) * sw, tc, r)
                m[f'{o}:{spec.get("at", "pin")}:slew_ps'] = abs(b - a) * 1e12 if a and b else float('nan')
    return m


def _sim_timed(netlist, ev, wd, saves, init_nodes=None):
    t = time.time()
    wf, bad = _sim(netlist, ev, wd, saves, init_nodes)
    return wf, bad, time.time() - t


def _compare(row, meas, ref) -> float:
    """fill metric / full / err% into row; -> worst relative error (inf if a measurement failed)"""
    worst = 0.0
    for k, f in ref.items():
        m = meas[k]
        if m != m or f != f:                             # NaN: the measurement itself failed
            row[k] = m; row[k + ':full'] = f; row[k + ':err%'] = float('nan')
            worst = float('inf')
            continue
        e = (m - f) / f
        row[k] = round(m, 3)
        row[k + ':full'] = round(f, 3)
        row[k + ':err%'] = round(100 * e, 3)
        worst = max(worst, abs(e))
    row['worst_err%'] = round(100 * worst, 3) if worst != float('inf') else 'nan'
    return worst


def _cdl_init(cdl, top, init_nets, ev):
    """init nets (DSPF names: NET or XINST/NET) -> nodes of the CDL hierarchy (NET or XINST.NET), case-insensitive.
    -> ([(node, volts)], [nets not found])"""
    if not init_nets:
        return [], []
    import re as _re
    text = _re.sub(r'\n\+', ' ', Path(cdl).read_text(errors='replace'))
    subs, cur = {}, None
    for ln in text.splitlines():
        w = ln.split()
        if not w or w[0].startswith('*'):
            continue
        if w[0].upper() == '.SUBCKT':
            cur = subs.setdefault(w[1].upper(), {'nets': {}, 'inst': {}})
            for p in w[2:]:
                cur['nets'].setdefault(p.upper(), p)
        elif w[0].upper() == '.ENDS':
            cur = None
        elif cur is not None and w[0][0] in 'XxMm':
            pins = [x for x in w[1:] if '=' not in x]
            cell = pins[-1] if w[0][0] in 'Xx' else None
            for p in (pins[:-1] if cell else pins[:4]):
                cur['nets'].setdefault(p.upper(), p)
            if cell:
                cur['inst'][w[0].upper()] = (w[0], cell.upper())
    out, miss = [], []
    for net, v in init_nets.items():
        parts, sub, names = net.split('/'), subs.get(top.upper()), []
        for i, part in enumerate(parts):
            if sub is None:
                break
            if i < len(parts) - 1:
                hit = sub['inst'].get(part.upper()) or sub['inst'].get('X' + part.upper())
                if not hit:
                    sub = None; break
                names.append(hit[0]); sub = subs.get(hit[1])
            else:
                hit = sub['nets'].get(part.upper())
                if hit is None:
                    sub = None; break
                names.append(hit)
        if sub is None:
            miss.append(net)
        else:
            out.append(('.'.join(names), ev.level(v)))
    return out, miss


def _label(tol) -> str:
    return tol if tol in ('polygon', 'pathcut', 'pi', 'cdl') else f'tol {tol}'


def _sim(netlist, ev, wd, saves, init_nodes=None):
    """init_nodes: [(node inside XDUT, volts)]; the first 200 are saved and checked at the trigger."""
    chk = [(f'XDUT.{n}', v) for n, v in (init_nodes or [])][:200]
    sim = B.sim()
    sim.deck(netlist, ev, wd, saves=list(saves) + [k for k, _ in chk], init_nodes=init_nodes)
    sim.run(wd)
    wf = sim.waveforms(wd)
    low = {k.lower(): k for k in wf}                     # CDL port names may differ in case (clk vs CLK)
    for s in list(saves) + [ev.trigger_pin]:
        if s not in wf and s.lower() in low:
            wf[s] = wf[low[s.lower()]]
    bad = P.check_init(wf, chk, ev.t_trig - ev.tr, ev.vdd - ev.vss) if chk else []
    return wf, bad


def _monitor_nodes(cfg, ckt, sel, nets, npaths, tasks, log) -> dict:
    """monitor: -> {level: {name: saved node}}: the name's pin (monitor.anchor) on each level's netlist, XDUT.<path>
    (a port: itself); the CDL: the pin's net in the CDL hierarchy"""
    names = cfg.get('monitor') or []
    if not names:
        return {}
    from . import monitor as MON
    kept = sel.path_devices | sel.load_devices
    anc = {n: MON.anchor(n, ckt.devices, ckt.net_of, ckt.ports, among=kept) for n in names}
    miss = [n for n, a in anc.items() if a is None]
    if miss:
        log(f"   monitor: not on the kept path / load devices or not in the DSPF: {', '.join(miss)}")
    ports = {p.upper() for p in ckt.ports}
    out = {}
    for k in tasks:
        if k == 'cdl':
            from .gui import lookup as LK
            subs = LK._cached(Path(cfg['input']['cdl']), LK._cdl)
            got = {}
            for n, a in anc.items():
                if a is None:
                    continue
                net = a[1] if a[0] == 'port' else (ckt.net_of(MON.node(a, {d.name: d for d in ckt.devices})) or '')
                c = LK.cdl_net(subs, cfg['input'].get('top') or '', net) if (subs and net) else ''
                if c:
                    got[n] = c if c.upper() in ports else f'XDUT.{c}'
            out[k] = got
            continue
        circ = ckt if k == 'full' else nets[k][0]
        by = {d.name: d for d in circ.devices}
        paths = npaths.get(k) if (k not in ('full', 'pathcut', 'polygon', 'pi') and 'readable' in nets[k][1]) else None
        got = {}
        for n, a in anc.items():
            nd = MON.node(a, by)
            if nd is None:
                continue
            nd = paths.get(nd, nd) if paths else nd
            got[n] = nd if nd.upper() in ports else f'XDUT.{nd}'
        out[k] = got
    return out


def main(cfg_path, overrides=None, verify=None, log=print) -> int:
    cfg, events = C.load(cfg_path, overrides)
    if verify is False:                                  # --no-verify: same as --sim none
        for k in cfg['levels']:
            cfg['levels'][k]['sim'] = False
    if cfg.get('mode') == 'internal':                    # trigger + targets inside a block (internal.py)
        from . import internal
        return internal.run(cfg, log=log)
    if cfg.get('mode') == 'block':                       # whole netlist + the user's testbench (block.py)
        from . import block
        return block.main(cfg, log=log)
    LV = cfg['levels']
    cfg['verify']['enable'] = LV['dspf']['sim']
    B.reader(cfg['input']['format'])                     # refuses an unknown format before any work
    if cfg['reduce']['loads'] != 'keep_gates':
        raise SystemExit("reduce.loads: only 'keep_gates' is implemented")
    sim = B.use(cfg)
    out = Path(cfg['output_dir'])
    out.mkdir(parents=True, exist_ok=True)
    import yaml
    (out / 'config.resolved.yaml').write_text(yaml.safe_dump(C.prune(cfg), sort_keys=False))
    sim.REUSE = bool(cfg['discovery']['reuse'])
    from .sim import reuse as REU
    rr = set(cfg.get('rerun') or [])
    rdirs = []
    for e in events:
        w = out / e.name
        rdirs += ([w / 'full'] if 'dspf' in rr else []) + [w / k / 'sim' for k in ('pathcut', 'polygon', 'pi', 'cdl') if k in rr]
        rdirs += [w / f'tol{float(t)}' / 'sim' for t in cfg['reduce']['tol']] if 'reduced' in rr else []
    REU.setup(sim, cfg, rdirs, log)
    readable.CROSS_CC_GROUND = spice_value(str(cfg['reduce']['coupling']['cross_instance_ground_below']))
    t0 = time.time()
    stream_ev = cfg['reduce'].get('engine') == 'stream'
    if stream_ev:                                        # the DSPF indexed; each event loads its path nets only
        from . import stream as STM
        ix = STM.open_index(cfg)
        ckt, clean = STM.StreamCircuit(ix), None
    else:
        ckt = B.read_netlist(cfg)
        clean = lossless.cleanup(ckt) if cfg['reduce']['lossless'] else ckt
    cinfo = CDL.read(cfg['input']['cdl'], cfg['input']['top']) if cfg['input']['cdl'] else None
    log(f'read {Path(cfg["input"]["netlist"]).name}: {ckt.stats()}  ({time.time() - t0:.1f}s'
        + (', reduce.engine stream: index only)' if stream_ev else ')'))
    from . import stream as _STM
    _pw = _STM.plan_lines(_STM.plan(cfg))[1]
    if _pw:
        log(f'   WARNING: {_pw}')
    tols = [float(x) for x in cfg['reduce']['tol']]
    for w in cfg.get('config_warnings') or []:
        log(f'warning: {w}')
    log('levels: netlist ' + ', '.join(k for k in LV if LV[k]['netlist'] and k not in ('dspf', 'cdl')) +
        '; simulate ' + (', '.join(k for k in LV if LV[k]['sim']) or 'none'))
    jobs = int(cfg['simulator']['jobs'])
    vcfg = cfg['verify']
    rows: List[dict] = []
    dspf_info: Dict[str, dict] = {}
    rep_events: List[dict] = []
    full_stats = ckt.stats()
    failed = False
    t_read = time.time() - t0
    for ev in events:
        wd = out / ev.name
        T = time.time()
        steps = [('read DSPF + CDL (once per run)', t_read)]
        REV = dict(name=ev.name, trigger=f'{ev.trigger_pin} {"rise" if ev.rising else "fall"}', outputs=[],
                   levels=[], steps=steps)
        rep_events.append(REV)

        def step(name):
            nonlocal T
            steps.append((name, time.time() - T))
            T = time.time()
        log(f'\n== event {ev.name}: trigger {ev.trigger_pin} {"rise" if ev.rising else "fall"}, '
            f'static {" ".join(f"{k}={int(v)}" for k, v in sorted(ev.static.items()))}')
        init_nets, init_warn = INIT.resolve(ckt, ev.init, ev.supplies) if ev.init else ({}, [])
        for w in init_warn:
            log(f'   {w}')
        init_bad: list = []
        states = P.discover(ckt, ev, wd / 'discover', init_nets=init_nets, init_report=init_bad)
        if init_nets:
            log(f'   init ({(ev.init or {}).get("mode", "nodeset")}): {len(init_nets)} nets; '
                f'{"all hold at the trigger" if not init_bad else f"{len(init_bad)} FAILED"}')
        if init_bad:
            for b in init_bad[:5]:
                log(f'   init failed: {b}')
            failed = True
            rows.append(dict(event=ev.name, tol='', status='FAIL', note='init state not held'))
            REV['note'] = 'init state not held'
            continue
        sel = P.classify(ckt, ev, states)
        tog = {n for n, s in states.items() if s.toggles}
        (wd / 'discover' / 'report.json').write_text(json.dumps(dict(
            outputs=sel.outputs, toggling=sorted(tog), tied=sel.tie, warnings=sel.warnings,
            path_devices=len(sel.path_devices), load_devices=len(sel.load_devices)), indent=1))
        log(f'   discovery: outputs {sel.outputs or "NONE"}; {len(tog)} toggling nets; '
            f'{len(sel.path_devices)} path + {len(sel.load_devices)} load devices; {len(sel.tie)} tied; '
            f'{len(sel.warnings)} warnings')
        for w in sel.warnings[:5]:
            log(f'   warning: {w}')
        if not sel.outputs:
            failed = True
            rows.append(dict(event=ev.name, tol='', status='FAIL', note='no responding output'))
            REV['note'] = 'no responding output'
            continue
        REV['outputs'] = list(sel.outputs)
        step('discovery (ideal-wire simulation, cached)')
        if stream_ev:                                    # the kept nets, their coupled nets, the init nets
            kn = P.keep_nets(ckt, sel, ev)
            full = STM.load_sorted(ix, set(kn) | set(init_nets) | set(STM.coupled_nets(ix, kn)))
            ev_clean = lossless.cleanup(full) if cfg['reduce']['lossless'] else full
            log(f'   stream: {len(kn)} kept nets loaded (+ coupled / init nets: {len(full.res)} R, '
                f'{len(full.caps)} C in memory)')
        else:
            full, ev_clean = ckt, clean
        from . import netcache as NC                     # netlists built before with the same inputs + settings
        nkey = NC.key(cfg, 'event', next((e for e in cfg.get('events') or [] if str(e.get('name')) == ev.name),
                                         ev.name))
        nsrc = NC.find(cfg, wd, nkey, 'netlists' in rr, log)
        if nsrc is not None:
            obj = NC.use(nsrc, wd, nkey)
            nets = {k: (c, {kk: wd / vv for kk, vv in f.items()}, ini) for k, (c, f, ini) in obj['nets'].items()}
            npaths = obj['npaths']
            raw_nets = set(obj['raw_nets'])
            log('   netlists reused (same inputs + settings, not built again' +
                (f'; linked from {nsrc}' if Path(nsrc).resolve() != wd.resolve() else '') +
                '; --rerun netlists builds them)')
            step('netlists reused')
        else:
            NC.unlink_links(wd)
            cut = P.cut(ev_clean, sel, ev)
            raw_cut = P.cut(full, sel, ev)
            nets = {}
            npaths: dict = {}                                # tol -> {flat node: its path in the readable netlist}
            if LV['pathcut']['netlist']:                     # path cut: the path's full RC, nothing reduced yet
                cmap = {}
                for n, nd in raw_cut.nodes.items():
                    cmap.setdefault(nd.net, n)
                cfile = spice.write(raw_cut, wd / 'pathcut' / f'{ev.name}_pathcut.sp', title=f'{ev.name} path cut')
                nets['pathcut'] = (raw_cut, {'flat': cfile}, [(cmap[n], ev.level(v)) for n, v in init_nets.items() if n in cmap])
            step('path cut')
            if LV['polygon']['netlist']:                     # middle level: one R per layer shape, positions kept
                from .reduce import polygon
                pg = polygon.build(raw_cut)
                pmap = {}
                for n, nd in pg.nodes.items():
                    pmap.setdefault(nd.net, n)
                pfile = spice.write(pg, wd / 'polygon' / f'{ev.name}_polygon.sp', title=f'{ev.name} polygon level')
                nets['polygon'] = (pg, {'flat': pfile}, [(pmap[n], ev.level(v)) for n, v in init_nets.items() if n in pmap])
                step('polygon level')
            for tol in tols:
                rep = []
                red = netblock.compact(cut, sel.path_devices, tog, tol=tol, report=rep,
                                       r_floor=float(cfg['reduce']['r_floor']),
                                       keep_cc=bool(cfg['reduce']['coupling']['explicit_between_toggling']),
                                       **netblock.limits(cfg, ev.supplies))
                stem = f'{ev.name}_tol{tol}'
                files = {}
                nmap: dict = {}
                if cfg['emit']['readable']:
                    files['readable'] = readable.write(red, wd / f'tol{tol}' / f'{stem}.sp', sel=sel, event=ev,
                                                       toggling=tog, cdl=cinfo, blocks=rep, node_map=nmap,
                                                       node_paths=npaths.setdefault(tol, {}),
                                                       notes=[f'RC block tolerance {tol}', f'config {Path(cfg_path).name}'])
                if cfg['emit']['flat'] or not files:
                    files['flat'] = spice.write(red, wd / f'tol{tol}' / f'{stem}_flat.sp', title=stem)
                    if not nmap:
                        for n, nd in red.nodes.items():
                            nmap.setdefault(nd.net, n)
                # state init in the reduced netlist: same nets, mapped to their reduced node
                red_init = [(nmap[n], ev.level(v)) for n, v in init_nets.items() if n in nmap]
                nets[tol] = (red, files, red_init)
                try:                                       # state for explain / whatif (loaded in ~1 s)
                    from . import state as ST
                    ST.save(cfg, ev.name, tol, ckt=ckt, cinfo=cinfo, sel=sel, tog=tog, red=red, rep=rep,
                            pg=nets['polygon'][0] if 'polygon' in nets else polygon_for_state(raw_cut))
                except Exception as e:
                    log(f'   state not saved ({e}); explain / whatif will rebuild it')
                from .emit import pinmap                     # device pin -> node on each level
                pinmap.write(wd / f'tol{tol}' / 'pin_map.csv', ckt.devices, red.devices,
                             nets['polygon'][0].devices if 'polygon' in nets else None, ckt.net_of)
                step(f'reduce tol {tol} + write')
            if LV['pi']['netlist'] and tols:                 # simplest level: one C1-R-C2 per net, from the finest tol
                try:
                    from .reduce import pi as PI
                    base_tol = min(tols)
                    red0 = nets[base_tol][0]
                    pick, pinfo = PI.for_reduced(red0, sel, ev, cinfo, tog)
                    pfile = spice.write(pick, wd / 'pi' / f'{ev.name}_pi.sp', title=f'{ev.name} pi level (from tol {base_tol})')
                    first = {}
                    for n_, nd in pick.nodes.items():
                        first.setdefault(nd.net, n_)
                    pdrv = PI.node_map(pinfo)
                    pi_init = [(pdrv.get(n) or first[n], ev.level(v)) for n, v in init_nets.items() if (pdrv.get(n) or first.get(n))]
                    nets['pi'] = (pick, {'flat': pfile}, pi_init)
                    kept = [i for i in pinfo if 'kept' in i]
                    log(f'   pi level: {len(pinfo) - len(kept)} nets as C1-R-C2'
                        + (f"; kept as reduced: {', '.join(i['net'] + ' (' + i['kept'] + ')' for i in kept[:4])}" if kept else ''))
                    step('pi level')
                except Exception as e:
                    log(f'   pi level skipped ({type(e).__name__}: {e})')
            raw_nets = set(raw_cut.nets)
            if NC.enabled(cfg):
                try:
                    from . import state as ST
                    files = [NC.rel(wd, f) for _c, fs, _i in nets.values() for f in fs.values()]
                    for t in tols:
                        files += [f'tol{t}/pin_map.csv', f'tol{t}/pin_map.sqlite', NC.rel(wd, ST.path(cfg, ev.name, t))]
                    NC.save(wd, nkey, files, dict(
                        nets={k: (c, {kk: NC.rel(wd, vv) for kk, vv in fs.items()}, ini) for k, (c, fs, ini) in nets.items()},
                        npaths=npaths, raw_nets=sorted(raw_nets)))
                except Exception as e:
                    log(f'   warning: netlists not cached for reuse ({type(e).__name__}: {e})')
        # ---- verification (full reference + every tol, in parallel)
        picked = None
        try:                                           # path waterfall / neighbour charts: nodes to save in the full sim
            from .emit import waves
            picked = waves.pick(full, sel, states, ev, raw_nets)
        except Exception as e:
            log(f'   waveform charts skipped ({e})')
        if vcfg['enable']:
            saves = [ev.trigger_pin] + [x for o in sel.outputs for x in (o, o + '_far')]
            full_init = [(INIT.dspf_node(full, n), ev.level(v)) for n, v in init_nets.items()]
            tasks = {'full': (cfg['input']['netlist'], wd / 'full', full_init)}
            for tol, (red, files, red_init) in nets.items():
                if not LV[tol if tol in ('polygon', 'pathcut', 'pi') else 'reduced']['sim']:
                    continue
                tasks[tol] = (files.get('readable') or files['flat'],
                              wd / (tol if tol in ('polygon', 'pathcut', 'pi') else f'tol{tol}') / 'sim', red_init)
            if LV['cdl']['sim']:                         # pre-layout: same stimulus and models, no parasitics
                cdl_init, unmapped = _cdl_init(cfg['input']['cdl'], cfg['input']['top'], init_nets, ev)
                if unmapped:
                    log(f"   cdl: {len(unmapped)} init net(s) not found in the CDL: {', '.join(unmapped[:5])}")
                tasks['cdl'] = (cfg['input']['cdl'], wd / 'cdl' / 'sim', cdl_init)
            mon_nodes = _monitor_nodes(cfg, ckt, sel, nets, npaths, tasks, log)
            with ThreadPoolExecutor(max_workers=jobs) as ex:
                extra = [s for s in waves.saves(picked, ckt.ports) if s not in saves] if picked else []
                futs = {k: ex.submit(_sim_timed, nl, ev, d, saves + (extra if k == 'full' else []) +
                                     [x for x in (mon_nodes.get(k) or {}).values() if x not in saves], ini)
                        for k, (nl, d, ini) in tasks.items()}
                res, bad, simt = {}, {}, {}
                mon_waves = {}
                for k, f in futs.items():
                    wf, bad[k], simt[k] = f.result()
                    mon_waves[k] = {n: (wf['time'], wf[x]) for n, x in (mon_nodes.get(k) or {}).items()
                                    if x in wf and 'time' in wf}
                    if k == 'full':
                        wf_full = wf
                    res[k] = measure(wf, ev, sel.outputs, vcfg['metrics'])
                    if bad[k]:
                        log(f'   init check FAILED in {k}: {bad[k][:3]}')
            ref = res['full']
            log('   full DSPF: ' + '  '.join(f'{k} {v:.2f}' for k, v in ref.items()))
            if cfg.get('monitor'):
                from . import monitor as MON
                MON.write(wd, cfg['monitor'], list(tasks), {k: 'dspf' if k == 'full' else _label(k) for k in tasks},
                          mon_nodes, mon_waves, 'full', log)
            REU.report(sim, out, log)
            sim.LINKED = []
            step(f'simulations ({len(tasks)}, {jobs} in parallel)')
            REV['levels'].append(dict(level='full DSPF', R=full_stats['R'], Cg=full_stats['C'] - full_stats['Cc'],
                                      Cc=full_stats['Cc'], MOSFET=full_stats['devices'],
                                      metrics={k: (v, None) for k, v in ref.items()}, netlist=cfg['input']['netlist'],
                                      sim=str(wd / 'full'), time_s=simt['full']))
        else:
            REV['levels'].append(dict(level='full DSPF', R=full_stats['R'], Cg=full_stats['C'] - full_stats['Cc'],
                                      Cc=full_stats['Cc'], MOSFET=full_stats['devices'], netlist=cfg['input']['netlist']))
        cdl_rows = None
        if vcfg['enable'] and 'cdl' in res:
            row = dict(event=ev.name, tol='cdl', R=0, C=0, Cc=0, MOSFET=full_stats['devices'], netlist=cfg['input']['cdl'])
            _compare(row, res['cdl'], ref)
            row['status'] = 'INFO'
            cdl_rows = (row, dict(level='cdl (no parasitics)', R=0, Cg=0, Cc=0, MOSFET=full_stats['devices'],
                                  netlist=row['netlist'], sim=str(wd / 'cdl' / 'sim'),
                                  metrics={k: (row[k], row[k + ':err%']) for k in ref},
                                  worst=row['worst_err%'], status='INFO', time_s=simt.get('cdl')))
        for tol, (red, files, _ri) in nets.items():
            st = red.stats()
            row = dict(event=ev.name, tol=tol, R=st['R'], C=st['C'] - st['Cc'], Cc=st['Cc'], MOSFET=st['devices'],
                       netlist=str(files.get('readable') or files['flat']))
            if vcfg['enable'] and tol in res:
                worst = _compare(row, res[tol], ref)
                row['status'] = 'PASS' if (worst <= float(vcfg['target']) and not bad.get(tol) and not bad.get('full')) else 'FAIL'
                if tol == 'pi':                              # informational: shown, never fails the run
                    row['status'] = 'INFO'
                failed |= row['status'] == 'FAIL'
                log(f'   {_label(tol):<9} R={st["R"]:<4} C={row["C"]:<4} Cc={st["Cc"]:<4} MOSFET={st["devices"]:<4} '
                    f'worst {row["worst_err%"]}%  {row["status"]}\n      ' +
                    '  '.join(f'{k} {row[k + ":err%"]:+.2f}%' for k in ref))
            else:
                row['status'] = 'NOT VERIFIED'
                log(f'   {_label(tol):<9} R={st["R"]:<4} C={row["C"]:<4} Cc={st["Cc"]:<4} -> {row["netlist"]}')
            reduced = tol not in ('polygon', 'pathcut', 'pi')
            row['schematic'] = _schematic(cfg, ev, tol, red, sel, tog, cinfo, wd, log) if reduced else ''
            row['canvas'] = _canvas(cfg, ev, tol, red, sel, tog, cinfo, wd, log) if reduced else ''
            rows.append(row)
            REV['levels'].append(dict(
                level=_label(tol) if tol in ('polygon', 'pathcut', 'pi') else f'reduced tol {tol}', R=st['R'],
                Cg=st['C'] - st['Cc'], Cc=st['Cc'], MOSFET=st['devices'], netlist=row['netlist'],
                sim=str(wd / (tol if not reduced else f'tol{tol}') / 'sim'),
                metrics={k: (row[k], row[k + ':err%']) for k in (ref if tol in res else {})} if vcfg['enable'] else {},
                worst=row.get('worst_err%'), status=row['status'], time_s=simt.get(tol) if vcfg['enable'] else None))
            if reduced and row['schematic'] and not REV.get('schematic'):
                REV['schematic'] = row['schematic']
                REV['stages'] = _stage_table(red, sel, ev, cinfo, tog)
        if cdl_rows:                                     # pre-layout row last
            rows.append(cdl_rows[0])
            REV['levels'].append(cdl_rows[1])
            r_ = cdl_rows[0]
            log(f"   cdl       no parasitics (pre-layout)       worst {r_['worst_err%']}%  INFO\n      " +
                '  '.join(f'{k} {r_[k + ":err%"]:+.2f}%' for k in ref))
        dspf_info[ev.name] = dict(R=full_stats['R'], C=full_stats['C'] - full_stats['Cc'], Cc=full_stats['Cc'],
                                  MOSFET=full_stats['devices'], netlist=cfg['input']['netlist'],
                                  status='reference' if vcfg['enable'] else 'not simulated',
                                  metrics={k: round(v, 3) for k, v in ref.items()} if vcfg['enable'] else {})
        if picked and vcfg['enable']:
            try:
                REV['waves'] = _waves(wf_full, picked, ev, ckt, REV.get('stages') or [], wd)
                try:                                     # the GUI colours the schematic: red = switches in the event
                    (wd / 'waves' / 'toggling.json').write_text(json.dumps(dict(   # one event: 1 edge, 2 = a glitch
                        flips={n: (2 if s.kind == 'glitch' else 1) if s.toggles else 0
                               for n, s in sorted(states.items())})))
                except (OSError, NameError):
                    pass
                step('waveform charts')
            except Exception as e:
                log(f'   waveform charts skipped ({e})')
        sch = cfg['emit'].get('schematic') or {}
        if sch.get('enable') and sch.get('prelayout') and cfg['input'].get('cdl'):
            try:
                from .emit import svg_schem
                static = {k: int(v) for k, v in ev.static.items()}
                r = svg_schem.draw_cdl(cfg['input']['cdl'], cfg['input']['top'], wd / 'schematic_prelayout',
                                       trigger=ev.trigger_pin, static=static, level=sch.get('level', 'gate'))
                log(f"   schematic (pre-layout): {r['index']}  ({len(r['issues'])} overlaps)")
                REV['prelayout'] = r['index']
            except Exception as e:
                log(f'   schematic (pre-layout) failed: {e}')
        pre = _canvas_prelayout(cfg, ev, wd, log)
        if pre:
            for r in rows:
                if r.get('event') == ev.name:
                    r['canvas_prelayout'] = pre
        step('schematics' + (' + Analog Canvas' if cfg['emit']['canvas'].get('enable') else ''))
    _summary(out, cfg, rows)
    (out / 'dspf.json').write_text(json.dumps(dspf_info, indent=1))   # the input row for the GUI level table
    code = int(vcfg['fail_exit_code']) if (failed and vcfg['enable']) else 0
    import sys
    from . import report
    rp = report.run_report(out, cfg, sys.argv[1:] or ['run', str(cfg_path)], rep_events, time.time() - t0, code)
    log(f'\nreport:  {rp}')
    log(f'summary: {out / "summary.md"}   ({time.time() - t0:.0f}s)   exit {code}')
    return code


def polygon_for_state(raw_cut):
    from .reduce import polygon
    return polygon.build(raw_cut)


def _waves(wf, picked, ev, ckt, stages, wd) -> dict:
    """write waves/waterfall.svg and waves/neighbours.svg (full DSPF) -> paths + neighbour table rows"""
    from .emit import waves
    d = wd / 'waves'
    d.mkdir(parents=True, exist_ok=True)
    stage_of = {str(s['net']).upper(): f"stage {s['stage']}" for s in stages}
    trig = ev.trigger_pin.upper()
    moves = [(pin, tm) for pin, steps in (ev.preamble or {}).items() if pin.upper() != trig
             for (tm, _), (_, prev) in zip(steps[1:], steps) if tm >= ev.t_trig - ev.tr and _ != prev]
    out = {'moves': [(p, tm) for p, tm in moves]}
    outs = [n for n in picked['chain'] if n in ckt.ports and n.upper() != trig]
    wfile = d / 'waterfall.svg'
    wfile.write_text(waves.waterfall(wf, picked, ev, ckt.ports, stage_of, moves,
                                     f'{ev.name}: path waterfall, {ev.trigger_pin} {"rise" if ev.rising else "fall"} '
                                     f'-> {len(outs)} output{"s" if len(outs) > 1 else ""} ({", ".join(outs[:4])}'
                                     f'{" …" if len(outs) > 4 else ""})', outputs=outs))
    out['waterfall'] = str(wfile)
    svg, rows = waves.neighbours(wf, picked, ev, ckt.ports, f'{ev.name}: path nets and the coupled nets that move')
    if svg:
        nfile = d / 'neighbours.svg'
        nfile.write_text(svg)
        out['neighbours'] = str(nfile)
    out['rows'] = rows
    return out


def _stage_table(red, sel, ev, cinfo, tog) -> List[dict]:
    """per path stage: R max on its net (driver -> farthest receiver), total ground C, Cc, element count"""
    try:
        from .explain import segment_list
        segs = segment_list(red, sel, ev, cinfo, tog)
    except Exception:
        return []
    parent, rval = {}, {}                              # reduced tree: n2 hangs below n1 (as in the schematic)
    for r in red.res:
        parent[r.n2] = r.n1
        rval[r.n2] = r.value

    def height(n):                                     # R from the driver down to node n
        h, seen = 0.0, set()
        while n in parent and n not in seen:
            seen.add(n); h += rval[n]; n = parent[n]
        return h

    # per net, in one pass each (was one scan of the whole netlist per stage: quadratic in block mode)
    key = lambda n: (red.net_of(n) or n).upper()
    rs_of, cg_of, cc_of, nodes_of = defaultdict(list), defaultdict(float), defaultdict(float), defaultdict(list)
    for r in red.res:
        rs_of[key(r.n1)].append(r.value)
    for c in red.caps:
        if not c.coupling:
            cg_of[key(c.n1)] += c.value
        else:
            for k in {key(c.n1), key(c.n2)}:
                cc_of[k] += c.value
    for n, nd in red.nodes.items():
        nodes_of[(nd.net or '').upper()].append(n)
    for s in segs:
        up = s['net']
        rs = rs_of.get(up, [])
        cg = cg_of.get(up, 0.0)
        cc = cc_of.get(up, 0.0)
        nodes = nodes_of.get(up, [])
        rx = {x.split('.')[0].upper() for x in s.get('receivers') or []}
        path_rx = [n for n in nodes if ':' in n and n.split(':', 1)[1].upper() in rx]
        rp = max([height(n) for n in path_rx] or [height(n) for n in nodes] or [0.0])
        s['R'] = f'{rp:.1f} ohm' if rs else ''           # driver -> farthest path receiver
        s['Rt'] = f'{sum(rs):.1f} ohm' if rs else ''                 # every reduced R on the net, summed
        s['Cg'] = f'{cg * 1e15:.3f} fF'
        s['Cc'] = f'{cc * 1e15:.3f} fF'
        s['n'] = len(s['elements'])
        s['cell'] = s['driver'].split('.')[0] if not s['driver'].startswith('port') else s['driver']
    return segs


_CANVAS_SKIP_LOGGED = set()


def _schematic(cfg, ev, tol, red, sel, tog, cinfo, wd, log) -> str:
    """SVG/HTML drawing of the reduced netlist (pure Python, never needs Analog Canvas); never fails the run."""
    sch = cfg['emit'].get('schematic') or {}
    if not sch.get('enable'):
        return ''
    if cinfo is None:
        return 'skipped: no CDL (input.cdl)'
    try:
        from .emit import svg_schem
        st = red.stats()
        title = [f'{cfg["name"]}: event {ev.name}, trigger {ev.trigger_pin} {"rise" if ev.rising else "fall"} -> '
                 f'{" ".join(sel.outputs)}',
                 f'reduced (tol {tol}): {st["R"]} R, {st["C"] - st["Cc"]} C, {st["Cc"]} Cc, {st["devices"]} MOSFETs. '
                 f'Per net: R driver -> farthest path receiver, total ground C, explicit Cc']
        r = svg_schem.draw_reduced(red, sel, ev, cinfo, tog, title, wd / f'tol{tol}' / 'schematic',
                                   level=sch.get('level', 'gate'))
        log(f"   schematic: {r['index']}  ({len(r['issues'])} overlaps)")
        return r['index']
    except Exception as e:
        log(f'   schematic failed: {e}')
        return f'failed: {e}'


def _canvas(cfg, ev, tol, red, sel, tog, cinfo, wd, log) -> str:
    """Optional gate-level canvas drawing; never fails the run (status string for the summary)."""
    cv = cfg['emit']['canvas']
    if not cv.get('enable'):
        return ''
    if cv.get('events', 'all') != 'all' and ev.name not in cv['events']:
        return ''
    if cv.get('tol', 'all') != 'all' and not any(abs(float(t) - tol) < 1e-12 for t in cv['tol']):
        return ''
    from .emit import canvas_cli, canvas_gate
    reason = canvas_cli.available(cv.get('cli') or canvas_cli.DEFAULT_CLI)
    if reason or cinfo is None:
        reason = reason or 'no CDL given (input.cdl)'
        if reason not in _CANVAS_SKIP_LOGGED:
            log(f'   canvas skipped: {reason}')
            _CANVAS_SKIP_LOGGED.add(reason)
        return f'skipped: {reason}'
    st = red.stats()
    title = [f'{cfg["name"]}: event {ev.name}, trigger {ev.trigger_pin} {"rise" if ev.rising else "fall"} -> '
             f'{" ".join(sel.outputs)}',
             f'reduced (tol {tol}): {st["R"]} R, {st["C"] - st["Cc"]} C, {st["Cc"]} Cc, {st["devices"]} MOSFETs; '
             f'drawn from CDL + reduced netlist; per-net block = C_near, R to path receiver, C_far']
    try:
        rep = canvas_gate.draw(red, sel, ev, cinfo, tog, title, wd / f'tol{tol}', 'canvas_gate',
                               cli=cv.get('cli'), version=cv.get('version'), svg_only=bool(cv.get('svg_only')),
                               max_tries=int(cv.get('max_tries', 4)), log=log, level=cv.get('level', 'gate'))
    except Exception as e:                                   # a drawing problem must never fail the reduction
        log(f'   canvas failed: {e}')
        return f'failed: {e}'
    n = len(rep.get('overlaps') or [])
    status = 'clean' if n == 0 else f'{n} overlaps (see canvas_report.json)'
    log(f'   canvas: {status} after {rep.get("attempts")} attempt(s) -> {rep.get("workspace")}')
    return status


def _canvas_prelayout(cfg, ev, wd, log) -> str:
    """Optional pre-layout drawing of input.cdl for this event (trigger orders the columns, static pins as ties)."""
    cv = cfg['emit']['canvas']
    if not (cv.get('enable') and cv.get('prelayout')):
        return ''
    if cv.get('events', 'all') != 'all' and ev.name not in cv['events']:
        return ''
    from .emit import canvas_cli, canvas_gate
    reason = canvas_cli.available(cv.get('cli') or canvas_cli.DEFAULT_CLI)
    if reason or not cfg['input'].get('cdl'):
        return f"skipped: {reason or 'no CDL given (input.cdl)'}"
    try:
        rep = canvas_gate.draw_cdl(cfg['input']['cdl'], cfg['input']['top'], wd, 'canvas_prelayout',
                                   trigger=ev.trigger_pin, static={k: int(v) for k, v in ev.static.items()},
                                   cli=cv.get('cli'), version=cv.get('version'), svg_only=bool(cv.get('svg_only')),
                                   max_tries=int(cv.get('max_tries', 4)), log=log, level=cv.get('level', 'gate'))
    except Exception as e:
        log(f'   pre-layout canvas failed: {e}')
        return f'failed: {e}'
    n = len(rep.get('overlaps') or [])
    status = 'clean' if n == 0 else f'{n} overlaps (see canvas_report.json)'
    log(f'   pre-layout canvas: {status} -> {rep.get("workspace")}')
    return status


def _summary(out: Path, cfg: dict, rows: List[dict]) -> None:
    keys: List[str] = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(out / 'summary.csv', 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    sim = cfg['simulator']
    lines = [f'# pexreduce run: {cfg["name"]}', '',
             f'- netlist: `{cfg["input"]["netlist"]}` (top {cfg["input"]["top"]})',
             f'- corner: {", ".join(Path(i).name for i in sim["includes"])}, '
             f'{" ".join(f"{k}={v}" for k, v in cfg["supplies"].items())} V, {sim["temp"]} °C',
             f'- trigger: {cfg["trigger"]}; window {cfg["window"]}',
             f'- target: {100 * float(cfg["verify"]["target"]):.1f}% per metric', '']
    show = [k for k in keys if k.endswith(':err%')]
    head = ['event', 'tol', 'R', 'C', 'Cc', 'MOSFET'] + show + ['worst_err%', 'status'] + \
        (['canvas'] if any(r.get('canvas') for r in rows) else []) + \
        (['canvas_prelayout'] if any(r.get('canvas_prelayout') for r in rows) else [])
    lines.append('| ' + ' | '.join(h.replace(':err%', ' err%') for h in head) + ' |')
    lines.append('|' + '---|' * len(head))
    for r in rows:
        lines.append('| ' + ' | '.join(str(r.get(h, '')) for h in head) + ' |')
    lines += ['', 'Netlists:'] + [f'- `{r["netlist"]}`' for r in rows if r.get('netlist')]
    (out / 'summary.md').write_text('\n'.join(lines) + '\n')
