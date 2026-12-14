# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Removing things from the GUI: run configs, run results, change files, explain / what-if results.

Nothing is deleted at once: everything moves to <project>/trash/<time>_<label>/ (same relative paths), and each move
is logged in cmd.log. "Empty trash" deletes the trash folder for good.

Protected (never removed from the GUI): the example files the demo needs, i.e. every configs/... path named in
quickdemo.sh, quickdemo_expected.yaml or quickdemo_tutorial.py (and the files those change files point to).
"""
from __future__ import annotations
import json
import re
import shutil
import time
from pathlib import Path
from typing import List, Optional

from . import project

DEMO_FILES = ('quickdemo.sh', 'quickdemo_expected.yaml', 'quickdemo_tutorial.py', 'README.md')   # files they name are protected
_CFG_PATH = re.compile(r'configs/[A-Za-z0-9_./-]+\.(?:ya?ml|sp|cdl)')


def protected(root: Path) -> set:
    out = set()
    for name in DEMO_FILES:
        f = root / name
        if f.exists():
            out |= set(_CFG_PATH.findall(f.read_text(errors='replace')))
    # the tutorial names change files as configs/whatif/<file>; an insert file next to a protected change file too
    for p in list(out):
        q = root / p
        if q.suffix in ('.yaml', '.yml') and q.exists() and 'whatif' in q.parts:
            for m in re.findall(r'file:\s*["\']?([A-Za-z0-9_./-]+\.(?:sp|cdl))', q.read_text(errors='replace')):
                out.add(str((q.parent / m).resolve().relative_to(root.resolve())))
    for p in list(out):                                  # a protected block config: its testbench too
        q = root / p
        if q.suffix in ('.yaml', '.yml') and q.exists():
            try:
                import yaml
                d = yaml.safe_load(q.read_text()) or {}
            except Exception:
                continue
            if isinstance(d, dict) and d.get('mode') == 'block' and d.get('testbench'):
                try:
                    out.add(str((q.parent / str(d['testbench'])).resolve().relative_to(root.resolve())))
                except ValueError:
                    pass
    whatif_names = set()
    for name in DEMO_FILES:
        f = root / name
        if f.exists():
            whatif_names |= set(re.findall(r'whatif/([A-Za-z0-9_./-]+\.ya?ml)', f.read_text(errors='replace')))
    out |= {f'configs/whatif/{w}' for w in whatif_names}
    return out


def is_protected(root: Path, rel: str) -> bool:
    return rel in protected(root)


def _inside(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if root.resolve() not in p.parents or '.git' in p.relative_to(root.resolve()).parts:
        raise ValueError(f'path outside the project: {rel}')
    top = p.relative_to(root.resolve()).parts[0]
    if top not in ('configs', 'runs'):
        raise ValueError(f'only files under configs/ or runs/ can be removed: {rel}')
    return p


def _to_trash(root: Path, paths: List[Path], label: str) -> dict:
    paths = [p for p in paths if p.exists()]
    if not paths:
        return dict(ok=True, moved=0, trash='')
    stamp = time.strftime('%Y%m%d_%H%M%S')
    dest = root / 'trash' / f'{stamp}_{re.sub(r"[^A-Za-z0-9_.-]+", "_", label)[:60]}'
    k = 2
    while dest.exists():
        dest = dest.with_name(dest.name + f'_{k}'); k += 1
    rels = [str(p.resolve().relative_to(root.resolve())) for p in paths]
    for p in paths:
        rel = p.resolve().relative_to(root.resolve())
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(p), str(dest / rel))
    with open(root / 'cmd.log', 'a') as f:
        f.write(f'# {time.strftime("%Y-%m-%d %H:%M:%S")} GUI: moved to {dest.relative_to(root)}: '
                f'{", ".join(str(Path(x)) for x in rels[:6])}{" ..." if len(rels) > 6 else ""}\n')
    return dict(ok=True, moved=len(paths), trash=str(dest.relative_to(root)))


# ------------------------------------------------------------------ the things that can be removed
def _results_dir(root: Path, cfg_rel: str) -> Path:
    """the config's output folder, only when it is a folder INSIDE the project's runs/ (never runs/ itself, never a
    folder elsewhere: a config whose output_dir points at the project, configs/ or another place is refused)"""
    out = project._out_dir(root, cfg_rel).resolve()
    top = Path(root).resolve()
    runs = (Path(root) / 'runs').resolve()
    if runs not in out.parents:
        raise ValueError(f'results of {cfg_rel} are in {out}, not in a folder under runs/: remove them by hand')
    if runs == top or runs in top.parents:              # runs/ links to the project itself (or above it)
        raise ValueError(f'runs/ points to {runs}, the project or a folder above it: remove results by hand')
    if top in runs.parents and runs != top / 'runs':     # runs/ links into another part of the project (configs/):
        raise ValueError(f'runs/ points to {runs} inside the project: remove results by hand')   # never move that
    if out == top or top in out.parents and out.relative_to(top).parts[0] in ('configs', 'inputs', 'models'):
        raise ValueError(f'results of {cfg_rel} resolve to {out}: remove them by hand')
    return out


def delete_config(root: Path, cfg_rel: str, with_results: bool) -> dict:
    p = _inside(root, cfg_rel)
    if is_protected(root, cfg_rel):
        raise ValueError(f'{cfg_rel} is an example the demo needs (protected)')
    items = [p]
    if with_results:
        items.append(_results_dir(root, cfg_rel))        # refused (nothing moved) when output_dir is not under runs/
    return _to_trash(root, items, f'config_{p.stem}')


def delete_results(root: Path, cfg_rel: str) -> dict:
    out = _results_dir(root, cfg_rel)
    return _to_trash(root, [out], f'results_{out.name}')


def delete_changes(root: Path, rels) -> dict:
    """several change files at once (the What-if tab's "remove all"): one trash entry; protected ones are refused"""
    ps = []
    for rel in rels or []:
        p = _inside(root, rel)
        r = p.relative_to(root.resolve()).as_posix()
        if not r.startswith('configs/whatif/') or p.suffix not in ('.yaml', '.yml'):
            raise ValueError(f'{r}: only change files under configs/whatif/ can be removed here')
        if is_protected(root, r):
            raise ValueError(f'{r} is an example the demo needs (protected)')
        ps.append(p)
    if not ps:
        return dict(moved=0)
    return _to_trash(root, ps, f'changes_{len(ps)}')


def delete_change(root: Path, rel: str) -> dict:
    p = _inside(root, rel)
    rel = p.relative_to(root.resolve()).as_posix()      # normalized: configs/whatif/../x.yaml is configs/x.yaml
    if not rel.startswith('configs/whatif/') or p.suffix not in ('.yaml', '.yml'):
        raise ValueError('only change files under configs/whatif/ can be removed here')
    if is_protected(root, rel):
        raise ValueError(f'{rel} is an example the demo needs (protected)')
    return _to_trash(root, [p], f'change_{p.stem}')


def _private_dirs(page: Path, run_dir: Path) -> List[Path]:
    """the what-if work folder(s) a call page links to: <run>/<event>/whatif/<time>_... (never _base_*)"""
    out = []
    if not page.exists():
        return out
    for href in re.findall(r'(?:href|src)="([^"]+)"', page.read_text(errors='replace')):
        q = (page.parent / href).resolve()
        parts = q.parts
        if 'whatif' in parts:
            i = len(parts) - 1 - parts[::-1].index('whatif')
            if i + 1 < len(parts) and not parts[i + 1].startswith('_base_'):
                d = Path(*parts[:i + 2])
                if run_dir.resolve() in d.parents and d.is_dir() and d not in out:
                    out.append(d)
    return out


def remove_calls(root: Path, cfg_rel: str, pages: Optional[List[str]] = None, kind: Optional[str] = None) -> dict:
    """explain / what-if results of one run: the given pages (file names), or all of one kind ('explain', 'whatif')"""
    from .. import report
    run_dir = project._run_dir(root, cfg_rel)
    d = run_dir / 'report' / 'explain'
    hist = d / 'history.json'
    if not hist.exists():
        return dict(ok=True, moved=0, trash='')
    lock = report.history_lock(d)
    lock.__enter__()
    try:
        return _remove_calls(root, run_dir, d, hist, pages, kind, report)
    finally:
        lock.__exit__()


def _remove_calls(root, run_dir, d, hist, pages, kind, report) -> dict:
    H = json.loads(hist.read_text())
    if not pages and kind not in ('explain', 'whatif'):
        raise ValueError('give pages or kind: explain | whatif')
    if pages:                                    # a multi-case row takes its case pages with it
        groups = {h['group_id'] for h in H if h.get('page') in set(pages) and h.get('group_id')}
        pick = lambda h: h.get('page') in set(pages) or h.get('group') in groups
    else:
        pick = lambda h: h.get('kind') == kind
    gone = [h for h in H if pick(h)]
    items = []
    for h in gone:
        page = d / h['page']
        if h.get('kind') == 'whatif':
            items += [x for x in _private_dirs(page, run_dir) if x not in items]
        items.append(page)
    label = f'{kind}_results_{run_dir.name}' if not pages else f'{len(gone)}_result{"s" if len(gone) > 1 else ""}_{run_dir.name}'
    res = _to_trash(root, items, label)
    keep = [h for h in H if not pick(h)]
    hist.write_text(json.dumps(keep, indent=1))
    report.history_index(d, keep)
    return dict(res, calls=len(gone))


def trash_info(root: Path) -> dict:
    t = root / 'trash'
    if not t.exists():
        return dict(items=0, mb=0.0)
    size = sum(f.stat().st_size for f in t.rglob('*') if f.is_file())
    return dict(items=sum(1 for _ in t.iterdir()), mb=round(size / 1e6, 1))


def empty_trash(root: Path) -> dict:
    t = root / 'trash'
    info = trash_info(root)
    if t.exists():
        shutil.rmtree(t)
        with open(root / 'cmd.log', 'a') as f:
            f.write(f'# {time.strftime("%Y-%m-%d %H:%M:%S")} GUI: trash emptied ({info["items"]} item(s), '
                    f'{info["mb"]} MB deleted for good)\n')
    return dict(ok=True, **info)
