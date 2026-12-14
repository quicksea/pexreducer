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

    # 3. block mode, no simulator: config, testbench copy, .mt0 parsing, CDL drop-in, PASS/FAIL rule
    try:
        _block_checks(check)
        _internal_checks(check)
    except Exception as e:
        check('block: checks ran', False, f'{type(e).__name__}: {e}')
    try:
        _reuse_checks(check)
    except Exception as e:
        check('reuse: checks ran', False, f'{type(e).__name__}: {e}')
    try:
        _reader_checks(check)
    except Exception as e:
        check('readers: checks ran', False, f'{type(e).__name__}: {e}')

    n_imp = sum(1 for x in ok if x.startswith('import '))
    print(f'selftest: {len(ok)} of {len(ok) + len(bad)} checks passed ({n_imp} modules imported, GUI checked)')
    return 1 if bad else 0


_MINI_DSPF = """*|DSPF 1.5
*|DESIGN BLK2
*|DIVIDER /
*|DELIMITER :
*LAYER_MAP
*0 M1
*1 M2
.subckt BLK2 A Y VDD VSS
*|NET A 0.3f
*|P (A B 0.0 0.0 0.0)
*|I (XI/MP:g XI/MP g B 0.0 2.0 1.0)
*|I (XI/MN:g XI/MN g B 0.0 2.0 0.0)
*|S (A:1 1.0 0.5)
*|S (A:2 1.5 0.5)
Cg_1 A:1 VSS 0.1f $X=1.0 $Y=0.5  // layer1=0
Cg_2 A:2 VSS 0.04f $X=1.5 $Y=0.5  // layer1=0
R1 A A:1 10 $lvl=0 $llx=0 $lly=0 $urx=1 $ury=0.5
R2 A:1 A:2 6 $lvl=0 $llx=1 $lly=0.5 $urx=1.5 $ury=0.6
R3 A:2 XI/MP:g 20 $lvl=1 $llx=1.5 $lly=0.5 $urx=2 $ury=1
R4 A:2 XI/MN:g 20 $lvl=1 $llx=1.5 $lly=0 $urx=2 $ury=0.5
Cc_1 A:2 Y:1 0.05f $X=1.5 $Y=0.5  // layer1=0 layer2=1
*|NET Y 0.6f
*|P (Y B 0.0 5.0 0.5)
*|I (XI/MP:d XI/MP d B 0.0 3.0 1.0)
*|I (XI/MN:d XI/MN d B 0.0 3.0 0.0)
*|S (Y:1 4.0 0.5)
*|S (Y:2 3.5 0.5)
*|S (Y:3 3.2 0.5)
Cg_3 Y:1 VSS 0.2f $X=4 $Y=0.5  // layer1=1
Cg_4 Y:2 VSS 0.1f $X=3.5 $Y=0.5  // layer1=1
Cg_5 Y:3 VSS 0.03f $X=3.2 $Y=0.5  // layer1=1
Cc_2 Y:2 A:1 0.02f $X=3 $Y=0.5  // layer1=1 layer2=0
R5 XI/MP:d Y:3 5 $lvl=1 $llx=3 $lly=0.5 $urx=3.2 $ury=1
R6 XI/MN:d Y:3 5 $lvl=1 $llx=3 $lly=0 $urx=3.2 $ury=0.5
R7 Y:3 Y:2 4 $lvl=1 $llx=3.2 $lly=0.5 $urx=3.5 $ury=0.6
R8 Y:2 Y:1 7 $lvl=1 $llx=3.5 $lly=0.5 $urx=4 $ury=0.6
R9 Y:1 Y 3 $lvl=1 $llx=4 $lly=0.5 $urx=5 $ury=0.6
*|NET VDD 0.1f
*|P (VDD B 0 0 2)
*|I (XI/MP:s XI/MP s B 0 3 1.2)
R10 VDD XI/MP:s 1 $lvl=0 $llx=0 $lly=1.2 $urx=3 $ury=2
Cg_6 XI/MP:s VSS 0.05f $X=3 $Y=1.2  // layer1=0
*|NET VSS 0.1f
*|P (VSS B 0 0 -1)
*|I (XI/MN:s XI/MN s B 0 3 -0.2)
R11 VSS XI/MN:s 1 $lvl=0 $llx=0 $lly=-1 $urx=3 $ury=-0.2
* Instance Section
MXI/MP XI/MP:d XI/MP:g XI/MP:s VDD pmos_rvt L=2e-08 W=8.1e-08 nfin=3
MXI/MN XI/MN:d XI/MN:g XI/MN:s VSS nmos_rvt
+ L=2e-08 W=8.1e-08 nfin=3
.ends
"""


def _stream_checks(check, d: Path) -> None:
    """reduce.engine stream vs memory on a small DSPF: reduced netlist and blocks.json byte-identical, polygon the
    same elements (cap names differ), the on-demand polygon (explain / what-if) = the written one"""
    from . import block, config as C
    from . import stream as STM
    (d / 'mini.dspf').write_text(_MINI_DSPF)
    outs = {}
    for eng in ('memory', 'stream', 'stream2'):
        (d / f'mini_{eng}.yaml').write_text(
            f'name: mini_{eng}\nmode: block\ninput: {{netlist: mini.dspf, top: BLK2}}\ntestbench: tb/tb.sp\n'
            f'supplies: [VDD, VSS]\nreduce: {{tol: 0.3, engine: {eng[:6]}'
            + (', jobs: 2' if eng == 'stream2' else ', jobs: 1' if eng == 'stream' else '')
            + '}\nemit: {schematic: {enable: false}}\n'
            'levels: {dspf: {sim: false}, polygon: {netlist: true, sim: false}, reduced: {netlist: true, sim: false},'
            ' cdl: {sim: false}}\noutput_dir: runs/{name}\n')
        cfg, _ = C.load(str(d / f'mini_{eng}.yaml'))
        block.main(cfg, log=lambda *a: None)
        outs[eng] = Path(cfg['output_dir'])
    rd = lambda eng, rel: (outs[eng] / rel).read_bytes()
    check('stream: reduced netlist and blocks.json byte-identical to the memory engine',
          rd('memory', 'tol0.3/BLK2_tol0.3.sp') == rd('stream', 'tol0.3/BLK2_tol0.3.sp')
          and rd('memory', 'tol0.3/blocks.json') == rd('stream', 'tol0.3/blocks.json'))

    big = C.STREAM_AUTO_BYTES
    try:
        rc = lambda mode, eng='auto', prov='auto': C.resolve_engine(dict(
            mode=mode, input=dict(netlist=str(d / 'mini.dspf')),
            reduce=dict(engine=eng, provenance=prov, lossless=True)))
        small = rc('block')
        C.STREAM_AUTO_BYTES = 1                            # the mini DSPF counts as large
        large, event, given = rc('block'), rc('event'), rc('block', 'memory', True)
    finally:
        C.STREAM_AUTO_BYTES = big
    check('engine auto: small DSPF -> memory, large -> stream (block: without provenance; event mode always stores '
          'it), given kept',
          small == ('memory', True) and large == ('stream', False) and event == ('stream', True)
          and given == ('memory', True))
    kw = C.check_keys({'mode': 'block', 'testbench': 't.sp', 'trigger': {}, 'verify': {'measures': ['a']},
                       'reduce': {'tl': 1}}, 'block')
    pr = C.prune(dict(mode='block', testbench='t.sp', trigger={}, window='1n', verify={'abs': {}, 'metrics': []},
                      levels={'pi': {}, 'reduced': {}}))
    check('yaml keys per mode: other-mode / unknown keys warned (tol suggested), resolved yaml pruned to the mode',
          len(kw) == 3 and 'tol?' in kw[2] and '.measure' in kw[1] and set(pr) == {'mode', 'testbench', 'verify',
                                                                                     'levels'}
          and pr['verify'] == {'abs': {}} and list(pr['levels']) == ['reduced'], str(kw))
    from . import netcache as NC
    base = dict(mode='block', name='a', output_dir='/x/a', input=dict(netlist=str(d / 'mini.dspf')),
                reduce=dict(tol=[0.3], jobs=2), levels={'polygon': {'netlist': True, 'sim': False}},
                monitor=['A'], simulator={'jobs': 4}, testbench='t.sp')
    var = lambda **k: NC.key(dict(base, **k), 'block')
    check('netlist reuse key: same for another name / output_dir / monitor / simulator / reduce.jobs, '
          'differs for another tol or polygon level',
          var() == var(name='b', output_dir='/y/b', monitor=[], simulator={'jobs': 1}, reduce=dict(tol=[0.3], jobs=1))
          and var() != var(reduce=dict(tol=[0.5], jobs=2)) and var() != var(levels={'polygon': {'netlist': False}}))
    G = 1 << 30
    jb = lambda sz, av: STM._jobs({'reduce': {'jobs': 'auto'}}, 5000, int(sz), int(av))
    check('jobs auto: limited by memory (1.67 GB DSPF on 7.4 GB -> 1), by cores with memory to spare; given kept',
          jb(1.67e9, 7.4 * G) == 1 and jb(4e8, 64 * G) == STM._cores() and
          STM._jobs({'reduce': {'jobs': 3}}, 5000, int(1.67e9), int(G)) == 3)
    import tempfile as _tf2
    with _tf2.TemporaryDirectory() as td:
        big = Path(td) / 'big.dspf'
        with open(big, 'wb') as fh:                      # a sparse 400 MB file: its size only
            fh.truncate(400 * 10 ** 6)
        pc = lambda eng, av: STM.plan({'mode': 'block', 'input': {'netlist': str(big)},
                                       'reduce': {'engine': eng, 'provenance': eng != 'stream', 'jobs': 'auto'}},
                                      avail=int(av), cores=8)
        m7, s7, s64 = pc('memory', 5 * G), pc('stream', 3 * G), pc('stream', 64 * G)
        w = STM.plan_lines(m7)[1] or ''
        check('stream.plan: the memory engine on a 400 MB DSPF does not fit 5 GB (warned, stream advised); '
              'stream fits, more processes with more memory',
              not m7['fits'] and 'reduce.engine: stream' in w and s7['fits'] and s7['jobs'] >= 1 and
              s7['jobs'] < 8 and s64['jobs'] == 8 and STM.plan_lines(s7)[1] is None)
    check('stream: pass 2 in 2 processes = 1 process (every netlist and blocks.json byte-identical)',
          all(rd('stream', r) == rd('stream2', r) for r in
              ('tol0.3/BLK2_tol0.3.sp', 'tol0.3/blocks.json', 'polygon/BLK2_polygon.sp')))

    def elems(path):
        out = {}
        for ln in Path(path).read_text().splitlines():
            t = ln.split()
            if t and t[0][:1] in 'RC' and len(t) >= 4:
                out[(t[0][0], tuple(sorted(t[1:3])))] = t[3]
        return out
    pm, ps = outs['memory'] / 'polygon/BLK2_polygon.sp', outs['stream'] / 'polygon/BLK2_polygon.sp'
    check('stream: polygon netlist has the same elements and values', elems(pm) == elems(ps) and len(elems(ps)) > 5)
    ix = STM.Index(d / 'mini.dspf').scan()
    ck = STM.StreamCircuit(ix)
    cfg_s, _ = C.load(str(d / 'mini_stream.yaml'))
    stored = next(b for b in json.loads(rd('stream', 'tol0.3/blocks.json')) if b.get('kind') == 'provenance')
    got = json.loads(json.dumps(STM.ProvBuilder(STM._Prep(ix, ck, cfg_s), 0.3).for_nets(['A', 'Y', 'VDD', 'VSS'])))
    check('stream: provenance rebuilt per net (reduce.provenance false) = the stored one',
          all(got[k] == stored[k] for k in ('R', 'C', 'Cc')) and got['Cc'])
    pair = json.loads(json.dumps(STM.ProvBuilder(STM._Prep(ix, ck, cfg_s), 0.3).for_nets(['Y'], partners=['A'])))
    check('stream: provenance of a net pair only (explain) = the stored entries of that pair',
          pair['Cc'] == stored['Cc'] and all(pair['C'][k] == stored['C'][k] for k in pair['C']))
    ck.focus(['Y'])
    pg = ck.polygon()
    file_el = {ln.split()[0]: ln.split()[1:4] for ln in ps.read_text().splitlines()
               if ln[:1] in 'RC' and len(ln.split()) >= 4}
    got = {e.name: [e.n1, e.n2, f'{e.value:.6g}'] for e in list(pg.res) + list(pg.caps)}
    check('stream: on-demand polygon of a net = the written polygon netlist (names, nodes, values)',
          got and all(file_el.get(k) == v for k, v in got.items()) and any(k.startswith('Cc_A__Y') for k in got)
          and ck.lines.get('R7') == 35)


def _internal_checks(check) -> None:
    """internal event (internal.py): edge picking, measures, testbench loads, stages / path selection"""
    from . import internal as I
    from .ir import Circuit, Device, Net, Node
    from .path import NetState
    t = [i * 1e-12 for i in range(0, 3001)]
    v = [0.7 if (1000 <= i < 2000) else 0.0 for i in range(0, 3001)]          # rise at 1n, fall at 2n
    check('internal: trigger edges (nth, t, window)',
          abs(I.pick_edge(t, v, 0.35, {'net': 'A', 'edge': 'rise'}) - 0.9995e-9) < 1e-12 and
          abs(I.pick_edge(t, v, 0.35, {'net': 'A', 'edge': 'fall', 't': '1.9n'}) - 1.9995e-9) < 1e-12)
    try:
        I.pick_edge(t, v, 0.35, {'net': 'A', 'edge': 'rise', 'nth': 2})
        ok = False
    except ValueError as e:
        ok = 'rise' in str(e)
    check('internal: a missing edge names the edges there are', ok)
    w = [0.0 if i < 1100 else 0.7 for i in range(0, 3001)]
    m = I.measure(t, v, t, w, 'rise', 0.9995e-9, 2e-9, 0.0, 0.7, True)
    check('internal: delay measured from the trigger crossing', abs(m['d'] - 1e-10) < 2e-12)
    tb = 'XDUT a b y VSS VDD TOP\n.subckt LD in far gnd\nC1 in gnd 1f\n.ends LD\nXL y yf 0 LD\nXX a y 0 LD\nC9 b 0 1f\n'
    lines, hit, _ = I._tb_loads(tb, 'XDUT', {'A': 'a', 'B': 'b', 'Y': 'y'}, ['Y'], {'VSS', 'VDD'})
    check('internal: testbench loads on a cut output port copied (only private ones)',
          hit == ['Y'] and any(l.startswith('XL ') for l in lines) and not any(l.startswith('XX ') for l in lines))
    tb2 = ('XDUT a y vss vdd TOP\nCL y vss 2f $ load\nRL y far 1k\nCF far 0 3f\nXI y vdd vss INV\n'
           '.subckt INV y vdd vss\nM1 o y vss vss n\n.ends INV\nC0 a 0 1f\n')
    lines, hit, _ = I._tb_loads(tb2, 'XDUT', {'A': 'a', 'Y': 'y', 'VSS': 'vss', 'VDD': 'vdd'}, ['Y'], {'VSS', 'VDD'})
    check('internal: loads to a rail / in two parts / a cell copied; .subckt text kept; inputs not',
          {l.split()[0] for l in lines if l[:1] in 'CRX'} == {'CL', 'RL', 'CF', 'XI'} and
          'CL Y VSS' in ' '.join(lines) and 'M1 o y vss vss n' in lines and not any(l.startswith('C0') for l in lines))
    tt, vv = I._upto([0, 1e-9, 2e-9], [0.0, 0.0, 1.0], 1.5e-9)
    check('internal: PWL replay keeps a ramp across the window end', tt[-1] == 1.5e-9 and abs(vv[-1] - 0.5) < 1e-12)
    pw = I.pwl_lines('X', 'x', [0, 1.234567e-6, 1.2345671e-6], [0, 0, 0.7], 2e-6, 1e-3)
    check('internal: PWL times keep 12 digits', '1.2345671e-06' in ' '.join(pw))
    slow = [0.0 if i < 1000 else min(0.7, (i - 1000) * 0.7 / 400) for i in range(0, 3001)]   # 10 % before td
    m2 = I.measure(t, v, t, slow, 'rise', 0.9995e-9, 2e-9, 0.0, 0.7, True, 0.99e-9, 1.05e-9)
    check('internal: slew on the same transition when its 10 % is before td',
          m2['s'] is not None and abs(m2['s'] - 320e-12) < 3e-12)
    late = [0.0 if i < 2500 else 0.7 for i in range(0, 3001)]
    check('internal: no crossing after the window end',
          I.measure(t, v, t, late, 'rise', 0.9995e-9, 2e-9, 0.0, 0.7, True)['d'] is None)
    # two inverters A -> N1 -> Y plus a side inverter S -> Z driven elsewhere
    ck = Circuit(name='T', ports=['A', 'Y', 'VDD', 'VSS'])
    def inv(n, a, y):
        return [Device(f'M{n}N', 'M', {'d': y, 'g': a, 's': 'VSS', 'b': 'VSS'}, 'n'),
                Device(f'M{n}P', 'M', {'d': y, 'g': a, 's': 'VDD', 'b': 'VDD'}, 'p')]
    ck.devices = inv(1, 'A', 'N1') + inv(2, 'N1', 'Y') + inv(3, 'S', 'Z')
    for n in ('A', 'N1', 'Y', 'S', 'Z', 'VDD', 'VSS'):
        ck.nets[n] = Net(n, 0.0, [n]); ck.nodes[n] = Node(n, n)
    st = {n: NetState('rise' if n in ('A', 'Y') else 'fall' if n == 'N1' else 'static', 0, 0, 0) for n in ('A', 'N1', 'Y', 'S', 'Z')}
    sel = I.select(ck, {'VDD', 'VSS'}, st, 'N1', ['Y'])
    kept = {d for s in sel['path'] for d in sel['members'][s]}
    check('internal: path = stages from the trigger to the targets only', kept == {'M2N', 'M2P'} and sel['reach'] == ['Y'])
    ck.nodes['n1'] = Node('n1', 'N1')                    # a node that clashes with the port name (case-insensitive)
    cc, bp, tp, _ = I.cut(ck, sel, {'VDD', 'VSS'}, 'N1', ['Y'], 'CUT', 0)
    check('internal: a cut port never takes the name of another node', bp['N1'].upper() != 'N1' and
          bp['N1'] in cc.ports and tp['Y'] == 'Y')
    from .ir import Cap
    ck.caps = [Cap('Cc_1', 'Y', 'Z', 1e-15, (), None, True)]     # coupling to a net outside the cut
    cc, _, _, _ = I.cut(ck, sel, {'VDD', 'VSS'}, 'N1', ['Y'], 'CUT', 0, ground='GNDX')
    import json as _json
    import tempfile as _tf
    with _tf.TemporaryDirectory() as td:
        td = Path(td)
        (td / 'summary.md').write_text('# x\n')
        (td / 'report.json').write_text(_json.dumps(dict(levels=[
            dict(level='dspf', label='DSPF of the cut', measures={'d_y': 100e-12}),
            dict(level='tol0.3', label='reduced tol 0.3', measures={'d_y': 101e-12},
                 result=dict(worst=1.0, status='PASS', err={'d_y': 1.0}))])))
        bc = dict(verify=dict(target=0.05, abs={}, measures='all', fail_exit_code=1))
        rc_ok = I._two_ref(td, bc, {'d_y': 104e-12}, 'the full DSPF', lambda *a: None)
        rc_bad = I._two_ref(td, bc, {'d_y': 95e-12}, 'the full DSPF', lambda *a: None)
        rc_none = I._two_ref(td, bc, None, '', lambda *a: None)
        rows = _json.loads((td / 'report.json').read_text())['two_ref']['rows']
        check('internal: levels judged on the total error vs the full DSPF (cut + reduction); none: block verdict',
              rc_ok == 0 and rc_bad == 1 and rc_none is None and rows[1]['reduction']['status'] == 'PASS')
        (td / 'report.json').write_text(_json.dumps(dict(levels=[
            dict(level='dspf', label='DSPF of the cut', measures={'d_y': 100e-12, 's_y': 20e-12}),
            dict(level='polygon', label='polygon', measures=None),                 # netlist only
            dict(level='tol0.3', label='reduced tol 0.3', measures={'d_y': 101e-12, 's_y': 20e-12},
                 result=dict(worst=1.0, status='PASS', err={'d_y': 1.0}))])))
        rc_ns = I._two_ref(td, bc, {'d_y': 101e-12, 's_y': 20e-12}, 'the full DSPF', lambda *a: None)
        r2 = {r['level']: r['total']['status'] for r in _json.loads((td / 'report.json').read_text())['two_ref']['rows']}
        rc_miss = I._two_ref(td, bc, {'d_y': 101e-12, 's_y': None}, 'the full DSPF', lambda *a: None)
        r3 = {r['level']: r['total']['status'] for r in _json.loads((td / 'report.json').read_text())['two_ref']['rows']}
        check('internal total: a level not simulated is "not simulated" (never a FAIL); a measure the full reference '
              'lacks fails the total (reference missing)',
              rc_ns == 0 and r2['polygon'] == 'not simulated' and r2['tol0.3'] == 'PASS' and rc_miss == 1
              and r3['tol0.3'].startswith('FAIL (reference missing: s_y'))
    check('internal: coupling to a removed net goes to the ground rail given (not a fixed VSS)',
          [(c.n1, c.n2, c.coupling) for c in cc.caps] == [('Y', 'GNDX', False)] and cc.ground == 'GNDX')
    ag = {}
    cc, _, _, _ = I.cut(ck, sel, {'VDD', 'VSS'}, 'N1', ['Y'], 'CUT', 0, aggr=lambda m: m == 'Z', min_cc=0.5e-15, agg=ag)
    cc2, _, _, _ = I.cut(ck, sel, {'VDD', 'VSS'}, 'N1', ['Y'], 'CUT', 0, aggr=lambda m: True, min_cc=2e-15)
    check('internal: a switching aggressor keeps its coupling to a port of its own; a small one goes to ground',
          [(c.n1, c.n2, c.coupling) for c in cc.caps] == [('Y', 'AGG_Z', True)] and 'AGG_Z' in cc.ports and
          ag['replayed'] == 1e-15 and ag['grounded'] == 0 and [c.coupling for c in cc2.caps] == [False])
    ev, _ = __import__('pexreduce.block', fromlist=['x']).stand_ins(cc, ['VDD', 'VSS'])
    from .ir import Circuit as _Ck, Node as _Nd, Device as _Dv
    rc = _Ck(name='T', ports=['VDD', 'VSS', 'A', 'XQ'])
    for nm, net, kd in (('VDD', 'VDD', 'port'), ('VSS', 'VSS', 'port'), ('A', 'A', 'port'), ('XQ', 'X/Q', 'port'),
                        ('M1:d', 'X/Q', 'devterm'), ('M1:g', 'A', 'devterm')):
        rc.nodes[nm] = _Nd(nm, net, kd)
    rc.devices = [_Dv('M1', 'M', {'d': 'M1:d', 'g': 'M1:g', 's': 'VSS', 'b': 'VSS'}, 'nmos')]
    ev2, _ = __import__('pexreduce.block', fromlist=['x']).stand_ins(rc, ['VDD', 'VSS'])
    check('block: a port on no transistor (an aggressor) is no logic input; a renamed cut port (XQ, net X/Q) '
          'driven inside is an output', 'AGG_Z' not in ev.sources and ev2.outputs == ['XQ'] and ev2.sources == ['A'])
    tc = [i * 4e-12 for i in range(20)]                  # a 0->1 ramp 20..60 ps, sampled every 4 ps
    vc = [min(1.0, max(0.0, (x - 20e-12) / 40e-12)) for x in tc]
    tf = [i * 0.5e-12 for i in range(160)]
    vf = [min(1.0, max(0.0, (x - 20e-12) / 40e-12)) for x in tf]
    ec, ef = I.edge_sampling(tc, vc, 0.0, 1.0, 0.0, 1e-9), I.edge_sampling(tf, vf, 0.0, 1.0, 0.0, 1e-9)
    from .sim import psf as _P2
    check('psf.cross: a crossing interpolated before t0 is not returned (the next one after t0 is)',
          _P2.cross([0.0, 100e-12, 200e-12, 300e-12], [0.0, 1.0, 0.0, 1.0], 0.5, 80e-12, True) == 250e-12)
    tp = [i * 1e-12 for i in range(400)]
    ramp = lambda a, b: [min(1.0, max(0.0, (x - a) / 40e-12)) - min(1.0, max(0.0, (x - b) / 40e-12)) for x in tp]
    pulse, edge = ramp(100e-12, 250e-12), ramp(100e-12, 1.0)
    bump = [0.4 * max(0.0, 1 - abs(x - 150e-12) / 50e-12) for x in tp]      # 0.4 V, never past mid-supply
    fp, fe_, fg = (I.first_edge(tp, v, 0.0, 1.0, 0.0, 399e-12) for v in (pulse, edge, bump))
    spike = [0.7 * max(0.0, 1 - abs(x - 60e-12) / 20e-12) for x in tp]         # past 50 %, back before 90 %
    late = [max(a, b) for a, b in zip(spike, ramp(200e-12, 1.0))]               # then the real edge at 200 ps
    fl = I.first_edge(tp, late, 0.0, 1.0, 0.0, 399e-12)
    # 70 % glitch, back to 20 % (never below 10 %), then the real edge: no slew of its own -> not measured
    g20 = [0.2 + 0.5 * max(0.0, 1 - abs(x - 60e-12) / 20e-12) if x < 100e-12 else
           0.2 + 0.8 * min(1.0, max(0.0, (x - 200e-12) / 40e-12)) for x in tp]
    g20[0] = 0.0
    ew = I.edge_window(tp, g20, 'rise', 0.0, 1.0, 0.0, 399e-12)
    ewc = I.edge_window(tp, late, 'rise', 0.0, 1.0, 0.0, 399e-12)      # back to 0 V: its own 10 % crossing
    check('internal: a target pulse (up and down again in the window) is measured on its first edge; a bump '
          'that never crosses mid-supply stays a glitch',
          fp is not None and fp[0] == 'rise' and abs(fp[1] - 120e-12) < 1e-15 and abs(fp[2] - 270e-12) < 1e-15
          and fe_ is not None and fe_[0] == 'rise' and fe_[2] is None and fg is None
          and fl is not None and fl[0] == 'rise' and abs(fl[1] - 220e-12) < 1e-15
          and ew[0] > 60e-12 and ew[2] is None and ewc[2] is not None and ewc[2] >= ewc[0] > 60e-12)
    check('internal: the source sampling of an edge (few points: a noise-floor note)',
          ec is not None and ec[1] < 10 and abs(ec[2] - 4e-12) < 1e-15 and ef is not None and ef[1] >= 10 and
          I.edge_sampling(tc, [0.5] * 20, 0.0, 1.0, 0.0, 1e-9) is None)
    from . import config as C
    with _tf.TemporaryDirectory() as td:
        td = Path(td)
        (td / 'b.yaml').write_text('name: b\nmode: block\n')
        base = 'name: i\nmode: internal\nsource: {config: b.yaml}\ntrigger: {net: A}\ntargets: [Y]\n'
        (td / 'i0.yaml').write_text(base)
        (td / 'i1.yaml').write_text(base + 'levels: {pi: {sim: true}}\naggressors: {replay: true, min_cc: 0.01f}\n')
        c0, _ = C.load(td / 'i0.yaml')
        c1, _ = C.load(td / 'i1.yaml')
        (td / 'tb.sp').write_text('.include "{NETLIST}"\n.measure tran d trig v(A) val=0.5 rise=1 targ v(Y) val=0.5 rise=1\n')
        tb = 'testbench: tb.sp\ninput: {netlist: x.dspf, top: X}\n'
        (td / 'b0.yaml').write_text('name: b\nmode: block\n' + tb)
        (td / 'bf.yaml').write_text('name: bf\nmode: block\n' + tb + 'emit: {schematic: {flips: {still: 1, hot: 3}}}\n')
        (td / 'bx.yaml').write_text('name: bf\nmode: block\n' + tb + 'emit: {schematic: {flips: {hot: 120%}}}\n')
        cb, _ = C.load(td / 'b0.yaml')
        cf, _ = C.load(td / 'bf.yaml')
        from . import netcache as _NC
        try:
            C.load(td / 'bx.yaml'); bad = False
        except ValueError:
            bad = True
        check('emit.schematic.flips: default 0 / 50 %, a count kept, a bad share refused; the colours never change '
              'the netlist key', cb['emit']['schematic']['flips'] == {'still': 0, 'hot': '50%'} and
              cf['emit']['schematic']['flips'] == {'still': 1, 'hot': 3} and bad and
              _NC.settings(cb) == _NC.settings(dict(cf, name='b', output_dir=cb['output_dir'])))
        (td / 'bw.yaml').write_text('name: b\nmode: block\n' + tb + 'emit: {waves: {max_gb: 3}}\n')
        cw, _ = C.load(td / 'bw.yaml')
        check('emit.waves.max_gb (a chart limit) never changes the netlist key', _NC.settings(cb) == _NC.settings(cw))
        (td / 'i2.yaml').write_text(base.replace('trigger: {net: A}\ntargets: [Y]\n', '') +
                                    'events:\n  - {name: e1, trigger: {net: A}, targets: [Y], monitor: CK}\n'
                                    '  - {name: e2, trigger: {net: A}, targets: [Y], monitor: {nodes: [N1, N2]}}\n')
        c2, _ = C.load(td / 'i2.yaml')
        from .gui import jobs as _JB
        try:
            argv = _JB.build_cmd('run', {'config': 'i2.yaml', 'rerun': ['source', 'reduced']}, td)
        except ValueError:
            argv = []
        try:
            _JB.build_cmd('run', {'config': 'i2.yaml', 'events': ['e1', '--reuse-from', '/tmp']}, td)
            inj = True
        except ValueError:
            inj = False
        from .gui import lookup as _LK
        lk = _LK.locate(td, 'i0.yaml', '../../etc', '0.3', 'reduced', 'net', 'X')
        check('GUI: an event name that looks like an option is refused; /api/locate takes no path from the request',
              not inj and 'error' in lk and 'no such event' in lk['error'])
        check('internal: a per-event monitor is parsed like the top-level one; the GUI rerun box takes source',
              [e.get('monitor') for e in c2['events']] == [['CK'], ['N1', 'N2']] and 'source,reduced' in argv)
        lvo = lambda f, on: {k: {f: k in on} for k in C.LEVELS}
        cn, _ = C.load(td / 'i0.yaml', {'levels': lvo('netlist', ('polygon',))})
        cs, _ = C.load(td / 'i0.yaml', {'levels': lvo('sim', ('dspf', 'reduced'))})
        cx, _ = C.load(td / 'i0.yaml', {'levels': lvo('sim', ())})
        (td / 'ip.yaml').write_text(base + 'levels: {pi: true, dspf: {sim: false}}\n')
        cp1, _ = C.load(td / 'ip.yaml')
        cp2, _ = C.load(td / 'ip.yaml', {'levels': lvo('sim', ('dspf', 'reduced'))})
        cp3, _ = C.load(td / 'i0.yaml', {'levels': {k: dict(netlist=k == 'pi', sim=False) for k in C.LEVELS}})
        check('internal levels: pi: true shorthand; yaml dspf.sim false = netlists only, but --sim wins; '
              '--netlists pi --sim none writes the pi netlist without simulating it',
              cp1['levels']['pi']['netlist'] and not cp1['levels']['dspf']['sim'] and cp2['levels']['dspf']['sim']
              and cp2['levels']['reduced']['sim'] and cp3['levels']['pi'] == {'netlist': True, 'sim': False})
        check('internal + command line: --netlists alone keeps the simulations; --sim dspf,reduced leaves pi off; '
              '--sim none simulates nothing',
              cn['levels']['dspf']['sim'] and cn['levels']['reduced']['sim'] and not cs['levels']['pi']['sim']
              and cs['levels']['reduced']['sim'] and not cx['levels']['dspf']['sim'])
        bad_cfgs = []
        for txt in ('reduce: {provenance: "false"}\n',
                    'events:\n  - {name: e1, trigger: {net: A}, targets: [Y], boundary_stages: bad}\n'):
            (td / 'bx2.yaml').write_text(base.replace('trigger: {net: A}\ntargets: [Y]\n', '') if 'events' in txt
                                         else base)
            (td / 'bx2.yaml').write_text((td / 'bx2.yaml').read_text() + txt)
            try:
                C.load(td / 'bx2.yaml')
            except ValueError:
                bad_cfgs.append(txt[:12])
        check('config: provenance as a quoted string and a bad per-event boundary_stages are refused',
              len(bad_cfgs) == 2)
        check('internal: pi and aggressor replay off unless asked; asked: on',
              not c0['levels']['pi']['sim'] and not c0['aggressors']['replay'] and c1['levels']['pi']['sim'] and
              c1['aggressors']['replay'] and abs(c1['aggressors']['min_cc'] - 1e-17) < 1e-30 and
              not c1['levels']['pathcut']['sim'])
    from . import block as _BL
    with _tf.TemporaryDirectory() as tdw:
        tdw = Path(tdw)
        (tdw / 'sim' / 'raw').mkdir(parents=True)
        (tdw / 'sim' / 'raw' / 'timeSweep.tran.tran').write_text('x' * 2000)
        wv = _BL._waves(tdw, None, set(), tdw / 'sim', [], lambda *a: None, max_bytes=1000)
        wv0 = _BL._waves(tdw, None, set(), tdw / 'sim', [], lambda *a: None, max_bytes=0)
    check('block: a waveform file over emit.waves.max_gb is skipped with a reason (shown in the summary / GUI)',
          'over emit.waves.max_gb' in (wv.get('note') or '') and 'waterfall' not in wv and 'off' in (wv0.get('note') or ''))
    import io as _io
    import contextlib as _cl
    from . import whatif as _WI, report as _RP
    old_bu, old_rec = list(_WI._BLOCK_UNITS), _RP.REC
    _WI._BLOCK_UNITS[:] = [False]                        # event mode: no crossing comes back as NaN
    _RP.REC = _RP.Page('whatif')
    buf = _io.StringIO()
    with _cl.redirect_stdout(buf):
        _WI._report_sim({'base': {'OUT:pin:delay_ps': 50.0, 'OUT:pin:slew_ps': 20.0},
                         'whatif': {'OUT:pin:delay_ps': float('nan'), 'OUT:pin:slew_ps': 21.0}}, 'reduced netlists')
        _WI._report_each({'base': {'A:pin:delay_ps': 50.0}, 'each1': {'A:pin:delay_ps': None},
                          'whatif': {'A:pin:delay_ps': 55.0}}, [{'label': 'XU1'}])
    rec, out_ = _RP.REC, buf.getvalue()
    _WI._BLOCK_UNITS[:] = old_bu
    _RP.REC = old_rec
    js = __import__('json').dumps(_RP.finite({'m': [1.0, float('nan')], 'x': float('inf')}))
    check('what-if (event mode): a NaN measure is failed with a reason, kept out of the metrics; the "each unit" '
          'table says failed; history JSON has no NaN',
          'OUT:pin:delay_ps' in rec.extra.get('failed', {}) and list(rec.metrics) == ['OUT:pin:slew_ps']
          and 'no 50 % crossing' in out_ and 'failed' in out_.split('each scope unit alone')[-1]
          and js == '{"m": [1.0, null], "x": null}')
    from . import monitor as _MON
    from .ir import Device as _Dev
    devs = [_Dev('MXA/MM0', 'M', {'d': 'NET1:3', 's': 'VSS', 'g': 'A', 'b': 'VSS'}, 'nmos_rvt')]
    nof = lambda x: {'NET1:3': 'NET1'}.get(x, x)
    check('monitor: a sample exactly on 50 % is a crossing only when the waveform passes it ([0,.5,1] yes, '
          '[0,.5,.5] no)', _MON._cross([0, 1, 2], [0.0, 0.5, 1.0], 0.5) == 1 and
          _MON._cross([0, 1, 2], [0.0, 0.5, 0.5], 0.5) is None)
    check('monitor: names are case-insensitive (v(xdut.net1) finds NET1; mxa/mm0:d finds MXA/MM0)',
          _MON.anchor('net1', devs, nof, []) == ('pin', 'MXA/MM0', 'd') and
          _MON.anchor('mxa/mm0:d', devs, nof, []) == ('pin', 'MXA/MM0', 'd'))
    from .sim import psf as _PSF, spectre as _SPX
    with _tf.TemporaryDirectory() as tdf:
        tdf = Path(tdf)
        (tdf / 'tb.sp').write_text('.measure tran d_out trig v(IN) val=250m rise=1\n+ targ v(OUT) val=250m rise=1\n')
        old_tf, old_rt = _SPX.tran_file, _PSF.read_tran
        _SPX.tran_file = lambda d: tdf / 'tb.sp'
        _PSF.read_tran = lambda f, keep=None, compact=False: {'time': [0.0, 1e-9], 'OUT': [0.0, 0.1]}
        _WI._SIMDIRS.clear()
        _WI._SIMDIRS.update(base=tdf, whatif=tdf, _tb=str(tdf / 'tb.sp'))
        try:
            why = _WI._fail_reason('d_out', 'whatif')
        finally:
            _SPX.tran_file, _PSF.read_tran = old_tf, old_rt
            _WI._SIMDIRS.clear()
    check('what-if: a failed measure is explained with SPICE units and continuation lines (val=250m = 0.25 V)',
          'OUT never crosses 0.25 V' in why)
    from .adapters import xact_dspf as _XD
    from . import stream as _STX
    with _tf.TemporaryDirectory() as tdx:
        tdx = Path(tdx)
        base_d = tdx / 'a.dspf'
        base_d.write_text('*|DSPF 1.0\n.SUBCKT T A\n+ Y VDD VSS\n*|NET A 1f\n*|P (A I 0 0 0)\n*|NET Y 1f\n'
                          '*|P (Y O 0 0 0)\nC1 A 0 1f\nC2 Y 0 1f\n.ENDS\n')
        odd = tdx / 'b.dspf'
        odd.write_bytes(base_d.read_text().replace('\n+ Y', '\n   + Y').replace('\n', '\r\n').encode())
        pa, pb = _XD.read(base_d).ports, _XD.read(odd).ports
        with open(odd, 'rb') as f:
            lg = [x[2] for x in _STX._logical(f)]
    check('DSPF readers: an indented + continuation and CRLF line ends read like the plain file (memory and stream)',
          pa == pb == ['A', 'Y', 'VDD', 'VSS'] and any(x.startswith('.SUBCKT T A Y VDD VSS') for x in lg))
    from .gui import manage as _MG                       # the What-if tab's "remove all" change files
    with _tf.TemporaryDirectory() as tdm:
        tdm = Path(tdm)
        (tdm / 'configs' / 'whatif' / 'gui').mkdir(parents=True)
        for n in ('a', 'b'):
            (tdm / 'configs' / 'whatif' / 'gui' / f'{n}.yaml').write_text('mode: reduced\n')
        (tdm / 'configs' / 'run.yaml').write_text('name: x\n')
        try:
            _MG.delete_changes(tdm, ['configs/run.yaml'])
            refused = False
        except ValueError:
            refused = True
        r = _MG.delete_changes(tdm, ['configs/whatif/gui/a.yaml', 'configs/whatif/gui/b.yaml'])
        (tdm / 'runs').mkdir()
        (tdm / 'configs' / 'bad.yaml').write_text('name: bad\nmode: block\ntestbench: tb.sp\noutput_dir: ..\n')
        (tdm / 'configs' / 'tb.sp').write_text('.include "{NETLIST}"\n.measure tran d trig v(a) val=1 rise=1 targ v(b) val=1 rise=1\n')
        try:
            _MG.delete_results(tdm, 'configs/bad.yaml')
            guarded = False
        except ValueError:
            guarded = True
        (tdm / 'configs' / 'arch').mkdir()
        (tdm / 'configs' / 'ok.yaml').write_text('name: ok\nmode: block\ntestbench: tb.sp\noutput_dir: ../runs/arch\n')
        (tdm / 'runs').rmdir()
        (tdm / 'runs').symlink_to(tdm / 'configs', target_is_directory=True)   # runs/ aliased into configs/
        try:
            _MG.delete_results(tdm, 'configs/ok.yaml')
            alias_ok = False
        except ValueError:
            alias_ok = True
        (tdm / 'runs').unlink()
        (tdm / 'runs').mkdir()
        check('GUI: removing results never moves a folder outside runs/ (output_dir: .. refused; runs/ linked into '
              'configs/ refused)', guarded and alias_ok and (tdm / 'configs' / 'bad.yaml').exists()
              and (tdm / 'configs' / 'arch').is_dir())
        check('GUI: "remove all" change files go to one trash entry; a run config is refused',
              refused and r.get('moved') == 2 and not list((tdm / 'configs' / 'whatif' / 'gui').glob('*.yaml'))
              and (tdm / 'configs' / 'run.yaml').exists())


def _reuse_checks(check) -> None:
    """reuse safety: reused netlists keep their bytes when the other run rebuilds; a changed file is never reused;
    a nested .lib corner is in the simulation key; linked results of a run simulated again are not trusted"""
    import tempfile
    import threading
    from . import netcache as NC, filehash
    from .sim import spectre as SP
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        a, b = tmp / 'runs' / 'a', tmp / 'runs' / 'b'
        a.mkdir(parents=True)
        (a / 'x.sp').write_text('R1 a b 1\n')
        NC.save(a, 'K', ['x.sp'], {'v': 1})
        NC.use(a, b, 'K')
        check('reuse: netlists of another run are used here (same bytes)', (b / 'x.sp').read_text() == 'R1 a b 1\n'
              and NC._ok(b, 'K') is not None)
        NC.unlink_links(a)                               # the other run builds again, with other settings
        (a / 'x.sp').write_text('R1 a b 2\n')
        NC.save(a, 'K2', ['x.sp'], {'v': 2})
        check('reuse: a rebuild of the other run does not change the netlists reused here',
              (b / 'x.sp').read_text() == 'R1 a b 1\n' and NC._ok(b, 'K') is not None)
        (b / 'x.sp').unlink()
        (b / 'x.sp').write_text('R1 a b 3\n')
        check('reuse: a netlist changed after it was written is not reused', NC._ok(b, 'K') is None)
        # a folder (the schematic) is cached file by file: each file has a digest, is hard-linked, never linked whole
        c, e, o = tmp / 'runs' / 'c', tmp / 'runs' / 'e', tmp / 'runs' / 'other'
        (c / 'tol0.3' / 'schematic').mkdir(parents=True)
        (c / 'tol0.3' / 'schematic' / 'top.svg').write_text('<svg>A</svg>')
        NC.save(c, 'KS', ['tol0.3/schematic'], {'v': 1})
        files = __import__('json').loads((c / NC.MANIFEST).read_text())['files']
        (o / 'schematic').mkdir(parents=True)                 # e: an old reuse left a folder linked into "other"
        (o / 'schematic' / 'top.svg').write_text('<svg>OTHER</svg>')
        (e / 'tol0.3').mkdir(parents=True)
        (e / 'tol0.3' / 'schematic').symlink_to(o / 'schematic', target_is_directory=True)
        NC.use(c, e, 'KS')
        ok_link = (not (e / 'tol0.3' / 'schematic').is_symlink() and
                   (e / 'tol0.3' / 'schematic' / 'top.svg').read_text() == '<svg>A</svg>' and
                   (o / 'schematic' / 'top.svg').read_text() == '<svg>OTHER</svg>')
        NC.unlink_links(c)                                    # c draws again: e keeps its bytes
        (c / 'tol0.3' / 'schematic' / 'top.svg').write_text('<svg>B</svg>')
        NC.save(c, 'KS2', ['tol0.3/schematic'], {'v': 2})
        (e / 'tol0.3' / 'schematic' / 'top.svg').unlink()
        (e / 'tol0.3' / 'schematic' / 'top.svg').write_text('<svg>changed</svg>')
        check('reuse: a schematic folder is cached file by file (digests); an old linked folder is unlinked, never '
              'written through; a changed drawing is not trusted',
              files == ['tol0.3/schematic/top.svg'] and ok_link and NC._ok(e, 'KS') is None)
        SP.REUSE_INDEX.clear()
        src_, rd, rd2 = tmp / 'runs' / 's0', tmp / 'runs' / 'r1', tmp / 'runs' / 'r2'
        for x in (src_, rd, rd2):
            (x / 'raw').mkdir(parents=True)
            (x / 'tb.sp').write_text('.tran 1p 1n\n.end\n')
        (src_ / 'tb.mt0').write_text('d 1\n')
        (src_ / '.reuse_key').write_text(SP.reuse_key(src_, 'tb.sp'))
        SP.REUSE_INDEX[SP.reuse_key(rd, 'tb.sp')] = str(src_)
        old = SP.REUSE
        SP.REUSE = False
        off = SP._try_reuse(rd, 'tb.sp', 'k')
        SP.REUSE = True
        on = SP._try_reuse(rd2, 'tb.sp', 'k')
        SP.REUSE = old
        SP.REUSE_INDEX.clear()
        check('reuse: discovery.reuse false (REUSE off) never links another run\'s simulation; on, it does',
              off is False and not (rd / '.reused_from').exists() and on and (rd2 / '.reused_from').exists())
        d = tmp / 'sim'
        d.mkdir()
        (tmp / 'corner_tt.lib').write_text('.param vt=0.30\n')
        (tmp / 'wrap.inc').write_text(f".lib '{tmp / 'corner_tt.lib'}' tt\n")
        (d / 'tb.sp').write_text(f'.include "{tmp / "wrap.inc"}"\n.tran 1p 1n\n.end\n')
        k1, s1 = SP.reuse_key(d, 'tb.sp'), SP._key(d, 'tb.sp')
        (tmp / 'corner_tt.lib').write_text('.param vt=0.35\n')
        evcfg = {'simulator': {'includes': [str(tmp / 'wrap.inc')]}}
        n1 = NC.sim_inputs(evcfg)
        (tmp / 'corner_tt.lib').write_text('.param vt=0.40\n')
        old_big = SP._REUSE_BIG
        SP._REUSE_BIG = 10                                    # wrap.inc counts as a large file: scanned by lines
        try:
            n2 = NC.sim_inputs(evcfg)
            (tmp / 'corner_tt.lib').write_text('.param vt=0.45\n')
            n3 = NC.sim_inputs(evcfg)
        finally:
            SP._REUSE_BIG = old_big
        check('netcache: a nested .lib under simulator.includes changes the event netlist / state key, also '
              'behind a large wrapper file', NC.sim_inputs(evcfg) != n1 and n2 != n3)
        check('reuse: a .lib corner file included by an include changes the simulation keys',
              SP.reuse_key(d, 'tb.sp') != k1 and SP._key(d, 'tb.sp') != s1)
        src, dst = tmp / 'srcsim', tmp / 'dstsim'
        src.mkdir(); dst.mkdir()
        (src / '.reuse_key').write_text('v3:aaa')
        (dst / '.reuse_key').write_text('v3:aaa')
        (dst / '.reused_from').write_text(str(src) + '\n')
        ok1 = SP._linked_ok(dst)
        (src / '.reuse_key').write_text('v3:bbb')          # the other run simulated something else since
        check('reuse: linked results are dropped when the other run simulated again', ok1 and not SP._linked_ok(dst))
        fs = []
        for i in range(8):
            f = tmp / f'h{i}.txt'
            f.write_text(str(i) * 1000)
            fs.append(f)
        out, errs = {}, []

        def work(f):
            try:
                out[f.name] = filehash.of(f)
            except Exception as e:
                errs.append(e)
        th = [threading.Thread(target=work, args=(f,)) for f in fs for _ in range(3)]
        [t.start() for t in th]
        [t.join() for t in th]
        check('reuse: file hashes from several threads at once', not errs and len(set(out.values())) == 8)
        # 0c: GUI / prompt / testbench details
        from . import block as BL
        from .gui import manage, project, lookup
        (tmp / 'inc_save.sp').write_text('.save v(x)\n')
        check('block: a commented save does not count; a save in an included file does',
              not BL._own_saves('* .save v(a)\nR1 a 0 1 $ save=all\n') and
              BL._own_saves(f'.include "{tmp / "inc_save.sp"}"\n'))
        root = tmp / 'proj'
        (root / 'configs' / 'whatif').mkdir(parents=True)
        (root / 'configs' / 'keep.yaml').write_text('name: k\n')
        try:
            manage.delete_change(root, 'configs/whatif/../keep.yaml')
            ok = False
        except ValueError:
            ok = (root / 'configs' / 'keep.yaml').exists()
        check('gui: a change-file path that leaves configs/whatif/ is refused', ok)
        (tmp / 'n.dspf').write_text('*|DSPF 1.3\n*|NET A 1f\n*|NET b_2 2f\n*|NET A 1f\n')
        check('gui: every net name of a DSPF (for an event-config source)', lookup._dspf_nets(tmp / 'n.dspf') == ['A', 'b_2'])
        src = (Path(project.__file__)).read_text()
        check('gui: the what-if prompt keeps its answer format', "('Then list your ASSUMPTIONS (only small ones" in src)
    # 0d: compact waveforms, bisected windows
    from .sim import psf
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / 'w.tran'
        f.write_text('HEADER\nTRACE\n"time" "s"\n"a" "V"\nVALUE\n' +
                     ''.join(f'"time" {i * 1e-12}\n"a" {i * 0.1}\n' for i in range(5)) + 'END\n')
        w1, w2 = psf.read_tran(f), psf.read_tran(f, compact=True)
        check('psf: compact columns hold the same values', list(w2['a']) == w1['a'] and list(w2['time']) == w1['time'])
        check('psf: window by bisection', psf.window(w2['time'], w2['a'], 1e-12, 3e-12) == w1['a'][1:4])


def _reader_checks(check) -> None:
    """DSPF / CDL / PSF readers, netblock corner cases, lookup and drawings (second external review)"""
    import signal
    import sqlite3
    from .adapters import xact_dspf as XD, cdl as CDLR
    from . import stream as STX
    from .ir import Cap, Circuit, Device, Net, Node, Res
    from .reduce import netblock as NB
    from .emit import canvas_gate as CG, readable as RD, pinmap as PM
    from .sim import psf as PSF
    from .gui import lookup as LK
    d = Path(tempfile.mkdtemp(prefix='pexreduce_rd_'))
    try:
        f = d / 'm.dspf'
        f.write_text('.SUBCKT TOP A Y VDD VSS\n*|POWER_NET VDD\n*|NET A 1f\n*|P (A I 0 0 0)\n'
                     '*|I (XI0/MM0:g XI0/MM0 g I 0 0 0)\n  R1 A XI0/MM0:g 10 $lvl=1\n  C1 XI0/MM0:g VSS 1f\n'
                     '*|NET Y 1f\n*|P (Y O 0 0 0)\n*|I (XI0/MM0:d XI0/MM0 d B 0 0 0)\nR2 XI0/MM0:d Y 10 $lvl=1\n'
                     '*|INSTANCE_SECTION\n'
                     '  MXI0/MM0 XI0/MM0:d XI0/MM0:g VSS VSS nmos w=0.5u l=0.05u $X=12.3 $Y=45.6\n.ENDS\n')
        ck, ix = XD.read(f), STX.Index(f).scan()
        st = ck.stats()
        check('DSPF readers: *|POWER_NET / *|INSTANCE_SECTION are not node lines, indented R/C/M are read, '
              'M-line $X/$Y are not parameters (memory and stream)',
              st['R'] == 2 and st['C'] == 1 and st['devices'] == 1 and ck.devices[0].params == {'w': '0.5u', 'l': '0.05u'}
              and ix.devices[0].params == ck.devices[0].params and len(ix.devices) == 1, f'{st} {ck.devices[0].params}')
        f2 = d / 'dup.dspf'
        f2.write_text('.SUBCKT TOP A VDD VSS\n*|NET A 1f\n*|P (A I 0 0 0)\n*|S (A:1 0 0)\nR1 A A:1 10\n'
                      '*|NET A 1f\n*|S (A:2 0 0)\nR2 A:1 A:2 10\n.ENDS\n')
        try:
            STX.Index(f2).scan(); refused = False
        except SystemExit:
            refused = True
        check('DSPF readers: a net in two *|NET sections is one net (memory), refused with a message (stream)',
              XD.read(f2).nets['A'].nodes == ['A', 'A:1', 'A:2'] and refused)
        # netblock: two receivers on one node keep the wire R; same-net coupling is not ground C
        ck = Circuit(name='TOP', ports=['IN', 'OUT', 'VDD', 'VSS'], ground='VSS')
        ck.nets['NET'] = Net('NET', 0.0, ['drv', 'far'])
        for n, nt, k in (('drv', 'NET', 'devterm'), ('far', 'NET', 'devterm'), ('IN', 'IN', 'port'),
                         ('OUT', 'OUT', 'port'), ('VDD', 'VDD', 'port'), ('VSS', 'VSS', 'port')):
            ck.nodes[n] = Node(n, nt, k)
        ck.devices = [Device('MX0/MM0', 'M', dict(d='drv', g='IN', s='VSS', b='VSS'), 'nmos'),
                      Device('MX1/MM0', 'M', dict(d='OUT', g='far', s='VSS', b='VSS'), 'nmos'),
                      Device('MX2/MM0', 'M', dict(d='OUT', g='far', s='VSS', b='VSS'), 'nmos')]
        ck.res = [Res('R1', 'drv', 'far', 500.0, 'M1')]
        ck.caps = [Cap('C1', 'far', 'VSS', 1e-15, ('M1',), None, False),
                   Cap('Cs', 'drv', 'far', 0.5e-15, ('M1',), None, True)]
        red = NB.compact(ck, {'MX0/MM0', 'MX1/MM0'}, {'NET'}, tol=0.3)
        g1, g2 = red.devices[1].terms['g'], red.devices[2].terms['g']
        gc = sum(c.value for c in red.caps if not c.coupling)
        check('netblock: two receivers on one node share a hub behind the wire R; same-net Cc is not ground C',
              g1 == g2 and g1 != red.devices[0].terms['d'] and abs(sum(r.value for r in red.res) - 500) < 1e-6
              and abs(gc - 1e-15) < 1e-20, f'{g1} {g2} {[(r.n1, r.n2, r.value) for r in red.res]} {gc}')
        # canvas_gate: an R loop (net kept as extracted) does not hang the drawing
        c3 = Circuit(name='TOP', ports=['A', 'VDD', 'VSS'], ground='VSS')
        c3.nets['CLK'] = Net('CLK', 0.0, ['n1', 'n2'])
        c3.nodes['n1'], c3.nodes['n2'] = Node('n1', 'CLK', 'sub'), Node('n2', 'CLK', 'sub')
        c3.res = [Res('R1', 'n1', 'n2', 10.0, 'M1'), Res('R2', 'n2', 'n1', 10.0, 'M1')]
        c3.caps = [Cap('C1', 'n1', 'VSS', 1e-15, ('M1',), None, False)]

        class _S:
            tie, path_devices = {}, set()

        def _late(*_):
            raise TimeoutError
        old = signal.signal(signal.SIGALRM, _late)
        signal.alarm(5)
        try:
            CG.collect(c3, _S(), {'VDD', 'VSS'}, [], {'CLK'}); done = True
        except TimeoutError:
            done = False
        finally:
            signal.alarm(0); signal.signal(signal.SIGALRM, old)
        check('drawing: an R loop in a kept net does not hang the gate schematic', done)
        # readable: nested instance -> local device name MM0, subckt name without '/'

        class _Ev:
            name, rising, t_trig, supplies, static, trigger_pin = 'E0', True, 1e-9, {'VDD': 0.7, 'VSS': 0.0}, {}, 'IN'

        class _Sel:
            path_devices, tie, outputs = {'MXPE0/XFA0/MM0'}, {}, ['OUT']
        c4 = Circuit(name='TOP', ports=['IN', 'OUT', 'VDD', 'VSS'], ground='VSS')
        for n in ('IN', 'OUT', 'VDD', 'VSS'):
            c4.nets[n] = Net(n, 0.0, [n]); c4.nodes[n] = Node(n, n, 'port')
        c4.devices = [Device('MXPE0/XFA0/MM0', 'M', dict(d='OUT', g='IN', s='VSS', b='VSS'), 'nmos')]
        txt = RD.write(c4, d / 'r.sp', cdl=None, event=_Ev(), sel=_Sel(), toggling={'IN', 'OUT'}).read_text()
        check('readable: a nested instance keeps the local device name and a subckt name without /',
              '\nMM0 ' in txt and '.subckt cell_XPE0_XFA0 ' in txt and 'MFA0' not in txt)
        # CDL instance lines: $ comments, /CELL and / CELL
        check('CDL: X line master read past $ comments and / (reader and Name lookup alike)',
              CDLR.x_inst('A Y VDD VSS /INV $ comment'.split()) == (['A', 'Y', 'VDD', 'VSS'], 'INV')
              and CDLR.x_inst('A Y / INV $PINS x=y'.split()) == (['A', 'Y'], 'INV'))
        (d / 'l.cdl').write_text('.SUBCKT INV A Y VDD VSS\n.ENDS\n.SUBCKT TOP A Y VDD VSS\n'
                                 'XI0 A Y VDD VSS /INV $ comment\n.ENDS\n')
        check('Name lookup: CDL instance master with /CELL and a $ comment',
              LK._cdl(d / 'l.cdl')['TOP']['inst']['XI0'] == ('XI0', 'INV', ['A', 'Y', 'VDD', 'VSS']))
        # PSF: a non-scalar value leaves no empty column; at() before the first sample is that sample
        (d / 'b.psf').write_text('HEADER\nTRACE\n"time" "float"\n"v1" "float"\nVALUE\n"time" 0.0\n"v1" (1.0 2.0)\nEND\n')
        check('PSF: a non-scalar value adds no empty column; at() does not extrapolate before t[0]',
              'v1' not in PSF.read_tran(d / 'b.psf') and PSF.at([0.0, 1e-9], [0.0, 0.7], -0.5e-9) == 0.0)
        # pin map index: case variants of a net are one entry with every row
        (d / 'pm.csv').write_text('device,pin,net,dspf_node,polygon_node,reduced_node\n'
                                  'MX1/MM0,g,clk,X1/MM0:g,=,clk:a\nMX2/MM0,g,CLK,X2/MM0:g,=,CLK:b\n')
        con = sqlite3.connect(str(PM.index(d / 'pm.csv')))
        try:
            offs = con.execute("SELECT offs FROM net WHERE name='clk'").fetchone()
        finally:
            con.close()
        check('pin map: nets differing only in case keep all their rows', offs is not None and len(offs[0]) == 16)
        # Name lookup RC: every terminal of a net with more than 12 pins
        lines = ['.SUBCKT TOP CLK VDD VSS', '*|NET CLK 20f', '*|P (CLK I 0 0 0)']
        rows = ['device,pin,net,dspf_node,polygon_node,reduced_node']
        for i in range(20):
            lines += [f'*|I (XI{i}/MM0:g XI{i}/MM0 g I 0 0 0)', f'R{i} CLK XI{i}/MM0:g 10 $lvl=1',
                      f'Cg_{i} XI{i}/MM0:g VSS 1f']
            rows.append(f'MXI{i}/MM0,g,CLK,XI{i}/MM0:g,=,CLK:XI{i}')
        (d / 'lk.dspf').write_text('\n'.join(lines + ['.ENDS', '']))
        (d / 'run' / 'tol0.3').mkdir(parents=True)
        (d / 'run' / 'tol0.3' / 'pin_map.csv').write_text('\n'.join(rows) + '\n')
        (d / 'tb.sp').write_text('* tb\n')
        (d / 'lk.yaml').write_text(f'name: lk\nmode: block\ninput:\n  netlist: {d / "lk.dspf"}\n  top: TOP\n'
                                   f'testbench: {d / "tb.sp"}\noutput_dir: {d / "run"}\n')
        res = LK.search(d, 'lk.yaml', 'CLK', '', '0.3')
        rc = ((res.get('nets') or [{}])[0].get('rc') or {}).get('dspf') or {}
        check('Name lookup: RC of a net with more than 12 pins counts every pin', rc.get('R') == 20
              and abs(rc.get('C', 0) - 20) < 1e-6, f'{res.get("error")} {rc}')
        # netblock: a receiver bridging two others merges all three (was: one left with no node, 1 mohm to D)
        ck = Circuit(name='TOP', ports=['IN', 'OUT', 'VDD', 'VSS'], ground='VSS')
        ck.nets['NET'] = Net('NET', 0.0, ['drv', 'n1', 'n2'])
        for n in ('drv', 'n1', 'n2'):
            ck.nodes[n] = Node(n, 'NET', 'devterm')
        for n in ('IN', 'OUT', 'VDD', 'VSS'):
            ck.nodes[n] = Node(n, n, 'port')
        ck.devices = [Device('MX0/MM0', 'M', dict(d='drv', g='IN', s='VSS', b='VSS'), 'nmos')] + [
            Device(f'MX{i}/MM{j}', 'M', dict(d='OUT', g=g, s='VSS', b='VSS'), 'nmos')
            for i, j, g in ((1, 0, 'n1'), (2, 0, 'n2'), (3, 0, 'n1'), (3, 1, 'n2'))]
        ck.res = [Res('R1', 'drv', 'n1', 500.0, 'M1'), Res('R2', 'n1', 'n2', 10.0, 'M1')]
        ck.caps = [Cap('C1', 'n1', 'VSS', 1e-15, ('M1',), None, False), Cap('C2', 'n2', 'VSS', 1e-15, ('M1',), None, False)]
        red = NB.compact(ck, {d_.name for d_ in ck.devices}, {'NET'}, tol=0.3)
        check('netblock: receivers joined through a third one are one hub behind the wire R',
              len({d_.terms['g'] for d_ in red.devices[1:]}) == 1 and min(r.value for r in red.res) >= 500,
              f'{[d_.terms["g"] for d_ in red.devices]} {[(r.n1, r.n2, r.value) for r in red.res]}')
        # block._net_nodes: nets outside the nodes in memory (a focused StreamCircuit) via ports / devices

        class _Part:
            nodes = {'a1': Node('a1', 'A', 'sub')}
            ports = ['P']
            devices = [Device('MX1/MM0', 'M', dict(d='X1/MM0:d', g='g1', s='VSS', b='VSS'), 'nmos')]

            def net_of(self, n):
                return {'a1': 'A', 'P': 'P', 'X1/MM0:d': 'B'}.get(n, n)
        from . import block as BLK
        check('block: init nets outside a focused circuit are still found (port, device terminal)',
              BLK._net_nodes(_Part(), ['A', 'B', 'P']) == {'A': 'a1', 'B': 'X1/MM0:d', 'P': 'P'})
        # include scan of a large file: .inc lines too; an extracted DSPF is not scanned
        from .sim import spectre as SPX
        (d / 'sub.pm').write_text('* m\n')
        (d / 'w.lib').write_text('* big wrapper\n.inc "sub.pm"\n' + '* pad\n' * 50)
        (d / 'x.dspf').write_text('*|DSPF 1.0\n.include "sub.pm"\n' + '* pad\n' * 50)
        old_big = SPX._REUSE_BIG
        SPX._REUSE_BIG = 10
        try:
            t1 = [q.name for q in SPX.include_tree(f'.include "{d / "w.lib"}"\n', d)]
            t2 = [q.name for q in SPX.include_tree(f'.include "{d / "x.dspf"}"\n', d)]
        finally:
            SPX._REUSE_BIG = old_big
        check('cache keys: a large wrapper\'s .inc is followed, a large DSPF\'s .include too (byte scan)',
              t1 == ['w.lib', 'sub.pm'] and t2 == ['x.dspf', 'sub.pm'], f'{t1} {t2}')
        # stream: a node line before the first *|NET is skipped, as the memory reader does
        (d / 'pre.dspf').write_text('.SUBCKT TOP A VDD VSS\n*|P (A I 0 0 0)\n*|NET A 1f\n*|P (A I 0 0 0)\n'
                                    'R1 A A:1 10\n.ENDS\n')
        ixp = STX.Index(d / 'pre.dspf').scan()
        check('DSPF readers: a node line before any *|NET is skipped (memory and stream)',
              list(ixp.net_nodes(0)) == ['A', 'A:1'] and XD.read(d / 'pre.dspf').stats()['nodes'] == 2)
        # readable: nested instance-local nodes and their monitor paths
        c5 = Circuit(name='TOP', ports=['IN', 'OUT', 'VDD', 'VSS'], ground='VSS')
        for n in ('IN', 'OUT', 'VDD', 'VSS'):
            c5.nets[n] = Net(n, 0.0, [n]); c5.nodes[n] = Node(n, n, 'port')
        c5.nets['XPE0/XFA0/n1'] = Net('XPE0/XFA0/n1', 0.0, ['XPE0/XFA0/n1'])
        c5.nodes['XPE0/XFA0/n1'] = Node('XPE0/XFA0/n1', 'XPE0/XFA0/n1', 'sub')
        c5.devices = [Device('MXPE0/XFA0/MM0', 'M', dict(d='OUT', g='IN', s='XPE0/XFA0/n1', b='VSS'), 'nmos')]
        npth = {}
        txt5 = RD.write(c5, d / 'r5.sp', cdl=None, event=_Ev(), sel=_Sel(), toggling={'IN', 'OUT'},
                        node_paths=npth).read_text()
        check('readable: a nested instance\'s own node is local in its subckt, its path inst.node',
              '\nMM0 OUT IN n1 VSS' in txt5 and npth.get('XPE0/XFA0/n1') == 'XPE0/XFA0.n1', str(npth))
        from . import monitor as MON
        check('monitor: a crossing before `after` is not returned',
              MON._cross([0.0, 0.9, 1.1, 2.0], [0.0, 0.0, 0.7, 0.7], 0.35, after=1.05) is None)
        check('monitor: a plateau on the level is one crossing, at its first sample (none if that is before after)',
              MON._cross([0, 1, 2, 3], [0, .5, .5, 1], .5, after=1.5) is None
              and MON._cross([0, 1, 2, 3], [0, .5, .5, 1], .5) == 1)
        # third review round ------------------------------------------------------------------------------
        # an output port on a receiver's node names the hub (the port stays connected)
        cz = Circuit(name='T', ports=['Z', 'A', 'VSS'], ground='VSS')
        cz.nets['N'] = Net('N', 0.0, ['D', 'Z'])
        cz.nodes['D'], cz.nodes['Z'] = Node('D', 'N', 'devterm'), Node('Z', 'N', 'port')
        for n in ('A', 'VSS'):
            cz.nets[n] = Net(n, 0.0, [n]); cz.nodes[n] = Node(n, n, 'port')
        cz.devices = [Device('MDRV', 'M', dict(d='D', g='A', s='VSS', b='VSS'), 'nm'),
                      Device('MX/MM0', 'M', dict(d='A', g='Z', s='VSS', b='VSS'), 'nm')]
        cz.res = [Res('Rw', 'D', 'Z', 100.0, 'M1')]
        cz.caps = [Cap('C1', 'Z', 'VSS', 1e-15, ('M1',), None, False)]
        rz = NB.compact(cz, {'MDRV', 'MX/MM0'}, {'N', 'A'}, tol=0.3)
        check('netblock: a gate on an output port\'s node joins the port (the port keeps its wire R)',
              rz.devices[1].terms['g'] == 'Z' and [(r.n1, r.n2, r.value) for r in rz.res] == [('N:drv', 'Z', 100.0)],
              f'{rz.devices[1].terms} {[(r.n1, r.n2, r.value) for r in rz.res]}')
        # same-net coupling across a resistor stays a cap between the two compact nodes
        ck.caps = [Cap('C1', 'n1', 'VSS', 1e-15, ('M1',), None, False), Cap('Cs', 'drv', 'n2', 0.5e-15, ('M1',), None, True)]
        rs = NB.compact(ck, {d_.name for d_ in ck.devices}, {'NET'}, tol=0.3)
        cs = [(c_.n1, c_.n2, c_.value) for c_ in rs.caps if c_.name.startswith('Cs_')]
        check('netblock: a same-net coupling cap across the wire R is kept between its compact nodes',
              len(cs) == 1 and abs(cs[0][2] - 0.5e-15) < 1e-21 and cs[0][0] != cs[0][1], str(cs))
        # stream: the init node of a net does not depend on what was focused before
        (d / 'fo.dspf').write_text('.subckt T A VSS\n*|NET A 0\n*|P (A I 0 0 0)\n*|NET N 1f\n*|S (N:1 0 0)\n'
                                   '*|I (G M1 G I 0 0 0)\nR1 N:1 G 1\nCc_1 A N:1 1f\n* Instance Section\n'
                                   'M1 A G VSS VSS NM\n.ends T\n')
        sc = STX.StreamCircuit(STX.Index(d / 'fo.dspf').scan())
        b0 = BLK._net_nodes(sc, ['N'])
        sc.focus({'A'})
        check('block: a stream init node is the same before and after focus()', b0 == BLK._net_nodes(sc, ['N']) == {'N': 'G'},
              f'{b0} {BLK._net_nodes(sc, ["N"])}')
        # includes: a child of a large wrapper changes the cross-run reuse key; a same-size edit with the mtime put
        # back is seen; .inc inside a large DSPF and INCLUDE's whitespace forms are found
        import os as _os
        (d / 'inc').mkdir()
        (d / 'inc' / 'a.inc').write_text('a')
        (d / 'inc' / 'b.inc').write_text('b')
        (d / 'inc' / 'wrapper.inc').write_text('.inc a.inc\n' + '* padding\n' * 20)
        (d / 'inc' / 'tb.sp').write_text('.inc wrapper.inc\n')
        old_big = SPX._REUSE_BIG
        SPX._REUSE_BIG = 64
        try:
            k1 = SPX.reuse_key(d / 'inc', 'tb.sp')
            (d / 'inc' / 'a.inc').write_text('changed')
            k2 = SPX.reuse_key(d / 'inc', 'tb.sp')
            w = d / 'inc' / 'wrapper.inc'
            SPX.include_text(w)
            st_ = w.stat()
            w.write_text(w.read_text().replace('a.inc', 'b.inc'))
            _os.utime(w, ns=(st_.st_atime_ns, st_.st_mtime_ns))
            memo_ok = 'b.inc' in SPX.include_text(w)
            forms = []
            for txt in ('*|DSPF 1.0\n.inc a.inc\n', '* x\n.inc\v a.inc\n'):
                (d / 'inc' / 'f.inc').write_text(txt + '* padding\n' * 20)
                forms.append(SPX.includes(SPX.include_text(d / 'inc' / 'f.inc')))
        finally:
            SPX._REUSE_BIG = old_big
        check('cache keys: a large wrapper\'s child changes the reuse key; same-size edits are seen; .inc in a DSPF',
              k1 != k2 and memo_ok and forms == [['a.inc'], ['a.inc']], f'{k1 != k2} {memo_ok} {forms}')
        # edge_window: after a glitch back to 0 a slow full rise keeps its slew; a glitch alone is no edge
        from . import internal as INT
        ew = INT.edge_window([0, 10, 20, 30, 40, 60, 100], [0, 0, .7, 0, .2, .6, 1], 'rise', 0, 1, 0, 100)
        eg = INT.edge_window([0, 10, 20, 30, 60, 100], [0, 0, .7, 0, 0, 0], 'rise', 0, 1, 0, 100)
        check('internal: slew after a glitch starts at its return (a slow edge keeps its slew); a glitch is no edge',
              ew[2] is not None and 30 <= ew[2] <= 35 and eg[1] is None, f'{ew} {eg}')
        # two references: a measure the cut has and the full reference lacks fails the total (measures: all)
        (d / 'tr').mkdir()
        (d / 'tr' / 'report.json').write_text(json.dumps({'levels': [
            {'level': 'dspf', 'measures': {'d_y': 1., 's_y': 2.}}, {'level': 'tol0.3', 'measures': {'d_y': 1., 's_y': 2.}}]}))
        rc_ = INT._two_ref(d / 'tr', {'verify': {'target': .05, 'measures': 'all', 'abs': {}, 'fail_exit_code': 1}},
                           {'d_y': 1.}, 'full', lambda *_: None)
        sts = [r_['total']['status'] for r_ in json.loads((d / 'tr' / 'report.json').read_text())['two_ref']['rows']]
        check('internal: a cut measure missing from the full reference fails the total (measures: all)',
              rc_ == 1 and all(x.startswith('FAIL (reference missing: s_y') for x in sts), f'{rc_} {sts}')
        # GUI delete guard: runs/ linked to the project itself
        from .gui import manage as MG, project as PJ
        from unittest.mock import patch as _patch
        pr_ = d / 'proj'
        (pr_ / 'configs').mkdir(parents=True)
        (pr_ / 'docs').mkdir()
        (pr_ / 'runs').symlink_to(pr_, target_is_directory=True)
        with _patch.object(PJ, '_out_dir', return_value=pr_ / 'runs' / 'docs'):
            try:
                MG._results_dir(pr_, 'configs/t.yaml'); refused = False
            except ValueError:
                refused = True
        check('gui: results are never deleted through a runs/ that links to the project itself', refused)
        # readable: XA/XB and XA_XB get two subckt names
        c6 = Circuit('T', ports=['VSS'])
        c6.nodes['VSS'] = Node('VSS', 'VSS')
        for dn in ('MXA/XB/MM0', 'MXA_XB/MM0'):
            c6.devices.append(Device(dn, 'M', dict.fromkeys('dgsb', 'VSS'), 'NM'))
        from types import SimpleNamespace as _NS
        t6 = RD.write(c6, d / 'r6.sp', sel=_NS(path_devices={x.name for x in c6.devices}, outputs=[]),
                      event=_NS(supplies=['VSS'], trigger_pin='VSS', name='e', rising=True, t_trig=0, static={}),
                      toggling=set()).read_text()
        sn = [ln.split()[1] for ln in t6.splitlines() if ln.startswith('.subckt')]
        check('readable: instance paths that differ only by / vs _ get distinct subckt names', len(sn) == len(set(sn)), str(sn))
        # MOSFET comments end at their physical line; a what-if parameter goes before the comment
        (d / 'mc.dspf').write_text('.subckt T D G S B\nM1 D G S B NM w=1u $X=2\n    + l=1u\nM2 D G S B NM w=1u//note\n.ends T\n')
        from . import whatif as WI
        v6 = WI.full_with_devices(_NS(dspf_path=str(d / 'mc.dspf')), {'M1': {'nf': '2'}}, d / 'mc2.dspf')
        pm = [x.params for x in XD.read(d / 'mc.dspf').devices]
        pm2 = [x.params for x in XD.read(v6).devices]
        pst = [x.params for x in STX.Index(v6).scan().devices]
        check('DSPF readers: a MOSFET comment ends at its line (+ l=1u is read); what-if nf is not commented out',
              pm == [{'w': '1u', 'l': '1u'}, {'w': '1u'}] and pm2[0] == {'w': '1u', 'nf': '2', 'l': '1u'} and pst == pm2,
              f'{pm} {pm2} {pst}')
        # PSF: a trace with a non-numeric sample is not used (it would shift against time)
        (d / 'bad.tran').write_text('VALUE\n"time" 0\n"v" 0\n"time" 1\n"v" invalid\n"time" 2\n"v" 1\n')
        check('PSF: a trace with a non-numeric sample is dropped whole', 'v' not in PSF.read_tran(d / 'bad.tran'))
        # Name lookup: an internal event folder's reduced netlist (block-mode name)
        (d / 'e2' / 'tol0.3').mkdir(parents=True)
        (d / 'e2' / 'tol0.3' / 'T_tol0.3.sp').write_text('.subckt T A\n.ends T\n')
        check('Name lookup: the reduced netlist of an internal event folder is found',
              str(LK._level_files({'input': {}}, d, d / 'e2', 'e2', '0.3').get('reduced', '')).endswith('T_tol0.3.sp'))
        # fourth review round
        ix4 = STX.Index(d / 'fo.dspf').scan()
        check('stream: a same-net Cs_ element name leads to its net (what-if focus)',
              STX.nets_of_tokens(ix4, ['Cs_N_1__G']) == ['N'], str(STX.nets_of_tokens(ix4, ['Cs_N_1__G'])))
        t_ = [0.0, 1.00e-9, 1.09e-9, 1.10e-9, 1.12e-9, 1.15e-9, 1.20e-9, 1.94e-9, 1.95e-9, 2.00e-9]
        v_ = [0.0, 0.0, 0.0, 0.35, 0.50, 0.35, 0.0, 0.0, 0.35, 0.56]
        tf_, x5_, _ = INT.edge_window(t_, v_, 'rise', 0.0, 0.7, 1.00e-9, 2.00e-9)
        check('internal: a glitch before an edge still going at the window end is skipped too',
              x5_ is not None and abs(x5_ - 1.95e-9) < 1e-12 and 1.15e-9 < tf_ < 1.95e-9, f'{tf_} {x5_}')
        co = Circuit(name='T', ports=['A', 'VSS'], ground='VSS')
        co.nets['A'] = Net('A', 0.0, ['A'])
        co.nodes['A'] = Node('A', 'A', 'port')
        co.caps = [Cap('Cx', 'p', 'q', 1e-15, (), None, True)]      # ends on no net (orphan)
        ro = NB.compact(co, set(), {'A'}, tol=0.3)
        check('netblock: a coupling cap on no net is not taken for a same-net one',
              not [c_ for c_ in ro.caps if c_.name.startswith('Cs_')], str([(c_.name, c_.n1, c_.n2) for c_ in ro.caps]))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _block_checks(check) -> None:
    import shutil
    from . import block, config as C
    from .sim import spectre as SP
    from .gui import project
    d = Path(tempfile.mkdtemp(prefix='pexreduce_selftest_block_'))
    try:
        (d / 'models').mkdir()
        (d / 'models' / 'm.pm').write_text('* models\n')
        (d / 'tb').mkdir()
        (d / 'tb' / 'tb.sp').write_text('* tb\n.inc ../models/m.pm\n.include "{NETLIST}"\nXDUT a b BLK\n'
                                        '.measure tran d1 trig v(a) val=0.5 rise=1 targ v(b) val=0.5 rise=1\n.end\n')
        (d / 'blk.cdl').write_text('.SUBCKT BLK b a\nM0 b a 0 0 nmos_rvt\n.ENDS\n')
        cfg_text = ('name: st\nmode: block\ninput: {netlist: blk.dspf, top: BLK, cdl: blk.cdl}\ntestbench: tb/tb.sp\n'
                    'init: {instance: XDUT, nets: {n1: 0.5}}\nverify: {target: 0.05, abs: {v0: 10m}}\n')
        (d / 'cfg.yaml').write_text(cfg_text)
        cfg, evs = C.load(str(d / 'cfg.yaml'))
        check('block: config loads', cfg['mode'] == 'block' and evs == [] and cfg['verify']['abs'] == {'v0': 0.01}
              and cfg['reduce']['coupling']['placement'] == 'auto')
        (d / 'bad.yaml').write_text(cfg_text + 'levels: {pi: {sim: true}}\n')
        try:
            C.load(str(d / 'bad.yaml')); refused = False
        except ValueError:
            refused = True
        check('block: levels.pi refused', refused)
        net = d / 'level.sp'
        net.write_text('.subckt BLK a b\n.ends\n')
        name = block._testbench(SP, cfg, 'reduced', str(net), d / 'run', [('n1', 0.5)])
        t = (d / 'run' / name).read_text()
        check('block: {NETLIST} replaced', str(net.resolve()) in t and '{NETLIST}' not in t)
        check('block: relative include made absolute', str((d / 'models' / 'm.pm').resolve()) in t)
        check('block: init before .end', 'nodeset XDUT.n1=0.5' in t and t.index('nodeset') < t.rindex('.end'))
        m = SP.parse_mt("$ x\n.title 't'\nd1 v0 temper\nalter#\n1.5e-10 failed 25 1\n")
        check('block: .mt0 parsed', m == {'d1': 1.5e-10, 'v0': None})
        try:
            SP.parse_mt('d1\n1e-10\n2e-10\n'); refused = False
        except RuntimeError:
            refused = True
        check('block: sweep .mt0 refused', refused)
        w = Path(block._cdl_dropin(str(d / 'blk.cdl'), 'BLK', 'BLK', ['a', 'b'], d / 'cdl')).read_text()
        check('block: CDL drop-in keeps the DSPF port order', '.subckt BLK a b' in w and 'Xcdl b a BLK__cdl' in w)
        c = block._compare({'d1': 100.0, 'v0': 0.5}, {'d1': 104.0, 'v0': 0.505}, cfg)
        c2 = block._compare({'d1': 100.0, 'v0': 0.5}, {'d1': 106.0, 'v0': 0.6}, cfg)
        check('block: PASS / FAIL rule (relative + absolute)', not c['bad'] and sorted(c2['bad']) == ['d1', 'v0'])
        from .emit import canvas_gate as CG
        cells = {}
        for n, m, ins, outs in (('XF', 'DFFHQNx1_ASAP7_75t_R', {'D': 'NXT', 'CLK': 'CLK'}, {'QN': 'Q'}),
                                ('XA', 'NAND2xp5_ASAP7_75t_R', {'A': 'Q', 'B': 'IN'}, {'Y': 'X'}),
                                ('XB', 'INVx1_ASAP7_75t_R', {'A': 'X'}, {'Y': 'NXT'})):
            c = CG.Cell(n, m, None, {}, 'path'); c.ins, c.outs = dict(ins), dict(outs); cells[n] = c
        CG.levels_bfs(cells, ['CLK', 'IN'])
        check('block: stage order cuts the loop at the flip-flop',
              [cells[k].level for k in ('XF', 'XA', 'XB')] == [1, 2, 3])
        from .sim import psf
        (d / 'w.tran').write_text('HEADER\nTRACE\n"a" "V"\n"XDUT.n1" "V"\nVALUE\n"time" 0\n"a" 0\n"XDUT.n1" 1\n'
                                  '"time" 1e-09\n"a" 0.5\n"XDUT.n1" 0\nEND\n')
        check('block: waveform file read (names, only the kept signals)',
              psf.signal_names(d / 'w.tran') == ['a', 'XDUT.n1']
              and psf.read_tran(d / 'w.tran', {'XDUT.n1'}) == {'time': [0.0, 1e-09], 'XDUT.n1': [1.0, 0.0]})
        w = project.prompt(d, 'cfg.yaml', 'whatif', 'x', [])['text']
        k = project.prompt(d, 'cfg.yaml', 'config', 'x', [])['text']
        check('block: LLM prompt is block-aware (no pi level offered, ask before writing a config)',
              'BLOCK mode' in w and 'or `mode: pi`' not in w and 'never write `mode: pi`' in w
              and 'answer only with your questions' in k)
        if (Path(__file__).parent / 'stream.py').exists():         # reduce.engine stream (not in every release)
            _stream_checks(check, d)
        from . import state as ST
        from collections import defaultdict as _dd
        big = dict(key='k', rep=[dict(net=f'n{i}', R={'a': [(1, 2.0)]}) for i in range(1500)]
                   + [dict(net='prov', Cc={f'c{i}': [('x', 0.5)] for i in range(2500)})],
                   dd=_dd(list, {'a': [1]}), t=(1, [2] * 3000), s={'x'})
        with open(d / 'st.pkl', 'wb') as f:
            ST._dump(big, f)
        with open(d / 'st.pkl', 'rb') as f:
            back = ST._load(f)
        check('state: saved record by record (long lists / dicts), loads back equal with the same types',
              back == big and type(back['dd']) is _dd and type(back['t']) is tuple and type(back['s']) is set)
        # hierarchical CDL: flattened leaf names as a flat DSPF names them, block ports, one page per subckt
        (d / 'h.cdl').write_text(
            '.SUBCKT INVx1_X A Y VDD VSS\nM0 Y A VSS VSS nmos\nM1 Y A VDD VDD pmos\n.ENDS\n'
            '.SUBCKT NAND2xp5_X A B Y VDD VSS\nM0 Y A n1 VSS nmos\nM1 n1 B VSS VSS nmos\n.ENDS\n'
            '.SUBCKT BLKA I J O VDD VSS\nXI1 I m VDD VSS INVx1_X\nXN1 m J O VDD VSS NAND2xp5_X\n.ENDS\n'
            '.SUBCKT TOPB IN1 IN2 OUT VDD VSS\nXU1 IN1 IN2 mid VDD VSS BLKA\nXU2 mid IN2 OUT VDD VSS BLKA\n.ENDS\n')
        from .adapters import cdl as CDLR
        from .emit import canvas_gate as CGH, svg_schem as SVH
        hi = CDLR.read(d / 'h.cdl', 'TOPB')
        check('block: hierarchical CDL flattened to leaf cells (DSPF names)',
              sorted(hi.inst_master) == ['XU1/XI1', 'XU1/XN1', 'XU2/XI1', 'XU2/XN1']
              and hi.inst_pins['XU2/XN1'] == {'A': 'XU2/m', 'B': 'IN2', 'Y': 'OUT', 'VDD': 'VDD', 'VSS': 'VSS'}
              and hi.inst_pins['XU1/XN1']['Y'] == 'mid' and hi.blocks == {'XU1': 'BLKA', 'XU2': 'BLKA'}
              and CGH.block_ports(hi, 'BLKA') == {'I': 'in', 'J': 'in', 'O': 'out'})
        rh = SVH.draw_cdl(d / 'h.cdl', 'TOPB', d / 'hsch')
        check('block: hierarchical schematic, one page per subckt (boxes link to it)',
              rh.get('pages') == 2 and (d / 'hsch' / 'sub_BLKA.html').is_file()
              and 'sub_BLKA.html' in (d / 'hsch' / 'top.svg').read_text() and rh.get('cells') == 2)
        r = project.check_text(d, 'cfg.yaml', cfg_text, where=d, new=False)
        check('block: GUI check accepts a block config', r.get('ok') and r['info']['events'] == ['block'])
    finally:
        shutil.rmtree(d, ignore_errors=True)
