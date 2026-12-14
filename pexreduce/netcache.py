# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Reuse netlists generated before (on by default): the netlists of a run (block mode) or of an event (event mode)
are not built again when the same inputs and settings built them already, in this run folder or in another run of
the project. Matched by content, never by name:

  key = the DSPF / CDL / input files (by content), the YAML settings that shape the netlists (block mode:
        everything but name, output_dir, monitor, verify, simulator, the levels' simulate choices and the view-only
        keys in VIEW_ONLY), and the source of the tool (another version -> built again). Event mode (user decision:
        "this needs exact yaml match"): the run yaml exactly as written, name and output_dir included, plus this
        event's entry and the simulator's files; a renamed copy of an event config builds its netlists again.

<folder>/.netlists.json holds the key and the files written with their content hashes (checked on every use: a
file changed since is not reused); <folder>/.netlists.pkl the circuits the rest of the run needs (monitor, charts,
report). A match in another run: its files are hard-linked here (the same bytes; a rebuild there removes its files
first, so this run keeps them), symbolic links when the folders are on two file systems; .netlists.json says where
from. A folder is rebuilt (links removed first, the other run is never written) when the
key differs or with --rerun netlists (GUI: the rerun box of the netlists row). Off with reduce.reuse: false."""
from __future__ import annotations
import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Dict, List, Optional

MANIFEST, OBJ = '.netlists.json', '.netlists.pkl'
VERSION = 4                         # 2: inputs by content, event = the exact yaml; 3: file digests checked;
                                    # 4: folders listed file by file (a folder has no digest, was linked whole)
_RUN_ONLY = {'name', 'output_dir', 'monitor', 'monitor_instance', 'monitor_given', 'verify', 'simulator', 'rerun',
             'config_warnings', 'events', '_raw', 'reuse_from', 'reuse_external', 'reuse_from_cli', '_ckt',
             'internal_config', '_tran', '_path'}
_SKIP_DIRS = {'sim', 'full', 'discover', 'raw', 'trash', 'explain', 'whatif'}
_src_cache: Dict[str, str] = {}


def _src() -> str:
    """every tool module except the GUI: another tool version builds the netlists again"""
    if 'h' not in _src_cache:
        h = hashlib.sha1()
        root = Path(__file__).parent
        for f in sorted(root.rglob('*.py')):
            if 'gui' in f.relative_to(root).parts or f.name == 'selftest.py':
                continue
            h.update(str(f.relative_to(root)).encode()); h.update(f.read_bytes())
        _src_cache['h'] = h.hexdigest()
    return _src_cache['h']


def _sig(p) -> str:
    try:
        st = os.stat(p)
        return f'{os.path.abspath(p)}:{st.st_size}:{st.st_mtime_ns}'
    except OSError:
        return f'{p}:missing'


def _content(x):
    """file paths -> the file's content hash (a copy in another folder is the same input); else as is"""
    from . import filehash
    if isinstance(x, dict):
        return {k: _content(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_content(v) for v in x]
    if isinstance(x, str) and x and ('/' in x or '.' in x) and os.path.isfile(x):
        return 'sha256:' + filehash.of(x)
    return x


def sim_inputs(cfg: dict) -> dict:
    """the simulator settings that shape an event's netlists (its discovery simulation), with every file they read
    by content: the includes and the files those include (.include / .lib, nested), as the simulation key does"""
    sim = {k: v for k, v in (cfg.get('simulator') or {}).items() if k not in ('jobs', 'reuse', 'reuse_from', 'path')}
    out = _content(sim)
    nested = {}
    try:
        from .sim import spectre as SP
        from . import filehash
        for inc in sim.get('includes') or []:
            p = Path(str(inc))
            if p.is_file():                              # a large wrapper too: its include lines, read line by line
                for q in SP.include_tree(SP.include_text(p), p.parent):
                    if q.is_file():
                        nested[str(q)] = filehash.of(q)
    except Exception:                                    # a reader problem: the top-level files still count
        pass
    if nested:
        out = dict(out, _nested=dict(sorted(nested.items())))
    return out


# keys that only change how results are shown (charts, GUI colours): never in the netlist key, so changing one never
# rebuilds the netlists. A new key of that kind goes here.
VIEW_ONLY = {('emit', 'waves'), ('emit', 'schematic', 'flips')}


def settings(cfg: dict) -> dict:
    """the settings that shape the netlists (shared with state.key)"""
    c = {k: v for k, v in cfg.items() if k not in _RUN_ONLY}
    lv = cfg.get('levels') or {}
    c['levels'] = {k: bool((v or {}).get('netlist')) for k, v in lv.items()}
    c['reduce'] = {k: v for k, v in (cfg.get('reduce') or {}).items() if k not in ('jobs', 'reuse')}
    em = cfg.get('emit')
    if isinstance(em, dict):                             # chart / GUI settings: no netlist depends on them
        em = {k: v for k, v in em.items() if ('emit', k) not in VIEW_ONLY}
        if isinstance(em.get('schematic'), dict):
            em['schematic'] = {k: v for k, v in em['schematic'].items() if ('emit', 'schematic', k) not in VIEW_ONLY}
        c['emit'] = em
    c['levels']['polygon_sim'] = bool((lv.get('polygon') or {}).get('sim'))    # block: a simulated polygon is built
    if cfg.get('mode') == 'block':
        for k in ('init', 'discovery', 'testbench', 'supplies_tb'):
            c.pop(k, None)
    return c


def key(cfg: dict, scope: str, event: Optional[dict] = None) -> str:
    """block: the input files by content + the netlist settings (PVT, testbench, .measure, simulator not in it);
    event (user: "this needs exact yaml match"): also the run yaml exactly as written (name, PVT, monitor, ...) and the
    simulator's files (models) by content"""
    h = hashlib.sha256()
    h.update(json.dumps(_content(settings(cfg)), sort_keys=True, default=str).encode())
    if scope == 'event':
        h.update(json.dumps(cfg.get('_raw'), sort_keys=True, default=str).encode())
        h.update(json.dumps(sim_inputs(cfg), sort_keys=True, default=str).encode())   # nested .lib files too
    h.update(json.dumps(event, sort_keys=True, default=str).encode())
    h.update(f'{scope}:{VERSION}:{_src()}'.encode())
    return h.hexdigest()


def enabled(cfg: dict) -> bool:
    return (cfg.get('reduce') or {}).get('reuse', True) is not False


def _digests(d: Path, files) -> Dict[str, str]:
    from . import filehash
    return {f: filehash.of(d / f) for f in list(files) + [OBJ]}


def _ok(d: Path, k: str) -> Optional[dict]:
    """the manifest, when its key is k and every file it lists still has the content it was written with"""
    try:
        m = json.loads((d / MANIFEST).read_text())
    except (OSError, ValueError):
        return None
    if m.get('key') != k or not (d / OBJ).exists():
        return None
    files = m.get('files') or []
    if not all(os.path.exists(d / f) for f in files):
        return None
    dg = m.get('sha256')
    if not isinstance(dg, dict) or _digests(d, files) != dg:     # changed since (or a manifest from before digests)
        return None
    return m


_index: Dict[str, Dict[str, str]] = {}


def _scan(dirs: List[str], fresh: bool = False) -> Dict[str, str]:
    """key -> the folder that built it (not a reused one), over these folders; cached per process (the GUI server is
    long-lived: fresh=True scans again)"""
    tag = '|'.join(dirs)
    if tag in _index and not fresh:
        return _index[tag]
    out: Dict[str, str] = {}
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for root, sub, files in os.walk(d):
            sub[:] = sorted(x for x in sub if x not in _SKIP_DIRS and not x.startswith('tol') and x not in
                            ('pathcut', 'polygon', 'pi', 'cdl', 'schematic', 'schematic_prelayout', 'report',
                             'monitor', 'waves', 'state', 'dspf'))
            if MANIFEST in files:
                try:
                    m = json.loads((Path(root) / MANIFEST).read_text())
                except (OSError, ValueError):
                    continue
                if not m.get('reused_from'):
                    out.setdefault(m.get('key', ''), root)
    _index[tag] = out
    return out


def find(cfg: dict, d: Path, k: str, rerun: bool, log=print) -> Optional[Path]:
    """the folder whose netlists to use: this one (built before with the same key) or another run's; None: build"""
    if rerun or not enabled(cfg):
        return None
    if _ok(d, k):
        return d
    from .sim import reuse as REU
    for fresh in (False, True):                          # the cached index may be stale: once more, scanned again
        src = _scan(REU.scope(cfg, sims=False), fresh).get(k)
        if src and Path(src).resolve() != d.resolve() and _ok(Path(src), k):
            return Path(src)
    return None


def unlink_links(d: Path) -> None:
    """before building here: remove the links to another run's netlists (writing through them would change it) and
    the files the last build wrote (a hard link to them in another run keeps the old bytes; the rewrite is new)"""
    d = Path(d)
    if not d.is_dir():
        return
    try:
        old = json.loads((d / MANIFEST).read_text()).get('files') or []
    except (OSError, ValueError):
        old = []
    for f in old:
        p = d / f
        if p.is_file() or p.is_symlink():
            p.unlink()
    for root, sub, files in os.walk(d):
        for x in list(sub):
            p = Path(root) / x
            if p.is_symlink():
                p.unlink()
                sub.remove(x)
            elif x in _SKIP_DIRS:
                sub.remove(x)
        for x in files:
            p = Path(root) / x
            if p.is_symlink():
                p.unlink()
    for f in (MANIFEST, OBJ):
        if (d / f).exists() or (d / f).is_symlink():
            (d / f).unlink()


def save(d: Path, k: str, files: List[str], obj: dict) -> None:
    from . import state as ST
    d = Path(d)
    out = set()
    for f in files:                                      # a folder (schematic/): every file in it, each with its digest
        if not f or not os.path.exists(d / f):
            continue
        if os.path.isdir(d / f):
            for root, _, fs in os.walk(d / f):
                out.update(os.path.relpath(os.path.join(root, x), d) for x in fs)
        else:
            out.add(f)
    files = sorted(out)
    tmp = d / (OBJ + '.tmp%d' % os.getpid())
    with open(tmp, 'wb') as f:
        ST._dump(obj, f)
    if (d / OBJ).exists() or (d / OBJ).is_symlink():
        (d / OBJ).unlink()                               # a new inode: a hard link elsewhere keeps the old one
    os.replace(tmp, d / OBJ)
    _manifest(d, dict(key=k, files=files, sha256=_digests(d, files)))


def _manifest(d: Path, m: dict) -> None:
    """written atomically (a reader never sees half a manifest)"""
    tmp = d / (MANIFEST + '.tmp%d' % os.getpid())
    tmp.write_text(json.dumps(m, indent=1))
    os.replace(tmp, d / MANIFEST)


def _link(s: str, t: Path) -> None:
    """a hard link (the same bytes, kept when the other run rebuilds); a symbolic one across file systems"""
    try:
        os.link(s, str(t))
    except OSError:
        os.symlink(s, str(t))


def use(src: Path, d: Path, k: str) -> dict:
    """the saved circuits; from another run: its files linked here first"""
    from . import state as ST
    src, d = Path(src), Path(d)
    m = _ok(src, k)
    if m is None:
        raise RuntimeError(f'{src}: its netlists changed since they were found (build them again: --rerun netlists)')
    if src.resolve() != d.resolve():
        d.mkdir(parents=True, exist_ok=True)
        for f in m['files']:
            s, t = os.path.realpath(src / f), d / f
            q = t.parent                                 # a folder here that links into another run (an old reuse):
            while q != d and d in q.parents:             # remove the link, never write through it
                if q.is_symlink():
                    q.unlink()
                q = q.parent
            if t.is_symlink() or t.is_file():
                t.unlink()
            elif t.is_dir():
                shutil.rmtree(t)
            t.parent.mkdir(parents=True, exist_ok=True)
            _link(s, t)
        if (d / OBJ).is_symlink() or (d / OBJ).exists():
            (d / OBJ).unlink()
        _link(os.path.realpath(src / OBJ), d / OBJ)
        _manifest(d, dict(key=k, files=m['files'], sha256=m['sha256'], reused_from=str(src.resolve())))
        if _ok(d, k) is None:                            # changed between the check and the links
            raise RuntimeError(f'{src}: its netlists changed while being linked (run again)')
    with open(d / OBJ, 'rb') as f:
        return ST._load(f)


def rel(d: Path, p) -> str:
    try:
        return str(Path(p).relative_to(d))
    except ValueError:
        return str(p)
