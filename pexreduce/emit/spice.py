# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""IR -> HSPICE-syntax subcircuit (Spectre reads it via `simulator lang=spice`).

Element names are kept (or given by the reducer); a '$' inline comment carries the
physical annotation (layer, location, provenance) so humans can trace every element.
"""
from __future__ import annotations
from pathlib import Path
from typing import Optional

from ..ir import Circuit


def _fmt(v: float) -> str:
    return f'{v:.6g}'


def write(ckt: Circuit, path, title: Optional[str] = None, comments: bool = True) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    out = [f'* {title or ckt.name}', *(f'* {h}' for h in ckt.header),
           f'* stats: ' + ' '.join(f'{k}={v}' for k, v in ckt.stats().items()), '']
    ports = ckt.ports
    head = f'.subckt {ckt.name}'
    line = head
    for p in ports:
        if len(line) + len(p) > 100:
            out.append(line)
            line = '+'
        line += ' ' + p
    out.append(line)
    for r in ckt.res:
        c = f' $ {r.layer}' + (f' {r.meta["note"]}' if 'note' in r.meta else '') if comments else ''
        out.append(f'{r.name} {r.n1} {r.n2} {_fmt(r.value)}{c}')
    for cp in ckt.caps:
        c = ''
        if comments:
            bits = []
            if cp.layers:
                bits.append('/'.join(cp.layers))
            if cp.xy:
                bits.append(f'@({cp.xy[0]:.3f},{cp.xy[1]:.3f})')
            c = (' $ ' + ' '.join(bits)) if bits else ''
        out.append(f'{cp.name} {cp.n1} {cp.n2} {_fmt(cp.value)}{c}')
    for d in ckt.devices:
        t = d.terms
        params = ' '.join(f'{k}={v}' for k, v in d.params.items())
        out.append(f'{d.name} {t["d"]} {t["g"]} {t["s"]} {t["b"]} {d.model} {params}'.rstrip())
    out.append(f'.ends {ckt.name}')
    path.write_text('\n'.join(out) + '\n')
    return path
