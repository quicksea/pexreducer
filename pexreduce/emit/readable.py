# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Readable netlist: looks like a pre-layout CDL along the trigger's critical path.

* Devices are regrouped into their layout cell instances (device name prefix, e.g. MXWN42/MM3 -> XWN42).
  Each instance becomes a subckt holding its extracted MOSFETs (untouched) and its in-cell parasitics.
* Instance pins carry CDL pin names when a CDL is given (A, B, Y, VDD, VSS); tied inputs keep their own
  pin and are connected to the supply at the top level, with a comment naming the static net.
* The top level lists path stages in trigger -> output order; after each stage comes the RC block of the
  net it drives, then the load gates hanging on that net. Coupling between toggling nets comes last.
The file is a valid HSPICE-syntax netlist with the same top subckt and ports as the input.
"""
from __future__ import annotations
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Set

from .._about import STAMP_ASCII as STAMP
from ..ir import Circuit
from ..adapters.cdl import CdlInfo


def _inst(dev: str) -> str:
    n = dev[1:] if dev[:1] in 'MmXx' else dev
    return n.rsplit('/', 1)[0] if '/' in n else ''


def _owner(node: str) -> Optional[str]:
    """the cell instance a node belongs to: everything before the last '/' (XPE0_0/XFA0/PD1 -> XPE0_0/XFA0; flat:
    XFA0/PD1 -> XFA0), None for a node of a top-level net"""
    head = node.split(':')[0]
    return head.rsplit('/', 1)[0] if '/' in head else None


def _local(node: str) -> str:
    """a node's name inside its instance subckt: what follows the instance (_owner) and its '/'
    (XPE0/XFA0/n1 -> n1; was: after the first '/', XFA0/n1)"""
    o = _owner(node)
    return node[len(o) + 1:] if o else node


def _san(s: str) -> str:
    return ''.join(ch if ch.isalnum() or ch in '_' else '_' for ch in s)


CROSS_CC_GROUND = 1e-17   # F: couplings between two instances' internals below this are grounded


def write(red: Circuit, path, *, sel, event, toggling: Set[str], cdl: Optional[CdlInfo] = None,
          blocks: Optional[list] = None, notes: Optional[List[str]] = None,
          node_map: Optional[Dict[str, str]] = None, node_paths: Optional[Dict[str, str]] = None) -> Path:
    """node_map (filled if given): net -> hierarchical node path inside the top subckt, e.g.
    'RDEC_CLK2:drv' (top level) or 'XFF0.MH:n' (inside an instance subckt)."""
    path = Path(path)
    sup = {s.upper(): s for s in event.supplies}
    is_sup = lambda n: n.upper() in sup
    net_of = lambda n: (red.net_of(n) or n)
    insts: Dict[str, list] = defaultdict(list)
    top_devs = []
    for d in red.devices:
        i = _inst(d.name)
        (insts[i] if i else top_devs).append(d)
    # element ownership
    in_inst: Dict[str, list] = defaultdict(list)
    top_elems = []
    from ..ir import Cap as _Cap
    elems = []
    for e in list(red.res) + list(red.caps):
        o1, o2 = _owner(e.n1), _owner(e.n2)
        if getattr(e, 'coupling', False) and o1 and o2 and o1 != o2 and o1 in insts and o2 in insts \
                and e.value < CROSS_CC_GROUND:
            elems.append(_Cap(e.name + '_a', e.n1, red.ground, e.value))   # negligible: ground both sides
            elems.append(_Cap(e.name + '_b', e.n2, red.ground, e.value))
        else:
            elems.append(e)
    for e in elems:
        owners = {_owner(n) for n in (e.n1, e.n2)} - {None}
        if len(owners) == 1 and next(iter(owners)) in insts:
            in_inst[next(iter(owners))].append(e)
        else:
            top_elems.append(e)
    exported = defaultdict(set)
    for e in top_elems:
        for n in (e.n1, e.n2):
            o = _owner(n)
            if o in insts:
                exported[o].add(n)

    # ---------------------------------------------------------------- instance subckts
    sub_defs, inst_lines = [], {}
    used_sn = {red.name.upper()}
    for inst in sorted(insts):
        devs = insts[inst]
        cdl_pins = cdl.inst_pins.get(inst.upper(), {}) if cdl else {}
        master = cdl.inst_master.get(inst.upper()) if cdl else None
        pin_by_net = {v.upper(): k for k, v in cdl_pins.items()}
        pins: Dict[str, str] = {}             # pin name -> top-level node
        local: Dict[str, str] = {}            # (top-level node or tied key) -> local node name
        tied_note = []

        def pin_for(top_node: str, net: str, tied: bool = False) -> str:
            base = pin_by_net.get(net.upper()) or (sup[net.upper()] if is_sup(net) else _san(net))
            name, k = base, 2
            while name in pins and pins[name] != top_node:
                name = f'{base}_{k}'; k += 1
            pins[name] = top_node
            return name

        body = []
        for d in devs:
            terms = []
            tied = d.meta.get('tied', {}) if isinstance(d.meta, dict) else {}
            for role in ('d', 'g', 's', 'b'):
                n = d.terms[role]
                if role in tied and tied[role].startswith(inst + '/'):   # internal static node: tie inside
                    sp = sup.get(n.upper(), n)
                    pins[sp] = n
                    terms.append(sp)
                    tn = _local(tied[role])
                    if f'{tn}->{sp}' not in tied_note:
                        tied_note.append(f'{tn}->{sp}')
                elif role in tied:                                   # keep the tied input visible
                    key = f'tie:{tied[role]}'
                    if key not in local:
                        local[key] = pin_for(n, tied[role], True)
                        tied_note.append(f'{local[key]}={tied[role]}->{n}')
                    terms.append(local[key])
                elif _owner(n) == inst and n not in exported[inst]:
                    terms.append(_local(n))
                else:
                    if n not in local:
                        local[n] = pin_for(n, net_of(n))
                    terms.append(local[n])
            loc = d.name.rsplit('/', 1)[1] if '/' in d.name else d.name     # the local name, as _owner splits
            lname = loc if loc[:1] in 'Mm' else 'M' + loc                    # (was: first '/', first char cut)
            params = ' '.join(f'{k}={v}' for k, v in d.params.items())
            body.append(f'{lname} {" ".join(terms)} {d.model} {params}'.rstrip())
        for e in in_inst.get(inst, []):
            ns = []
            for n in (e.n1, e.n2):
                if _owner(n) == inst and n not in exported[inst]:
                    ns.append(_local(n))
                elif is_sup(n) or n == red.ground:
                    ns.append(sup.get(n.upper(), n))
                    if ns[-1] not in pins:
                        pins[ns[-1]] = n
                else:
                    if n not in local:
                        local[n] = pin_for(n, net_of(n))
                    ns.append(local[n])
            val = getattr(e, 'value')
            body.append(f'{e.name} {ns[0]} {ns[1]} {val:.6g}')
        order = [p for p in (cdl.masters.get(master, []) if master else []) if p in pins]
        order += [p for p in pins if p not in order]
        base_ = f'{(cdl.short(master) if master else "cell")}_{inst}'.replace('/', '_')   # a subckt name, unique
        sname, k_ = base_, 2                                                   # (XA/XB and XA_XB: two names)
        while sname.upper() in used_sn:
            sname = f'{base_}_{k_}'; k_ += 1
        used_sn.add(sname.upper())
        title = f'* {inst}: {master or "layout cell"}; extracted MOSFETs (unchanged) + in-cell parasitics'
        sub_defs.append('\n'.join([title, f'.subckt {sname} {" ".join(order)}', *body, f'.ends {sname}']))
        role = 'path' if any(d.name in sel.path_devices for d in devs) else 'load'
        note = f'  $ {role}' + (f'; tied: {", ".join(tied_note)}' if tied_note else '')
        inst_lines[inst] = (f'{inst} {" ".join(pins[p] for p in order)} {sname}{note}', role, devs)

    if node_paths is not None:                           # every node of red -> its path in this netlist (monitor:)
        for n in red.nodes:
            o = _owner(n)
            node_paths[n] = f'{o}.{_local(n)}' if (o in insts and n not in exported[o]) else n
    if node_map is not None:
        for n, nd in red.nodes.items():
            if nd.net in node_map:
                continue
            o = _owner(n)
            if o in insts and n not in exported[o]:
                node_map[nd.net] = f'{o}.{_local(n)}'
            else:
                node_map[nd.net] = n

    # ---------------------------------------------------------------- stage order
    def nets(devs, roles):
        return {net_of(d.terms[r]) for d in devs for r in roles if not is_sup(d.terms[r])}
    level = {net_of(event.trigger_pin): 0}
    path_insts = [i for i, v in inst_lines.items() if v[1] == 'path']
    lv: Dict[str, int] = {}
    for _ in range(len(path_insts) + 2):
        for i in path_insts:
            devs = inst_lines[i][2]
            ins = [level[n] for n in nets(devs, ('g',)) if n in level and n in toggling]
            if ins:
                lv[i] = max(ins) + 1
                for n in nets(devs, ('d', 's')):
                    if n in toggling and not n.startswith(i + '/'):
                        level[n] = max(level.get(n, 0), lv[i])
    path_order = sorted(path_insts, key=lambda i: (lv.get(i, 99), i))

    # nets driven by each instance; top-level elements grouped by net
    by_net: Dict[str, list] = defaultdict(list)
    cc = []
    for e in top_elems:
        if getattr(e, 'coupling', False):
            cc.append(e)
        else:
            by_net[net_of(e.n1)].append(e)
    driven: Dict[str, List[str]] = defaultdict(list)
    for i, (_, _, devs) in inst_lines.items():
        for n in sorted(nets(devs, ('d', 's'))):
            if not n.startswith(i + '/') and n in by_net:
                driven[i].append(n)
    loads_on: Dict[str, List[str]] = defaultdict(list)
    for i, (_, role, devs) in inst_lines.items():
        if role == 'load':
            for n in nets(devs, ('g',)):
                loads_on[n].append(i)
    binfo = {b['net']: b for b in (blocks or [])}

    # ---------------------------------------------------------------- assemble
    st = red.stats()
    out = [f'* {red.name}: readable reduced netlist for event "{event.name}"',
           f'*   written by {STAMP}',
           f'*   trigger {event.trigger_pin} {"rise" if event.rising else "fall"} at {event.t_trig:.3g}s; static: '
           + ' '.join(f'{k}={int(v)}' for k, v in sorted(event.static.items())),
           f'*   responding outputs: {" ".join(sel.outputs)}',
           f'*   elements: {st["R"]} R, {st["C"] - st["Cc"]} C, {st["Cc"]} Cc, {st["devices"]} MOSFETs (unchanged)',
           *(f'*   {n}' for n in (notes or [])),
           '*', '* critical path (stage order):']
    for k, i in enumerate(path_order, 1):
        devs = inst_lines[i][2]
        ins = sorted(n for n in nets(devs, ('g',)) if n in toggling and not n.startswith(i + '/'))
        outs_ = sorted(n for n in nets(devs, ('d', 's')) if n in toggling and not n.startswith(i + '/'))
        master = cdl.inst_master.get(i.upper(), '') if cdl else ''
        out.append(f'*   {k}. {i:8s} {master:24s} in: {",".join(ins):18s} out: {",".join(outs_)}')
    out += ['', '* ================= cell instances =================', *sub_defs, '',
            '* ================= top level =================']
    head, line = f'.subckt {red.name}', ''
    line = head
    for p in red.ports:
        if len(line) + len(p) > 100:
            out.append(line); line = '+'
        line += ' ' + p
    out.append(line)
    done_nets, done_inst = set(), set()

    def emit_net(n):
        if n in done_nets or n not in by_net:
            return
        done_nets.add(n)
        b = binfo.get(n, {})
        desc = (f'{b.get("receivers", "?")} receivers ({b.get("path_rx", 0)} on path), '
                f'R to farthest rx {b.get("Rmax", 0):.0f} ohm, ' if b.get('kind') == 'block' else 'lumped, ')
        out.append(f'* --- net {n}: {desc}C total {b.get("C", 0) * 1e15:.2f} fF')
        for e in by_net[n]:
            note = f' $ {e.meta["note"]}' if hasattr(e, 'meta') and isinstance(e.meta, dict) and 'note' in e.meta else ''
            out.append(f'{e.name} {e.n1} {e.n2} {e.value:.6g}{note}')
        for li in sorted(loads_on.get(n, [])):
            if li not in done_inst:
                done_inst.add(li)
                out.append(inst_lines[li][0])

    trig = net_of(event.trigger_pin)
    out.append(f'* --- trigger input {event.trigger_pin} ---')
    emit_net(trig)
    for k, i in enumerate(path_order, 1):
        out.append(f'* ===== stage {k}: {i} =====')
        out.append(inst_lines[i][0]); done_inst.add(i)
        for n in driven.get(i, []):
            emit_net(n)
    rest = [n for n in by_net if n not in done_nets]
    if rest:
        out.append('* --- other kept nets (load-gate internals / outputs) ---')
        for n in sorted(rest):
            emit_net(n)
    left = [i for i in inst_lines if i not in done_inst]
    for i in sorted(left):
        out.append(inst_lines[i][0])
    for d in top_devs:
        t = d.terms
        out.append(f'{d.name} {t["d"]} {t["g"]} {t["s"]} {t["b"]} {d.model} ' +
                   ' '.join(f'{k}={v}' for k, v in d.params.items()))
    if cc:
        out.append('* --- coupling between toggling nets (one cap per net pair) ---')
        for e in cc:
            out.append(f'{e.name} {e.n1} {e.n2} {e.value:.6g}')
    out.append(f'.ends {red.name}')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(out) + '\n')
    return path
