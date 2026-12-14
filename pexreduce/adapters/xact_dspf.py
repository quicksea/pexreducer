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
_PIS = re.compile(r'\*\|([PIS])\s*\(')        # *|P ( / *|I ( / *|S (  -- not *|POWER_NET, *|INSTANCE_SECTION ..


def pis(line: str):
    """'P' / 'I' / 'S' for a *|P / *|I / *|S node line, else None (other *| directives)"""
    m = _PIS.match(line)
    return m.group(1) if m else None


_MOS_CMT = re.compile(r'(?:^|\s)\$')


def mos_cut(seg: str) -> str:
    """one physical line of a MOSFET statement without its inline comment ('// ..' anywhere, ' $..' after a
    blank): a comment ends at its line, a '+' continuation after it still holds parameters"""
    i = seg.find('//')
    if i >= 0:
        seg = seg[:i]
    m = _MOS_CMT.search(seg)
    return (seg[:m.start()] if m else seg).rstrip()


def mos_params(tok: List[str]) -> dict:
    """k=v parameters of a MOSFET line's tokens after the model; stops at an inline comment ($ or //): the
    $X= $Y= placement some extractors append are not parameters (a what-if parameter emitted after them
    would be read as a comment)"""
    out = {}
    for p in tok:
        if p.startswith('$') or p.startswith('//') or p.startswith(';'):
            break
        if '=' in p:
            k, v = p.split('=', 1)
            out[k] = v
    return out


LINE_NO = [0]
_BBOX = {'llx', 'lly', 'urx', 'ury'}
_I = sys.intern     # node / net / key names repeat in many elements: one string object each (memory)   # line number of the logical line being parsed (set by _lines)


def _lines(path: Path) -> Iterator[str]:
    """Logical lines: joins '+' continuations, strips newline. LINE_NO[0] = first physical line number."""
    pending, start = None, 0
    with open(path, errors='replace') as f:
        for no, raw in enumerate(f, 1):
            line = raw.rstrip('\n').rstrip('\r')           # CRLF files too
            if line.lstrip().startswith('+'):               # a continuation, also when indented
                seg = line.lstrip()[1:].strip()
                if pending is not None and pending[:1] in 'Mm':
                    seg = mos_cut(seg)                      # MOSFET: comments end at their physical line
                pending = (pending or '') + ' ' + seg
                continue
            if pending is not None:
                LINE_NO[0] = start
                yield pending
            pending, start = line.lstrip(), no             # indented element lines too
            if pending[:1] in 'Mm':
                pending = mos_cut(pending)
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
            name, c_ = _I(tok[1]), spice_value(tok[2]) if len(tok) > 2 else 0.0
            net = ckt.nets.get(name)
            if net is None:
                net = ckt.nets[name] = Net(name=name, total_c=c_)
            else:                                        # the same net in two sections: one net (was: overwritten)
                net.total_c += c_
            continue
        kind = pis(line)
        if kind and net is not None:
            body = _PAREN.search(line).group(1).split()
            node = body[0] = _I(body[0])
            if kind == 'P':
                xy = (float(body[3]), float(body[4])) if len(body) >= 5 else None
                _add(ckt, net, Node(node, net.name, 'port', xy))
            elif kind == 'I':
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
            params = shared_params(mos_params(tok[6:]))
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
