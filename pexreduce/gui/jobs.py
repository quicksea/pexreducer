# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Job queue: one worker thread runs `python3 -m pexreduce ...` commands in order, keeps their live log and appends
every command with its wall-clock time and exit code to <root>/cmd.log.

Only commands built by `build_cmd` are run (no free-form shell): run (P1); explain, whatif (P2; whatif check = --check).
"""
from __future__ import annotations
import itertools
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Dict, List, Optional


def build_cmd(kind: str, args: dict, root: Path) -> List[str]:
    """-> argv after `python3 -m pexreduce`. Raises ValueError on anything not allowed."""
    cfg = _inside(root, args.get('config', ''), must_exist=True, suffix=('.yaml', '.yml'))
    if kind == 'run':
        argv = ['run', cfg]
        if args.get('no_verify'):
            argv.append('--no-verify')
        from ..config import LEVELS
        RERUN_NAMES = LEVELS + ('netlists', 'source')
        for key, opt in (('sim', '--sim'), ('netlists', '--netlists')):
            v = args.get(key)
            if v is None:
                continue
            v = [str(x).lower() for x in v]
            if any(x not in LEVELS for x in v):
                raise ValueError(f'{key}: levels are {", ".join(LEVELS)}')
            argv += [opt, ','.join(v) or 'none']
        rr = [str(x).lower() for x in (args.get('rerun') or [])]
        if any(x not in RERUN_NAMES for x in rr):          # the same names as the CLI's --rerun
            raise ValueError(f'rerun: netlists, source (internal events) or levels {", ".join(LEVELS)}')
        if rr:
            argv += ['--rerun', ','.join(rr)]
        if args.get('reuse_external'):                 # "also search other folders": existing folders only
            dirs = [str(x).strip() for x in (args.get('reuse_from') or []) if str(x).strip()]
            res = [str((root / d).resolve()) if not Path(d).is_absolute() else d for d in dirs]
            bad = [d for d in res if not Path(d).is_dir()]
            if bad:
                raise ValueError(f'reuse_from: not a folder: {", ".join(bad)}')
            argv += ['--reuse-from', *res]
        ev = [str(e).strip() for e in (args.get('events') or []) if str(e).strip()]
        bad = [e for e in ev if not re.match(r'^[A-Za-z0-9_][A-Za-z0-9_.:/\[\]-]*$', e)]
        if bad:                                          # an event name, never an option (--reuse-from ...)
            raise ValueError(f'events: names only (letters, digits, _ . : / [ ] -; not starting with -): {bad[0]!r}')
        if ev:
            argv += ['--events', *ev]
        return argv
    if kind == 'explain':                            # P2: one stage (or the stage list), reduced or polygon level
        if args.get('list'):
            return ['explain', cfg, '--list']
        mode = args.get('mode', 'reduced')
        if mode not in ('reduced', 'polygon', 'pi'):
            raise ValueError(f'mode: polygon, reduced or pi, not {mode!r}')
        if args.get('net'):                          # an input net (or any net by name)
            net = str(args['net'])
            if not re.match(r'^[A-Za-z0-9_./<>\[\]:@#$][A-Za-z0-9_./<>\[\]:@#$-]*$', net):   # never an option
                raise ValueError(f'net name {net!r}: letters, digits and _ . / < > [ ] : @ # $ - only')
            return ['explain', cfg, '--net', net] + (['--mode', mode] if mode != 'reduced' else [])
        stage = int(args.get('stage'))
        return ['explain', cfg, '--stage', str(stage)] + (['--mode', mode] if mode != 'reduced' else [])
    if kind == 'whatif':                             # P2: a change file; check = never simulate
        ch = _inside(root, args.get('changes', ''), must_exist=True, suffix=('.yaml', '.yml'))
        if not ch.startswith('configs/'):
            raise ValueError('change files must be under configs/')
        return ['whatif', cfg, '--changes', ch] + (['--check'] if args.get('check') else [])
    raise ValueError(f'job kind {kind!r} is not available (run, explain, whatif)')


def run_now(root: Path, argv: List[str], timeout: int = 120) -> tuple:
    """a quick read-only command (stage list, explain text for a prompt), logged like a job -> (rc, lines)"""
    with open(root / 'cmd.log', 'a') as f:
        f.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} python3 -m pexreduce {" ".join(argv)}   # GUI lookup\n')
    r = subprocess.run([sys.executable, '-m', 'pexreduce', *argv], cwd=root, capture_output=True, text=True,
                       timeout=timeout, env=dict(os.environ, PYTHONUNBUFFERED='1'))
    return r.returncode, (r.stdout + r.stderr).splitlines()


def _inside(root: Path, rel: str, must_exist=False, suffix=()) -> str:
    """a path given by the browser must stay inside the project folder"""
    if not rel:
        raise ValueError('missing path')
    p = (root / rel).resolve()
    if root.resolve() not in p.parents:
        raise ValueError(f'path outside the project: {rel}')
    if must_exist and not p.is_file():
        raise ValueError(f'no such file: {rel}')
    if suffix and p.suffix not in suffix:
        raise ValueError(f'unexpected file type: {rel}')
    return str(p.relative_to(root.resolve()))


class Job:
    def __init__(self, jid: int, kind: str, argv: List[str], label: str):
        self.id, self.kind, self.argv, self.label = jid, kind, argv, label
        self.state = 'queued'                 # queued | running | done | failed | stopped
        self.rc: Optional[int] = None
        self.t_queued, self.t_start, self.t_end = time.time(), None, None
        self.lines: List[str] = []
        self.proc: Optional[subprocess.Popen] = None
        self.root: Optional[Path] = None

    def info(self, since: int = 0) -> dict:
        now = self.t_end or time.time()
        page = next((ln[len('page: '):].strip() for ln in reversed(self.lines) if ln.startswith('page: ')), '')
        try:                                          # project-relative, for /files/
            page = str(Path(page).resolve().relative_to(self.root.resolve())) if page else ''
        except (ValueError, AttributeError):
            pass
        return dict(id=self.id, kind=self.kind, label=self.label, state=self.state, rc=self.rc, page=page,
                    cmd='python3 -m pexreduce ' + ' '.join(self.argv),
                    started=time.strftime('%H:%M:%S', time.localtime(self.t_start)) if self.t_start else '',
                    elapsed=round(now - self.t_start, 1) if self.t_start else 0,
                    n=len(self.lines), lines=self.lines[since:])


class Queue:
    def __init__(self, root: Path):
        self.root = root
        self.jobs: Dict[int, Job] = {}
        self.pending: deque = deque()
        self.ids = itertools.count(1)
        self.cv = threading.Condition()
        threading.Thread(target=self._worker, daemon=True).start()

    def submit(self, kind: str, args: dict) -> Job:
        argv = build_cmd(kind, args, self.root)
        with self.cv:
            j = Job(next(self.ids), kind, argv, args.get('label') or ' '.join(argv[:2]))
            j.root = self.root
            self.jobs[j.id] = j
            self.pending.append(j)
            self.cv.notify()
        return j

    def stop(self, jid: int) -> bool:
        with self.cv:
            j = self.jobs.get(jid)
            if j is None:
                return False
            if j.state == 'queued':
                self.pending.remove(j)
                j.state = 'stopped'
                return True
        if j.state == 'running' and j.proc:
            try:                                      # the whole group: pexreduce and the simulators it started
                os.killpg(j.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            return True
        return False

    def list(self) -> List[dict]:
        return [dict(j.info(len(j.lines)), lines=[]) for j in sorted(self.jobs.values(), key=lambda x: -x.id)]

    def _log(self, text: str) -> None:
        with open(self.root / 'cmd.log', 'a') as f:
            f.write(text + '\n')

    def _worker(self) -> None:
        while True:
            with self.cv:
                while not self.pending:
                    self.cv.wait()
                j = self.pending.popleft()
                j.state, j.t_start = 'running', time.time()
            stamp = time.strftime('%Y-%m-%d %H:%M:%S')
            self._log(f'{stamp} python3 -m pexreduce {" ".join(j.argv)}   # GUI job {j.id}')
            env = dict(os.environ, PYTHONUNBUFFERED='1')
            try:
                j.proc = subprocess.Popen([sys.executable, '-u', '-m', 'pexreduce', *j.argv], cwd=self.root, env=env,
                                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                          start_new_session=True)     # own process group, so Stop reaches Spectre
                for line in j.proc.stdout:
                    j.lines.append(line.rstrip('\n'))
                j.rc = j.proc.wait()
            except Exception as e:                       # e.g. python not found
                j.lines.append(f'GUI: could not start the job: {e}')
                j.rc = -1
            j.t_end = time.time()
            j.state = 'stopped' if j.rc in (-15, -9) else ('done' if j.rc == 0 else 'failed')
            self._log(f'# {time.strftime("%Y-%m-%d %H:%M:%S")} GUI job {j.id}: {j.state}, exit {j.rc}, '
                      f'{j.t_end - j.t_start:.0f} s')
