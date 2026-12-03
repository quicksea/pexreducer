# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""python3 -m pexreduce selftest: a few seconds, no simulator needed.

1. imports every module of the package (catches syntax and import errors in code the demo never runs, e.g. the GUI);
2. starts the GUI server on a free port and checks the page, the API and the safety rules (host, token, file paths);
3. checks the GUI's JavaScript syntax with `node --check` if node is installed (skipped otherwise).
"""
from __future__ import annotations
import importlib
import json
import pkgutil
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

PKG = Path(__file__).resolve().parent


def main(root: str = '.') -> int:
    ok, bad = [], []

    def check(name, cond, why=''):
        (ok if cond else bad).append(name)
        if not cond:
            print(f'  FAIL {name}' + (f': {why}' if why else ''))

    # 1. every module imports
    import pexreduce
    for m in pkgutil.walk_packages(pexreduce.__path__, 'pexreduce.'):
        if m.name.endswith('__main__'):
            continue
        try:
            importlib.import_module(m.name)
            ok.append(f'import {m.name}')
        except Exception as e:
            check(f'import {m.name}', False, f'{type(e).__name__}: {e}')

    # 2. the GUI server, in this process, on a free port
    from http.server import ThreadingHTTPServer
    try:
        from .gui import server
        from .gui.jobs import Queue
        from ._about import __version__
    except Exception:
        check('gui: server starts', False, 'the GUI code does not import (see above)')
        print(f'selftest: {len(ok)} of {len(ok) + len(bad)} checks passed')
        return 1
    r = Path(root).resolve()
    tmp = None
    if not (r / 'configs').is_dir():                     # outside a project: an empty one is enough
        tmp = Path(tempfile.mkdtemp(prefix='pexreduce_selftest_'))
        (tmp / 'configs').mkdir()
        r = tmp
    token = 'selftest-token'
    srv = ThreadingHTTPServer(('127.0.0.1', 0), lambda *a: None)
    port = srv.server_address[1]
    srv.RequestHandlerClass = server.make_handler(r, Queue(r), token, port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{port}'

    def req(path, data=None, headers=None):
        rq = urllib.request.Request(base + path, data=data, headers=headers or {}, method='POST' if data else 'GET')
        try:
            with urllib.request.urlopen(rq, timeout=20) as f:
                return f.status, f.read().decode(errors='replace')
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(errors='replace')

    try:
        code, page = req('/')
        check('gui: page loads', code == 200, f'HTTP {code}')
        check('gui: page filled in', all(k not in page for k in ('__TOKEN__', '__INIT__', '__STAMP__', '__VERSION__'))
              and __version__ in page, 'a placeholder was left in the page')
        for s in ('app.js', 'app.css'):
            code, _ = req('/static/' + s)
            check(f'gui: {s}', code == 200, f'HTTP {code}')
        code, body = req('/api/project')
        check('gui: /api/project', code == 200 and 'configs' in json.loads(body or '{}'), f'HTTP {code}')
        code, _ = req('/api/trash')
        check('gui: /api/trash', code == 200, f'HTTP {code}')
        code, _ = req('/api/delete', b'{"what":"trash"}', {'Content-Type': 'application/json'})
        check('gui: POST without token refused', code == 403, f'HTTP {code}')
        code, _ = req('/', headers={'Host': 'evil.example'})
        check('gui: foreign Host refused', code == 403, f'HTTP {code}')
        code, _ = req('/files/../../etc/passwd')
        check('gui: no files outside the project', code == 404, f'HTTP {code}')
    finally:
        srv.shutdown()
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)

    # 3. JavaScript syntax
    node = shutil.which('node')
    if node:
        p = subprocess.run([node, '--check', str(PKG / 'gui' / 'static' / 'app.js')], capture_output=True, text=True)
        check('gui: app.js syntax (node --check)', p.returncode == 0, p.stderr.strip()[-400:])
    else:
        print('  (node not installed: JavaScript syntax check skipped)')

    n_imp = sum(1 for x in ok if x.startswith('import '))
    print(f'selftest: {len(ok)} of {len(ok) + len(bad)} checks passed ({n_imp} modules imported, GUI checked)')
    return 1 if bad else 0
