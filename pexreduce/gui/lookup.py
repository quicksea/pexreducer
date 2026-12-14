"""Name lookup (GUI tab): a net / device / pin / node name -> its stage and its name on every level of a run (DSPF,
polygon, reduced, pi, CDL), from the files the run wrote (pin_map.csv, the pi netlist, the CDL); and where it is
drawn in the reduced or pre-layout schematic (locate()). Read-only, no simulation."""
import csv
import html
import re
from pathlib import Path
from typing import Dict, List, Optional

_CACHE: Dict[tuple, object] = {}


def _cached(path: Path, make):
    try:
        st = path.stat()
    except OSError:
        return None
    k = (str(path), st.st_mtime_ns, st.st_size, make.__name__)
    if k not in _CACHE:
        if len(_CACHE) > 16:
            _CACHE.clear()
        _CACHE[k] = make(path)
    return _CACHE[k]


# ------------------------------------------------------------------ the run's levels
def choices(out: Path) -> List[dict]:
    """[(event, tol)] with a pin_map.csv: block mode event '' (tol*/ in the run folder), event mode <event>/tol*/"""
    got = []
    for f in sorted(out.glob('tol*/pin_map.csv')) + sorted(out.glob('*/tol*/pin_map.csv')):
        ev = '' if f.parent.parent == out else f.parent.parent.name
        got.append(dict(event=ev, tol=f.parent.name[3:]))
    return got


def _pi(path: Path):
    """pi netlist -> ({device: terms}, {net: [nodes]})"""
    dev, net = {}, {}
    with open(path, errors='replace') as f:
        for ln in f:
            t = ln.split()
            if not t:
                continue
            if t[0][:1] in 'Mm' and len(t) >= 5:
                dev[t[0]] = dict(zip('dgsb', t[1:5]))
            elif t[0].startswith('R_') and t[0].endswith('_pi') and len(t) >= 3:
                lst = net.setdefault(t[0][2:-3].upper(), [])
                lst.extend(x for x in t[1:3] if x not in lst)
    return dev, net


def _cdl(path: Path):
    """CDL -> {SUBCKT: {nets: {UPPER: name}, inst: {UPPER: (name, CELL)}, dev: {UPPER: (name, terms)}}}"""
    text = re.sub(r'\n[ \t]*\+', ' ', path.read_text(errors='replace'))   # indented + too
    subs, cur = {}, None
    for ln in text.splitlines():
        w = ln.split()
        if not w or w[0].startswith('*'):
            continue
        if w[0].upper() == '.SUBCKT':
            cur = subs.setdefault(w[1].upper(), {'nets': {}, 'inst': {}, 'dev': {}, 'ports': [], 'name': w[1]})
            for p in w[2:]:
                if '=' not in p:
                    cur['nets'].setdefault(p.upper(), p)
                    cur['ports'].append(p)
        elif w[0].upper() == '.ENDS':
            cur = None
        elif cur is not None and w[0][0] in 'XxMm':
            pins = [x for x in w[1:] if '=' not in x]
            if w[0][0] in 'Xx':
                from ..adapters.cdl import x_inst            # same rules as the CDL reader ($ comments, /CELL)
                xp, master = x_inst(w[1:])
                for p in xp:
                    cur['nets'].setdefault(p.upper(), p)
                if master:
                    cur['inst'][w[0].upper()] = (w[0], master.upper(), xp)
            else:
                for p in pins[:4]:
                    cur['nets'].setdefault(p.upper(), p)
                cur['dev'][w[0].upper()] = (w[0], dict(zip('dgsb', pins[:4])))
    return subs


def _walk(subs, top: str, parts: List[str]):
    """instance path parts -> (names along the path, subckt record of the last instance) or None"""
    sub, names = subs.get(str(top).upper()), []
    for part in parts:
        if sub is None:
            return None
        hit = sub['inst'].get(part.upper()) or sub['inst'].get('X' + part.upper())
        if not hit:
            return None
        names.append(hit[0])
        sub = subs.get(hit[1])
    return (names, sub) if sub is not None else None


def cdl_net(subs, top: str, net: str) -> str:
    parts = net.split('/')
    w = _walk(subs, top, parts[:-1])
    if not w:
        return ''
    hit = w[1]['nets'].get(parts[-1].upper())
    return '.'.join(w[0] + [hit]) if hit else ''


def cdl_pin(subs, top: str, device: str, pin: str) -> str:
    body = device[1:] if device[:1] in 'Mm' and '/' in device else device
    parts = body.split('/')
    w = _walk(subs, top, parts[:-1])
    if not w:
        return ''
    hit = w[1]['dev'].get(parts[-1].upper()) or w[1]['dev'].get('M' + parts[-1].upper())
    if not hit:
        return ''
    t = hit[1].get(pin, '')
    return f"{'.'.join(w[0] + [hit[0]])}:{pin} = {'.'.join(w[0] + [t]) if t else '?'}"


# ------------------------------------------------------------------ the index (emit/pinmap.py: pin_map.sqlite)
def _db(csv_path: Path):
    import sqlite3
    from ..emit import pinmap
    db = pinmap.db_path(csv_path)
    ok = db.exists() and db.stat().st_mtime >= csv_path.stat().st_mtime
    if ok:
        try:
            con = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
            if con.execute('PRAGMA user_version').fetchone()[0] == pinmap.DB_VERSION:
                return con
            con.close()
        except sqlite3.Error:
            pass
    pinmap.index(csv_path)                               # missing, older than the csv or another layout: once
    return sqlite3.connect(f'file:{db}?mode=ro', uri=True)


def _rows(csv_path: Path, words: List[str], max_names: int = 4000):
    """-> [(row, net_hit)]: net_hit rows = every pin of a net whose name has every word (the Nets table); the others
    = pins whose row has every word (the Pins table). The index gives the names (exact match first, else the longest
    word as a part of a name) and where their rows are in the csv."""
    from array import array
    from ..emit import pinmap
    con = _db(csv_path)
    try:
        q = ' '.join(words)
        w0 = max(words, key=len)
        esc_ = w0.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        pat = esc_.replace('*', '%').replace('?', '_') if _wild(w0) else '%' + esc_ + '%'
        dev_terms = {w0, w0.split(':')[0], 'm' + w0.split(':')[0]}

        def names(table, cols, extra=()):
            got = con.execute(f'SELECT {cols} FROM {table} WHERE name = ?', (q,)).fetchall()
            for t in extra:
                got += con.execute(f'SELECT {cols} FROM {table} WHERE name = ?', (t,)).fetchall()
            return got or con.execute(f"SELECT {cols} FROM {table} WHERE name LIKE ? ESCAPE '\\' LIMIT ?",
                                      (pat, max_names)).fetchall()
        devs = names('dev', 'name, off, n', [t for t in dev_terms if t != q])
        nets = names('net', 'name, offs')
        nodes = names('node', 'name, net')
    finally:
        con.close()
    out, seen = [], set()
    with open(csv_path, 'rb') as f:
        def at(off):
            f.seek(off)
            return pinmap._split(f.readline().decode('utf-8', 'replace'))[:6]
        for n, blob in nets:
            if all(match(w, n.lower()) for w in words):
                for off in array('q', blob):
                    out.append((at(off), True))
        offs = []
        for _, off, n in devs:
            f.seek(off)
            for _ in range(n):
                offs.append(f.tell())
                f.readline()
        node_nets = {nt for _, nt in nodes}
        for n, blob in nets:
            if n in node_nets or not all(match(w, n.lower()) for w in words):
                offs.extend(array('q', blob))
        if node_nets:
            con = _db(csv_path)
            try:
                for nt in node_nets:
                    for (blob,) in con.execute('SELECT offs FROM net WHERE name = ?', (nt,)):
                        offs.extend(array('q', blob))
            finally:
                con.close()
        pins = []
        for off in sorted(set(offs)):
            r = at(off)
            if all(any(match(w, x.lower()) for x in r) if _wild(w) else w in ','.join(r).lower() for w in words):
                pins.append((r, False))
    return out + pins


# ------------------------------------------------------------------ search
def search(root: Path, cfg_rel: str, q: str, ev: str = '', tol: str = '', limit: int = 200) -> dict:
    from . import project
    from .. import config as C
    cfg, _ = C.load(str(root / cfg_rel))
    out = Path(cfg['output_dir'])
    ch = choices(out) if out.exists() else []
    base = dict(choices=ch, event=ev, tol=tol, nets=[], pins=[], more=False)
    if not ch:
        return dict(base, error='no pin_map.csv yet: run this config (each reduced level writes one)')
    pick = next((c for c in ch if c['event'] == ev and c['tol'] == tol), None) or \
        next((c for c in ch if c['event'] == ev), None) or ch[0]
    ev, tol = pick['event'], pick['tol']
    d = out / ev if ev else out
    base.update(event=ev, tol=tol, schematics=dict(
        reduced=(d / f'tol{tol}' / 'schematic' / 'top.svg').exists(),
        cdl=(d / 'schematic_prelayout' / 'top.svg').exists()))
    words = [w.lower() for w in str(q or '').split()]
    if not words:
        return dict(base, hint='type a net, device, pin or node name (any part of it)')
    stages = {}
    try:
        for s in project.stages(root, cfg_rel, ev).get('stages') or []:   # the event picked, not the first
            stages.setdefault(str(s.get('net', '')).upper(), s['stage'])
    except Exception:
        pass
    pif = sorted(d.glob('pi/*_pi.sp'))                 # event and block / internal runs (out/pi/) alike
    pi_dev, pi_net = (_cached(pif[0], _pi) or ({}, {})) if pif else ({}, {})
    cdlp = cfg['input'].get('cdl')
    subs = _cached(Path(cdlp), _cdl) if cdlp else None
    top = cfg['input'].get('top') or ''
    nets: Dict[str, dict] = {}
    pins, more = [], False
    csvp = d / f'tol{tol}' / 'pin_map.csv'
    found, used = [], q
    for v in (variants(q.strip()) if len(words) == 1 else [q]):
        found = _rows(csvp, [w.lower() for w in v.split()])
        if found:
            used = v
            break
    for row, net_hit in found:
        dev, pin, net, dn, pn, rn = row
        same = pn == '='                                 # polygon node = the DSPF node (not repeated in the file)
        if net_hit:
            a = nets.get(net.upper())                    # one row per net whatever the spelling (as the index)
            if a is None:
                if len(nets) >= 60:
                    more = True
                    continue
                a = nets[net.upper()] = dict(net=net, pins=0, polygon=[], reduced=[], dspf=[])
            a['pins'] += 1
            a.setdefault('_pins', []).append((dev, pin))
            a['poly_same'] = a.get('poly_same', True) and same
            for k, v in (('dspf', dn), ('polygon', '' if same else pn), ('reduced', rn)):
                if v and v not in a[k] and len(a[k]) < 12:
                    a[k].append(v)
            a.setdefault('_terms', set()).update(x for x in (dn, '' if same else pn) if x)  # all: rc_of
            continue
        if len(pins) >= limit:
            more = True
            continue
        pins.append(dict(device=dev, pin=pin, net=net, stage=stages.get(net.upper(), ''), dspf=dn,
                         polygon='= DSPF' if same else pn, reduced=rn, pi=(pi_dev.get(dev) or {}).get(pin, ''),
                         cdl=cdl_pin(subs, top, dev, pin) if subs else ''))
    for s_net, k in stages.items():                     # a stage net with no MOSFET pin (a port, say)
        if all(match(w, s_net.lower()) for w in used.lower().split()) and not any(n.upper() == s_net for n in nets):
            nets[s_net] = dict(net=s_net, pins=0, polygon=[], reduced=[], dspf=[])
    rows, terms_of = [], {}
    for n, a in sorted(nets.items(), key=lambda x: (x[0].upper() not in stages, x[0])):
        pl = a.pop('_pins', [])
        terms_of[a['net']] = sorted(a.pop('_terms', ()))   # every terminal, not the 12 shown
        rows.append(dict(a, stage=stages.get(n.upper(), ''), pi=pi_net.get(n.upper(), []),
                         cdl=cdl_net(subs, top, a['net']) if subs else '', conn=connectivity(pl)))
    if len(rows) <= 3:                                   # B2: RC of the net on every level (small lists only)
        files = _level_files(cfg, out, d, ev, tol)
        bj = d / f'tol{tol}' / 'blocks.json'
        rmax = {}
        try:
            import json as _j
            for b in (_cached(bj, lambda f: _j.loads(f.read_text())) if _bj_ok(bj) else None) or []:
                if b.get('net') and b.get('Rmax') is not None:
                    rmax[str(b['net']).upper()] = b['Rmax']
        except (OSError, ValueError):
            pass
        for r_ in rows:
            terms = terms_of.get(r_['net']) or list(r_.get('dspf') or []) + list(r_.get('polygon') or [])
            r_['rc'] = {lv: rc_of(f, r_['net'], terms) for lv, f in files.items()}
            if r_['net'].upper() in rmax:
                r_['rmax'] = round(float(rmax[r_['net'].upper()]), 1)
    extra = dict(used=used if used != q else '')
    ch_ = cdl_hits(subs, top, q.strip()) if subs and len(words) == 1 else dict(instances=[], inst_pins=[], cells=[])
    for ip in ch_['inst_pins']:                          # the transistor pins of the instance on that net
        pre = 'M' + ip['instance'].upper() + '/'
        mos = [f"{r[0]}:{r[1]}" for r, hit in _rows(csvp, [ip['dspf_net'].lower()])
               if hit and r[2].upper() == ip['dspf_net'] and r[0].upper().startswith(pre)]
        ip['mos'] = sorted(set(mos))
    extra.update(ch_)
    if len(words) == 1 and re.match(r'^(R|C|Cc)_', q.strip(), re.I):
        el = element(d / f'tol{tol}' / 'blocks.json', q.strip())
        if el:
            extra['element'] = el
    mon = monitor_of(d, out, [q.strip()] + [r_['net'] for r_ in rows[:5]])
    if mon:
        mon['file'] = project.rel(root, Path(mon['file']))
        extra['monitor'] = mon
    if not rows and not pins and not ch_['instances'] and not ch_['inst_pins'] and 'element' not in extra:
        extra['suggest'] = suggest(csvp, q, subs, top)
        extra['why'] = why_missing(out, ev, [q.strip()])
    return dict(base, nets=rows, pins=pins, more=more, **extra)


def _level_files(cfg, out: Path, d: Path, ev: str, tol: str) -> dict:
    """netlist per level for rc_of (event mode reduced: the flat copy; the readable one names nodes per subckt)"""
    def first(g):
        got = sorted(g)
        return got[0] if got else None
    files = dict(dspf=cfg['input'].get('netlist'), polygon=first((d if ev else out).glob('polygon/*_polygon.sp')))
    files['reduced'] = ((first(d.glob(f'tol{tol}/*_flat.sp')) if ev else None)   # event mode: the flat copy;
                        or first(d.glob(f'tol{tol}/*_tol{tol}.sp')))              # block / internal events: this
    files['pi'] = first(d.glob('pi/*_pi.sp'))
    return {k: v for k, v in files.items() if v}


# ------------------------------------------------------------------ where it is drawn
_TEXT = re.compile(r'<text\b[^>]*>(.*?)</text>', re.S)


def _texts(path: Path) -> List[str]:
    return [html.unescape(re.sub(r'<[^>]+>', '', m)).strip() for m in _TEXT.findall(path.read_text(errors='replace'))]


def _tok(s: str) -> str:
    t = s.split()[0] if s.split() else ''
    return re.split(r'[:\[]', t)[0].upper()


def locate(root: Path, cfg_rel: str, ev: str, tol: str, view: str, kind: str, name: str,
           reduced_nodes: Optional[List[str]] = None) -> dict:
    """-> {svg: project-relative page, index: n-th <text> of the page, text, how} or {error}"""
    from .. import config as C
    from .project import rel
    cfg, _ = C.load(str(root / cfg_rel))
    out = Path(cfg['output_dir'])
    ok_ev = {c['event'] for c in choices(out)}
    ok_tol = {c['tol'] for c in choices(out)}
    if (ev or '') not in ok_ev | {''} or (view == 'reduced' and str(tol) not in ok_tol):
        return dict(error=f'no such event / tol in this run: {ev!r} / {tol!r}')   # never a path from the request
    if view not in ('reduced', 'cdl'):
        return dict(error=f'view: reduced or cdl, not {view!r}')
    d = out / ev if ev else out
    sdir = d / f'tol{tol}' / 'schematic' if view == 'reduced' else d / 'schematic_prelayout'
    if not (sdir / 'top.svg').exists():
        return dict(error=f'no {view} schematic in this run ({rel(root, sdir)})')
    pages = [sdir / 'top.svg'] + sorted(p for p in sdir.glob('*.svg') if p.name != 'top.svg')
    texts = {p: _cached(p, _texts) or [] for p in pages}
    if kind == 'pin':
        body = name[1:] if name[:1] in 'Mm' and '/' in name else name
        parts = body.split('/')
        want = [(parts[-1].upper(), parts[:-1], f'device {parts[-1]} in the {"/".join(parts[:-1]) or "top"} page')]
    else:
        parts = name.split('/')
        locs = {_tok(x.split('/', len(parts) - 1)[-1]) for x in (reduced_nodes or []) if x}
        want = [(t, parts[:-1], f'net {name}') for t in [parts[-1].upper()] + sorted(locs - {parts[-1].upper()})]
    for tok, inst, how in want:
        cand = [p for p in pages if inst and inst[-1].upper() in p.stem.upper()] if inst else [pages[0]]
        for p in cand + [p for p in pages if p not in cand]:
            for i, t in enumerate(texts[p]):
                if _tok(t) == tok or (t.split() and t.split()[0].upper() == tok):
                    return dict(svg=rel(root, p), index=i, text=t, how=how + ('' if p in cand else ' (other page)'))
    for k in range(len(parts) - 1, 0, -1):               # not drawn by name: its instance box on the top page
        if kind == 'pin':
            ip = (name[1:] if name[:1] in 'Mm' else name).split('/')[:k]
        else:
            ip = parts[:k]
        for p in pages:
            for i, t in enumerate(texts[p]):
                if t.split() and t.split()[0].upper() in (ip[-1].upper(), '/'.join(ip).upper()):
                    return dict(svg=rel(root, p), index=i, text=t, how=f'instance {"/".join(ip)} (the name itself is '
                                                                     'inside it, not drawn on this level)')
    return dict(error=f'{name}: not drawn in the {view} schematic')


# ------------------------------------------------------------------ more ways to find a name (A1-A6, B1-B5)
_BUS = re.compile(r'^(.*?)(?:\[(\d+)\]|<(\d+)>|_(\d+))$')


def variants(q: str) -> List[str]:
    """the forms a name may have in another netlist: '.' and ':' as '/', bus A[3] / A<3> / A_3"""
    out = [q]
    for v in (q.replace('.', '/'), re.sub(r'(?<=[^/]):(?=[^/]*$)', '/', q)):
        if v not in out:
            out.append(v)
    for v in list(out):
        m = _BUS.match(v)
        if m and m.group(1) and not m.group(1).endswith('/'):
            i = m.group(2) or m.group(3) or m.group(4)
            for f in (f'{m.group(1)}[{i}]', f'{m.group(1)}<{i}>', f'{m.group(1)}_{i}'):
                if f not in out:
                    out.append(f)
    return out


def _wild(w: str) -> bool:
    return '*' in w or '?' in w


def match(w: str, text: str) -> bool:
    """a query word against a name (both lower case): a wildcard pattern matches the whole name, else a part of it"""
    if _wild(w):
        import fnmatch
        return fnmatch.fnmatchcase(text, w)
    return w in text


def _instances(subs, top: str, limit: int = 20000):
    """every CDL instance: (path parts, cell, nets in the parent, parent path parts)"""
    out, stack = [], [((), str(top).upper())]
    while stack and len(out) < limit:
        path, sub = stack.pop()
        rec = subs.get(sub)
        if rec is None:
            continue
        for key in sorted(rec['inst']):
            name, cell, nets = rec['inst'][key]
            out.append((path + (name,), cell, nets, path))
            if subs.get(cell) and subs[cell]['inst']:
                stack.append((path + (name,), cell))
    return out


def cdl_hits(subs, top: str, q: str, limit: int = 60) -> dict:
    """A1: a cell type -> its instances; an instance -> its cell and pins; an instance pin (XN0P.A, XN0P/A, XN0P:A,
    XPE0_1/XFA0.A) -> the CDL net it is on, the DSPF net and the transistor pins inside the instance on it"""
    res = dict(instances=[], inst_pins=[], cells=[])
    if not subs or not q or ' ' in q.strip():
        return res
    ql = q.lower()
    insts = _instances(subs, top)

    def pinmap_of(cell, nets):
        ports = (subs.get(cell) or {}).get('ports') or []
        return [dict(pin=pp, net=n) for pp, n in zip(ports, nets)]
    m = re.match(r'^(.*?)[./:]([^./:]+)$', q)
    if m and not _wild(q):                               # instance pin
        ip = [x for x in re.split(r'[./]', m.group(1)) if x]
        for path, cell, nets, parent in insts:
            if [x.upper() for x in path] != [x.upper() for x in ip] and \
                    [x.upper() for x in path] != ['X' + x.upper() if not x.upper().startswith('X') else x.upper() for x in ip]:
                continue
            ports = (subs.get(cell) or {}).get('ports') or []
            for k, pp in enumerate(ports):
                if pp.upper() == m.group(2).upper() and k < len(nets):
                    res['inst_pins'].append(dict(instance='/'.join(path), cell=(subs.get(cell) or {}).get('name', cell),
                                                 pin=pp, cdl_net='.'.join(list(parent) + [nets[k]]),
                                                 dspf_net='/'.join(list(parent) + [nets[k]]).upper()))
    for path, cell, nets, parent in insts:              # instance by name, cell type by name
        p = '/'.join(path)
        cname = (subs.get(cell) or {}).get('name', cell)
        if len(res['instances']) >= limit:
            break
        if match(ql, p.lower()) if _wild(ql) else (p.lower() == ql or path[-1].lower() == ql):
            res['instances'].append(dict(instance=p, cell=cname, pins=pinmap_of(cell, nets)))
        elif match(ql, cname.lower()) or cell.lower().startswith(ql):
            res['instances'].append(dict(instance=p, cell=cname, pins=pinmap_of(cell, nets)))
    cells = sorted({i['cell'] for i in res['instances'] if ql in i['cell'].lower() or _wild(ql)})
    res['cells'] = [dict(cell=c, count=sum(1 for i in res['instances'] if i['cell'] == c)) for c in cells]
    return res


def _dspf_nets(path: Path) -> List[str]:
    """the *|NET names of a DSPF (one pass over the file)"""
    out = []
    with open(path, 'rb') as f:
        for ln in f:
            if ln[:6].upper() == b'*|NET ':
                w = ln.split()
                if len(w) > 1:
                    out.append(w[1].decode('utf-8', 'replace'))
    return sorted(set(out))


def net_names(out: Path, dspf: Optional[str] = None) -> List[str]:
    """every DSPF net of a run, [] before the first run; for the LLM prompt and checks. A block run: its pin_map index;
    an event run (its pin maps hold the kept nets only): the DSPF's *|NET lines, when the DSPF is given"""
    import sqlite3
    ch = choices(out) if out.exists() else []
    blk = [c for c in ch if not c['event']]
    if not blk and dspf and Path(dspf).is_file() and ch:
        return list(_cached(Path(dspf), _dspf_nets) or [])
    ch = blk or ch
    if not ch:
        return []
    try:
        con = _db(out / (ch[0]['event'] or '.') / f"tol{ch[0]['tol']}" / 'pin_map.csv')
        try:
            return [x for (x,) in con.execute('SELECT name FROM net ORDER BY name')]
        finally:
            con.close()
    except sqlite3.Error:
        return []


def dspf_of(cfg: dict) -> Optional[str]:
    """the DSPF whose nets an internal event names: the config's own, or its source's (internal)"""
    from .. import config as C
    try:
        c = C.load(cfg['source']['config'])[0] if cfg.get('mode') == 'internal' else cfg
        return c['input']['netlist']
    except Exception:
        return None


def block_run_of(cfg: dict) -> Optional[Path]:
    """the run whose nets an internal event uses: the config's own run (block / event) or its source's (internal)"""
    from .. import config as C
    if cfg.get('mode') in ('block', 'event', None):     # an event config: a source of internal events too
        return Path(cfg['output_dir'])
    if cfg.get('mode') == 'internal':
        try:
            return Path(C.load(cfg['source']['config'])[0]['output_dir'])
        except Exception:
            return None
    return None


def suggest(csv_path: Path, q: str, subs=None, top: str = '', n: int = 8) -> List[str]:
    """A4: the closest names (nets, devices, nodes, CDL instances) to a query that found nothing"""
    import difflib
    import sqlite3
    words = q.strip()
    if not words:
        return []
    cands = set()
    try:
        con = _db(csv_path)
        try:
            for head in {words[:2], words.replace('.', '/')[:2], words.split('/')[-1][:2]}:
                if not head:
                    continue
                for t in ('net', 'dev', 'node'):
                    for (nm,) in con.execute(f"SELECT name FROM {t} WHERE name LIKE ? LIMIT 4000", (f'%{head}%',)):
                        cands.add(nm)
        finally:
            con.close()
    except sqlite3.Error:
        pass
    if subs:
        for path, cell, nets, parent in _instances(subs, top, 5000):
            cands.add('/'.join(path))
            cands.add((subs.get(cell) or {}).get('name', cell))
    low = {c.lower(): c for c in cands}
    return [low[x] for x in difflib.get_close_matches(words.lower(), list(low), n=n, cutoff=0.55)]


def why_missing(out: Path, ev: str, names: List[str]) -> str:
    """A5: event mode, a net that is not in this event's netlists: tied / static, toggling but off the path, quiet"""
    import json
    if not ev:
        return ''
    try:
        rep = json.loads((out / ev / 'discover' / 'report.json').read_text())
    except (OSError, ValueError):
        return ''
    tied = rep.get('tied') or {}
    tied = {str(k).upper(): v for k, v in (tied.items() if isinstance(tied, dict) else [(t, '') for t in tied])}
    tog = {str(t).upper() for t in rep.get('toggling') or []}
    for n in names:
        u = n.upper()
        if u in tied:
            return (f'{n}: tied / static in event {ev}' + (f' (to {tied[u]})' if tied[u] else '') +
                    ': replaced by its level, so it is not in the event netlists')
        if u in tog:
            return f'{n}: toggles in event {ev} but feeds no kept device: off the path, not in the event netlists'
    return (f'not in the netlists of event {ev}: event netlists keep only the path, its loads and their nets; a quiet '
            'net off the path is left out (block mode keeps every net)')


def connectivity(rows) -> dict:
    """B1: a net's MOSFET pins -> the instances driving it (drain / source) and receiving it (gate)"""
    def inst(dev):
        d = dev[1:] if dev[:1] in 'Mm' and '/' in dev else dev
        return d.rsplit('/', 1)[0] if '/' in d else d
    drv, rcv = [], []
    for dev, pin in rows:
        i = inst(dev)
        lst = rcv if pin == 'g' else drv if pin in ('d', 's') else None
        if lst is not None and i not in lst:
            lst.append(i)
    return dict(drivers=drv[:12], receivers=rcv[:24], more=len(drv) > 12 or len(rcv) > 24)


_RC_MAX = 200 << 20                                     # a larger netlist is not parsed here (RC from blocks.json)


def _elements(path: Path):
    """R / C lines of a SPICE netlist -> [(kind, name, n1, n2, value)]"""
    from ..ir import spice_value
    out = []
    with open(path, errors='replace') as f:
        for ln in f:
            if not ln or ln[0] not in 'RrCc':
                continue
            t = ln.split()
            if len(t) < 4:
                continue
            try:
                v = spice_value(t[3])
            except Exception:
                continue
            k = 'R' if t[0][0] in 'Rr' else ('Cc' if t[0][:2].lower() == 'cc' else 'C')
            out.append((k, t[0], t[1], t[2], v))
    return out


def rc_of(path, net: str, terms=()) -> Optional[dict]:
    """B2: one net in one netlist: R count, total R, ground C, coupling C (nodes NET:x, NET itself, its terminals)"""
    if not path:
        return None
    p = Path(path)
    try:
        if p.stat().st_size > _RC_MAX:
            return dict(skipped='file too large to scan here')
    except OSError:
        return None
    els = _cached(p, _elements) or []
    u = net.upper()
    tset = {t.upper() for t in terms if t}

    def on(n):
        n = n.upper()
        return n == u or n.split(':', 1)[0] == u or n in tset
    r = dict(R=0, Rsum=0.0, C=0.0, Cc=0.0)
    for k, _nm, a, b, v in els:
        ia, ib = on(a), on(b)
        if not (ia or ib):
            continue
        if k == 'R':
            if ia and ib:
                r['R'] += 1
                r['Rsum'] += v
        elif k == 'Cc' or (k == 'C' and (ia != ib) and not _is_ground(a if ib else b)):
            r['Cc'] += v
        else:
            r['C'] += v
    r['Rsum'] = round(r['Rsum'], 1)
    r['C'] = round(r['C'] * 1e15, 3)
    r['Cc'] = round(r['Cc'] * 1e15, 3)
    return r


def _is_ground(n: str) -> bool:
    return n.upper() in ('0', 'GND', 'VSS', 'GND!', 'VSS!')


_BJ_MAX = 64 << 20                                      # a larger blocks.json is not parsed here (explain does it)


def _bj_ok(f: Path) -> bool:
    try:
        return f.stat().st_size <= _BJ_MAX
    except OSError:
        return False


def element(blocks_json: Path, q: str) -> Optional[dict]:
    """B3: a reduced element name (R_..., C_..., Cc_...) -> the DSPF elements it was made of (stored provenance)"""
    import json
    if blocks_json.exists() and not _bj_ok(blocks_json):
        return dict(name=q, error=f'{blocks_json.name} is too large for this tab: Explain shows the element')
    try:
        data = _cached(blocks_json, lambda f: json.loads(f.read_text()))
    except (OSError, ValueError):
        return None
    prov = next((b for b in data or [] if b.get('kind') == 'provenance'), None)
    if prov is None:
        return dict(name=q, error='provenance not stored in this run (reduce.provenance: false): explain rebuilds it')
    for k in ('R', 'C', 'Cc'):
        for nm, parts in (prov.get(k) or {}).items():
            if nm.upper() == q.upper():
                return dict(name=nm, kind=k, count=len(parts),
                            parts=[[x[0], x[1]] for x in parts[:40]], more=len(parts) > 40)
    return None


def monitor_of(d: Path, out: Path, names: List[str]) -> Optional[dict]:
    """B5: the monitor.json entry of a name, if this run watched it"""
    import json
    for f in (d / 'monitor' / 'monitor.json', out / 'monitor' / 'monitor.json'):
        if f.exists():
            try:
                m = _cached(f, lambda x: json.loads(x.read_text()))
            except (OSError, ValueError):
                continue
            for e in (m or {}).get('names') or []:
                if e.get('name', '').upper() in {n.upper() for n in names}:
                    return dict(file=str(f), name=e['name'])
    return None


def complete(root: Path, cfg_rel: str, prefix: str, ev: str = '', tol: str = '', n: int = 15) -> List[str]:
    """A6: names starting with the prefix (nets, devices, nodes, CDL instances)"""
    from .. import config as C
    if len(prefix) < 2:
        return []
    cfg, _ = C.load(str(root / cfg_rel))
    out = Path(cfg['output_dir'])
    ch = choices(out) if out.exists() else []
    pick = next((c for c in ch if c['event'] == ev and c['tol'] == tol), None) or (ch[0] if ch else None)
    got = []
    if pick:
        d = out / pick['event'] if pick['event'] else out
        con = _db(d / f'tol{pick["tol"]}' / 'pin_map.csv')
        try:
            for t in ('net', 'dev', 'node'):
                got += [x for (x,) in con.execute(f"SELECT name FROM {t} WHERE name LIKE ? ESCAPE '\\' ORDER BY name LIMIT ?",
                                                  (prefix.replace('\\', '\\\\').replace('_', '\\_').replace('%', '\\%') + '%', n))]
        finally:
            con.close()
    cdlp = cfg['input'].get('cdl')
    subs = _cached(Path(cdlp), _cdl) if cdlp else None
    if subs:
        got += ['/'.join(x[0]) for x in _instances(subs, cfg['input'].get('top') or '', 20000)
                if '/'.join(x[0]).lower().startswith(prefix.lower())][:n]
    seen, res = set(), []
    for x in sorted(got, key=lambda s: (len(s), s)):
        if x.lower() not in seen:
            seen.add(x.lower())
            res.append(x)
    return res[:n]
