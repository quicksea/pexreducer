# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""pexreduce command line. Everything that describes an experiment is in YAML: the run config (run, explain) and
the change file (whatif). The command line only picks what to do in this call.

  python3 -m pexreduce run CONFIG.yaml [--events A41 ...] [--no-verify]
  python3 -m pexreduce explain CONFIG.yaml [--list | --stage K.. | --inst I.. | --net N.. | --element NAME ..]
        [--mode reduced|polygon] [--event E] [--tol T] [--lines FILE]
  python3 -m pexreduce whatif CONFIG.yaml --changes FILE.yaml [--check]
  python3 -m pexreduce draw-cdl CDL --top TOP [--trigger PIN] [--static PIN=0 ...] [--out DIR] [--level gate|transistor]
  python3 -m pexreduce gui [--port 8765] [--root DIR] [--no-browser]
  python3 -m pexreduce selftest            (seconds, no simulator: code imports, GUI starts and is safe)
  explain / whatif write one HTML page per call: runs/<name>/report/explain/ (history: index.html); --no-page: none
"""
import argparse
from ._about import STAMP, __url__
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='pexreduce')
    ap.add_argument('--version', action='version', version=f'{STAMP}\n{__url__}')
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run', help='reduce + verify as described by a YAML config')
    r.add_argument('config')
    r.add_argument('--events', nargs='+', help='only these event names')
    r.add_argument('--no-verify', action='store_true', help='write netlists only, no simulation (same as --sim none)')
    r.add_argument('--sim', help='levels to simulate and compare, overriding the YAML levels: section; comma list of '
                   'dspf,pathcut,polygon,reduced,pi,cdl or none (comparing needs dspf)')
    r.add_argument('--netlists', help='levels to write, overriding the YAML: comma list of pathcut,polygon,pi '
                   '(dspf, reduced and cdl are always there; a simulated level is always written)')
    r.add_argument('--rerun', help='build / simulate again what would be reused (same inputs, here or in another run): '
                   'comma list of netlists (build the netlists again, netcache.py) and levels to simulate again '
                   '(dspf,pathcut,polygon,reduced,pi,cdl; sim/reuse.py), or all')
    r.add_argument('--reuse-from', nargs='*', metavar='DIR', help='also search these folders (and the yaml reuse_from:) '
                   'for netlists / simulations to reuse (default: this project only); with no DIR: the yaml folders')
    d = sub.add_parser('draw-cdl', help='gate-level drawing of a pre-layout CDL (SVG/HTML)')
    d.add_argument('cdl')
    d.add_argument('--top', required=True, help='top subckt name')
    d.add_argument('--trigger', help='order the columns from this input pin')
    d.add_argument('--static', nargs='*', default=[], metavar='PIN=0|1', help='show these inputs as tied labels')
    d.add_argument('--out', help='output folder (default: runs/cdl_<TOP>)')
    d.add_argument('--level', choices=['gate', 'transistor'], default='gate',
                   help='transistor: add one transistor-level document per cell instance')
    e = sub.add_parser('explain', help='layer Pareto + original DSPF lines of reduced R/C/Cc')
    e.add_argument('config')
    e.add_argument('--event', help='event name (default: the first)')
    e.add_argument('--tol', type=float, help='tolerance (default: the config value)')
    e.add_argument('--list', action='store_true', help='list the event-path segments (default)')
    e.add_argument('--net', nargs='+', help='every reduced element of these net(s)')
    e.add_argument('--stage', type=int, nargs='+', help='the output net of path stage(s) k (0 = trigger net)')
    e.add_argument('--inst', nargs='+', help='the segment(s) driven by these cell instances, e.g. XRB1')
    e.add_argument('--element', nargs='+', help='reduced element name(s), e.g. R_RDEC_CLK2_XWN42')
    e.add_argument('--lines', metavar='FILE', help='write the contributing DSPF lines to FILE')
    e.add_argument('--mode', choices=['reduced', 'polygon', 'pi'], default='reduced',
                   help='reduced: layer Pareto per reduced element (default); polygon: shape chain + layout drawing; '
                        'pi: the C1-R-C2 of each stage and what it is made of')
    e.add_argument('--no-page', action='store_true', help='do not write the HTML page of this call')
    w = sub.add_parser('whatif', help='local R/C and MOSFET changes from a change file, optionally simulated')
    w.add_argument('config')
    w.add_argument('--changes', metavar='FILE.yaml', required=True,
                   help='the change file: scope, scale / set / devices / insert, sim, each, full, event, tol, exact '
                        '(see pexreduce/whatif.py and configs/whatif/)')
    w.add_argument('--check', action='store_true', help='show what would change; never simulate (even with sim: true)')
    w.add_argument('--case', type=int, help=argparse.SUPPRESS)      # internal: one case of a multi-case file
    w.add_argument('--no-page', action='store_true', help='do not write the HTML page of this call')
    g = sub.add_parser('gui', help='local web app over these commands (127.0.0.1 only)')
    g.add_argument('--port', type=int, default=8765)
    g.add_argument('--root', default='.', help='project folder (has configs/); default: the current folder')
    g.add_argument('--no-browser', action='store_true', help='do not open a browser')
    ck = sub.add_parser('check', help='check a run config without running it: YAML, the loader, referenced files, '
                        'unknown keys (the GUI Check button)')
    ck.add_argument('config')
    st = sub.add_parser('selftest', help='a few seconds, no simulator: every module imports, the GUI starts and is safe')
    st.add_argument('--root', default='.', help='project folder (has configs/); default: the current folder')
    st.add_argument('--adapter', metavar='FILE', help='port check: read this extracted netlist and check what the tool '
                    'needs from it (docs/PORT_HANDOFF.md)')
    st.add_argument('--format', default='xact-dspf', help='with --adapter: the input.format (reader) to use')
    st.add_argument('--profile', help='with --adapter: a PDK profile (layer_names applied)')
    st.add_argument('--sim', metavar='BACKEND', help='port check: run the one-inverter deck with this simulator backend '
                    'and compare with the Spectre reference')
    st.add_argument('--models', default='models/7nm_TT.pm', help='with --sim: the ASAP7 model file')
    st.add_argument('--sim-path', help='with --sim: the simulator executable (as simulator.path in a config)')
    st.add_argument('--record', action='store_true', help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.cmd == 'check':
        from pathlib import Path as _P
        from .gui import project
        f = _P(a.config).resolve()
        if not f.is_file():
            sys.exit(f'{a.config}: no such file')
        r = project.check_text(f.parent, f.name, f.read_text(), where=f.parent, new=False)
        if not r['ok']:
            print(f'{a.config}: REFUSED: {r["error"]}')
            return 1
        i = r['info']
        print(f'{a.config}: OK  name {i["name"]}; events {", ".join(i["events"])}; trigger {i["trigger"]}; '
              f'output {i["output_dir"]}')
        for w in r['warnings']:
            print(f'  warning: {w}')
        try:                                             # what this machine will do with it (engine, processes, memory)
            from . import config as _C, stream as _STM
            _cfg, _ = _C.load(f)
            if _cfg.get('mode') == 'internal':
                _cfg = _C.load(_P(_cfg['source']['config']))[0]
            pl, pw = _STM.plan_lines(_STM.plan(_cfg))
            print(f'  plan: {pl}')
            if pw:
                print(f'  warning: {pw}')
        except Exception:
            pass
        missing = [w for w in r['warnings'] if w.startswith(('input.netlist not found', 'simulator.includes'))]
        if missing:
            print(f'{a.config}: NOT RUNNABLE: {missing[0]}')
            return 1
        return 0
    if a.cmd == 'selftest':
        from . import portcheck
        if a.adapter:
            return portcheck.adapter(a.adapter, a.format, a.profile)
        if a.sim:
            return portcheck.simulator(a.sim, a.models, a.record, a.sim_path)
        from . import selftest
        return selftest.main(a.root)
    if a.cmd == 'gui':
        from .gui import server
        return server.main(a.root, a.port, not a.no_browser)
    if a.cmd in ('explain', 'whatif'):
        from . import report
        if a.no_page:
            return _dispatch(a)
        report.start(a.cmd)
        tee = report.Tee(sys.stdout)
        sys.stdout = tee
        rc = 1
        try:
            rc = _dispatch(a)
        finally:
            sys.stdout = tee.orig
        page = report.finish(sys.argv[1:] if argv is None else list(argv), tee.buf.getvalue(), rc)
        if page:
            print(f'page: {page}')
        return rc
    if a.cmd == 'draw-cdl':
        from pathlib import Path
        static = {k: int(v) for k, v in (x.split('=', 1) for x in a.static)}
        out = Path(a.out) if a.out else Path('runs') / f'cdl_{a.top}'
        from .emit import svg_schem
        rep = svg_schem.draw_cdl(a.cdl, a.top, out, trigger=a.trigger, static=static, level=a.level)
        print(f"{rep['cells']} cells, {rep['cell_pages']} transistor-level pages, {len(rep['issues'])} overlaps; "
              f"inputs {rep['inputs']}, outputs {rep['outputs']}")
        for w in rep.get('warnings', []):
            print('  warning:', w)
        print('  ->', rep['index'])
        return 0
    from . import run as R
    import yaml
    from pathlib import Path
    over = {}
    if a.events:
        allev = yaml.safe_load(Path(a.config).read_text()).get('events', [])
        over['events'] = [e for e in allev if str(e.get('name')) in set(a.events)]
        if not over['events']:
            sys.exit(f'no event named {a.events} in {a.config}')
    from .config import LEVELS
    lv = {}
    for opt, field in ((a.netlists, 'netlist'), ('none' if a.no_verify else a.sim, 'sim')):
        if opt is None:
            continue
        names = [x.strip().lower() for x in opt.split(',') if x.strip() and x.strip().lower() != 'none']
        bad = [x for x in names if x not in LEVELS]
        if bad:
            sys.exit(f"--{'sim' if field == 'sim' else 'netlists'}: unknown level(s) {', '.join(bad)}; "
                     f"allowed: {', '.join(LEVELS)}, none")
        for k in LEVELS:
            lv.setdefault(k, {})[field] = k in names
    if lv:
        over['levels'] = lv
    if a.rerun:
        names = [x.strip().lower() for x in a.rerun.split(',') if x.strip()]
        names = list(LEVELS) + ['netlists', 'source'] if 'all' in names else names
        bad = [x for x in names if x not in LEVELS + ('netlists', 'source')]
        if bad:
            sys.exit(f"--rerun: unknown name(s) {', '.join(bad)}; allowed: netlists, {', '.join(LEVELS)}, source "
                     f"(internal event: your block testbench), all")
        over['rerun'] = names
    if a.reuse_from is not None:
        bad = [d for d in a.reuse_from if not Path(d).is_dir()]
        if bad:
            sys.exit(f"--reuse-from: not a folder: {', '.join(bad)}")
        over['reuse_external'] = True
        over['reuse_from_cli'] = list(a.reuse_from)
    return R.main(a.config, over)


def _dispatch(a) -> int:
    if a.cmd == 'explain':
        from . import explain
        return explain.main(a)
    from . import whatif
    return whatif.main(a)


if __name__ == '__main__':
    sys.exit(main())
