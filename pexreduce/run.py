"""`pexreduce run <config.yaml>`: reduce -> (simulate full vs reduced) -> summary, per event x tol.

Exit code: 0 if every verified metric is within verify.target, verify.fail_exit_code otherwise
(also when an event has no responding output).
"""
from __future__ import annotations
import csv
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List

from . import config as C
from . import path as P
from . import init as INIT
from .adapters import cdl as CDL
from .adapters import xact_dspf
from .emit import readable, spice
from .ir import spice_value
from .reduce import lossless, netblock
from .sim import psf, spectre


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


def _label(tol) -> str:
    return tol if tol in ('polygon', 'pathcut') else f'tol {tol}'


def _sim(netlist, ev, wd, saves, init_nodes=None):
    """init_nodes: [(node inside XDUT, volts)]; the first 200 are saved and checked at the trigger."""
    chk = [(f'XDUT.{n}', v) for n, v in (init_nodes or [])][:200]
    spectre.deck(netlist, ev, wd, saves=list(saves) + [k for k, _ in chk], init_nodes=init_nodes)
    spectre.run(wd)
    wf = spectre.waveforms(wd)
    bad = P.check_init(wf, chk, ev.t_trig - ev.tr, ev.vdd - ev.vss) if chk else []
    return wf, bad


def main(cfg_path, overrides=None, verify=None, log=print) -> int:
    cfg, events = C.load(cfg_path, overrides)
    if verify is not None:
        cfg['verify']['enable'] = verify
    if cfg['input']['format'] != 'xact-dspf':
        raise SystemExit(f"input.format {cfg['input']['format']!r} not supported yet (xact-dspf only)")
    if cfg['reduce']['loads'] != 'keep_gates':
        raise SystemExit("reduce.loads: only 'keep_gates' is implemented")
    if cfg['simulator']['backend'] != 'spectre':
        raise SystemExit("simulator.backend: only 'spectre' is implemented")
    out = Path(cfg['output_dir'])
    out.mkdir(parents=True, exist_ok=True)
    import yaml
    (out / 'config.resolved.yaml').write_text(yaml.safe_dump(cfg, sort_keys=False))
    spectre.REUSE = bool(cfg['discovery']['reuse'])
    readable.CROSS_CC_GROUND = spice_value(str(cfg['reduce']['coupling']['cross_instance_ground_below']))
    t0 = time.time()
    ckt = xact_dspf.read(cfg['input']['netlist'])
    clean = lossless.cleanup(ckt) if cfg['reduce']['lossless'] else ckt
    cinfo = CDL.read(cfg['input']['cdl'], cfg['input']['top']) if cfg['input']['cdl'] else None
    log(f'read {Path(cfg["input"]["netlist"]).name}: {ckt.stats()}  ({time.time() - t0:.1f}s)')
    tols = [float(x) for x in cfg['reduce']['tol']]
    jobs = int(cfg['simulator']['jobs'])
    vcfg = cfg['verify']
    rows: List[dict] = []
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
        cut = P.cut(clean, sel, ev)
        raw_cut = P.cut(ckt, sel, ev)
        nets = {}
        if cfg['emit'].get('pathcut', True):             # path cut: the path's full RC, nothing reduced yet
            cmap = {}
            for n, nd in raw_cut.nodes.items():
                cmap.setdefault(nd.net, n)
            cfile = spice.write(raw_cut, wd / 'pathcut' / f'{ev.name}_pathcut.sp', title=f'{ev.name} path cut')
            nets['pathcut'] = (raw_cut, {'flat': cfile}, [(cmap[n], ev.level(v)) for n, v in init_nets.items() if n in cmap])
        step('path cut')
        if cfg['emit']['polygon']:                       # middle level: one R per layer shape, positions kept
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
                                   keep_cc=bool(cfg['reduce']['coupling']['explicit_between_toggling']))
            stem = f'{ev.name}_tol{tol}'
            files = {}
            nmap: dict = {}
            if cfg['emit']['readable']:
                files['readable'] = readable.write(red, wd / f'tol{tol}' / f'{stem}.sp', sel=sel, event=ev,
                                                   toggling=tog, cdl=cinfo, blocks=rep, node_map=nmap,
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
            step(f'reduce tol {tol} + write')
        # ---- verification (full reference + every tol, in parallel)
        picked = None
        try:                                           # path waterfall / neighbour charts: nodes to save in the full sim
            from .emit import waves
            picked = waves.pick(ckt, sel, states, ev, set(raw_cut.nets))
        except Exception as e:
            log(f'   waveform charts skipped ({e})')
        if vcfg['enable']:
            saves = [ev.trigger_pin] + [x for o in sel.outputs for x in (o, o + '_far')]
            full_init = [(INIT.dspf_node(ckt, n), ev.level(v)) for n, v in init_nets.items()]
            tasks = {'full': (cfg['input']['netlist'], wd / 'full', full_init)}
            for tol, (red, files, red_init) in nets.items():
                tasks[tol] = (files.get('readable') or files['flat'],
                              wd / (tol if tol in ('polygon', 'pathcut') else f'tol{tol}') / 'sim', red_init)
            with ThreadPoolExecutor(max_workers=jobs) as ex:
                extra = [s for s in waves.saves(picked, ckt.ports) if s not in saves] if picked else []
                futs = {k: ex.submit(_sim_timed, nl, ev, d, saves + (extra if k == 'full' else []), ini)
                        for k, (nl, d, ini) in tasks.items()}
                res, bad, simt = {}, {}, {}
                for k, f in futs.items():
                    wf, bad[k], simt[k] = f.result()
                    if k == 'full':
                        wf_full = wf
                    res[k] = measure(wf, ev, sel.outputs, vcfg['metrics'])
                    if bad[k]:
                        log(f'   init check FAILED in {k}: {bad[k][:3]}')
            ref = res['full']
            log('   full DSPF: ' + '  '.join(f'{k} {v:.2f}' for k, v in ref.items()))
            step(f'simulations ({len(tasks)}, {jobs} in parallel)')
            REV['levels'].append(dict(level='full DSPF', R=full_stats['R'], Cg=full_stats['C'] - full_stats['Cc'],
                                      Cc=full_stats['Cc'], MOSFET=full_stats['devices'],
                                      metrics={k: (v, None) for k, v in ref.items()}, netlist=cfg['input']['netlist'],
                                      sim=str(wd / 'full'), time_s=simt['full']))
        else:
            REV['levels'].append(dict(level='full DSPF', R=full_stats['R'], Cg=full_stats['C'] - full_stats['Cc'],
                                      Cc=full_stats['Cc'], MOSFET=full_stats['devices'], netlist=cfg['input']['netlist']))
        for tol, (red, files, _ri) in nets.items():
            st = red.stats()
            row = dict(event=ev.name, tol=tol, R=st['R'], C=st['C'] - st['Cc'], Cc=st['Cc'], MOSFET=st['devices'],
                       netlist=str(files.get('readable') or files['flat']))
            if vcfg['enable']:
                worst = 0.0
                for k, f in ref.items():
                    m = res[tol][k]
                    if m != m or f != f:                     # NaN: the measurement itself failed
                        row[k] = m; row[k + ':full'] = f; row[k + ':err%'] = float('nan')
                        worst = float('inf')
                        continue
                    e = (m - f) / f
                    row[k] = round(m, 3)
                    row[k + ':full'] = round(f, 3)
                    row[k + ':err%'] = round(100 * e, 3)
                    worst = max(worst, abs(e))
                row['worst_err%'] = round(100 * worst, 3) if worst != float('inf') else 'nan'
                row['status'] = 'PASS' if (worst <= float(vcfg['target']) and not bad.get(tol) and not bad.get('full')) else 'FAIL'
                failed |= row['status'] == 'FAIL'
                log(f'   {_label(tol):<9} R={st["R"]:<4} C={row["C"]:<4} Cc={st["Cc"]:<4} MOSFET={st["devices"]:<4} '
                    f'worst {row["worst_err%"]}%  {row["status"]}\n      ' +
                    '  '.join(f'{k} {row[k + ":err%"]:+.2f}%' for k in ref))
            else:
                row['status'] = 'NOT VERIFIED'
                log(f'   {_label(tol):<9} R={st["R"]:<4} C={row["C"]:<4} Cc={st["Cc"]:<4} -> {row["netlist"]}')
            reduced = tol not in ('polygon', 'pathcut')
            row['schematic'] = _schematic(cfg, ev, tol, red, sel, tog, cinfo, wd, log) if reduced else ''
            row['canvas'] = _canvas(cfg, ev, tol, red, sel, tog, cinfo, wd, log) if reduced else ''
            rows.append(row)
            REV['levels'].append(dict(
                level=_label(tol) if tol in ('polygon', 'pathcut') else f'reduced tol {tol}', R=st['R'],
                Cg=st['C'] - st['Cc'], Cc=st['Cc'], MOSFET=st['devices'], netlist=row['netlist'],
                sim=str(wd / (tol if not reduced else f'tol{tol}') / 'sim'),
                metrics={k: (row[k], row[k + ':err%']) for k in (ref if vcfg['enable'] else {})},
                worst=row.get('worst_err%'), status=row['status'], time_s=simt.get(tol) if vcfg['enable'] else None))
            if reduced and row['schematic'] and not REV.get('schematic'):
                REV['schematic'] = row['schematic']
                REV['stages'] = _stage_table(red, sel, ev, cinfo, tog)
        if picked and vcfg['enable']:
            try:
                REV['waves'] = _waves(wf_full, picked, ev, ckt, REV.get('stages') or [], wd)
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
    for s in segs:
        up = s['net']
        on = lambda n: (red.net_of(n) or n).upper() == up
        rs = [r.value for r in red.res if on(r.n1)]
        cg = sum(c.value for c in red.caps if not c.coupling and on(c.n1))
        cc = sum(c.value for c in red.caps if c.coupling and (on(c.n1) or on(c.n2)))
        s['R'] = f'{max(rs):.1f} ohm' if rs else ''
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
