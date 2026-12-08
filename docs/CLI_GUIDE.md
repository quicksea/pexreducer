# pexreduce command line guide (v0.2)

For people who script, and for an offline LLM writing configs and change files. The GUI (`python3 -m pexreduce gui`,
see `docs/pexreduce_gui_deck.html`) runs exactly these commands. A worked example that creates every file from zero:
`./demo_new_case.sh`.

**Rule:** the YAML files describe the experiment; the command line only picks what to do in this call.

## 1. Commands

| command | what it does | typical time |
|---|---|---|
| `python3 -m pexreduce selftest` | every module imports, the GUI starts and refuses what it must; no simulator | 2 s |
| `python3 -m pexreduce check CONFIG` | YAML + config loader + referenced files + unknown keys + the memory plan on this machine (engine, processes, estimated peak vs available; warns when it does not fit); exit 1 if refused or not runnable | 1 s |
| `python3 -m pexreduce run CONFIG` | discovery, reduction, every level written / simulated as `levels:` says, report | 20–60 s |
| `python3 -m pexreduce explain CONFIG [--stage K] [--mode M]` | what a stage's R and C are made of (layers, DSPF lines) | 1 s |
| `python3 -m pexreduce whatif CONFIG --changes FILE [--check]` | apply a change file; simulate base vs changed | 5–20 s per case |
| `python3 -m pexreduce gui [--port 8765]` | the local web app (127.0.0.1 only) | — |
| `python3 -m pexreduce selftest --adapter FILE` / `--sim BACKEND` | port checks (docs/PORT_HANDOFF.md) | 1–10 s |
| `python3 -m pexreduce --version` | version, author, license | — |

### run
```
run CONFIG [--events A41 ...] [--sim LEVELS] [--netlists LEVELS] [--rerun WHAT] [--reuse-from [DIR ...]] [--no-verify]
```
- `--sim dspf,polygon,reduced,pi,cdl`: simulate and compare these levels in this call (overrides `levels:`).
  `none` = no simulation. Comparing needs `dspf` (the reference).
- `--netlists pathcut,polygon,pi`: write these optional netlists. DSPF, reduced and CDL are always there; a
  simulated level is always written.
- `--no-verify` = `--sim none`. `--events` = only these events of the config.
- Reuse (default: reuse as much as possible, matched by content, never by name):
  - netlists: inputs are matched by the CONTENT of the files (sha256 of the DSPF, CDL, models; a copy in another
    folder is the same input; hashes are cached in `~/.cache/pexreduce/filehash.json` by path + size + time, so a
    1.6 GB DSPF is read once). Block mode: the same input files + netlist settings (the YAML without name,
    output_dir, monitor, verify, simulator, testbench, init and the levels' simulate choices: PVT, `.measure` lines
    and the testbench do not matter) + tool version = the netlists are not built again. Event mode: the run YAML must
    be the same as written (parsed, comments ignored; `name` and PVT included) and the same model files. The log says
    `netlists reused`; a match in another run is linked here (hard links, symlinks across file systems;
    `.netlists.json` says from where and holds each file's content hash, checked before every reuse).
    Off: `reduce: {reuse: false}`.
  - simulations: a level whose deck and the content of every file it includes match a finished simulation is
    linked, not simulated (`reused (same inputs, linked, not simulated)`). Off: `simulator: {reuse: false}`
    (no other run is searched); `discovery: {reuse: false}`: every level is simulated again, nothing reused.
  - where: this run and every run under the project's `runs/`. Other folders only when asked:
    `--reuse-from DIR ...` (GUI: "also search other folders", default off) searches those folders plus the
    `reuse_from: [folders]` of the YAML (also `simulator.reuse_from`); `--reuse-from` with no folder = only the
    YAML's. Without the flag the YAML's `reuse_from` is not searched. Hits are linked, never copied; the other
    folder is never written.
  - `--rerun netlists,dspf,reduced,...` (or `all`): build / simulate these again anyway. A rebuild removes the links
    first; the other run is never written.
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
# emit.schematic.flips: {still: 0, hot: 50%}   GUI colours of the schematic by how often each net crosses 50 % in
#   the run (waves/toggling.json): blue <= still, red >= hot (a count, or a share of the largest count), black
#   between; the Explain tab's caption fields override it (this browser). No netlist depends on it.
# emit.waves.max_gb: 1   block / internal: the largest full-DSPF waveform file read for the waterfall and the
#   schematic colours (GB; 0 = off). A larger file is skipped with the reason in summary.md and the Run tab.
output_dir: ../runs/{name}
```
**Internal event** (`mode: internal`): the trigger and the targets are nets INSIDE a block; the event is found in the
simulation of a block-mode config (or of one event of an event-mode config: `source: {config: dff4.yaml, event:
Q0101to1010}`, its stimulus written as a testbench), the path between them is cut, and the cut's boundary nets are
replayed (PWL) from that simulation. See "Internal event" in `docs/BLOCK_MODE.md`:
```yaml
name: fsm_clkn_vend
mode: internal
source: {config: vendfsm_block_tt0p7v_25c.yaml, level: dspf}   # level: dspf (default) | reduced (tol: 0.3);
                                                # full_reference: auto | true | false (reduced: the full DSPF measured)
trigger: {net: XFV/CLKN, edge: fall, nth: 1}    # or t: 1.2n (the edge nearest to it); window: [1n, 2n] limits nth
targets: [VEND]                                 # nets that respond (measured: delay from the trigger, slew; glitch: peak)
window: 1n                                      # observed after the trigger
boundary_stages: 0                              # 1, 2: the trigger's driver stages are in the cut too
aggressors: {replay: false}                     # true: removed nets that switch keep their coupling (replayed);
                                                #   min_cc: 0.01f (smaller ones to ground: the residual is reported)
levels: {cdl: {sim: true}}                      # optional: the cut with no parasitics + the full CDL (pre-cut);
                                                #   pi: {sim: true} the pi level of the cut (info)
# the block run's full-DSPF / CDL simulations and reduced netlist are reused when they match (BLOCK_MODE.md)
reduce: {tol: 0.3}
verify: {target: 0.05}
```
Results: every level against two references, the cut DSPF (reduction error) and the full DSPF before the cut
(total error = cut + reduction); `verify.target` judges the total and sets the exit code (no full reference:
the reduction, as in block mode). The source simulation (`runs/<name>/source/sim`) is reused like any simulation (another internal event on the
same source reuses it); `--rerun source` runs it again. GUI: select a block (or internal) config, LLM prompt tab, "Run config", and ask e.g. "internal event from S1 falling
to CN, CD and N1P": the prompt holds the internal-event rules and the block's DSPF net names (from its last run);
Check warns about a trigger / target that is not a net of the source run. One event per YAML is the usual way; `events: [{name, trigger, targets, window}, ...]` runs several, one folder
each (`runs/<name>/<event>/`; `boundary_stages` and `monitor` may be set per event), and `summary.md` lists them.
`--events NAME` runs only those; `--sim none` builds the cut and its netlists only; `simulator:` in the internal yaml
overrides the source config's. A large DSPF (stream engine) is read through its index: only the cut's nets.

**Block mode** (`mode: block`): no trigger; the whole netlist is reduced and *your* testbench (with a `{NETLIST}`
placeholder and `.measure` lines) runs on every level; required keys `input`, `testbench`. See `docs/BLOCK_MODE.md`.
Large DSPFs (both modes): `reduce: {engine: stream}` reads the DSPF one net at a time (same reduced netlist as
`engine: memory`, about 3x less memory); with it, `provenance: false` (explain rebuilds it per net: smaller runs) and
`jobs: auto|N` (processes for the per-net pass; auto = from the free cores and memory). Default `engine: auto`,
`provenance: auto`: stream for a DSPF from 200 MiB, else memory; block mode then stores no provenance (event mode
always stores it). Event mode with
stream: the DSPF is indexed once, each event loads only its kept nets and their coupled nets (same netlists). "Large DSPFs" in
`docs/BLOCK_MODE.md`.

Older configs without `levels:` still work: `emit.pathcut / polygon / pi` and `verify.enable` are read as before
(with `levels:` present they are ignored, with a warning). What an event means (outputs, glitches, which couplings
are kept): `docs/EVENT_AND_COUPLING.md`.

### monitor: (waveforms of chosen nodes on every level)
`monitor: [CK, XFF0/PD1, "MXFF0/MM5:g"]` (block mode: `{instance: XDUT, nodes: [...]}`, default instance: init.instance or
the testbench's X line of the top subckt). Each name (net, device pin, DSPF terminal node, port) is saved on every
simulated level at the node its pin has there (pin_map.csv) and drawn: `monitor/<name>.svg`, `monitor/monitor.csv`
(node per level, max |dV| in mV, 50 % crossing shift in ps vs the full DSPF). Block mode adds Spectre `save` lines
to the copy of your testbench. Block mode without the key: the nodes of the testbench's `.measure` lines
(`v(NODE)`; at most 40); `monitor: []` turns it off. Spectre saves only the nodes of explicit save statements, so with monitor saves the copy also keeps `saveOpts options save=allpub` (every node, as without them: the waveform charts need the stage nets). To save less (a large block), write your own `save` / `.save` lines or a `save=` option in the testbench `.sp`: then the testbench's saves are kept as they are and only the `monitor:` nodes are added to them.
The GUI draws the monitor charts from `monitor/monitor.json`: a table, one row per node, a chip per level
(the netlist the waveform comes from); the DSPF is shown by default, click a level to overlay it or take it off.

### Job progress (GUI)
A running job shows a bar with an approximate % and time left: from how long the same command took last time
(kept in this browser), else from milestones in its log (read, reduce, simulate, report; what-if case k of N).
Reuse makes a run faster than last time, so the bar may jump to the end.

### Watch waveform (GUI menu)
The menu of a stage or net (Explain table, schematic label, waterfall, Name lookup) has "Watch waveform": the Run tab
opens at the net's row of the waterfall, zoomed to and framed in red, and at its `monitor:` chart (every level) when
it is watched. The waterfall shows the nets that switch in the run; a net that is in neither is reported and a
`monitor: [NET]` line is copied for the yaml (run again to see it).

### Name lookup (GUI tab)
Type a net, device, pin, node, instance (`XN0P`), instance pin in CDL style (`XN0P.A`, also `XN0P/A`, `xn0p:a`),
cell type (`NAND3xp33`), reduced element name (`R_CD_XFC`) or a pattern with `*` / `?` (`X?0P*`). It shows:
- nets: stage, the name on every level, driven from / to (instances, clickable), R / C per level and the reduced
  R from the driver to the farthest receiver; ⋯ = explain / what-if / LLM prompt / copy a `monitor:` line / copy names;
- instance pins: the CDL net, the DSPF net and the transistor pins inside the instance on it; instances and cells;
- a reduced element: the DSPF R / C it was made of (provenance);
- the node's waveform per level when it is in `monitor:`;
- no match: "did you mean" names and why (e.g. not on the event's kept path);
- autocomplete while typing. Clicking a row finds it in the schematic (an instance: in the CDL page).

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
<event>/tol0.3/pin_map.csv  every MOSFET pin: device, pin, net, DSPF / polygon ('=': same as DSPF) / reduced
                       node (block mode: tol0.3/ in the run folder); pin_map.sqlite = its name index
                       (the GUI's Name lookup tab: stage + name on every level + where it is drawn)
<event>/waves/         waterfall.svg, neighbours.svg
<event>/state/         cached state for explain / whatif (about 1 s to load)
<event>/whatif/        one folder per what-if (decks, netlists, results)
.netlists.json / .pkl  netlist reuse: the key and the files of this build (or where they are linked from)
<level>/sim/.reuse_key  simulation reuse: the key; .reused_from = the folder its results are linked from
```
Removed results go to `trash/` (GUI), never deleted outright. The What-if tab deletes a change file from its row, or every change file of the
design at once ("remove all"; examples the demo needs are kept). `cmd.log` lists every command the GUI ran.

## 5. Exit codes and messages
- 0 = done; 1 = a check refused the input or a compared level failed; 2 = a command-line error.
- Refusals are one line naming the key or file and what is allowed (e.g. `mode must be polygon, reduced or pi`).
  Fix that line and check again (`check`, `whatif --check`) before simulating.
