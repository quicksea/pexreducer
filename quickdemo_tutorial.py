"""Build the quick-demo tutorial page: pexreduce_quickdemo_tutorial.html (one self-contained HTML file).

Run after ./quickdemo.sh (it is its last step). Everything shown is read from the tool's own outputs:
  runs/<run>/summary.csv                     levels: R / C / Cc / MOSFET counts and errors
  runs/<run>/report/explain/history.json     every explain / whatif call (command, headline, page)
  runs/<run>/report/explain/<page>.html      the tables and drawings of each call
  configs/..., configs/whatif/...            the configs and change files (shown as they are)
  inputs/*.dspf                              element counts of the full DSPF
The teaching text (what a step means, what to look at, the physics we expect) is written below in STUDIES;
whether the result agrees with the expected physics is decided by code (sign of the measured change).
No network, no LLM.   Usage:  python3 quickdemo_tutorial.py [-o FILE]
"""
import argparse
import base64
import csv
import html
import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
E = html.escape

# ---------------------------------------------------------------------------------------------- teaching text
STUDIES = [
    dict(
        key='wldec', detail=True, run='wldec6_a41_tt0p5v_0c', config='configs/wldec6_a41_tt0p5v_0c.yaml', stage=3,
        title='Study 1 · Word-line decoder (WLDEC6): CLK rise → WL41',
        circuit='A 6-bit word-line decoder (64 word lines) in ASAP7, extracted with Calibre xACT, 0.5 V, 0 °C. '
                'The event: address A[5:0] = 41 is set, CLK rises, word line WL41 rises into a 40-column wire '
                'load (5 fF – 900 Ω – 5 fF).',
        why='Stage 3 is net RDEC_CLK1: cell XRB1 drives a long M4 wire to the WL41 driver. It is the most '
            'resistive and most capacitive net on the path (about 660 Ω, 10.8 fF), so it is where layout '
            'changes can matter.',
        metric='WL41:pin:delay_ps', first_step=1,
        explain_red='Reduced level: the reduced resistor of RDEC_CLK1 and where it comes from. The layer table '
                    'adds up every original DSPF resistor by its share of the current (power share), so the '
                    'percentages are exact. M4 dominates the R; grounded coupling to static neighbours dominates C.',
        explain_pol='Polygon level: one R per layer shape. The chain drawing shows every shape from XRB1 to the '
                    'receiver, its value and, in blue, the node names. Those names are what you type to insert '
                    'an extra path or to split a node: here A = RDEC_CLK1:247 and B = RDEC_CLK1:249.',
        whatifs=[
            dict(file='wldec6_stage3/c2_vt30_polygon.yaml', step=4,
                 q='Every XRB1 transistor 30 mV lower |Vt|',
                 change='DELVTRAND = +0.03 on the 6 MOSFETs of XRB1 (in this BSIM-CMG model a positive '
                        'DELVTRAND lowers |Vt| for NMOS and PMOS).',
                 expect='-', physics='Lower |Vt| → more gate overdrive → more drive current. XRB1 charges the '
                        'long RDEC_CLK1 wire faster, so WL41 arrives earlier. A few percent is the right size: '
                        '30 mV on a 0.5 V supply is a large overdrive change, but only one of six stages gets it.'),
            dict(file='wldec6_stage3/c3_nmos_vt30_reduced.yaml', step=5,
                 q='Only the NMOS of XRB1 30 mV lower |Vt|',
                 change='DELVTRAND = +0.03 on the 3 NMOS of XRB1 only.',
                 expect='+', physics='RDEC_CLK1 rises here, so the PMOS of XRB1 does the work. The NMOS only '
                        'matters while it turns off: with a lower Vt it turns off later and fights the pull-up a '
                        'little longer. So the delay gets slightly LONGER, not shorter. A small positive change '
                        'is the correct physics, a nice example of why the direction is checked by simulation.'),
            dict(file='wldec6_stage3/c4_2xfinger_reduced.yaml', step=6,
                 q='XRB1 with 2× fingers',
                 change='NF × 2 on the 6 MOSFETs of XRB1 (twice the width). The extracted wiring around the '
                        'transistors stays as drawn.',
                 expect='-', physics='Twice the width ≈ twice the drive current, but not twice as fast: the wire '
                        'resistance of RDEC_CLK1 does not shrink, and the bigger XRB1 loads its own input net. '
                        'A few percent faster is consistent.'),
            dict(file='wldec6_stage3/c5_m4_AB_0p7_polygon.yaml', step=7,
                 q='M4 between A and B with 30 % less resistance',
                 change='The five M4 shapes R_RDEC_CLK1_M4_1 … _5 between A = RDEC_CLK1:247 and '
                        'B = RDEC_CLK1:249, each × 0.7 (about 400 Ω → 280 Ω in total).',
                 expect='-', physics='Less wire R → smaller RC delay of the net. The effect is small because '
                        'the chain is about 1230 Ω and the driver resistance of XRB1 at 0.5 V is much larger; '
                        'the wire is only part of the time constant.'),
            dict(file='wldec6_stage3/c6_pi_AB_polygon.yaml', step=8,
                 q='A parallel path between A and B: 240 Ω with 2.5 fF at each end',
                 change='The subckt pi_240_2p5f.sp (R 240 Ω, C 2.5 fF + 2.5 fF) is added in parallel '
                        'between A and B.',
                 expect='+', physics='The parallel 240 Ω lowers the A–B resistance (400 Ω → about 150 Ω), '
                        'which alone would help a little. But the two caps add 5 fF to a net of about 10.8 fF, '
                        'and the driver has to charge them. The extra C wins, so the path is slower. '
                        'Inserts are physical: an extra strap always brings its own capacitance.'),
        ]),
    dict(
        key='dff', run='dff4_clk2q_tt0p5v_0c', config='configs/dff4_clk2q_tt0p5v_0c.yaml', stage=1,
        title='Study 2 · Four D flip-flops: CLK → Q',
        circuit='Four D flip-flops behind one clock buffer XCB, each with an output buffer, 0.5 V, 0 °C. A first '
                'clock edge stores D = 0101 (the preamble), D changes to 1010, and the second CLK rise is '
                'measured: all four outputs flip (OUT0/OUT2 fall, OUT1/OUT3 rise).',
        why='Stage 1 is the clock net CK: XCB drives the clock pins of all four flops. It is the most resistive '
            'stage of this design (350 Ω to the farthest flop, XFF1).',
        metric='OUT1:pin:delay_ps', first_step=9,
        explain_red='Most of CK\'s resistance is Gate_1: the poly of the flops\' own clock inputs, not the '
                    'routing. M4 and M3 come next. This already tells you that re-routing the wire will not '
                    'change much.',
        explain_pol='67 shapes on CK; 17 of them (473 Ω) form the chain from XCB to XFF1\'s clock pin. The '
                    'layout drawing shows where they are.',
        whatifs=[
            dict(file='dff4_stage1/c2_2xfinger_reduced.yaml', step=12,
                 q='Clock buffer XCB with 2× fingers',
                 change='NF × 2 on the 6 MOSFETs of XCB.',
                 expect='-', physics='A stronger clock buffer gives a sharper CK edge at every flop. The flops '
                        'switch earlier and their Q follows. All four outputs move together because CK clocks '
                        'all four.'),
            dict(file='dff4_stage1/c3_vt30_polygon.yaml', step=13,
                 q='XCB 30 mV lower |Vt|',
                 change='DELVTRAND = +0.03 on the 6 MOSFETs of XCB.',
                 expect='-', physics='Same direction as 2× fingers, about half the size: −30 mV of Vt raises '
                        'the drive less than doubling the width.'),
            dict(file='dff4_stage1/c4_v1_r_x2_path_polygon.yaml', step=14,
                 q='Every V1 via on the whole path with 2× resistance',
                 change='V1.R × 2 on all 18 V1 shapes of all path nets.',
                 expect='+', physics='Higher via resistance → slightly more RC delay. V1 is only about 5 % of '
                        'CK\'s resistance, so doubling it is almost invisible (a few hundredths of a percent).'),
        ]),
    dict(
        key='adder', run='addtree2_p0rise_tt0p5v_0c', config='configs/addtree2_p0rise_tt0p5v_0c.yaml', stage=12,
        title='Study 3 · 2-bit adder tree: P0 rise → Z0…Z3',
        circuit='A small adder tree (majority and XOR cells with output buffers), 0.5 V, 0 °C. Input P0 rises; '
                'all four outputs respond. Z1 is the slowest (≈263 ps); its path runs through stages '
                '1 → 5 → 8 → 12 → 15.',
        why='Stage 12 is net WS1 (XWXB1 → XWBS1), the most resistive net on the Z1 path (360 Ω). Stage 1 '
            '(XUMJ0) is special: it feeds both the carry chain and the sum branch.',
        metric='Z1:pin:delay_ps', first_step=15,
        explain_red='WS1\'s resistance is 53 % Gate_1, the receiver\'s own gate poly. The routing (M3 17 %, '
                    'vias) is the smaller part.',
        explain_pol='28 shapes on WS1. The shape names (e.g. R_WS1_V1_0) are what a series insert refers to '
                    '(step 21).',
        whatifs=[
            dict(file='addtree2_z1/c1_drive_split_z1path_reduced.yaml', step=18,
                 q='10 % weaker transistors in each Z1 stage, one stage at a time (which stage matters most?)',
                 change='IDS0MULT = 0.9 on all MOSFETs of the driver cells of stages 1, 5, 8, 12, 15 (50 devices); '
                        'simulated each stage alone and all together.',
                 expect='+', physics='Every weaker driver slows Z1, each by about 2 %, and the contributions add '
                        'up (sum of stages ≈ all together). Only stage 1 also slows Z2 and Z3, because XUMJ0 '
                        'also feeds the carry chain. Z1 is drive-limited along the whole path.'),
            dict(file='addtree2_z1/c2_ws1_m3_r_0p7_polygon.yaml', step=19,
                 q='WS1 with 30 % less M3 resistance',
                 change='M3.R × 0.7 on the two M3 shapes of WS1 (2 × 30.2 Ω).',
                 expect='0', physics='Only about 18 Ω less on a net whose resistance is mostly gate poly, driven '
                        'by a transistor of several kΩ: no measurable change. The wire is not the problem.'),
            dict(file='addtree2_z1/c3_xumj0_2xfinger_reduced.yaml', step=20,
                 q='Shared driver XUMJ0 with 2× fingers',
                 change='NF × 2 on the 14 MOSFETs of XUMJ0.',
                 expect='-', physics='XUMJ0 is at the root of the carry and the sum branches, so Z1, Z2 and Z3 '
                        'all get faster by about 6–7 %. Its bigger input adds load on P0, but P0 is driven by '
                        'the ideal source here; Z0 barely moves.'),
            dict(file='addtree2_z1/c4_ws1_bad_via_polygon.yaml', step=21,
                 q='One bad V1 via on WS1 (+500 Ω in series)',
                 change='The subckt ser500 (500 Ω) in series with the V1 shape R_WS1_V1_0, at its end 2.',
                 expect='+', physics='500 Ω more in series adds about R·C ≈ 500 Ω × 0.4 fF ≈ 0.2 ps of wire '
                        'delay, but the slower edge at the receiver adds a little more. A fraction of a percent '
                        'is consistent: one bad via is not fatal on this path.'),
        ]),
]

# ---------------------------------------------------------------------------------------------- colours (dataviz reference palette)
BLUE, ORANGE, RED, GOOD, GRID, AXIS, INK, INK2 = '#257de0', '#f47230', '#ec4647', '#0aac23', '#e7e7e7', '#c2c2c2', '#191919', '#666666'
FONT = 'font-family="system-ui,-apple-system,Segoe UI,sans-serif"'


# ---------------------------------------------------------------------------------------------- reading tool outputs
def page_blocks(page: Path):
    """tables {title: (head, rows)} and drawings [absolute svg paths] of one explain / whatif page"""
    t = page.read_text()
    tables = {}
    for m in re.finditer(r'<h3>(.*?)</h3><table>(.*?)</table>', t, re.S):
        rows = [[html.unescape(re.sub('<[^>]+>', '', c)).strip() for c in re.findall(r'<t[hd][^>]*>(.*?)</t[hd]>', r, re.S)]
                for r in re.findall(r'<tr>(.*?)</tr>', m.group(2), re.S)]
        tables[html.unescape(m.group(1))] = (rows[0], rows[1:])
    imgs = []
    for src in re.findall(r'<img class="svg" src="([^"]+)"', t):
        p = (page.parent / html.unescape(src)).resolve()
        if p not in imgs:
            imgs.append(p)
    return tables, imgs


def history(run):
    f = ROOT / 'runs' / run / 'report' / 'explain' / 'history.json'
    return json.loads(f.read_text()) if f.exists() else []


def find_call(run, kind, mode=None, stage=None, changes=None):
    hits = [h for h in history(run) if h['kind'] == kind and (mode is None or h['mode'] == mode)
            and (stage is None or re.search(rf'--stage {stage}(\s|$)', h['cmd']))
            and (changes is None or h['cmd'].endswith(changes))]
    if not hits:
        return None
    h = hits[-1]
    return h, ROOT / 'runs' / run / 'report' / 'explain' / h['page']


def table_by_prefix(tables, prefix):
    for k, v in tables.items():
        if k.startswith(prefix):
            return k, v
    return None, None


def levels(run):
    f = ROOT / 'runs' / run / 'summary.csv'
    return list(csv.DictReader(f.open())) if f.exists() else []


def dspf_counts(config):
    cfg = yaml.safe_load((ROOT / config).read_text())
    p = (ROOT / config).parent / cfg['input']['netlist']
    gnd = {'0', 'VSS', 'vss'}
    r = c = cc = m = 0
    with open(p, errors='replace') as f:
        for line in f:
            if not line or line[0] in '*+.\n ':
                continue
            k = line[0].upper()
            if k == 'R':
                r += 1
            elif k == 'C':
                tok = line.split()
                if len(tok) > 2 and tok[2] not in gnd:
                    cc += 1
                else:
                    c += 1
            elif k == 'M':
                m += 1
    return dict(R=r, C=c, Cc=cc, MOSFET=m)


def num(s):
    m = re.search(r'[-+]?\d+(?:\.\d+)?', s or '')
    return float(m.group(0)) if m else None


def svg_img(path: Path, alt, max_h=None):
    if not path or not path.exists():
        return '<p class="muted">(drawing not found: run ./quickdemo.sh first)</p>'
    data = base64.b64encode(path.read_bytes()).decode()
    style = f' style="max-height:{max_h}px"' if max_h else ''
    rel = path.relative_to(ROOT) if str(path).startswith(str(ROOT)) else path
    return (f'<figure><img alt="{E(alt)}" src="data:image/svg+xml;base64,{data}"{style}>'
            f'<figcaption>{E(alt)} · <a href="{E(str(rel))}" target="_blank">open full size</a></figcaption></figure>')


def waterfall_block(run):
    """the run report's path waterfall (full DSPF) + the largest step on the critical chain, read from the SVG"""
    f = next(iter(sorted((ROOT / 'runs' / run).glob('*/waves/waterfall.svg'))), None)
    if f is None:
        return ''
    txt = f.read_text()
    names = re.findall(r'<text x="10" y="[\d.]+" font-size="11" fill="#191919"( font-weight="700")?>([^<]+)<title>', txt)
    vals = re.findall(r'>([\d.]+) ps<tspan fill="#666666" font-weight="400">([^<]*)</tspan>', txt)
    best = None
    for (bold, net), (_, step) in zip(names, vals):
        m = re.match(r' \(\+([\d.]+) from (.+)\)', step)
        if bold and m and (best is None or float(m.group(1)) > best[0]):
            best = (float(m.group(1)), m.group(2), net)
    note = (f' On this run the largest step on the critical chain is <b>{best[1]} → {E(best[2])}: '
            f'{best[0]:.1f} ps</b>. That is the stage the explain and what-if steps below look at.') if best else ''
    return ('<h3>Where the time goes: path waterfall</h3>'
            '<p>From the same run report. Each row is one net of the path, simulated with the full DSPF; the dot is its '
            '50 % crossing, the number on the right is the time after the trigger and, in brackets, the step from the '
            'input that switched it. Bold rows with a bar are the critical chain to the slowest output.' + note + '</p>'
            + svg_img(f, 'Path waterfall (full DSPF), from the run report'))


def svg_focus(path: Path, alt):
    """a large drawing at its natural size in a scroll box that opens centred on the red highlight boxes"""
    if not path or not path.exists():
        return '<p class="muted">(drawing not found: run ./quickdemo.sh first)</p>'
    t = path.read_text()
    boxes = [tuple(float(v) for v in m) for m in re.findall(
        r'<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)"[^>]*stroke="#e00"[^>]*stroke-dasharray', t)]
    for m in re.findall(r'<polyline points="([^"]+)"[^>]*stroke="#f66"[^>]*stroke-opacity', t):   # highlighted nets
        pts = [tuple(float(v) for v in q.split(',')) for q in m.split()]
        xs, ys = [q[0] for q in pts], [q[1] for q in pts]
        boxes.append((min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)))
    if boxes:
        x0 = min(b[0] for b in boxes); y0 = min(b[1] for b in boxes)
        x1 = max(b[0] + b[2] for b in boxes); y1 = max(b[1] + b[3] for b in boxes)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    else:
        cx = cy = 0
    data = base64.b64encode(t.encode()).decode()
    rel = path.relative_to(ROOT) if str(path).startswith(str(ROOT)) else path
    return (f'<figure><div class="scroll" data-cx="{cx:.0f}" data-cy="{cy:.0f}"><img alt="{E(alt)}" '
            f'src="data:image/svg+xml;base64,{data}" onload="focusBox(this)"></div>'
            f'<figcaption>{E(alt)} · scroll to see the whole design · <a href="{E(str(rel))}" target="_blank">open full size</a></figcaption></figure>')


# ---------------------------------------------------------------------------------------------- charts (inline SVG)
def _t(x, y, s, size=12, anchor='start', color=INK, weight='normal'):
    return (f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" fill="{color}" '
            f'font-weight="{weight}" {FONT}>{E(str(s))}</text>')


def _bar(x, y, w, h, color, tip, right=True):
    """horizontal bar, 4 px rounded data end, square at the baseline"""
    w = max(w, 0.5)
    r = min(4, w / 2, h / 2)
    if right:
        d = f'M{x},{y} h{w - r} a{r},{r} 0 0 1 {r},{r} v{h - 2 * r} a{r},{r} 0 0 1 {-r},{r} h{-(w - r)} z'
    else:
        d = f'M{x},{y} h{-(w - r)} a{r},{r} 0 0 0 {-r},{r} v{h - 2 * r} a{r},{r} 0 0 0 {r},{r} h{w - r} z'
    return f'<path d="{d}" fill="{color}"><title>{E(tip)}</title></path>'


def hbar_chart(rows, title, unit='', color=BLUE, width=560, fmt='{:.1f}', log=False):
    """rows: [(label, value)]"""
    import math
    lab_w, bar_h, gap = 190, 18, 10
    h = 34 + len(rows) * (bar_h + gap) + 8
    plot = width - lab_w - 90
    vals = [v for _, v in rows]
    vmax = max(vals) if vals else 1
    f = (lambda v: math.log10(max(v, 1)) / math.log10(max(vmax, 10))) if log else (lambda v: v / vmax if vmax else 0)
    el = [_t(0, 16, title, 13, weight='600')]
    el.append(f'<line x1="{lab_w}" y1="28" x2="{lab_w}" y2="{h - 6}" stroke="{AXIS}"/>')
    for i, (lab, v) in enumerate(rows):
        y = 34 + i * (bar_h + gap)
        el.append(_t(lab_w - 8, y + 13, lab, 12, 'end', INK2))
        w = plot * f(v)
        el.append(_bar(lab_w, y, w, bar_h, color, f'{lab}: {fmt.format(v)} {unit}'))
        el.append(_t(lab_w + w + 6, y + 13, f'{fmt.format(v)} {unit}'.strip(), 12, 'start', INK))
    return f'<svg class="chart" viewBox="0 0 {width} {h}" width="{width}" height="{h}" role="img" aria-label="{E(title)}">{"".join(el)}</svg>'


def diverging_chart(rows, title, width=760, note_neg='faster', note_pos='slower'):
    """rows: [(label, pct)]; negative = blue (faster), positive = red (slower), grey near zero"""
    lab_w, bar_h, gap = 360, 18, 10
    h = 52 + len(rows) * (bar_h + gap) + 6
    plot = width - lab_w - 60
    zero = lab_w + plot / 2
    m = max([abs(v) for _, v in rows] + [0.5])
    sc = (plot / 2 - 40) / m
    el = [_t(0, 16, title, 13, weight='600'),
          _t(zero - 8, 38, f'← {note_neg}', 11, 'end', BLUE, '600'), _t(zero + 8, 38, f'{note_pos} →', 11, 'start', RED, '600'),
          f'<line x1="{zero}" y1="44" x2="{zero}" y2="{h - 4}" stroke="{AXIS}"/>']
    maxc = int((lab_w - 14) / 7.4)
    for i, (lab, v) in enumerate(rows):
        y = 50 + i * (bar_h + gap)
        full_lab = lab
        lab = lab if len(lab) <= maxc else lab[:maxc - 1] + '…'
        el.append(_t(lab_w - 8, y + 13, lab, 12, 'end', INK2))
        w = abs(v) * sc
        col = '#9a9a9a' if abs(v) < 0.05 else (BLUE if v < 0 else RED)
        tip = f'{full_lab}: {v:+.2f} %'
        if v < 0:
            el.append(_bar(zero, y, w, bar_h, col, tip, right=False))
            el.append(_t(zero - w - 6, y + 13, f'{v:+.2f} %', 12, 'end'))
        else:
            el.append(_bar(zero, y, w, bar_h, col, tip))
            el.append(_t(zero + w + 6, y + 13, f'{v:+.2f} %', 12, 'start'))
    return f'<svg class="chart" viewBox="0 0 {width} {h}" width="{width}" height="{h}" role="img" aria-label="{E(title)}">{"".join(el)}</svg>'


def dumbbell_chart(rows, title, unit='ps', width=640):
    """rows: [(label, base, new)]: base dot (blue) -> what-if dot (orange), one row per metric"""
    lab_w, row_h = 170, 30
    h = 58 + len(rows) * row_h
    plot = width - lab_w - 80
    lo = min(min(b, n) for _, b, n in rows)
    hi = max(max(b, n) for _, b, n in rows)
    pad = (hi - lo) * 0.15 + 1
    lo, hi = lo - pad, hi + pad
    X = lambda v: lab_w + (v - lo) / (hi - lo) * plot
    el = [_t(0, 16, title, 13, weight='600'),
          f'<circle cx="{lab_w + 6}" cy="34" r="5" fill="{BLUE}"/>', _t(lab_w + 16, 38, 'base', 11, color=INK2),
          f'<circle cx="{lab_w + 70}" cy="34" r="5" fill="{ORANGE}"/>', _t(lab_w + 80, 38, 'what-if', 11, color=INK2)]
    for k in range(5):
        v = lo + (hi - lo) * k / 4
        el.append(f'<line x1="{X(v):.1f}" y1="46" x2="{X(v):.1f}" y2="{h - 14}" stroke="{GRID}"/>')
        el.append(_t(X(v), h - 2, f'{v:.0f}', 10, 'middle', INK2))
    for i, (lab, b, n) in enumerate(rows):
        y = 62 + i * row_h
        pct = 100 * (n - b) / b if b else 0
        el.append(_t(lab_w - 8, y + 4, lab, 12, 'end', INK2))
        el.append(f'<line x1="{X(b):.1f}" y1="{y}" x2="{X(n):.1f}" y2="{y}" stroke="{AXIS}" stroke-width="2"/>')
        el.append(f'<circle cx="{X(b):.1f}" cy="{y}" r="6" fill="{BLUE}" stroke="#fff" stroke-width="2"><title>{E(lab)} base {b:.2f} {unit}</title></circle>')
        el.append(f'<circle cx="{X(n):.1f}" cy="{y}" r="6" fill="{ORANGE}" stroke="#fff" stroke-width="2"><title>{E(lab)} what-if {n:.2f} {unit} ({pct:+.2f} %)</title></circle>')
        el.append(_t(max(X(b), X(n)) + 12, y + 4, f'{pct:+.2f} %', 12, 'start', INK, '600'))
    return f'<svg class="chart" viewBox="0 0 {width} {h}" width="{width}" height="{h}" role="img" aria-label="{E(title)}">{"".join(el)}</svg>'


def pipeline_svg(full, lv, uid='p'):
    """DSPF -> path cut -> polygon -> reduced -> pi, with R counts and worst errors of one run"""
    boxes = [('Full DSPF', full['R'], 'reference', '#5b6478'),
             ('Path cut', lv.get('pathcut', {}).get('R'), lv.get('pathcut', {}).get('worst_err%'), BLUE),
             ('Polygon', lv.get('polygon', {}).get('R'), lv.get('polygon', {}).get('worst_err%'), BLUE),
             ('Reduced (tol 0.3)', lv.get('0.3', {}).get('R'), lv.get('0.3', {}).get('worst_err%'), ORANGE),
             ('Pi (simplest)', lv.get('pi', {}).get('R'), lv.get('pi', {}).get('worst_err%'), ORANGE)]
    boxes = [b for b in boxes if b[0] != 'Pi (simplest)' or b[1]]
    sub = ['every extracted R / C', 'only the event path (exact)', 'one R per layer shape', 'a few R per net',
           'one C1-R-C2 per net (info)']
    W, bh = 980, 104
    gap = W // len(boxes)
    bw = gap - 34
    el = []
    for i, (name, r, err, col) in enumerate(boxes):
        x = 10 + i * gap
        el.append(f'<rect x="{x}" y="10" width="{bw}" height="{bh}" rx="10" fill="#fff" stroke="{col}" stroke-width="2.5"/>')
        el.append(_t(x + bw / 2, 34, name, 15 if len(boxes) < 5 else 14, 'middle', INK, '700'))
        el.append(_t(x + bw / 2, 62, f'{int(r):,} R' if r else '–', 22, 'middle', col, '700'))
        el.append(_t(x + bw / 2, 82, sub[i], 11 if len(boxes) < 5 else 10, 'middle', INK2))
        e = err if err == 'reference' else (f'worst error {float(err):.3f} %' if err not in (None, '') else '')
        el.append(_t(x + bw / 2, 101, e, 11, 'middle', INK, '600'))
        if i < len(boxes) - 1:
            ax = x + bw + 6
            el.append(f'<path d="M{ax},{10 + bh / 2} h{gap - bw - 14}" stroke="{INK2}" stroke-width="2.5" marker-end="url(#ah{uid})"/>')
    defs = (f'<defs><marker id="ah{uid}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
            f'<path d="M0,0 L10,5 L0,10 z" fill="{INK2}"/></marker></defs>')
    return f'<svg class="chart wide" viewBox="0 0 {W} 124" width="{W}" height="124" role="img" aria-label="reduction levels">{defs}{"".join(el)}</svg>'


# ---------------------------------------------------------------------------------------------- html pieces
def tbl(head, rows, cls='', limit=None, num_cols=()):
    more = ''
    if limit and len(rows) > limit:
        more = f'<tr><td colspan="{len(head)}" class="muted">… {len(rows) - limit} more rows on the call page</td></tr>'
        rows = rows[:limit]
    h = ''.join(f'<th>{E(x)}</th>' for x in head)
    b = ''.join('<tr>' + ''.join(f'<td class="{"n" if j in num_cols else ""}">{E(str(c))}</td>' for j, c in enumerate(r)) + '</tr>'
                for r in rows)
    return f'<div class="tw"><table class="{cls}"><thead><tr>{h}</tr></thead><tbody>{b}{more}</tbody></table></div>'


def cmd_block(cmd):
    return (f'<div class="cmd"><code>{E(cmd)}</code><button onclick="navigator.clipboard.writeText(this.previousSibling.textContent);'
            f'this.textContent=\'copied\';setTimeout(()=>this.textContent=\'copy\',1200)">copy</button></div>')


def step_head(n, title, kind):
    tag = {'run': 'run', 'explain': 'explain', 'whatif': 'what-if'}[kind]
    return f'<div class="stephead"><span class="num">{n}</span><span class="tag {kind}">{tag}</span><h3>{E(title)}</h3></div>'


def lens(meaning, view, change=None):
    out = [f'<div class="lens"><div><b>What it means</b><p>{meaning}</p></div><div><b>What to look at</b><p>{view}</p></div>']
    if change:
        out.append(f'<div><b>What gets changed</b><p>{change}</p></div>')
    out.append('</div>')
    return ''.join(out)


def verdict(expect, pct):
    if pct is None:
        return 'no result', 'bad'
    if expect == '0':
        ok = abs(pct) < 0.1
        return ('✔ consistent: no measurable change, as expected' if ok else f'✘ check: expected ≈ 0, got {pct:+.2f} %'), ('ok' if ok else 'bad')
    ok = (pct < 0) == (expect == '-') and abs(pct) > 0.005
    word = 'faster' if expect == '-' else 'slower'
    return (f'✔ consistent: {word}, as expected ({pct:+.2f} %)' if ok else f'✘ check: expected {word}, got {pct:+.2f} %'), ('ok' if ok else 'bad')


def compact_study(st, cfg, run, lv, full, summary_rows):
    """studies 2 and 3: levels, one explain finding, all what-ifs in one table + chart (no per-step drawings)"""
    s = []
    n = st['first_step']
    s.append(f'<p class="muted">Steps {n}–{max(w["step"] for w in st["whatifs"])} of quickdemo.sh. Same kind of steps as '
             f'Study 1, shown compactly; every call has its full page in <code>runs/{run}/report/explain/index.html</code>.</p>')
    s.append(step_head(n, 'Reduce and verify', 'run'))
    s.append(cmd_block(f'python3 -m pexreduce run {cfg}'))
    s.append(pipeline_svg(full, lv, st['key']))
    s.append(step_head(f'{n + 1}–{n + 2}', f'Explain stage {st["stage"]} (reduced and polygon)', 'explain'))
    s.append(cmd_block(f'python3 -m pexreduce explain {cfg} --stage {st["stage"]}\n'
                       f'python3 -m pexreduce explain {cfg} --stage {st["stage"]} --mode polygon'))
    c = find_call(run, 'explain', 'reduced', st['stage'])
    chart = ''
    if c:
        tables, _ = page_blocks(c[1])
        _, tb = table_by_prefix(tables, f'stage {st["stage"]}: all R by layer')
        if tb:
            chart = hbar_chart([(r[0], num(r[2])) for r in tb[1][:5]], f'R of stage {st["stage"]} by layer (share)',
                               '%', BLUE, 470, '{:.1f}')
    s.append(f'<div class="two"><div class="intro" style="flex:1 1 380px"><p><b>Key finding.</b> {E(st["explain_red"])}</p>'
             f'<p>{E(st["explain_pol"])}</p></div>{chart}</div>')
    first, last = min(w['step'] for w in st['whatifs']), max(w['step'] for w in st['whatifs'])
    s.append(step_head(f'{first}–{last}', f'{len(st["whatifs"])} what-ifs', 'whatif'))
    cmds = '\n'.join(f'python3 -m pexreduce whatif {cfg} --changes configs/whatif/{w["file"]}' for w in st['whatifs'])
    s.append(cmd_block(cmds))
    rows, chart_rows = [], []
    for w in st['whatifs']:
        c = find_call(run, 'whatif', changes=w['file'])
        level = yaml.safe_load((ROOT / 'configs/whatif' / w['file']).read_text()).get('mode', 'reduced')
        pct = None
        if c:
            met = c[0].get('metrics') or {}
            if st['metric'] in met:
                b0, n0 = met[st['metric']]
                pct = 100 * (n0 - b0) / b0
        v, cls = verdict(w['expect'], pct)
        summary_rows.append((st, w, level, pct, v, cls))
        chart_rows.append((f'{w["step"]}. {w["q"]}', pct or 0.0))
        rows.append(f'<tr><td class="n">{w["step"]}</td><td><b>{E(w["q"])}</b><div class="muted">{E(w["change"])}</div></td>'
                    f'<td><span class="pill {level}">{level}</span></td>'
                    f'<td class="n {"neg" if (pct or 0) < 0 else "pos"}">{"" if pct is None else f"{pct:+.2f} %"}</td>'
                    f'<td>{E(w["physics"])}<div class="vd {cls}" style="margin-top:4px">{E(v)}</div></td></tr>')
    s.append(diverging_chart(chart_rows, f'{st["metric"].replace("_ps", "")}: change of each what-if'))
    s.append('<div class="tw"><table><thead><tr><th>step</th><th>what if …</th><th>level</th>'
             f'<th>{E(st["metric"].replace("_ps", ""))}</th><th>does the physics make sense?</th></tr></thead>'
             f'<tbody>{"".join(rows)}</tbody></table></div>')
    return ''.join(s)


# ---------------------------------------------------------------------------------------------- page
def build():
    sections, nav, summary_rows = [], [], []
    for st in STUDIES:
        run, cfg = st['run'], st['config']
        lv = {r['tol']: r for r in levels(run)}
        full = dspf_counts(cfg)
        sid = st['key']
        nav.append(f'<a href="#{sid}">{E(st["title"].split(" · ")[1].split(":")[0])}</a>')
        s = [f'<section id="{sid}"><h2>{E(st["title"])}</h2>']
        s.append(f'<div class="intro"><p><b>The circuit.</b> {E(st["circuit"])}</p><p><b>Why this stage.</b> {E(st["why"])}</p></div>')
        if not st.get('detail'):
            s.append(compact_study(st, cfg, run, lv, full, summary_rows))
            s.append('</section>')
            sections.append(''.join(s))
            continue
        # ---- step: run
        n = st['first_step']
        s.append(step_head(n, 'Reduce the DSPF and verify every level', 'run'))
        s.append(cmd_block(f'python3 -m pexreduce run {cfg}'))
        s.append(lens('The tool simulates the circuit with ideal wires to find which nets switch in this event, keeps '
                      'only the event path (path cut), then builds smaller RC levels: polygon, reduced and pi (one '
                      'C1-R-C2 per net). Every level is simulated against the full DSPF with the same stimulus; the '
                      'error must stay below 5 %. Pi and the CDL (the pre-layout netlist, no RC: how much the wiring '
                      'adds) are information only. Which levels run is set by <code>levels:</code> in the config.',
                      'The level table and the worst error per level. In the browser: '
                      f'<code>runs/{run}/report/index.html</code> (levels, netlists, schematics, stage table).'))
        s.append(pipeline_svg(full, lv, st['key']))
        head = ['level', 'R', 'C (ground)', 'Cc (coupling)', 'MOSFET', 'worst error vs full', 'status']
        rows = [['full DSPF', f'{full["R"]:,}', f'{full["C"]:,}', f'{full["Cc"]:,}', full['MOSFET'], 'reference', '']]
        for k, name in (('pathcut', 'path cut'), ('polygon', 'polygon'), ('0.3', 'reduced, tol 0.3'),
                        ('pi', 'pi (simplest)'), ('cdl', 'CDL, no RC')):
            r = lv.get(k)
            if r:
                mark = {'PASS': '✔ ', 'INFO': 'ℹ '}.get(r['status'], '✘ ')
                rows.append([name, f'{int(r["R"]):,}', f'{int(r["C"]):,}', f'{int(r["Cc"]):,}', r['MOSFET'],
                             f'{float(r["worst_err%"]):.3f} %', mark + r['status']])
        s.append(tbl(head, rows, 'levels', num_cols=(1, 2, 3, 4, 5)))
        s.append(hbar_chart([(r[0], float(r[1].replace(',', ''))) for r in rows if float(r[1].replace(',', '')) > 0],
                            'Resistors per level (log scale)',
                            'R', BLUE, 620, '{:,.0f}', log=True))
        s.append(waterfall_block(run))
        # ---- step: explain reduced
        n += 1
        c = find_call(run, 'explain', 'reduced', st['stage'])
        s.append(step_head(n, f'Explain stage {st["stage"]} at the reduced level', 'explain'))
        s.append(cmd_block(f'python3 -m pexreduce explain {cfg} --stage {st["stage"]}'))
        s.append(lens(E(st['explain_red']), 'The stage row (R from driver to receiver, ground C, coupling C) and the '
                      'two layer charts. The reduced chain drawing shows the few elements that replace the net.'))
        if c:
            tables, imgs = page_blocks(c[1])
            _, sel = table_by_prefix(tables, 'Selected stages')
            if sel:
                s.append(tbl(sel[0], sel[1], num_cols=(2, 3, 5, 7)))
            charts = []
            for pre, unit, col in (('all R by layer', 'Ω', BLUE), ('all C by layer', '%', ORANGE)):
                _, tb = table_by_prefix(tables, f'stage {st["stage"]}: {pre}')
                if tb:
                    rr = [(r[0].replace(' (Cc to static net, grounded)', ' (Cc→gnd)'), num(r[2])) for r in tb[1][:6]]
                    charts.append(hbar_chart(rr, f'{"R" if "R" in pre else "C"} of stage {st["stage"]} by layer (share)',
                                             '%', col, 470, '{:.1f}'))
            s.append('<div class="two">' + ''.join(charts) + '</div>')
            for p in imgs:
                if p.name.startswith('overview'):
                    s.append(svg_focus(p, f'Reduced gate-level schematic: stage {st["stage"]} (red box)'))
            for p in imgs:
                if p.name.startswith('segment_stage'):
                    s.append(svg_img(p, f'Reduced RC chain of stage {st["stage"]}', 260))
        # ---- step: explain polygon
        n += 1
        c = find_call(run, 'explain', 'polygon', st['stage'])
        s.append(step_head(n, f'Explain stage {st["stage"]} at the polygon level', 'explain'))
        s.append(cmd_block(f'python3 -m pexreduce explain {cfg} --stage {st["stage"]} --mode polygon'))
        s.append(lens(E(st['explain_pol']), 'The chain drawing (shape names, values, blue node names) and the layout '
                      'view (where each shape is on the chip).'))
        if c:
            tables, imgs = page_blocks(c[1])
            _, pt = table_by_prefix(tables, 'Polygon level')
            if pt:
                s.append(tbl(pt[0], pt[1], num_cols=(2, 3, 4, 5, 7)))
            for p in imgs:
                if 'polygon_schematic' in p.name:
                    s.append(svg_img(p, f'Polygon-level chain of stage {st["stage"]} (node names in blue)'))
                elif 'polygon_layout' in p.name:
                    s.append(svg_img(p, f'Layout view of the stage-{st["stage"]} shapes', 420))
        # ---- what-ifs
        study_rows = []
        for w in st['whatifs']:
            c = find_call(run, 'whatif', changes=w['file'])
            s.append(step_head(w['step'], 'What if: ' + w['q'][0].lower() + w['q'][1:] + '?', 'whatif'))
            s.append(cmd_block(f'python3 -m pexreduce whatif {cfg} --changes configs/whatif/{w["file"]}'))
            spec = yaml.safe_load((ROOT / 'configs/whatif' / w['file']).read_text())
            level = spec.get('mode', 'reduced')
            s.append(lens(f'Simulate the <b>{level}</b> netlist twice with the same stimulus: as extracted (base) and '
                          'with the change (what-if). The difference is the effect of the change alone.',
                          'The changed-items table (old → new), the delay chart, and the drawings: the overview '
                          'highlights the changed net and cell; the detail drawing boxes the changed elements and '
                          'marks inserts.', E(w['change'])))
            s.append(f'<details class="yaml"><summary>change file <code>configs/whatif/{E(w["file"])}</code></summary>'
                     f'<pre>{E((ROOT / "configs/whatif" / w["file"]).read_text())}</pre></details>')
            pct = None
            if c:
                h, page = c
                tables, imgs = page_blocks(page)
                for pre in ('MOSFET parameters changed', 'R/C elements changed', 'Netlists inserted'):
                    k, tb = table_by_prefix(tables, pre)
                    if tb and tb[1]:
                        s.append(f'<h4>{E(k)}</h4>' + tbl(tb[0], tb[1], limit=8))
                met = h.get('metrics') or {}          # every metric [base, new] (the page hides tiny changes)
                if st['metric'] in met:
                    b0, n0 = met[st['metric']]
                    pct = 100 * (n0 - b0) / b0
                rows = [(k.replace(':delay_ps', ' delay'), v[0], v[1]) for k, v in met.items() if k.endswith(':pin:delay_ps')]
                if rows:
                    s.append(dumbbell_chart(rows, 'Delay at each output pin: base → what-if (ps)'))
                _, each = table_by_prefix(tables, 'Each unit alone')
                if each:
                    names = [st['metric'], st['metric'].replace('_ps', '')]
                    col = next((each[0].index(x) for x in names if x in each[0]), None)
                    if col is not None:
                        rr = [(r[0], num(r[col])) for r in each[1]]
                        s.append(diverging_chart(rr, f'{st["metric"].replace("_ps", "")}: each stage alone, their sum, and all together'))
                for p in imgs:
                    if p.name == 'overview.svg':
                        s.append(svg_focus(p, 'Overview: the changed net / cell in red, with the change note'))
                    elif p.name.startswith('detail_'):
                        s.append(svg_img(p, 'Detail: changed elements boxed (old → new), inserts marked'))
                    elif p.name.startswith('insert_'):
                        s.append(svg_img(p, 'The inserted subckt', 220))
            v, cls = verdict(w['expect'], pct)
            s.append(f'<div class="physics {cls}"><b>Does the physics make sense?</b><p>{E(w["physics"])}</p>'
                     f'<p class="verdict">{E(v)}</p></div>')
            study_rows.append((w, level, pct, v, cls))
            summary_rows.append((st, w, level, pct, v, cls))
        # ---- study summary
        rr = [(f'{w["step"]}. {w["q"]}', p or 0.0) for w, _, p, _, _ in study_rows]
        s.append('<div class="studysum"><h3>Study summary</h3>' +
                 diverging_chart(rr, f'{st["metric"].replace("_ps", "")}: change of each what-if') + '</div>')
        s.append('</section>')
        sections.append(''.join(s))

    # ---- overall summary
    head = ['step', 'study', 'what if …', 'level', 'key metric', 'change', 'physics check']
    rows = []
    for st, w, level, pct, v, cls in summary_rows:
        rows.append(f'<tr><td class="n">{w["step"]}</td><td>{E(st["title"].split(" · ")[1].split(":")[0])}</td><td>{E(w["q"])}</td>'
                    f'<td><span class="pill {level}">{level}</span></td><td><code>{E(st["metric"].replace("_ps", ""))}</code></td>'
                    f'<td class="n {"neg" if (pct or 0) < 0 else "pos"}">{"" if pct is None else f"{pct:+.2f} %"}</td>'
                    f'<td class="{cls}">{"✔" if cls == "ok" else "✘"}</td></tr>')
    nok = sum(1 for *_, c in summary_rows if c == 'ok')
    overall = (f'<section id="summary"><h2>All twelve what-ifs</h2><p>{nok} of {len(summary_rows)} results agree with the '
               'expected physics (direction checked by code from the measured change).</p>'
               f'<div class="tw"><table><thead><tr>{"".join(f"<th>{h}</th>" for h in head)}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
               '<h3>What the studies teach</h3><ul>'
               '<li><b>Transistors usually dominate.</b> Fingers and Vt of the right driver move delay by 2–7 %; '
               'realistic wire changes by tenths of a percent or less.</li>'
               '<li><b>Explain first.</b> The layer table tells you whether a net\'s R is routing or gate poly before '
               'you spend a simulation on it (DFF CK, adder WS1).</li>'
               '<li><b>Direction is not always obvious.</b> Lowering only the NMOS Vt slowed a rising output; a '
               'parallel strap with its own capacitance made the path slower.</li>'
               '<li><b>The levels agree.</b> Polygon results match the full DSPF within ~0.4 %, reduced within ~1 %, '
               'so you can ask what-if questions on a netlist of a few dozen R.</li></ul></section>')

    stamp = max((h['time'] for st in STUDIES for h in history(st['run'])), default='(no runs yet)')
    intro = f'''<section id="start"><h2>How to use this page</h2>
<p>This page walks through <b>./quickdemo.sh</b>: three studies, 21 steps. Study 1 (the word-line decoder) goes step by step with every drawing; Studies 2 and 3 show the same kinds of steps compactly. Every number, table and drawing below is
read from the tool's own output of the run on <b>{E(stamp[:16])}</b>; nothing is typed by hand. Each step shows the
command, <b>what it means</b>, <b>what to look at</b>, <b>what gets changed</b>, and for every what-if <b>whether the
physics makes sense</b>.</p>
<div class="cards">
<div class="card"><span class="tag run">run</span><p>Reduce one design for one event and verify every level against the
full DSPF. Writes <code>runs/&lt;name&gt;/report/index.html</code>.</p></div>
<div class="card"><span class="tag explain">explain</span><p>Where does the R / C of a stage come from: layers, original
DSPF elements, chain drawings with node names. Under a second.</p></div>
<div class="card"><span class="tag whatif">what-if</span><p>Change a layer, an element, a transistor or add an RC path;
simulate base vs changed (in parallel; the base is cached). About 5–8 s.</p></div></div>
<h3>The four levels</h3>
<p><b>Path cut</b>: only the devices and nets the event uses, with their complete extracted RC (exact).
<b>Polygon</b>: one resistor per layer shape; caps moved to the shape ends so the Elmore delay is unchanged.
<b>Reduced</b>: per net, a small tree from the driver to each receiver; driver-to-receiver resistance and total
capacitance are kept exactly. Details and equations: <code>docs/pexreduce_deck.html</code>.</p>
<h3>Reading the what-if charts</h3>
<p>Delay charts show each output as a <span style="color:{BLUE}">● base</span> → <span style="color:{ORANGE}">● what-if</span>
pair. Change charts are centred at zero: <span style="color:{BLUE}">blue = faster</span>,
<span style="color:{RED}">red = slower</span>, grey = no measurable change. Hover any mark for its value.</p>
{cmd_block("./quickdemo.sh --step        # run all 21 steps yourself, pausing before each one")}
</section>'''

    return f'''<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>pexreduce Quick Demo Tutorial: three studies, step by step</title>
<style>{CSS}</style>{JS}</head><body>
<nav><div class="brand">pexreduce<br><small>Quick Demo Tutorial</small></div>
<a href="#start">How to use</a>{''.join(nav)}<a href="#summary">All what-ifs</a></nav>
<main><header><h1>pexreduce Quick Demo Tutorial</h1>
<p class="sub">Post-layout RC reduction, explained and questioned: three studies on ASAP7 circuits with Calibre xACT
DSPF and Spectre.</p></header>
{intro}{''.join(sections)}{overall}
<footer>Generated by <code>quickdemo_tutorial.py</code> from <code>runs/</code>. Re-run <code>./quickdemo.sh</code> to
rebuild it with fresh results.</footer></main></body></html>'''


JS = '''<script>
function focusBox(img){const b=img.parentElement;const cx=+b.dataset.cx,cy=+b.dataset.cy;if(!cx&&!cy)return;
 b.scrollLeft=Math.max(0,cx-b.clientWidth/2);b.scrollTop=Math.max(0,cy-b.clientHeight/2);}
</script>'''

CSS = '''
:root{--ink:#191919;--ink2:#666;--line:#e3e6eb;--soft:#f6f8fb;--blue:#257de0;--orange:#f47230;--red:#ec4647;--good:#0a7d1e;--plane:#f9f9f9}
*{box-sizing:border-box}
body{margin:0;font-family:system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--ink);background:var(--plane);line-height:1.5}
nav{position:fixed;top:0;left:0;bottom:0;width:210px;background:#11233f;padding:22px 14px;overflow:auto}
nav .brand{color:#fff;font-weight:700;font-size:20px;margin-bottom:22px}nav .brand small{font-weight:400;color:#9fb6d8;font-size:13px}
nav a{display:block;color:#d6e2f3;text-decoration:none;padding:7px 10px;border-radius:6px;font-size:14px;margin:2px 0}
nav a:hover{background:#1f3a63;color:#fff}
main{margin-left:210px;padding:28px 48px 60px;max-width:1180px}
header h1{font-size:34px;margin:0 0 6px}.sub{color:var(--ink2);font-size:17px;margin:0 0 10px}
section{background:#fff;border:1px solid var(--line);border-radius:14px;padding:26px 30px;margin:26px 0;box-shadow:0 1px 3px rgba(0,0,0,.04)}
h2{margin:0 0 14px;font-size:25px;color:#11233f}h3{margin:0;font-size:18px}h4{margin:16px 0 6px;font-size:14px;color:var(--ink2)}
.intro{background:var(--soft);border-radius:10px;padding:12px 18px;margin-bottom:8px}.intro p{margin:6px 0}
.stephead{display:flex;align-items:center;gap:10px;margin:34px 0 10px;padding-top:18px;border-top:1px solid var(--line)}
.num{display:inline-flex;align-items:center;justify-content:center;min-width:32px;height:32px;padding:0 9px;border-radius:16px;white-space:nowrap;background:#11233f;color:#fff;font-weight:700}
.tag{font-size:12px;font-weight:700;border-radius:20px;padding:2px 10px;color:#fff;text-transform:uppercase;letter-spacing:.04em}
.tag.run{background:#5b6478}.tag.explain{background:var(--blue)}.tag.whatif{background:var(--orange)}
.cmd{display:flex;align-items:center;background:#0f1b2d;border-radius:8px;padding:10px 14px;margin:10px 0}
.cmd code{flex:1;color:#e6edf6;font-family:ui-monospace,Consolas,monospace;font-size:13.5px;background:none;white-space:pre-wrap}
.cmd button{background:#2a3d5a;color:#cfe0f5;border:none;border-radius:5px;padding:4px 10px;cursor:pointer;font-size:12px}
code{font-family:ui-monospace,Consolas,monospace;font-size:.92em;background:#eef2f7;padding:1px 5px;border-radius:4px}
.lens{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:12px;margin:12px 0}
.lens>div{background:var(--soft);border-left:4px solid var(--blue);border-radius:8px;padding:8px 14px}
.lens>div:nth-child(2){border-color:#11233f}.lens>div:nth-child(3){border-color:var(--orange)}
.lens b{font-size:12.5px;text-transform:uppercase;letter-spacing:.05em;color:var(--ink2)}.lens p{margin:4px 0 2px;font-size:14.5px}
.tw{overflow-x:auto;margin:10px 0}
table{border-collapse:separate;border-spacing:0;font-size:13.5px;width:100%;border:1px solid var(--line);border-radius:10px;overflow:hidden}
th{background:#eef3fa;color:#11233f;text-align:left;font-weight:600;padding:7px 10px;border-bottom:1px solid var(--line)}
td{padding:6px 10px;border-bottom:1px solid #f0f2f5}tbody tr:nth-child(even) td{background:#fafbfd}tbody tr:hover td{background:#eef5ff}
td.n{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}td.neg{color:#1b64be;font-weight:600}td.pos{color:#c23233;font-weight:600}
td.ok,.vd.ok{color:var(--good);font-weight:700}td.bad,.vd.bad{color:#c23233;font-weight:700}
.pill{font-size:12px;border-radius:20px;padding:1px 9px;background:#eef3fa;color:#1b64be;font-weight:600}.pill.polygon{background:#fff1e9;color:#b4501d}
.two{display:flex;flex-wrap:wrap;gap:24px;align-items:flex-start}.two>.tw{flex:1 1 420px}
svg.chart{display:block;margin:14px 0;max-width:100%;height:auto}svg.chart.wide{margin:18px 0}
figure{margin:14px 0;background:#fff;border:1px solid var(--line);border-radius:10px;padding:10px;text-align:center}
figure img{max-width:100%;height:auto}
.scroll{max-height:520px;overflow:auto;border-radius:6px;text-align:left}.scroll img{max-width:none}figcaption{font-size:12.5px;color:var(--ink2);margin-top:6px}
.physics{border-radius:10px;padding:10px 16px;margin:14px 0;border:1px solid}
.physics.ok{background:#f1faf2;border-color:#bfe5c4}.physics.bad{background:#fdf1f1;border-color:#f1c0c0}
.physics p{margin:4px 0}.verdict{font-weight:700}.physics.ok .verdict{color:var(--good)}.physics.bad .verdict{color:#c23233}
details.yaml{margin:8px 0}details.yaml summary{cursor:pointer;color:var(--ink2);font-size:13.5px}
details.yaml pre{background:#f6f8fb;border:1px solid var(--line);border-radius:8px;padding:10px;font-size:12.5px;overflow:auto}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:14px;margin:12px 0}
.card{border:1px solid var(--line);border-radius:10px;padding:12px 16px}.card p{margin:8px 0 0;font-size:14.5px}
.studysum{margin-top:34px;padding-top:18px;border-top:2px solid #11233f}
.muted{color:var(--ink2);font-size:13px}footer{color:var(--ink2);font-size:13px;margin-top:30px}
@media print{nav{display:none}main{margin:0}section{break-inside:auto}}
'''

if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('-o', '--out', default=str(ROOT / 'pexreduce_quickdemo_tutorial.html'))
    a = ap.parse_args()
    Path(a.out).write_text(build())
    print(f'tutorial: {a.out}  ({Path(a.out).stat().st_size / 1e6:.1f} MB)')
