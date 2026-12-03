# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Apply canvas action batches through the Analog Canvas command line (local workspace, no browser, no LLM).

Needs Node.js and analog-canvas/scripts/canvas-local.mjs (path via PEXREDUCE_CANVAS_CLI or the argument).
Writes <parent>/<name>/project.icproj.json and schematic.svg (+ schematic.png unless svg_only).
"""
from __future__ import annotations
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional

DEFAULT_CLI = os.environ.get('PEXREDUCE_CANVAS_CLI',
                             str(Path(__file__).resolve().parents[3] / 'analog-canvas/scripts/canvas-local.mjs'))


def available(cli: str = DEFAULT_CLI) -> Optional[str]:
    """None if usable, else the reason."""
    if not shutil.which('node'):
        return 'node not found'
    if not Path(cli).exists():
        return f'canvas CLI not found: {cli}'
    return None


def apply(batches: List[List[dict]], parent, name: str, title: str, cli: str = DEFAULT_CLI,
          version: Optional[str] = None, svg_only: bool = False) -> Dict[str, object]:
    parent = Path(parent).resolve()          # the CLI runs with cwd=parent: always absolute
    parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    if version:
        env['ANALOG_CANVAS_VERSION'] = version
    ws = parent / name
    if ws.exists():
        shutil.rmtree(ws)
    run = lambda *a: subprocess.run(['node', cli, *a], cwd=parent, env=env, capture_output=True, text=True)
    r = run('new', name, '--name', title)
    if r.returncode != 0:
        raise RuntimeError(f'canvas new failed: {r.stderr[-500:]}')
    report = {'workspace': str(ws), 'batches': []}
    for k, acts in enumerate(batches):
        doc = None
        if isinstance(acts, tuple):                    # (document id, actions): a sub-cell document
            doc, acts = acts
        if not acts:
            continue
        f = parent / f'_{name}_batch{k}.json'
        f.write_text(json.dumps(dict(actions=acts, **({'documentId': doc} if doc else {}))))
        r = run('call', name, 'apply_actions', f'@{f}')
        f.unlink()
        out = json.loads(r.stdout) if r.stdout.strip().startswith('{') else {'ok': False, 'message': r.stderr[-500:]}
        msg = out.get('message') or (out.get('error') or {}).get('message', '')
        issues = (out.get('error') or {}).get('issues') or out.get('issues') or []
        if issues:
            msg += ' | ' + '; '.join(f"{i.get('path')}: {i.get('message')}" for i in issues[:3])
        out.setdefault('message', msg)
        report['batches'].append(dict(n=len(acts), ok=bool(out.get('ok')), message=msg))
        if not out.get('ok'):
            report['error'] = out
            return report
    for fmt in (['svg'] if svg_only else ['svg', 'png']):
        run(fmt, name)
    report['files'] = sorted(p.name for p in ws.iterdir())
    return report
