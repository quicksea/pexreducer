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
    'input': {'format': 'xact-dspf', 'cdl': None, 'pdk_profile': None},
    'simulator': {'backend': 'spectre', 'includes': [], 'temp': 25,
                  'tran': {'maxstep': '2p', 'errpreset': 'conservative'}, 'jobs': 4},
    'window': '1n',
    'static': {},
    'events': [],
    'loads': {'file': None, 'map': {}},
    'outputs': 'auto',
    'reduce': {'lossless': True, 'tol': [0.3], 'r_floor': 0,
               'coupling': {'explicit_between_toggling': True, 'cross_instance_ground_below': '10a'},
               'loads': 'keep_gates'},
    'discovery': {'toggle': 0.5, 'settle': 0.1, 'settle_window': '200p', 'reuse': True},
    'verify': {'enable': True, 'reference': 'full', 'target': 0.05, 'auto_tol': False, 'fail_exit_code': 1,
               'metrics': [{'type': 'delay', 'from': 'trigger', 'to': 'output', 'at': ['pin', 'far'], 'th': 0.5},
                           {'type': 'slew', 'at': 'pin', 'lo': 0.1, 'hi': 0.9}]},
    'emit': {'readable': True, 'flat': False,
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
}

_BUS = re.compile(r'^(\w+)\[(\d+):(\d+)\]$')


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
    cfg = _merge(DEFAULTS, yaml.safe_load(path.read_text()))
    cfg = _merge(cfg, overrides or {})
    rel = lambda p: None if p is None else str((base / p).resolve()) if not Path(p).is_absolute() else p
    inp = cfg['input']
    for k in ('netlist', 'cdl', 'pdk_profile'):
        inp[k] = rel(inp.get(k))
    cfg['simulator']['includes'] = [rel(p) for p in cfg['simulator']['includes']]
    cfg['loads']['file'] = rel(cfg['loads'].get('file'))
    cfg['output_dir'] = rel(cfg['output_dir'].format(name=cfg['name']))
    if not isinstance(cfg['reduce']['tol'], list):
        cfg['reduce']['tol'] = [cfg['reduce']['tol']]
    cfg['static'] = expand_pins(cfg['static'])
    if not cfg['events']:
        cfg['events'] = [{'name': 'event', 'set': {}}]
    tr = cfg['trigger']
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
