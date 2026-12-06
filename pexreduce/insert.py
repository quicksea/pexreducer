# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""whatif netlist insertion: add a small R/C subckt (SPICE .sp or CDL) in parallel between two nodes, or in series
at one end of an element / by splitting a node. The subckt is flattened into plain R and C elements, so every
writer (reduced, polygon, full DSPF) handles it; only R and C are accepted.

Spec (YAML `insert:` list of the change file); the subckt is inline (`netlist:`, preferred) or a `file:`:
  {between: [QN1:drv, XOB1.A], netlist: ".subckt pi a b\nR1 a b 200\nC1 a 0 2.5f\nC2 b 0 2.5f\n.ends"}
      (in YAML write it as a block:  netlist: |  then the SPICE lines indented below)
  {file: extra.sp, subckt: par_rc, between: [QN1:drv, XOB1.A]}              # parallel; ports in subckt order
  {file: ser.sp,   subckt: ser50,  series: {element: R_QN1_M3_0, end: 2}}   # series at end 2 of an element
  {file: ser.sp,   series: {element: R_QN1_M3_0, end: "QN1:62"}}          # end = the element's end at that node
  {file: ser.sp,   subckt: ser50,  series: {node: QN1:62, move: [R_QN1_Gate_1_0, R_QN1_Gate_1_2]}}   # split a node
  optional: values: {R1: 50, C1: 1f}  (override element values in the subckt), name: PREFIX (default INS<k>)
  Series: subckt port 1 goes to the element side (new node), port 2 stays on the original node.
Node names: as printed by explain (polygon: QN1:62, XOB1/MM0:g; reduced: QN1:drv, QN1:XOB1), or aliases:
  NET:drv  (driver node; polygon: the first driver terminal)   INST.PIN (where the net of INST's pin PIN touches
  INST; polygon: its first device terminal)   0 / GND (ground).
Full DSPF (full: true, off by default): only DSPF/polygon node names and original DSPF element names exist there.
"""
from __future__ import annotations
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .ir import Cap, Node, Res, spice_value


# ------------------------------------------------------------------ subckt file
def load_subckt(path, name: Optional[str] = None) -> dict:
    """-> {name, ports, elems: [(kind, ename, a, b, value)]}"""
    return parse_subckt(Path(path).read_text(errors='replace'), name, str(path))


def source(ins: dict, base_dir='.', k: int = 0) -> Tuple[Path, dict]:
    """the subckt of one insert entry: inline `netlist:` text (path 'inline') or a `file:` -> (path, sub)"""
    if ins.get('netlist'):
        where = f'insert#{k} netlist' if k else 'insert netlist'
        return Path('inline'), parse_subckt(str(ins['netlist']), ins.get('subckt'), where)
    f = Path(ins['file'])
    if not f.is_absolute() and not f.exists():
        f = Path(base_dir) / f
    return f, load_subckt(f, ins.get('subckt'))


def parse_subckt(text: str, name: Optional[str] = None, path: str = 'netlist') -> dict:
    raw = text.splitlines()
    lines: List[str] = []
    for ln in raw:
        s = ln.split('$')[0].split(';')[0].rstrip()          # CDL $-comments, ; comments
        if not s.strip() or s.lstrip().startswith('*'):
            continue
        if s.lstrip().startswith('+') and lines:
            lines[-1] += ' ' + s.lstrip()[1:]
        else:
            lines.append(s.strip())
    subs: Dict[str, dict] = {}
    cur = None
    for s in lines:
        tok = s.split()
        head = tok[0].lower()
        if head == '.subckt':
            ports = [t for t in tok[2:] if '=' not in t and t != '/']
            cur = dict(name=tok[1], ports=ports, elems=[], other=[])
            subs[tok[1].upper()] = cur
        elif head == '.ends':
            cur = None
        elif cur is not None:
            k = tok[0][0].upper()
            if k in 'RC' and len(tok) >= 4:
                val = None
                for t in tok[3:]:
                    t2 = t.split('=', 1)[1] if '=' in t and t.split('=', 1)[0].lower() in ('r', 'c', 'value') else t
                    if '=' in t2:
                        continue
                    try:
                        val = spice_value(t2)
                        break
                    except Exception:
                        continue
                if val is None:
                    raise SystemExit(f'{path}: {tok[0]}: no numeric value (parameter expressions are not supported)')
                cur['elems'].append((k, tok[0], tok[1], tok[2], val))
            else:
                cur['other'].append(tok[0])
    if not subs:
        raise SystemExit(f'{path}: no .subckt found')
    if name is None:
        if len(subs) > 1:
            raise SystemExit(f'{path}: several subckts ({", ".join(s["name"] for s in subs.values())}); name one')
        sub = next(iter(subs.values()))
    else:
        sub = subs.get(name.upper())
        if sub is None:
            raise SystemExit(f'{path}: no subckt {name}')
    if sub['other']:
        raise SystemExit(f"{path}: subckt {sub['name']}: only R and C can be inserted; found {', '.join(sub['other'][:4])}")
    if not sub['elems']:
        raise SystemExit(f"{path}: subckt {sub['name']} has no R or C")
    return sub


# ------------------------------------------------------------------ node names
def resolve_node(ckt, ref: str, cinfo=None) -> str:
    r = str(ref).strip()
    if r.upper() in ('0', 'GND', 'GND!') or r.upper() == str(ckt.ground).upper():
        return ckt.ground
    if r in ckt.nodes:
        return r
    up = {n.upper(): n for n in ckt.nodes}
    if r.upper() in up:
        return up[r.upper()]
    if r.upper().endswith(':DRV'):                          # driver terminal of a net (polygon / full level)
        net = r.split(':')[0].upper()
        cands = sorted(n for n, nd in ckt.nodes.items() if nd.net.upper() == net and nd.kind == 'devterm'
                       and nd.term in ('d', 's'))
        if cands:
            return cands[0]
    if '.' in r and cinfo is not None:                      # INST.PIN
        inst, pin = r.rsplit('.', 1)
        pins = cinfo.inst_pins.get(inst.upper(), {})
        net = next((v for k, v in pins.items() if k.upper() == pin.upper()), None)
        if net:
            cand = f'{net.upper()}:{inst.upper()}'
            if cand in up:
                return up[cand]
            cands = sorted(n for n, nd in ckt.nodes.items() if nd.net.upper() == net.upper()
                           and (nd.inst or '').upper().startswith(inst.upper() + '/'))
            if cands:
                return cands[0]
    raise SystemExit(f'insert: node {ref!r} does not exist at this level (see explain; the reduced level only has '
                     f'driver / receiver-pin nodes)')


# ------------------------------------------------------------------ apply
def parse_cli(items, series=False) -> List[dict]:
    out = []
    for it in items or []:
        if '@' not in it:
            raise SystemExit(f'--insert{"-series" if series else ""} {it}: use FILE[:SUBCKT]@'
                             + ('ELEMENT[#END]' if series else 'NODE1,NODE2'))
        f, where = it.split('@', 1)
        sub = None
        if ':' in Path(f).name:
            f, sub = f.rsplit(':', 1)
        d = dict(file=f, subckt=sub)
        if series:
            el, _, end = where.partition('#')
            d['series'] = dict(element=el, end=int(end or 2))
        else:
            d['between'] = [x for x in where.split(',') if x]
        out.append(d)
    return out


def series_end(ckt, el, se: dict, cinfo=None, k: int = 0) -> int:
    """series: {element: E, end: 1 | 2 | NODE} -> 1 or 2 (NODE = the end of E at that node)"""
    end = se.get('end', 2)
    if str(end) in ('1', '2'):
        return int(end)
    want = resolve_node(ckt, str(end), cinfo)
    if want not in (el.n1, el.n2):
        raise SystemExit(f"insert#{k}: series end {end} is not an end of {el.name} (its ends: 1 = {el.n1}, 2 = {el.n2})")
    return 1 if want == el.n1 else 2


def apply(ckt, inserts: List[dict], cinfo=None, base_dir='.') -> List[list]:
    """mutates ckt (a copy): adds the flattened subckts. -> table rows"""
    rows = []
    for k, ins in enumerate(inserts, 1):
        f, sub = source(ins, base_dir, k)
        pre = str(ins.get('name') or f'INS{k}')
        vals = {str(a).upper(): spice_value(str(v)) for a, v in (ins.get('values') or {}).items()}
        if 'between' in ins:
            refs = list(ins['between'])
            if len(refs) != len(sub['ports']):
                raise SystemExit(f"insert#{k}: subckt {sub['name']} has {len(sub['ports'])} ports "
                                 f"({' '.join(sub['ports'])}); between gives {len(refs)}")
            ext = [resolve_node(ckt, r, cinfo) for r in refs]
            how = 'parallel ' + ' - '.join(ext)
        elif 'series' in ins:
            if len(sub['ports']) != 2:
                raise SystemExit(f"insert#{k}: series needs a 2-port subckt; {sub['name']} has {len(sub['ports'])}")
            se = ins['series']
            new = f'{pre}:a'
            if se.get('element'):
                el = next((e for e in list(ckt.res) + list(ckt.caps) if e.name == se['element']), None)
                if el is None:
                    raise SystemExit(f"insert#{k}: no element {se['element']} at this level (see explain)")
                end = series_end(ckt, el, se, cinfo, k)
                old = el.n1 if end == 1 else el.n2
                _add_node(ckt, new, old)
                if end == 1:
                    el.n1 = new
                else:
                    el.n2 = new
                how = f"series at {el.name} end {end} ({old})"
            else:
                old = resolve_node(ckt, se['node'], cinfo)
                moved = 0
                names = set(se.get('move') or [])
                if not names:
                    raise SystemExit(f'insert#{k}: series node split needs move: [elements to put on the new side]')
                _add_node(ckt, new, old)
                for e in list(ckt.res) + list(ckt.caps):
                    if e.name in names:
                        if e.n1 == old:
                            e.n1 = new; moved += 1
                        elif e.n2 == old:
                            e.n2 = new; moved += 1
                        else:
                            raise SystemExit(f'insert#{k}: {e.name} does not touch node {old}')
                miss = names - {e.name for e in list(ckt.res) + list(ckt.caps)}
                if miss:
                    raise SystemExit(f'insert#{k}: no element(s) {", ".join(sorted(miss))} at this level')
                how = f'series: split node {old}, {moved} element(s) moved to the new side'
            ext = [new, old]
        else:
            raise SystemExit(f'insert#{k}: give between: [..] or series: {{..}}')
        pmap = dict(zip(sub['ports'], ext))
        ref_node = ext[0] if ext[0] != ckt.ground else ext[-1]
        nR = nC = 0
        Rsum = Csum = 0.0
        for kind, en, a, b, v in sub['elems']:
            v = vals.get(en.upper(), v)
            ns = []
            for x in (a, b):
                if x in pmap:
                    ns.append(pmap[x])
                elif x.upper() in ('0', 'GND', 'GND!', 'VSS'):
                    ns.append(ckt.ground)
                else:
                    nn = f'{pre}:{x}'
                    _add_node(ckt, nn, ref_node)
                    ns.append(nn)
            nm = f'{kind}_{pre}_{en}'
            if kind == 'R':
                ckt.res.append(Res(nm, ns[0], ns[1], v, layer='insert', meta={'insert': pre}))
                nR += 1; Rsum += v
            else:
                gnd = ckt.ground in ns
                a2, b2 = (ns[1], ns[0]) if ns[0] == ckt.ground else (ns[0], ns[1])
                ckt.caps.append(Cap(nm, a2, b2, v, layers=('insert',), coupling=not gnd))
                nC += 1; Csum += v
        rows.append([f'insert#{k}', f"{f.name}:{sub['name']}", how, f'{nR} R ({Rsum:.2f} ohm total), '
                     f'{nC} C ({Csum * 1e15:.4f} fF total)', pre])
    return rows


def _add_node(ckt, name, like):
    if name in ckt.nodes:
        return
    nd = ckt.nodes.get(like)
    net = nd.net if nd is not None else like
    ckt.nodes[name] = Node(name, net, 'sub', xy=nd.xy if nd is not None else None)


# ------------------------------------------------------------------ full DSPF
def full_edits(ckt, inserts: List[dict], cinfo=None, base_dir='.'):
    """the inserts as edits of the full DSPF text -> (moved: element -> its new (n1, n2), lines to add before .ENDS)"""
    import copy
    work = copy.deepcopy(ckt)
    before = {e.name: (e.n1, e.n2) for e in list(work.res) + list(work.caps)}
    nres, ncap = len(work.res), len(work.caps)
    apply(work, inserts, cinfo, base_dir)
    moved = {e.name: (e.n1, e.n2) for e in list(work.res) + list(work.caps)
             if e.name in before and before[e.name] != (e.n1, e.n2)}
    add = [f'* whatif inserts']
    for e in work.res[nres:]:
        add.append(f'{e.name} {e.n1} {e.n2} {e.value:.6g}')
    for c in work.caps[ncap:]:
        add.append(f'{c.name} {c.n1} {c.n2} {c.value:.6g}')
    return moved, add


def full_text(lines: List[str], ckt, inserts: List[dict], cinfo=None, base_dir='.') -> List[str]:
    """add the inserts to the full DSPF text (DSPF node / element names only)"""
    moved, add = full_edits(ckt, inserts, cinfo, base_dir)
    out = list(lines)
    for i, ln in enumerate(out):                                 # series: element ends moved to the new node
        tok = ln.split()
        if tok and tok[0] in moved:
            n1, n2 = moved.pop(tok[0])
            tok[1], tok[2] = n1, n2
            out[i] = ' '.join(tok)
    if moved:
        raise SystemExit(f'--full insert: element line(s) not found in the DSPF: {", ".join(moved)}')
    ends = max((i for i, ln in enumerate(out) if re.match(r'(?i)^\s*\.ends', ln)), default=None)
    if ends is None:
        raise SystemExit('--full insert: no .ENDS in the DSPF')
    return out[:ends] + add + out[ends:]


# ------------------------------------------------------------------ drawings (what-if pages)
def _short(sub) -> str:
    rs = [v for k, _, _, _, v in sub['elems'] if k == 'R']
    cs = [v for k, _, _, _, v in sub['elems'] if k == 'C']
    parts = []
    if rs:
        parts.append(' + '.join(f'{v:.4g} Ω' for v in rs[:3]) + (' ...' if len(rs) > 3 else ''))
    if cs:
        parts.append(' + '.join(f'{v * 1e15:.4g} fF' for v in cs[:3]) + (' ...' if len(cs) > 3 else ''))
    return ', '.join(parts)


def attach_points(ckt, inserts: List[dict], cinfo=None, base_dir='.') -> List[dict]:
    """where each insert goes at this level (no change to ckt): [{label, par: (n1, n2) | ser: node, sub, file}]"""
    out = []
    for k, ins in enumerate(inserts, 1):
        f, sub = source(ins, base_dir, k)
        vals = {str(a).upper(): spice_value(str(v)) for a, v in (ins.get('values') or {}).items()}
        sub = dict(sub, elems=[(kd, en, a, b, vals.get(en.upper(), v)) for kd, en, a, b, v in sub['elems']])
        pre = str(ins.get('name') or f'INS{k}')
        d = dict(k=k, prefix=pre, file=str(f), sub=sub, netlist=ins.get('netlist'))
        if 'between' in ins:
            ns = [resolve_node(ckt, r, cinfo) for r in ins['between']]
            d['par'] = (ns[0], ns[-1])
            d['label'] = f"{pre} parallel {f.name}:{sub['name']} ({_short(sub)})"
        else:
            se = ins['series']
            if se.get('element'):
                el = next((e for e in list(ckt.res) + list(ckt.caps) if e.name == se['element']), None)
                if el is None:
                    raise SystemExit(f"insert#{k}: no element {se['element']} at this level (see explain)")
                end = series_end(ckt, el, se, cinfo, k)
                d['ser'] = el.n1 if end == 1 else el.n2
                d['label'] = f"{pre} series {f.name}:{sub['name']} at {el.name} end {end} ({_short(sub)})"
            else:
                d['ser'] = resolve_node(ckt, se['node'], cinfo)
                d['label'] = f"{pre} series {f.name}:{sub['name']}, node split ({_short(sub)})"
        nodes = list(d['par']) if 'par' in d else [d['ser']]
        d['nets'] = sorted({(ckt.nodes[n].net if n in ckt.nodes else n).upper() for n in nodes if n != ckt.ground})
        out.append(d)
    return out


def subckt_svg(sub: dict, path, title: str) -> Optional[str]:
    """drawing of a small inserted subckt (< 10 R/C): the R chain from the first port to the last, caps to ground
    (or to the named node) hanging from their node; anything off the chain is listed. None if too large."""
    el = sub['elems']
    if len(el) >= 10:
        return None
    import html as H
    p1, p2 = sub['ports'][0], sub['ports'][-1]
    adj: Dict[str, list] = {}
    for kd, en, a, b, v in el:
        if kd == 'R':
            adj.setdefault(a, []).append((b, en, v))
            adj.setdefault(b, []).append((a, en, v))
    prev = {p1: None}                                  # BFS along R from port 1 to port 2
    q = [p1]
    while q:
        n = q.pop(0)
        for m, en, v in adj.get(n, []):
            if m not in prev:
                prev[m] = (n, en, v)
                q.append(m)
    chain, rs = [p2], []
    if p2 in prev:
        x = p2
        while prev[x] is not None:
            n, en, v = prev[x]
            rs.append((en, v))
            chain.append(n)
            x = n
    else:
        chain = [p1, p2]
    chain, rs = chain[::-1], rs[::-1]
    on_r = {en for en, _ in rs}
    T = lambda x, y, t, a='middle', s=11, c='#000': (
        f'<text x="{x:.0f}" y="{y:.0f}" text-anchor="{a}" font-size="{s}" fill="{c}" font-family="sans-serif">'
        f'{H.escape(str(t))}</text>')
    L = lambda x1, y1, x2, y2, c='#000': f'<line x1="{x1:.0f}" y1="{y1:.0f}" x2="{x2:.0f}" y2="{y2:.0f}" stroke="{c}" stroke-width="1.8"/>'
    out = [T(16, 22, title, 'start', 13), T(16, 40, f"subckt {sub['name']}  ports {' '.join(sub['ports'])}", 'start', 11, '#555')]
    y, x0, sx = 95, 70, 150
    xs = {}
    for i, n in enumerate(chain):
        xs[n] = x0 + i * sx
    for i, (en, v) in enumerate(rs):
        x = xs[chain[i]]
        out.append(L(x, y, x + 45, y))
        pts = ' '.join(f'{x + 45 + 6 * j:.0f},{y + (0 if j in (0, 10) else (-6 if j % 2 else 6)):.0f}' for j in range(11))
        out.append(f'<polyline points="{pts}" fill="none" stroke="#d00" stroke-width="2"/>')
        out.append(L(x + 105, y, x + sx, y))
        out.append(T(x + 75, y - 14, en)); out.append(T(x + 75, y + 24, f'{v:.4g} Ω'))
    if not rs:
        out.append(T(xs[p1] + sx / 2, y - 14, '(no R between the ports)', s=10, c='#555'))
    for n, x in xs.items():
        port = n in sub['ports']
        out.append(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="4" fill="{"#fff" if port else "#000"}" stroke="#000"/>')
        out.append(T(x, y - 34 if port else y - 30, n + (' (port)' if port else ''), s=10, c='#0657b5'))
    other = []
    capk: Dict[str, int] = {}
    for kd, en, a, b, v in el:
        if kd != 'C':
            if en not in on_r:
                other.append(f'{en} {a}-{b} {v:.4g} Ω (off the port-to-port chain)')
            continue
        n, m = (a, b) if a in xs else (b, a)
        if n not in xs:
            other.append(f'{en} {a}-{b} {v * 1e15:.4g} fF')
            continue
        k = capk.get(n, 0); capk[n] = k + 1
        x = xs[n] + 16 * k
        out += [L(x, y, x, y + 34), L(x - 10, y + 34, x + 10, y + 34), L(x - 10, y + 40, x + 10, y + 40)]
        gnd = m.upper() in ('0', 'GND', 'GND!', 'VSS')
        if gnd:
            out += [L(x, y + 40, x, y + 52)] + [L(x - w, y + 52 + 4 * i, x + w, y + 52 + 4 * i) for i, w in enumerate((9, 5, 2))]
        out.append(T(x + 13, y + 41, f'{en} {v * 1e15:.4g} fF' + ('' if gnd else f' to {m}'), 'start', 10))
    for i, t in enumerate(other):
        out.append(T(16, y + 95 + 14 * i, t, 'start', 10, '#555'))
    w = max(x0 + max(len(chain) - 1, 1) * sx + 160, 420)
    h = y + 110 + 14 * len(other)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:.0f}" height="{h:.0f}" viewBox="0 0 {w:.0f} {h:.0f}">'
                 f'<rect width="100%" height="100%" fill="#fff"/>{"".join(out)}</svg>\n')
    return str(p)
