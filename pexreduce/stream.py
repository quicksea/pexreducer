# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""Streaming engine for block mode (reduce.engine: stream): the DSPF is never held in memory as a whole.

Pass 1 (scan) reads the file once and keeps what every net needs from the others: the subckt / ports / layer map,
every net's section offset and total C, every node's net (a name table), every C (packed arrays: two name ids, value,
layer, position) and the devices. R lines are not kept.
Pass 2 reads one net section at a time (by its offset, nets in name order as the in-memory engine does), builds a
small circuit of that net (its nodes, its R, every C on its nodes, the devices on its nodes) and runs the same code
as the in-memory engine on it: lossless.cleanup and netblock.reduce_net for every tol, polygon.build for the polygon
level. Coupling caps between two nets are placed at the end from the node maps of both nets.

The reduced netlists and blocks.json are byte-identical to the in-memory engine's. The polygon netlist has the same
elements (R / C between the same nodes, values within rounding); its C are numbered in another order.
Explain / what-if read nets on demand from the DSPF by the same offsets (stream state).
"""
from __future__ import annotations
import json
import os
import re
import sys
import tempfile
import time
from array import array
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

from .ir import Cap, Circuit, Device, Net, Node, Res, shared_params, spice_value
from .reduce import lossless, netblock, polygon
from .adapters.xact_dspf import pis as _pis, mos_params as _mos_params, mos_cut as _mos_cut   # same rules as the in-memory reader

_I = sys.intern
_ATTR = re.compile(r'\$(\w+)=(\S+)')
_LAYER12 = re.compile(r'layer(\d)=(\d+)')
_BBOX = {'llx', 'lly', 'urx', 'ury'}
_CNAME = re.compile(r'^(Cg|Cc)_(\d+)$')


def _logical(f, first_no: int = 1):
    """(byte offset, line number of the first physical line, logical line) of a binary file: '+' continuations
    joined, as the in-memory reader does (adapters.xact_dspf._lines)"""
    pending, start, sno, pos = None, 0, 0, 0
    for no, raw in enumerate(f, first_no):
        line = raw.decode('utf-8', 'replace').rstrip('\n').rstrip('\r')
        here = pos
        pos += len(raw)
        if line.lstrip().startswith('+'):                    # a continuation, also when indented (as _lines)
            seg = line.lstrip()[1:].strip()
            if pending is not None and pending[:1] in 'Mm':
                seg = _mos_cut(seg)
            pending = (pending or '') + ' ' + seg
            continue
        if pending is not None:
            yield start, sno, pending
        pending, start, sno = line.lstrip(), here, no      # indented element lines too (as _lines)
        if pending[:1] in 'Mm':
            pending = _mos_cut(pending)
    if pending is not None:
        yield start, sno, pending


class Index:
    """pass 1 of a DSPF (see the module doc). Names are ids into self.names; node_net[id] = net index or -1."""

    def __init__(self, path, ground: str = 'VSS'):
        self.path = Path(path)
        self.ground = ground
        self.name = ''
        self.ports: List[str] = []
        self.header: List[str] = []
        self.layer_map: Dict[str, str] = {}
        self.nets: List[str] = []                # file order
        self.net_c = array('d')
        self.net_off = array('q')                # byte offset of the *|NET line
        self.net_end = array('q')                # byte offset where the section ends
        self.net_line = array('i')               # line number of the *|NET line
        self.net_idx: Dict[str, int] = {}
        self.names: List[str] = []
        self.nid: Dict[str, int] = {}
        self.node_net = array('i')               # per name id
        self.node_order = array('i')             # node ids in creation order (as the in-memory reader adds them)
        self.devices: List[Device] = []
        self.n_res = 0
        # caps, in file order
        self.c_n1, self.c_n2 = array('i'), array('i')
        self.c_val = array('d')
        self.c_line = array('i')
        self.c_cpl = array('b')
        self.c_kind = array('b')                 # 0 Cg_<num>, 1 Cc_<num>, 2 other (name in c_other)
        self.c_num = array('q')
        self.c_other: Dict[int, str] = {}
        self.c_lay = array('i')                  # index into self.layer_sets
        self.c_x, self.c_y = array('d'), array('d')
        self.layer_sets: List[tuple] = []
        self._lay_id: Dict[tuple, int] = {}
        self.r_check = 0                         # R lines whose nodes are not both of their section's net

    # ---------------------------------------------------------------- saved state
    def __getstate__(self):
        d = dict(self.__dict__)
        d['names'] = '\n'.join(self.names)          # one string: pickle memoizes every str object otherwise
        d.pop('nid', None)
        d.pop('_net_rank', None)
        return d

    def __setstate__(self, d):
        names = d['names'].split('\n') if d['names'] else []
        d['names'] = [_I(x) for x in names]
        self.__dict__.update(d)
        self.nid = {x: i for i, x in enumerate(self.names)}

    # ---------------------------------------------------------------- names
    def gid(self, s: str) -> int:
        i = self.nid.get(s)
        if i is None:
            s = _I(s)
            i = self.nid[s] = len(self.names)
            self.names.append(s)
            self.node_net.append(-1)
        return i

    def _add_node(self, s: str, net: int) -> None:
        i = self.gid(s)
        if self.node_net[i] == -1:
            self.node_net[i] = net
            self.node_order.append(i)

    def net_of(self, s: str) -> Optional[str]:
        i = self.nid.get(s)
        if i is not None and self.node_net[i] >= 0:
            return self.nets[self.node_net[i]]
        return s if s in self.net_idx else None

    def cap_name(self, i: int) -> str:
        k = self.c_kind[i]
        return f'Cg_{self.c_num[i]}' if k == 0 else f'Cc_{self.c_num[i]}' if k == 1 else self.c_other[i]

    def cap(self, i: int, n1=None, n2=None) -> Cap:
        x = self.c_x[i]
        return Cap(self.cap_name(i), n1 or self.names[self.c_n1[i]], n2 or self.names[self.c_n2[i]], self.c_val[i],
                   self.layer_sets[self.c_lay[i]], None if x != x else (x, self.c_y[i]), bool(self.c_cpl[i]))

    def stats(self) -> Dict[str, int]:
        return dict(nets=len(self.nets), nodes=len(self.node_order), R=self.n_res, C=len(self.c_val),
                    Cc=sum(self.c_cpl), devices=len(self.devices))

    # ---------------------------------------------------------------- pass 1
    def scan(self) -> 'Index':
        lm, in_lm, started, cur = self.layer_map, False, False, -1
        sec_nodes = None
        with open(self.path, 'rb') as f:
            for off, lno, line in _logical(f):
                if not line.strip():
                    continue
                if line.startswith('*LAYER_MAP'):
                    in_lm = True
                    continue
                if in_lm:
                    m = re.match(r'^\*(\d+)\s+(\S+)', line)
                    if m:
                        lm[m.group(1)] = m.group(2)
                        continue
                    in_lm = False
                low = line[:8].lower()
                if low.startswith('.subckt'):
                    tok = line.split()
                    self.name, self.ports, started = tok[1], tok[2:], True
                    self.header.append(f'source: {self.path.name} (Calibre xACT DSPF)')
                    continue
                if not started:
                    continue
                if low.startswith('.ends'):
                    if cur >= 0 and self.net_end[cur] == 0:
                        self.net_end[cur] = off
                    break
                if line.startswith('*|NET'):
                    tok = line.split()
                    if cur >= 0 and self.net_end[cur] == 0:
                        self.net_end[cur] = off
                    cur = len(self.nets)
                    name = _I(tok[1])
                    if name in self.net_idx:            # sections must be one contiguous byte range per net
                        raise SystemExit(f'reduce.engine stream: net {name} has two *|NET sections (line {lno}); '
                                         'use reduce.engine: memory (it merges them)')
                    self.nets.append(name)
                    self.net_idx[name] = cur
                    self.net_c.append(spice_value(tok[2]) if len(tok) > 2 else 0.0)
                    self.net_off.append(off)
                    self.net_line.append(lno)
                    self.net_end.append(0)
                    continue
                if _pis(line):
                    if cur < 0:                          # a node line before any *|NET: skipped, as the memory reader
                        continue
                    body = line[line.index('(') + 1:line.rindex(')')].split()
                    self._add_node(body[0], cur)
                    continue
                if line.startswith('* Instance Section') and cur >= 0 and self.net_end[cur] == 0:
                    self.net_end[cur] = off
                if line.startswith('*'):
                    continue
                c0 = line[0].upper()
                if c0 == 'R':
                    tok = line.split(None, 3)
                    self.n_res += 1
                    if cur >= 0:
                        for n in tok[1:3]:
                            self._add_node(n, cur)
                        if self.node_net[self.nid[tok[1]]] != cur or self.node_net[self.nid[tok[2]]] != cur:
                            self.r_check += 1
                elif c0 == 'C':
                    tok = line.split()
                    i = len(self.c_val)
                    self.c_n1.append(self.gid(tok[1]))
                    self.c_n2.append(self.gid(tok[2]))
                    self.c_val.append(spice_value(tok[3]))
                    self.c_line.append(lno)
                    self.c_cpl.append(tok[2] not in (self.ground, '0'))
                    m = _CNAME.match(tok[0])
                    if m and str(int(m.group(2))) == m.group(2):
                        self.c_kind.append(0 if m.group(1) == 'Cg' else 1)
                        self.c_num.append(int(m.group(2)))
                    else:
                        self.c_kind.append(2)
                        self.c_num.append(0)
                        self.c_other[i] = tok[0]
                    meta = dict(_ATTR.findall(line))
                    if 'X' in meta and 'Y' in meta:
                        self.c_x.append(float(meta['X'])); self.c_y.append(float(meta['Y']))
                    else:
                        self.c_x.append(float('nan')); self.c_y.append(float('nan'))
                    lay = tuple(lm.get(v, v) for _, v in sorted(_LAYER12.findall(line)))
                    j = self._lay_id.get(lay)
                    if j is None:
                        j = self._lay_id[lay] = len(self.layer_sets)
                        self.layer_sets.append(lay)
                    self.c_lay.append(j)
                elif c0 == 'M':
                    tok = line.split()
                    tok[1:5] = [_I(x) for x in tok[1:5]]
                    params = shared_params(_mos_params(tok[6:]))
                    tok[5] = _I(tok[5])
                    self.devices.append(Device(tok[0], 'M', dict(d=tok[1], g=tok[2], s=tok[3], b=tok[4]),
                                               tok[5], params))
        if not self.name:
            raise ValueError(f'{self.path}: no .subckt found')
        if cur >= 0 and self.net_end[cur] == 0:
            self.net_end[cur] = self.path.stat().st_size
        self.header.append('layers: ' + ' '.join(f'{k}={v}' for k, v in sorted(lm.items(), key=lambda x: int(x[0]))))
        if self.r_check:
            raise SystemExit(f'reduce.engine stream: {self.r_check} R lines connect nodes outside their net section '
                             '(not supported by the streaming engine); use reduce.engine: memory')
        self._index_caps()
        return self

    def _index_caps(self) -> None:
        """caps per net (both nets of a coupling cap), nodes per net (creation order), lossless parallel-C groups"""
        nn = np.frombuffer(self.node_net, dtype=np.int32)
        n1 = np.frombuffer(self.c_n1, dtype=np.int32)
        n2 = np.frombuffer(self.c_n2, dtype=np.int32)
        cpl = np.frombuffer(self.c_cpl, dtype=np.int8).astype(bool)
        ncap = len(n1)
        net1 = nn[n1] if ncap else np.zeros(0, np.int32)
        net2 = np.where(cpl, nn[n2], -1) if ncap else np.zeros(0, np.int32)
        idx = np.arange(ncap, dtype=np.int64)
        two = cpl & (net2 >= 0) & (net2 != net1)
        nets = np.concatenate([net1, net2[two]])
        caps = np.concatenate([idx, idx[two]])
        keep = nets >= 0
        nets, caps = nets[keep], caps[keep]
        o = np.lexsort((caps, nets))
        self.cap_ids = caps[o]
        self.cap_ptr = np.searchsorted(nets[o], np.arange(len(self.nets) + 1))
        order = np.frombuffer(self.node_order, dtype=np.int32)
        onet = nn[order] if len(order) else np.zeros(0, np.int32)
        o2 = np.argsort(onet, kind='stable')
        self.node_ids = order[o2]
        self.node_ptr = np.searchsorted(onet[o2], np.arange(len(self.nets) + 1))
        # lossless parallel C (in-memory cleanup): one cap per (node pair, kind), first in file order keeps its
        # name and nodes, the value is summed in file order; the merged caps keep the first one's position in the list
        lo, hi = np.minimum(n1, n2), np.maximum(n1, n2)
        o3 = np.lexsort((idx, cpl, hi, lo))
        k = np.stack([lo[o3], hi[o3], cpl[o3].astype(np.int32)], axis=1) if ncap else np.zeros((0, 3), np.int32)
        brk = np.ones(ncap, bool)
        if ncap > 1:
            brk[1:] = np.any(k[1:] != k[:-1], axis=1)
        starts = np.flatnonzero(brk)
        first = o3[starts]
        val = np.frombuffer(self.c_val, dtype=np.float64)
        mval = val[first].copy()
        sizes = np.diff(np.append(starts, ncap))
        for g in np.flatnonzero(sizes > 1):              # rare: sum in file order, exactly as the cleanup does
            v = float(val[o3[starts[g]]])
            for j in o3[starts[g] + 1:starts[g] + sizes[g]]:
                v += float(val[j])
            mval[g] = v
        o4 = np.argsort(first, kind='stable')            # merged caps in list order (first appearance)
        self.m_first = first[o4]
        self.m_val = mval[o4]

    def net_nodes(self, k: int) -> List[str]:
        return [self.names[i] for i in self.node_ids[self.node_ptr[k]:self.node_ptr[k + 1]]]

    def net_caps(self, k: int) -> np.ndarray:
        return self.cap_ids[self.cap_ptr[k]:self.cap_ptr[k + 1]]

    def read_section(self, k: int, lines: Optional[dict] = None):
        """net k's section -> (nodes {name: Node} as the in-memory reader makes them, [R]); element line numbers
        into lines (if given)"""
        lm = self.layer_map
        net = self.nets[k]
        nodes: Dict[str, Node] = {}
        res: List[Res] = []
        with open(self.path, 'rb') as f:
            f.seek(self.net_off[k])
            data = f.read(self.net_end[k] - self.net_off[k])
        import io
        for _, lno, line in _logical(io.BytesIO(data), self.net_line[k]):
            if _pis(line):
                body = line[line.index('(') + 1:line.rindex(')')].split()
                node = body[0] = _I(body[0])
                if self.node_net[self.nid[node]] != k or node in nodes:
                    continue
                if _pis(line) == 'P':
                    xy = (float(body[3]), float(body[4])) if len(body) >= 5 else None
                    nodes[node] = Node(node, net, 'port', xy)
                elif _pis(line) == 'I':
                    xy = (float(body[5]), float(body[6])) if len(body) >= 7 else None
                    nodes[node] = Node(node, net, 'devterm', xy, _I(body[1]), _I(body[2]))
                else:
                    xy = (float(body[1]), float(body[2])) if len(body) >= 3 else None
                    nodes[node] = Node(node, net, 'sub', xy)
                continue
            if line[:1] not in ('R', 'r'):
                continue
            tok = line.split()
            meta = {_I(kk): (float(v) if kk in _BBOX else v) for kk, v in _ATTR.findall(line)}
            lvl = meta.pop('lvl', None)
            layer = lm.get(lvl, f'L{lvl}') if lvl is not None else 'VIA?'
            res.append(Res(tok[0], _I(tok[1]), _I(tok[2]), spice_value(tok[3]), layer, meta))
            if lines is not None:
                lines[tok[0]] = lno
            for n in tok[1:3]:
                if n not in nodes:
                    nodes[_I(n)] = Node(_I(n), net, 'sub')
        order = {n: i for i, n in enumerate(self.net_nodes(k))}       # the reader's order (creation order)
        return dict(sorted(nodes.items(), key=lambda kv: order.get(kv[0], 1 << 60))), res

    def read_res(self, k: int) -> List[Res]:
        return self.read_section(k)[1]


class StreamCircuit(Circuit):
    """the DSPF circuit as the rest of a block run sees it in stream mode: name, ports, nets, devices, net_of and
    stats from the index; no nodes / R / C in memory"""

    def __init__(self, ix: Index):
        super().__init__(name=ix.name, ports=list(ix.ports), ground=ix.ground, header=list(ix.header),
                         devices=ix.devices, nets={n: Net(n, ix.net_c[k]) for k, n in enumerate(ix.nets)})
        self._ix = ix

    def net_of(self, node):
        return self._ix.net_of(node)

    def stats(self):
        return self._ix.stats()

    # ---------------------------------------------------------------- explain / what-if: nets on demand
    def __getstate__(self):
        d = dict(self.__dict__)
        for k in ('nodes', 'res', 'caps', 'lines'):          # what focus() loaded: not saved
            d[k] = {} if k in ('nodes', 'lines') else []
        d.pop('_loaded', None); d.pop('_rows', None); d.pop('_dev_at', None); d.pop('_pg', None)
        return d

    def __setstate__(self, d):
        self.__dict__.update(d)

    @property
    def loaded(self) -> set:
        if getattr(self, '_loaded', None) is None:
            self._loaded, self._rows = set(), set()
        return self._loaded

    def dev_at(self) -> Dict[str, list]:
        if getattr(self, '_dev_at', None) is None:
            self._dev_at = defaultdict(list)
            for d in self.devices:
                for n in d.terms.values():
                    self._dev_at[n].append(d)
        return self._dev_at

    def focus(self, nets) -> List[str]:
        """load these nets from the DSPF (their nodes, R, every C on their nodes, element line numbers) into this
        circuit's nodes / res / caps / lines, added to what is loaded already. Unknown names are skipped.
        -> the nets newly loaded"""
        ix = self._ix
        new = []
        for net in nets:
            k = ix.net_idx.get(net)
            if k is None:
                up = {n.upper(): j for j, n in enumerate(ix.nets)} if not hasattr(self, '_up') else self._up
                self._up = up
                k = up.get(str(net).upper())
            if k is None or ix.nets[k] in self.loaded:
                continue
            self.loaded.add(ix.nets[k])
            new.append(ix.nets[k])
            nodes, res = ix.read_section(k, self.lines)
            for n, nd in nodes.items():
                if not isinstance(self.nodes.get(n), Node) or self.nodes[n].kind == 'sub' and nd.kind != 'sub':
                    self.nodes[n] = nd
            self.nets[ix.nets[k]].nodes = list(nodes)
            self.res += res
            for i in ix.net_caps(k).tolist():
                if i in self._rows:
                    continue
                self._rows.add(i)
                c = ix.cap(i)
                self.caps.append(c)
                self.lines[c.name] = ix.c_line[i]
                for x in (c.n1, c.n2) if c.coupling else (c.n1,):
                    if x not in self.nodes and ix.net_of(x) and x not in ix.net_idx:
                        self.nodes[x] = Node(x, ix.net_of(x), 'sub')     # the other net's end (net known)
        if new:
            self._pg = None
        return new

    def polygon(self) -> Circuit:
        """the polygon level of the loaded nets, as the streaming build wrote it (same names and values): each
        loaded net and every net coupled to it built with poly_net, the coupling caps between them with cross_cc"""
        if getattr(self, '_pg', None) is not None:
            return self._pg
        ix = self._ix
        focus = [ix.net_idx[n] for n in sorted(self.loaded)]
        neigh = set()
        nna = np.array(ix.node_net, dtype=np.int32)
        for k in focus:
            rows = ix.net_caps(k)
            for i in rows.tolist():
                if ix.c_cpl[i]:
                    for x in (ix.c_n1[i], ix.c_n2[i]):
                        if nna[x] >= 0 and nna[x] != k:
                            neigh.add(int(nna[x]))
        neigh -= set(focus)
        out = Circuit(name=ix.name, ports=list(ix.ports), ground=ix.ground, header=list(ix.header),
                      devices=ix.devices, nets={n: Net(n, ix.net_c[j]) for j, n in enumerate(ix.nets)})
        st_row, st_end, st_node, st_val, sprov = [], [], [], [], {}
        for k in focus + sorted(neigh):
            nodes, res = ix.read_section(k)
            crow = ix.net_caps(k).tolist()
            caps = [ix.cap(i) for i in crow]
            nl = ix.net_nodes(k)                           # the build's node list and order
            pg, stubs = poly_net(ix, k, nl, res, caps, crow, net_devices(nl, self.dev_at()))
            for row, end, node, v, pv in stubs:
                st_row.append(row); st_end.append(end); st_node.append(ix.nid[node]); st_val.append(v)
            if k in neigh:
                for n in pg.nodes:
                    out.nodes.setdefault(n, Node(n, ix.nets[k], 'sub'))
                continue
            for n in pg.nodes:                               # the reader's attributes (kind, position, device)
                out.nodes[n] = nodes.get(n) or Node(n, ix.nets[k], 'sub')
            out.nets[ix.nets[k]].nodes = list(pg.nodes)
            out.res += pg.res
            out.caps += pg.caps
            out.prov.update(pg.prov)
        fset = set(focus)
        for name, a, b, v, row in cross_cc(ix, st_row, st_end, st_node, st_val, sprov):
            if ix.node_net[a] not in fset and ix.node_net[b] not in fset:
                continue
            x = ix.c_x[row]
            out.caps.append(Cap(name, ix.names[a], ix.names[b], v, ix.layer_sets[ix.c_lay[row]],
                                None if x != x else (x, ix.c_y[row]), True))
            out.prov[name] = sprov[name]
        out.header.append('polygon level: one R per layer shape (series same-layer runs, parallel via arrays); '
                          'caps moved to shape ends by position')
        self._pg = out
        return out


def plain(ck: Circuit) -> Circuit:
    """a plain Circuit of what a stream circuit has loaded (safe to deepcopy / change: no index inside)"""
    return Circuit(name=ck.name, ports=list(ck.ports), nets=dict(ck.nets), nodes=dict(ck.nodes), res=list(ck.res),
                   caps=list(ck.caps), devices=ck.devices, ground=ck.ground, header=list(ck.header),
                   lines=dict(ck.lines), prov=dict(ck.prov))


def nets_of_tokens(ix: 'Index', tokens, cinfo=None) -> List[str]:
    """nets named by what-if / insert tokens: node names, net names, INST.PIN (CDL), element names
    (R_<net>_..., Cg_<net>_..., Cc_<net>__<net>_..., the reduced C_<node>)"""
    safe = {}
    for n in ix.nets:
        safe.setdefault(_safe(n), n)
    out = []
    for t in tokens:
        t = str(t)
        net = ix.net_of(t)
        if net is None and '.' in t and cinfo is not None:
            inst, pin = t.rsplit('.', 1)
            net = (getattr(cinfo, 'inst_pins', {}).get(inst.upper()) or {}).get(pin.upper())
            net = ix.net_of(net) or (net if net in ix.net_idx else None) if net else None
        if net is None:
            body = re.sub(r'^(R|Cg|Cc|Cs|C)_', '', t)
            hits = [v for k, v in safe.items() if body == k or body.startswith(k + '_')]
            net = max(hits, key=len) if hits else None
            if t.startswith(('Cc_', 'Cs_')) and '__' in body:
                hits2 = [v for k, v in safe.items() if body.split('__', 1)[1] == k
                         or body.split('__', 1)[1].startswith(k + '_')]
                if hits2:
                    out.append(max(hits2, key=len))
        if net and net not in out:
            out.append(net)
    return out


def write_polygon_variant(base_file, ck: Circuit, orig: Circuit, path) -> Path:
    """what-if on the polygon level in stream mode: the polygon netlist written by the run, with the changes of ck
    (a changed copy of orig, the polygon level of the loaded nets): changed values / ends, MOSFET parameters,
    elements added (inserts) before .ends. Line by line: the netlist is never in memory."""
    before = {e.name: (e.n1, e.n2, e.value) for e in list(orig.res) + list(orig.caps)}
    chg, add = {}, []
    for e in list(ck.res) + list(ck.caps):
        b = before.get(e.name)
        if b is None:
            add.append(e)
        elif b != (e.n1, e.n2, e.value):
            chg[e.name] = e
    p0 = {d.name: d.params for d in orig.devices}
    dchg = {d.name: d for d in ck.devices if d.params != p0.get(d.name)}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    seen = set()
    with open(base_file) as fi, open(path, 'w') as fo:
        for ln in fi:
            tok = ln.split(None, 1)
            t0 = tok[0] if tok else ''
            if t0 in chg:
                e = chg[t0]
                rest = ln.split(' $ ', 1)
                fo.write(f'{e.name} {e.n1} {e.n2} {_fmt(e.value)}' + (f' $ {rest[1]}' if len(rest) > 1 else '\n'))
                seen.add(t0)
                continue
            if t0 in dchg:
                d = dchg[t0]
                t = d.terms
                params = ' '.join(f'{k}={v}' for k, v in d.params.items())
                fo.write(f'{d.name} {t["d"]} {t["g"]} {t["s"]} {t["b"]} {d.model} {params}'.rstrip() + '\n')
                seen.add(t0)
                continue
            if t0.lower() == '.ends' and add:
                fo.write('* whatif inserts\n')
                for e in add:
                    fo.write(f'{e.name} {e.n1} {e.n2} {_fmt(e.value)} $ insert\n')
                add = []
            fo.write(ln)
    miss = (set(chg) | set(dchg)) - seen
    if miss:
        raise SystemExit(f'what-if (stream): element(s) not found in the polygon netlist {base_file}: '
                         f'{", ".join(sorted(miss)[:5])}')
    return path


class _Cc:
    __slots__ = ('name', 'n1', 'n2', 'value')

    def __init__(self, name, n1, n2, value):
        self.name, self.n1, self.n2, self.value = name, n1, n2, value


class _KeptCc:
    """the coupling caps kept explicit, as netblock.compact's cc_keep: merged (lossless), in list order"""

    def __init__(self, ix: Index, rows: np.ndarray, vals: np.ndarray):
        self.ix, self.rows, self.vals = ix, rows, vals

    def __iter__(self):
        ix = self.ix
        for i, v in zip(self.rows.tolist(), self.vals.tolist()):
            yield _Cc(ix.cap_name(i), ix.names[ix.c_n1[i]], ix.names[ix.c_n2[i]], v)


def _fmt(v: float) -> str:
    return f'{v:.6g}'


def _cap_line(name, n1, n2, v, layers, xy) -> str:
    bits = []
    if layers:
        bits.append('/'.join(layers))
    if xy:
        bits.append(f'@({xy[0]:.3f},{xy[1]:.3f})')
    return f'{name} {n1} {n2} {_fmt(v)}' + ((' $ ' + ' '.join(bits)) if bits else '')


def _safe(s: str) -> str:
    return netblock._safe(s)


def net_devices(nodes, dev_at) -> List[Device]:
    devs, seen = [], set()
    for n in nodes:
        for d in dev_at.get(n, ()):
            if id(d) not in seen:
                seen.add(id(d)); devs.append(d)
    return devs


def poly_net(ix: 'Index', k: int, nodes, res, caps, crow, devs):
    """polygon level of net k alone (polygon.build on the net's R and every C on its nodes; a coupling cap to another
    net keeps a unique stand-in for its other end) -> (pg, stubs). pg.caps = the net's own caps (ground, coupling
    inside the net), named per net in build order (Cg_<net>_<j> / Cc_<net>_<j>, with their provenance);
    stubs = [(cap row, end 1|2 of the original cap, node, farad, provenance)] = this net's end of each coupling cap
    to another net, as the shares polygon.build moved to this net's nodes. Used by the streaming build and by
    explain / what-if on demand: the same names and values either way."""
    net = ix.nets[k]
    nn, n1a, n2a = ix.node_net, ix.c_n1, ix.c_n2
    pcs = []
    for c, i in zip(caps, crow):
        if c.coupling and not (nn[n1a[i]] == k and nn[n2a[i]] == k):
            if nn[n1a[i]] == k:
                pcs.append(Cap(c.name, c.n1, f'\x00{i}', c.value, c.layers, c.xy, True))
            else:
                pcs.append(Cap(c.name, f'\x00{i}', c.n2, c.value, c.layers, c.xy, True))
        else:
            pcs.append(c)
    psub = Circuit(name=ix.name, ports=ix.ports, nets={net: Net(net, ix.net_c[k], list(nodes))},
                   nodes={n: Node(n, net) for n in nodes}, res=res, caps=pcs, devices=devs, ground=ix.ground)
    pg = polygon.build(psub)
    own, stubs, prov = [], [], {}
    sn = _safe(net)
    for r in pg.res:
        prov[r.name] = pg.prov.get(r.name, [])
    for c in pg.caps:
        stub = c.n1 if c.n1.startswith('\x00') else c.n2 if c.n2.startswith('\x00') else None
        if stub is None:
            old = c.name
            c.name = f'Cc_{sn}_{len(own)}' if c.coupling else f'Cg_{sn}_{len(own)}'
            prov[c.name] = pg.prov.get(old, [])
            own.append(c)
            continue
        row = int(stub[1:])
        stubs.append((row, 1 if nn[n1a[row]] == k else 2, c.n2 if stub == c.n1 else c.n1, c.value,
                      pg.prov.get(c.name, [])))
    pg.caps, pg.prov = own, prov
    return pg, stubs


def cross_cc(ix: 'Index', st_row, st_end, st_node, st_val, prov=None):
    """coupling caps between two nets from both nets' stubs (poly_net): each original cap's share at node a (end 1)
    x share at node b (end 2) / its value, summed per node pair. Names Cc_<net A>__<net B>_<j> (nets in name order,
    j = order of the pair's first original cap in the DSPF): the same for the whole netlist and for a few nets.
    yields (name, node id A, node id B, farad, first original cap row), in file order (+ provenance per name in
    prov, if given); a generator: nothing is kept per cap"""
    def _np(x, dt):
        return np.frombuffer(x, dtype=dt) if isinstance(x, array) else np.asarray(x, dtype=dt)
    rows = _np(st_row, np.int64)
    if not len(rows):
        return
    ends = _np(st_end, np.int8)
    o = np.lexsort((ends, rows))
    rows_s, ends_s = rows[o], ends[o]
    nodes_s = _np(st_node, np.int32)[o]
    vals_s = _np(st_val, np.float64)[o]
    del o
    val = np.frombuffer(ix.c_val, dtype=np.float64)
    # per original cap (a group of stubs, ends sorted): every end-1 share x every end-2 share, a-major, as
    #   for a, va in end 1: for b, vb in end 2: (a, b, va * vb / v, row)
    g0 = np.flatnonzero(np.r_[True, rows_s[1:] != rows_s[:-1]])
    n1 = np.add.reduceat((ends_s == 1).astype(np.int64), g0)
    n2 = np.add.reduceat((ends_s == 2).astype(np.int64), g0)
    s1 = g0 + np.add.reduceat((ends_s < 1).astype(np.int64), g0)
    s2 = g0 + np.add.reduceat((ends_s < 2).astype(np.int64), g0)
    grow = rows_s[g0]
    gv = val[grow]
    ok = (n1 > 0) & (n2 > 0) & (gv != 0)        # else one end not built (its net not loaded / unknown)
    n1, n2, s1, s2, grow, gv = n1[ok], n2[ok], s1[ok], s2[ok], grow[ok], gv[ok]
    del g0, ok, rows_s, ends_s
    npair = n1 * n2
    total = int(npair.sum())
    if not total:
        return
    gi = np.repeat(np.arange(len(npair), dtype=np.int64), npair)
    k = np.arange(total, dtype=np.int64) - np.repeat(np.cumsum(npair) - npair, npair)
    ai = s1[gi] + k // n2[gi]
    bi = s2[gi] + k % n2[gi]
    del k
    A = nodes_s[ai]
    B = nodes_s[bi]
    V = vals_s[ai] * vals_s[bi] / gv[gi]
    R_ = grow[gi]
    del ai, bi, gi, nodes_s, vals_s
    nn = np.array(ix.node_net, dtype=np.int32)
    rank = getattr(ix, '_net_rank', None)
    if rank is None:
        rank = ix._net_rank = np.argsort(np.argsort(np.array(ix.nets, dtype=object)))
    swap = rank[nn[A]] > rank[nn[B]]                    # first node = the node of the net first by name
    A, B = np.where(swap, B, A), np.where(swap, A, B)
    del swap
    o = np.lexsort((R_, B, A))
    A = A[o]                                            # one at a time: the unsorted one is freed at once
    B = B[o]
    R_ = R_[o]
    V = V[o]
    del o
    st = np.flatnonzero(np.r_[True, (A[1:] != A[:-1]) | (B[1:] != B[:-1])])
    gA, gB = A[st], B[st]
    gsum = np.add.reduceat(V, st)
    gmin = np.minimum.reduceat(R_, st)
    ra, rb = rank[nn[gA]], rank[nn[gB]]
    o2 = np.lexsort((gB, gA, gmin, rb, ra))           # per net pair, by the first original cap
    bnd = np.append(st, len(A))
    if prov is None:                                    # the per-pair arrays are only needed for provenance
        del A, B, R_, V
    last, j = None, 0
    for g in (g for c0 in range(0, len(o2), 65536) for g in o2[c0:c0 + 65536].tolist()):
        pair = (int(ra[g]), int(rb[g]))
        j = j + 1 if pair == last else 0
        last = pair
        a_, b_ = int(gA[g]), int(gB[g])
        name = f'Cc_{_safe(ix.nets[nn[a_]])}__{_safe(ix.nets[nn[b_]])}_{j}'
        if prov is not None:
            w: Dict[str, float] = {}
            for q in range(int(bnd[g]), int(bnd[g + 1])):
                nm = ix.cap_name(int(R_[q]))
                w[nm] = w.get(nm, 0.0) + float(V[q])
            prov[name] = list(w.items())
        yield name, a_, b_, float(gsum[g]), int(gmin[g])


def _total_c(ix, mf, mcpl, ka, kb, n1a, n2a) -> Dict[str, float]:
    """total C per net over the merged caps (end 1, and end 2 of a coupling cap), as the loop
        for each merged cap i in list order: tot[net(end 1)] += v; if coupling: tot[net(end 2)] += v
    with bit-identical sums: bincount adds in array order, the two ends interleaved as in that loop; an end that is
    not on a net counts under its own name (a separate key, in a small loop of its own, same order)"""
    n = len(mf)
    v = ix.m_val
    idx = np.empty(2 * n, np.int64)
    idx[0::2], idx[1::2] = ka, kb
    val = np.empty(2 * n, np.float64)
    val[0::2], val[1::2] = v, v
    use = np.ones(2 * n, bool)
    use[1::2] = mcpl
    on_net = use & (idx >= 0)
    sums = np.bincount(idx[on_net], weights=val[on_net], minlength=len(ix.nets))
    seen = np.zeros(len(ix.nets), bool)
    seen[idx[on_net]] = True
    tot: Dict[str, float] = {ix.nets[j]: float(sums[j]) for j in np.flatnonzero(seen).tolist()}
    off = np.flatnonzero(use & (idx < 0))                  # ends not on a net: by name, in order
    ends = np.empty(2 * n, np.int64)
    ends[0::2], ends[1::2] = n1a[mf], n2a[mf]
    for q in off.tolist():
        nm = ix.names[int(ends[q])]
        tot[nm] = tot.get(nm, 0.0) + float(val[q])
    return tot


class _Prep:
    """what the reduced level of every net needs from the others, built once from the index (block_netlists and
    provenance_for): terminal roles, supplies, the kept coupling caps (merged, list order), total C per net"""

    def __init__(self, ix: 'Index', ckt: 'StreamCircuit', cfg: dict):
        from .block import spice_r
        self.ix, self.cfg = ix, cfg
        self.tols = [float(x) for x in cfg['reduce']['tol']]
        sup = netblock.supply_nets(ckt, cfg['supplies'] or None)
        self.lim = lim = netblock.limits(cfg, sorted(sup))
        self.keep_cc = bool(cfg['reduce']['coupling']['explicit_between_toggling'])
        self.lossless_on = bool(cfg['reduce']['lossless'])
        self.provenance = bool(cfg['reduce'].get('provenance', True))
        self.r_floor = spice_r(cfg)
        names, nets = ix.names, ix.nets
        self.tog = set(nets)                               # block mode: every net toggles
        self.supn = netblock.supply_nets(ckt, lim['supplies'])
        self.ports = set(ix.ports)
        self.path_devices = {d.name for d in ix.devices}
        self.term_role: Dict[str, list] = defaultdict(list)
        self.dev_at: Dict[str, list] = defaultdict(list)  # node -> devices with a terminal on it
        for d in ix.devices:
            for role, n in d.terms.items():
                self.term_role[n].append((d.name, role))
                self.dev_at[n].append(d)
        # kept coupling caps (merged), in list order; their end nodes (node maps kept only for those)
        mf = ix.m_first
        n1a = np.frombuffer(ix.c_n1, dtype=np.int32)
        n2a = np.frombuffer(ix.c_n2, dtype=np.int32)
        cpl = np.frombuffer(ix.c_cpl, dtype=np.int8).astype(bool)
        nna = np.array(ix.node_net, dtype=np.int32)        # a copy: the name table may still grow

        def net_name_arr(ids):
            """net index per name id; a name that is not a node but is a net name counts as that net (net_of)"""
            k = nna[ids].copy()
            for j in np.flatnonzero(k < 0):
                k[j] = ix.net_idx.get(names[ids[j]], -1)
            return k
        mcpl = cpl[mf]
        ka = net_name_arr(n1a[mf]) if len(mf) else np.zeros(0, np.int32)
        kb = net_name_arr(n2a[mf]) if len(mf) else np.zeros(0, np.int32)
        kept_mask = mcpl & (ka >= 0) & (kb >= 0) & (ka != kb) & self.keep_cc
        self.kept_rows, self.kept_vals = mf[kept_mask], ix.m_val[kept_mask]
        self.kept_ka, self.kept_kb = ka[kept_mask], kb[kept_mask]
        self.cc_end = np.zeros(len(names), bool)
        self.cc_end[n1a[self.kept_rows]] = True
        self.cc_end[n2a[self.kept_rows]] = True
        self_mask = mcpl & (ka >= 0) & (ka == kb)          # same-net coupling: kept between compact nodes
        self.self_rows, self.self_vals, self.self_k = mf[self_mask], ix.m_val[self_mask], ka[self_mask]
        self.cc_end[n1a[self.self_rows]] = True
        self.cc_end[n2a[self.self_rows]] = True
        # total C per net (ckt.total_cap() of the cleaned circuit), for coupling placement auto
        self.tot: Dict[str, float] = {}
        if lim['cc_placement'] == 'auto':
            self.tot = _total_c(ix, mf, mcpl, ka, kb, n1a, n2a)

    def net_inputs(self, k: int):
        """-> (nodes, R, C, C rows, devices) of net k, read from its DSPF section"""
        ix = self.ix
        nodes = ix.net_nodes(k)
        res = ix.read_res(k)
        crow = ix.net_caps(k).tolist()
        devs, seen = [], set()
        for n in nodes:
            for d in self.dev_at.get(n, ()):
                if id(d) not in seen:
                    seen.add(id(d)); devs.append(d)
        return nodes, res, [ix.cap(i) for i in crow], crow, devs

    def reduce_one(self, k: int, nodes, res, caps, crow, devs, accs, reps) -> None:
        """the reduced level of net k, every tol (netblock.reduce_net on the cleaned one-net circuit)"""
        ix, cfg, lim = self.ix, self.cfg, self.lim
        net = ix.nets[k]
        nodeobj = {n: Node(n, net) for n in nodes}
        sub = Circuit(name=ix.name, ports=ix.ports, nets={net: Net(net, ix.net_c[k], list(nodes))}, nodes=nodeobj,
                      res=res, caps=caps, devices=devs, ground=ix.ground)
        clean = lossless.cleanup(sub) if self.lossless_on else sub
        cnodes = [n for n in clean.nodes if clean.nodes[n].net == net]
        # ground C per node as compact() computes it from the cleaned circuit (parallel C merged)
        gcap: Dict[str, float] = defaultdict(float)
        gsrc: Dict[str, list] = defaultdict(list)
        groups: Dict[tuple, list] = {}
        for c, i in zip(caps, crow):
            key = (tuple(sorted((c.n1, c.n2))), c.coupling)
            if self.lossless_on and key in groups:
                groups[key][1] += c.value
            else:
                groups[key if self.lossless_on else (key, i)] = [c, c.value]
        for c, v in groups.values():
            if not c.coupling:
                gcap[c.n1] += v
                gsrc[c.n1].append((c.name, v))
                continue
            a, b = ix.net_of(c.n1), ix.net_of(c.n2)
            if a == b:                                    # same-net coupling: dropped, as netblock.compact
                continue
            if self.keep_cc and a in self.tog and b in self.tog:
                continue
            gcap[c.n1] += v
            gcap[c.n2] += v
            gsrc[c.n1].append((c.name, v))
            gsrc[c.n2].append((c.name, v))
        for tol in accs:
            acc = accs[tol]
            netblock.reduce_net(acc, net, cnodes, clean.res, gcap, gsrc, self.term_role, self.ports, self.supn,
                                self.path_devices, tol, self.r_floor, lim['max_net_nodes'], lim['max_leaves'],
                                reps[tol])
            for n in cnodes:                              # node maps: only the coupling ends and device terminals
                i = ix.nid.get(n)
                if i is None or not self.cc_end[i]:
                    acc.cmap.pop(n, None)
                if n not in self.term_role:
                    acc.rename.pop(n, None)


class ProvBuilder:
    """the provenance entry of the reduced level (as netblock.assemble writes it with reduce.provenance on), built
    for asked nets only: their R and C, and the coupling caps with one end on them. The nets and their coupling
    neighbours are reduced again (the same code as the build, per net; each net once per builder), the coupling
    caps limited to those touching the asked nets: each entry depends only on its own net / net pair, so it equals
    the full run's."""

    def __init__(self, pr: '_Prep', tol: float):
        self.pr, self.tol = pr, tol
        self.acc = netblock.NetAcc({}, {}, [], defaultdict(float), {}, defaultdict(list), {})   # node maps kept
        self.done: set = set()                             # net indices reduced
        nn = len(pr.ix.nets)
        # kept coupling caps per net, either end (row indices into pr.kept_*, by net index)
        self._sides = []
        for ks in (pr.kept_ka, pr.kept_kb):
            o = np.argsort(ks, kind='stable')
            self._sides.append((o, np.searchsorted(ks[o], np.arange(nn + 1))))

    def for_nets(self, nets, partners=None) -> dict:
        """partners None: the coupling entries of every pair with one net in `nets` (the neighbours are reduced
        too); partners = nets: only the pairs between `nets` and `partners` + `nets` (no other net is reduced;
        explain loads both nets of a coupling element before it asks). The R and C entries are those of the nets
        reduced in this call."""
        pr, ix = self.pr, self.pr.ix
        want = {ix.net_idx[n] for n in nets if n in ix.net_idx}
        if not want:
            return dict(net='__provenance__', kind='provenance', R={}, C={}, Cc={})
        inP = None
        if partners is not None:
            inP = np.zeros(len(ix.nets), bool)
            inP[sorted(want | {ix.net_idx[n] for n in partners if n in ix.net_idx})] = True
        parts = []
        for (o, ptr), other in zip(self._sides, (pr.kept_kb, pr.kept_ka)):
            for k in want:
                r = o[ptr[k]:ptr[k + 1]]
                parts.append(r if inP is None else r[inP[other[r]]])
        touch = np.unique(np.concatenate(parts)) if parts else np.zeros(0, np.int64)   # list order
        todo = want | set(pr.kept_ka[touch].tolist()) | set(pr.kept_kb[touch].tolist())
        new = netblock.NetAcc(self.acc.rename, self.acc.cmap, [], defaultdict(float), {}, defaultdict(list), {})
        rep: list = []
        for k in sorted(todo - self.done, key=lambda j: ix.nets[j]):
            nodes, res, caps, crow, devs = pr.net_inputs(k)
            if nodes:
                pr.reduce_one(k, nodes, res, caps, crow, devs, {self.tol: new}, {self.tol: rep})
            self.done.add(k)
        # provenance only: no reduced R / C / nodes to assemble; R / C entries: the nets reduced now
        sub = netblock.NetAcc(self.acc.rename, self.acc.cmap, [], defaultdict(float), {}, new.prov_c, new.prov_r)
        base = Circuit(name=ix.name, ports=list(ix.ports),
                       nets={ix.nets[j]: Net(ix.nets[j], ix.net_c[j]) for j in todo}, devices=[], ground=ix.ground)
        rep2: list = []
        sm = np.isin(pr.self_k, np.array(sorted(todo), dtype=pr.self_k.dtype)) if len(pr.self_k) else \
            np.zeros(0, bool)
        netblock.assemble(base, sub, _KeptCc(ix, pr.kept_rows[touch], pr.kept_vals[touch]), ix.net_of,
                          lambda: pr.tot, self.tol, rep2, pr.lim['cc_placement'], pr.lim['cc_share'], provenance=True,
                          self_cc=_KeptCc(ix, pr.self_rows[sm], pr.self_vals[sm]))
        return next(b for b in rep2 if b.get('kind') == 'provenance')


def provenance_for(pr: '_Prep', tol: float, nets) -> dict:
    """one-off ProvBuilder(pr, tol).for_nets(nets)"""
    return ProvBuilder(pr, tol).for_nets(nets)


_W = None                                                 # (prep, polygon on) for the pass-2 worker processes


def _mem_available() -> int:
    """bytes of memory available now (Linux /proc/meminfo MemAvailable); 0 if unknown"""
    try:
        with open('/proc/meminfo') as f:
            for ln in f:
                if ln.startswith('MemAvailable:'):
                    return int(ln.split()[1]) * 1024
    except OSError:
        pass
    return 0


def _cores() -> int:
    try:
        return len(os.sched_getaffinity(0))                # the cores this process may use
    except (AttributeError, OSError):
        return os.cpu_count() or 1


# measured on the MAC array (2x2 .. 16x16, 1 process): build peak ~4x the DSPF; each pass-2 worker ~0.65x more
MAIN_PER_BYTE, WORKER_PER_BYTE = 4.0, 0.65


MEMORY_PER_BYTE = 14.0     # the memory engine (whole DSPF parsed): ~9x on MAC 4x4, > 13.5x on 8x8 (out of memory)
BASE_BYTES = 100e6         # the interpreter, numpy and the tool itself


def plan(cfg: dict, avail: Optional[int] = None, cores: Optional[int] = None) -> dict:
    """what this machine will do with this config, before the run: engine, provenance, processes, the estimated
    peak memory (the factors above: rough, on the safe side; MAC 16x16 stream, 1 process: 6.8 GB estimated, 5.9 GB
    measured) against the memory available now.
    -> {engine, provenance, jobs, dspf, avail, cores, peak, fits}"""
    r = cfg['reduce']
    eng, prov = r.get('engine', 'memory'), r.get('provenance', True)
    if eng == 'auto' or prov == 'auto':
        from .config import resolve_engine
        eng, prov = resolve_engine(cfg)
    try:
        size = Path(cfg['input']['netlist']).stat().st_size
    except (OSError, TypeError, KeyError):
        size = 0
    avail = _mem_available() if avail is None else avail
    cores = _cores() if cores is None else cores
    if eng == 'stream':
        jobs = _jobs(cfg, 10 ** 9, size, avail, cores) if cfg.get('mode') == 'block' else 1
        peak = BASE_BYTES + (MAIN_PER_BYTE + (WORKER_PER_BYTE * jobs if jobs > 1 else 0.0)) * size
    else:
        jobs, peak = 1, BASE_BYTES + MEMORY_PER_BYTE * size
    return dict(engine=eng, provenance=bool(prov), jobs=jobs, dspf=size, avail=avail, cores=cores, peak=peak,
                fits=not avail or peak <= avail)


def plan_lines(p: dict) -> Tuple[str, Optional[str]]:
    """(the plan in one line, a warning when the estimated peak does not fit in the memory available now)"""
    g = lambda b: f'{b / 1e9:.2f} GB' if b >= 1e9 else f'{b / 1e6:.0f} MB'
    line = (f"reduce.engine {p['engine']}, provenance {'stored' if p['provenance'] else 'not stored'}, "
            f"{p['jobs']} process{'es' if p['jobs'] > 1 else ''}: DSPF {g(p['dspf'])}, estimated peak {g(p['peak'])}; "
            f"this machine {p['cores']} cores, {g(p['avail']) if p['avail'] else 'unknown memory'} available")
    if p['fits']:
        return line, None
    adv = ('reduce.engine: stream with provenance: false (about '
           f"{g(BASE_BYTES + MAIN_PER_BYTE * p['dspf'])} with 1 process)" if p['engine'] != 'stream' else
           'reduce.provenance: false, reduce.jobs: 1, or a machine with more memory')
    return line, (f"estimated peak {g(p['peak'])} is more than the {g(p['avail'])} available now: the run may swap "
                  f'or be stopped (out of memory). Try {adv}')


def _jobs(cfg: dict, n: int, dspf_bytes: int = 0, avail: Optional[int] = None, cores: Optional[int] = None) -> int:
    """worker processes for pass 2. reduce.jobs as given; auto = as many as the cores (the parent only merges)
    and the memory left after the build itself allow: (available - 4x DSPF) / (0.65x DSPF) workers.
    1 below 200 nets. Any value gives the same netlists (the nets are merged in name order)."""
    j = cfg['reduce'].get('jobs', 'auto')
    if j not in (None, 'auto'):
        return max(1, int(j))
    if n < 200:
        return 1
    by_cpu = _cores() if cores is None else cores
    avail = _mem_available() if avail is None else avail
    if not dspf_bytes or not avail:
        return min(by_cpu, 4)                           # unknown: the old default
    spare = avail - BASE_BYTES - MAIN_PER_BYTE * dspf_bytes   # the same budget as plan()
    by_mem = int(spare // (WORKER_PER_BYTE * dspf_bytes)) if spare > 0 else 1
    return max(1, min(by_cpu, by_mem))


def _chunks(ix, order, jobs):
    """the nets in name order, cut into runs of about the same number of nodes (~16 per process)"""
    cnt = np.bincount(np.asarray([x for x in ix.node_net if x >= 0], dtype=np.int64), minlength=len(ix.nets))
    target = max(1, int(cnt.sum()) // (16 * jobs))
    cur, size = [], 0
    for k in order:
        cur.append(k)
        size += int(cnt[k]) + 1
        if size >= target:
            yield cur
            cur, size = [], 0
    if cur:
        yield cur


def _pass2_nets(pr, ks, do_poly, accs, reps, pbody, pcaps, put_stubs, pstat):
    """pass 2 on the nets ks (in this order): the reduced level of each (into accs / reps) and its polygon
    (R and own C lines written to pbody / pcaps, coupling stubs to put_stubs)"""
    ix = pr.ix
    for k in ks:
        nodes, res, caps, crow, devs = pr.net_inputs(k)
        if nodes:
            pr.reduce_one(k, nodes, res, caps, crow, devs, accs, reps)
            if not pr.provenance:                         # reduce.provenance false: explain rebuilds it per net
                for acc in accs.values():
                    acc.prov_c.clear()
                    acc.prov_r.clear()
        if do_poly and nodes:
            pg, stubs = poly_net(ix, k, nodes, res, caps, crow, devs)
            pstat['nodes'] += len(pg.nodes)
            for r in pg.res:
                c_ = f' $ {r.layer}' + (f' {r.meta["note"]}' if 'note' in r.meta else '')
                pbody.write(f'{r.name} {r.n1} {r.n2} {_fmt(r.value)}{c_}\n')
                pstat['R'] += 1
            for c in pg.caps:
                pcaps.write(_cap_line(c.name, c.n1, c.n2, c.value, c.layers, c.xy) + '\n')
                pstat['C'] += 1
                pstat['Cc'] += bool(c.coupling)
            put_stubs([(t[0], t[1], t[2], t[3]) for t in stubs])


def _pass2_chunk(ks):
    """a worker: pass 2 on a chunk of nets, everything returned (node names, not ids: the parent numbers them)"""
    import io
    pr, do_poly = _W
    accs = {tol: netblock.NetAcc({}, {}, [], defaultdict(float), {}, defaultdict(list), {}) for tol in pr.tols}
    reps = {tol: [] for tol in pr.tols}
    body, caps, stubs = io.StringIO(), io.StringIO(), []
    st = dict(nodes=0, R=0, C=0, Cc=0)
    _pass2_nets(pr, ks, do_poly, accs, reps, body, caps, stubs.extend, st)
    return accs, reps, body.getvalue(), caps.getvalue(), stubs, st


def _merge_acc(dst, src):
    """add a chunk's NetAcc (its nets after dst's) as reduce_net would have built it in one pass"""
    dst.rename.update(src.rename)
    dst.cmap.update(src.cmap)
    dst.new_res.extend(src.new_res)
    for k, v in src.new_cap.items():
        dst.new_cap[k] += v
    dst.new_nodes.update(src.new_nodes)
    for k, v in src.prov_c.items():
        dst.prov_c[k].extend(v)
    dst.prov_r.update(src.prov_r)


def block_netlists(cfg: dict, out: Path, log=print):
    """block mode, reduce.engine stream: (dspf circuit stand-in, levels, notes) as block.main builds them"""
    from .block import spice_r
    LV = cfg['levels']
    t0 = time.time()
    ix = open_index(cfg)
    ckt = StreamCircuit(ix)
    top = ix.name
    log(f'read {Path(cfg["input"]["netlist"]).name}: {ix.stats()}  ({time.time() - t0:.1f}s, stream: pass 1)')
    log(f'block mode: whole netlist, testbench {Path(cfg["testbench"]).name}')
    for w in cfg.get('config_warnings') or []:
        log(f'warning: {w}')
    sup = netblock.supply_nets(ckt, cfg['supplies'] or None)
    levels: List[dict] = [dict(level='dspf', label='DSPF (full, the reference)', netlist=cfg['input']['netlist'],
                               ckt=ckt, sim=LV['dspf']['sim'])]
    do_poly = LV['polygon']['netlist'] or LV['polygon']['sim']
    T = time.time()
    pr = _Prep(ix, ckt, cfg)
    tols, lim, names, nets = pr.tols, pr.lim, ix.names, ix.nets
    prov_on = pr.provenance
    accs, reps = {}, {}
    for tol in tols:
        accs[tol] = netblock.NetAcc({}, {}, [], defaultdict(float), {}, defaultdict(list), {})
        reps[tol] = []
    # polygon: R lines and own C written as they come, coupling cap ends collected (cap row, end, node, value)
    tmp = tempfile.TemporaryDirectory(prefix='pexreduce_stream_')
    pbody = open(Path(tmp.name) / 'polygon_body.sp', 'w') if do_poly else None
    pcaps = open(Path(tmp.name) / 'polygon_caps.sp', 'w') if do_poly else None
    # the polygon's coupling stubs (cap row, end, node id, value) go to files net by net (no growing arrays)
    stub_files = [(Path(tmp.name) / f'stub_{nm}.bin', dt, tc) for nm, dt, tc in
                  (('row', np.int64, 'q'), ('end', np.int8, 'b'), ('node', np.int32, 'i'), ('val', np.float64, 'd'))]
    stub_fh = [open(f_, 'wb') for f_, _, _ in stub_files]
    pstat = dict(nodes=0, R=0, C=0, Cc=0)

    order = sorted(range(len(nets)), key=lambda j: nets[j])
    try:
        dspf_bytes = Path(cfg['input']['netlist']).stat().st_size
    except OSError:
        dspf_bytes = 0
    jobs = _jobs(cfg, len(order), dspf_bytes)

    def put_stubs(stubs):                                 # node ids given here, in net order (gid may add names)
        if stubs:
            cols = (array('q', [t[0] for t in stubs]), array('b', [t[1] for t in stubs]),
                    array('i', [ix.gid(t[2]) for t in stubs]), array('d', [t[3] for t in stubs]))
            for fh, col in zip(stub_fh, cols):
                col.tofile(fh)

    if jobs <= 1:
        _pass2_nets(pr, order, do_poly, accs, reps, pbody, pcaps, put_stubs, pstat)
    else:
        # the nets are independent: workers (fork: the index is shared) reduce chunks of nets, merged here in
        # net-name order, so every netlist is the same as from one process
        global _W
        _W = (pr, do_poly)
        try:
            import multiprocessing as mp
            with mp.get_context('fork').Pool(jobs) as pool:
                for c_acc, c_rep, c_body, c_caps, c_stubs, c_st in pool.imap(_pass2_chunk, _chunks(ix, order, jobs)):
                    for tol in tols:
                        _merge_acc(accs[tol], c_acc[tol])
                        reps[tol].extend(c_rep[tol])
                    if do_poly:
                        pbody.write(c_body)
                        pcaps.write(c_caps)
                        put_stubs(c_stubs)
                    for x in pstat:
                        pstat[x] += c_st[x]
        finally:
            _W = None
    log(f'   stream pass 2: {len(nets)} nets, {jobs} process{"es" if jobs > 1 else ""}  ({time.time() - T:.1f}s)')
    for fh in stub_fh:
        fh.close()

    # ---- reduced levels: assemble and write (as block.main)
    from .emit import spice
    notes: List[str] = []
    kept = _KeptCc(ix, pr.kept_rows, pr.kept_vals)
    # assemble() copies its base: a plain circuit (the stand-in's net_of / stats are the DSPF's)
    base = Circuit(name=top, ports=list(ix.ports), nets={n: Net(n, ix.net_c[j]) for j, n in enumerate(nets)},
                   devices=ix.devices, ground=ix.ground, header=list(ix.header))
    for tol in tols:
        T = time.time()
        rep = reps[tol]
        red = netblock.assemble(base, accs[tol], kept, ix.net_of, lambda: pr.tot, tol, rep, lim['cc_placement'],
                                lim['cc_share'], provenance=prov_on, self_cc=_KeptCc(ix, pr.self_rows, pr.self_vals))
        for b in rep:
            if b.get('kind') in ('kept', 'lumped') and b.get('note'):
                notes.append(f"tol {tol:g}: net {b.get('net')}: {b['note']}")
        f = spice.write(red, out / f'tol{tol:g}' / f'{top}_tol{tol:g}.sp', title=f'{top} reduced tol {tol:g} (block)')
        with open(out / f'tol{tol:g}' / 'blocks.json', 'w') as fj:      # written in pieces: same text, no copy
            json.dump(rep, fj, indent=1, default=str)
        levels.append(dict(level=f'tol{tol:g}', label=f'reduced tol {tol:g}', netlist=str(f), ckt=red,
                           sim=LV['reduced']['sim'], tol=tol, rep=rep))
        log(f'   tol {tol:<5g} {red.stats()}  ({time.time() - T:.1f}s)')
    del accs

    # ---- polygon: coupling caps between nets from both ends' shares, then the file
    if do_poly:
        T = time.time()
        pbody.close()
        st_row, st_end, st_node, st_val = (np.fromfile(f_, dtype=dt) for f_, dt, _ in stub_files)
        for name, a_, b_, v, row in cross_cc(ix, st_row, st_end, st_node, st_val):
            x = ix.c_x[row]
            pcaps.write(_cap_line(name, names[a_], names[b_], v, ix.layer_sets[ix.c_lay[row]],
                                  None if x != x else (x, ix.c_y[row])) + '\n')
            pstat['C'] += 1
            pstat['Cc'] += 1
        pcaps.close()
        path = out / 'polygon' / f'{top}_polygon.sp'
        path.parent.mkdir(parents=True, exist_ok=True)
        hdr = list(ix.header) + ['polygon level: one R per layer shape (series same-layer runs, parallel via arrays); '
                                 'caps moved to shape ends by position']
        stats = dict(nets=len(nets), nodes=pstat['nodes'], R=pstat['R'], C=pstat['C'], Cc=pstat['Cc'],
                     devices=len(ix.devices))
        with open(path, 'w') as fo:
            fo.write('\n'.join([f'* {top} polygon level (block)', *(f'* {h}' for h in hdr),
                                '* stats: ' + ' '.join(f'{kk}={v}' for kk, v in stats.items()), '']) + '\n')
            line = f'.subckt {top}'
            for p in ix.ports:
                if len(line) + len(p) > 100:
                    fo.write(line + '\n')
                    line = '+'
                line += ' ' + p
            fo.write(line + '\n')
            for part in ('polygon_body.sp', 'polygon_caps.sp'):
                with open(Path(tmp.name) / part) as fi:
                    for ln in fi:
                        fo.write(ln)
            for d in ix.devices:
                t = d.terms
                params = ' '.join(f'{kk}={v}' for kk, v in d.params.items())
                fo.write(f'{d.name} {t["d"]} {t["g"]} {t["s"]} {t["b"]} {d.model} {params}'.rstrip() + '\n')
            fo.write(f'.ends {top}\n')
        levels.insert(1, dict(level='polygon', label='polygon', netlist=str(path), ckt=None, sim=LV['polygon']['sim']))
        log(f'   polygon   {stats}  ({time.time() - T:.1f}s)')
    tmp.cleanup()
    return ckt, levels, notes, sup


# ====================================================================== shared: the index of a run's DSPF
def open_index(cfg: dict) -> 'Index':
    """pass 1 of the run's DSPF, with the profile's layer_names applied (as backends.read_netlist does)"""
    from . import backends as B
    ix = Index(cfg['input']['netlist']).scan()
    names = B.profile(cfg).layer_names
    if names:
        ix.layer_map = {k: names.get(v, v) for k, v in ix.layer_map.items()}
        ix.layer_sets = [tuple(names.get(x, x) for x in t) for t in ix.layer_sets]
    return ix


# ====================================================================== event mode (reduce.engine stream)
class _IdealWire(Circuit):
    """path.ideal_wire_with_map's circuit: the devices with every terminal on its R-connected representative; stats
    as the in-memory copy has them (its nodes / nets, no R / C)"""

    def stats(self):
        return dict(self._stats)


def ideal_wire(ix: 'Index') -> tuple:
    """path.ideal_wire_with_map without the circuit in memory: one pass over the DSPF, union-find over every R on
    node ids, in file order (R stays inside its net section: Index.scan checks it), node priority as transform's
    keep() (port / ground 3, device terminal 2, else 1; a node's kind = where the reader first meets it).
    -> (circuit of the devices, {net: representative node}), the same as the in-memory version"""
    import copy as _copy
    names, nid = ix.names, ix.nid
    n = len(names)
    parent = list(range(n))
    kind = bytearray(b'\x01') * n
    seen = bytearray(n)
    for p_ in list(ix.ports) + [ix.ground]:
        i = nid.get(p_)
        if i is not None:
            kind[i] = 3
    top = {nid[p_] for p_ in list(ix.ports) + [ix.ground] if p_ in nid}

    def find(a):
        r = a
        while parent[r] != r:
            r = parent[r]
        while parent[a] != r:
            parent[a], a = r, parent[a]
        return r

    def first(i, k_):
        if not seen[i]:
            seen[i] = 1
            if i not in top:
                kind[i] = k_
    started = in_net = False
    with open(ix.path, 'rb') as f:
        for _, _, line in _logical(f):
            c = line[:1]
            if not started:
                started = line[:8].lower().startswith('.subckt')
                continue
            if c == '*':
                if line.startswith('*|NET'):
                    in_net = True
                elif in_net and _pis(line):              # (before any *|NET: skipped, as the index does)
                    body = line[line.index('(') + 1:line.rindex(')')].split()
                    first(nid[body[0]], 2 if _pis(line) == 'I' else 1)
                continue
            if c in ('R', 'r'):
                tok = line.split(None, 3)
                a, b = nid[tok[1]], nid[tok[2]]
                first(a, 1)
                first(b, 1)
                ra, rb = find(a), find(b)
                if ra != rb:
                    if kind[rb] > kind[ra]:                  # higher priority survives (transform._UF.union)
                        ra, rb = rb, ra
                    parent[rb] = ra
            elif line[:5].lower() == '.ends':
                break

    def f_(s):
        i = nid.get(s)
        return s if i is None else names[find(i)]

    def keep(s):
        i = nid.get(s)
        return 3 if (s in ix.ports or s == ix.ground) else (kind[i] if i is not None and seen[i] else 1)
    devs = _copy.deepcopy(ix.devices)
    for d in devs:
        d.terms = {k: f_(v) for k, v in d.terms.items()}
    rep = {}
    for k, name in enumerate(ix.nets):
        reps = {f_(x) for x in ix.net_nodes(k)} or {name}
        rep[name] = sorted(reps, key=lambda x: (-keep(x), x))[0]
    iw = _IdealWire(name=ix.name, ports=list(ix.ports), ground=ix.ground, header=list(ix.header), devices=devs,
                    nets={x: Net(x, ix.net_c[k]) for k, x in enumerate(ix.nets)})
    st = ix.stats()
    iw._stats = dict(nets=st['nets'], nodes=st['nodes'], R=0, C=0, Cc=0, devices=st['devices'])
    return iw, rep


def coupled_nets(ix: 'Index', nets) -> List[str]:
    """the nets that share a coupling cap with one of these nets"""
    out, ks = set(), {ix.net_idx[x] for x in nets if x in ix.net_idx}
    for k in ks:
        for i in ix.net_caps(k).tolist():
            if ix.c_cpl[i]:
                for x in (ix.c_n1[i], ix.c_n2[i]):
                    j = ix.node_net[x]
                    if j >= 0 and j not in ks:
                        out.add(j)
    return [ix.nets[j] for j in sorted(out)]


def load_sorted(ix: 'Index', nets) -> Circuit:
    """these nets read from the DSPF as the in-memory reader has them, in file order: their nodes, R, every C on
    one of their nodes, element line numbers; every net name (nodes only for these), every MOSFET. path.cut /
    lossless.cleanup on this give what they give on the whole circuit for these nets"""
    ks = sorted({ix.net_idx[x] for x in nets if x in ix.net_idx})
    out = Circuit(name=ix.name, ports=list(ix.ports), ground=ix.ground, header=list(ix.header), devices=ix.devices,
                  nets={x: Net(x, ix.net_c[k]) for k, x in enumerate(ix.nets)})
    rows = set()
    for k in ks:
        nodes, res = ix.read_section(k, out.lines)
        order = ix.net_nodes(k)
        for x in order:
            if x in nodes:
                out.nodes[x] = nodes[x]
        out.nets[ix.nets[k]].nodes = list(order)
        out.res += res
        rows.update(ix.net_caps(k).tolist())
    for i in sorted(rows):
        c = ix.cap(i)
        out.caps.append(c)
        out.lines[c.name] = ix.c_line[i]
    return out
