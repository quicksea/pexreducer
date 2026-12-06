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
               'engine': 'memory',          # the whole DSPF in memory (the only engine in this release)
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
                           'prelayout': True},     # also the pre-layout CDL drawing per event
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
    if lv['cdl']['sim'] and not cfg['input'].get('cdl'):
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


def load(path, overrides: Dict = None) -> Tuple[dict, List[Event]]:
    import yaml
    path = Path(path).resolve()
    base = path.parent
    raw = yaml.safe_load(path.read_text()) or {}
    overrides = dict(overrides or {})
    lv_over = overrides.pop('levels', None)
    cfg = _merge(DEFAULTS, raw)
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
    cfg['output_dir'] = rel(cfg['output_dir'].format(name=cfg['name']))
    if not isinstance(cfg['reduce']['tol'], list):
        cfg['reduce']['tol'] = [cfg['reduce']['tol']]
    cfg['levels'] = resolve_levels(raw, cfg, lv_over)
    eng = cfg['reduce'].get('engine', 'memory')
    if eng != 'memory':
        raise ValueError(f"reduce.engine: only memory in this release, got {eng!r}")
    if eng != 'memory' and cfg.get('mode', 'event') != 'block':
        raise ValueError(f'reduce.engine: {eng} is for mode: block (event mode cuts one path out of the netlist)')
    if eng == 'stream' and not cfg['reduce']['lossless']:
        raise ValueError('reduce.engine: stream needs reduce.lossless: true')
    if cfg.get('mode', 'event') == 'block':
        return _block(cfg, raw, rel), []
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
    ms = v.get('measures', 'all')
    if ms != 'all' and not isinstance(ms, list):
        raise ValueError("verify.measures: 'all' or a list of .measure names")
    v['measures'] = ms if ms == 'all' else [str(m).lower() for m in ms]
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
