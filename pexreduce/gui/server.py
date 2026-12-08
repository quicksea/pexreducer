# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""HTTP server for the GUI. Standard library only; listens on 127.0.0.1.

GET  /                       the app (static/index.html, with this session's token)
GET  /static/<file>          app.js, app.css
GET  /files/<path>           read-only project files (reports, drawings, netlists); never outside the project or .git
GET  /api/project            project folder + configs with their last run
GET  /api/config?path=       one config: resolved info + YAML text
GET  /api/jobs               all jobs (no log lines)
GET  /api/jobs/<id>?since=N  one job + log lines from N
POST /api/jobs               {kind: run, config, no_verify, events}  -> job      (needs the X-Token header)
POST /api/jobs/<id>/stop                                             -> stopped  (needs the X-Token header)
POST /api/config/check       {name, text}: pasted YAML checked by the config loader, as if it were configs/<name>
POST /api/config/save        {name, text}: same check, then write configs/<name> (never overwrites; logged)
POST /api/config/levels      {config, levels}: rewrite the levels: section of that config (old file to trash/)
GET  /api/stages?config=      path stages (run.json, else `explain --list`)
GET  /api/history?config=     explain / what-if calls of that run (newest first)
GET  /api/changes?config=     change files under configs/whatif/ (mine = written for this design)
POST /api/change/save        {name, text}: pasted change file -> configs/whatif/gui/<time>_<name>.yaml (logged)
POST /api/prompt             {config, kind: config|whatif, request, picks, names, polygon, fix: {text, error}}
POST /api/delete             {what: config|results|change|changes|calls|trash, ...}: move to trash/ (refused while a job runs)
GET  /api/trash              trash size
POST /api/jobs also takes kind explain {config, stage, mode} and whatif {config, changes, check}.

Safety: bound to 127.0.0.1; the Host header must be 127.0.0.1 or localhost (blocks DNS rebinding); every POST needs
the per-session token embedded in the page (blocks other web pages from starting jobs).
"""
from __future__ import annotations
import json
import mimetypes
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import manage, project
from .._about import STAMP, __version__
from .jobs import Queue

STATIC = Path(__file__).parent / 'static'


def make_handler(root: Path, queue: Queue, token: str, port: int):
    allowed_hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}

    class H(BaseHTTPRequestHandler):
        server_version = 'pexreduce-gui'

        def log_message(self, fmt, *a):          # quiet console
            pass

        def _send(self, code, body: bytes, ctype='application/json; charset=utf-8', csp=None):
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            if csp:                                      # an SVG opened on its own: no script runs in it
                self.send_header('Content-Security-Policy', csp)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            from ..report import finite                  # a NaN in old history files: null, not invalid JSON
            self._send(code, json.dumps(finite(obj)).encode())

        def _err(self, code, msg):
            self._json({'error': msg}, code)

        def _host_ok(self) -> bool:
            if self.headers.get('Host', '') not in allowed_hosts:
                self._err(403, 'bad host')
                return False
            return True

        # ---------------------------------------------------------------- GET
        def do_GET(self):
            if not self._host_ok():
                return
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            path = unquote(u.path)
            try:
                if path in ('/', '/index.html'):
                    init = dict(root=str(root), configs=project.configs(root, with_text=True))
                    blob = json.dumps(init).replace('</', '<\\/')        # first paint without a fetch
                    html = (STATIC / 'index.html').read_text().replace('__TOKEN__', token).replace('__INIT__', blob)
                    html = html.replace('__STAMP__', STAMP).replace('__VERSION__', __version__)
                    return self._send(200, html.encode(), 'text/html; charset=utf-8')
                if path.startswith('/static/'):
                    f = (STATIC / path[len('/static/'):]).resolve()
                    if STATIC.resolve() not in f.parents or not f.is_file():
                        return self._err(404, 'not found')
                    return self._send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or 'text/plain')
                if path.startswith('/files/'):
                    return self._file(path[len('/files/'):])
                if path == '/api/project':
                    return self._json(dict(root=str(root), configs=project.configs(root)))
                if path == '/api/config':
                    p = (root / q.get('path', '')).resolve()
                    if root.resolve() not in p.parents or not p.is_file() or p.suffix not in ('.yaml', '.yml'):
                        return self._err(404, 'no such config')
                    return self._json(dict(project.config_info(root, p), text=p.read_text()))
                if path == '/api/jobs':
                    return self._json(queue.list())
                if path in ('/api/stages', '/api/history'):
                    cfg = self._cfg(q.get('config', ''))
                    fn = project.stages if path == '/api/stages' else project.history
                    return self._json(fn(root, cfg))
                if path == '/api/reuse':                  # Run page: Search existing results
                    cfg = self._cfg(q.get('config', ''))
                    return self._json(project.reuse_status(root, cfg, q.get('external') == '1',
                                                           [d for d in q.get('dirs', '').split(',') if d.strip()]))
                if path == '/api/names':                  # Name lookup tab
                    from . import lookup
                    cfg = self._cfg(q.get('config', ''))
                    return self._json(lookup.search(root, cfg, q.get('q', ''), q.get('event', ''), q.get('tol', '')))
                if path == '/api/names/complete':         # Name lookup: autocomplete
                    from . import lookup
                    cfg = self._cfg(q.get('config', ''))
                    return self._json(lookup.complete(root, cfg, q.get('q', ''), q.get('event', ''), q.get('tol', '')))
                if path == '/api/locate':
                    from . import lookup
                    cfg = self._cfg(q.get('config', ''))
                    return self._json(lookup.locate(root, cfg, q.get('event', ''), q.get('tol', ''),
                                                    q.get('view', 'reduced'), q.get('kind', 'net'), q.get('name', ''),
                                                    [x for x in q.get('nodes', '').split(',') if x]))
                if path == '/api/trash':
                    return self._json(manage.trash_info(root))
                if path == '/api/changes':
                    cfg = self._cfg(q['config']) if q.get('config') else ''
                    return self._json(project.change_files(root, cfg))
                if path.startswith('/api/jobs/'):
                    j = queue.jobs.get(int(path.rsplit('/', 1)[1]))
                    if j is None:
                        return self._err(404, 'no such job')
                    return self._json(j.info(int(q.get('since', 0))))
                return self._err(404, 'not found')
            except ValueError as e:
                return self._err(400, str(e))
            except Exception as e:
                return self._err(500, f'{type(e).__name__}: {e}')

        def _cfg(self, rel: str) -> str:
            from .jobs import _inside
            return _inside(root, rel, must_exist=True, suffix=('.yaml', '.yml'))

        def _file(self, relpath: str):
            f = (root / relpath).resolve()
            if root.resolve() not in f.parents or '.git' in f.relative_to(root.resolve()).parts or not f.is_file():
                return self._err(404, 'not found')
            ctype = mimetypes.guess_type(f.name)[0] or 'text/plain'
            if f.suffix in ('.sp', '.cdl', '.yaml', '.yml', '.log', '.md', '.csv', '.scs', '.dspf'):
                ctype = 'text/plain; charset=utf-8'
            csp = "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:" if f.suffix == '.svg' else None
            size = f.stat().st_size
            if size <= (8 << 20):
                return self._send(200, f.read_bytes(), ctype, csp)
            self.send_response(200)                      # a large file (a DSPF, a netlist): in chunks, never whole
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(size))
            self.send_header('Cache-Control', 'no-store')
            if csp:
                self.send_header('Content-Security-Policy', csp)
            self.end_headers()
            with open(f, 'rb') as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b''):
                    self.wfile.write(chunk)

        # ---------------------------------------------------------------- POST
        def do_POST(self):
            if not self._host_ok():
                return
            if self.headers.get('X-Token') != token:
                return self._err(403, 'missing or wrong token (reload the page)')
            try:
                n = int(self.headers.get('Content-Length', 0))
                body = json.loads(self.rfile.read(n) or b'{}')
                path = urlparse(self.path).path
                if path == '/api/jobs':
                    j = queue.submit(body.get('kind', ''), body)
                    return self._json(j.info())
                if path == '/api/config/check':
                    return self._json(project.check_text(root, body.get('name', ''), body.get('text', '')))
                if path == '/api/config/save':
                    return self._json(project.save_text(root, body.get('name', ''), body.get('text', '')))
                if path == '/api/config/levels':           # write the run levels into the config itself
                    if any(j.state in ('running', 'queued') for j in queue.jobs.values()):
                        return self._err(409, 'a job is running; save the levels when it has finished')
                    return self._json(project.save_levels(root, self._cfg(body['config']), body.get('levels') or {}))
                if path == '/api/delete':                  # moves to trash/ (see manage.py)
                    if any(j.state in ('running', 'queued') for j in queue.jobs.values()):
                        return self._err(409, 'a job is running; remove things when it has finished')
                    w = body.get('what')
                    if w == 'config':
                        return self._json(manage.delete_config(root, self._cfg(body['config']), bool(body.get('results'))))
                    if w == 'results':
                        return self._json(manage.delete_results(root, self._cfg(body['config'])))
                    if w == 'change':
                        return self._json(manage.delete_change(root, body.get('path', '')))
                    if w == 'changes':
                        return self._json(manage.delete_changes(root, body.get('paths') or []))
                    if w == 'calls':
                        return self._json(manage.remove_calls(root, self._cfg(body['config']), body.get('pages') or None,
                                                              body.get('kind')))
                    if w == 'trash':
                        return self._json(manage.empty_trash(root))
                    return self._err(400, 'what: config | results | change | calls | trash')
                if path == '/api/change/save':
                    return self._json(project.save_change(root, body.get('name', ''), body.get('text', '')))
                if path == '/api/prompt':
                    cfg = self._cfg(body['config']) if body.get('config') else ''
                    return self._json(project.prompt(root, cfg, body.get('kind', 'whatif'), body.get('request', ''),
                                                     body.get('picks') or [], bool(body.get('names', True)),
                                                     bool(body.get('polygon', True)), body.get('fix')))
                if path.startswith('/api/jobs/') and path.endswith('/stop'):
                    return self._json(dict(stopped=queue.stop(int(path.split('/')[3]))))
                return self._err(404, 'not found')
            except ValueError as e:
                return self._err(400, str(e))
            except Exception as e:
                return self._err(500, f'{type(e).__name__}: {e}')

    return H


def main(root='.', port=8765, browser=True) -> int:
    root = Path(root).resolve()
    if not (root / 'configs').is_dir():
        raise SystemExit(f'{root}: no configs/ folder; start the GUI from the project folder (or use --root)')
    token = secrets.token_urlsafe(16)
    queue = Queue(root)
    srv = ThreadingHTTPServer(('127.0.0.1', port), make_handler(root, queue, token, port))
    url = f'http://127.0.0.1:{port}/'
    print(f'{STAMP}\npexreduce GUI: {url}   (project {root}; local only; Ctrl+C to stop)')
    if browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print('\nstopped')
    return 0
