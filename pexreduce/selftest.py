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
    except Exception as e:
        check('block: checks ran', False, f'{type(e).__name__}: {e}')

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
    for eng in ('memory', 'stream'):
        (d / f'mini_{eng}.yaml').write_text(
            f'name: mini_{eng}\nmode: block\ninput: {{netlist: mini.dspf, top: BLK2}}\ntestbench: tb/tb.sp\n'
            f'supplies: [VDD, VSS]\nreduce: {{tol: 0.3, engine: {eng}}}\nemit: {{schematic: {{enable: false}}}}\n'
            'levels: {dspf: {sim: false}, polygon: {netlist: true, sim: false}, reduced: {netlist: true, sim: false},'
            ' cdl: {sim: false}}\noutput_dir: runs/{name}\n')
        cfg, _ = C.load(str(d / f'mini_{eng}.yaml'))
        block.main(cfg, log=lambda *a: None)
        outs[eng] = Path(cfg['output_dir'])
    rd = lambda eng, rel: (outs[eng] / rel).read_bytes()
    check('stream: reduced netlist and blocks.json byte-identical to the memory engine',
          rd('memory', 'tol0.3/BLK2_tol0.3.sp') == rd('stream', 'tol0.3/BLK2_tol0.3.sp')
          and rd('memory', 'tol0.3/blocks.json') == rd('stream', 'tol0.3/blocks.json'))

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
    ck.focus(['Y'])
    pg = ck.polygon()
    file_el = {ln.split()[0]: ln.split()[1:4] for ln in ps.read_text().splitlines()
               if ln[:1] in 'RC' and len(ln.split()) >= 4}
    got = {e.name: [e.n1, e.n2, f'{e.value:.6g}'] for e in list(pg.res) + list(pg.caps)}
    check('stream: on-demand polygon of a net = the written polygon netlist (names, nodes, values)',
          got and all(file_el.get(k) == v for k, v in got.items()) and any(k.startswith('Cc_A__Y') for k in got)
          and ck.lines.get('R7') == 35)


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
