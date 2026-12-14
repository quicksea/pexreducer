# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""pexreduce whatif: local R/C and MOSFET changes at the polygon, reduced or pi level, optionally re-simulated.

  python3 -m pexreduce whatif CONFIG --changes FILE.yaml [--check]
Everything about the change is in the change file (keys below); --check = show what would change, never simulate.

Scope (`scope:` in the file; lists allowed, mixed, a net named twice counts once):
  scope: {stage: [2, 3], inst: [XRB1, XWN41], net: RDEC_CLK1}   or   scope: {path: true}
  stage K = the net after the K-th path cell (explain --list); inst I = the net(s) driven by instance I.
  For MOSFET changes a stage means its driver cell; an instance means all devices of that cell.
  Every rule may carry its own scope. Nothing outside the declared scopes changes; the output checks this.

R/C changes:
  scale: layer factors: a list of rules [{layers: {M4.R: 0.8, M3.C: 1.2}}, ...], or short {M4.R: 0.8, M3.C: 1.2}
         (one rule, the file's scope). Optional `elements` / `scope` per rule: `elements` restricts it to those
         elements (a layer change inside one reduced element, via its provenance).
  set:   element values: NAME: VALUE (ohm / F, SPICE suffixes ok) or NAME: "*F" (a factor). Applied after scaling.
MOSFET changes (`devices:`; BSIM-CMG instance parameters; same devices at both levels):
  NFIN (fins per finger), NF (fingers), M (multiplier), DELVTRAND (V; positive lowers |Vt| in ASAP7 BSIM-CMG v107,
  check the sign for your PDK), IDS0MULT (drain-current multiplier), U0MULT (mobility multiplier).
  Values: V (absolute), *F (factor), +D (added; +-0.02 subtracts). NFIN/NF/M resize the transistor: its extracted
  parasitics stay as drawn (reported as an approximation).
  match: device name inside the cell (MM0, MM0*, default all) or a full name with the instance (XOB1/MM0@2:
  explicit, overrides the scope); type: nmos|pmos; output_only: true (only devices whose drain/source sits on the
  stage's output net).
Netlist insertion (R/C subckt, inline `netlist:` text or a .sp / CDL `file:`, flattened; see pexreduce/insert.py):
  insert:
    - between: [RDEC_CLK1:247, RDEC_CLK1:344]          # parallel path, inline subckt (ports a b in this order)
      netlist: |
        .subckt pi200 a b
        R1 a b 200
        C1 a 0 2.5f
        C2 b 0 2.5f
        .ends
  insert: [{file: par.sp, subckt: par_rc, between: [QN1:drv, XOB1.A]},                 # parallel path
           {file: ser.sp, series: {element: R_QN1_M3_0, end: 2}},                       # series at an element end
           {file: ser.sp, series: {element: R_QN1_M3_0, end: "QN1:62"}},               # end given by its node
           {file: ser.sp, series: {node: QN1:62, move: [R_QN1_Gate_1_0]}}]              # split a node
  Polygon level: any node / shape (accurate). Reduced level: driver and receiver-pin nodes only.
  Pi level: the two ends, NET:drv and the path receiver pin (R_<NET>_pi, C_<NET>_drv_pi, C_<NET>_rx_pi).
Run options (also in the file):
  sim: true      base vs what-if simulation (same stimulus); --check on the command line turns it off for one call
  each: true     also each scope unit / insert alone (splits the delay change)
  full: true     MOSFET changes and inserts only: also simulate the full DSPF with them (slow; DSPF names only)
  event: A41     which event of the run (default: the first);  tol: 0.3  which reduced result (default: the config's)
  exact: true    scale only, one stage / inst / net: re-reduce from the scaled DSPF instead of changing the reduced
                 elements in place (the tree may re-merge at tol boundaries)

YAML example:
  mode: polygon                                   # polygon | reduced | pi
  scope: {stages: [2, 3], insts: [XRB1]}          # default scope; or {path: true}
  scale:
    - {layers: {M4.R: 0.8, M3.C: 1.2}}
    - {scope: {stage: 4}, layers: {Gate_1.R: 0.5}}
    - {elements: [R_QN1_XOB1], layers: {Gate_1.R: 0.5}}     # reduced level: layer inside one element
  set: {R_QN1_XOB1: 200, C_QN1_drv: "*0.8"}
  devices:
    - {scope: {inst: XRB1}, type: nmos, set: {IDS0MULT: 0.9}}
    - {match: "MM0*", output_only: true, set: {DELVTRAND: "+0.02"}}
    - {match: "XOB1/MM0@2", set: {NFIN: 3}}
  sim: true
  each: false
  full: false
  event: A41
  tol: 0.3

Several cases in one file (a sweep, alternatives): separate them with a line `---` (at most 20); every case is a complete
change file starting with `# case: <label>`. Every case is checked first (one bad case refuses the file); then the
cases run one after another, each as its own what-if with its own page; the call's page is the summary table.
"""
from __future__ import annotations
import copy
import fnmatch
import os
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .ir import spice_value

DEV_PARAMS = {             # name -> (default when absent, kind)
    'NFIN': (None, 'int'), 'NF': (1, 'int'), 'M': (1, 'pos'),
    'DELVTRAND': (0.0, 'any'), 'IDS0MULT': (1.0, 'pos'), 'U0MULT': (1.0, 'pos'),
}
RESIZE = {'NFIN', 'NF', 'M'}
PNAME: Dict[str, str] = {}   # tool parameter -> the PDK's instance parameter name (profile device_params)


# ------------------------------------------------------------------ change spec
def _parse_scale_items(items) -> Dict[Tuple[str, str], float]:
    out = {}
    for item in items or []:
        pairs = item.items() if isinstance(item, dict) else [str(item).split('=', 1)]
        for k, v in pairs:
            lay, q = str(k).rsplit('.', 1)
            out[(lay.upper(), q.upper())] = float(v)
    for (lay, q) in out:
        if q not in ('R', 'C'):
            raise SystemExit(f'scale {lay}.{q}: use LAYER.R or LAYER.C')
    return out


def _parse_set_value(v) -> Tuple[str, float]:
    s = str(v).strip()
    if s.startswith('*') or s.lower().startswith('x'):
        return 'factor', float(s[1:])
    return 'value', spice_value(s)


def _parse_dev_value(param, v) -> Tuple[str, float]:
    s = str(v).strip()
    if s.startswith('*'):
        return 'factor', float(s[1:])
    if s.startswith('+'):
        return 'add', spice_value(s[1:])
    return 'value', spice_value(s)


def _listify(v):
    if v is None:
        return []
    return list(v) if isinstance(v, (list, tuple)) else [v]


def norm_scope(d) -> dict:
    d = d or {}
    return dict(stages=[int(x) for x in _listify(d.get('stage')) + _listify(d.get('stages'))],
                insts=[str(x).upper() for x in _listify(d.get('inst')) + _listify(d.get('insts'))],
                nets=[str(x).upper() for x in _listify(d.get('net')) + _listify(d.get('nets'))],
                path=bool(d.get('path')))


def _empty(sc) -> bool:
    return not (sc['stages'] or sc['insts'] or sc['nets'] or sc['path'])


def _dev_rule(r, where) -> dict:
    sets = {}
    for k, v in (r.get('set') or {}).items():
        P = str(k).upper()
        if P not in DEV_PARAMS:
            raise SystemExit(f'{where}: device parameter {k!r} not supported; use one of '
                             f'{", ".join(DEV_PARAMS)} (Spectre ignores unknown names with only a warning; a PDK with other names: '
                             f'device_params in the PDK profile)')
        sets[P] = _parse_dev_value(P, v)
    if not sets:
        raise SystemExit(f'{where}: no parameter to set')
    typ = r.get('type')
    if typ and str(typ).lower() not in ('nmos', 'pmos'):
        raise SystemExit(f'{where}: type must be nmos or pmos')
    return dict(match=str(r.get('match') or '*'), type=str(typ).lower() if typ else None, model=r.get('model'),
                output_only=bool(r.get('output_only')), set=sets,
                scope=norm_scope(r['scope']) if r.get('scope') else None)


INSERT_KEYS = ('netlist', 'file', 'subckt', 'between', 'series', 'values', 'name')
SPEC_KEYS = ('mode', 'scope', 'scale', 'set', 'devices', 'insert', 'sim', 'each', 'full', 'event', 'tol', 'exact')


def build_spec(args, doc=None) -> dict:
    """the change file is the only description of the change; --check only turns the simulation off.
    doc: one case of a multi-case file (already parsed)"""
    import yaml
    path = getattr(args, 'changes', None)
    if not path:
        raise SystemExit('whatif: --changes FILE.yaml is required (every change is written in the change file; '
                         'examples: configs/whatif/)')
    spec = (yaml.safe_load(Path(path).read_text()) if doc is None else doc) or {}
    if not isinstance(spec, dict):
        raise SystemExit(f'{path}: the change file must be a YAML mapping (key: value lines)')
    unknown = [k for k in spec if k not in SPEC_KEYS]
    if unknown:
        raise SystemExit(f'{path}: unknown key(s) {", ".join(map(str, unknown))}; allowed: {", ".join(SPEC_KEYS)}')
    spec['scale'] = _check_shapes(path, spec)
    rules = []
    for r in spec.get('scale') or []:
        rules.append(dict(layers=_parse_scale_items([r.get('layers', {})]), elements=r.get('elements'),
                          scope=norm_scope(r['scope']) if r.get('scope') else None))
    sets = {str(k): _parse_set_value(v) for k, v in (spec.get('set') or {}).items()}
    devs = [_dev_rule(r, f'devices[{k}]') for k, r in enumerate(spec.get('devices') or [])]
    inserts = [dict(x) for x in (spec.get('insert') or [])]
    scope = norm_scope(spec.get('scope'))
    mode = spec.get('mode') or 'reduced'
    if mode not in ('reduced', 'polygon', 'pi'):
        raise SystemExit(f'{path}: mode must be polygon, reduced or pi, not {mode!r}')
    if not rules and not sets and not devs and not inserts:
        raise SystemExit(f'{path}: nothing to change (scale, set, devices or insert)')
    if _empty(scope) and (any(r['scope'] is None for r in rules) or any(d['scope'] is None for d in devs)
                          or (not rules and not devs and not inserts)):
        raise SystemExit(f'{path}: give a scope: scope: {{stage: K}} / {{inst: I}} / {{net: N}} / {{path: true}}, '
                         'or a scope on every rule')
    tol = spec.get('tol')
    return dict(mode=mode, scope=scope, rules=rules, set=sets, devices=devs, insert=inserts,
                base_dir=str(Path(path).parent), sim=bool(spec.get('sim')) and not getattr(args, 'check', False),
                each=bool(spec.get('each')), full=bool(spec.get('full')),
                event=str(spec['event']) if spec.get('event') is not None else None,
                tol=float(tol) if tol is not None else None, exact=bool(spec.get('exact')),
                raw_scale=spec['scale'])


def _check_shapes(path, spec) -> list:
    """every section has the right YAML shape (a clear message instead of a traceback); returns scale as a list.
    scale may be written short, {M4.R: 1.3, M4.C: 0.8} = one rule with the file's scope."""
    def bad(key, want, got):
        raise SystemExit(f'{path}: {key} must be {want}, not {type(got).__name__} ({str(got)[:60]})')
    lay = re.compile(r'^[A-Za-z0-9_]+\.[RrCc]$')
    sc = spec.get('scale')
    if isinstance(sc, dict):
        sc = [sc] if 'layers' in sc else [dict(layers=sc)]
    elif sc is None:
        sc = []
    elif not isinstance(sc, list):
        bad('scale', 'a mapping {M4.R: 0.8} or a list of {layers: {M4.R: 0.8}}', sc)
    for k, r in enumerate(sc):
        if not isinstance(r, dict) or not isinstance(r.get('layers'), dict):
            bad(f'scale[{k}]', '{layers: {M4.R: 0.8, M3.C: 1.2}} (optional elements, scope)', r)
        extra = [x for x in r if x not in ('layers', 'elements', 'scope')]
        if extra:
            raise SystemExit(f'{path}: scale[{k}]: unknown key(s) {", ".join(map(str, extra))}; allowed: layers, elements, scope')
        for name, v in r['layers'].items():
            if not lay.match(str(name)):
                raise SystemExit(f'{path}: scale[{k}]: {name!r} is not LAYER.R or LAYER.C (e.g. M4.R)')
            try:
                float(v)
            except (TypeError, ValueError):
                raise SystemExit(f'{path}: scale[{k}]: {name}: {v!r} is not a number (a factor, e.g. 0.8)')
        if r.get('scope') is not None and not isinstance(r['scope'], dict):
            bad(f'scale[{k}].scope', 'a mapping, e.g. {stage: 3}', r['scope'])
    for key, want in (('scope', 'a mapping, e.g. {stage: 3} or {path: true}'),
                      ('set', 'a mapping NAME: VALUE, e.g. {R_QN1_XOB1: 200, C_QN1_drv: "*0.8"}')):
        if spec.get(key) is not None and not isinstance(spec[key], dict):
            bad(key, want, spec[key])
    for key, want in (('devices', 'a list of {set: {PARAM: V}} (optional scope, match, type, output_only)'),
                      ('insert', 'a list of {file: F, between: [N1, N2]} or {file: F, series: {...}}')):
        v = spec.get(key)
        if v is None:
            continue
        if isinstance(v, dict):
            v = spec[key] = [v]
        if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
            bad(key, want, v)
    for k, ins in enumerate(spec.get('insert') or [], 1):
        how = ('an insert is a small R/C subckt, inline or from a file: {between: [N1, N2], netlist: "|" block with '
               '.subckt NAME a b / R1 a b 200 / C1 a 0 2.5f / .ends} or {file: pi.sp, between: [N1, N2]} '
               '(series: {element: E, end: 2} instead of between); values: {R1: 200} overrides element values')
        extra = [x for x in ins if x not in INSERT_KEYS]
        if extra:
            raise SystemExit(f'{path}: insert#{k}: unknown key(s) {", ".join(map(str, extra))}; allowed: '
                             f'{", ".join(INSERT_KEYS)}. {how}')
        if bool(ins.get('file')) == bool(ins.get('netlist')):
            raise SystemExit(f'{path}: insert#{k}: give exactly one of netlist: (inline SPICE text) or file:. {how}')
        if ins.get('netlist') is not None and not isinstance(ins['netlist'], str):
            bad(f'insert#{k}.netlist', 'SPICE text (a YAML "|" block: .subckt NAME a b ... .ends)', ins['netlist'])
        if bool(ins.get('between')) == bool(ins.get('series')):
            raise SystemExit(f'{path}: insert#{k}: give exactly one of between: [N1, N2] (parallel) or series: {{...}}')
        if ins.get('between') is not None and (not isinstance(ins['between'], list) or len(ins['between']) < 2):
            bad(f'insert#{k}.between', 'a list of node names, e.g. ["RDEC_CLK1:247", "RDEC_CLK1:249"]', ins['between'])
        se = ins.get('series')
        if se is not None:
            if not (isinstance(se, dict) and bool(se.get('element')) != bool(se.get('node'))):
                bad(f'insert#{k}.series', '{element: E, end: 1 | 2 | a node of E} or {node: N, move: [E, ..]}', se)
            extra = set(se) - ({'element', 'end'} if se.get('element') else {'node', 'move'})
            if extra:
                bad(f'insert#{k}.series', 'with element: only end; with node: only move', ', '.join(sorted(extra)))
            if se.get('element') and 'end' in se and not (str(se['end']) in ('1', '2') or ':' in str(se['end'])):
                bad(f'insert#{k}.series.end', '1, 2, or a node name at one end of that element (e.g. "NET:247")',
                    se['end'])
            if se.get('node') and not (isinstance(se.get('move'), list) and se['move']):
                bad(f'insert#{k}.series.move', 'a list of the elements to put on the new side of the node',
                    se.get('move'))
        if ins.get('values') is not None and not isinstance(ins['values'], dict):
            bad(f'insert#{k}.values', 'a mapping ELEMENT: VALUE, e.g. {R1: 200, C1: 2.5f}', ins['values'])
        if ins.get('netlist'):
            from .insert import parse_subckt
            parse_subckt(ins['netlist'], ins.get('subckt'), f'{path}: insert#{k} netlist')   # refuses non-R/C, no .subckt
            continue
        f = Path(path).parent / str(ins['file'])
        if not f.exists():
            raise SystemExit(f'{path}: insert#{k}: file {ins["file"]} not found (paths are relative to the change '
                             f'file\'s folder {Path(path).parent})')
    return sc


def _exact(args, spec) -> int:
    """exact: true -> the re-reduction method (explain.whatif): layer scale on one net, then cut + reduce again"""
    from types import SimpleNamespace
    from .explain import whatif as exact
    if spec['set'] or spec['devices'] or spec['insert']:
        raise SystemExit('exact: true takes scale: only (layer factors on one net)')
    if any(r.get('elements') or r.get('scope') for r in spec['raw_scale']):
        raise SystemExit('exact: true: no elements / per-rule scope; one scope: for the file')
    sc = spec['scope']
    units = [('stage', v) for v in sc['stages']] + [('inst', v) for v in sc['insts']] + [('net', v) for v in sc['nets']]
    if len(units) != 1 or sc['path']:
        raise SystemExit('exact: true: one stage / inst / net at a time')
    items = [f'{k}={v}' for r in spec['raw_scale'] for k, v in (r.get('layers') or {}).items()]
    ns = SimpleNamespace(config=args.config, event=spec['event'], tol=spec['tol'], stage=None, inst=None, net=None,
                         scale=items, sim=spec['sim'], all=False, exact=True)
    setattr(ns, units[0][0], units[0][1])
    return exact(ns)


def describe(spec) -> str:
    parts = []
    for r in spec['rules']:
        parts.append(' '.join(f'{l}.{q}x{v:g}' for (l, q), v in r['layers'].items())
                     + (f" in {','.join(r['elements'])}" if r['elements'] else '')
                     + (f' [{_scope_text(r["scope"])}]' if r['scope'] else ''))
    for n, (how, v) in spec['set'].items():
        parts.append(f'{n}' + (f'x{v:g}' if how == 'factor' else f'={v:g}'))
    for d in spec['devices']:
        parts.append(f"{d['match']}" + (f" {d['type']}" if d['type'] else '') + (' out' if d['output_only'] else '')
                     + ' ' + ' '.join(f'{P}{_dv(h, v)}' for P, (h, v) in d['set'].items())
                     + (f' [{_scope_text(d["scope"])}]' if d['scope'] else ''))
    for i in spec.get('insert', []):
        parts.append((f"insert {Path(i['file']).name}" if i.get('file') else 'insert (inline netlist)')
                     + (f":{i['subckt']}" if i.get('subckt') else '')
                     + (f" between {','.join(i['between'])}" if 'between' in i else
                        f" series {i['series'].get('element') or i['series'].get('node')}"))
    return '; '.join(parts)


def _dv(how, v):
    return {'factor': f'x{v:g}', 'add': f'{v:+g}'}.get(how, f'={v:g}')


def _scope_text(sc) -> str:
    if sc['path']:
        return 'path'
    return ' '.join([f'stage {s}' for s in sc['stages']] + [f'inst {i}' for i in sc['insts']]
                    + [f'net {n}' for n in sc['nets']])


# ------------------------------------------------------------------ scope -> units (net(s) + cell(s))
def scope_units(ctx, sc, segs) -> List[dict]:
    """one unit per stage / instance / net: {label, nets, insts}"""
    from .explain import _inst_stage
    units = []
    if sc['path']:
        for s in segs:
            units.append(dict(label=f"stage {s['stage']}", nets=[s['net']], insts=[s['cell']] if s['cell'] else []))
        return units
    for k in sc['stages']:
        hit = [s for s in segs if s['stage'] == k]
        if not hit:
            raise SystemExit(f'no stage {k}; use explain --list')
        units.append(dict(label=f'stage {k}', nets=[s['net'] for s in hit],
                          insts=sorted({s['cell'] for s in hit if s['cell']})))
    for i in sc['insts']:
        hit = [s for s in segs if s['cell'].upper() == i]
        if not hit and not any(_dinst(_did(d)).upper() == i for d in ctx.red.devices):
            raise SystemExit(f'--inst {i}: no such instance in the path cut (path or load cell)')
        units.append(dict(label=f'inst {i}' + (f" (stage {hit[0]['stage']})" if hit else ' (load cell)'),
                          nets=[s['net'] for s in hit], insts=[i]))
    for n in sc['nets']:
        hit = [s for s in segs if s['net'] == n]
        units.append(dict(label=f'net {n}', nets=[n], insts=sorted({s['cell'] for s in hit if s['cell']})))
    return merge_units(units)


def merge_units(units) -> List[dict]:
    """a net named twice (stage K and the instance driving it) is one unit"""
    merged, seen = [], {}
    for u in units:
        key = tuple(sorted(u['nets'])) or ('inst',) + tuple(u['insts'])
        if key in seen:
            m = seen[key]
            m['insts'] = sorted(set(m['insts']) | set(u['insts']))
            if u['label'] not in m['label'].split(' = '):
                m['label'] += ' = ' + u['label']
            continue
        u = dict(u)
        seen[key] = u
        merged.append(u)
    return merged


# ------------------------------------------------------------------ R/C rule application
def _factor(layers: Tuple[str, ...], q: str, rule) -> float:
    for l in layers:
        f = rule['layers'].get((l.upper(), q))
        if f is not None:
            return f
    return 1.0


def _apply(contrib_of, rules, allowed, sets, known) -> Tuple[Dict[str, float], Dict[str, List[str]]]:
    """allowed[k]: element names rule k may touch -> new values for changed elements, rule tags per element"""
    new, why = {}, {}
    targets = sorted(set().union(*allowed) if allowed else set())
    for n in targets:
        kind, val, contrib = contrib_of(n)
        q = 'R' if kind == 'R' else 'C'
        ws = [w for _, w, _ in contrib]
        tags = []
        for k, rule in enumerate(rules):
            if n not in allowed[k] or (rule['elements'] and n not in rule['elements']):
                continue
            fs = [_factor(lays, q, rule) for _, _, lays in contrib]
            if any(abs(f - 1) > 1e-12 for f in fs):
                ws = [w * f for w, f in zip(ws, fs)]
                tags.append(f'scale#{k + 1}')
        acc = sum(w for _, w, _ in contrib)
        if tags and acc:
            new[n] = val * sum(ws) / acc
            why[n] = tags
    for n, (how, v) in sets.items():
        if n not in known:
            raise SystemExit(f'set {n}: no such element at this level (see explain)')
        base = new.get(n, known[n])
        new[n] = base * v if how == 'factor' else v
        why.setdefault(n, []).append('set ' + (f'x{v:g}' if how == 'factor' else 'value'))
    for rule in rules:
        for e in rule['elements'] or []:
            if e not in known:
                raise SystemExit(f'scale elements: no element {e} at this level (see explain)')
    return new, why


def _layers_of(lay: str) -> Tuple[str, ...]:
    return tuple(lay.split(' ')[0].split('/'))


# ------------------------------------------------------------------ MOSFET rule application
def _did(d) -> str:
    """XOB1/MM0@2 (instance/device as in the cell's transistor-level page)"""
    n = d.name
    return n[1:] if n[:1] in 'Mm' and '/' in n else n


def _dinst(did: str) -> str:
    return did.rsplit('/', 1)[0] if '/' in did else ''


def _getp(d, P) -> Tuple[Optional[str], Optional[float]]:
    want = PNAME.get(P, P).upper()
    for k, v in d.params.items():
        if k.upper() == want:
            return k, spice_value(str(v))
    return None, None


def _fmt(P, v) -> str:
    return str(int(round(v))) if DEV_PARAMS[P][1] == 'int' else f'{v:.6g}'


def apply_devices(ckt, rules, units_of_rule, net_of) -> Tuple[Dict[str, Dict[str, str]], List[list], List[str]]:
    """-> ({device name: {param key: new text}}, table rows, explicitly named devices outside the scopes)"""
    new: Dict[str, Dict[str, str]] = {}
    rows, explicit = [], []
    state: Dict[Tuple[str, str], float] = {}
    for k, r in enumerate(rules):
        units = units_of_rule[k]
        insts = {i.upper() for u in units for i in u['insts']}
        out_nets = {n.upper() for u in units for n in u['nets']}
        pat = r['match'].upper()
        hit = 0
        for d in ckt.devices:
            did = _did(d)
            inst = _dinst(did).upper()
            if '/' in pat:
                if not fnmatch.fnmatchcase(did.upper(), pat):
                    continue
                if inst not in insts:
                    explicit.append(did)
            else:
                if inst not in insts or not fnmatch.fnmatchcase(did.rsplit('/', 1)[-1].upper(), pat):
                    continue
            if r['type'] and r['type'] not in d.model.lower():
                continue
            if r['model'] and not fnmatch.fnmatchcase(d.model.lower(), str(r['model']).lower()):
                continue
            if r['output_only']:
                if not out_nets:
                    raise SystemExit(f"devices[{k}] output_only: the scope has no output net (a load cell?)")
                if not any((net_of(d.terms[t]) or '').upper() in out_nets for t in ('d', 's')):
                    continue
            hit += 1
            for P, (how, v) in r['set'].items():
                key, cur = _getp(d, P)
                if (d.name, P) in state:
                    cur = state[(d.name, P)]
                old = cur
                if cur is None:
                    cur = DEV_PARAMS[P][0]
                    if cur is None:
                        raise SystemExit(f'{did}: has no {P} on its netlist line; give an absolute value')
                val = cur * v if how == 'factor' else cur + v if how == 'add' else v
                kind = DEV_PARAMS[P][1]
                if kind == 'int' and (abs(val - round(val)) > 1e-9 or val < 1):
                    raise SystemExit(f'{did} {P}: {val:g} is not a positive integer')
                if kind == 'pos' and val <= 0:
                    raise SystemExit(f'{did} {P}: must be > 0')
                state[(d.name, P)] = val
                new.setdefault(d.name, {})[key or PNAME.get(P, P.lower())] = _fmt(P, val)
                rows.append([did, d.model, P, f'{_fmt(P, cur)} (default)' if old is None else _fmt(P, old),
                             _fmt(P, val), f'dev#{k + 1}'])
        if not hit:
            raise SystemExit(f"devices[{k}] {r['match']}: matches no MOSFET in its scope "
                             f"({', '.join(sorted(insts)) or 'no cell'})")
    return new, rows, sorted(set(explicit))


def _with_devices(ckt, dev_new):
    for d in ckt.devices:
        if d.name in dev_new:                             # params dicts are shared (ir.shared_params): replace
            d.params = dict(d.params, **dev_new[d.name])


def full_with_devices(ctx, dev_new, path: Path, inserts=None, base_dir='.') -> Path:
    """copy of the full DSPF with the device lines changed (parameters replaced or appended) and inserts added
    (elements moved by a series insert, the new elements before the last .ENDS). Line by line: the DSPF is never
    read into memory as a whole."""
    from .adapters import xact_dspf as XD
    todo = dict(dev_new)
    moved, add = {}, []
    if inserts:
        from . import insert as INS
        ck = ctx.ckt
        if getattr(ctx, 'stream', False):                  # the loaded nets only (inserts were focused)
            from . import stream as STM
            ck = STM.plain(ck)
        moved, add = INS.full_edits(ck, inserts, ctx.cinfo, base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    held = None                                            # from the last .ENDS seen: written after the inserts

    def emit(stmt, fo):
        nonlocal held
        if not stmt:
            return
        tok = stmt[0].split(None, 1)[0] if stmt[0].strip() else ''
        if tok in todo:
            for k, v in todo.pop(tok).items():
                pat = re.compile(rf'(?i)(\s){re.escape(k)}\s*=\s*\S+')
                for m in range(len(stmt)):
                    if pat.search(stmt[m]):
                        stmt[m] = pat.sub(rf'\g<1>{k}={v}', stmt[m], count=1)
                        break
                else:                                    # before an inline comment ($ / //) of that line
                    c0 = len(XD.mos_cut(stmt[0]))
                    stmt[0] = stmt[0][:c0] + f' {k}={v}' + stmt[0][c0:]
        if moved:
            t2 = stmt[0].split()
            if t2 and t2[0] in moved:
                t2[1], t2[2] = moved.pop(t2[0])
                stmt[0] = ' '.join(t2)
        if inserts and re.match(r'(?i)^\s*\.ends', stmt[0]):
            if held is not None:
                fo.write(''.join(x + '\n' for x in held))
            held = list(stmt)
            return
        if held is not None:
            held += stmt
        else:
            fo.write(''.join(x + '\n' for x in stmt))

    with open(ctx.dspf_path, errors='replace') as fi, open(path, 'w') as fo:
        stmt: List[str] = []
        for ln in fi:
            ln = ln.rstrip('\n')
            if ln.lstrip().startswith('+') and stmt:
                stmt.append(ln)
                continue
            emit(stmt, fo)
            stmt = [ln]
        emit(stmt, fo)
        if todo:
            raise SystemExit(f'full: device line(s) not found in the DSPF: {", ".join(list(todo)[:4])}')
        if moved:
            raise SystemExit(f'--full insert: element line(s) not found in the DSPF: {", ".join(moved)}')
        if inserts:
            if held is None:
                raise SystemExit('--full insert: no .ENDS in the DSPF')
            fo.write(''.join(x + '\n' for x in add + held))
    return path


# ------------------------------------------------------------------ simulation
def _init_nodes(ctx, nodes_by_net: Dict[str, str]):
    if getattr(ctx, 'block', False):                     # block mode: init.nets in volts, inside init.instance
        nets = (ctx.cfg.get('init') or {}).get('nets') or {}
        up = {str(k).upper(): v for k, v in nodes_by_net.items() if k}
        return [(up[n.upper()], float(v)) for n, v in nets.items() if n.upper() in up]
    if not ctx.ev.init:
        return []
    from . import init as INIT
    nets, _ = INIT.resolve(ctx.ckt, ctx.ev.init, ctx.ev.supplies)
    return [(nodes_by_net[n], ctx.ev.level(v)) for n, v in nets.items() if n in nodes_by_net]


def _simulate(ctx, pairs, wd: Path, simdirs=None):
    """pairs: [(tag, netlist path, init nodes)] -> {tag: metrics}. The simulations run in parallel
    (simulator.jobs, as in `run`); simdirs[tag] overrides the run folder (shared, cached base)."""
    from concurrent.futures import ThreadPoolExecutor
    from . import run as R
    if getattr(ctx, 'block', False):
        return _simulate_block(ctx, pairs, wd, simdirs)
    saves = [ctx.ev.trigger_pin] + [x for o in ctx.sel.outputs for x in (o, o + '_far')]
    simdirs = simdirs or {}
    import threading
    locks = {Path(simdirs.get(t, wd / t)).resolve(): threading.Lock() for t, _, _ in pairs}

    def one(p):
        tag, nl, ini = p
        with locks[Path(simdirs.get(tag, wd / tag)).resolve()]:   # tags sharing a folder run one at a time
            return tag, R._sim(nl, ctx.ev, simdirs.get(tag, wd / tag), saves, ini)

    jobs = max(1, min(int(ctx.cfg['simulator'].get('jobs', 4)), len(pairs)))
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        done = dict(ex.map(one, pairs))
    out = {}
    for tag, _, _ in pairs:                                # report in the given order
        wf, bad = done[tag]
        if bad:
            print(f'  WARNING: init state not held in {tag}: {bad[:2]}')
        out[tag] = R.measure(wf, ctx.ev, ctx.sel.outputs, ctx.cfg['verify']['metrics'])
    return out


_SIMDIRS: dict = {}


def _fail_reason(name: str, tag: str = 'whatif') -> str:
    """block mode: why a .measure of the testbench failed on one simulation, in words: the node it waits for and the
    range that node stayed in (a change that stops an edge: "WL0 never crosses 0.35 V: stays 0.00..0.00 V")"""
    import re
    from .sim import psf
    from .sim import spectre as SP
    tb, d = _SIMDIRS.get('_tb'), _SIMDIRS.get(tag)
    if not tb or d is None:
        return ''
    try:
        text = Path(tb).read_text(errors='replace')
    except OSError:
        return ''
    text = re.sub(r'\n[ \t]*\+', ' ', text)                 # SPICE continuation lines: one statement per line
    m = re.search(r'(?im)^\s*\.meas(?:ure)?\s+tran\s+' + re.escape(name) + r'\b(.*)$', text)
    if not m:
        return ''
    body = m.group(1)
    tg = re.search(r'(?i)\btarg\s+v\(\s*([^)\s]+)\s*\)\s*val\s*=\s*([^\s]+)', body) or \
        re.search(r'(?i)\btrig\s+v\(\s*([^)\s]+)\s*\)\s*val\s*=\s*([^\s]+)', body)
    if not tg:
        return ''
    from .ir import spice_value
    try:
        node, val = tg.group(1), spice_value(tg.group(2).strip("'"))   # 250m, 0.35, '0.35'
    except (ValueError, TypeError):
        return ''
    def wave(dd):
        raw = SP.tran_file(dd) if dd is not None else None
        if raw is None:
            return None, None
        try:
            w = psf.read_tran(raw, keep={node})
        except OSError:
            return None, None
        return w.get('time'), w.get(node)
    t, v = wave(d)
    if not v:
        return f'{node} is not saved in the simulation'
    other = 'base' if tag == 'whatif' else 'whatif'      # the original (base) run, for comparison
    t0, v0 = wave(_SIMDIRS.get(other))
    ref = ''
    if v0:
        xs = [t0[i - 1] + (val - v0[i - 1]) / (v0[i] - v0[i - 1]) * (t0[i] - t0[i - 1])
              for i in range(1, len(v0)) if (v0[i - 1] - val) * (v0[i] - val) < 0]
        ref = (f'; {"in the original" if other == "base" else "in the what-if"} it goes {min(v0):.2f}..{max(v0):.2f} V'
               + (f' and crosses {val:g} V {len(xs)}x, first at {xs[0] * 1e12:.1f} ps' if xs else ''))
    lo, hi = min(v), max(v)
    where = 'in the what-if' if tag == 'whatif' else 'in the original'
    if not lo <= val <= hi:
        return f'{node} never crosses {val:g} V {where}: it stays at {lo:.2f}..{hi:.2f} V{ref}'
    n = sum(1 for i in range(1, len(v)) if (v[i - 1] - val) * (v[i] - val) < 0)
    return f'{node} crosses {val:g} V {n}x {where}, not as the measure asks (rise / fall count){ref}'


def _simulate_block(ctx, pairs, wd: Path, simdirs=None):
    """block mode: the user's testbench on each netlist ({NETLIST}), init as in the run; -> {tag: {measure: value}}"""
    from concurrent.futures import ThreadPoolExecutor
    import inspect
    from . import backends as B
    from . import block as BL
    SIM = B.use(ctx.cfg)
    SIM.REUSE = True
    simdirs = simdirs or {}
    has_dep = 'depends' in inspect.signature(SIM.run_testbench).parameters

    import threading
    locks = {Path(simdirs.get(t, wd / t)).resolve(): threading.Lock() for t, _, _ in pairs}

    def one(p):
        tag, nl, ini = p
        d = Path(simdirs.get(tag, wd / tag))
        with locks[d.resolve()]:                         # tags sharing a folder (unchanged = base) run once
            return _one(tag, nl, ini, d)

    def _one(tag, nl, ini, d):
        name = BL._testbench(SIM, ctx.cfg, tag, str(nl), d, ini)
        if has_dep:
            SIM.run_testbench(d, name, depends=BL._depends(str(nl)))
        else:
            SIM.run_testbench(d, name)
        return tag, SIM.measures(d, name)
    jobs = max(1, min(int(ctx.cfg['simulator'].get('jobs', 4)), len(pairs)))
    _SIMDIRS.clear()                                     # where each tag ran: a failed measure is explained from it
    _SIMDIRS.update({t: Path(simdirs.get(t, wd / t)) for t, _, _ in pairs}, _tb=ctx.cfg.get('testbench'))
    try:
        with ThreadPoolExecutor(max_workers=jobs) as ex:
            done = dict(ex.map(one, pairs))
    except RuntimeError as e:
        raise SystemExit(f'whatif stopped: {e}')
    if ctx.cfg['verify']['measures'] != 'all':
        keep = set(ctx.cfg['verify']['measures'])
        done = {t: {k: v for k, v in m.items() if k in keep} for t, m in done.items()}
    return {tag: done[tag] for tag, _, _ in pairs}


def _write_if_changed(write, path: Path):
    """write(tmp) -> netlist; keep the existing file (and its time stamp) when the content is the same, so the
    simulator cache (key: deck + include files' size and time) recognises an unchanged base"""
    tmp = path.with_name(f'{path.name}.{os.getpid()}.new')          # cases of a multi-case file run in parallel
    write(tmp)
    try:
        same = path.exists() and path.read_bytes() == tmp.read_bytes()
    except FileNotFoundError:                          # replaced by a parallel case at this moment
        same = False
    if same:
        tmp.unlink()
    else:
        tmp.replace(path)
    return path


# ------------------------------------------------------------------ main
MAX_CASES = 20


def split_cases(path) -> List[Tuple[str, dict]]:
    """a change file may hold several cases, separated by a line `---`; each case is a complete change file.
    -> [(label, document)]; label from a `# case: ...` comment in that case, else 'case K'"""
    import yaml
    text = Path(path).read_text()
    out = []
    for chunk in re.split(r'(?m)^---[ \t]*$', text):
        try:
            doc = yaml.safe_load(chunk)
        except yaml.YAMLError as e:
            raise SystemExit(f'{path}: case {len(out) + 1}: not valid YAML: {str(e).splitlines()[0]}')
        if doc is None:                                    # only comments / empty (e.g. before a leading ---)
            continue
        m = re.search(r'(?m)^#\s*case:\s*(.+?)\s*$', chunk)
        out.append((m.group(1) if m else f'case {len(out) + 1}', doc))
    return out


def main(args) -> int:
    from .explain import Context
    from . import report
    cases = split_cases(args.changes)
    case = getattr(args, 'case', None)
    if case:                                               # one case of a multi-case file (run by _multi)
        if not 1 <= case <= len(cases):
            raise SystemExit(f'{args.changes}: no case {case} (the file has {len(cases)})')
        label, doc = cases[case - 1]
        spec = build_spec(args, doc)
        if report.REC is not None:
            report.REC.extra['case'] = label
    elif len(cases) > 1:
        return _multi(args, cases)
    else:
        spec = build_spec(args)
    if spec['exact']:
        return _exact(args, spec)
    ctx = Context(args.config, spec['event'], spec['tol'])
    _BLOCK_UNITS[0] = bool(getattr(ctx, 'block', False))
    from . import backends as B
    PNAME.clear()
    PNAME.update(B.profile(ctx.cfg).device_params)
    ctx.show_all = False
    segs = ctx.segments()
    units = scope_units(ctx, spec['scope'], segs) if not _empty(spec['scope']) else []
    rule_units = [scope_units(ctx, r['scope'], segs) if r['scope'] else units for r in spec['rules']]
    dev_units = [scope_units(ctx, d['scope'], segs) if d['scope'] else units for d in spec['devices']]
    all_units = merge_units(units + [u for us in rule_units + dev_units for u in us])
    nets = []
    for u in all_units:
        nets += [n for n in u['nets'] if n not in nets]
    where = '; '.join(u['label'] for u in all_units)
    tag = 'path' if spec['scope']['path'] else ('+'.join(nets[:3]) + (f'+{len(nets) - 3}' if len(nets) > 3 else '')
                                                 or '+'.join(u['insts'][0] for u in all_units if u['insts'])
                                                 or 'insert')
    tag = re.sub(r'[^A-Za-z0-9_.+-]', '_', tag)           # net names with '/' (hierarchical): one folder level
    import time as _time
    wd = Path(ctx.cfg['output_dir']) / ctx.ev.name / 'whatif' / \
        f"{_time.strftime('%Y%m%d_%H%M%S')}_{spec['mode']}_{tag}"      # one folder per call: pages keep their files
    k, base_name = 2, wd.name
    wd.parent.mkdir(parents=True, exist_ok=True)
    while True:                                  # claim the folder atomically: cases of a multi-case file run in parallel
        try:
            wd.mkdir()
            break
        except FileExistsError:                  # no '~' in the name: Spectre cuts include paths at it
            wd = wd.with_name(f'{base_name}_{k}'); k += 1
    if report.REC is not None:
        report.REC.mode, report.REC.what, report.REC.changes = spec['mode'], where, describe(spec)
    print(f"what-if, {spec['mode']} level, scope: {where}")
    for k, r in enumerate(spec['rules'], 1):
        print(f"  scale#{k}: " + ', '.join(f'{l}.{q} x{v:g}' for (l, q), v in r['layers'].items())
              + (f"  inside {', '.join(r['elements'])}" if r['elements'] else '  (every element in scope)')
              + (f"  [{_scope_text(r['scope'])}]" if r['scope'] else ''))
    for n, (how, v) in spec['set'].items():
        print(f'  set: {n} ' + (f'x{v:g}' if how == 'factor' else f'= {v:g}'))
    for k, d in enumerate(spec['devices'], 1):
        print(f"  dev#{k}: {d['match']}" + (f" {d['type']}" if d['type'] else '')
              + (' output devices only' if d['output_only'] else '') + ': '
              + ', '.join(f'{P}{_dv(h, v)}' for P, (h, v) in d['set'].items())
              + (f"  [{_scope_text(d['scope'])}]" if d['scope'] else ''))
    if all_units:
        report.table('Scope', ['unit', 'nets (R/C changes)', 'cells (MOSFET changes)'],
                     [[u['label'], ' '.join(u['nets']), ' '.join(u['insts'])] for u in all_units])
    if getattr(ctx, 'stream', False):                     # stream: load the nets this what-if touches
        from . import stream as STM

        def strings(x):
            if isinstance(x, str):
                yield x
            elif isinstance(x, dict):
                for v in x.values():
                    yield from strings(v)
            elif isinstance(x, (list, tuple)):
                for v in x:
                    yield from strings(v)
        toks = list(nets) + list(spec['set']) + [e for r in spec['rules'] for e in (r['elements'] or [])]
        toks += [str(k) for k in ((ctx.cfg.get('init') or {}).get('nets') or {})]
        toks += [t for ins in spec['insert'] for k, v in ins.items() if k in ('between', 'series') for t in strings(v)]
        ctx.focus(STM.nets_of_tokens(ctx.ckt._ix, toks, ctx.cinfo))
    lv = _Level(ctx, spec['mode'])
    lv.base_dir = spec['base_dir']
    names = lv.names_on(nets)
    allowed = [set(lv.names_on([n for u in rule_units[k] for n in u['nets']])) for k in range(len(spec['rules']))]
    targets_extra = {e for r in spec['rules'] for e in (r['elements'] or [])}
    allowed = [a | (set(r['elements'] or []) & targets_extra) for a, r in zip(allowed, spec['rules'])]
    new, why = _apply(lv.contrib_of, spec['rules'], allowed, spec['set'], lv.old)
    outside = [n for n in new if n not in names]
    if new or not spec['devices']:
        _table(names + outside, lv.old, new, why, ctx.show_all)
        print(f'  elements outside the scope that changed: {len(outside)}'
              + (f" ({', '.join(outside[:4])}: named explicitly)" if outside else ''))
    dev_new, dev_rows, dev_explicit = apply_devices(lv.ckt, spec['devices'], dev_units, lv.ckt.net_of) \
        if spec['devices'] else ({}, [], [])
    if dev_rows:
        _dev_table(dev_rows, dev_explicit, spec)
    ins = spec['insert']
    if ins:
        from . import insert as INS
        rows = INS.apply(copy.deepcopy(lv.ckt), ins, ctx.cinfo, spec['base_dir'])     # dry run: checks + table
        print('  inserted netlists:')
        for r in rows:
            print(f'    {r[0]}: {r[1]}  {r[2]}  -> {r[3]}  (names {r[4]}_*)')
        report.table('Netlists inserted', ['insert', 'subckt', 'where', 'elements added', 'prefix'], rows,
                     'inserted elements are additions; nothing else changes')
    try:
        _drawings(ctx, lv, spec, all_units, segs, new, why, dev_rows, wd, where)
    except SystemExit:
        raise
    except Exception as e:                                 # a drawing problem never stops the what-if
        print(f'  drawings failed: {e}')
    if spec['sim']:
        variants = [('base', {}, {}, []), ('whatif', new, dev_new, ins)]
        each_units = []
        if spec['each']:                         # each scope unit alone, each insert alone
            parts = []
            for u in all_units:
                un = set(lv.names_on(u['nets']))
                ui = {i.upper() for i in u['insts']}
                parts.append((u, {n: v for n, v in new.items() if n in un},
                              {d: p for d, p in dev_new.items() if _dinst(_did_name(d)).upper() in ui}, []))
            for k, i in enumerate(ins, 1):
                parts.append((dict(label=f'insert#{k}', nets=[], insts=[]), {}, {}, [i]))
            if len(parts) < 2:
                print('  each: only one scope unit / insert; nothing to split')
            else:
                for k, (u, n_, d_, i_) in enumerate(parts, 1):
                    variants.append((f'each{k}', n_, d_, i_))
                    each_units.append(u)
        res = lv.simulate(variants, wd)
        why = ''
        if getattr(ctx, 'block', False):                   # block: base vs what-if waveforms of your testbench
            try:
                bw = _block_waves(ctx, lv, all_units, wd)
                if bw.get('svg'):
                    print(f"  waveforms, base vs what-if (your testbench): {bw['svg']}")
                if bw.get('static'):
                    why = (f"{', '.join(bw['static'])} {'does' if len(bw['static']) == 1 else 'do'} not switch in your "
                           f"testbench ({'; '.join(bw['static_txt'])}): a change there cannot move a measure. "
                           'Pick a net that switches (the Run tab waterfall lists them) or change the testbench.')
            except Exception as e:                         # a drawing problem never stops the what-if
                print(f'  waveform comparison skipped ({type(e).__name__}: {e})')
        _report_sim(res, f"{spec['mode']} netlists", why=why)
        if len(each_units) >= 2:
            _report_each(res, each_units)
        if spec['full']:
            if new:
                print('  full skipped: the change list has R/C value changes; the full DSPF only takes MOSFET '
                      'changes and inserts')
                report.note('full skipped: R/C value changes cannot be applied to the full DSPF')
            elif not dev_new and not ins:
                print('  full: no MOSFET change or insert')
            else:
                fwd = wd / 'full'
                fnl = full_with_devices(ctx, dev_new, fwd / 'full_whatif.dspf', ins, spec['base_dir'])
                from . import init as INIT
                ini = []
                if getattr(ctx, 'block', False):         # block / internal: init.nets (volts) as in the run
                    from .block import _net_nodes
                    bn = (ctx.cfg.get('init') or {}).get('nets') or {}
                    ini = _init_nodes(ctx, _net_nodes(ctx.ckt, list(bn)))
                elif ctx.ev.init:
                    nets_i, _ = INIT.resolve(ctx.ckt, ctx.ev.init, ctx.ev.supplies)
                    ini = [(INIT.dspf_node(ctx.ckt, n), ctx.ev.level(v)) for n, v in nets_i.items()]
                fr = _simulate(ctx, [('base', ctx.dspf_path, ini), ('whatif', fnl, ini)], fwd)
                _report_sim(fr, 'FULL DSPF, same MOSFET changes / inserts (reference)', record='full')
                print(f'  full DSPF with the changes: {fnl}')
        print(f'  netlists: {wd}/base.sp, {wd}/whatif.sp')
    return 0


def _multi(args, cases) -> int:
    """several cases in one file: check every case first (one bad case refuses the file), then run each case as its
    own what-if (own page), one after another (the first one simulates the shared base; the others reuse it)"""
    import json
    import os
    import subprocess
    import sys
    import time as _time
    from . import report
    from .config import load
    path = args.changes
    n = len(cases)
    if n > MAX_CASES:
        raise SystemExit(f'{path}: {n} cases; at most {MAX_CASES} in one file (split it into several files)')
    for k, (label, doc) in enumerate(cases, 1):
        try:
            build_spec(args, doc)
        except SystemExit as e:
            raise SystemExit(f'{path}: case {k} ({label}): {str(e).replace(str(path) + ": ", "")}')
    sims = [bool(d.get('sim')) for _, d in cases]
    if any(sims) and not all(sims) and not args.check:
        raise SystemExit(f'{path}: sim: true in cases {", ".join(str(k + 1) for k, s in enumerate(sims) if s)} only; '
                         'give it in every case (or in none: then it is a check)')
    simulate = all(sims) and not args.check
    cfg, events = load(args.config)
    if cfg.get('mode') == 'internal':                   # the cut, as the block run its `run` made
        from . import internal as I
        cfg = I.block_cfg(cfg, cases[0][1].get('event'))
    ev = 'block' if cfg.get('mode') == 'block' else (cases[0][1].get('event') or events[0].name)
    report.set_run(cfg['output_dir'], ev)
    group = f"{_time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}"
    labels = [lb for lb, _ in cases]
    if report.REC is not None:
        report.REC.mode = str(cases[0][1].get('mode', 'reduced'))
        report.REC.what = f'{n} cases'
        report.REC.changes = f'{n} cases: ' + ', '.join(labels)
    print(f"multi-case what-if: {n} cases ({', '.join(labels)}), " + ('checking every case, then simulating'
                                                                      if simulate else 'check only'))

    def child(k, check, page):
        cmd = [sys.executable, '-m', 'pexreduce', 'whatif', args.config, '--changes', str(path), '--case', str(k)] \
            + (['--check'] if check else []) + ([] if page else ['--no-page'])
        t0 = _time.time()
        p = subprocess.run(cmd, capture_output=True, text=True, env=dict(os.environ, PEXREDUCE_GROUP=group))
        return k, p.returncode, (p.stdout + p.stderr).rstrip(), _time.time() - t0

    def show(k, rc, out, dt):
        print(f"\n=== case {k}: {labels[k - 1]}  ({'ok' if rc == 0 else 'FAILED, exit ' + str(rc)}, {dt:.0f} s) ===")
        print(out)

    # 1. check every case (names, nodes, elements); one bad case refuses the whole file
    checked = [child(k, True, False) for k in range(1, n + 1)]
    bad = [c for c in checked if c[1] != 0]
    if bad or not simulate:
        for c in (bad if simulate else checked):
            show(*c)
        if bad:
            print(f"\nrefused: case {', '.join(str(c[0]) for c in bad)} failed the check; nothing was simulated")
            report.note(f"refused: case {', '.join(str(c[0]) for c in bad)} failed the check")
            return 1
        report.table('Cases', ['case', 'label'], [[k, lb] for k, lb in enumerate(labels, 1)],
                     'checked only (no sim: true)')
        return 0

    # 2. simulate, one case after another (no parallel what-ifs)
    done = {}
    for k in range(1, n + 1):
        r = child(k, False, True); done[k] = r; show(*r)

    # 3. summary: one row per case, from the history entries the cases wrote
    hist = Path(cfg['output_dir']) / 'report' / 'explain' / 'history.json'
    H = json.loads(hist.read_text()) if hist.exists() else []
    byp = {h['page']: h for h in H if h.get('group') == group}
    rows, cases_out, keys = [], [], []
    for k in range(1, n + 1):
        _, rc, out, _ = done[k]
        m = re.search(r'(?m)^page: (.+)$', out)
        h = byp.get(Path(m.group(1)).name, {}) if m else {}
        for mk in list(h.get('metrics', {})) + list(h.get('failed', {})):
            if mk not in keys and (cfg.get('mode') == 'block' or mk.endswith('delay_ps') or mk.endswith('slew_ps')):
                keys.append(mk)
        err = '' if rc == 0 else next((ln for ln in reversed(out.splitlines()) if ln.strip()), '')
        cases_out.append(dict(label=labels[k - 1], page=h.get('page', ''), rc=rc, changes=h.get('changes', ''),
                              headline=h.get('headline', '') or err, metrics=h.get('metrics', {}),
                              failed=h.get('failed', {})))
    keys.sort(key=lambda s: not s.endswith('delay_ps'))          # delays first, in the order the cases report them
    pct0 = lambda v: f'{100 * (v[1] - v[0]) / abs(v[0]):+.2f}%' if v and v[0] and v[1] is not None else ''
    pct = lambda c, mk: 'failed' if mk in (c.get('failed') or {}) else pct0(c['metrics'].get(mk))   # else blank
    for k, c in enumerate(cases_out, 1):
        rows.append([k, c['label'], c['changes'] if c['rc'] == 0 else 'FAILED: ' + c['headline']]
                    + [pct(c, mk) for mk in keys]
                    + [report.link(c['page'], 'open') if c['page'] else ''])
    print(f"\n=== summary: {n} cases ===")
    w = max(len(lb) for lb in labels)
    print('  ' + f"{'case':{w}s}  " + '  '.join(f'{mk:>22s}' for mk in keys))
    for c in cases_out:
        print('  ' + f"{c['label']:{w}s}  " + ('  '.join(f'{pct(c, mk):>22s}' for mk in keys)
                                              if c['rc'] == 0 else 'FAILED: ' + c['headline']))
    report.table('Cases (change vs base, each case simulated on its own)', ['#', 'case', 'change'] + keys + ['page'],
                 rows, 'each case has its own page (drawings, element tables, waveforms)')
    if report.REC is not None:
        report.REC.extra.update(group_id=group, cases=cases_out)
        if keys:
            report.REC.headline = f'{keys[0]}: ' + ', '.join(f"{c['label']} {pct(c, keys[0]) or ('failed' if c['rc'] else '—')}"
                                                              for c in cases_out)
    return 0 if all(c['rc'] == 0 for c in cases_out) else 1


def _fmt_change(name, o, w) -> str:
    if name.startswith('R'):
        return f'{o:.1f}->{w:.1f} ohm'
    return f'{o * 1e15:.4f}->{w * 1e15:.4f} fF'


def _drawings(ctx, lv, spec, units, segs, new, why, dev_rows, wd, where):
    """overview (reduced gate-level schematic, highlighted) + one marked chain per affected segment + inserted
    subckts. Every mark and note is generated here from the change spec (deterministic)."""
    from .emit import svg_schem
    from . import explain as X
    from . import insert as INS
    seg_of = {s['net']: s for s in segs}
    old = lv.old
    rule_txt = {f'scale#{k + 1}': ' '.join(f'{l}.{q}x{v:g}' for (l, q), v in r['layers'].items())
                for k, r in enumerate(spec['rules'])}
    pts = INS.attach_points(lv.ckt, spec['insert'], ctx.cinfo, spec['base_dir']) if spec['insert'] else []
    # ---- per net: changed elements and the rules behind them
    net_notes, net_elems = {}, {}
    for n in {n for u in units for n in u['nets']} | {n for p in pts for n in p['nets']}:
        names = set(lv.names_on([n]))
        ch = [e for e in new if e in names]
        tags = []
        for e in ch:
            for t in why.get(e, []):
                t = rule_txt.get(t, t)
                if t not in tags:
                    tags.append(t)
        parts = [f"R/C {'; '.join(tags)} ({len(ch)} el.)"] if ch else []
        parts += [p['prefix'] + (' parallel' if 'par' in p else ' series') for p in pts if n in p['nets']]
        if parts:
            net_notes[n] = ' | '.join(parts)
        net_elems[n] = {e: _fmt_change(e, old[e], new[e]) for e in ch}
    cell_notes: Dict[str, list] = {}
    for r in dev_rows:
        inst = _dinst(r[0])
        txt = f'{r[2]}={r[4]}'
        cell_notes.setdefault(inst, [])
        if txt not in [t for t, _ in cell_notes[inst]]:
            cell_notes[inst].append((txt, 0))
        cell_notes[inst] = [(t, c + (1 if t == txt else 0)) for t, c in cell_notes[inst]]
    cells = {i: ', '.join(f'{t} x{c}' for t, c in v) for i, v in cell_notes.items()}
    title = [f"{ctx.cfg['name']} {ctx.ev.name}: what-if at the {spec['mode']} level; scope {where}",
             'changes: ' + describe(spec),
             'red: changed nets / cells (notes = rule, element count); [sK] = stage; drawn from the reduced netlist']
    wd.mkdir(parents=True, exist_ok=True)
    if ctx.cinfo is not None:
        ov = svg_schem.overview_svg(ctx.red, ctx.sel, ctx.ev, ctx.cinfo, ctx.tog, title, wd / 'overview.svg',
                                    dict(nets=net_notes, cells=cells))
        print(f'  overview (highlighted): {ov}')
    # ---- marked chain per affected path segment, at the what-if level
    for n in sorted(net_notes, key=lambda n: seg_of[n]['stage'] if n in seg_of else 999):
        seg = seg_of.get(n)
        if seg is None:
            print(f'  (net {n} is not a path segment: no chain drawing)')
            continue
        mark = dict(elems=net_elems.get(n, {}),
                    par=[(p['par'][0], p['par'][1], p['label']) for p in pts if 'par' in p and n in p['nets']],
                    ser=[(p['ser'], p['label']) for p in pts if 'ser' in p and n in p['nets']],
                    text=[f"what-if ({spec['mode']}): {net_notes[n]}"]
                         + [f"{x[0]} {x[1]}" for x in sorted(net_elems.get(n, {}).items())[:6]]
                         + ([f'... {len(net_elems[n]) - 6} more changed elements'] if len(net_elems.get(n, {})) > 6 else []))
        stem = f"detail_stage{seg['stage']}_{spec['mode']}"
        if spec['mode'] == 'polygon':
            from . import explain_polygon as EP
            path = EP.marked(lv.pv, seg, wd / f'{stem}.svg', mark)
        else:
            path = X.draw_segment(ctx, seg, wd, log=lambda *a: None, mark=mark, name=stem)['svg']
        print(f'  detail (stage {seg["stage"]}, marked): {path}')
    for p in pts:
        if p.get('netlist'):                                  # keep the inline subckt as a file, for the record
            (wd / f"insert_{p['prefix']}.sp").write_text(str(p['netlist']).rstrip() + '\n')
            print(f"  inline netlist {p['prefix']}: {wd / ('insert_' + p['prefix'] + '.sp')}")
        sv = INS.subckt_svg(p['sub'], wd / f"insert_{p['prefix']}.svg", p['label'])
        if sv:
            print(f"  inserted netlist {p['prefix']}: {sv}")
        else:
            print(f"  inserted netlist {p['prefix']}: {len(p['sub']['elems'])} elements (no drawing above 9)")


def _did_name(name: str) -> str:
    return name[1:] if name[:1] in 'Mm' and '/' in name else name


class _Level:
    """the circuit of one level (reduced / polygon), its element names on nets, provenance and writer"""

    def __init__(self, ctx, mode):
        self.ctx, self.mode = ctx, mode
        if mode == 'polygon':
            from .explain_polygon import PolyView
            self.pv = PolyView(ctx)
            self.ckt = self.pv.pg
        elif mode == 'pi':
            self.ckt = ctx.pi
        else:
            self.ckt = ctx.red
        self.old = {e.name: e.value for e in list(self.ckt.res) + list(self.ckt.caps)}
        self.base_dir = '.'

    def names_on(self, nets) -> List[str]:
        ctx = self.ctx
        if self.mode == 'reduced':
            out = []
            for n in nets:
                out += [e for e in ctx.net_elements(n) if e not in out]
            return out
        pg = self.ckt
        up = {n.upper() for n in nets}
        ins = lambda node: (pg.net_of(node) or node).upper() in up
        out = [r.name for r in pg.res if ins(r.n1)]
        return out + [c.name for c in pg.caps if (ins(c.n1) or (c.coupling and ins(c.n2)))]

    def contrib_of(self, n):
        ctx = self.ctx
        if self.mode in ('reduced', 'pi'):
            kind, val, contrib = ctx.contributors(n) if self.mode == 'reduced' else ctx.pi_contributors(n)
            return kind, val, [(o, w, (lay,) if kind == 'R' else _layers_of(lay)) for o, w, lay in contrib]
        pv, pg = self.pv, self.ckt
        e = pv.res.get(n)
        if e is not None:
            return 'R', e.value, [(o, w, (ctx.orig_r[o].layer,) if o in ctx.orig_r else ('?',))
                                  for o, w in pg.prov.get(n, [])]
        c = pv.caps[n]
        return ('Cc' if c.coupling else 'C'), c.value, [
            (o, w, tuple(ctx.orig_c[o].layers) if o in ctx.orig_c else ('?',)) for o, w in pg.prov.get(n, [])]

    def simulate(self, variants, wd: Path):
        """the unchanged base is written and simulated in one shared folder per level
        (<event>/whatif/_base_<level>/): identical netlist -> the simulator cache skips the run on later calls"""
        import shutil
        ctx = self.ctx
        pairs, simdirs = [], {}
        wd.mkdir(parents=True, exist_ok=True)              # also when the drawings failed before creating it
        level = {'polygon': 'polygon', 'pi': f'pi_tol{ctx.tol}'}.get(self.mode, f'tol{ctx.tol}')
        shared = wd.parent / f'_base_{level}'
        for tag, new, dev_new, ins in variants:
            changed = bool(new or dev_new or ins)
            ck = copy.deepcopy(self.ckt) if changed else self.ckt
            if changed:
                for e in list(ck.res) + list(ck.caps):
                    e.value = new.get(e.name, e.value)
                _with_devices(ck, dev_new)
                if ins:
                    from . import insert as INS
                    INS.apply(ck, ins, ctx.cinfo, self.base_dir)
            path = wd / f'{tag}.sp'
            if not changed:
                shared.mkdir(parents=True, exist_ok=True)
                path = shared / 'base.sp'
                simdirs[tag] = shared / 'sim'
            if self.mode in ('polygon', 'pi') or getattr(ctx, 'block', False):     # block: flat, drop-in port order
                from .emit import spice
                nodes_by_net = {}
                for n, nd in ck.nodes.items():
                    nodes_by_net.setdefault(nd.net, n)
                title = f'{ctx.ev.name} {self.mode} level, {tag}'
                if self.mode == 'polygon' and getattr(ctx, 'stream', False) and getattr(ctx, 'block', False):
                    # stream: the run's polygon netlist, changed line by line (the level is not in memory)
                    from . import stream as STM
                    base_nl = Path(ctx.cfg['output_dir']) / 'polygon' / f'{ctx.ckt.name}_polygon.sp'
                    if not base_nl.is_file():
                        raise SystemExit(f'what-if on the polygon level with reduce.engine stream needs the polygon '
                                         f'netlist of the run ({base_nl}): run with levels.polygon.netlist: true')
                    nl = _write_if_changed(lambda p: shutil.copyfile(base_nl, p), path) if not changed \
                        else STM.write_polygon_variant(base_nl, ck, self.ckt, path)
                else:
                    nl = _write_if_changed(lambda p: spice.write(ck, p, title=title), path) if not changed \
                        else spice.write(ck, path, title=title)
                pairs.append((tag, nl, _init_nodes(ctx, nodes_by_net)))
            else:
                from .emit import readable
                nmap: dict = {}
                w = lambda p: readable.write(ck, p, sel=ctx.sel, event=ctx.ev, toggling=ctx.tog, cdl=ctx.cinfo,
                                             node_map=nmap)
                nl = _write_if_changed(w, path) if not changed else w(path)
                pairs.append((tag, nl, _init_nodes(ctx, nmap)))
            if not changed:
                shutil.copyfile(nl, wd / f'{tag}.sp')          # the call folder keeps its own copy of every netlist
        return _simulate(ctx, pairs, wd, simdirs)


# ------------------------------------------------------------------ output
def _table(names, old, new, why, show_all):
    from . import report
    print(f"  {'element':34s} {'old':>14s} {'new':>14s} {'change':>8s}  rule")
    rows = []
    for n in names:
        o, w = old[n], new.get(n, old[n])
        if n not in new and not show_all:
            continue
        u = (lambda v: f'{v:.2f} ohm') if n.startswith('R') else (lambda v: f'{v * 1e15:.4f} fF')
        ch = f'{100 * (w - o) / o if o else 0:+.2f}%'
        print(f"  {n:34s} {u(o):>14s} {u(w):>14s} {ch:>8s}  {', '.join(why.get(n, []))}")
        rows.append([n, u(o), u(w), ch, ', '.join(why.get(n, []))])
    print(f'  changed {len(new)} of {len(names)} elements in scope' + ('' if show_all else ' (the page lists the changed ones)'))
    report.table(f'R/C elements changed: {len(new)} of {len(names)} in scope', ['element', 'old', 'new', 'change', 'rule'],
                 rows)


def _dev_table(rows, explicit, spec):
    from . import report
    print(f"  {'MOSFET':24s} {'model':10s} {'param':10s} {'old':>8s} {'new':>8s}  rule")
    for r in rows:
        print(f'  {r[0]:24s} {r[1]:10s} {r[2]:10s} {r[3]:>8s} {r[4]:>8s}  {r[5]}')
    ndev = len({r[0] for r in rows})
    print(f'  MOSFETs changed: {ndev}; outside the scope: {len(explicit)}'
          + (f" ({', '.join(explicit[:4])}: named explicitly)" if explicit else ''))
    resized = sorted({r[2] for r in rows} & RESIZE)
    nt = ''
    if resized:
        nt = (f'{"/".join(resized)} resize the transistor: its own model caps follow, but the extracted parasitics '
              'around it stay as drawn (approximation).')
        print('  note: ' + nt)
    report.table(f'MOSFET parameters changed: {ndev} devices', ['device', 'model', 'param', 'old', 'new', 'rule'],
                 rows, nt)


_BLOCK_UNITS = [False]       # set by main: block-mode measures are raw values (s, V, C ...), not ps


def _block_waves(ctx, lv, units, wd: Path) -> dict:
    """block what-if: one row per scope net and output port (and the first input that moves), base (blue) and
    what-if (orange, dashed) from the two runs of your testbench -> waves_compare.svg; scope nets that stay put"""
    from html import escape
    from .emit import waves as W
    from .sim import psf, spectre
    level = {'polygon': 'polygon', 'pi': f'pi_tol{ctx.tol}'}.get(lv.mode, f'tol{ctx.tol}')   # as _base_ is named
    dirs = [wd.parent / f'_base_{level}' / 'sim', wd / 'whatif']
    raws = []
    for d in dirs:
        r = spectre.tran_file(d)                         # the newest result (an old one may sit beside it)
        if r is None:
            return {}
        raws.append(r)
    from .block import MAX_WAVE_BYTES
    if any(r.stat().st_size > MAX_WAVE_BYTES for r in raws):
        print('  waveform comparison skipped: the waveform files are over 1 GB (save fewer nets in the testbench)')
        return {}
    names = [set(psf.signal_names(r)) for r in raws]
    both = names[0] & names[1]
    ck = lv.ckt
    ports = list(ck.ports)
    scope = []
    for u in units:
        for n in u.get('nets') or []:
            if n not in scope:
                scope.append(n)
    scope = scope[:4]
    sup = {s.upper() for s in (ctx.ev.supplies or {})}
    srcs = [p for p in getattr(ctx.ev, 'sources', []) if p in both]
    outs = [p for p in ctx.ev.outputs if p in both and p not in scope][:6]
    pre = None
    for x in sorted(both):
        if '.' in x:
            head, tail = x.split('.', 1)
            if tail in ck.nodes:
                pre = head + '.'
                break

    def key(net):
        if net in ports:
            return net if net in both else None
        if pre is None:
            return None
        devs = {d.name for d in ck.devices}
        nd = W._save_node(ck, net, devs)
        cand = ([nd] if nd else []) + list(ck.nets[net].nodes if net in ck.nets else [])
        return next((pre + c for c in cand if pre + c in both), None)
    rows = [(n, key(n), 'scope') for n in scope] + [(p, p, 'output') for p in outs]
    rows = [r for r in rows if r[1]]
    keep = {k for _, k, _ in rows} | set(srcs)
    wb, ww = psf.read_tran(raws[0], keep), psf.read_tran(raws[1], keep)
    keep = {k for k in keep if k in wb and k in ww}       # traces read_tran dropped (non-numeric values): not drawn
    rows = [r for r in rows if r[1] in keep]
    srcs = [x for x in srcs if x in keep]
    if 'time' not in wb or 'time' not in ww:
        return {}
    tb, tw = wb['time'], ww['time']
    allv = [v for k in keep for v in wb[k]]
    lo, hi = min(allv + [0.0]), max(allv) if allv else 1.0
    mid, sw = (lo + hi) / 2, (hi - lo) or 1.0
    x_src = sorted((W._crossings(tb, wb[p], mid)[0][0], p) for p in srcs if W._crossings(tb, wb[p], mid))
    if x_src:
        rows.insert(0, (x_src[0][1], x_src[0][1], 'input'))
    static, stxt, info = [], [], []
    for n, k, kind in rows:
        vb, vw = wb[k], ww[k]
        moving = (max(vb) - min(vb)) > 0.1 * sw
        xb = [x for x, _ in W._crossings(tb, vb, mid) if x > tb[0]]
        xw = [x for x, _ in W._crossings(tw, vw, mid) if x > tw[0]]
        if kind == 'scope' and not moving:
            static.append(n)
            stxt.append(f'{n} stays at {sum(vb) / len(vb):.2f} V')
        info.append((n, k, kind, moving, xb, xw))
    xs = [x for _, _, _, m, xb, xw in info if m for x in xb + xw]
    t0, t1 = (min(xs) - 150e-12, max(xs) + 200e-12) if xs else (tb[0], tb[-1])
    t0, t1 = max(t0, tb[0]), min(t1, tb[-1])
    lab_w, plot_w, num_w, row_h, top = 190, 620, 300, 46, 64
    Wd, H = lab_w + plot_w + num_w + 20, top + row_h * len(info) + 34
    X = lambda x: lab_w + (x - t0) / ((t1 - t0) or 1) * plot_w
    BLUE, ORANGE, INK, MUTE, GRID = W.BLUE, W.ORANGE, W.INK, W.MUTE, W.GRID
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{Wd}" height="{H}" viewBox="0 0 {Wd} {H}" {W.FONT}>',
         f'<rect width="{Wd}" height="{H}" fill="#fff"/>',
         f'<text x="10" y="20" font-size="14" font-weight="700" fill="{INK}">what-if at the {lv.mode} level: '
         f'your testbench, base vs what-if</text>',
         f'<text x="10" y="38" font-size="11" fill="{MUTE}">blue = base, orange dashed = what-if · rows: the first input '
         f'that moves, the changed (scope) nets, the outputs · right: 50 % crossings, base -> what-if</text>']
    span = t1 - t0
    tick = next((s_ for s_ in (5e-12, 10e-12, 20e-12, 50e-12, 100e-12, 200e-12, 500e-12, 1e-9, 2e-9, 5e-9, 10e-9,
                               20e-9, 50e-9, 100e-9) if span / s_ <= 10), span / 10)
    k0 = int(t0 / tick)
    while k0 * tick <= t1:
        x = k0 * tick
        k0 += 1
        if x < t0:
            continue
        o.append(f'<line x1="{X(x):.1f}" y1="{top - 6}" x2="{X(x):.1f}" y2="{H - 28}" stroke="{GRID}"/>')
        o.append(f'<text x="{X(x):.1f}" y="{H - 12}" font-size="10" fill="{MUTE}" text-anchor="middle">'
                 f'{x * 1e9:.3g} ns</text>')
    for i, (n, k, kind, moving, xb, xw) in enumerate(info):
        y0 = top + i * row_h
        Y = lambda v, y0=y0: y0 + row_h - 7 - (v - lo) / sw * (row_h - 14)
        if i % 2:
            o.append(f'<rect x="0" y="{y0}" width="{Wd}" height="{row_h}" fill="#f7f8fa"/>')
        col = '#c0392b' if kind == 'scope' else INK
        o.append(f'<text x="10" y="{y0 + row_h / 2}" font-size="12" font-weight="700" fill="{col}">{escape(n)}</text>')
        o.append(f'<text x="10" y="{y0 + row_h / 2 + 14}" font-size="10" fill="{MUTE}">'
                 f'{"changed net" if kind == "scope" else kind}</text>')
        o.append(f'<polyline points="{W._poly(tb, wb[k], t0, t1, X, Y)}" fill="none" stroke="{BLUE}" stroke-width="2"/>')
        o.append(f'<polyline points="{W._poly(tw, ww[k], t0, t1, X, Y)}" fill="none" stroke="{ORANGE}" '
                 f'stroke-width="2" stroke-dasharray="6 4"/>')
        if not moving:
            txt, c2 = f'does not switch (stays at {sum(wb[k]) / len(wb[k]):.2f} V)', '#c0392b' if kind == 'scope' else MUTE
        else:
            a = [x for x in xb if t0 <= x <= t1][:1]
            b = [x for x in xw if t0 <= x <= t1][:1]
            if a and b:
                txt, c2 = f'{a[0] * 1e9:.4f} -> {b[0] * 1e9:.4f} ns ({(b[0] - a[0]) * 1e12:+.2f} ps)', INK
            else:
                txt, c2 = ('no 50 % crossing in the what-if' if a else 'no 50 % crossing in the window'), MUTE
        o.append(f'<text x="{lab_w + plot_w + 10}" y="{y0 + row_h / 2 + 4}" font-size="11" fill="{c2}">'
                 f'{escape(txt)}</text>')
    o.append('</svg>')
    f = wd / 'waves_compare.svg'
    f.write_text('\n'.join(o))
    return dict(svg=str(f), static=static, static_txt=stxt)


def _report_sim(res, label, record='main', why=''):
    from . import report
    print(f'  simulated ({label}, same stimulus):')
    rows = []
    pcs = {}
    blk = _BLOCK_UNITS[0]
    from .report import _si
    fv = (lambda v: 'failed' if v is None else _si(v)) if blk else \
        (lambda v: 'failed' if v is None else f'{v:.2f} ps')
    failed = {}
    import math
    for k in res['base']:
        b, w = res['base'][k], res['whatif'].get(k)
        b = None if isinstance(b, float) and not math.isfinite(b) else b    # event mode: NaN = no crossing
        w = None if isinstance(w, float) and not math.isfinite(w) else w
        if b is None or w is None:
            side = 'the what-if' if b is not None else 'the original'
            why_k = (_fail_reason(k, 'whatif' if b is not None else 'base') if blk else
                     f'no 50 % crossing in {side} (the change stops this edge, or it leaves the window)') \
                or 'measure failed'
            failed[k] = [b, why_k]
            print(f'    {k:22s} {fv(b):>9s} -> {fv(w):>9s}  ({why_k})')
            rows.append([k, fv(b), fv(w), f'failed: {why_k}'])
            continue
        pc = 100 * (w - b) / abs(b) if b else 0.0
        pcs[k] = pc
        print(f'    {k:22s} {fv(b):>9s} -> {fv(w):>9s}  ({pc:+.2f}%)' if blk else
              f'    {k:22s} {b:9.2f} -> {w:9.2f} ps  ({pc:+.2f}%)')
        rows.append([k, fv(b), fv(w), f'{pc:+.2f}%'])      # every metric, a zero change too
    report.table(f'Simulation: {label}', ['measure (your testbench)' if blk else 'metric', 'base', 'what-if', 'change'], rows,
                 'every metric is listed; 0.00 % = no change at this resolution')
    if report.REC is not None and record == 'main':
        report.REC.metrics = {k: (res['base'][k], res['whatif'][k]) for k in pcs}
        if failed:                                       # kept apart: metrics are (base, new) numbers only
            report.REC.extra['failed'] = failed
        fh = ''
        if failed:                                       # first: a change that stops an edge is the main result
            import re as _re
            nodes = sorted({m.group(1) for v in failed.values() for m in [_re.match(r'(\S+) never crosses', v[1] or '')] if m})
            fh = (f"{len(failed)} measure{'s' if len(failed) > 1 else ''} failed in the what-if"
                  + (f" ({', '.join(nodes[:3])} never switch{'es' if len(nodes) == 1 else ''})" if nodes else '') + '; ')
        delays = [k for k in pcs if 'delay' in k] or list(pcs)
        if not delays:
            report.REC.headline = fh + 'every measure failed' if not fh else fh.rstrip('; ')
            return
        k1 = max(delays, key=lambda k: abs(pcs[k]))
        if blk:
            k1 = max(pcs, key=lambda k: abs(pcs[k]))
            if abs(pcs[k1]) < 0.01:
                report.REC.headline = (fh + (f'every other measure unchanged (+0.00%, {len(pcs)} measures)' if fh else
                                             f'every measure unchanged (+0.00%, {len(pcs)} measures)')
                                       + (f'; {why}' if why else ''))
                if why:
                    print(f'  note: {why}')
                    report.note(why)
                return
        h = (f"{k1} {fv(res['base'][k1])} -> {fv(res['whatif'][k1])} ({pcs[k1]:+.2f}%)" if blk else
             f"{k1} {res['base'][k1]:.2f} -> {res['whatif'][k1]:.2f} ps ({pcs[k1]:+.2f}%)")
        slews = [k for k in pcs if 'slew' in k]
        if slews:
            k2 = max(slews, key=lambda k: abs(pcs[k]))
            h += f'; largest slew change {k2} {pcs[k2]:+.2f}%'
        report.REC.headline = fh + h
    elif report.REC is not None and record == 'full':
        report.REC.headline += '; full DSPF: ' + ', '.join(
            f'{k} {pcs[k]:+.2f}%' for k in list(pcs)[:2])


def _report_each(res, units):
    from . import report
    import math
    ok = lambda v: v is not None and not (isinstance(v, float) and not math.isfinite(v))
    keys = [k for k in res['base'] if k.endswith('delay_ps')] or list(res['base'])
    keys = [k for k in keys if ok(res['base'][k]) and res['base'][k]]          # no base value: nothing to compare
    pc = lambda t, m: (100 * (res[t][m] - res['base'][m]) / res['base'][m]) if ok(res[t].get(m)) else None
    moved = lambda m: any(pc(t, m) is None or abs(pc(t, m)) > 1e-2 for t in res if t != 'base')
    keys = [m for m in keys if moved(m)] or keys[:2]
    print('  each scope unit alone (delay change vs base):')
    head = ['unit'] + keys
    fmt = lambda v: 'failed' if v is None else f'{v:+.3f}%'            # a measure that failed: said, not dropped
    rows = []
    for k, u in enumerate(units, 1):
        rows.append([u['label']] + [fmt(pc(f'each{k}', m)) for m in keys])
    sums = [[pc(f'each{k}', m) for k in range(1, len(units) + 1)] for m in keys]
    rows.append(['sum of units'] + [fmt(None if any(v is None for v in xs) else sum(xs)) for xs in sums])
    rows.append(['all together'] + [fmt(pc('whatif', m)) for m in keys])
    for r in rows:
        print('    ' + f'{r[0]:28s} ' + '  '.join(f'{m.replace("_ps", "")} {v}' for m, v in zip(keys, r[1:])))
    report.table('Each unit alone vs all together', head, rows,
                 'a gap between "sum of units" and "all together" means the changes interact')
