"""pin_map.csv: where every MOSFET pin sits on each level of a run.

One row per device pin of the reduced level (block mode: every device; event mode: the kept path + load devices):

    device, pin, net, dspf_node, polygon_node, reduced_node

- dspf_node: the pin's node in the extracted DSPF (the *|I device-terminal node, e.g. XI1/MM2:g);
- polygon_node: the node in the polygon netlist; '=' when it is the DSPF node (block mode: always; not repeated, so
  the file stays small on a large DSPF and nothing has to search the polygon netlist); empty if no polygon level was
  written. Event mode ties static nets to their source (e.g. VSS);
- reduced_node: the node in the reduced netlist of this tol, as explain / what-if name it (NET:drv, NET:<instance>,
  NET:n, a port). The readable (hierarchical) event netlist writes it inside the instance subckt under a local name;
- net: the DSPF net of the pin.

Device names are the same on every level. The file depends only on the netlists, so both engines write the same.

pin_map.sqlite next to it (index()): the same rows, indexed by device and net, plus every distinct name (net, device,
node) with its kind, so the GUI's Name lookup finds a name without reading the whole file.
"""
from pathlib import Path
from typing import Callable, Iterable, Optional

PINS = ('d', 'g', 's', 'b')
HEADER = 'device,pin,net,dspf_node,polygon_node,reduced_node\n'


def _q(s: str) -> str:
    s = '' if s is None else str(s)
    return '"' + s.replace('"', '""') + '"' if (',' in s or '"' in s) else s


def write(path, dspf_devices: Iterable, red_devices: Iterable, poly_devices: Optional[Iterable] = None,
          net_of: Optional[Callable[[str], Optional[str]]] = None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    full = {d.name: d.terms for d in dspf_devices}
    poly = {d.name: d.terms for d in poly_devices} if poly_devices is not None else {}
    tmp = path.with_suffix('.tmp')
    with open(tmp, 'w', buffering=1 << 20) as f:
        f.write(HEADER)
        for d in red_devices:
            ft, pt = full.get(d.name, {}), poly.get(d.name, {})
            for p in PINS:
                if p not in d.terms:
                    continue
                dn = ft.get(p, '')
                net = (net_of(dn) if (net_of and dn) else None) or dn
                pn = pt.get(p, '')
                f.write(','.join(_q(x) for x in (d.name, p, net, dn, '=' if (pn and pn == dn) else pn,
                                                  d.terms[p])) + '\n')
    tmp.replace(path)
    index(path)
    return path


DB_VERSION = 3                      # pin_map.sqlite layout; another number: rebuilt on first use


def db_path(csv_path) -> Path:
    return Path(csv_path).with_suffix('.sqlite')


def _split(line: str) -> list:
    if '"' not in line:
        return line.rstrip('\r\n').split(',')
    import csv
    return next(csv.reader([line.rstrip('\r\n')]))


def index(csv_path) -> Path:
    """pin_map.sqlite: where each name's rows are in pin_map.csv (byte offsets; the rows themselves are not copied).
    dev(name, off, n): a device's rows (consecutive); net(name, offs): its rows (packed int64 offsets);
    node(name, net): reduced / polygon nodes and the DSPF nodes that are not <device without M>:<pin> (those are
    found through the device). Names compare case-insensitively."""
    import sqlite3
    from array import array
    src = Path(csv_path)
    dst = db_path(src)
    tmp = dst.with_suffix('.sqlite.tmp')
    if tmp.exists():
        tmp.unlink()
    dev, net, node = {}, {}, {}
    with open(src, 'rb') as f:
        f.readline()
        while True:
            off = f.tell()
            raw = f.readline()
            if not raw:
                break
            r = _split(raw.decode('utf-8', 'replace'))
            if len(r) < 6:
                continue
            d, pin, n, dn, pn, rn = r[:6]
            e = dev.get(d)
            if e is None:
                dev[d] = [off, 1]
            else:
                e[1] += 1
            a = net.get(n.upper())                   # case variants are one net (the table is NOCASE: was dropped)
            if a is None:
                a = net[n.upper()] = (n, array('q'))
            a[1].append(off)
            if dn and dn != f'{d[1:]}:{pin}':
                node.setdefault(dn, n)
            if pn and pn != '=':
                node.setdefault(pn, n)
            if rn:
                node.setdefault(rn, n)
    con = sqlite3.connect(str(tmp))
    try:
        con.executescript(f'PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA user_version={DB_VERSION};'
                          'CREATE TABLE dev(name TEXT PRIMARY KEY COLLATE NOCASE, off INTEGER, n INTEGER) WITHOUT ROWID;'
                          'CREATE TABLE net(name TEXT PRIMARY KEY COLLATE NOCASE, offs BLOB) WITHOUT ROWID;'
                          'CREATE TABLE node(name TEXT PRIMARY KEY COLLATE NOCASE, net TEXT) WITHOUT ROWID;')
        con.executemany('INSERT OR IGNORE INTO dev VALUES (?,?,?)', ((k, v[0], v[1]) for k, v in dev.items()))
        con.executemany('INSERT OR IGNORE INTO net VALUES (?,?)', ((nm, v.tobytes()) for nm, v in net.values()))
        con.executemany('INSERT OR IGNORE INTO node VALUES (?,?)', node.items())
        con.commit()
    finally:
        con.close()
    tmp.replace(dst)
    return dst
