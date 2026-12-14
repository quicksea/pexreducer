# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Spectre backend: build an event testbench around a SPICE-syntax subckt, run, read waveforms.

Backend contract (an HSPICE/nanospice backend implements the same three functions):
  deck(netlist, ports, event, saves, workdir) -> Path
  run(workdir) -> None
  waveforms(workdir) -> dict signal -> list[float] (incl. 'time')
Top-level node names equal the subckt port names; the DUT instance is XDUT, so an
internal node n is saved/read as 'XDUT.<n>'. User loads are instantiated as
XL_<pin> (<pin> <pin>_far 0) <loadsubckt>.
"""
from __future__ import annotations
import os
import re
import subprocess
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from ..event import Event
from . import psf

def _find_spectre() -> str:
    """PEXREDUCE_SPECTRE, else the development machine's install if present, else `spectre` on PATH"""
    import shutil
    env = os.environ.get('PEXREDUCE_SPECTRE')
    if env:
        return env
    dev = '/opt/cadence/SPECTRE201/bin/spectre'
    if os.path.exists(dev):
        return dev
    return shutil.which('spectre') or 'spectre'


SPECTRE = _find_spectre()


def configure(sim_cfg: dict) -> None:
    """simulator.path in the run config (optional) wins over PEXREDUCE_SPECTRE and PATH"""
    global SPECTRE, ARGS
    if sim_cfg.get('path'):
        SPECTRE = str(sim_cfg['path'])
    a = sim_cfg.get('args') or []
    ARGS = [str(x) for x in (a if isinstance(a, list) else str(a).split())]


ARGS: List[str] = []         # simulator.args, e.g. [+aps] (added to every Spectre command line)
_ENV = os.environ.copy()
_ENV.pop('LD_PRELOAD', None)
_LIBS = os.environ.get('PEXREDUCE_SPECTRE_LIBS', '/opt/cadence/SPECTRE201/tools.lnx86/lib/64bit/Ubuntu')
if _LIBS and os.path.isdir(_LIBS):                 # extra libraries only where that folder exists
    _ENV['LD_LIBRARY_PATH'] = os.pathsep.join(x for x in (_LIBS, os.environ.get('LD_LIBRARY_PATH')) if x)


def subckt_ports(netlist, name: str) -> List[str]:
    """the port list of `.subckt name` (its line + the `+` lines after it); reads only up to it (the netlist can
    be GBs)"""
    pat = re.compile(r'(?i)^\.subckt\s+' + re.escape(name) + r'(\s.*)?$')
    with open(netlist, errors='replace') as f:
        for ln in f:
            m = pat.match(ln.rstrip('\r\n'))
            if not m:
                continue
            words = (m.group(1) or '').split()
            for nx in f:
                if not nx.startswith('+'):
                    break
                words += nx[1:].split()
            return words
    raise ValueError(f'subckt {name} not found in {netlist}')


def _port_case(s: str, upper: dict) -> str:
    """a top-level name (port, or port_far of a load) in the netlist's own case (a CDL may say clk for CLK)"""
    if '.' in s:
        return s
    if s.upper() in upper:
        return upper[s.upper()]
    if s.upper().endswith('_FAR') and s[:-4].upper() in upper:
        return upper[s[:-4].upper()] + s[-4:]
    return s


def _esc(n: str) -> str:
    return re.sub(r'([/:\[\]<>@#])', r'\\\1', n)


def _pwl(event: Event, steps, tail=None) -> str:
    """piecewise-constant logic steps [(t, logic)] -> pwl with edges of width tr centred on each t."""
    steps = sorted((float(t), event.level(v)) for t, v in steps)
    v = steps[0][1]
    pts = [(0.0, v)]
    for t, lv in steps[1:]:
        if lv != v:
            pts += [(t - event.tr / 2, v), (t + event.tr / 2, lv)]
            v = lv
    if tail:
        t, lv = tail
        if lv != v:
            pts += [(t - event.tr / 2, v), (t + event.tr / 2, lv)]
    return ' '.join(f'{t:.6g} {x}' for t, x in pts)


def deck(netlist, event: Event, workdir, saves: Iterable[str] = (), save_all: bool = False,
         stop: Optional[float] = None, init_nodes: Optional[List] = None) -> Path:
    """init_nodes: [(hierarchical node inside XDUT, volts)] written as nodeset or ic (event.init['mode'])."""
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    ports = subckt_ports(netlist, event.subckt)
    upper = {p.upper(): p for p in ports}
    lines = ['simulator lang=spice', *(f'.include "{i}"' for i in event.includes),
             f'.include "{Path(netlist).resolve()}"']
    if event.loads_file:
        lines.append(f'.include "{event.loads_file}"')
    lines += ['simulator lang=spectre', 'global 0',
              f'simulatorOptions options temp={event.temp} tnom={event.temp} reltol=1e-4 '
              f'vabstol=1e-6 iabstol=1e-12']
    for s, v in event.supplies.items():
        lines.append(f'V_{s} ({upper.get(s.upper(), s)} 0) vsource dc={v}')
    lo, hi = event.vss, event.vdd
    pre = {k.upper(): v for k, v in (event.preamble or {}).items()}
    for pin, val in event.static.items():
        p = upper.get(pin.upper())
        if p is None:
            raise ValueError(f'static pin {pin} not a port of {event.subckt}')
        if pin.upper() in pre:                              # conditioning pin: steps, then its static value
            lines.append(f'V_{p} ({p} 0) vsource type=pwl wave=[{_pwl(event, pre[pin.upper()])}]')
        else:
            lines.append(f'V_{p} ({p} 0) vsource dc={hi if val >= 0.5 else lo}')
    for pin in pre:
        if upper.get(pin) is None:
            raise ValueError(f'preamble pin {pin} not a port of {event.subckt}')
    tp = upper[event.trigger_pin.upper()]
    v0, v1 = (lo, hi) if event.rising else (hi, lo)
    t0 = event.t_trig - event.tr / 2
    if tp.upper() in pre:                                   # pre-edges on the trigger pin, then the trigger
        lines.append(f'V_{tp} ({tp} 0) vsource type=pwl wave=[{_pwl(event, pre[tp.upper()], (event.t_trig, 1 if event.rising else 0))}]')
    else:
        lines.append(f'V_{tp} ({tp} 0) vsource type=pwl wave=[0 {v0} {t0:.6g} {v0} {t0 + event.tr:.6g} {v1}]')
    lines.append(f'XDUT ({" ".join(ports)}) {event.subckt}')
    for p in ports:
        sub = event.load_for(p)
        if sub:
            lines.append(f'XL_{p} ({p} {p}_far 0) {sub}')
    if init_nodes:
        stmt = 'ic' if (event.init or {}).get('mode', 'nodeset') == 'ic' else 'nodeset'
        items = [f'XDUT.{_esc(n)}={v:.6g}' for n, v in init_nodes]
        for i in range(0, len(items), 50):
            lines.append(f'{stmt} ' + ' '.join(items[i:i + 50]))
    stop = stop or (event.t_trig + event.window)
    lines.append(f'tran tran stop={stop:.6g} maxstep={event.maxstep} errpreset={event.errpreset}')
    if save_all:
        lines.append('saveOpts options save=allpub')
    else:
        lines.append('save ' + ' '.join(_esc(_port_case(s, upper)) for s in saves))
    p = workdir / 'tb.scs'
    p.write_text('\n'.join(lines) + '\n')
    return p


REUSE = False     # set by the runner: skip a simulation whose deck and inputs are unchanged
REUSE_INDEX: dict = {}  # set by the runner: reuse key -> another run's sim folder with results (sim/reuse.py)
RERUN: set = set()      # set by the runner: sim folders (resolved) to simulate again whatever the caches say
LINKED: list = []       # (sim folder, the folder its results were linked from), this process
REUSE_KEY_VERSION = 'v4:'  # another formula: older keys are recomputed (sim/reuse.py)
_REUSE_BIG = 64 << 20   # an include above this size counts by path + size + time, below by its content


INCLUDE = re.compile(r'(?im)^(\s*\.?(?:include|inc|lib))(\s+)(["\']?)([^"\'\s]+)(["\']?)')


def includes(text: str) -> List[str]:
    """file names of .include / .inc / .lib (SPICE) and include (Spectre) lines, quoted or not"""
    return [m.group(4) for m in INCLUDE.finditer(text)]


def include_tree(text: str, here: Path, depth: int = 0, seen=None) -> List[Path]:
    """every file the deck reads, nested includes / .lib files too (a file above _REUSE_BIG is not opened)"""
    seen = set() if seen is None else seen
    out = []
    for inc in includes(text):
        p = Path(inc) if Path(inc).is_absolute() else here / inc
        if not p.exists() or p.resolve() in seen:
            continue
        seen.add(p.resolve())
        out.append(p)
        if depth < 8 and p.is_file():
            out += include_tree(include_text(p), p.parent, depth + 1, seen)
    return out


_INC_LINE = re.compile(rb'(?im)^\s*\.?(?:include|inc|lib)\s+["\']?[^"\'\s]+["\']?')   # INCLUDE's grammar
_INC_MEMO: dict = {}    # (path, size, mtime) -> include lines of a large file (scanned once per process)


def _inc_lines(data: bytes, end: int) -> List[bytes]:
    """the include statements in data[:end]: 'inc' / 'lib' found by bytes.find in a lowercase copy (C speed, a
    1-2 GB DSPF in seconds), each hit checked as the first word of its line, then matched by _INC_LINE"""
    low, out, seen = data[:end].lower(), [], set()
    for w in (b'inc', b'lib'):
        i = low.find(w)
        while i >= 0:
            ls = low.rfind(b'\n', 0, i) + 1
            if ls not in seen and low[ls:i].strip() in (b'', b'.'):
                seen.add(ls)
                m = _INC_LINE.match(data, ls, end)
                if m:
                    out.append((ls, m.group(0).strip()))
            i = low.find(w, i + 3)
    return [x for _, x in sorted(out)]


def _sig(st) -> tuple:
    """a file version: size, modification and change time, inode (a same-size edit with its mtime put back still
    changes ctime)"""
    return st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino


def include_text(p: Path) -> str:
    """the text of a file to look for its own includes in: the whole file, or for a large one (a big model wrapper,
    a DSPF) only its include / .inc / .lib statements (INCLUDE's grammar), found by a byte scan in blocks (never
    the whole file in memory; once per process per file version)"""
    p = Path(p)
    st = p.stat()
    if st.st_size <= _REUSE_BIG:
        return p.read_text(errors='replace')
    key = (str(p.resolve()),) + _sig(st)
    got = _INC_MEMO.get(key)
    if got is not None:
        return got
    keep, tail = [], b''
    with open(p, 'rb') as f:
        while True:
            buf = f.read(16 << 20)
            data = tail + buf
            cut = data.rfind(b'\n') + 1 if buf else len(data)   # whole lines; the rest goes with the next block
            keep += _inc_lines(data, cut)
            tail = data[cut:]
            if not buf:
                break
    got = _INC_MEMO[key] = b'\n'.join(keep).decode('utf-8', 'replace') + ('\n' if keep else '')
    return got


def _key(workdir: Path, name: str = 'tb.scs', extra=()) -> str:
    """the deck text, the simulator args, size + time of every file it includes, and the CONTENT of the extra files
    (netlists the tool rewrites on every run: same content, same key)"""
    import hashlib
    tb = (workdir / name).read_text() + ' '.join(ARGS)
    h = hashlib.sha256(tb.encode())
    extra = [str(Path(x).resolve()) for x in extra]
    for p in include_tree(tb, workdir):                  # nested includes / .lib corners too
        if str(p.resolve()) not in extra:
            st = p.stat()
            if st.st_size <= (1 << 20):                  # a small file (models, a corner .lib): by content
                h.update(str(p).encode() + p.read_bytes())
            else:
                h.update(f'{p}:{st.st_size}:{st.st_mtime_ns}'.encode())
    for inc in extra:
        p = Path(inc)
        if p.exists():
            h.update(inc.encode())
            with open(p, 'rb') as f:
                for chunk in iter(lambda: f.read(1 << 20), b''):
                    h.update(chunk)
    return h.hexdigest()


def reuse_key(workdir: Path, name: str = 'tb.scs') -> str:
    """a key of what the simulation reads that does not depend on where the run folder is: the deck with every include
    replaced by the file's content hash (large files, e.g. the DSPF: path + size + time), the simulator args"""
    import hashlib
    text = (workdir / name).read_text(errors='replace')

    def tok(inc, here, depth):
        p = Path(inc) if Path(inc).is_absolute() else here / inc
        if not p.exists():
            return f'@missing:{inc}'
        st = p.stat()
        if st.st_size > _REUSE_BIG:                    # by content too (cached: filehash), so a copy matches,
            from .. import filehash                     # and the files it includes (as _key: include_tree)
            kids = [tok(m.group(4), p.parent, depth + 1) for m in INCLUDE.finditer(include_text(p))] \
                if depth < 8 else []
            return '@sha:' + filehash.of(p) + ''.join(f'[{k}]' for k in kids)
        data = p.read_bytes()
        body = data.decode('utf-8', 'replace')
        if depth < 8 and INCLUDE.search(body):           # its own includes / .lib by content too (path-free)
            body = INCLUDE.sub(lambda m: m.group(1) + m.group(2) + tok(m.group(4), p.parent, depth + 1), body)
            data = body.encode()
        return '@sha:' + hashlib.sha256(data).hexdigest()
    text = INCLUDE.sub(lambda m: m.group(1) + m.group(2) + tok(m.group(4), workdir, 0), text)
    return REUSE_KEY_VERSION + hashlib.sha256((text + ' '.join(ARGS)).encode()).hexdigest()


def _has_results(d: Path, name: str) -> bool:
    if name == 'tb.scs':
        return (d / 'raw/tran.tran.tran').exists()
    return (d / 'raw').is_dir() and bool(list(d.glob(Path(name).stem + '.mt*')))


def _try_reuse(workdir: Path, name: str, key: str) -> bool:
    """same inputs as another run's simulation (REUSE_INDEX): link its results here instead of simulating.
    REUSE off (discovery.reuse: false): never, as for this folder's own results"""
    if not REUSE or not REUSE_INDEX or workdir.resolve() in RERUN:
        return False
    rk = reuse_key(workdir, name)
    src = REUSE_INDEX.get(rk)
    if src is None or Path(src).resolve() == workdir.resolve() or not _has_results(Path(src), name):
        return False
    try:                                                 # the index is from the start of this run: still so?
        if (Path(src) / '.reuse_key').read_text() != rk or (Path(src) / '.reused_from').exists():
            return False
    except OSError:
        return False
    import os
    import shutil
    src = Path(src).resolve()
    for e in sorted(src.iterdir()):
        if e.name in (name, '.cache_key', '.reuse_key', '.reused_from') or e.suffix in ('.scs',) or \
                e.name.endswith(tuple(SPICE_EXT)):
            continue
        dst = workdir / e.name
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        elif dst.is_dir():
            shutil.rmtree(dst)
        os.symlink(str(e), str(dst))
    (workdir / '.cache_key').write_text(key)
    (workdir / '.reuse_key').write_text(rk)
    (workdir / '.reused_from').write_text(str(src) + '\n')
    LINKED.append((str(workdir), str(src)))
    return True


def _linked_ok(workdir: Path) -> bool:
    """results linked from another run are still that run's results for the same inputs (it may have simulated again
    since, writing new results behind the links)"""
    rf = workdir / '.reused_from'
    if not rf.exists():
        return True
    try:
        src = Path(rf.read_text().strip())
        return (src / '.reuse_key').read_text() == (workdir / '.reuse_key').read_text()
    except OSError:
        return False


def _done(workdir: Path, name: str, key: str) -> None:
    (workdir / '.cache_key').write_text(key)
    (workdir / '.reuse_key').write_text(reuse_key(workdir, name))
    rf = workdir / '.reused_from'
    if rf.exists():
        rf.unlink()


def _unlink_links(workdir: Path) -> None:
    """results linked from another run: removed before simulating here (spectre must not write into that run)"""
    for e in workdir.iterdir() if workdir.is_dir() else []:
        if e.is_symlink():
            e.unlink()


def _clear(workdir: Path, name: str) -> None:
    """before simulating: no result, key or log of an earlier run stays next to the new one (a failed or renamed
    analysis would otherwise leave old waveforms / measures that look valid)"""
    import shutil
    _unlink_links(workdir)
    for f in ('.cache_key', '.reuse_key', '.reused_from', 'spectre.log'):
        if (workdir / f).exists():
            (workdir / f).unlink()
    if (workdir / 'raw').is_dir():
        shutil.rmtree(workdir / 'raw')
    stem = Path(name).stem
    for f in workdir.glob(stem + '.m*'):                  # .mt0 / .measure of this deck
        if f.is_file() and re.fullmatch(r'\.(mt\d+|measure)', f.suffix):
            f.unlink()


def tran_file(workdir) -> Optional[Path]:
    """the transient result of the last run in workdir/raw (one file after _clear; else the newest)"""
    raw = Path(workdir) / 'raw'
    fs = [f for f in raw.glob('*.tran*') if f.is_file()] if raw.is_dir() else []
    return max(fs, key=lambda f: f.stat().st_mtime) if fs else None


def run(workdir) -> None:
    workdir = Path(workdir)
    key = _key(workdir)
    kf, raw = workdir / '.cache_key', workdir / 'raw/tran.tran.tran'
    if REUSE and workdir.resolve() not in RERUN and kf.exists() and raw.exists() and kf.read_text() == key and \
            _linked_ok(workdir):
        return
    if _try_reuse(workdir, 'tb.scs', key):
        return
    _clear(workdir, 'tb.scs')
    try:
        r = subprocess.run([SPECTRE, 'tb.scs', *ARGS, '-format', 'psfascii', '-raw', 'raw', '+log', 'spectre.log'],
                           cwd=workdir, env=_ENV, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    except FileNotFoundError:
        raise RuntimeError(f'spectre not found ({SPECTRE}): put it on PATH or set PEXREDUCE_SPECTRE=/path/to/spectre')
    if r.returncode != 0:
        raise RuntimeError(f'spectre failed in {workdir}, see spectre.log')
    _done(workdir, 'tb.scs', key)


def waveforms(workdir) -> Dict[str, List[float]]:
    return psf.read_tran(Path(workdir) / 'raw/tran.tran.tran')


# ------------------------------------------------------------------ block mode: the user's own testbench
SPICE_EXT = ('.sp', '.spi', '.cir', '.spice', '.net', '.ckt')


def run_testbench(workdir, name: str, depends=()) -> None:
    """run workdir/name as it is (SPICE or Spectre syntax by extension); .measure results land in <stem>.mt0.
    depends: more files whose change must rerun it (the level's netlist and what that includes)"""
    workdir = Path(workdir)
    key = _key(workdir, name, depends)
    kf = workdir / '.cache_key'
    if REUSE and workdir.resolve() not in RERUN and kf.exists() and kf.read_text() == key and \
            list(workdir.glob(Path(name).stem + '.mt*')) and _linked_ok(workdir):
        return
    if _try_reuse(workdir, name, key):
        return
    _clear(workdir, name)
    try:
        r = subprocess.run([SPECTRE, name, *ARGS, '-format', 'psfascii', '-raw', 'raw', '+log', 'spectre.log'],
                           cwd=workdir, env=_ENV, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    except FileNotFoundError:
        raise RuntimeError(f'spectre not found ({SPECTRE}): put it on PATH or set PEXREDUCE_SPECTRE=/path/to/spectre')
    if r.returncode != 0:
        raise RuntimeError(f'spectre failed in {workdir}, see spectre.log')
    _done(workdir, name, key)


def measures(workdir, name: str) -> Dict[str, Optional[float]]:
    """the .measure results of the testbench run (HSPICE-style <stem>.mt0: names, then values; 'failed' -> None)"""
    workdir = Path(workdir)
    files = sorted(f for f in workdir.glob(Path(name).stem + '.mt*') if re.fullmatch(r'\.mt\d+', f.suffix))
    if not files:
        return {}
    if len(files) > 1:
        raise RuntimeError(f'{workdir}: {len(files)} measure files ({", ".join(f.name for f in files)}): the testbench '
                           'has .alter runs; block mode compares one run per testbench (one config per corner)')
    return parse_mt(files[0].read_text(errors='replace'), str(files[0]))


def parse_mt(text: str, where: str = '.mt0') -> Dict[str, Optional[float]]:
    """names (until the first number / 'failed'), then ONE row of values; more rows (a sweep) are refused"""
    toks = []
    for line in text.splitlines():
        t = line.strip()
        if not t or t.startswith('$') or t.lower().startswith('.title'):
            continue
        toks += t.split()

    def num(x):
        try:
            return float(x)
        except ValueError:
            return None
    names = []
    for t in toks:
        if num(t) is not None or t.lower() == 'failed':
            break
        names.append(t.lower())
    vals = toks[len(names):]
    if names and len(vals) > len(names):
        raise RuntimeError(f'{where}: {len(vals) // len(names)} result rows (a sweep / .data / Monte Carlo): block mode '
                           'compares one run per testbench')
    out = {}
    for n, v in zip(names, vals):
        if n in ('temper', 'alter#'):
            continue
        out[n] = num(v)
    return out


def save_lines(nodes, spice: bool, keep_all: bool = False) -> List[str]:
    """save statements for these node paths (Spectre syntax, switched in from a SPICE deck); monitor:.
    keep_all: also every node, as without save statements (an explicit save makes Spectre save only those)"""
    body = ['save ' + ' '.join(_esc(n) for n in nodes[i:i + 50]) for i in range(0, len(nodes), 50)]
    if keep_all and body:
        body.insert(0, 'saveOpts options save=allpub')
    return (['simulator lang=spectre'] + body + ['simulator lang=spice']) if (spice and body) else body


def init_lines(instance: str, items, mode: str, spice: bool) -> List[str]:
    """nodeset / ic lines for nodes inside the block instance (Spectre syntax, switched in from a SPICE deck)"""
    stmt = 'ic' if mode == 'ic' else 'nodeset'
    body = [f'{stmt} ' + ' '.join(f'{instance}.{_esc(n)}={v:.6g}' for n, v in items[i:i + 50])
            for i in range(0, len(items), 50)]
    return (['simulator lang=spectre'] + body + ['simulator lang=spice']) if spice else body
