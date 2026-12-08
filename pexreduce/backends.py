# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Which extractor reader and which simulator a run uses: the only place that names them.

A port to another extractor / simulator = one new module + one line here (or a dotted module path in the config,
e.g. `simulator.backend: mysite.nanospice`, without touching this file). See docs/PORT_HANDOFF.md.

Reader contract   read(path, ground='VSS') -> ir.Circuit
                  every R: layer + (x, y) when the extractor prints them; every device terminal: a node with
                  kind 'devterm' on its net; ports = the top subckt pins. Check with `pexreduce selftest --adapter`.
Simulator contract deck(netlist, event, workdir, saves=(), save_all=False, stop=None, init_nodes=None) -> Path
                  run(workdir) -> None          (raises RuntimeError on a failed simulation)
                  waveforms(workdir) -> {name: [values]} with 'time'; top names as saved, XDUT.<node> inside
                  REUSE: bool                   (skip a run whose deck and inputs did not change)
                  configure(sim_cfg) (optional) (simulator.path etc. from the run config)
                  Check with `pexreduce selftest --sim BACKEND --models FILE`.
"""
from __future__ import annotations
import importlib
from typing import Dict

READERS: Dict[str, str] = {
    'xact-dspf': 'pexreduce.adapters.xact_dspf',     # Calibre xACT DSPF
    # 'glory-dspf': 'pexreduce.adapters.glory_dspf',
}
SIMULATORS: Dict[str, str] = {
    'spectre': 'pexreduce.sim.spectre',               # Cadence Spectre, psfascii waveforms
    # 'nanospice': 'pexreduce.sim.nanospice',
}

_SIM = None                                          # the simulator of this process (set by use())


def _load(table: Dict[str, str], name: str, what: str):
    mod = table.get(name) or (name if '.' in name else None)
    if mod is None:
        raise SystemExit(f'{what} {name!r} not supported; known: {", ".join(table)} '
                         f'(or a dotted module path, see docs/PORT_HANDOFF.md)')
    try:
        return importlib.import_module(mod)
    except ImportError as e:
        raise SystemExit(f'{what} {name!r}: cannot import {mod} ({e})')


def reader(fmt: str):
    return _load(READERS, fmt, 'input.format')


def simulator(name: str):
    return _load(SIMULATORS, name, 'simulator.backend')


def use(cfg: dict):
    """select the simulator for this process from a resolved config; -> the module"""
    global _SIM
    _SIM = simulator(cfg['simulator']['backend'])
    if hasattr(_SIM, 'configure'):
        _SIM.configure(cfg['simulator'])
    return _SIM


def sim():
    """the selected simulator (Spectre if no config selected one yet)"""
    global _SIM
    if _SIM is None:
        _SIM = simulator('spectre')
    return _SIM


def profile(cfg: dict):
    from .pdk import Profile
    p = cfg['input'].get('pdk_profile')
    return Profile.load(p) if p else Profile({})


def read_netlist(cfg: dict, path=None):
    """read the extracted netlist with the configured reader; rename layers by the profile's layer_names map.
    An internal event's cut (cfg['_ckt'], the circuit it built; internal.block_cfg loads it): that circuit, never the
    cut's SPICE file read as a DSPF (it has no *|NET sections: nets and nodes would be lost)"""
    if path is None and cfg.get('_ckt') is not None:
        return cfg['_ckt']
    ckt = reader(cfg['input']['format']).read(path or cfg['input']['netlist'])
    names = profile(cfg).layer_names
    if names:
        for r in ckt.res:
            r.layer = names.get(r.layer, r.layer)
        for c in ckt.caps:
            if getattr(c, 'layers', None):
                c.layers = tuple(names.get(x, x) for x in c.layers)
    return ckt
