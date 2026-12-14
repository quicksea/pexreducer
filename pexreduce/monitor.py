"""monitor: (run config) - nodes / pins whose waveform is saved on every simulated level and compared with the full
DSPF: monitor/<name>.svg (the levels overlaid) and monitor/monitor.csv (the node used on each level, the largest
voltage difference and the shift of the 50 % crossing vs the full DSPF).

    monitor: [CK, XFF0/PD1, MXFF0/MM5:g, XFF0/MM5:d]        # or {instance: XDUT, nodes: [...]} (block mode)

A name is
- a net (DSPF name, e.g. CK or XFF0/PD1): watched at one MOSFET pin of the net (the first drain / source pin in the
  DSPF device order, else the first pin), the same physical point on every level;
- a device pin: MXFF0/MM5:g (device:pin) or the DSPF terminal node XFF0/MM5:g;
- a port: the port itself.
Each level saves the node that pin has in its own netlist (pin_map.csv lists them); the CDL saves the pin's net in the
CDL hierarchy. Block mode: instance = the block's instance in your testbench (default init.instance, else the
instance of the top subckt found in the testbench).

Block mode without a monitor: key: the nodes of the testbench's .measure lines (v(NODE), v(A,B)), as the testbench
names them: what the measures see, on every level. `monitor: []` turns it off; a list replaces it."""
import math
from pathlib import Path
from typing import Dict, List, Optional, Tuple

PINS = ('d', 'g', 's', 'b')


def parse(value) -> Tuple[Optional[str], List[str]]:
    """the yaml value -> (instance or None, [names]); ValueError on a wrong shape"""
    if value in (None, [], {}):
        return None, []
    if isinstance(value, dict):
        bad = set(value) - {'instance', 'nodes'}
        if bad:
            raise ValueError(f'monitor: unknown key(s) {", ".join(sorted(bad))}; allowed: instance, nodes')
        inst, names = value.get('instance'), value.get('nodes') or []
    else:
        inst, names = None, value
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, list) or not all(isinstance(x, (str, int)) for x in names):
        raise ValueError('monitor: a list of names (net, device:pin or DSPF terminal node), e.g. [CK, MXFF0/MM5:g]')
    return (str(inst) if inst else None), [str(x) for x in names]


def anchor(name: str, devices, net_of, ports, among=None) -> Optional[tuple]:
    """name -> ('pin', device, pin) | ('port', name) | None (not in the DSPF). among: device names allowed (event mode:
    the kept devices) for a net's pin"""
    by = {d.name.upper(): d for d in devices}           # SPICE names: case-insensitive (v(xdut.rdec_clk0))
    up = {p.upper(): p for p in ports}
    if ':' in name:
        a, pin = name.rsplit(':', 1)
        pin = pin.lower()
        if pin in PINS:
            for dev in (a.upper(), 'M' + a.upper()):
                if dev in by and pin in by[dev].terms:
                    return ('pin', by[dev].name, pin)
    net = str(net_of(name) or name).upper()
    best = None
    for d in devices:
        if among is not None and d.name not in among:
            continue
        for p in ('d', 's', 'g', 'b'):
            if str(net_of(d.terms.get(p, '')) or d.terms.get(p)).upper() == net:
                if p in ('d', 's'):
                    return ('pin', d.name, p)
                best = best or ('pin', d.name, p)
    if best:
        return best
    if name.upper() in up:
        return ('port', up[name.upper()])
    return None


def node(anc, devices_by_name: Dict, ports=()) -> Optional[str]:
    """the anchor's node in one level's netlist (flat names), None if the device is not in that level"""
    if anc is None:
        return None
    if anc[0] == 'port':
        return anc[1]
    d = devices_by_name.get(anc[1])
    return d.terms.get(anc[2]) if d is not None else None


# ------------------------------------------------------------------ compare
def _interp(t: List[float], v: List[float], x: float) -> float:
    import bisect
    i = bisect.bisect_left(t, x)
    if i <= 0:
        return v[0]
    if i >= len(t):
        return v[-1]
    t0, t1 = t[i - 1], t[i]
    return v[i - 1] + (v[i] - v[i - 1]) * ((x - t0) / (t1 - t0) if t1 > t0 else 0.0)


def _cross(t, v, level, after=0.0) -> Optional[float]:
    """first time v passes `level` after `after`; samples exactly on the level count only when the waveform is on
    the other side afterwards ([0, .5, 1] crosses at the .5 sample, [0, .5, .5] does not)"""
    side = lambda x: (x > level) - (x < level)
    for i in range(1, len(t)):
        if t[i] < after:
            continue
        a, b = v[i - 1] - level, v[i] - level
        if a * b < 0:
            x = t[i - 1] + (t[i] - t[i - 1]) * (a / (a - b))
            if x >= after:                               # the crossing itself after `after` (as psf.cross)
                return x
            continue
        if a == 0 and t[i - 1] >= after and (i < 2 or v[i - 2] != level):   # a plateau's first sample only
            s0 = next((side(x) for x in reversed(v[:i - 1]) if side(x)), 0)
            s1 = next((side(x) for x in v[i:] if side(x)), 0)
            if s0 and s1 and s0 != s1:
                return t[i - 1]
    return None


def compare(ref: Tuple[list, list], got: Tuple[list, list]) -> dict:
    """largest |V - V_ref| (mV) on the reference time points; first 50 % crossing (of the reference's swing) shift (ps)"""
    tr, vr = ref
    tg, vg = got
    dv = max(abs(_interp(tg, vg, x) - y) for x, y in zip(tr, vr))
    lo, hi = min(vr), max(vr)
    out = dict(max_dv_mV=round(1e3 * dv, 3))
    if hi - lo > 1e-3:
        mid = 0.5 * (lo + hi)
        a, b = _cross(tr, vr, mid), _cross(tg, vg, mid)
        out['t50_ref_ps'] = round(a * 1e12, 3) if a is not None else ''
        out['t50_shift_ps'] = round((b - a) * 1e12, 3) if (a is not None and b is not None) else ''
    return out


# ------------------------------------------------------------------ drawing
DASH = ' stroke-dasharray="5 3"'
COLORS = ('#191919', '#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#8a5cd8')   # DSPF first: ink


def svg(title: str, series: List[Tuple[str, list, list]], W: int = 760, H: int = 300) -> str:
    """series: [(level label, time s, volts)]; the first is the reference"""
    from html import escape as E
    pts = [(t, v) for _, t, v in series if t]
    if not pts:
        return ''
    t0 = min(t[0] for t, _ in pts)
    t1 = max(t[-1] for t, _ in pts)
    v0 = min(min(v) for _, v in pts)
    v1 = max(max(v) for _, v in pts)
    if v1 - v0 < 1e-6:
        v0, v1 = v0 - 0.05, v1 + 0.05
    pad = 0.05 * (v1 - v0)
    v0, v1 = v0 - pad, v1 + pad
    L, R, T, B = 56, 16, 46, 34
    X = lambda t: L + (W - L - R) * ((t - t0) / (t1 - t0) if t1 > t0 else 0)
    Y = lambda v: T + (H - T - B) * (1 - (v - v0) / (v1 - v0))
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
         f'font-family="Helvetica,Arial,sans-serif" font-size="11">',
         f'<rect width="{W}" height="{H}" fill="#fff"/>',
         f'<text x="{L}" y="16" font-size="13" font-weight="bold" fill="#191919">{E(title)}</text>']
    for k in range(5):                                   # grid + axis labels
        v = v0 + (v1 - v0) * k / 4
        o.append(f'<line x1="{L}" x2="{W - R}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#e7e7e7"/>')
        o.append(f'<text x="{L - 6}" y="{Y(v) + 4:.1f}" text-anchor="end" fill="#666">{v:.2f}</text>')
        t = t0 + (t1 - t0) * k / 4
        o.append(f'<text x="{X(t):.1f}" y="{H - 14}" text-anchor="middle" fill="#666">{t * 1e9:.2f}</text>')
    o.append(f'<text x="{W - R}" y="{H - 2}" text-anchor="end" fill="#666">time (ns) · V</text>')
    x = L
    for i, (lab, t, v) in enumerate(series):             # legend, then the lines (reference drawn last, on top)
        c = COLORS[i % len(COLORS)]
        dash = DASH if i else ''
        o.append(f'<line x1="{x}" x2="{x + 18}" y1="31" y2="31" stroke="{c}" stroke-width="2"{dash}/>')
        o.append(f'<text x="{x + 22}" y="35" fill="#191919">{E(lab)}</text>')
        x += 30 + 7 * len(lab)
    for i, (lab, t, v) in list(enumerate(series))[::-1]:
        if not t:
            continue
        step = max(1, len(t) // 2000)
        d = ' '.join(f'{X(a):.1f},{Y(b):.1f}' for a, b in zip(t[::step], v[::step]))
        c = COLORS[i % len(COLORS)]
        dash = DASH if i else ''
        o.append(f'<polyline points="{d}" fill="none" stroke="{c}" stroke-width="2" stroke-linejoin="round"{dash}>'
                 f'<title>{E(lab)}</title></polyline>')
    o.append('</svg>')
    return '\n'.join(o)


def safe(name: str) -> str:
    import re
    return re.sub(r'[^A-Za-z0-9_.@-]+', '_', name).strip('_') or 'node'


def write(out: Path, names: List[str], levels: List[str], labels: Dict[str, str], nodes: Dict[str, Dict[str, str]],
          waves: Dict[str, Dict[str, Tuple[list, list]]], ref: str, log=print) -> Optional[Path]:
    """out/monitor/: one SVG per name (every level that has it), monitor.csv. nodes[level][name] = the saved node;
    waves[level][name] = (time, volts)"""
    if not names:
        return None
    d = Path(out) / 'monitor'
    d.mkdir(parents=True, exist_ok=True)
    rows = ['name,level,node,found,max_dv_mV,t50_ref_ps,t50_shift_ps']
    pages = []
    for n in names:
        series = []
        rw = (waves.get(ref) or {}).get(n)
        for lv in levels:
            w = (waves.get(lv) or {}).get(n)
            nd = (nodes.get(lv) or {}).get(n, '')
            m = compare(rw, w) if (rw and w and lv != ref) else {}
            rows.append(','.join(str(x) for x in (n, labels.get(lv, lv), nd, 'yes' if w else 'no',
                                                  m.get('max_dv_mV', ''), m.get('t50_ref_ps', ''),
                                                  m.get('t50_shift_ps', ''))))
            if w:
                series.append((labels.get(lv, lv), w[0], w[1]))
        if series:
            f = d / f'{safe(n)}.svg'
            f.write_text(svg(f'{n}: every level (reference: {labels.get(ref, ref)})', series))
            pages.append(f)
    (d / 'monitor.csv').write_text('\n'.join(rows) + '\n')
    _json(d / 'monitor.json', names, levels, labels, nodes, waves, ref)
    log(f'   monitor: {len(names)} name(s), {len(pages)} chart(s) in {d}')
    return d


def measure_nodes(tb_text: str, limit: int = 40) -> List[str]:
    """the nodes of v(...) in the .measure lines of a testbench, first seen first (at most `limit`)"""
    import re
    out: List[str] = []
    text = re.sub(r'\n\+', ' ', tb_text)
    for ln in text.splitlines():
        if not re.match(r'(?i)^\s*\.meas', ln):
            continue
        for args in re.findall(r'(?i)\bv\(([^()]*)\)', ln):
            for n in args.split(','):
                n = n.strip()
                if n and n not in ('0',) and n not in out:
                    out.append(n)
    return out[:limit]


def _thin(t: list, v: list, n: int = 1500) -> Tuple[list, list]:
    """at most about n points: every k-th, plus the points where the slope changes most (edges stay sharp)"""
    if len(t) <= n:
        return list(t), list(v)
    k = max(1, len(t) // n)
    keep = set(range(0, len(t), k)) | {len(t) - 1}
    turn = sorted(range(1, len(t) - 1), key=lambda i: -abs((v[i + 1] - v[i]) - (v[i] - v[i - 1])))[:n // 3]
    idx = sorted(keep | set(turn))
    return [t[i] for i in idx], [v[i] for i in idx]


def _json(path: Path, names, levels, labels, nodes, waves, ref) -> None:
    """monitor.json for the GUI (it draws the chart, the levels picked by the user): per name the node and the
    thinned waveform of each level, and the comparison with the reference"""
    import json
    out = dict(reference=ref, levels=[dict(key=lv, label=labels.get(lv, lv)) for lv in levels], names=[])
    for n in names:
        rw = (waves.get(ref) or {}).get(n)
        e = dict(name=n, nodes={}, waves={}, compare={})
        for lv in levels:
            w = (waves.get(lv) or {}).get(n)
            e['nodes'][lv] = (nodes.get(lv) or {}).get(n, '')
            if w:
                t, v = _thin(w[0], w[1])
                e['waves'][lv] = [[float('%.5g' % x) for x in t], [float('%.4g' % x) for x in v]]
                if rw and lv != ref:
                    e['compare'][lv] = compare(rw, w)
        out['names'].append(e)
    path.write_text(json.dumps(out, separators=(',', ':')))
