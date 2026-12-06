# pexreduce command line guide (v0.2)

For people who script, and for an offline LLM writing configs and change files. The GUI (`python3 -m pexreduce gui`,
see `docs/pexreduce_gui_deck.html`) runs exactly these commands. A worked example that creates every file from zero:
`./demo_new_case.sh`.

**Rule:** the YAML files describe the experiment; the command line only picks what to do in this call.

## 1. Commands

| command | what it does | typical time |
|---|---|---|
| `python3 -m pexreduce selftest` | every module imports, the GUI starts and refuses what it must; no simulator | 2 s |
| `python3 -m pexreduce check CONFIG` | YAML + config loader + referenced files + unknown keys; exit 1 if refused or not runnable | 1 s |
| `python3 -m pexreduce run CONFIG` | discovery, reduction, every level written / simulated as `levels:` says, report | 20–60 s |
| `python3 -m pexreduce explain CONFIG [--stage K] [--mode M]` | what a stage's R and C are made of (layers, DSPF lines) | 1 s |
| `python3 -m pexreduce whatif CONFIG --changes FILE [--check]` | apply a change file; simulate base vs changed | 5–20 s per case |
| `python3 -m pexreduce gui [--port 8765]` | the local web app (127.0.0.1 only) | — |
| `python3 -m pexreduce selftest --adapter FILE` / `--sim BACKEND` | port checks (docs/PORT_HANDOFF.md) | 1–10 s |
| `python3 -m pexreduce --version` | version, author, license | — |

### run
```
run CONFIG [--events A41 ...] [--sim LEVELS] [--netlists LEVELS] [--no-verify]
```
- `--sim dspf,polygon,reduced,pi,cdl`: simulate and compare these levels in this call (overrides `levels:`).
  `none` = no simulation. Comparing needs `dspf` (the reference).
- `--netlists pathcut,polygon,pi`: write these optional netlists. DSPF, reduced and CDL are always there; a
  simulated level is always written.
- `--no-verify` = `--sim none`. `--events` = only these events of the config.
- Exit code 1 if a compared level misses `verify.target` (pi and CDL are info only, never fail).

### explain
```
explain CONFIG [--list] [--stage K ...] [--inst I ...] [--net N ...] [--element E ...]
               [--mode polygon|reduced|pi] [--event E] [--tol T] [--lines FILE] [--no-page]
```
- Stage K = the net after the K-th path cell (`--list` shows them; 0 = the trigger net).
- `--mode reduced` (default): per reduced element its value and layer Pareto (from the original DSPF elements).
  `polygon`: the chain of layer shapes and a layout drawing. `pi`: R, C1 (driver end), C2 (receiver end), Cc, the
  same layer Pareto, and which receivers went to which end.
- The names printed here are the names a change file uses.

### whatif
```
whatif CONFIG --changes FILE.yaml [--check] [--no-page]
```
- `--check`: show what would change (elements, old -> new values); never simulates.
- A file with several cases (`---`) runs them one after another and prints a summary table.

## 2. The run config (YAML)
Paths are relative to the config file's folder. Required: `input`, `trigger`, `supplies` (event mode, the default).

```yaml
name: dff4_clk2q_tt0p5v_0c        # results in output_dir (default runs/{name})
input:
  netlist: ../inputs/dffchain4/DFFCHAIN4_xact3d.dspf
  format: xact-dspf               # the reader (docs/PORT_HANDOFF.md for others)
  top: DFFCHAIN4
  cdl: ../inputs/dffchain4/DFFCHAIN4.cdl        # optional: cell names / pins; the CDL level
  pdk_profile: profiles/asap7_xact.yaml          # optional: layer groups, layer_names, device_params
simulator: {backend: spectre, includes: [../models/7nm_TT.pm], temp: 0, jobs: 4,
            tran: {maxstep: 2p, errpreset: conservative},
            path: /tools/cadence/SPECTRE/bin/spectre}  # optional: else PEXREDUCE_SPECTRE, else spectre on PATH
supplies: {VDD: 0.5, VSS: 0}
trigger: {pin: CLK, edge: rise, t: 2n, tr: 20p}  # the only pin that moves after the trigger
window: 2n
static: {CEN: 0, "A[5:0]": "101001"}             # held inputs; a bus as a binary string, MSB first
preamble: {CLK: [[0, 0], [0.5n, 1], [1.0n, 0]]}  # steps before the trigger; all before t - settle_window
events:                                          # one entry per trigger condition
  - {name: A41, set: {"A[5:0]": "101001"}}       # set: overrides static pins for this event
loads: {file: ../inputs/loads_wlpi.sp, map: {"OUT*": WLPI}}   # load subckt per output pin (pin -> pin_far)
outputs: auto                                    # or a list of output pins
levels:                                          # what to write and simulate (see run --sim / --netlists)
  dspf:    {sim: true}
  pathcut: {netlist: false, sim: false}
  polygon: {netlist: true, sim: true}
  reduced: {sim: true, tol: [0.3]}               # tol list: one reduced netlist per value
  pi:      {netlist: true, sim: true}
  cdl:     {sim: false}
reduce: {lossless: true, r_floor: 0, loads: keep_gates,
         coupling: {explicit_between_toggling: true, cross_instance_ground_below: 10a}}
discovery: {toggle: 0.5, settle: 0.1, settle_window: 200p, reuse: true}
verify:
  target: 0.05                                   # PASS within 5 % of the full DSPF, every metric
  metrics:
    - {type: delay, from: trigger, to: output, at: [pin, far], th: 0.5}
    - {type: slew, at: pin, lo: 0.1, hi: 0.9}
init: {mode: nodeset, nets: {QN0: 1}}            # optional: initial state of storage nodes
emit: {readable: true, schematic: {enable: true, level: gate, prelayout: true}}
output_dir: ../runs/{name}
```
**Block mode** (`mode: block`): no trigger; the whole netlist is reduced and *your* testbench (with a `{NETLIST}`
placeholder and `.measure` lines) runs on every level; required keys `input`, `testbench`. See `docs/BLOCK_MODE.md`.

Older configs without `levels:` still work: `emit.pathcut / polygon / pi` and `verify.enable` are read as before
(with `levels:` present they are ignored, with a warning). What an event means (outputs, glitches, which couplings
are kept): `docs/EVENT_AND_COUPLING.md`.

## 3. The change file (YAML)
```yaml
# file: c5_m4_0p7            (name used for the GUI list and the page)
# question: what if ...      (kept with the result)
mode: polygon                # polygon | reduced | pi
scope: {stage: 3}            # stage / stages, inst / insts, net / nets, or {path: true}
scale:                       # layer factors (R or C), per rule optionally its own scope or elements
  - {layers: {M4.R: 0.7}}
set: {R_RDEC_CLK1_pi: 2000, C_QN1_drv: "*0.8"}   # element values (ohm, F, SPICE suffixes) or "*factor"
devices:                     # MOSFET instance parameters: NFIN NF M DELVTRAND IDS0MULT U0MULT
  - {scope: {inst: XRB1}, type: nmos, set: {DELVTRAND: "+0.03"}}   # value | *factor | +delta
insert:                      # extra RC: parallel (between) or series (cut an element / split a node)
  - series: {element: R_RDEC_CLK1_pi, end: "RDEC_CLK1:XWN41"}      # end: 1 | 2 | a node name
    netlist: |
      .subckt rsoft a b
      R1 a b 3k
      .ends
sim: true                    # simulate base and changed (false or --check: show the change only)
each: false                  # also each scope unit / insert alone
full: false                  # devices / inserts only: also the full DSPF with the change (slow)
event: A41                   # default: the first event;  tol: 0.3  default: the config's
```
- Names per level: polygon `R_<NET>_<LAYER>_<k>`, nodes `NET:123`; reduced `R_<NET>_...`, nodes `NET:drv`,
  `NET:t3`, `NET:<receiver instance>`; pi `R_<NET>_pi`, `C_<NET>_drv_pi`, `C_<NET>_rx_pi`, `Cc_<A>__<B>`, nodes
  `NET:drv` and the path receiver pin. Read them from `explain --mode ...`; never guess.
- Several cases: separate complete cases with a line `---`, each starting `# case: <label>`, at most 20. All are
  checked before any runs. `sim` must be in every case or in none.
- A device parameter with another name in your PDK: `device_params` in the PDK profile.

## 4. What a run writes (`runs/<name>/`)
```
config.resolved.yaml   the config with every default filled in
summary.csv / .md      one row per level: R, C, Cc, MOSFET, metrics, error vs full, status
dspf.json              the full DSPF row (counts, path) for the GUI table
report/index.html      run report: levels, waterfall, schematic links; report/explain/ = one page per explain / whatif
<event>/discover/      discovery simulation + report.json (outputs, moving nets)
<event>/full/          the full DSPF simulation
<event>/pathcut/ polygon/ tol0.3/ pi/ cdl/   each level: netlist and sim/
<event>/tol0.3/schematic/   drawings of the reduced netlist (SVG / HTML)
<event>/waves/         waterfall.svg, neighbours.svg
<event>/state/         cached state for explain / whatif (about 1 s to load)
<event>/whatif/        one folder per what-if (decks, netlists, results)
```
Removed results go to `trash/` (GUI), never deleted outright. `cmd.log` lists every command the GUI ran.

## 5. Exit codes and messages
- 0 = done; 1 = a check refused the input or a compared level failed; 2 = a command-line error.
- Refusals are one line naming the key or file and what is allowed (e.g. `mode must be polygon, reduced or pi`).
  Fix that line and check again (`check`, `whatif --check`) before simulating.
