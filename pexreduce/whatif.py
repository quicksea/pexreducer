"""pexreduce whatif: local R/C and MOSFET changes at the reduced or the polygon level, optionally re-simulated.

Scope (CLI or `scope:` in the file; lists allowed, mixed, a net named twice counts once):
  --stage 2 3   --inst XRB1 XWN41   --net RDEC_CLK1   --scope path
  stage K = the net after the K-th path cell (explain --list); inst I = the net(s) driven by instance I.
  For MOSFET changes a stage means its driver cell; an instance means all devices of that cell.
  Every rule may carry its own scope (YAML). Nothing outside the declared scopes changes; the output checks this.

R/C changes:
  scale: layer factors, e.g. M4.R=0.8 M3.C=1.2. Optional `elements` restricts a rule to those elements (a layer
         change inside one reduced element, via its provenance).
  set:   element values: NAME=VALUE (ohm / F, SPICE suffixes ok) or NAME*F (a factor). Applied after scaling.
MOSFET changes (BSIM-CMG instance parameters; same devices at both levels):
  NFIN (fins per finger), NF (fingers), M (multiplier), DELVTRAND (V; positive lowers |Vt| in ASAP7 BSIM-CMG v107,
  check the sign for your PDK), IDS0MULT (drain-current multiplier), U0MULT (mobility multiplier).
  Values: V (absolute), *F (factor), +D (added; +-0.02 subtracts). NFIN/NF/M resize the transistor: its extracted
  parasitics stay as drawn (reported as an approximation).
  CLI: --dev [PATTERN.]PARAM=V ...   PATTERN = device name inside the cell (MM0, MM0*, default all) or a full
       name with the instance (XOB1/MM0@2: explicit, overrides the scope); --dev-type nmos|pmos; --dev-out (only
       devices whose drain/source sits on the stage's output net).
Netlist insertion (R/C subckt from a .sp or CDL file, flattened; see pexreduce/insert.py):
  insert: [{file: par.sp, subckt: par_rc, between: [QN1:drv, XOB1.A]},                 # parallel path
           {file: ser.sp, series: {element: R_QN1_M3_0, end: 2}},                       # series at an element end
           {file: ser.sp, series: {node: QN1:62, move: [R_QN1_Gate_1_0]}}]              # split a node
  CLI: --insert FILE[:SUBCKT]@NODE1,NODE2   --insert-series FILE[:SUBCKT]@ELEMENT[#END]
  Polygon level: any node / shape (accurate). Reduced level: driver and receiver-pin nodes only.
Options: --sim (base vs what-if), --each (also each scope unit / insert alone: splits the delay change),
         --full (MOSFET changes and inserts only, no R/C value changes: also simulate the full DSPF with them;
         slow, off by default; inserts must use DSPF node / element names, i.e. polygon-level names).

YAML example:
  mode: polygon                                   # reduced | polygon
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
"""
from __future__ import annotations
import copy
import fnmatch
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .ir import spice_value

DEV_PARAMS = {             # name -> (default when absent, kind)
    'NFIN': (None, 'int'), 'NF': (1, 'int'), 'M': (1, 'pos'),
    'DELVTRAND': (0.0, 'any'), 'IDS0MULT': (1.0, 'pos'), 'U0MULT': (1.0, 'pos'),
}
RESIZE = {'NFIN', 'NF', 'M'}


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
                             f'{", ".join(DEV_PARAMS)} (Spectre ignores unknown names with only a warning)')
        sets[P] = _parse_dev_value(P, v)
    if not sets:
        raise SystemExit(f'{where}: no parameter to set')
    typ = r.get('type')
    if typ and str(typ).lower() not in ('nmos', 'pmos'):
        raise SystemExit(f'{where}: type must be nmos or pmos')
    return dict(match=str(r.get('match') or '*'), type=str(typ).lower() if typ else None, model=r.get('model'),
                output_only=bool(r.get('output_only')), set=sets,
                scope=norm_scope(r['scope']) if r.get('scope') else None)


def build_spec(args) -> dict:
    spec = {}
    if getattr(args, 'changes', None):
        import yaml
        spec = yaml.safe_load(Path(args.changes).read_text()) or {}
    rules = []
    for r in spec.get('scale') or []:
        rules.append(dict(layers=_parse_scale_items([r.get('layers', {})]), elements=r.get('elements'),
                          scope=norm_scope(r['scope']) if r.get('scope') else None))
    if args.scale:
        rules.append(dict(layers=_parse_scale_items(args.scale), elements=list(args.element) if args.element else None,
                          scope=None))
    sets = {}
    for k, v in (spec.get('set') or {}).items():
        sets[str(k)] = _parse_set_value(v)
    for item in args.set or []:
        if '=' in item:
            k, v = item.split('=', 1)
        elif '*' in item:
            k, v = item.split('*', 1)
            v = '*' + v
        else:
            raise SystemExit(f'--set {item}: use NAME=VALUE or NAME*FACTOR')
        sets[k] = _parse_set_value(v)
    devs = [_dev_rule(r, f'devices[{k}]') for k, r in enumerate(spec.get('devices') or [])]
    from . import insert as INS
    inserts = [dict(x) for x in (spec.get('insert') or [])]
    inserts += INS.parse_cli(getattr(args, 'insert', None)) + INS.parse_cli(getattr(args, 'insert_series', None), True)
    cli_dev = {}
    for item in getattr(args, 'dev', None) or []:
        if '=' not in item:
            raise SystemExit(f'--dev {item}: use [PATTERN.]PARAM=VALUE')
        k, v = item.split('=', 1)
        pat, P = k.rsplit('.', 1) if '.' in k else ('*', k)
        cli_dev.setdefault(pat, {})[P] = v
    for pat, st in cli_dev.items():
        devs.append(_dev_rule(dict(match=pat, type=getattr(args, 'dev_type', None),
                                   output_only=getattr(args, 'dev_out', False), set=st), f'--dev {pat}'))
    scope = norm_scope(spec.get('scope'))
    cli = norm_scope(dict(stage=args.stage, inst=getattr(args, 'inst', None), net=args.net,
                          path=getattr(args, 'scope', None) == 'path'))
    if not _empty(cli):
        scope = cli
    mode = args.mode or spec.get('mode') or 'reduced'
    if not rules and not sets and not devs and not inserts:
        raise SystemExit('whatif: nothing to change (give --scale, --set, --dev, --insert or --changes FILE)')
    if _empty(scope) and (any(r['scope'] is None for r in rules) or any(d['scope'] is None for d in devs)
                          or (not rules and not devs and not inserts)):
        raise SystemExit('whatif: give a scope: --stage K.., --inst I.., --net N.. or --scope path '
                         '(or scope: in the file, or a scope on every rule)')
    base_dir = str(Path(args.changes).parent) if getattr(args, 'changes', None) else '.'
    return dict(mode=mode, scope=scope, rules=rules, set=sets, devices=devs, insert=inserts, base_dir=base_dir,
                sim=bool(args.sim or spec.get('sim')), each=bool(getattr(args, 'each', False) or spec.get('each')),
                full=bool(getattr(args, 'full', False) or spec.get('full')))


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
        parts.append(f"insert {Path(i['file']).name}" + (f":{i['subckt']}" if i.get('subckt') else '')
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
    for k, v in d.params.items():
        if k.upper() == P:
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
                new.setdefault(d.name, {})[key or P.lower()] = _fmt(P, val)
                rows.append([did, d.model, P, f'{_fmt(P, cur)} (default)' if old is None else _fmt(P, old),
                             _fmt(P, val), f'dev#{k + 1}'])
        if not hit:
            raise SystemExit(f"devices[{k}] {r['match']}: matches no MOSFET in its scope "
                             f"({', '.join(sorted(insts)) or 'no cell'})")
    return new, rows, sorted(set(explicit))


def _with_devices(ckt, dev_new):
    for d in ckt.devices:
        for k, v in dev_new.get(d.name, {}).items():
            d.params[k] = v


def full_with_devices(ctx, dev_new, path: Path, inserts=None, base_dir='.') -> Path:
    """copy of the full DSPF with the device lines changed (parameters replaced or appended) and inserts added"""
    lines = Path(ctx.dspf_path).read_text(errors='replace').splitlines()
    todo = dict(dev_new)
    i = 0
    while i < len(lines) and todo:
        tok = lines[i].split(None, 1)[0] if lines[i].strip() else ''
        if tok in todo:
            j = i + 1
            while j < len(lines) and lines[j].startswith('+'):
                j += 1
            for k, v in todo.pop(tok).items():
                pat = re.compile(rf'(?i)(\s){re.escape(k)}\s*=\s*\S+')
                for m in range(i, j):
                    if pat.search(lines[m]):
                        lines[m] = pat.sub(rf'\g<1>{k}={v}', lines[m], count=1)
                        break
                else:
                    lines[i] += f' {k}={v}'
            i = j
            continue
        i += 1
    if todo:
        raise SystemExit(f'--full: device line(s) not found in the DSPF: {", ".join(list(todo)[:4])}')
    if inserts:
        from . import insert as INS
        lines = INS.full_text(lines, ctx.ckt, inserts, ctx.cinfo, base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(lines) + '\n')
    return path


# ------------------------------------------------------------------ simulation
def _init_nodes(ctx, nodes_by_net: Dict[str, str]):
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
    saves = [ctx.ev.trigger_pin] + [x for o in ctx.sel.outputs for x in (o, o + '_far')]
    simdirs = simdirs or {}

    def one(p):
        tag, nl, ini = p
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


def _write_if_changed(write, path: Path):
    """write(tmp) -> netlist; keep the existing file (and its time stamp) when the content is the same, so the
    simulator cache (key: deck + include files' size and time) recognises an unchanged base"""
    tmp = path.with_name(path.name + '.new')
    write(tmp)
    if path.exists() and path.read_bytes() == tmp.read_bytes():
        tmp.unlink()
    else:
        tmp.replace(path)
    return path


# ------------------------------------------------------------------ main
def main(args) -> int:
    from .explain import Context
    from . import report
    spec = build_spec(args)
    if getattr(args, 'exact', False):
        from .explain import whatif as exact
        for k in ('stage', 'inst', 'net'):
            v = getattr(args, k, None)
            if isinstance(v, list):
                if len(v) > 1:
                    raise SystemExit('--exact: one stage / inst / net at a time')
                setattr(args, k, v[0])
        return exact(args)
    ctx = Context(args.config, args.event, args.tol)
    ctx.show_all = bool(getattr(args, 'all', False))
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
    import time as _time
    wd = Path(ctx.cfg['output_dir']) / ctx.ev.name / 'whatif' / \
        f"{_time.strftime('%Y%m%d_%H%M%S')}_{spec['mode']}_{tag}"      # one folder per call: pages keep their files
    k = 2
    while wd.exists():
        wd = wd.with_name(wd.name.split('~')[0] + f'~{k}'); k += 1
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
                print('  --each: only one scope unit / insert; nothing to split')
            else:
                for k, (u, n_, d_, i_) in enumerate(parts, 1):
                    variants.append((f'each{k}', n_, d_, i_))
                    each_units.append(u)
        res = lv.simulate(variants, wd)
        _report_sim(res, f"{spec['mode']} netlists")
        if len(each_units) >= 2:
            _report_each(res, each_units)
        if spec['full']:
            if new:
                print('  --full skipped: the change list has R/C value changes; the full DSPF only takes MOSFET '
                      'changes and inserts')
                report.note('--full skipped: R/C value changes cannot be applied to the full DSPF')
            elif not dev_new and not ins:
                print('  --full: no MOSFET change or insert')
            else:
                fwd = wd / 'full'
                fnl = full_with_devices(ctx, dev_new, fwd / 'full_whatif.dspf', ins, spec['base_dir'])
                from . import init as INIT
                ini = []
                if ctx.ev.init:
                    nets_i, _ = INIT.resolve(ctx.ckt, ctx.ev.init, ctx.ev.supplies)
                    ini = [(INIT.dspf_node(ctx.ckt, n), ctx.ev.level(v)) for n, v in nets_i.items()]
                fr = _simulate(ctx, [('base', ctx.dspf_path, ini), ('whatif', fnl, ini)], fwd)
                _report_sim(fr, 'FULL DSPF, same MOSFET changes / inserts (reference)', record='full')
                print(f'  full DSPF with the changes: {fnl}')
        print(f'  netlists: {wd}/base.sp, {wd}/whatif.sp')
    return 0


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
        else:
            self.ckt = ctx.red
        self.old = {e.name: e.value for e in list(self.ckt.res) + list(self.ckt.caps)}
        self.base_dir = '.'

    def names_on(self, nets) -> List[str]:
        ctx = self.ctx
        if self.mode != 'polygon':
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
        if self.mode != 'polygon':
            kind, val, contrib = ctx.contributors(n)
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
        level = 'polygon' if self.mode == 'polygon' else f'tol{ctx.tol}'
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
            if self.mode == 'polygon':
                from .emit import spice
                nodes_by_net = {}
                for n, nd in ck.nodes.items():
                    nodes_by_net.setdefault(nd.net, n)
                title = f'{ctx.ev.name} polygon level, {tag}'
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
    print(f'  changed {len(new)} of {len(names)} elements in scope' + ('' if show_all else ' (--all lists the rest)'))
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


def _report_sim(res, label, record='main'):
    from . import report
    print(f'  simulated ({label}, same stimulus):')
    rows, hidden = [], 0
    pcs = {}
    for k in res['base']:
        b, w = res['base'][k], res['whatif'][k]
        pc = 100 * (w - b) / b if b else 0.0
        pcs[k] = pc
        print(f'    {k:22s} {b:9.2f} -> {w:9.2f} ps  ({pc:+.2f}%)')
        if abs(pc) >= 0.01:
            rows.append([k, f'{b:.2f} ps', f'{w:.2f} ps', f'{pc:+.2f}%'])
        else:
            hidden += 1
    report.table(f'Simulation: {label}', ['metric', 'base', 'what-if', 'change'], rows,
                 f'{hidden} metrics changed by less than 0.01% (not listed; see the console output)' if hidden else '')
    if report.REC is not None and record == 'main':
        report.REC.metrics = {k: (res['base'][k], res['whatif'][k]) for k in res['base']}
        delays = [k for k in pcs if 'delay' in k] or list(pcs)
        k1 = max(delays, key=lambda k: abs(pcs[k]))
        h = f"{k1} {res['base'][k1]:.2f} -> {res['whatif'][k1]:.2f} ps ({pcs[k1]:+.2f}%)"
        slews = [k for k in pcs if 'slew' in k]
        if slews:
            k2 = max(slews, key=lambda k: abs(pcs[k]))
            h += f'; largest slew change {k2} {pcs[k2]:+.2f}%'
        report.REC.headline = h
    elif report.REC is not None and record == 'full':
        report.REC.headline += '; full DSPF: ' + ', '.join(
            f'{k} {100 * (res["whatif"][k] - res["base"][k]) / res["base"][k]:+.2f}%'
            for k in list(res['base'])[:2])


def _report_each(res, units):
    from . import report
    keys = [k for k in res['base'] if k.endswith('delay_ps')] or list(res['base'])
    moved = lambda m: any(abs(res[t][m] - res['base'][m]) > 1e-4 * abs(res['base'][m])
                          for t in res if t != 'base')
    keys = [m for m in keys if moved(m)] or keys[:2]
    print('  each scope unit alone (delay change vs base):')
    head = ['unit'] + keys
    rows = []
    for k, u in enumerate(units, 1):
        r = res[f'each{k}']
        rows.append([u['label']] + [f'{100 * (r[m] - res["base"][m]) / res["base"][m]:+.3f}%' for m in keys])
    rows.append(['sum of units'] + [f'{sum(100 * (res[f"each{k}"][m] - res["base"][m]) / res["base"][m] for k in range(1, len(units) + 1)):+.3f}%' for m in keys])
    rows.append(['all together'] + [f'{100 * (res["whatif"][m] - res["base"][m]) / res["base"][m]:+.3f}%' for m in keys])
    for r in rows:
        print('    ' + f'{r[0]:28s} ' + '  '.join(f'{m.replace("_ps", "")} {v}' for m, v in zip(keys, r[1:])))
    report.table('Each unit alone vs all together', head, rows,
                 'a gap between "sum of units" and "all together" means the changes interact')
