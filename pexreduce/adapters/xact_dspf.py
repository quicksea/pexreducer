# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Calibre xACT DSPF reader -> IR.

Handles: *LAYER_MAP, .subckt ports (with '+' continuations), *|NET / *|P / *|I / *|S,
R lines ($lvl=<layer idx>, $llx.. bbox, $a/$w/$l), C lines (Cg_* ground / Cc_* coupling,
$X $Y, '// layer1=.. layer2=..'), and the '* Instance Section' MOSFET lines.
Streaming, line by line (works on 100 MB+ files).
"""
from __future__ import annotations
import re
import sys
from pathlib import Path
from typing import Iterator, List

from ..ir import Cap, Circuit, Device, Net, Node, Res, shared_params, spice_value

_PAREN = re.compile(r'\((.*)\)')
_ATTR = re.compile(r'\$(\w+)=(\S+)')
_LAYER12 = re.compile(r'layer(\d)=(\d+)')


LINE_NO = [0]
_BBOX = {'llx', 'lly', 'urx', 'ury'}
_I = sys.intern     # node / net / key names repeat in many elements: one string object each (memory)   # line number of the logical line being parsed (set by _lines)


def _lines(path: Path) -> Iterator[str]:
    """Logical lines: joins '+' continuations, strips newline. LINE_NO[0] = first physical line number."""
    pending, start = None, 0
    with open(path, errors='replace') as f:
        for no, raw in enumerate(f, 1):
            line = raw.rstrip('\n')
            if line.startswith('+'):
                pending = (pending or '') + ' ' + line[1:].strip()
                continue
            if pending is not None:
                LINE_NO[0] = start
                yield pending
            pending, start = line, no
    if pending is not None:
        LINE_NO[0] = start
        yield pending


def read(path, ground: str = 'VSS') -> Circuit:
    path = Path(path)
    layer_map = {}
    ckt = None
    net = None
    in_layer_map = False
    for line in _lines(path):
        if not line.strip():
            continue
        if line.startswith('*LAYER_MAP'):
            in_layer_map = True
            continue
        if in_layer_map:
            m = re.match(r'^\*(\d+)\s+(\S+)', line)
            if m:
                layer_map[m.group(1)] = m.group(2)
                continue
            in_layer_map = False
        low = line[:8].lower()
        if low.startswith('.subckt'):
            tok = line.split()
            ckt = Circuit(name=tok[1], ports=tok[2:], ground=ground)
            ckt.header.append(f'source: {path.name} (Calibre xACT DSPF)')
            continue
        if ckt is None:
            if line.startswith('*|') or line.startswith('* '):
                pass
            continue
        if low.startswith('.ends'):
            break
        if line.startswith('*|NET'):
            tok = line.split()
            net = Net(name=_I(tok[1]), total_c=spice_value(tok[2]) if len(tok) > 2 else 0.0)
            ckt.nets[net.name] = net
            continue
        if line.startswith('*|P') or line.startswith('*|I') or line.startswith('*|S'):
            body = _PAREN.search(line).group(1).split()
            node = body[0] = _I(body[0])
            if line.startswith('*|P'):
                xy = (float(body[3]), float(body[4])) if len(body) >= 5 else None
                _add(ckt, net, Node(node, net.name, 'port', xy))
            elif line.startswith('*|I'):
                inst, term = _I(body[1]), _I(body[2])
                xy = (float(body[5]), float(body[6])) if len(body) >= 7 else None
                _add(ckt, net, Node(node, net.name, 'devterm', xy, inst, term))
            else:
                xy = (float(body[1]), float(body[2])) if len(body) >= 3 else None
                _add(ckt, net, Node(node, net.name, 'sub', xy))
            continue
        if line.startswith('*'):
            continue
        c0 = line[0].upper()
        if c0 == 'R':
            tok = line.split()
            tok[1], tok[2] = _I(tok[1]), _I(tok[2])         # node names (element names are unique)
            meta = {_I(k): (float(v) if k in _BBOX else v) for k, v in _ATTR.findall(line)}   # bbox: floats
            lvl = meta.pop('lvl', None)
            layer = layer_map.get(lvl, f'L{lvl}') if lvl is not None else 'VIA?'
            ckt.res.append(Res(tok[0], tok[1], tok[2], spice_value(tok[3]), layer, meta))
            ckt.lines[tok[0]] = LINE_NO[0]
            for n in tok[1:3]:
                if n not in ckt.nodes and net is not None:
                    _add(ckt, net, Node(n, net.name, 'sub'))
        elif c0 == 'C':
            tok = line.split()
            tok[1], tok[2] = _I(tok[1]), _I(tok[2])         # node names (element names are unique)
            meta = dict(_ATTR.findall(line))
            xy = (float(meta['X']), float(meta['Y'])) if 'X' in meta and 'Y' in meta else None
            layers = tuple(layer_map.get(v, v) for _, v in sorted(_LAYER12.findall(line)))
            coupling = tok[2] not in (ground, '0')
            ckt.caps.append(Cap(tok[0], tok[1], tok[2], spice_value(tok[3]), layers, xy, coupling))
            ckt.lines[tok[0]] = LINE_NO[0]
        elif c0 == 'M':
            tok = line.split()
            tok[1:5] = [_I(x) for x in tok[1:5]]
            params = shared_params(dict(p.split('=', 1) for p in tok[6:] if '=' in p))
            tok[5] = _I(tok[5])
            ckt.devices.append(Device(tok[0], 'M', dict(d=tok[1], g=tok[2], s=tok[3], b=tok[4]),
                                      tok[5], params))
    if ckt is None:
        raise ValueError(f'{path}: no .subckt found')
    ckt.header.append('layers: ' + ' '.join(f'{k}={v}' for k, v in sorted(layer_map.items(), key=lambda x: int(x[0]))))
    return ckt


def _add(ckt: Circuit, net: Net, node: Node) -> None:
    if node.name in ckt.nodes:
        return
    ckt.nodes[node.name] = node
    net.nodes.append(node.name)
