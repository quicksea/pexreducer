# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""HTML reports (pure Python, no external files).

  runs/<name>/report/index.html            run report: commands, levels table (netlists, sims, R/Cg/Cc/MOSFET,
                                           errors, times), links to schematics, stage table, explain history link
  runs/<name>/report/explain/index.html    history of explain / whatif calls (newest first) + what-if comparison
  runs/<name>/report/explain/<time>_<kind>_<what>.html   one self-contained page per explain / whatif call

explain / whatif record structured findings with table(...) / note(...) while they run; __main__ captures the
console text and calls finish(...), which writes the page (with the drawings it produced) and updates the history.
"""
from __future__ import annotations
from ._about import STAMP
import html
import io
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import List, Optional

CSS = """footer.about { margin:28px 0 8px; font-size:11px; color:#888; }

body{font-family:system-ui,sans-serif;margin:24px;max-width:1300px;color:#222}
h1{font-size:20px;margin-bottom:4px} h2{font-size:16px;margin-top:28px;border-bottom:1px solid #ccc}
h3{font-size:14px;margin-bottom:4px}
table{border-collapse:collapse;margin:6px 0 10px 0;font-size:13px}
th,td{border:1px solid #ccc;padding:3px 8px;text-align:left;vertical-align:top}
th{background:#f2f2f2} td.n{text-align:right;font-family:monospace}
.pass{color:#080;font-weight:bold} .fail{color:#b00;font-weight:bold}
pre{background:#f7f7f7;border:1px solid #ddd;padding:8px;font-size:12px;overflow-x:auto}
code{background:#f2f2f2;padding:1px 3px} .muted{color:#666;font-size:12px}
img.svg{max-width:100%;border:1px solid #ddd;margin:6px 0;background:#fff}
"""


def _e(x) -> str:
    return html.escape(str(x))


def _td(v) -> str:
    s = str(v)
    cls = ''
    if s in ('PASS', 'FAIL'):
        cls = ' class="pass"' if s == 'PASS' else ' class="fail"'
    elif re.fullmatch(r'[-+]?[\d.,]+(e[-+]?\d+)?\s*(%|ps|ohm|fF|s)?', s.strip()):
        cls = ' class="n"'
    return f'<td{cls}>{v if isinstance(v, _Raw) else _e(s)}</td>'


class _Raw(str):
    """already-HTML cell content (links)"""


def link(href: str, text: str) -> _Raw:
    return _Raw(f'<a href="{_e(href)}">{_e(text)}</a>')


def table_html(head, rows) -> str:
    out = ['<table><tr>' + ''.join(f'<th>{_e(h)}</th>' for h in head) + '</tr>']
    for r in rows:
        out.append('<tr>' + ''.join(_td(v) for v in r) + '</tr>')
    return '\n'.join(out) + '</table>'


def _doc(title, body) -> str:
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>{_e(title)}</title>'
            f'<style>{CSS}</style></head><body>\n{body}\n'
            f'<footer class="about">{_e(STAMP)}</footer></body></html>\n')


def rel(target, frm_dir) -> str:
    return os.path.relpath(str(Path(target).resolve()), str(Path(frm_dir).resolve()))


# ------------------------------------------------------------------ per-call pages (explain / whatif)
class Page:
    def __init__(self, kind: str):
        self.kind = kind
        self.run_dir: Optional[Path] = None
        self.event = ''
        self.what = ''           # scope label (stages / insts / nets)
        self.mode = ''
        self.headline = ''
        self.blocks: List[tuple] = []     # ('table', title, head, rows, note) | ('note', text)
        self.metrics: dict = {}           # whatif: {metric: (base, new)}
        self.changes = ''                 # whatif: one-line change summary
        self.extra: dict = {}             # more history fields (multi-case what-if: group_id, cases)


REC: Optional[Page] = None


def finite(x):
    """x with every NaN / inf float as None (JSON has no NaN: a browser cannot parse it)"""
    import math
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, dict):
        return {k: finite(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [finite(v) for v in x]
    return x


def start(kind: str) -> Page:
    global REC
    REC = Page(kind)
    return REC


def set_run(run_dir, event):
    if REC is not None:
        REC.run_dir, REC.event = Path(run_dir), event


def table(title, head, rows, note=''):
    if REC is not None:
        REC.blocks.append(('table', title, list(head), [list(r) for r in rows], note))


def note(text):
    if REC is not None:
        REC.blocks.append(('note', text))


class Tee(io.TextIOBase):
    def __init__(self, orig):
        self.orig, self.buf = orig, io.StringIO()

    def write(self, s):
        self.orig.write(s)
        self.buf.write(s)
        return len(s)

    def flush(self):
        self.orig.flush()


_PATH = re.compile(r'(/[^\s()\'",]+\.(?:svg|txt|sp|html|yaml))')


def finish(argv: List[str], console: str, rc: int) -> Optional[Path]:
    """write the page of this call + update the history; returns the page path"""
    p = REC
    if p is None or p.run_dir is None:
        return None
    d = p.run_dir / 'report' / 'explain'
    d.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime('%Y%m%d_%H%M%S')
    slug = re.sub(r'[^A-Za-z0-9_+-]+', '_', f'{p.kind}_{p.mode}_{p.what}')[:60].strip('_')
    page = d / f'{stamp}_{slug}.html'
    k = 2
    while True:                                  # claim the name atomically (parallel cases)
        try:
            open(page, 'x').close()
            break
        except FileExistsError:
            page = d / f'{stamp}_{slug}_{k}.html'; k += 1
    cmd = 'pexreduce ' + ' '.join(argv)
    body = [f'<h1>{_e(p.kind)}{" (" + _e(p.mode) + ")" if p.mode else ""}: {_e(p.what or "")}</h1>',
            f'<div class="muted">{_e(time.strftime("%Y-%m-%d %H:%M:%S"))} · event {_e(p.event)} · exit {rc} · '
            f'<a href="index.html">history</a> · <a href="../index.html">run report</a></div>',
            f'<h2>Command</h2><pre>{_e(cmd)}</pre>']
    if p.headline:
        body.append(f'<p><b>{_e(p.headline)}</b></p>')
    if p.blocks:
        body.append('<h2>Key findings</h2>')
    for b in p.blocks:
        if b[0] == 'table':
            _, title, head, rows, nt = b
            body.append(f'<h3>{_e(title)}</h3>' + table_html(head, rows) + (f'<div class="muted">{_e(nt)}</div>' if nt else ''))
        else:
            body.append(f'<p>{_e(b[1])}</p>')
    files = []
    for m in _PATH.findall(console):
        if m not in files and Path(m).exists():
            files.append(m)
    svgs = [f for f in files if f.endswith('.svg')]
    if svgs:
        body.append('<h2>Drawings</h2>')
        for f in svgs:
            r = rel(f, d)
            body.append(f'<h3><a href="{_e(r)}">{_e(Path(f).name)}</a></h3><img class="svg" src="{_e(r)}">')
    if files:
        body.append('<h2>Files</h2><ul>' + ''.join(f'<li><a href="{_e(rel(f, d))}">{_e(f)}</a></li>' for f in files) + '</ul>')
    body.append(f'<h2>Console output</h2><details open><summary>full text</summary><pre>{_e(console)}</pre></details>')
    page.write_text(_doc(f'{p.kind} {p.what}', '\n'.join(body)))
    entry = dict(time=time.strftime('%Y-%m-%d %H:%M:%S'), kind=p.kind, mode=p.mode, what=p.what, event=p.event,
                 cmd=cmd, headline=p.headline, page=page.name, rc=rc, changes=p.changes,
                 metrics={k: list(v) for k, v in p.metrics.items()}, **p.extra)
    if os.environ.get('PEXREDUCE_GROUP'):                 # one case of a multi-case what-if
        entry['group'] = os.environ['PEXREDUCE_GROUP']
    with history_lock(d):                                 # parallel cases finish at the same time
        hist = d / 'history.json'
        H = json.loads(hist.read_text()) if hist.exists() else []
        H.append(finite(entry))
        tmp = hist.with_name(f'history.json.{os.getpid()}')
        tmp.write_text(json.dumps(finite(H), indent=1))   # NaN / inf -> null: valid JSON for the browser
        tmp.replace(hist)
        history_index(d, H)
    return page


class history_lock:
    """an exclusive lock on <dir>/history.lock while history.json is read and rewritten"""
    def __init__(self, d: Path):
        self.f = open(Path(d) / 'history.lock', 'w')

    def __enter__(self):
        import fcntl
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        import fcntl
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def history_index(d: Path, H: list) -> None:
    rows = [[h['time'], h['kind'] + (' (case)' if h.get('group') else ''), h.get('mode', ''), h.get('what', ''),
             h.get('headline', ''), link(h['page'], 'open'), h['cmd']] for h in reversed(H)]
    body = ['<h1>explain / whatif history</h1>',
            '<div class="muted"><a href="../index.html">run report</a> · newest first · one page per call</div>',
            table_html(['time', 'kind', 'mode', 'scope', 'headline', 'page', 'command'], rows)]
    wi = [h for h in H if h['kind'] == 'whatif' and h.get('metrics')]
    if wi:
        body.append('<h2>What-if comparison (same scope side by side)</h2>')
        by = {}
        for h in wi:
            by.setdefault(h['what'], []).append(h)
        for what, hs in by.items():
            keys = []
            for h in hs:
                keys += [k for k in h['metrics'] if k not in keys and k.endswith('delay_ps')]
            rows = []
            for h in reversed(hs):
                rows.append([h['time'], h['mode'], h.get('changes', '')] +
                            [(f"{100 * (h['metrics'][k][1] - h['metrics'][k][0]) / h['metrics'][k][0]:+.2f}%"
                              if k in h['metrics'] and h['metrics'][k][0] else '') for k in keys] +
                            [link(h['page'], 'open')])
            body.append(f'<h3>{_e(what)}</h3>' + table_html(['time', 'mode', 'changes'] + keys + ['page'], rows))
    (d / 'index.html').write_text(_doc('explain / whatif history', '\n'.join(body)))


def ensure_history(run_dir) -> Path:
    d = Path(run_dir) / 'report' / 'explain'
    d.mkdir(parents=True, exist_ok=True)
    hist = d / 'history.json'
    history_index(d, json.loads(hist.read_text()) if hist.exists() else [])
    return d / 'index.html'


# ------------------------------------------------------------------ run report
def run_report(out: Path, cfg: dict, argv: List[str], events: List[dict], total_s: float, code: int) -> Path:
    """events: [{name, trigger, outputs, levels:[{level, netlist, sim, R, Cg, Cc, MOSFET, metrics:{k:(v, err)},
    worst, status, time_s}], schematic, prelayout, stages:[...], steps:[(step, s)]}]"""
    d = out / 'report'
    d.mkdir(parents=True, exist_ok=True)
    hist = ensure_history(out)
    cfgp = out / 'config.resolved.yaml'
    cfg_src = argv[1] if len(argv) > 1 else ''
    body = [f'<h1>pexreduce run: {_e(cfg["name"])}</h1>',
            f'<div class="muted">{_e(time.strftime("%Y-%m-%d %H:%M:%S"))} · total {total_s:.0f} s · exit {code} · '
            f'target {100 * float(cfg["verify"]["target"]):.1f}% per metric</div>']
    sim = cfg['simulator']
    body.append('<h2>1. Commands</h2>')
    ev0 = events[0]['name'] if events else ''
    body.append('<pre>' + _e('\n'.join([
        '# this run',
        'pexreduce ' + ' '.join(argv),
        '',
        '# next: inspect the path (each call writes its own page into report/explain/)',
        f'pexreduce explain {cfg_src} --list',
        f'pexreduce explain {cfg_src} --stage 1 2 3            # reduced mode: layer Pareto + RC drawing per stage',
        f'pexreduce explain {cfg_src} --stage 3 --mode polygon  # shape chain, RC schematic, layout',
        f'pexreduce whatif  {cfg_src} --changes my_change.yaml   # scope, scale / set / devices / insert, sim: true',
        f'pexreduce whatif  {cfg_src} --changes my_change.yaml --check   # what would change, no simulation'])) + '</pre>')
    body.append(f'<p>config: <a href="{_e(rel(cfgp, d))}">config.resolved.yaml</a> · netlist '
                f'<code>{_e(cfg["input"]["netlist"])}</code> (top {_e(cfg["input"]["top"])}) · corner '
                f'{_e(", ".join(Path(i).name for i in sim["includes"]))}, '
                f'{_e(" ".join(f"{k}={v}" for k, v in cfg["supplies"].items()))} V, {_e(sim["temp"])} °C</p>')
    for ev in events:
        body.append(f'<h2>2. Event {_e(ev["name"])}: levels, reduction and simulation error</h2>')
        body.append(f'<p>trigger {_e(ev.get("trigger", ""))} → outputs {_e(", ".join(ev.get("outputs", [])))}</p>')
        if ev.get('note'):
            body.append(f'<p class="fail">{_e(ev["note"])}</p>')
        mk = []
        for lv in ev['levels']:
            mk += [k for k in lv.get('metrics', {}) if k not in mk]
        rows = []
        for lv in ev['levels']:
            rows.append([lv['level'], lv['R'], lv['Cg'], lv['Cc'], lv['MOSFET'],
                         (f"{lv['worst']}%" if lv.get('worst') not in (None, '') else ''), lv.get('status', ''),
                         (_Raw(f'<code title="large file: open it in your editor">{_e(lv["netlist"])}</code>')
                          if lv['level'] == 'full DSPF' else link(rel(lv['netlist'], d), Path(lv['netlist']).name))
                         if lv.get('netlist') else '',
                         link(rel(lv['sim'], d), 'sim dir') if lv.get('sim') and Path(lv['sim']).exists() else '',
                         f"{lv['time_s']:.1f} s" if lv.get('time_s') is not None else ''])
        body.append(table_html(['level', 'R', 'Cg', 'Cc', 'MOSFET', 'worst err', 'status', 'netlist', 'simulation',
                                'sim time'], rows))
        if mk:
            levs = ev['levels']
            mrows = []
            for k in mk:
                r = [k]
                for lv in levs:
                    v = lv.get('metrics', {}).get(k)
                    r.append('' if v is None else (f'{v[0]:.2f}' if v[1] is None else f'{v[0]:.2f} ({v[1]:+.3f}%)'))
                mrows.append(r)
            body.append('<h3>Metrics (ps) and error vs the full DSPF</h3>' +
                        table_html(['metric'] + [lv['level'] for lv in levs], mrows))
        body.append('<div class="muted">R / Cg (ground C, incl. couplings to static nets grounded by the path cut) / '
                    'Cc (coupling between switching nets) / MOSFET counts; error vs the full DSPF; time = that '
                    'level\'s simulation (full: also the reference). MOSFETs are never reduced.</div>')
        wv = ev.get('waves') or {}
        if wv.get('waterfall') and Path(wv['waterfall']).exists():
            body.append('<h3>Path waveforms (full DSPF)</h3>')
            if wv.get('moves'):
                body.append('<p class="fail">Input pins that move after the trigger: ' + _e(', '.join(
                    f'{p} at {tm * 1e9:.3f} ns' for p, tm in wv['moves'])) + ' (red dashed lines in the chart).</p>')
            body.append(f'<p><img src="{_e(rel(wv["waterfall"], d))}" style="max-width:100%"></p>')
            if wv.get('neighbours') and Path(wv['neighbours']).exists():
                body.append(f'<p><img src="{_e(rel(wv["neighbours"], d))}" style="max-width:100%"></p>')
            if wv.get('rows'):
                body.append(table_html(['path net (victim)', 'coupled net that moves', 'Cc', 'share of victim C',
                                        'treatment in the cut', 'ΔV aggressor / victim over the edge',
                                        'Miller k (info)'], wv['rows']))
            else:
                body.append('<div class="muted">No coupled net that moves during the event (Cc ≥ 1 % of a path '
                            'net\'s C).</div>')
        if ev.get('steps'):
            body.append('<h3>Step times</h3>' + table_html(['step', 'time'], [[s, f'{t:.1f} s'] for s, t in ev['steps']]))
        body.append('<h2>3. Schematics</h2><ul>')
        for lab, key in (('reduced netlist (gate level, cell pages at transistor level)', 'schematic'),
                         ('pre-layout CDL', 'prelayout')):
            v = ev.get(key)
            if v and Path(v).exists():
                body.append(f'<li><a href="{_e(rel(v, d))}">{_e(lab)}</a></li>')
            elif v:
                body.append(f'<li>{_e(lab)}: {_e(v)}</li>')
        body.append('</ul>')
        if ev.get('stages'):
            body.append('<h3>Stages (for explain / whatif --stage K)</h3>' + table_html(
                ['stage', 'segment', 'driver cell', 'R max (driver→receiver)', 'R total (sum)', 'Cg', 'Cc', 'elements'],
                [[s['stage'], ', '.join(s['ids']) or s['net'], s.get('cell', ''), s.get('R', ''), s.get('Rt', ''), s.get('Cg', ''),
                  s.get('Cc', ''), s.get('n', '')] for s in ev['stages']]))
    body.append(f'<h2>4. Explain / what-if pages</h2><p><a href="{_e(rel(hist, d))}">history of explain and whatif '
                f'calls</a> (one page per call, newest first; grows as you work interactively)</p>')
    p = d / 'index.html'
    p.write_text(_doc(f'pexreduce {cfg["name"]}', '\n'.join(body)))
    try:                                              # the same facts as data (read by the GUI)
        import json
        keep = ('stage', 'ids', 'net', 'driver', 'receivers', 'cell', 'R', 'Rt', 'Cg', 'Cc', 'n')
        evs = [dict(name=ev['name'], trigger=ev.get('trigger', ''), outputs=ev.get('outputs', []), note=ev.get('note', ''),
                    stages=[{k: s.get(k) for k in keep} for s in ev.get('stages') or []],
                    schematic=str(ev.get('schematic') or ''),
                    levels=[{k: lv.get(k) for k in ('level', 'R', 'Cg', 'Cc', 'MOSFET', 'worst', 'status', 'netlist')}
                            for lv in ev.get('levels', [])]) for ev in events]
        (d / 'run.json').write_text(json.dumps(dict(name=cfg['name'], time=time.strftime('%Y-%m-%d %H:%M:%S'),
                                                    exit=code, events=evs), indent=1, default=str))
    except Exception:
        pass
    return p


# ------------------------------------------------------------------ block mode (block.py)
def _si(v) -> str:
    """1.734e-10 -> 173.4p (SPICE prefixes, 4 digits)"""
    if v == 0:
        return '0'
    m, u = 1e-15, 'f'
    for f, x in ((1e-15, 'f'), (1e-12, 'p'), (1e-9, 'n'), (1e-6, 'u'), (1e-3, 'm'), (1, ''), (1e3, 'k'), (1e6, 'meg')):
        if abs(v) >= f:
            m, u = f, x
    t = f'{v / m:.4g}'
    return t + u


def block_report(out: Path, cfg: dict, argv: List[str], levels: List[dict], ref: dict, names: List[str],
                 total_s: float, code: int, notes: List[str] = (), extras: Optional[dict] = None) -> Path:
    """levels: [{level, label, netlist, stats, sim_dir, testbench, measures, result: {err, worst, bad, status},
    time_s, init}]; ref: the full-DSPF measures"""
    d = out / 'report'
    d.mkdir(parents=True, exist_ok=True)
    v = cfg['verify']
    tb = Path(cfg['testbench'])
    body = [f'<h1>pexreduce run (block mode): {_e(cfg["name"])}</h1>',
            f'<div class="muted">{_e(time.strftime("%Y-%m-%d %H:%M:%S"))} · total {total_s:.0f} s · exit {code} · '
            f'target {100 * float(v["target"]):.1f}% per measure' +
            (_e(' · absolute: ' + ', '.join(f'{k} {x:g}' for k, x in v['abs'].items())) if v['abs'] else '') + '</div>',
            ''.join(f'<p class="fail">{_e(n)}</p>' for n in notes if not n.startswith('tol ')),
            '<h2>1. Commands</h2><pre>' + _e('pexreduce ' + ' '.join(argv)) + '</pre>',
            f'<p>config: <a href="{_e(rel(out / "config.resolved.yaml", d))}">config.resolved.yaml</a> · netlist '
            f'<code>{_e(cfg["input"]["netlist"])}</code> · testbench <code>{_e(tb.name)}</code> '
            f'(<code>{{NETLIST}}</code> = each level; one copy per level below)</p>']
    ini = cfg.get('init') or {}
    if ini.get('nets'):
        body.append(f'<p>start state: {_e(ini.get("mode", "nodeset"))} on {len(ini["nets"])} nets inside '
                    f'{_e(ini["instance"])}</p>')
    body.append('<h2>2. Levels</h2>')
    rows = []
    for L in levels:
        st = L.get('stats') or {}
        r = L.get('result') or {}
        sd = Path(L['sim_dir']) if L.get('sim_dir') else None
        files = []
        if sd and sd.exists():
            for f, lab in ((sd / L.get('testbench', ''), 'testbench'), *(((x, x.suffix[1:]) for x in sorted(sd.glob('*.mt*')))),
                           (sd / 'spectre.log', 'log')):
                if f.is_file():
                    files.append(f'<a href="{_e(rel(f, d))}">{_e(lab)}</a>')
        status = r.get('status') or ('REFERENCE' if L['level'] == 'dspf' and ref else 'NOT SIMULATED')
        rows.append([L['label'], st.get('R', ''), (st.get('C', 0) - st.get('Cc', 0)) if st else '', st.get('Cc', ''),
                     st.get('devices', ''), f"{r['worst']:.3f}%" if r.get('worst') is not None and r else '', status,
                     (_Raw(f'<code title="large file: open it in your editor">{_e(L["netlist"])}</code>')
                      if L['level'] == 'dspf' else link(rel(L['netlist'], d), Path(L['netlist']).name)),
                     _Raw(' · '.join(files)), f"{L['time_s']:.1f} s" if L.get('time_s') is not None else ''])
    body.append(table_html(['level', 'R', 'Cg', 'Cc', 'MOSFET', 'worst err', 'status', 'netlist', 'simulation',
                            'sim time'], rows))
    body.append('<div class="muted">Every level is the whole netlist, a drop-in for the DSPF (same subckt and port '
                'order). worst err = largest |relative error| over the measures without an absolute tolerance. '
                'cdl (no parasitics) is information only.</div>')
    if ref:
        body.append('<h2>3. Measures (value, and error vs the full DSPF)</h2>')
        mrows = []
        sim_lv = [L for L in levels if L['level'] != 'dspf' and L.get('measures') is not None]
        for n in names:
            r = [n + (f' (±{_si(v["abs"][n])})' if n in v['abs'] else ''), '' if ref.get(n) is None else _si(ref[n])]
            for L in sim_lv:
                g = (L.get('measures') or {}).get(n)
                e = ((L.get('result') or {}).get('err') or {}).get(n)
                bad = n in ((L.get('result') or {}).get('bad') or [])
                ab = v['abs'].get(n)
                txt = 'failed' if g is None else (f'{_si(g)} (Δ {_si(g - ref[n])})' if ab is not None and ref.get(n) is not None
                                                  else f'{_si(g)} ({e:+.3f}%)' if isinstance(e, float) else _si(g))
                r.append(_Raw(f'<span class="{"fail" if bad and L["level"] != "cdl" else ""}">{_e(txt)}</span>'))
            mrows.append(r)
        body.append(table_html(['measure', 'full DSPF'] + [L['label'] for L in sim_lv], mrows))
    ex = extras or {}
    wv = ex.get('waves') or {}
    if wv.get('waterfall') and Path(wv['waterfall']).exists():
        body.append('<h3>Waveforms (your testbench, full DSPF)</h3><div class="muted">One row per net that switches: '
                    'the inputs, the stage nets and the outputs, sorted by the first 50 % crossing after the first '
                    f'input edge ({_e(str(wv.get("trigger", "")))}); later input edges are red dashed lines.'
                    f'{" " + _e(wv["note"]) + "." if wv.get("note") else ""}</div>')
        body.append(f'<p><img src="{_e(rel(wv["waterfall"], d))}" style="max-width:100%"></p>')
        if wv.get('neighbours') and Path(wv['neighbours']).exists():
            body.append(f'<p><img src="{_e(rel(wv["neighbours"], d))}" style="max-width:100%"></p>')
        if wv.get('rows'):
            body.append(table_html(['net (victim)', 'coupled net that moves', 'Cc', 'share of victim C',
                                    'treatment', 'ΔV aggressor / victim over the edge', 'Miller k (info)'], wv['rows']))
    hist = ensure_history(out)
    cfg_src = argv[1] if len(argv) > 1 else ''
    body.append('<h2>4. Schematics, explain and what-if</h2><ul>')
    for lab, key in (('reduced netlist, gate level (cells in logic-depth order, RC per net)', 'schematic'),
                     ('pre-layout CDL', 'prelayout')):
        if ex.get(key) and Path(ex[key]).exists():
            body.append(f'<li><a href="{_e(rel(ex[key], d))}">{_e(lab)}</a></li>')
    body.append(f'<li><a href="{_e(rel(hist, d))}">history of explain and whatif calls</a></li></ul>')
    body.append('<pre>' + _e('\n'.join([
        f'pexreduce explain {cfg_src} --list                 # stages: cell output nets in logic-depth order',
        f'pexreduce explain {cfg_src} --stage 3              # R / C of a stage by layer, original DSPF lines',
        f'pexreduce explain {cfg_src} --net CLK              # any net by name (inputs too)',
        f'pexreduce explain {cfg_src} --stage 3 --mode polygon',
        f'pexreduce whatif  {cfg_src} --changes my_change.yaml   # your testbench on base and changed netlists'])) + '</pre>')
    if ex.get('stages'):
        body.append('<h3>Stages (for explain / whatif --stage K)</h3>' + table_html(
            ['stage', 'segment', 'driver cell', 'R max (driver→receiver)', 'R total (sum)', 'Cg', 'Cc', 'elements'],
            [[s_['stage'], ', '.join(s_['ids']) or s_['net'], s_.get('cell', ''), s_.get('R', ''), s_.get('Rt', ''),
              s_.get('Cg', ''), s_.get('Cc', ''), s_.get('n', '')] for s_ in ex['stages']]))
    nets_notes = [n for n in notes if n.startswith('tol ')]          # the others are shown at the top
    if nets_notes:
        body.append('<h2>5. Nets not reduced</h2><ul>' + ''.join(f'<li>{_e(n)}</li>' for n in nets_notes) + '</ul>'
                    '<div class="muted">Larger than reduce.max_net_nodes / max_leaves: a supply is one node (ideal '
                    'rail), a signal net is kept as extracted. Details per net: tol&lt;tol&gt;/blocks.json.</div>')
    p = d / 'index.html'
    p.write_text(_doc(f'pexreduce {cfg["name"]} (block)', '\n'.join(body)))
    return p
