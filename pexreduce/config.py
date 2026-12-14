# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Run configuration for `pexreduce run` (spec: asap7_wldec/PLAN.md, "Config spec").

load(path, overrides) -> (cfg: dict with every default filled in, events: list[Event]).
Paths in the file are relative to the file's own directory.
Static pins are per-pin logic values; "A[5:0]": "101001" is shorthand (binary, MSB first)
that expands to A5..A0. Each event may override any static pin with `set:`.
"""
from __future__ import annotations
import copy
import re
from pathlib import Path
from typing import Dict, List, Tuple

from .event import Event
from .ir import spice_value

DEFAULTS = {
    'name': 'run',
    'mode': 'event',                # event: one trigger edge, path cut + levels | block: whole netlist, user testbench
    'testbench': None,              # block mode: the user's testbench ({NETLIST} = the netlist of each level)
    'input': {'format': 'xact-dspf', 'cdl': None, 'pdk_profile': None},
    'simulator': {'backend': 'spectre', 'path': None, 'includes': [], 'temp': 25,
                  'tran': {'maxstep': '2p', 'errpreset': 'conservative'}, 'jobs': 4},
    'window': '1n',
    'static': {},
    'events': [],
    'loads': {'file': None, 'map': {}},
    'outputs': 'auto',
    'reduce': {'lossless': True, 'tol': [0.3], 'r_floor': 0,
               'engine': 'auto',            # auto | memory (whole DSPF in memory) | stream (one net at a time, block mode)
               'provenance': 'auto',        # stream engine: false = not stored (blocks.json, state); explain rebuilds it per net
               'jobs': 'auto',              # stream engine: processes for pass 2 (auto: from free cores + memory); same netlists
               'reuse': True,               # netlists built before with the same inputs + settings: used again (netcache.py)
               'coupling': {'explicit_between_toggling': True, 'cross_instance_ground_below': '10a'},
               'loads': 'keep_gates'},
    'discovery': {'toggle': 0.5, 'settle': 0.1, 'settle_window': '200p', 'reuse': True},
    'verify': {'enable': True, 'reference': 'full', 'target': 0.05, 'auto_tol': False, 'fail_exit_code': 1,
               'metrics': [{'type': 'delay', 'from': 'trigger', 'to': 'output', 'at': ['pin', 'far'], 'th': 0.5},
                           {'type': 'slew', 'at': 'pin', 'lo': 0.1, 'hi': 0.9}]},
    'emit': {'readable': True, 'flat': False,
             'pi': True,                           # also write (and verify) the pi level: one C1-R-C2 per net (informational)
             'pathcut': True,                      # also write (and verify) the path cut: full RC of the path, nothing reduced
             'polygon': True,                      # also write (and verify) the polygon-level netlist: one R per layer shape
             'schematic': {'enable': True,         # SVG/HTML drawings (pure Python): reduced netlist per tol
                           'level': 'gate',        # gate | transistor (adds one SVG per cell instance)
                           'prelayout': True,      # also the pre-layout CDL drawing per event
                           'flips': {'still': 0, 'hot': '50%'}},   # GUI colours by 50 % crossings in the run: blue
                                                   # <= still, red >= hot (a count or % of the largest), black between
             'canvas': {'enable': False,           # gate-level drawing from CDL + reduced netlist (needs the CDL)
                        'level': 'gate',           # gate | transistor (adds one transistor-level document per cell)
                        'detail': 'block',         # block: per-net C_near / R / C_far
                        'events': 'all',           # 'all' or a list of event names
                        'tol': 'all',              # 'all' or a list of tolerances
                        'prelayout': False,        # also draw the pre-layout CDL (input.cdl) per event, same style
                        'svg_only': False,         # skip the PNG
                        'max_tries': 4,            # automatic repair attempts
                        'cli': None,               # path to canvas-local.mjs (default: repo copy / PEXREDUCE_CANVAS_CLI)
                        'version': None}},         # pin the canvas release (must match the editor that opens it)
    'preamble': {},                 # pin -> [[time, logic], ...] conditioning steps before the trigger
    'init': {},                     # {mode: nodeset|ic, nets: {...}, bistable: {...}}
    'output_dir': 'runs/{name}',
    'levels': None,                 # see LEVELS / resolve_levels
    'monitor': [],                  # nodes / pins whose waveform is saved and compared on every level (monitor.py)
}

_BUS = re.compile(r'^(\w+)\[(\d+):(\d+)\]$')

# the levels of a run: write the netlist, and simulate it (compared with the full DSPF simulation).
# dspf / cdl are inputs (their netlist is always there); reduced is always written (pi, explain and whatif use it).
LEVELS = ('dspf', 'pathcut', 'polygon', 'reduced', 'pi', 'cdl')
LEVEL_DEFAULTS = {'dspf': {'netlist': True, 'sim': True}, 'pathcut': {'netlist': False, 'sim': False},
                  'polygon': {'netlist': True, 'sim': True}, 'reduced': {'netlist': True, 'sim': True},
                  'pi': {'netlist': True, 'sim': True}, 'cdl': {'netlist': True, 'sim': False}}
LOCKED_NETLIST = ('dspf', 'reduced', 'cdl')


def resolve_levels(raw: dict, cfg: dict, over: dict = None) -> dict:
    """levels from the YAML `levels:` section (older configs: emit.pathcut / polygon / pi and verify.enable), then the
    command line / GUI override `over` ({level: {netlist, sim}}). Simulating a level writes its netlist."""
    lv = {k: dict(v) for k, v in LEVEL_DEFAULTS.items()}
    raw_lv = (raw or {}).get('levels')
    if raw_lv is None:                                   # older config: the emit / verify switches
        em = (raw or {}).get('emit') or {}
        for k in ('pathcut', 'polygon', 'pi'):
            if k in em:
                lv[k] = {'netlist': bool(em[k]), 'sim': bool(em[k])}
        if 'pathcut' not in em:                          # the path cut used to be on by default
            lv['pathcut'] = {'netlist': True, 'sim': True}
        if ((raw or {}).get('verify') or {}).get('enable') is False:
            for k in lv:
                lv[k]['sim'] = False
    if raw_lv is not None:                               # both forms in one file: say which one counts
        old = [f'emit.{k}' for k in ('pathcut', 'polygon', 'pi') if k in ((raw or {}).get('emit') or {})]
        if 'enable' in ((raw or {}).get('verify') or {}):
            old.append('verify.enable')
        if old:
            cfg.setdefault('config_warnings', []).append(
                f"{', '.join(old)} ignored: the levels: section decides what is written and simulated")
    for src in (raw_lv or {}, over or {}):
        if not isinstance(src, dict):
            raise ValueError('levels: a mapping {dspf: {sim: true}, polygon: {netlist: true, sim: true}, ...}')
        for k, v in src.items():
            if k not in LEVELS:
                raise ValueError(f'levels: unknown level {k!r}; allowed: {", ".join(LEVELS)}')
            v = v if isinstance(v, dict) else {'sim': bool(v)}
            bad = set(v) - {'netlist', 'sim', 'tol'}
            if bad:
                raise ValueError(f'levels.{k}: unknown key(s) {", ".join(sorted(bad))}; allowed: netlist, sim'
                                 + (', tol' if k == 'reduced' else ''))
            if 'tol' in v:
                if k != 'reduced':
                    raise ValueError(f'levels.{k}: tol belongs to levels.reduced')
                cfg['reduce']['tol'] = v['tol'] if isinstance(v['tol'], list) else [v['tol']]
            for f in ('netlist', 'sim'):
                if f in v:
                    lv[k][f] = bool(v[f])
    for k in LOCKED_NETLIST:
        lv[k]['netlist'] = True
    if not lv['dspf']['sim']:                            # every comparison needs the full DSPF simulation
        for k in lv:
            lv[k]['sim'] = False
    for k in lv:
        if lv[k]['sim']:
            lv[k]['netlist'] = True
    if lv['cdl']['sim'] and not cfg['input'].get('cdl') and raw.get('mode') != 'internal':   # internal: the source's
        raise ValueError('levels.cdl.sim: the config has no input.cdl')
    return lv


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def expand_pins(d: Dict) -> Dict[str, int]:
    """{'CEN': 0, 'A[5:0]': '101001'} -> {'CEN': 0, 'A5': 1, ..., 'A0': 1}"""
    out: Dict[str, int] = {}
    for k, v in (d or {}).items():
        m = _BUS.match(str(k))
        if m:
            name, hi, lo = m.group(1), int(m.group(2)), int(m.group(3))
            bits = str(v).replace('_', '')
            if bits.startswith(('0b', '0B')):
                bits = bits[2:]
            idx = list(range(hi, lo - 1, -1)) if hi >= lo else list(range(hi, lo + 1))
            if len(bits) != len(idx) or set(bits) - {'0', '1'}:
                raise ValueError(f'{k}: expected {len(idx)} binary digits, got {v!r}')
            for i, b in zip(idx, bits):
                out[f'{name}{i}'] = int(b)
        else:
            if int(v) not in (0, 1):
                raise ValueError(f'static pin {k}: value must be 0 or 1, got {v!r}')
            out[str(k)] = int(v)
    return out


STREAM_AUTO_BYTES = 200 * 1024 * 1024   # engine / provenance auto: a block-mode DSPF from this size on is "large"


def _flips(f) -> dict:
    """emit.schematic.flips: {still: N, hot: N or 'P%'} -> checked; the GUI colours the schematic by how often each
    net crosses 50 % in the run: blue <= still, red >= hot, black between (a GUI setting: no netlist depends on it)"""
    d = {'still': 0, 'hot': '50%'}
    if f is None:
        return d
    if not isinstance(f, dict) or set(f) - {'still', 'hot'}:
        raise ValueError(f"emit.schematic.flips: {{still: N, hot: N or 'P%'}}, got {f!r}")
    d.update(f)
    try:
        d['still'] = int(d['still'])
    except (TypeError, ValueError):
        raise ValueError(f"emit.schematic.flips.still: a whole number of flips, got {d['still']!r}")
    h = str(d['hot']).strip()
    ok = (h.endswith('%') and h[:-1].replace('.', '', 1).isdigit() and 0 < float(h[:-1]) <= 100) or h.isdigit()
    if not ok or d['still'] < 0:
        raise ValueError(f"emit.schematic.flips: still >= 0, hot a count (e.g. 3) or a share of the largest count "
                         f"(e.g. '50%'), got {f!r}")
    d['hot'] = h if h.endswith('%') else int(h)
    return d


def resolve_engine(cfg: dict) -> Tuple[str, bool]:
    """reduce.engine / reduce.provenance 'auto' -> a value. By the DSPF's size only (never by the machine): the
    engine names the polygon caps, provenance fills blocks.json, so the same input must give the same files on every
    machine. A large DSPF (>= STREAM_AUTO_BYTES), block or event mode: stream (block mode: provenance not stored);
    else memory, stored. The machine sizes reduce.jobs only (stream._jobs)."""
    r = cfg['reduce']
    eng, prov = r.get('engine', 'auto'), r.get('provenance', 'auto')
    try:
        size = Path(cfg['input']['netlist']).stat().st_size
    except (OSError, TypeError, KeyError):
        size = 0
    large = size >= STREAM_AUTO_BYTES
    if eng == 'auto':
        eng = 'stream' if (large and r.get('lossless', True)) else 'memory'
    if prov == 'auto':                                   # not stored: block mode only (event mode always stores it)
        prov = not (eng == 'stream' and large and cfg.get('mode') == 'block')
    return eng, bool(prov)



# ---------------------------------------------------------------- the keys of each mode
# a run yaml holds the common keys plus its mode's; a key of the other mode, or an unknown one, is ignored with a
# warning (so an older yaml still runs), and config.resolved.yaml lists only the mode's keys (prune()).
_COMMON = ('name', 'mode', 'input', 'simulator', 'reduce', 'emit', 'levels', 'output_dir', 'init', 'verify',
           'supplies', 'monitor', 'reuse_from')
MODE_KEYS = {
    'event': _COMMON + ('trigger', 'window', 'static', 'events', 'preamble', 'outputs', 'loads', 'discovery'),
    'block': _COMMON + ('testbench', 'discovery'),
    'internal': _COMMON + ('source', 'trigger', 'targets', 'window', 'boundary_stages', 'aggressors', 'events', 'discovery'),
}
_RED = ('lossless', 'tol', 'r_floor', 'engine', 'provenance', 'jobs', 'coupling', 'max_net_nodes', 'max_leaves', 'reuse')
MODE_SUBKEYS = {
    'event': {'verify': ('enable', 'reference', 'target', 'auto_tol', 'fail_exit_code', 'metrics'),
              'discovery': ('toggle', 'settle', 'settle_window', 'reuse'),
              'reduce': _RED + ('loads',)},
    'block': {'verify': ('target', 'abs', 'fail_exit_code'),
              'discovery': ('reuse',),
              'reduce': _RED},
    'internal': {'verify': ('target', 'abs', 'fail_exit_code'),
                 'discovery': ('toggle', 'reuse'),
                 'reduce': _RED},
}
_WHY = {('block', 'verify.measures'): 'block mode compares every .measure of the testbench; to drop one, remove it '
                                      'from the testbench',
        ('block', 'verify.metrics'): 'block mode measures with the .measure lines of the testbench',
        ('event', 'testbench'): 'event mode writes its own testbench from trigger: / events:',
        ('event', 'verify.abs'): 'event mode compares delay / slew metrics relative to the full DSPF'}


def check_keys(raw: dict, mode: str) -> List[str]:
    """warnings for the keys of a raw yaml that this mode does not read"""
    import difflib
    out = []
    other = 'block' if mode == 'event' else 'event'

    def say(key, known, other_known):
        if (mode, key) in _WHY:
            out.append(f'{key} ignored: {_WHY[(mode, key)]}')
        elif key.split('.')[-1] in other_known:
            out.append(f'{key} ignored: a mode: {other} key (this file is mode: {mode})')
        else:
            near = difflib.get_close_matches(key.split('.')[-1], known, 1)
            out.append(f'{key} ignored: unknown key' + (f' (did you mean {near[0]}?)' if near else ''))
    for k in raw or {}:
        if k not in MODE_KEYS[mode]:
            say(str(k), MODE_KEYS[mode], MODE_KEYS[other])
        elif k in MODE_SUBKEYS[mode] and isinstance(raw[k], dict):
            for k2 in raw[k]:
                if k2 not in MODE_SUBKEYS[mode][k]:
                    say(f'{k}.{k2}', MODE_SUBKEYS[mode][k], MODE_SUBKEYS[other].get(k, ()))
    return out


def prune(cfg: dict) -> dict:
    """the resolved config with only the keys its mode reads (what config.resolved.yaml shows)"""
    import copy
    mode = cfg.get('mode', 'event')
    out = {k: copy.deepcopy(v) for k, v in cfg.items() if k in MODE_KEYS[mode]}
    if cfg.get('monitor_instance'):
        out['monitor'] = dict(instance=cfg['monitor_instance'], nodes=list(cfg.get('monitor') or []))
    for k, sub in MODE_SUBKEYS[mode].items():
        if isinstance(out.get(k), dict):
            out[k] = {k2: v for k2, v in out[k].items() if k2 in sub}
    if mode == 'block':
        if isinstance(out.get('levels'), dict):
            drop = ('pathcut',) if cfg.get('internal') else ('pathcut', 'pi')   # an internal cut has a pi level
            out['levels'] = {k: v for k, v in out['levels'].items() if k not in drop}
        em = out.get('emit')
        if isinstance(em, dict):
            out['emit'] = {k: v for k, v in em.items() if k in ('schematic', 'waves')}
    return out


def load(path, overrides: Dict = None) -> Tuple[dict, List[Event]]:
    import yaml
    path = Path(path).resolve()
    base = path.parent
    raw = yaml.safe_load(path.read_text()) or {}
    overrides = dict(overrides or {})
    lv_over = overrides.pop('levels', None)
    cfg = _merge(DEFAULTS, raw)
    cfg['_raw'] = raw                                    # as written (event netlist reuse: exact yaml)
    cfg = _merge(cfg, overrides)
    rel = lambda p: None if p is None else str((base / p).resolve()) if not Path(p).is_absolute() else p
    inp = cfg['input']
    for k in ('netlist', 'cdl', 'pdk_profile'):
        inp[k] = rel(inp.get(k))
    cfg['simulator']['includes'] = [rel(p) for p in cfg['simulator']['includes']]
    sp = cfg['simulator'].get('path')                    # a relative path (with a folder) is relative to this file
    if sp and ('/' in str(sp)) and not Path(str(sp)).is_absolute():  # no resolve(): the spectre link must keep its name
        import os
        cfg['simulator']['path'] = os.path.normpath(os.path.join(str(base), str(sp)))
    cfg['loads']['file'] = rel(cfg['loads'].get('file'))
    # other folders to search for netlists / simulations to reuse (reuse_from, simulator.reuse_from): searched only
    # when the run asks for it (--reuse-from / the GUI checkbox "also search other folders"; reuse_external)
    rf = cfg.get('reuse_from') or []
    rf = (rf if isinstance(rf, list) else [rf]) + list((cfg['simulator'].get('reuse_from') or []) if isinstance(
        cfg['simulator'].get('reuse_from'), list) else ([cfg['simulator']['reuse_from']] if cfg['simulator'].get('reuse_from') else []))
    cfg['reuse_from'] = [rel(str(x)) for x in rf] + [str(Path(x).resolve()) for x in overrides.get('reuse_from_cli') or []]
    cfg['reuse_external'] = bool(overrides.get('reuse_external') or overrides.get('reuse_from_cli'))
    cfg['output_dir'] = rel(cfg['output_dir'].format(name=cfg['name']))
    if not isinstance(cfg['reduce']['tol'], list):
        cfg['reduce']['tol'] = [cfg['reduce']['tol']]
    cfg['levels'] = resolve_levels(raw, cfg, lv_over)
    mode = cfg.get('mode', 'event')
    if mode not in ('event', 'block', 'internal'):
        raise ValueError(f"mode must be event, block or internal, got {mode!r}")
    from . import monitor as MON
    cfg['monitor_instance'], cfg['monitor'] = MON.parse(cfg.get('monitor'))
    cfg['monitor_given'] = 'monitor' in raw              # block mode, not given: the .measure nodes (monitor.py)
    kw = check_keys(raw, mode)
    if kw:
        cfg.setdefault('config_warnings', []).extend(kw)
    eng = cfg['reduce'].get('engine', 'auto')
    if eng not in ('auto', 'memory', 'stream'):
        raise ValueError(f"reduce.engine must be auto, memory or stream, got {eng!r}")
    pv = cfg['reduce'].get('provenance', 'auto')
    if pv not in ('auto', True, False):                  # a quoted "false" is a string (and would count as true)
        raise ValueError(f"reduce.provenance must be auto, true or false (no quotes), got {pv!r}")
    cfg['reduce']['engine'], cfg['reduce']['provenance'] = eng, prov = resolve_engine(cfg)
    sch = cfg['emit'].get('schematic')
    if isinstance(sch, dict):
        sch['flips'] = _flips(sch.get('flips'))
    wv = cfg['emit'].get('waves')                          # block / internal: the waterfall from the full-DSPF run
    if wv is not None:
        try:
            ok = isinstance(wv, dict) and set(wv) <= {'max_gb'} and float(wv.get('max_gb', 1)) >= 0
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise ValueError(f'emit.waves: {{max_gb: N}} (largest waveform file read for the charts, GB; 0 = off), '
                             f'got {wv!r}')
    eng = cfg['reduce']['engine']
    if eng == 'stream' and not cfg['reduce']['lossless']:
        raise ValueError('reduce.engine: stream needs reduce.lossless: true')
    if not prov and eng != 'stream':
        raise ValueError('reduce.provenance: false needs reduce.engine: stream (explain rebuilds it per net from the DSPF)')
    j = cfg['reduce'].get('jobs', 'auto')
    if j != 'auto' and (isinstance(j, bool) or not isinstance(j, int) or j < 1):
        raise ValueError(f"reduce.jobs: {j!r}: 'auto' or a whole number >= 1")
    if cfg.get('mode', 'event') == 'block':
        return _block(cfg, raw, rel), []
    if cfg.get('mode') == 'internal':
        return _internal(cfg, raw, rel, lv_over), []
    if cfg.get('mode', 'event') != 'event':
        raise ValueError(f"mode must be event or block, got {cfg.get('mode')!r}")
    cfg['static'] = expand_pins(cfg['static'])
    if not cfg['events']:
        cfg['events'] = [{'name': 'event', 'set': {}}]
    tr = cfg['trigger']
    if not isinstance(tr, dict) or not tr.get('pin'):
        raise ValueError('trigger: needs pin, e.g. {pin: CLK, edge: rise, t: 1n, tr: 20p}')
    if tr.get('edge', 'rise') not in ('rise', 'fall'):
        raise ValueError(f"trigger.edge must be rise or fall, got {tr.get('edge')!r}")
    for i, m in enumerate((cfg.get('verify') or {}).get('metrics') or []):
        if not isinstance(m, dict) or m.get('type') not in ('delay', 'slew'):
            raise ValueError(f'verify.metrics[{i}].type must be delay or slew, got {m!r}')
        ats = m.get('at', 'pin')
        for a in (ats if isinstance(ats, list) else [ats]):
            if a not in ('pin', 'far'):
                raise ValueError(f'verify.metrics[{i}].at must be pin, far or [pin, far], got {a!r}')
    im = (cfg.get('init') or {}).get('mode', 'nodeset') if isinstance(cfg.get('init'), dict) else 'nodeset'
    if im not in ('nodeset', 'ic'):
        raise ValueError(f'init.mode must be nodeset or ic, got {im!r}')
    sim = cfg['simulator']
    dis = cfg['discovery']
    events = []
    for e in cfg['events']:
        e['set'] = expand_pins(e.get('set', {}))
        static = dict(cfg['static'], **e['set'])
        pre = _preamble(dict(cfg['preamble'], **(e.get('preamble') or {})))
        trig = tr['pin'].upper()
        rising = tr.get('edge', 'rise') == 'rise'
        for pin, steps in pre.items():
            last = steps[-1][1]
            if pin.upper() == trig:
                if last != (0 if rising else 1):
                    raise ValueError(f'preamble of trigger pin {pin} must end at {0 if rising else 1} before the trigger')
                if steps[-1][0] >= spice_value(str(tr.get('t', '1n'))):
                    raise ValueError(f'preamble of trigger pin {pin} must end before the trigger time')
                continue
            t_trig = spice_value(str(tr.get('t', '1n')))
            t_ok = t_trig - spice_value(str(dis['settle_window']))
            late = [s for s, _ in steps[1:] if s > t_ok + 1e-15]
            if late:                                     # one moving input per event: preconditions finish early
                raise ValueError(
                    f"event {e['name']}: preamble pin {pin} steps at {late[0] * 1e9:.3f} ns; the trigger {tr['pin']} "
                    f"is at {t_trig * 1e9:.3f} ns. Inputs other than the trigger must be preconditioned: every step "
                    f"at or before t_trig - discovery.settle_window = {t_ok * 1e9:.3f} ns. A pin that moves together "
                    f"with or after the trigger is not supported (see docs/EVENT_AND_COUPLING.md).")
            key = next((k for k in static if k.upper() == pin.upper()), None)
            if key is None:
                static[pin] = last                       # conditioning pin settles to its last level
            elif static[key] != last:
                raise ValueError(f'pin {pin}: static value {static[key]} differs from the last preamble level {last}')
        init = _merge(cfg['init'], e.get('init') or {})
        events.append(Event(
            subckt=inp['top'], supplies={k: float(v) for k, v in cfg['supplies'].items()},
            trigger_pin=tr['pin'], rising=tr.get('edge', 'rise') == 'rise',
            t_trig=spice_value(str(tr.get('t', '1n'))), tr=spice_value(str(tr.get('tr', '20p'))),
            static={k: float(v) for k, v in static.items()}, includes=list(sim['includes']),
            temp=float(sim['temp']), loads_file=cfg['loads']['file'], loads_map=dict(cfg['loads']['map']),
            outputs=None if cfg['outputs'] == 'auto' else list(cfg['outputs']),
            window=spice_value(str(cfg['window'])), th_toggle=float(dis['toggle']), th_settle=float(dis['settle']),
            name=str(e['name']), maxstep=str(sim['tran']['maxstep']), errpreset=str(sim['tran']['errpreset']),
            settle_window=spice_value(str(dis['settle_window'])), preamble=pre, init=init))
    return cfg, events


BLOCK_LEVELS = ('dspf', 'polygon', 'reduced', 'cdl')


def _block(cfg: dict, raw: dict, rel) -> dict:
    """block mode: no event; every level is the whole netlist; the user's testbench is run on each level and its
    .measure results are compared with the full DSPF."""
    tb = cfg.get('testbench')
    if not tb:
        raise ValueError('mode: block needs testbench: (your testbench file; {NETLIST} marks the netlist include)')
    cfg['testbench'] = rel(tb)
    for k in ('pathcut', 'pi'):                          # path levels do not exist without an event
        if raw.get('levels') and k in (raw.get('levels') or {}):
            raise ValueError(f'levels.{k}: not available in block mode (no event, no path); use {", ".join(BLOCK_LEVELS)}')
        cfg['levels'][k] = {'netlist': False, 'sim': False}
    red = raw.get('reduce') or {}
    if 'placement' not in (red.get('coupling') or {}):  # block mode: nobody knows which nets switch together
        cfg['reduce']['coupling']['placement'] = 'auto'
    sup = raw.get('supplies')
    cfg['supplies'] = list(sup) if isinstance(sup, (list, dict)) else ([] if sup is None else [sup])
    v = cfg['verify']
    ab = v.get('abs') or {}
    if not isinstance(ab, dict):
        raise ValueError('verify.abs: a mapping {measure name: absolute tolerance}, e.g. {vglitch: 5m}')
    v['abs'] = {str(k).lower(): spice_value(str(x)) for k, x in ab.items()}
    v['measures'] = 'all'                                # every .measure of the testbench (verify.measures: gone)
    ini = cfg.get('init') or {}
    if ini:
        if not isinstance(ini, dict):
            raise ValueError('init: {instance: XDUT, mode: nodeset|ic, nets: {net: volts}}')
        if ini.get('mode', 'nodeset') not in ('nodeset', 'ic'):
            raise ValueError(f"init.mode must be nodeset or ic, got {ini.get('mode')!r}")
        if ini.get('nets') and not ini.get('instance'):
            raise ValueError('init.instance: the instance name of the block in your testbench, e.g. XDUT')
        ini['nets'] = {str(k): spice_value(str(x)) for k, x in (ini.get('nets') or {}).items()}
    sim = cfg['simulator']
    a = sim.get('args') or []
    sim['args'] = [str(x) for x in (a if isinstance(a, list) else str(a).split())]
    return cfg


def _aggressors(ag) -> dict:
    """internal event: aggressors: {replay: true|false, min_cc: 0.01f} (or true / false); off by default"""
    ag = ag or {}
    if isinstance(ag, bool):
        ag = {'replay': ag}
    if not isinstance(ag, dict):
        raise ValueError('aggressors: {replay: true, min_cc: 0.01f} (off by default)')
    return dict(replay=bool(ag.get('replay', False)), min_cc=spice_value(str(ag.get('min_cc', '0'))))


def _internal(cfg: dict, raw: dict, rel, lv_over=None) -> dict:
    """internal event (internal.py): trigger + targets on nets inside a block, the event found in the simulation of a
    mode: block config (source.config). events: [{name, trigger, targets, window}] runs several, one folder each."""
    src = raw.get('source')
    if isinstance(src, str):
        src = {'config': src}
    if not isinstance(src, dict) or not src.get('config'):
        raise ValueError('mode: internal needs source: {config: <a block or event yaml>, level: dspf | reduced}')
    src = dict(src)
    src['config'] = rel(str(src['config']))
    if not Path(src['config']).is_file():
        raise ValueError(f"source.config: {src['config']} not found")
    if src.get('event') is not None:                     # an event config as the source: which event (default first)
        src['event'] = str(src['event'])
    fr = str(src.get('full_reference', 'auto')).lower()
    if fr not in ('auto', 'true', 'false', 'yes', 'no', 'on', 'off'):
        raise ValueError(f"source.full_reference must be auto, true or false, got {src.get('full_reference')!r}")
    src['full_reference'] = {'yes': 'true', 'on': 'true', 'no': 'false', 'off': 'false'}.get(fr, fr)
    src['level'] = str(src.get('level', 'dspf'))
    if src['level'] not in ('dspf', 'reduced'):
        raise ValueError(f"source.level must be dspf or reduced, got {src['level']!r}")
    cfg['source'] = src
    evs = cfg.get('events') or raw.get('events') or [     # cfg: --events has picked some (overrides)
        dict(name=cfg['name'], trigger=raw.get('trigger'), targets=raw.get('targets'), window=raw.get('window', cfg['window']))]
    out = []
    for e in evs:
        tr, tg = e.get('trigger') or raw.get('trigger'), e.get('targets') or raw.get('targets')
        if not isinstance(tr, dict) or not tr.get('net'):
            raise ValueError('trigger: needs net (a net inside the block), e.g. {net: CD, edge: rise, nth: 1}')
        if tr.get('edge', 'rise') not in ('rise', 'fall'):
            raise ValueError(f"trigger.edge must be rise or fall, got {tr.get('edge')!r}")
        if int(tr.get('nth', 1)) < 1:
            raise ValueError('trigger.nth: 1 = the first edge')
        w = tr.get('window')
        if w is not None and (not isinstance(w, list) or len(w) != 2):
            raise ValueError('trigger.window: [from, to], e.g. [1n, 2n]')
        tg = [tg] if isinstance(tg, str) else list(tg or [])
        if not tg:
            raise ValueError('targets: the nets inside the block whose response is checked, e.g. [N0P]')
        d = dict(name=str(e.get('name', cfg['name'])), trigger=dict(tr), targets=[str(x) for x in tg],
                 window=str(e.get('window', raw.get('window', cfg['window']))))
        for k in ('boundary_stages', 'monitor', 'aggressors'):   # per-event overrides
            if k in e:
                d[k] = e[k]
        out.append(d)
    cfg['events'] = out
    cfg['trigger'], cfg['targets'], cfg['window'] = out[0]['trigger'], out[0]['targets'], out[0]['window']
    b = raw.get('boundary_stages', 0)
    if isinstance(b, bool) or not isinstance(b, int) or b < 0:
        raise ValueError('boundary_stages: 0 (the trigger net is driven by the replay) or 1, 2, ... driver stages')
    cfg['boundary_stages'] = b
    cfg['aggressors'] = _aggressors(raw.get('aggressors'))
    from . import monitor as MON
    for e in cfg['events']:
        if 'aggressors' in e:
            e['aggressors'] = _aggressors(e['aggressors'])
        if 'boundary_stages' in e:
            bs = e['boundary_stages']
            if isinstance(bs, bool) or not isinstance(bs, int) or bs < 0:
                raise ValueError(f"events: {e.get('name')}: boundary_stages: 0, 1, 2, ... driver stages, got {bs!r}")
        if 'monitor' in e:                               # as the top-level monitor: a name, a list or {nodes: [...]}
            e['monitor'] = MON.parse(e['monitor'])[1]    # (the cut's instance is the tool's own XDUT)
    cfg['levels']['pathcut'] = {'netlist': False, 'sim': False}   # the cut is the path: no path cut of it
    raw_lv = raw.get('levels') or {}
    norm = lambda v: v if isinstance(v, dict) else ({'sim': bool(v)} if v is not None else {})   # pi: true too
    raw_pi, ov_pi = norm(raw_lv.get('pi')), norm((lv_over or {}).get('pi'))
    pi_sim = bool(ov_pi['sim']) if 'sim' in ov_pi else bool(raw_pi.get('sim'))
    pi_net = bool(ov_pi['netlist']) if 'netlist' in ov_pi else bool(raw_pi.get('netlist') or raw_pi.get('sim'))
    cfg['levels']['pi'] = {'netlist': pi_net or pi_sim, 'sim': pi_sim}   # only when the yaml / command line asks
    ov_sim = [v['sim'] for v in (lv_over or {}).values() if 'sim' in (v or {})]       # --sim given (none: all off)
    nosim = (not any(ov_sim)) if ov_sim else norm(raw_lv.get('dspf')).get('sim') is False   # the command line wins
    cfg['levels']['dspf'] = {'netlist': True, 'sim': not nosim}    # the cut DSPF: the reference of every level
    if nosim:
        for k in cfg['levels']:
            cfg['levels'][k]['sim'] = False
    if 'cdl' not in (raw.get('levels') or {}) and 'cdl' not in (lv_over or {}):   # cdl: only when selected
        cfg['levels']['cdl'] = {'netlist': False, 'sim': False}
    if cfg['levels']['cdl']['sim']:
        import yaml
        try:
            has = yaml.safe_load(Path(src['config']).read_text()).get('input', {}).get('cdl')
        except Exception:
            has = None
        if not has:
            raise ValueError('levels.cdl.sim: the source config has no input.cdl')
    v = cfg['verify']
    ab = v.get('abs') or {}
    v['abs'] = {str(k).lower(): spice_value(str(x)) for k, x in ab.items()} if isinstance(ab, dict) else {}
    v['measures'] = 'all'
    return cfg


def _preamble(d) -> Dict[str, list]:
    """{pin: [[t, logic], ...]} -> {pin: [(t_seconds, logic), ...]} sorted; first step must be at t=0."""
    out = {}
    for pin, steps in (d or {}).items():
        st = sorted((spice_value(str(t)), int(v)) for t, v in steps)
        if not st or st[0][0] != 0.0:
            raise ValueError(f'preamble {pin}: first step must be at time 0')
        if any(v not in (0, 1) for _, v in st):
            raise ValueError(f'preamble {pin}: levels must be 0 or 1')
        out[str(pin)] = st
    return out
