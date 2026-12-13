"""Reuse finished simulations of other runs (reduce work, never results): every simulation folder keeps .reuse_key, a
hash of what the simulator reads that does not depend on the run folder (the deck with each include replaced by the
file's content hash; a large file such as the DSPF by path + size + time; the simulator args). Before a level is
simulated, a folder of another run with the same key and its results there is linked (symlinks) instead.

Search scope: the project's runs/ folder (the parent of output_dir) plus simulator.reuse_from folders; off with
simulator.reuse: false. A level named in --rerun (GUI: the rerun box) is simulated again whatever the caches say."""
import os
from pathlib import Path
from typing import Dict, Iterable, List

SKIP = {'raw', 'schematic', 'schematic_prelayout', 'state', 'trash', 'report', 'monitor', 'waves'}


def scan(dirs: Iterable, SIM=None) -> Dict[str, str]:
    """reuse key -> simulation folder that ran it here (not linked from elsewhere), over these folders. A folder
    without a .reuse_key of this version (made before 0.4.0) is not reused: its .cache_key used another formula, so
    nothing proves its inputs; it is simulated again once (no deck is read for it here)"""
    out: Dict[str, str] = {}
    for d in dirs:
        d = Path(d)
        if not d.is_dir():
            continue
        for root, sub, files in os.walk(d):
            sub[:] = sorted(x for x in sub if x not in SKIP)
            if '.reused_from' in files:
                continue
            k = ''
            if '.reuse_key' in files:
                try:
                    k = (Path(root) / '.reuse_key').read_text().strip()
                except OSError:
                    continue
            ver = getattr(SIM, 'REUSE_KEY_VERSION', '') if SIM is not None else ''
            if k and (not ver or k.startswith(ver)):
                out.setdefault(k, root)
    return out


def scope(cfg: dict, sims: bool = True) -> List[str]:
    """the project's runs/ folder; other folders (reuse_from, --reuse-from) only when the run asks for them
    (reuse_external: the GUI checkbox "also search other folders", default off). sims: for simulations, so
    simulator.reuse false searches nothing; netlists (sims=False) follow reduce.reuse only"""
    sim = cfg.get('simulator') or {}
    if sims and sim.get('reuse', True) is False:
        return []
    out = [str(Path(cfg['output_dir']).parent)]
    if cfg.get('reuse_external'):
        out += [str(x) for x in cfg.get('reuse_from') or [] if Path(str(x)).is_dir()]
    return out


def setup(SIM, cfg: dict, rerun_dirs: Iterable = (), log=print) -> None:
    """index the scope into the backend (SIM.REUSE_INDEX), mark the folders to simulate again (SIM.RERUN)"""
    if not hasattr(SIM, 'REUSE_INDEX'):
        return
    SIM.REUSE_INDEX = scan(scope(cfg), SIM)
    SIM.RERUN = {Path(x).resolve() for x in rerun_dirs}
    SIM.LINKED = []
    if SIM.REUSE_INDEX:
        log(f'   reuse: {len(SIM.REUSE_INDEX)} finished simulation(s) indexed in {", ".join(scope(cfg))}')


def report(SIM, out: Path, log=print) -> List[tuple]:
    got = list(getattr(SIM, 'LINKED', []) or [])
    for w, src in got:
        try:
            a, b = Path(w).relative_to(out), Path(src)
        except ValueError:
            a, b = Path(w), Path(src)
        log(f'   reused (same inputs, linked, not simulated): {a}  <-  {b}')
    return got
