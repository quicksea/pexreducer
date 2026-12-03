# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Transistor-level documents for a canvas project: one document (tab) per cell instance.

"Generally okay" style on purpose: PMOS row on top, NMOS row below, devices ordered so that devices sharing an
output or gate net sit together; every pin connected by a short stub with a net-name label (always routable, never
cluttered). Fingers of one device are grouped into one symbol labelled nfin and xm. Optional caps (reduced in-cell
parasitics) are drawn on a third row with their node label and value.
Input devices: [(name, d, g, s, b, model, params)] from the CDL library subckt (pre-layout) or the reduced netlist.
"""
from __future__ import annotations
from collections import OrderedDict
from typing import Dict, List, Optional, Tuple

PIN = {'nmos': {'D': (10, -20), 'G': (-20, 0), 'S': (10, 20), 'B': (20, 0)},
       'pmos': {'D': (10, 20), 'G': (-20, 0), 'S': (10, -20), 'B': (20, 0)}}
STUB = {'D': (0, -20), 'S': (0, 20), 'G': (-20, 0), 'B': (20, 0)}      # outward direction per pin (nmos)


import re as _re


def _lbl(text: str) -> str:
    """canvas net labels must be plain names: drop a ':node' suffix, map other characters to '_'"""
    t = text.split(':')[0]
    t = _re.sub(r'[^A-Za-z0-9_]', '_', t).strip('_') or 'n'
    return t[:60]


def _g(v):
    return int(round(v / 10.0) * 10)


def _group(devices):
    """fingers MM0, MM0@2, ... -> one entry with m = count"""
    groups: "OrderedDict[str, list]" = OrderedDict()
    for d in devices:
        base = d[0].split('@')[0]
        groups.setdefault(base, []).append(d)
    out = []
    for base, ds in groups.items():
        name, dn, gn, sn, bn, model, params = ds[0]
        out.append(dict(name=base.split('/')[-1], d=dn, g=gn, s=sn, b=bn, model=model, params=params, m=len(ds),
                        kind='pmos' if model.lower().startswith('p') or 'pmos' in model.lower() else 'nmos'))
    return out


def cell_actions(doc_id: str, title: str, devices, local, caps: Optional[List[Tuple[str, float]]] = None):
    """-> list of actions for the sub-cell document.  local(node) -> label text for a node name."""
    devs = _group(devices)
    place, wire, notes = [], [], []
    n = [0]

    def uid(p):
        n[0] += 1
        return f'{doc_id}_{p}{n[0]}'
    order = lambda d: (local(d['d']), local(d['g']), d['name'])
    rows = {'pmos': sorted([d for d in devs if d['kind'] == 'pmos'], key=order),
            'nmos': sorted([d for d in devs if d['kind'] == 'nmos'], key=order)}
    place.append(dict(kind='add-text', id=uid('T'), position=dict(x=0, y=-90), text=title[:250], alignment='start'))
    for r, (kind, ds) in enumerate(rows.items()):
        y = r * 170
        for k, d in enumerate(ds):
            x = 60 + k * 130
            i = uid('M')
            place.append(dict(kind='place-component', symbol=kind, id=i, position=dict(x=_g(x), y=_g(y))))
            nf = d['params'].get('nfin') or d['params'].get('NFIN') or ''
            notes.append(dict(kind='set-display-alias', instanceId=i,
                              text=f"{d['name']} nfin={nf}" + (f" x{d['m']}" if d['m'] > 1 else '')))
            for p, node in (('D', d['d']), ('G', d['g']), ('S', d['s']), ('B', d['b'])):
                px, py = PIN[kind][p]
                dx, dy = STUB[p]
                if kind == 'pmos' and p in ('D', 'S'):
                    dy = -dy
                sx, sy = _g(x + px + dx), _g(y + py + dy)
                wire.append(dict(kind='connect', **{'from': dict(kind='pin', instance=i, pin=p),
                                                    'to': dict(kind='point', x=sx, y=sy)}))
                notes.append(dict(kind='add-label', target=dict(kind='pin', instance=i, pin=p), text=_lbl(local(node)),
                                  position=dict(x=sx, y=sy)))
    for k, (node, val) in enumerate(caps or []):
        x, y = 60 + k * 130, 2 * 170 + 20
        c, gd = uid('C'), uid('G')
        place.append(dict(kind='place-component', symbol='capacitor', id=c, position=dict(x=_g(x), y=_g(y)),
                          parameters=dict(value=f'{val * 1e15:.2f}f'), showValue=True, showReference=False))
        place.append(dict(kind='place-component', symbol='ground', id=gd, position=dict(x=_g(x), y=_g(y + 30))))
        wire.append(dict(kind='connect', **{'from': dict(kind='pin', instance=c, pin='2'),
                                            'to': dict(kind='pin', instance=gd, pin='0')}))
        wire.append(dict(kind='connect', **{'from': dict(kind='pin', instance=c, pin='1'),
                                            'to': dict(kind='point', x=_g(x), y=_g(y - 30))}))
        notes.append(dict(kind='add-label', target=dict(kind='pin', instance=c, pin='1'), text=_lbl(local(node)),
                          position=dict(x=_g(x), y=_g(y - 30))))
    # labels need their wires: send wires first, then labels/aliases
    return [(doc_id, place), (doc_id, wire), (doc_id, notes)]


def documents_for(instances: Dict[str, dict]):
    """instances: {inst: dict(title, devices, local, caps)} -> (create-cell actions for the top doc, batches)"""
    create, batches = [], []
    for inst, spec in instances.items():
        doc_id = f'cell_{inst}'.replace('/', '_')
        create.append(dict(kind='create-cell', id=doc_id, name=spec['title'][:120]))
        batches += cell_actions(doc_id, spec['title'], spec['devices'], spec['local'], spec.get('caps'))
    return create, batches
