# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Read the project folder for the GUI: run configs and what their runs wrote. Read-only.

P1: configs (configs/*.yaml), per config: resolved name / output folder / events, levels from summary.csv, report and
    waveform-chart links.
P2 (reserved): stage list (explain --list), explain / what-if history (report/explain/history.json), change files.
"""
from __future__ import annotations
import csv
import json
import time
from pathlib import Path
from typing import Dict, List, Optional


def rel(root: Path, p) -> str:
    """project-relative path for /files/ links ('' if outside the project or missing)"""
    try:
        q = Path(p).resolve()
        if root.resolve() not in q.parents:              # a copied project: map .../runs/... into this project
            parts = q.parts
            if 'runs' in parts:
                q = root.resolve().joinpath(*parts[len(parts) - 1 - parts[::-1].index('runs'):])
        return str(q.relative_to(root.resolve())) if q.exists() else ''
    except (ValueError, OSError):
        return ''


def configs(root: Path, with_text: bool = False) -> List[dict]:
    out = []
    for p in sorted((root / 'configs').glob('*.y*ml')):
        d = config_info(root, p)
        if with_text:
            d['text'] = p.read_text()
        out.append(d)
    return out


def _internal_trigger(cfg) -> str:
    tr = cfg['trigger']
    when = (f" nearest {tr['t']}" if tr.get('t') is not None else f" #{tr.get('nth', 1)}") + \
        (f" in [{tr['window'][0]}, {tr['window'][1]}]" if tr.get('window') else '')
    return f"internal: {tr['net']} {tr.get('edge', 'rise')}{when} -> {', '.join(cfg['targets'])}"


def config_info(root: Path, p: Path) -> dict:
    from .. import config as C
    from .manage import is_protected
    d = dict(path=str(p.relative_to(root)), file=p.name, protected=is_protected(root, str(p.relative_to(root))))
    try:
        cfg, events = C.load(str(p))
    except Exception as e:                             # show the loader's message, do not hide the config
        d['error'] = str(e)
        return d
    out_dir = Path(cfg['output_dir'])
    tr = cfg.get('trigger') or {}
    if cfg.get('mode') == 'internal':                    # internal event: the source block config holds the inputs
        src = cfg['source']
        sp = Path(src['config'])
        d.update(name=cfg['name'], mode='internal', events=[e['name'] for e in cfg['events']],
                 output_dir=rel(root, out_dir) or str(out_dir), trigger=_internal_trigger(cfg),
                 source=rel(root, sp) or str(sp), source_level=src['level'], targets=cfg['targets'],
                 boundary_stages=cfg.get('boundary_stages', 0), netlist=sp.name, top='',
                 target=float(cfg['verify']['target']), abs=cfg['verify'].get('abs') or {})
        from ..internal import _safe as _isafe            # the run writes each event into _safe(name)
        d['run'] = run_info(root, out_dir if len(cfg['events']) == 1 else out_dir / _isafe(cfg['events'][0]['name']))
        d['levels'] = {k: {'netlist': v['netlist'], 'sim': v['sim']} for k, v in cfg['levels'].items()
                       if k in ('dspf', 'polygon', 'reduced', 'pi', 'cdl')}
        try:
            d['has_cdl'] = bool(C.load(src['config'])[0]['input'].get('cdl'))
        except Exception:
            d['has_cdl'] = False
        return d
    d.update(name=cfg['name'], events=[e.name for e in events], output_dir=rel(root, out_dir) or str(out_dir),
             trigger=(f"{tr['pin']} {tr.get('edge', 'rise')} @ {tr.get('t', '1n')}" if cfg.get('mode') != 'block'
                      else f"block: {Path(cfg['testbench']).name}"),
             netlist=Path(cfg['input']['netlist']).name, top=cfg['input'].get('top', ''))
    d['mode'] = cfg.get('mode', 'event')
    if d['mode'] == 'block':
        ini = cfg.get('init') or {}
        tb = Path(cfg['testbench'])
        d.update(testbench=rel(root, tb) if tb.exists() else '', testbench_name=tb.name, testbench_path=str(tb),
                 init=(f"{ini.get('mode', 'nodeset')} on {len(ini['nets'])} nets inside {ini.get('instance')}"
                       if ini.get('nets') else ''),
                 target=float(cfg['verify']['target']), abs=cfg['verify'].get('abs') or {})
    d['run'] = run_info(root, out_dir)
    lv_keys = C.BLOCK_LEVELS if d['mode'] == 'block' else list(cfg['levels'])
    d['levels'] = {k: {'netlist': v['netlist'], 'sim': v['sim']} for k, v in cfg['levels'].items() if k in lv_keys}
    d['has_cdl'] = bool(cfg['input'].get('cdl'))
    return d


def run_info(root: Path, out_dir: Path) -> dict:
    """what the last `run` of this config wrote"""
    summ = out_dir / 'summary.csv'
    if not summ.exists():
        return dict(exists=False)
    rj = out_dir / 'report.json'
    if rj.exists():
        try:
            j = json.loads(rj.read_text())
        except Exception:
            j = {}
        if j.get('mode') == 'block':
            return _block_run_info(root, out_dir, summ, j)
    rows = list(csv.DictReader(summ.open()))
    levels = []
    for r in rows:
        tol = r.get('tol', '')
        levels.append(dict(event=r.get('event', ''),
                           level={'pathcut': 'path cut', 'polygon': 'polygon', 'pi': 'pi (C1-R-C2)',
                                  'cdl': 'cdl (no parasitics)'}.get(tol, f'reduced tol {tol}' if tol else ''),
                           R=r.get('R', ''), C=r.get('C', ''), Cc=r.get('Cc', ''), MOSFET=r.get('MOSFET', ''),
                           worst=r.get('worst_err%', ''), status=r.get('status', r.get('note', '')),
                           netlist=rel(root, r['netlist']) if r.get('netlist') else ''))
    # the input row first per event (dspf.json from the run; older runs: path from the resolved config only)
    dj = out_dir / 'dspf.json'
    dinfo = {}
    try:
        dinfo = json.loads(dj.read_text()) if dj.exists() else {}
    except Exception:
        pass
    if not dinfo:
        try:
            import yaml
            rc = yaml.safe_load((out_dir / 'config.resolved.yaml').read_text())
            dinfo = {e: dict(netlist=rc['input']['netlist']) for e in {lv['event'] for lv in levels if lv['event']}}
        except Exception:
            pass
    out, done = [], set()
    for lv in levels:
        e = lv['event']
        if e not in done and e in dinfo:
            d = dinfo[e]
            out.append(dict(event=e, level='DSPF (full, the reference)', R=d.get('R', ''), C=d.get('C', ''),
                            Cc=d.get('Cc', ''), MOSFET=d.get('MOSFET', ''), worst='', status='REFERENCE'
                            if d.get('status', 'reference') == 'reference' else 'NOT VERIFIED',
                            netlist='', path=str(Path(d['netlist']).resolve()) if d.get('netlist') else ''))
        done.add(e)
        out.append(lv)
    levels = out
    waves = []
    for ev in sorted({lv['event'] for lv in levels if lv['event']}):
        wd = out_dir / ev / 'waves'
        waves.append(dict(event=ev, waterfall=rel(root, wd / 'waterfall.svg'), neighbours=rel(root, wd / 'neighbours.svg'),
                          schematic=rel(root, next(iter(sorted((out_dir / ev).glob('tol*/schematic/index.html'))), '')),
                          monitor=_monitor_files(root, out_dir / ev / 'monitor')))
    return dict(exists=True, when=time.strftime('%Y-%m-%d %H:%M', time.localtime(summ.stat().st_mtime)),
                report=rel(root, out_dir / 'report' / 'index.html'), summary=rel(root, out_dir / 'summary.md'),
                history=rel(root, out_dir / 'report' / 'explain' / 'index.html'), levels=levels, waves=waves)


def _monitor_files(root: Path, d: Path) -> dict:
    """monitor/: the charts (one per name) and the table, project-relative ({} if the run has none)"""
    if not (d / 'monitor.csv').exists():
        return {}
    return dict(csv=rel(root, d / 'monitor.csv'), charts=[rel(root, f) for f in sorted(d.glob('*.svg'))],
                json=rel(root, d / 'monitor.json') if (d / 'monitor.json').exists() else '')


_TB_EXT = ('.sp', '.spi', '.cir', '.spice', '.net', '.ckt')


def _block_run_info(root: Path, out_dir: Path, summ: Path, j: dict) -> dict:
    """a block-mode run (block.py): one row per level, and the measures (value, error) per level"""
    ref = j.get('reference') or {}
    names = j.get('measures') or sorted(ref)
    levels, meas = [], []
    for L in j.get('levels') or []:
        st, r = L.get('stats') or {}, L.get('result') or {}
        status = r.get('status') or ('REFERENCE' if L['level'] == 'dspf' and ref else 'NOT VERIFIED')
        nl = L.get('netlist') or ''
        sd = out_dir / L['level'] / 'sim'
        if L.get('measures') is None:                    # not simulated in this run: no stale links to an older one
            sd = out_dir / '.no_sim_in_this_run'
        levels.append(dict(event='block', level=L.get('label', L['level']), key=L['level'],
                           R=st.get('R', ''), C=(st.get('C', 0) - st.get('Cc', 0)) if st else '', Cc=st.get('Cc', ''),
                           MOSFET=st.get('devices', ''), status=status,
                           worst=f"{r['worst']:.3f}" if r.get('worst') is not None and L['level'] != 'dspf' else '',
                           bad=r.get('bad') or [],
                           netlist=rel(root, nl) if nl and L['level'] != 'dspf' else '',
                           path=str(Path(nl).resolve()) if nl and L['level'] == 'dspf' else '',
                           sim=rel(root, sd) if sd.exists() else '',
                           testbench=rel(root, next(iter(sorted(f for f in sd.iterdir() if f.suffix.lower() in
                                                                (*_TB_EXT, '.scs'))), '')) if sd.exists() else '',
                           mt0=rel(root, next(iter(sorted(sd.glob('*.mt0'))), '')) if sd.exists() else '',
                           log=rel(root, sd / 'spectre.log') if (sd / 'spectre.log').exists() else ''))
    sim_lv = [L for L in j.get('levels') or [] if L['level'] != 'dspf' and L.get('measures') is not None]
    for n in names:
        row = dict(name=n, ref=ref.get(n), abs=(j.get('abs') or {}).get(n), levels=[])
        for L in sim_lv:
            r = L.get('result') or {}
            e = (r.get('err') or {}).get(n)
            row['levels'].append(dict(value=(L.get('measures') or {}).get(n), err=e if isinstance(e, (int, float)) else None,
                                      note=e if isinstance(e, str) else '', bad=n in (r.get('bad') or [])))
        meas.append(row)
    try:
        ev0 = (json.loads((out_dir / 'report' / 'run.json').read_text()).get('events') or [{}])[0]
    except Exception:
        ev0 = {}
    ex = lambda p: rel(root, p) if p and Path(p).exists() else ''
    wv = ev0.get('waves') or {}
    hist = out_dir / 'report' / 'explain' / 'index.html'
    return dict(exists=True, mode='block', target=j.get('target'),
                when=time.strftime('%Y-%m-%d %H:%M', time.localtime(summ.stat().st_mtime)),
                report=rel(root, out_dir / 'report' / 'index.html'), summary=rel(root, out_dir / 'summary.md'),
                schematic=ex(ev0.get('schematic')), prelayout=ex(ev0.get('prelayout')),
                history=rel(root, hist) if hist.exists() else '', levels=levels, measures=meas,
                waves=[dict(event='block', waterfall=ex(wv.get('waterfall')), neighbours=ex(wv.get('neighbours')),
                            note=wv.get('note', ''))] if (wv.get('waterfall') or wv.get('note')) else [], measure_levels=[L.get('label') for L in sim_lv],
                monitor=_monitor_files(root, out_dir / 'monitor'), source=j.get('source'), two_ref=j.get('two_ref'))


# ------------------------------------------------------------------ pasted configs (P1)
import re as _re
_NAME = _re.compile(r'^[A-Za-z0-9_.-]{1,80}$')
TOP_KEYS_EXTRA = {'supplies', 'trigger'}            # required keys that have no default in config.DEFAULTS


def _fname(name: str) -> str:
    name = (name or '').strip()
    if not name:
        raise ValueError('fill in a file name (or start the YAML with a "# file: my_name" comment / a name: key)')
    if not name.endswith(('.yaml', '.yml')):
        name += '.yaml'
    if not _NAME.match(name) or name.startswith('.'):
        raise ValueError('file name: letters, digits, _ . - only (no folders), e.g. my_event_tt0p5v.yaml')
    return name


def _unknown_keys(d: dict) -> List[str]:
    """keys the tool does not know (an LLM may invent them; the loader ignores them silently).
    Checked: the top level, input and trigger (their full key sets are known); other sections are not checked."""
    from ..config import DEFAULTS
    sub = {'input': set(DEFAULTS['input']) | {'netlist', 'top'}, 'trigger': {'pin', 'edge', 't', 'tr'}}
    if d.get('mode') == 'block':
        sub['init'] = {'instance', 'mode', 'nets'}
    if d.get('mode') == 'internal':
        sub['trigger'] = {'net', 'edge', 'nth', 't', 'window'}
        sub['source'] = {'config', 'level', 'tol', 'event'}
    out = []                                             # top level, verify, reduce, discovery: config.check_keys
    for k, keys in sub.items():
        if isinstance(d.get(k), dict):
            out += [f'{k}.{s}' for s in d[k] if s not in keys]
    return out


def _under(root: Path, p) -> str:
    """project-relative if inside the project (the folder need not exist yet), else as given"""
    try:
        return str(Path(p).resolve().relative_to(root.resolve()))
    except ValueError:
        return str(p)


def check_text(root: Path, name: str, text: str, where: Path = None, new: bool = True) -> dict:
    """validate pasted YAML as if it were configs/<name>: parse, run the config loader, check referenced files.
    where: the folder its relative paths start from (default root/configs); new: warn if the name is taken"""
    where = Path(where) if where is not None else root / 'configs'
    import yaml
    from .. import config as C
    res = dict(ok=False, warnings=[], file=None)
    try:
        res['file'] = _fname(name)
    except ValueError as e:
        res['error'] = str(e)
        return res
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        res['error'] = f'not valid YAML: {e}'
        return res
    if not isinstance(data, dict):
        res['error'] = 'the YAML must be a mapping (key: value lines), not a list or a single value'
        return res
    req = {'block': ('input', 'testbench'), 'internal': ('source', 'trigger')}.get(data.get('mode'), ('input', 'trigger', 'supplies'))
    if data.get('mode') == 'internal' and 'events' in data:
        req = ('source', 'events')
    for k in req:
        if k not in data:
            res['error'] = f'missing required key: {k}'
            return res
    tmp = where / f'.gui_check_{abs(hash(text)) % 10**8}.tmp'
    try:
        tmp.write_text(text)
        cfg, events = C.load(str(tmp))
    except Exception as e:
        res['error'] = f'the config loader refused it: {type(e).__name__}: {e}'
        return res
    finally:
        if tmp.exists():                               # Python 3.8: no unlink(missing_ok)
            tmp.unlink()
    res['warnings'] += cfg.get('config_warnings') or []
    unk = _unknown_keys(data)
    if unk:
        res['warnings'].append('keys the tool does not know (ignored): ' + ', '.join(unk))
    res['warnings'] += _monitor_check(cfg)
    inp = cfg['input']
    for k in ('netlist', 'cdl', 'pdk_profile'):
        if inp.get(k) and not Path(inp[k]).exists():
            res['warnings'].append(f'input.{k} not found: {data["input"].get(k)} (paths are relative to the config folder)')
    for i, p in enumerate(cfg['simulator']['includes']):
        if not Path(p).exists():
            res['warnings'].append(f'simulator.includes[{i}] not found: {data.get("simulator", {}).get("includes", ["?"])[i]}')
    if cfg['loads'].get('file') and not Path(cfg['loads']['file']).exists():
        res['warnings'].append(f'loads.file not found: {data["loads"]["file"]}')
    if new and (where / res['file']).exists():
        res['warnings'].append(f'configs/{res["file"]} already exists: choose another name to save')
    if cfg.get('mode') == 'internal':
        from . import lookup as LK
        bo = LK.block_run_of(cfg)
        nets = {n.upper() for n in LK.net_names(bo, LK.dspf_of(cfg))} if bo is not None else set()
        if not nets:
            res['warnings'].append('the source block config has not been run: trigger / target net names not checked')
        for e in cfg['events']:
            for n in [e['trigger']['net']] + list(e['targets']):
                if nets and str(n).upper() not in nets and str(n).replace('.', '/').upper() not in nets:
                    res['warnings'].append(f'net {n} (event {e["name"]}) is not a DSPF net of the source block run '
                                           '(Name lookup tab: search it)')
        res.update(ok=True, info=dict(name=cfg['name'], events=[e['name'] for e in cfg['events']],
                                      trigger=_internal_trigger(cfg), static='', output_dir=_under(root, cfg['output_dir'])))
        return res
    if cfg.get('mode') == 'block':
        tb = Path(cfg['testbench'])
        if not tb.exists():
            res['warnings'].append(f'testbench not found: {data["testbench"]} (paths are relative to the config folder)')
        elif '{NETLIST}' not in tb.read_text(errors='replace'):
            res['warnings'].append('testbench has no {NETLIST} placeholder: every level would simulate the same netlist')
        elif '.meas' not in tb.read_text(errors='replace').lower():
            res['warnings'].append('testbench has no .measure lines: nothing to compare')
        res.update(ok=True, info=dict(name=cfg['name'], events=['block'], trigger=f'block: {tb.name}', static='',
                                      output_dir=_under(root, cfg['output_dir'])))
        return res
    tr = cfg['trigger']
    res.update(ok=True, info=dict(name=cfg['name'], events=[e.name for e in events],
                                  trigger=f"{tr['pin']} {tr.get('edge', 'rise')} @ {tr.get('t', '1n')}",
                                  static=', '.join(f'{k}={v}' for k, v in cfg['static'].items()),
                                  output_dir=_under(root, cfg['output_dir'])))
    return res


def _monitor_check(cfg) -> List[str]:
    """monitor: names checked against the name index of an earlier run of this config (pin_map.sqlite), if any;
    without one the run checks them (the run log names the unknown ones)"""
    names = cfg.get('monitor') or []
    if not names:
        return []
    out = Path(cfg['output_dir'])
    pm = sorted(out.glob('tol*/pin_map.csv')) + sorted(out.glob('*/tol*/pin_map.csv')) if out.exists() else []
    if not pm:
        return [f'monitor: {len(names)} name(s) not checked yet (no earlier run); the run reports unknown ones']
    from . import lookup
    con = lookup._db(pm[0])
    bad = []
    try:
        for n in names:
            a = n.rsplit(':', 1)[0] if ':' in n else n
            q = lambda t, x: con.execute(f'SELECT 1 FROM {t} WHERE name = ?', (x,)).fetchone()
            if not (q('net', n) or q('node', n) or q('dev', a) or q('dev', 'M' + a)):
                bad.append(n)
    finally:
        con.close()
    return [f"monitor: not in the netlists of the last run (Name lookup tab): {', '.join(bad)}"] if bad else []


def save_text(root: Path, name: str, text: str) -> dict:
    res = check_text(root, name, text)
    if not res['ok']:
        return res
    p = root / 'configs' / res['file']
    if p.exists():
        res.update(ok=False, error=f'configs/{res["file"]} already exists; choose another name')
        return res
    p.write_text(text if text.endswith('\n') else text + '\n')
    import time as _t
    with open(root / 'cmd.log', 'a') as f:
        f.write(f'# {_t.strftime("%Y-%m-%d %H:%M:%S")} GUI: saved configs/{res["file"]} from pasted YAML '
                f'({len(text.splitlines())} lines)\n')
    res['path'] = f'configs/{res["file"]}'
    return res


def levels_block(levels: dict, tol=None, block: bool = False, internal: bool = False) -> str:
    """the `levels:` section as YAML text (one line per level; block mode: its four levels only; internal: pi too)"""
    from .. import config as C
    out = ['levels:                     # netlist: write it; sim: simulate it and compare with the full DSPF']
    for k in (C.BLOCK_LEVELS + ('pi',) if internal else C.BLOCK_LEVELS if block else C.LEVELS):
        v = levels.get(k) or C.LEVEL_DEFAULTS[k]
        f = ([] if k in C.LOCKED_NETLIST else [f"netlist: {'true' if v.get('netlist') else 'false'}"]) + \
            [f"sim: {'true' if v.get('sim') else 'false'}"] + ([f'tol: {tol}'] if k == 'reduced' and tol else [])
        out.append(f'  {k + ":":9s} {{{", ".join(f)}}}')
    return '\n'.join(out) + '\n'


def save_levels(root: Path, cfg_rel: str, levels: dict) -> dict:
    """write the levels into the config file itself: replace its top-level `levels:` block (or append one). The old
    file goes to trash/ first. Example configs are protected."""
    import re as _re, time as _t, yaml
    from .. import config as C
    from .manage import is_protected, _to_trash
    p = (root / cfg_rel).resolve()
    if is_protected(root, cfg_rel):
        return dict(ok=False, error=f'{cfg_rel} is a protected example; use "Copy into a new config" first')
    text = p.read_text()
    raw = yaml.safe_load(text) or {}
    tol = ((raw.get('levels') or {}).get('reduced') or {}).get('tol') if isinstance(raw.get('levels'), dict) else None
    if tol is None:
        tol = (raw.get('reduce') or {}).get('tol')
    block = levels_block(levels, tol if tol not in (None, [0.3], 0.3) else None,
                         block=raw.get('mode') in ('block', 'internal'), internal=raw.get('mode') == 'internal')
    lines = text.splitlines(keepends=True)
    start = next((i for i, ln in enumerate(lines) if _re.match(r'^levels\s*:', ln)), None)
    if start is None:
        new = text + ('' if text.endswith('\n') else '\n') + '\n' + block
    else:
        end = start + 1
        while end < len(lines) and (lines[end].startswith((' ', '\t')) or not lines[end].strip()):
            end += 1
        new = ''.join(lines[:start]) + block + ''.join(lines[end:])
    tmp = p.with_name(f'.gui_levels_{p.name}.tmp')
    tmp.write_text(new)
    try:
        C.load(str(tmp))
    except Exception as e:
        tmp.unlink()
        return dict(ok=False, error=f'the new levels do not load: {e}')
    import shutil
    keep = p.with_name(p.name + '.before_levels')
    shutil.copy2(p, keep)
    _to_trash(root, [keep], f'{p.stem}_before_levels')
    tmp.replace(p)
    with open(root / 'cmd.log', 'a') as f:
        f.write(f'# {_t.strftime("%Y-%m-%d %H:%M:%S")} GUI: wrote the levels section of {cfg_rel} '
                f'(old file in trash/)\n')
    return dict(ok=True, path=cfg_rel, text=new)


# ------------------------------------------------------------------ P2: stages, history, change files
def _out_dir(root: Path, cfg_rel: str) -> Path:
    from .. import config as C
    cfg, _ = C.load(str(root / cfg_rel))
    return Path(cfg['output_dir'])


def _run_dir(root: Path, cfg_rel: str, event: str = '') -> Path:
    """the folder whose report / stages / history the GUI shows: the run folder; an internal config with several
    events: that event's folder (default its first; each event is a run of its own, <output_dir>/<event>)"""
    from .. import config as C
    cfg, _ = C.load(str(root / cfg_rel))
    out = Path(cfg['output_dir'])
    evs = cfg.get('events') or []
    if cfg.get('mode') == 'internal' and len(evs) > 1:
        from ..internal import _safe
        names = [_safe(e['name']) for e in evs]
        return out / (_safe(event) if event and _safe(event) in names else names[0])
    return out



def _gate_only(csv_path: Path) -> List[str]:
    """top-level nets whose every MOSFET pin is a gate: the inputs of the block (pin_map.csv)"""
    import csv
    kinds: Dict[str, set] = {}
    with open(csv_path, newline='') as f:
        rd = csv.reader(f)
        next(rd, None)
        for r in rd:
            if len(r) >= 3 and '/' not in r[2]:
                kinds.setdefault(r[2], set()).add(r[1])
    return sorted(n for n, k in kinds.items() if k == {'g'})


def _inputs(out: Path, event: str) -> List[str]:
    """input nets of the run (gate-only top-level nets, from the first pin_map.csv); [] before a run wrote one.
    Internal event: + the replayed boundary nets (their DSPF names, e.g. XFV/CLKN)"""
    from . import lookup
    d = out / event if (event and event != 'block' and (out / event).is_dir()) else out
    pm = sorted(d.glob('tol*/pin_map.csv'))
    got = list(lookup._cached(pm[0], _gate_only) or []) if pm else []
    for n in _cut_ports(out).get('boundary', {}).values():
        if n not in got:
            got.append(n)
    return got


def _cut_ports(out: Path) -> dict:
    """internal event: {'boundary': {port: net}, 'probes': {port: net}} of the cut (cut/ports.json), else {}"""
    import json
    try:
        return json.loads((out / 'cut' / 'ports.json').read_text())
    except (OSError, ValueError):
        return {}


_STAGE = _re.compile(r'^stage (\d+): ([^:]+):(.+?)->(\S+)\s+\((\d+) reduced')


def stages(root: Path, cfg_rel: str, event: str = '') -> dict:
    """path stages of an event (default the first): from report/run.json (R / Cg / Cc per stage) or
    `explain --list`. event: an event name (event mode) or an internal event's folder (several internal events)"""
    import json
    out = _run_dir(root, cfg_rel, event)
    rj = out / 'report' / 'run.json'
    if rj.exists():
        evs = json.loads(rj.read_text()).get('events') or [{}]
        ev = next((e for e in evs if event and str(e.get('name', '')) == event), evs[0])
        if ev.get('stages'):
            num = lambda s: float(str(s or '0').split()[0] or 0)
            cp = _cut_ports(out)
            return dict(source='run.json', event=ev.get('name', ''), inputs=_inputs(out, ev.get('name', '')),
                        ports={**cp.get('probes', {}), **cp.get('boundary', {})}, stages=[
                dict(stage=s['stage'], net=s.get('net', ''), driver=s.get('driver', ''), cell=s.get('cell', ''),
                     receivers=s.get('receivers') or [],
                     segment=', '.join(s.get('ids') or []) or s.get('net', ''), n=s.get('n'),
                     R=num(s.get('R')), Rt=num(s.get('Rt')) if s.get('Rt') else None, Cg=num(s.get('Cg')),
                     Cc=num(s.get('Cc'))) for s in ev['stages']],
                schematic=_schematic(root, out, ev.get('name', ''), cfg_rel))
    if not (out / 'summary.csv').exists():
        return dict(source='', stages=[], schematic=None, error='no run yet: run this config first (Run tab)')
    from .jobs import run_now
    rc, lines = run_now(root, ['explain', cfg_rel, '--list', '--no-page'])
    st = []
    for ln in lines:
        m = _STAGE.match(ln.strip())
        if m:
            st.append(dict(stage=int(m.group(1)), net=m.group(2), driver=m.group(3).split('->')[0],
                           segment=f'{m.group(2)}:{m.group(3)}->{m.group(4)}', n=int(m.group(5)), R=None, Cg=None, Cc=None))
    return dict(source='explain --list', stages=st, schematic=_schematic(root, out, '', cfg_rel),
                error='' if st else '\n'.join(lines[-8:]))


def _schematic(root: Path, out: Path, event: str, cfg_rel: str = ''):
    """the reduced gate-level drawing of the run (first tol): {svg, page, toggling, flips} project-relative, or None"""
    flips = {'still': 0, 'hot': '50%'}
    if cfg_rel:
        try:
            from .. import config as C
            flips = C.load(Path(root) / cfg_rel)[0]['emit']['schematic'].get('flips') or flips
        except Exception:
            pass
    evd = [out / event, out] if event else sorted(p for p in out.iterdir() if p.is_dir() and p.name != 'report')
    # block mode: tol*/schematic sits in the run folder itself (no event folder)
    for d in evd:
        for sd in sorted(d.glob('tol*/schematic')):
            if (sd / 'top.svg').exists():
                tg = d / 'waves' / 'toggling.json'           # which nets switch in the run (block / event)
                return dict(svg=rel(root, sd / 'top.svg'), page=rel(root, sd / 'index.html'), tol=sd.parent.name[3:],
                            toggling=rel(root, tg) if tg.exists() else None, flips=flips)
    return None


def history(root: Path, cfg_rel: str) -> List[dict]:
    """explain / what-if calls of this config's run, newest first (report/explain/history.json)"""
    import json
    h = _run_dir(root, cfg_rel) / 'report' / 'explain' / 'history.json'
    if not h.exists():
        return []
    out = []
    for e in json.loads(h.read_text()):
        e = dict(e)
        page = h.parent / e['page'] if e.get('page') else None
        e['file'] = e.get('page', '')                       # the page's file name (key for removing it)
        e['page'] = rel(root, page) if page else ''
        e['images'] = _page_images(root, page) if page else []
        out.append(e)
    return list(reversed(out))


def _page_images(root: Path, page: Path) -> List[str]:
    """the drawings a call page shows (project-relative), most telling first: insert, detail, segment, chain, overview"""
    if not page.exists():
        return []
    imgs = []
    for src in _re.findall(r'<img class="svg" src="([^"]+)"', page.read_text(errors='replace')):
        r = rel(root, (page.parent / src).resolve())
        if r and r not in imgs:
            imgs.append(r)
    order = ('waves_', 'insert_', 'detail_', 'segment_', 'polygon', 'overview')
    rank = lambda p: next((i for i, k in enumerate(order) if k in Path(p).name), len(order))
    return sorted(imgs, key=rank)[:4]


def change_files(root: Path, cfg_rel: str = '') -> List[dict]:
    """what-if change files under configs/whatif/ (the header comment says what each asks); mine = for this design"""
    out = []
    base = root / 'configs' / 'whatif'
    for p in sorted(base.rglob('*.y*ml')) if base.exists() else []:
        text = p.read_text()
        com = [ln.lstrip('# ').rstrip() for ln in text.splitlines() if ln.startswith('#')]
        com = [c for c in com if not c.lower().startswith(('file:', 'names:', 'run:'))]   # the question, not the bookkeeping
        head = [c[len('question:'):].strip() if c.lower().startswith('question:') else c for c in com][:2]
        out.append(dict(path=str(p.relative_to(root)), group=str(p.parent.relative_to(base)), file=p.name,
                        question=' '.join(head), text=text))
    from .manage import protected
    prot = protected(root)
    for f in out:
        f['mine'] = related(f, cfg_rel)
        f['protected'] = f['path'] in prot
    return out


def related(f: dict, cfg_rel: str) -> bool:
    """a change file written for this design: its path or header names the config or its design prefix (wldec6, dff4)"""
    stem = Path(cfg_rel).stem.lower() if cfg_rel else ''
    pre = stem.split('_')[0]
    hay = (f['path'] + ' ' + f['text'][:400]).lower()
    return bool(stem) and (stem in hay or bool(_re.search(r'(^|[^a-z0-9])' + _re.escape(pre) + r'([^a-z0-9]|$)', hay)))


def save_change(root: Path, name: str, text: str) -> dict:
    """pasted change-file YAML -> configs/whatif/gui/<time>_<name>.yaml (never overwrites; logged)"""
    import yaml
    try:
        stem = Path(_fname(name)).stem                   # my_case.yml -> my_case (not my_cas)
    except ValueError as e:
        return dict(ok=False, error=str(e))
    try:                                         # one or several cases (separated by a line ---)
        docs = [x for x in yaml.safe_load_all(text) if x is not None]
    except yaml.YAMLError as e:
        return dict(ok=False, error=f'not valid YAML: {e}')
    if not docs:
        return dict(ok=False, error='empty: paste the change file')
    from ..whatif import MAX_CASES, SPEC_KEYS
    if len(docs) > MAX_CASES:
        return dict(ok=False, error=f'{len(docs)} cases; at most {MAX_CASES} in one file')
    bad = [k for k, x in enumerate(docs, 1) if not isinstance(x, dict)]
    if bad:
        return dict(ok=False, error=(f'case {bad[0]}: ' if len(docs) > 1 else '') + 'the YAML must be a mapping (key: value lines)')
    unk = sorted({str(k) for x in docs for k in x if k not in SPEC_KEYS})
    d = root / 'configs' / 'whatif' / 'gui'
    d.mkdir(parents=True, exist_ok=True)
    import time as _t
    p = d / f'{_t.strftime("%Y%m%d_%H%M%S")}_{stem}.yaml'
    if p.exists():
        return dict(ok=False, error=f'{p.name} exists; wait a second and save again')
    p.write_text(text if text.endswith('\n') else text + '\n')
    with open(root / 'cmd.log', 'a') as f:
        f.write(f'# {_t.strftime("%Y-%m-%d %H:%M:%S")} GUI: saved {p.relative_to(root)} from pasted YAML\n')
    return dict(ok=True, path=str(p.relative_to(root)),
                warnings=[f'unknown keys {", ".join(map(str, unk))}: Check will refuse the file (allowed: {", ".join(SPEC_KEYS)})'] if unk else [])


# ------------------------------------------------------------------ P2: prompt for an offline LLM
def _guide() -> str:
    for d in (Path(__file__).resolve().parents[2] / 'docs', Path.cwd() / 'docs'):
        if (d / 'OFFLINE_LLM_GUIDE.md').exists():
            return (d / 'OFFLINE_LLM_GUIDE.md').read_text()
    return ''


def _section(text: str, start: str, stop: str) -> str:
    i = text.find(start)
    if i < 0:
        return ''
    j = text.find(stop, i + len(start))
    return text[i:j if j > 0 else None].strip()


_ELEM = _re.compile(r'^(\S+) +\((R|C|Cc)\) = ([\d.]+ \S+)')
_LAYER = _re.compile(r'^  (\S+(?: \([^)]*\))?) +([\d.]+ \S+) +([\d.]+)%')
_SHAPE = _re.compile(r'^\s*│ (R_\S+) +(\S+) +([\d.]+ ohm)')
_NODE = _re.compile(r'^\s*┼ node (\S+)')


def name_sheet(root: Path, cfg_rel: str, stage, polygon: bool = True, max_rows: int = 60) -> List[str]:
    """the names an LLM may use for stage K (an int) or a net (a name: an input net), compact: per-layer totals, reduced elements (main layers),
    reduced tree, and (polygon) the shape chain driver -> receiver with the node between shapes"""
    from .jobs import run_now
    sel = ['--stage', str(int(stage))] if isinstance(stage, int) else ['--net', str(stage)]
    what = f'stage {stage}' if isinstance(stage, int) else f'net {stage}'
    rc, lines = run_now(root, ['explain', cfg_rel, *sel, '--no-page'])
    if rc:
        return [f'(explain {" ".join(sel)} failed: {lines[-1] if lines else rc})']
    out, sec, cur, elems, totals, tree = [], None, None, [], {'R': [], 'C': [], 'Cc': []}, []
    for ln in lines:
        m = _re.match(r'^all (R|C|Cc) of (?:stage \d+|net \S+), by layer:', ln)
        if m:
            sec, cur = m.group(1), None
            continue
        m = _ELEM.match(ln)
        if m:
            cur, sec = [m.group(1), m.group(2), m.group(3), []], None
            elems.append(cur)
            continue
        m = _LAYER.match(ln)
        if m:
            if sec and len(totals[sec]) < 6:
                totals[sec].append(f'{m.group(1)} {m.group(3)}%')
            elif cur and len(cur[3]) < 3:
                cur[3].append(f'{m.group(1)} {m.group(3)}%')
            continue
        if '─[' in ln and ']' in ln:
            tree.append(ln.strip())
        if not ln.strip():
            sec = None
    out.append(f'#### {what}, reduced level (names for set:, layers for scale:)')
    for q, label in (('R', 'R'), ('C', 'ground C'), ('Cc', 'coupling C')):
        if totals[q]:
            out.append(f'- all {label} of the stage by layer: ' + ', '.join(totals[q]))
    out += [f'- reduced tree: {x}' for x in tree[:3]]
    rows = [e for e in elems if e[1] != 'Cc'] + [e for e in elems if e[1] == 'Cc']
    for e in rows[:max_rows]:
        out.append(f'- {e[0]} ({e[1]}) {e[2]}: ' + ', '.join(e[3]))
    if len(rows) > max_rows:
        out.append(f'- ... {len(rows) - max_rows} more elements (ask for `explain {" ".join(sel)}` if you need them)')
    if polygon:
        rc, lines = run_now(root, ['explain', cfg_rel, *sel, '--mode', 'polygon', '--no-page'])
        chain, node = [], None
        head = next((ln.strip() for ln in lines if ln.startswith('net ') and 'shapes' in ln), '')
        for ln in lines:
            m = _re.match(r'^(\S+)\s+\(\d+ driver terminal', ln)
            if m:
                node = f'driver {m.group(1)}'
                continue
            m = _NODE.match(ln)
            if m:
                if chain:
                    chain[-1] += f' -> {m.group(1)}'
                node = m.group(1)
                continue
            m = _SHAPE.match(ln)
            if m:
                chain.append(f'- {m.group(1)} {m.group(2)} {m.group(3)}: {node or "driver"}')
        out.append(f'#### {what}, polygon level (shape names for set:, node names for insert between:)')
        if head:
            out.append(f'- {head}')
        out.append('- chain driver -> receiver (shape, layer, R: node before -> node after):')
        out += chain[:max_rows]
        if len(chain) > max_rows:
            out.append(f'- ... {len(chain) - max_rows} more shapes')
    return out


def _mode_of(cfg_text: str) -> str:
    import yaml
    try:
        return str((yaml.safe_load(cfg_text) or {}).get('mode') or 'event')
    except Exception:
        return 'event'


def _is_block(cfg_text: str) -> bool:
    """block or internal event (both run the user's block testbench; no pi level)"""
    return _mode_of(cfg_text) in ('block', 'internal')


def _net_facts(root: Path, cfg_rel: str, picks: List[dict], limit: int = 800) -> List[str]:
    """block / internal config: the DSPF net names of the block run (for trigger / targets), from its pin_map"""
    from .. import config as C
    from . import lookup as LK
    try:
        cfg, _ = C.load(str(root / cfg_rel))
    except Exception:
        return []
    out = LK.block_run_of(cfg)
    nets = LK.net_names(out, LK.dspf_of(cfg)) if out is not None else []
    src = rel(root, Path(cfg['source']['config'])) or cfg['source']['config'] if cfg.get('mode') == 'internal' else cfg_rel
    if not nets:
        return ['', '## DSPF net names', f'The run of {src} has not been made yet: there is no list of its net names. '
                'Ask the user to run it first (or to copy the names from the Name lookup tab); never invent a net name.']
    head = ['', f'## DSPF net names of the circuit ({len(nets)} nets, from the last run of {src}); trigger and targets '
            'are copied from here, exactly as written (case, `/`)']
    if len(nets) > limit:
        want = {str(x.get('net', '')).upper() for x in picks or []}
        keep = [n for n in nets if n.upper() in want] + [n for n in nets if '/' not in n][:limit]
        seen = set()
        keep = [n for n in keep if not (n in seen or seen.add(n))]
        head.append(f'(the {len(keep)} nets between cells shown; {len(nets) - len(keep)} nets inside cells, e.g. '
                    'XFF0/CLKN, are not listed: ask the user for such a name, from the Name lookup tab)')
        nets = keep
    return head + [', '.join(nets[i:i + 20]) for i in range(0, len(nets), 20)]


def prompt(root: Path, cfg_rel: str, kind: str, request: str, picks: List[dict], names: bool = True,
           polygon: bool = True, fix: Optional[dict] = None) -> dict:
    """the prompt text for an offline LLM: rules + the relevant guide part + facts of this project + the request.
    kind: config (a run config) or whatif (a change file). picks: [{stage, net}] clicked in the GUI."""
    g = _guide()
    rules = _section(g, '## Rules for the LLM', '---')
    cfg_text = (root / cfg_rel).read_text() if cfg_rel else ''
    block = _is_block(cfg_text)
    mode = _mode_of(cfg_text)
    if block:                                            # block mode has no pi level
        rules = rules.replace('--mode polygon|pi', '--mode polygon')
    parts = [('You help write YAML input files for pexreduce in BLOCK mode (or an internal event of a block): the '
              'tool reduces the post-layout RC of the whole netlist (internal event: of the path between two nets '
              'inside the block) and runs the user\'s own testbench (its stimulus and .measure lines are the user\'s '
              'choice; never write or change it) on every level.' if block else
              'You help write YAML input files for pexreduce, a tool that reduces post-layout RC of one event path.'),
             ('First check the facts you need (the "Ask the user first" list below): if one is missing, answer only '
              'with your questions. Otherwise answer' if kind == 'config' else 'Answer') +
             ' with ONE YAML file in a ```yaml block. ' + (
                 'Its first lines are comments: `# file: <short_snake_case_name>` (a file name, e.g. stage3_m4_r1p3), '
                 '`# question: ...`, `# names: ...` (where each name came from). ' if kind == 'whatif' else
                 'Start it with a `# question:` comment; `name:` is the run name (letters, digits, _). ') +
             ('Then list your ASSUMPTIONS (only small ones: defaults, file names; never a missing fact from that '
              'list). Do not write anything else.' if kind == 'config' else
              'Then list your ASSUMPTIONS (anything not given below). Do not write anything else.'), '', rules]
    if kind == 'config':
        parts += ['', 'BEFORE the YAML: go through the "Ask the user first" list below. If the request and the example '
                  'config do not give one of those facts, answer ONLY with your numbered questions (no YAML) and stop; '
                  'write the YAML when the user has answered. Never fill a missing fact with a guess.']
        parts += ['', _section(g, '### A0.', '### A1.'),
                  '', _section(g, '### A5.', '### A7.') if block else _section(g, '### A1.', '### A2.')]
        if block:                                        # a block or internal config: the request may be an internal event
            parts += ['', _section(g, '### A7.', '### A6.'),
                      '', '## Which mode to write',
                      'If the request is a path from one net inside the block to one or more others ("from A to B / C / '
                      'D", "delay A -> B", "check the path between ..."), write a `mode: internal` yaml (A7): ' +
                      (f'`source: {{config: {Path(cfg_rel).name}}}` (the example below is that block config; the new '
                       f'file goes in the same folder)' if mode == 'block' else
                       'keep the `source:` of the example below as it is (it is an internal event already)') +
                      ', `trigger.net` = A, `targets: [B, C, D]` (all targets of one trigger in one list). Several '
                      'triggers: one file per trigger, or `events:`. For an internal yaml go through the A7 "Ask the user '
                      'first" list only (the DSPF, CDL and testbench come from the source config: do not ask for them). '
                      'Otherwise (a corner, tolerance or level change of the whole block) write a block config and use '
                      'the A5 list.']
            parts += _net_facts(root, cfg_rel, picks)
        elif mode in ('', 'event'):                       # an event config: also the source of internal events
            import yaml as _y
            try:
                evn = [str(e.get('name')) for e in (_y.safe_load(cfg_text) or {}).get('events') or [] if isinstance(e, dict)]
            except Exception:
                evn = []
            parts += ['', _section(g, '### A7.', '### A6.'),
                      '', '## Which mode to write',
                      'If A is a net INSIDE the circuit ("from A to B / C / D", A not a pin of the circuit), write a '
                      '`mode: internal` yaml (A7) with this event config as its source: '
                      f'`source: {{config: {Path(cfg_rel).name}, event: <one of: {", ".join(evn) or "its events"}>}}` '
                      '(the event whose stimulus makes the edge of A; ask the user if it is not clear), `trigger.net` '
                      '= A, `targets: [B, C, D]`. If A is a pin of the circuit: an event of this config (A1). Otherwise '
                      '(a corner, tolerance or level change) an event config (A1).']
            parts += _net_facts(root, cfg_rel, picks)
        parts += ['', f'## Example run config to start from (configs/{Path(cfg_rel).name}; keep its layout and keys)',
                  '```yaml', cfg_text.rstrip(), '```']
    else:
        a2 = _section(g, '### A2.', '### A4.')
        if block:                                        # the event-mode level list names pi: replace it by A6
            lv = _section(a2, '**Levels**', '**Several cases')
            a2 = a2.replace(lv, '').replace('report the delay change the tool prints', 'report the measure changes the tool prints') \
                .replace('case, delay / slew change per output', 'case, change of every measure')
            a2 += '\n\n' + _section(g, '### A6.', '\n---')
        parts += ['', a2]
        st = stages(root, cfg_rel) if cfg_rel else dict(stages=[])
        if st.get('stages'):
            parts += ['', f'## Stages of this run (`explain --list`, config {cfg_rel}); copy names only from here',
                      '| stage | net | driver | receivers | R max | R total | Cg | Cc |', '|---|---|---|---|---|---|---|---|']
            for s in st['stages']:
                fmt = lambda v, u: '' if v in (None, '') else f'{v:g} {u}'
                parts.append(f"| {s['stage']} | {s['net']} | {s.get('driver', '')} | "
                             f"{' '.join(s.get('receivers') or [])[:80]} | {fmt(s.get('R'), 'ohm')} | {fmt(s.get('Rt'), 'ohm')} | "
                             f"{fmt(s.get('Cg'), 'fF')} | {fmt(s.get('Cc'), 'fF')} |")
        ins = sorted(p for p in (root / 'configs' / 'whatif').rglob('*') if p.suffix.lower() in ('.sp', '.cdl'))
        if block:
            parts += ['', '## Levels (`mode:`)',
                      '`mode: polygon` (one R per layer shape; node names NET:123) or `mode: reduced` (a few R per net; '
                      'nodes NET:drv, NET:t3, NET:<receiver instance>). Block mode has no pi level: never write '
                      '`mode: pi`. `scale` by layer works on both levels.']
        else:
            parts += ['', '## Levels (`mode:`)',
                  '`mode: polygon` (one R per layer shape; node names NET:123), `mode: reduced` (a few R per net; '
                  'nodes NET:drv, NET:t3, NET:<receiver instance>) or `mode: pi` (the simplest: one C1 - R - C2 per '
                  'net). At the pi level the elements are R_<NET>_pi (driver to the path receiver), C_<NET>_drv_pi, '
                  'C_<NET>_rx_pi and Cc_<A>__<B>; the only nodes are <NET>:drv and the path receiver pin '
                  '<NET>:<instance> (or the output port). `scale` by layer works on every level (a pi value changes by '
                  'its layer share).']
        parts += ['', '## Several cases in one file (sweeps, alternatives)',
                  'One change file may hold up to 20 cases, separated by a line `---`. Every case is a COMPLETE change '
                  'file (repeat mode, scope, sim and every change; nothing is inherited from the case above) and starts '
                  'with a `# case: <short label>` comment (the label of its row in the summary table). The `# file:` '
                  'and `# question:` lines go once, at the top. Every case needs `sim: true` to be simulated. Use this '
                  'whenever the request names several values or alternatives; never drop a value. Example, a series R '
                  'swept over 1k and 3k:',
                  '```yaml', '# file: stage3_soft_open_sweep', '# question: soft open at X:247, R = 1k / 3k',
                  '# case: 1k', 'mode: polygon', 'scope: {stage: 3}', 'sim: true', 'insert:',
                  '  - series: {element: R_X_M4_1, end: "X:247"}', '    netlist: |', '      .subckt rsoft a b',
                  '      R1 a b 1k', '      .ends', '---', '# case: 3k', 'mode: polygon', 'scope: {stage: 3}',
                  'sim: true', 'insert:', '  - series: {element: R_X_M4_1, end: "X:247"}', '    netlist: |',
                  '      .subckt rsoft a b', '      R1 a b 3k', '      .ends', '```']
        parts += ['', '## Inserts (a parallel or series R / C network)',
                  'Write the R/C subckt INLINE with `netlist:` (preferred): a YAML `|` block holding SPICE text '
                  '`.subckt NAME a b` ... `.ends`; only R and C lines; the ports are connected in order to the '
                  '`between:` nodes (or, for `series:`, port 1 to the element side). Example, a 200 ohm pi with '
                  '5 fF (2.5 fF at each end) in parallel between two nodes:',
                  '```yaml', 'insert:', '  - between: ["RDEC_CLK1:247", "RDEC_CLK1:344"]', '    netlist: |',
                  '      .subckt pi200 a b', '      R1 a b 200', '      C1 a 0 2.5f', '      C2 b 0 2.5f', '      .ends',
                  '```',
                  'In SERIES instead of parallel: `series: {element: E, end: "NODE"}` cuts element E at its end on '
                  'node NODE (a node name from the name sheet, or end: 1 / 2) and puts the 2-port subckt in between, '
                  'port a on the element side. Or `series: {node: N, move: [E1, ..]}` splits node N: the listed '
                  'elements move to the new side. Example, a 10 kohm soft open where the chain enters R_X_M4_1:',
                  '```yaml', 'insert:', '  - series: {element: R_X_M4_1, end: "X:247"}', '    netlist: |',
                  '      .subckt r10k a b', '      R1 a b 10k', '      .ends', '```',
                  'There is no other inline form (no `pi:`, `rc:`, `R:` keys). Alternatively reuse a file with '
                  '`file:` (paths relative to the change file; a pasted change file is saved in '
                  'configs/whatif/gui/) and override values with `values: {R1: 200}`.' + (' Files in this project:' if ins else '')]
        for f in ins[:8]:
            body = [ln.rstrip() for ln in f.read_text(errors='replace').splitlines() if ln.strip()][:12]
            parts += ['', f'`{Path("..") / f.relative_to(root / "configs" / "whatif")}`:', '```', *body, '```']
        ex = change_files(root)
        isb = lambda f: 'block mode' in f['text'][:400].lower()      # a change file written for a block run
        ex.sort(key=lambda f: (not related(f, cfg_rel), isb(f) != block, f['path'].startswith('configs/whatif/gui/'),
                               f['path']))
        if ex:                                          # one written for this config first (its header names it)
            parts += ['', f'## Example change file ({ex[0]["path"]}); copy its style', '```yaml', ex[0]['text'].rstrip(), '```']
    if picks:
        parts += ['', '## Selected in the GUI (the user clicked these)'] + \
                 [(f"- net {p.get('net', '')} (an input net; scope: {{net: {p.get('net', '')}}})" if p.get('stage') is None
                   else f"- stage {p.get('stage')}: net {p.get('net', '')}") for p in picks]
        if kind == 'whatif' and names and cfg_rel:
            parts += ['', '## Names you may use for the selected stages / nets (from the tool; copy, never invent)']
            for p in picks[:4]:
                parts += name_sheet(root, cfg_rel, p['stage'] if p.get('stage') is not None else str(p.get('net', '')),
                                    polygon=polygon)
            if len(picks) > 4:
                parts.append(f'(names for the first 4 selected stages only)')
    if fix:
        parts += ['', '## Your previous answer (refused by the tool)', '```yaml', str(fix.get('text', '')).rstrip(), '```',
                  '', '## What the tool said', '```', str(fix.get('error', '')).strip()[-3000:], '```',
                  '', 'Fix ONLY what the tool refused; keep everything else as it was. Answer with the whole corrected '
                  'file in one ```yaml block (keep its `# file:` line), then one line per change saying what you fixed.']
    else:
        parts += ['', '## The request', (request or '').strip() or '<describe what you want>']
    if kind == 'whatif':
        parts += ['', 'If you need element, shape or node names that are not listed above, do not guess: say which '
                  '`explain --stage K [--mode polygon]` output you need, and stop.'
                  + ('' if picks or fix else ' (Tip for the user: select stages in the GUI to include their names.)')]
    return dict(text='\n'.join(parts), guide=bool(g))


def _where(root: Path, p) -> str:
    """a folder for the user: project-relative inside the project, else the full path (another folder)"""
    q = Path(p).resolve()
    try:
        return str(q.relative_to(Path(root).resolve()))
    except ValueError:
        return str(q)


def reuse_status(root: Path, cfg_rel: str, external: bool = False, dirs=()) -> dict:
    """Run page, "Search existing results": netlists built before with the same inputs + settings (netcache.py) in
    this run folder or another run of the project, and the simulations found with them (reused when the deck matches
    too: sim/reuse.py decides at run time, by content)"""
    from .. import config as C
    from .. import netcache as NC
    over = dict(reuse_external=True, reuse_from_cli=[d if Path(d).is_absolute() else str((Path(root) / d).resolve())
                                                      for d in dirs if d]) if external else None
    cfg, events = C.load(Path(root) / cfg_rel, over)
    out = Path(cfg['output_dir'])
    if cfg.get('mode') == 'internal':                    # the cut is made at run time: its netlists are not known yet
        from ..internal import _safe as _isafe
        units = [(e['name'], out if len(cfg['events']) == 1 else out / _isafe(e['name']), None) for e in cfg['events']]
        sims = lambda d: dict(dspf=[d / 'dspf' / 'sim'], polygon=[d / 'polygon' / 'sim'], pi=[d / 'pi' / 'sim'],
                              cdl=[d / 'cdl' / 'sim'],
                              reduced=[d / f'tol{float(t):g}' / 'sim' for t in cfg['reduce']['tol']])
    elif cfg.get('mode') == 'block':
        units = [('block', out, NC.key(cfg, 'block'))]
        sims = lambda d: dict(dspf=[d / 'dspf' / 'sim'], polygon=[d / 'polygon' / 'sim'], cdl=[d / 'cdl' / 'sim'],
                              reduced=[d / f'tol{float(t):g}' / 'sim' for t in cfg['reduce']['tol']])
    else:
        units = [(e.name, out / e.name, NC.key(cfg, 'event', next((x for x in cfg.get('events') or []
                                                                  if str(x.get('name')) == e.name), e.name)))
                 for e in events]
        sims = lambda d: dict(dspf=[d / 'full'], pathcut=[d / 'pathcut' / 'sim'], polygon=[d / 'polygon' / 'sim'],
                              pi=[d / 'pi' / 'sim'], cdl=[d / 'cdl' / 'sim'],
                              reduced=[d / f'tol{float(t)}' / 'sim' for t in cfg['reduce']['tol']])

    def done(d: Path) -> bool:
        return (d / 'raw' / 'tran.tran.tran').exists() or bool(list(d.glob('*.mt*'))) if d.is_dir() else False
    rows, lv = [], {}
    if cfg.get('mode') == 'internal':                    # the source simulation: the block run's, as internal.main
        sc = cfg['source']                               # finds it (used when its deck matches), else this run's
        try:
            scfg = C.load(sc['config'])[0]
            bout = Path(scfg['output_dir'])
            if scfg.get('mode') in (None, 'event'):
                bout = bout / str(sc.get('event') or ((scfg.get('events') or [{}])[0].get('name') or ''))
            bsim = bout / 'dspf' / 'sim' if sc.get('level', 'dspf') == 'dspf' else \
                bout / f"tol{float(sc.get('tol') or scfg['reduce']['tol'][0]):g}" / 'sim'
        except Exception:
            bsim = None
        for name, d, _ in units:
            if bsim is not None and done(bsim):
                lv.setdefault('source', []).append('block run ' + _where(root, bout))
            elif done(d / 'source' / 'sim'):
                lv.setdefault('source', []).append('this run')
            mf = d / NC.MANIFEST                         # the cut's netlists of an earlier run (reused if the cut
            if mf.exists():                              # comes out the same)
                rows.append(dict(unit=name, netlists='this run'))
            else:
                rows.append(dict(unit=name, netlists=''))
            for level, dirs in sims(d).items():
                if dirs and all(done(x) for x in dirs):
                    lv.setdefault(level, []).append('this run')
        return dict(enabled=NC.enabled(cfg), units=rows, levels=lv, internal=True)
    for name, d, k in units:
        src = NC.find(cfg, d, k, False) if k is not None else None
        where = '' if src is None else ('this run' if Path(src).resolve() == d.resolve() else _where(root, src))
        if where == 'this run':                          # linked here by an earlier run: say from where
            try:
                rf = json.loads((d / NC.MANIFEST).read_text()).get('reused_from')
                where = _where(root, rf) if rf else where
            except (OSError, ValueError):
                pass
        rows.append(dict(unit=name, netlists=where))
        mine, theirs = sims(d), (sims(Path(src)) if src is not None and Path(src).resolve() != d.resolve() else {})
        for level, dirs in mine.items():
            if dirs and all(done(x) for x in dirs):
                lv.setdefault(level, []).append('this run')
            elif theirs.get(level) and all(done(x) for x in theirs[level]):
                lv.setdefault(level, []).append(_where(root, src))
    return dict(enabled=NC.enabled(cfg), units=rows, levels=lv)
