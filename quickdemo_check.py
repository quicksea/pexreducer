"""Check the quickdemo results against quickdemo_expected.yaml.

Reads the files the tool writes anyway (no console text):
  runs/<run>/summary.csv                     worst error per level of each `run`
  runs/<run>/report.json                     internal events: the cut error and each level's total error
  runs/<run>/report/explain/history.json     every explain / whatif call: exit code, metrics [base, new]
Prints one table and exits with 0 if everything matches, 1 otherwise.
Usage:  python3 quickdemo_check.py
"""
import csv
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
exp = yaml.safe_load((ROOT / 'quickdemo_expected.yaml').read_text())
tol = float(exp['tolerance'])
rows, nfail = [], 0


def add(what, expected, got, ok):
    global nfail
    nfail += not ok
    rows.append((what, expected, got, 'PASS' if ok else 'FAIL'))


def history(run):
    f = ROOT / 'runs' / run / 'report' / 'explain' / 'history.json'
    return json.loads(f.read_text()) if f.exists() else []


for run, levels in exp['runs'].items():
    f = ROOT / 'runs' / run / 'summary.csv'
    table = {r['tol']: r for r in csv.DictReader(f.open())} if f.exists() else {}
    for level, want in levels.items():
        r = table.get(str(level))
        got = float(r['worst_err%']) if r else None
        ok = got is not None and abs(got - float(want)) <= tol and r['status'] == 'PASS'
        add(f'run {run}, level {level}: worst error %', f'{float(want):.3f}',
            'missing' if got is None else f'{got:.3f}', ok)

for run, want in (exp.get('internal') or {}).items():  # internal events: vs the full DSPF before the cut
    f = ROOT / 'runs' / run / 'report.json'
    j = json.loads(f.read_text()) if f.exists() else {}
    cut = (j.get('source') or {}).get('worst')
    add(f'internal {run}: cut error %', f"{float(want['cut']):.3f}", 'missing' if cut is None else f'{cut:.3f}',
        cut is not None and abs(cut - float(want['cut'])) <= tol)
    rows_ = {r['level']: r for r in ((j.get('two_ref') or {}).get('rows') or [])}
    for level, w in (want.get('total') or {}).items():
        r = rows_.get(str(level))
        got = r['total']['worst'] if r else None
        ok = got is not None and abs(got - float(w)) <= tol and r['total']['status'] == 'PASS'
        add(f'internal {run}, level {level}: total error %', f'{float(w):.3f}',
            'missing' if got is None else f'{got:.3f}', ok)

for e in exp['explains']:
    calls = [h for h in history(e['run']) if h['kind'] == 'explain' and h['mode'] == e['mode']
             and f"--stage {e['stage']}" in h['cmd']]
    rc = calls[-1]['rc'] if calls else None
    add(f"explain {e['run']} stage {e['stage']} {e['mode']}: exit code", '0',
        'missing' if rc is None else str(rc), rc == 0)

for w in exp['whatifs']:
    calls = [h for h in history(w['run']) if h['kind'] == 'whatif' and h['cmd'].endswith(w['changes'])]
    m = calls[-1].get('metrics', {}).get(w['metric']) if calls else None
    got = None if not m else 100 * (m[1] - m[0]) / m[0]
    ok = got is not None and calls[-1]['rc'] == 0 and abs(got - float(w['change'])) <= tol + 0.005
    add(f"whatif {w['changes']}: {w['metric']} change %", f"{float(w['change']):+.2f}",
        'missing' if got is None else f'{got:+.2f}', ok)

width = max(len(r[0]) for r in rows)
print(f"{'check'.ljust(width)}  {'expected':>9}  {'got':>9}  result")
for what, want, got, res in rows:
    print(f'{what.ljust(width)}  {want:>9}  {got:>9}  {res}')
print(f'\n{len(rows) - nfail} of {len(rows)} checks passed' + ('' if not nfail else f', {nfail} FAILED'))
sys.exit(1 if nfail else 0)
