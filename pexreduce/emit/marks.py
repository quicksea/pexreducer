# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Marks on the segment chain drawings (reduced and polygon level), placed by code:
node names (for --insert / --insert-series), parallel-insert arcs between two nodes, series-insert split marks.

mark = {'elems': {element name: note},          # changed elements (highlighted by the drawing itself)
        'par':   [(node1, node2, label)],        # parallel insert between two nodes
        'ser':   [(node, label)],                # series insert / node split at a node
        'text':  [line, ...]}                    # change conditions, printed in the header
"""
from __future__ import annotations
import html
from typing import Dict, List, Tuple

RED = '#d00'
FONT = 'font-family="sans-serif"'


def _t(x, y, s, size=10, anchor='start', color=RED, weight='bold') -> str:
    return (f'<text x="{x:.0f}" y="{y:.0f}" font-size="{size}" text-anchor="{anchor}" fill="{color}" '
            f'font-weight="{weight}" {FONT}>{html.escape(str(s))}</text>')


def node_name(x, y, name, dy=-30) -> str:
    """node name just right of the node, above the wire (blue): the name to use in --insert"""
    return _t(x + 4, y + dy, name, 9, 'start', '#0657b5', 'normal')


def elem_box(x1, y1, x2, y2) -> str:
    return (f'<rect x="{x1:.0f}" y="{y1:.0f}" width="{x2 - x1:.0f}" height="{y2 - y1:.0f}" rx="4" fill="#ffe36e" '
            f'fill-opacity="0.55" stroke="{RED}" stroke-width="1.5"/>')


def draw(pos: Dict[str, Tuple[float, float]], mark, rise=58) -> Tuple[List[str], List[str]]:
    """pos: node -> (x, y) on the drawing -> (svg elements, header notes for marks not on the drawing)"""
    el, notes = [], []
    if not mark:
        return el, notes
    ring = lambda x, y: el.append(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="8" fill="none" stroke="{RED}" stroke-width="2"/>')
    for k, (a, b, label) in enumerate(mark.get('par') or []):
        pa, pb = pos.get(a), pos.get(b)
        for p in (pa, pb):
            if p:
                ring(*p)
        if pa and pb and abs(pa[1] - pb[1]) < 1:
            h = rise + 14 * k
            y = pa[1]
            el.append(f'<polyline points="{pa[0]:.0f},{y - 8:.0f} {pa[0]:.0f},{y - h:.0f} {pb[0]:.0f},{y - h:.0f} '
                      f'{pb[0]:.0f},{y - 8:.0f}" fill="none" stroke="{RED}" stroke-width="2" stroke-dasharray="7,4"/>')
            el.append(_t((pa[0] + pb[0]) / 2, y - h - 5, label, 10, 'middle'))
        else:
            for p, tag in ((pa, 'a'), (pb, 'b')):
                if p:
                    el.append(_t(p[0] + 10, p[1] - rise + 8, f'{label.split()[0]}.{tag}', 10))
            if not (pa and pb):
                miss = [n for n, p in ((a, pa), (b, pb)) if not p]
                notes.append(f"{label}: node {', '.join(miss)} is not on this drawing")
            else:
                notes.append(f"{label}: between {a} and {b} (marked {label.split()[0]}.a / .b)")
    for node, label in mark.get('ser') or []:
        p = pos.get(node)
        if not p:
            notes.append(f'{label}: node {node} is not on this drawing')
            continue
        x, y = p
        el.append(f'<rect x="{x - 7:.0f}" y="{y - 14:.0f}" width="14" height="28" fill="#fff" stroke="none"/>')
        el.append(f'<line x1="{x - 5:.0f}" y1="{y - 14:.0f}" x2="{x - 5:.0f}" y2="{y + 14:.0f}" stroke="{RED}" stroke-width="3"/>')
        el.append(f'<line x1="{x + 5:.0f}" y1="{y - 14:.0f}" x2="{x + 5:.0f}" y2="{y + 14:.0f}" stroke="{RED}" stroke-width="3"/>')
        el.append(_t(x, y - rise + 8, label, 10, 'middle'))
    return el, notes


def header(mark, extra_notes, x=20, y=72) -> Tuple[List[str], float]:
    """change conditions + notes as red text lines -> (elements, y after)"""
    el = []
    for line in (mark.get('text') or []) + list(extra_notes or []):
        el.append(_t(x, y, line, 11, 'start', RED, 'normal'))
        y += 15
    return el, y
