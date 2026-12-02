"""pexreduce command line.

  python3 -m pexreduce run CONFIG.yaml [--tol 0.3 [0.1 ...]] [--events A41 ...] [--no-verify] [--jobs N]
  python3 -m pexreduce explain CONFIG.yaml [--list | --stage K.. | --inst I.. | --net N.. | --element NAME ..] [--lines FILE]
        [--mode reduced|polygon] [--canvas]
  python3 -m pexreduce whatif CONFIG.yaml [--stage K.. --inst I.. --net N.. | --scope path] [--mode reduced|polygon]
        [--scale M4.R=0.8 .. [--element E ..]] [--set NAME=V NAME*F ..] [--dev [PAT.]PARAM=V .. [--dev-type nmos|pmos]
        [--dev-out]] [--insert F@N1,N2 ..] [--insert-series F@ELEM#END ..] [--changes FILE.yaml]
        [--sim [--each] [--full]]
  explain / whatif write one HTML page per call: runs/<name>/report/explain/ (history: index.html); --no-page: none
  python3 -m pexreduce draw-cdl CDL --top TOP [--trigger PIN] [--static PIN=0 ...] [--out DIR] [--level gate|transistor] [--canvas [--svg-only]]
"""
import argparse
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='pexreduce')
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run', help='reduce + verify as described by a YAML config')
    r.add_argument('config')
    r.add_argument('--tol', type=float, nargs='+', help='override reduce.tol')
    r.add_argument('--events', nargs='+', help='only these event names')
    r.add_argument('--no-verify', action='store_true', help='write netlists only, no simulation')
    r.add_argument('--jobs', type=int, help='parallel simulations')
    d = sub.add_parser('draw-cdl', help='gate-level drawing of a pre-layout CDL (SVG/HTML; --canvas: Analog Canvas)')
    d.add_argument('cdl')
    d.add_argument('--top', required=True, help='top subckt name')
    d.add_argument('--trigger', help='order the columns from this input pin')
    d.add_argument('--static', nargs='*', default=[], metavar='PIN=0|1', help='show these inputs as tied labels')
    d.add_argument('--out', help='output folder (default: runs/cdl_<TOP>)')
    d.add_argument('--canvas', action='store_true', help='write an Analog Canvas project instead of SVG/HTML')
    d.add_argument('--svg-only', action='store_true', help='(--canvas) skip the PNG')
    d.add_argument('--level', choices=['gate', 'transistor'], default='gate',
                   help='transistor: add one transistor-level document per cell instance')
    d.add_argument('--version', help='pin the canvas release (must match the editor)')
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
    e.add_argument('--mode', choices=['reduced', 'polygon'], default='reduced',
                   help='reduced: layer Pareto per reduced element (default); polygon: shape chain + layout drawing')
    e.add_argument('--canvas', action='store_true', help='also write an Analog Canvas document of the segment (ASCII/SVG drawings are always written)')
    e.add_argument('--no-page', action='store_true', help='do not write the HTML page of this call')
    w = sub.add_parser('whatif', help='scale layer R/C locally inside one net/segment and see the reduced R/C change')
    w.add_argument('config')
    w.add_argument('--event')
    w.add_argument('--tol', type=float)
    w.add_argument('--stage', type=int, nargs='+', help='path stage(s) k (output net; MOSFETs: its driver cell)')
    w.add_argument('--inst', nargs='+', help='cell instance(s): the net(s) they drive; MOSFETs: all devices of the cell')
    w.add_argument('--net', nargs='+', help='net name(s)')
    w.add_argument('--scope', choices=['path'], help='path: every net of the event path')
    w.add_argument('--mode', choices=['reduced', 'polygon'], help='level to change and simulate (default: reduced)')
    w.add_argument('--scale', nargs='+', metavar='LAYER.R|LAYER.C=F', help='layer factors, e.g. M4.R=0.8 M3.C=1.2')
    w.add_argument('--element', nargs='+', help='limit --scale to these elements (layer change inside an element)')
    w.add_argument('--set', nargs='+', metavar='NAME=V|NAME*F', help='element values, e.g. R_QN1_XOB1=200 C_QN1_drv*0.8')
    w.add_argument('--dev', nargs='+', metavar='[PATTERN.]PARAM=V',
                   help='MOSFET parameters: NFIN NF M DELVTRAND IDS0MULT U0MULT; V, *F or +D; e.g. IDS0MULT=0.9 '
                        'MM0*.DELVTRAND=+0.02 XOB1/MM0@2.NFIN=3')
    w.add_argument('--dev-type', choices=['nmos', 'pmos'], help='--dev: only this type')
    w.add_argument('--dev-out', action='store_true', help="--dev: only devices on the stage's output net (drain/source)")
    w.add_argument('--insert', nargs='+', metavar='FILE[:SUBCKT]@N1,N2',
                   help='add an R/C subckt (.sp or CDL) between nodes (parallel path); e.g. par.sp@QN1:drv,XOB1.A')
    w.add_argument('--insert-series', nargs='+', metavar='FILE[:SUBCKT]@ELEMENT[#END]',
                   help='add a 2-port R/C subckt in series at one end of an element (default end 2)')
    w.add_argument('--changes', metavar='FILE.yaml', help='several changes from a YAML file (see pexreduce/whatif.py)')
    w.add_argument('--sim', action='store_true', help='also re-simulate (base vs what-if, same stimulus)')
    w.add_argument('--each', action='store_true', help='--sim: also each scope unit alone (delay split by stage)')
    w.add_argument('--full', action='store_true', help='--sim, MOSFET-only changes: also simulate the full DSPF (slow)')
    w.add_argument('--no-page', action='store_true', help='do not write the HTML page of this call')
    w.add_argument('--exact', action='store_true', help='re-reduce from the scaled DSPF instead (topology may change)')
    w.add_argument('--all', action='store_true', help='list unchanged elements of the net too')
    a = ap.parse_args(argv)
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
        if not a.canvas:                                   # default: SVG/HTML, pure Python
            from .emit import svg_schem
            rep = svg_schem.draw_cdl(a.cdl, a.top, out, trigger=a.trigger, static=static, level=a.level)
            print(f"{rep['cells']} cells, {rep['cell_pages']} transistor-level pages, {len(rep['issues'])} overlaps; "
                  f"inputs {rep['inputs']}, outputs {rep['outputs']}")
            for w in rep.get('warnings', []):
                print('  warning:', w)
            print('  ->', rep['index'])
            return 0
        from .emit import canvas_cli, canvas_gate
        why = canvas_cli.available()
        if why:
            sys.exit(f'draw-cdl --canvas: {why}')
        rep = canvas_gate.draw_cdl(a.cdl, a.top, out, 'canvas_cdl', trigger=a.trigger, static=static,
                                   version=a.version, svg_only=a.svg_only, level=a.level)
        n = len(rep.get('overlaps') or [])
        print(f"{'clean' if n == 0 else f'{n} overlaps remain'} after {rep.get('attempts')} attempt(s); "
              f"{rep.get('cells')} cells, levels {rep.get('levels')}; {rep.get('transistor_docs', 0)} transistor-level documents; "
              f"inputs {rep.get('inputs')}, outputs {rep.get('outputs')}")
        if rep.get('error'):
            print('  error:', str(rep['error'])[:400])
        for w in rep.get('warnings', []):
            print('  warning:', w)
        print('  ->', rep.get('workspace'))
        return 0
    from . import run as R
    import yaml
    from pathlib import Path
    over = {}
    if a.tol:
        over['reduce'] = {'tol': a.tol}
    if a.jobs:
        over['simulator'] = {'jobs': a.jobs}
    if a.events:
        allev = yaml.safe_load(Path(a.config).read_text()).get('events', [])
        over['events'] = [e for e in allev if str(e.get('name')) in set(a.events)]
        if not over['events']:
            sys.exit(f'no event named {a.events} in {a.config}')
    return R.main(a.config, over, verify=False if a.no_verify else None)


def _dispatch(a) -> int:
    if a.cmd == 'explain':
        from . import explain
        return explain.main(a)
    from . import whatif
    return whatif.main(a)


if __name__ == '__main__':
    sys.exit(main())
