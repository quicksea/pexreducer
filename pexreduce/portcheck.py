# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Acceptance checks for a port (docs/PORT_HANDOFF.md):

  pexreduce selftest --adapter FILE [--format NAME] [--profile P]   a new extractor reader on one of its DSPF files
  pexreduce selftest --sim BACKEND [--models FILE]                  a new simulator on a one-inverter deck (ASAP7)

Each prints one line per check, PASS / WARN / FAIL, and returns 1 if anything FAILs. WARN = works, but a feature
(layer Pareto, drawings, polygon level) will be poorer.
"""
from __future__ import annotations
import os
import tempfile
from collections import defaultdict
from pathlib import Path

# Spectre 20.1, ASAP7 7nm_TT.pm, 0.7 V, 25 C: the reference the inverter check compares with
INV_REF = {'Y:pin:delay_ps': 13.325, 'Y:pin:slew_ps': 18.396}
INV_TOL = {'Y:pin:delay_ps': 0.02, 'Y:pin:slew_ps': 0.05}

INV_SP = """* one ASAP7 inverter with a small RC load: the simulator acceptance deck
.subckt INVTEST A Y VDD VSS
MP Y A VDD VDD pmos_rvt L=2e-08 W=8.1e-08 nfin=3
MN Y A VSS VSS nmos_rvt L=2e-08 W=8.1e-08 nfin=3
R1 Y Y2 300
C1 Y2 VSS 2f
C2 Y VSS 0.5f
.ends
"""


def _line(res, status, name, why=''):
    res.append(status)
    print(f'  {status:4s}  {name}' + (f'  ({why})' if why else ''))


def adapter(path, fmt='xact-dspf', profile=None) -> int:
    from . import backends as B
    from .reduce import lossless
    cfg = {'input': {'format': fmt, 'netlist': str(path), 'pdk_profile': profile}}
    res = []
    print(f'adapter check: {path} (input.format {fmt})')
    try:
        ckt = B.read_netlist(cfg)
    except SystemExit:
        raise
    except Exception as e:
        _line(res, 'FAIL', 'read', f'{type(e).__name__}: {e}')
        return 1
    st = ckt.stats()
    _line(res, 'PASS', 'read', ', '.join(f'{k} {v}' for k, v in st.items()))
    _line(res, 'PASS' if ckt.ports else 'FAIL', 'ports from the top subckt', f'{len(ckt.ports)} ports')
    known = set(ckt.nodes) | set(ckt.nets) | {ckt.ground}
    bad_r = [r.name for r in ckt.res if r.n1 not in known or r.n2 not in known]
    _line(res, 'FAIL' if bad_r else 'PASS', 'every R end is a known node', f'{len(bad_r)} not: {bad_r[:3]}' if bad_r else '')
    bad_c = [c.name for c in ckt.caps if c.n1 not in known or (c.coupling and c.n2 not in known)]
    _line(res, 'FAIL' if bad_c else 'PASS', 'every C end is a known node', f'{len(bad_c)} not: {bad_c[:3]}' if bad_c else '')
    rails = {p.upper() for p in ckt.ports} | {ckt.ground.upper()}      # supplies: ports, not extracted as RC nets
    bad_d = [f'{d.name}.{t}' for d in ckt.devices for t, n in d.terms.items()
             if ckt.net_of(n) is None and n.upper() not in rails]
    _line(res, 'FAIL' if bad_d else 'PASS', 'every device terminal is on a net or a port',
          f'{len(bad_d)} not: {bad_d[:3]}' if bad_d else f'{len(ckt.devices)} devices')
    devt = sum(1 for n in ckt.nodes.values() if n.kind == 'devterm')
    _line(res, 'PASS' if devt else 'FAIL', 'device-terminal nodes marked (kind devterm)', f'{devt} nodes')
    if ckt.res:
        lay = sum(1 for r in ckt.res if r.layer and r.layer != '?')
        pc = 100.0 * lay / len(ckt.res)
        _line(res, 'PASS' if pc == 100 else 'WARN' if pc else 'FAIL', 'R with a layer name', f'{pc:.0f} %; explain '
              'and scale-by-layer need it' if pc < 100 else f'{pc:.0f} %')
        layers = sorted({r.layer for r in ckt.res if r.layer and r.layer != '?'})
        print(f'        layers: {", ".join(layers[:20])}{" ..." if len(layers) > 20 else ""}')
    xy = sum(1 for n in ckt.nodes.values() if n.xy)
    pc = 100.0 * xy / max(1, len(ckt.nodes))
    _line(res, 'PASS' if pc > 50 else 'WARN', 'nodes with coordinates',
          f'{pc:.0f} %' + ('' if pc > 50 else '; polygon level and drawings need them'))
    cnet = defaultdict(float)
    for c in ckt.caps:
        cnet[ckt.net_of(c.n1) or c.n1] += c.value
        if c.coupling:
            cnet[ckt.net_of(c.n2) or c.n2] += c.value
    rep = [(n, net.total_c, cnet.get(n, 0.0)) for n, net in ckt.nets.items() if net.total_c > 0]
    off = [x for x in rep if abs(x[2] - x[1]) > 0.01 * x[1] + 1e-19]
    if rep:
        _line(res, 'PASS' if not off else 'WARN', 'net total C (header) = sum of its caps',
              f'{len(off)} of {len(rep)} nets differ > 1 %: {off[0][0]}' if off else f'{len(rep)} nets')
    try:
        clean = lossless.cleanup(ckt)
        tot = lambda k: sum(c.value for c in k.caps)
        d = abs(tot(clean) - tot(ckt)) / max(tot(ckt), 1e-30)
        _line(res, 'PASS' if d < 1e-9 else 'FAIL', 'lossless cleanup keeps total C',
              f'{len(ckt.res)} -> {len(clean.res)} R')
    except Exception as e:
        _line(res, 'FAIL', 'lossless cleanup', f'{type(e).__name__}: {e}')
    n_fail = res.count('FAIL')
    print(f'adapter check: {res.count("PASS")} pass, {res.count("WARN")} warn, {n_fail} fail')
    return 1 if n_fail else 0


def simulator(backend='spectre', models='models/7nm_TT.pm', record=False, path=None) -> int:
    import yaml
    from . import backends as B, config as C, run as RUN
    res = []
    models = Path(models).resolve()
    print(f'simulator check: backend {backend}, models {models}')
    if not models.exists():
        _line(res, 'FAIL', 'model file', 'not found; give --models (the ASAP7 7nm_TT.pm of the release)')
        return 1
    with tempfile.TemporaryDirectory(prefix='pexreduce_simcheck_') as td:
        td = Path(td)
        (td / 'inv.sp').write_text(INV_SP)
        cfg_text = dict(name='simcheck', input=dict(netlist='inv.sp', top='INVTEST'),
                        simulator=dict(backend=backend, includes=[str(models)], temp=25, jobs=1,
                                       **({'path': os.path.abspath(path)} if path else {})),   # never resolve links: launchers need their name
                        supplies={'VDD': 0.7, 'VSS': 0}, trigger=dict(pin='A', edge='rise', t='100p', tr='20p'),
                        window='300p', outputs=['Y'],
                        verify=dict(metrics=[dict(type='delay', **{'from': 'trigger'}, to='output', at=['pin'], th=0.5),
                                             dict(type='slew', at='pin', lo=0.1, hi=0.9)]),
                        output_dir=str(td / 'out'))
        (td / 'c.yaml').write_text(yaml.safe_dump(cfg_text))
        try:
            cfg, evs = C.load(td / 'c.yaml')
            sim = B.use(cfg)
            sim.REUSE = False
            wf, _ = RUN._sim(td / 'inv.sp', evs[0], td / 'sim', ['A', 'Y'])
            m = RUN.measure(wf, evs[0], ['Y'], cfg['verify']['metrics'])
        except SystemExit:
            raise
        except Exception as e:
            _line(res, 'FAIL', 'deck + run + waveforms', f'{type(e).__name__}: {e}')
            return 1
        _line(res, 'PASS', 'deck + run + waveforms', ', '.join(f'{k} {v:.2f}' for k, v in m.items()))
    if record:
        print('  reference (paste into portcheck.INV_REF): ' + repr({k: round(v, 3) for k, v in m.items()}))
        return 0
    for k, ref in INV_REF.items():
        if ref is None:
            _line(res, 'WARN', k, 'no reference recorded')
            continue
        e = (m[k] - ref) / ref
        _line(res, 'PASS' if abs(e) <= INV_TOL[k] else 'FAIL', f'{k} vs Spectre reference',
              f'{m[k]:.2f} vs {ref:.2f}: {100 * e:+.2f} % (limit {100 * INV_TOL[k]:.0f} %)')
    n_fail = res.count('FAIL')
    print(f'simulator check: {res.count("PASS")} pass, {res.count("WARN")} warn, {n_fail} fail')
    return 1 if n_fail else 0
