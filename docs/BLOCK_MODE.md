# Block mode: whole netlist + your own testbench

Event mode (the default) needs one trigger pin: a discovery simulation finds the path, the path is cut out and
reduced, and the tool writes the stimulus itself. Many blocks do not fit that: a state machine, a level shifter, a
clock tree, crosstalk between buses, anything where several inputs move or the start state matters. **Block mode**
keeps every device and every net, reduces the whole netlist, and runs *your* testbench on each level.

| | event mode | block mode |
|---|---|---|
| stimulus | written by the tool (trigger + static pins) | your testbench (`{NETLIST}` placeholder) |
| what is reduced | the path cut (path + load devices) | the whole netlist |
| levels | dspf, pathcut, polygon, reduced, pi, cdl | dspf, polygon, reduced, cdl |
| compared | delay / slew at the outputs | your `.measure` results (`<testbench>.mt0`) |
| start state | `init:` nets (logic) | `init:` nets (volts) on nodes inside your instance |
| coupling default | `net_pair` | `auto` |
| explain / what-if / schematic / waveforms | path stages | cells in logic-depth order; what-if runs your testbench; waterfall from your testbench |

Try it: `python3 -m pexreduce run configs/vendfsm_block_tt0p5v_0c.yaml` (the demo: a vending-machine state machine,
4 flip-flops, start state by nodeset; testbench `inputs/vendfsm/tb_vendfsm_block.sp`). In the GUI, block configs carry a
**block** badge; the Run tab shows the testbench, the start state, the four levels, and every measure per level.

## Config

```yaml
name: vend_block_tt0p5v_0c
mode: block
input:
  netlist: ../pex-xact3d/netlist_xact3d.dspf
  cdl: ../VENDFSM.cdl             # optional: the cdl level (pre-layout, INFO only)
  top: VENDFSM
testbench: tb_vend_block.sp       # required; relative to this file
supplies: [VDD, VSS]              # rail NAMES (your testbench drives them); default: VDD*/VSS*/GND*/VCC*/VEE*
reduce:
  tol: 0.3                        # one reduced netlist per value (a list is allowed)
  coupling: {placement: auto, share: 0.1}       # see "Coupling" below
  max_net_nodes: 2000             # larger nets are not reduced (see "Large nets")
  max_leaves: 400
  engine: auto                    # auto (default) | memory | stream: large DSPFs (see "Large DSPFs")
levels:
  polygon: {netlist: true, sim: true}
  reduced: {netlist: true, sim: true}
  cdl:     {sim: true}
init:                             # optional start state (bistable circuits)
  instance: XDUT                  # the block's instance name in your testbench
  mode: nodeset                   # or ic
  nets: {XF1/SH: 0.5, XF1/SS: 0}  # DSPF net names, values in volts
verify:
  target: 0.05                    # PASS when every measure is within 5 % of the full DSPF
  abs: {glitch_v1: 10m, cr1_start: 0.05}        # these measures are judged on |difference| instead
simulator: {jobs: 2, args: [+aps]}              # args: added to every Spectre command line
output_dir: runs/{name}
```

`pexreduce check <config>` checks a block config too: the testbench exists, has `{NETLIST}` and `.measure` lines.

Waveforms of the nodes your `.measure` lines look at (`v(NODE)`) are saved on every level and drawn level over
level (`monitor/`; `monitor: [...]` for other nodes, `monitor: []` for none).

**Reuse (default).** A run whose DSPF / CDL and netlist settings match an earlier build (this folder or another run
under the project's `runs/`) does not reduce again: the netlists, state, pin_map and schematics are used as they are
(another run's are linked). A level whose deck and included files match a finished simulation is linked, not
simulated: a copy of a config that only changes the name or `monitor:` reruns nothing but what changed (inputs are
matched by content: a copy of the DSPF elsewhere matches; PVT and the testbench do not matter for the netlists;
other folders with `--reuse-from` / the GUI's "also search other folders"). Force with
`--rerun netlists,dspf,reduced,...` or the rerun column of the GUI's Run page ("Search existing results" shows what
would be reused). Off: `reduce: {reuse: false}`, `simulator: {reuse: false}`.
Safety: another run's netlists are hard-linked (the same bytes; a rebuild there writes new files, so this run keeps
its own), and each file's content hash is in `.netlists.json` and checked before every reuse (a file changed since is
built again). A linked simulation is used only while the run it came from still has the same reuse key (simulated
again since: simulated here). Before Spectre runs, the folder's old results, keys and log are removed. After an
upgrade to this version the netlists and simulations are built once again (new key formulas).

Every `.measure` of the testbench is compared; the measures live in the testbench, not in the yaml (to drop one,
remove its `.measure` line). Event-mode keys (`trigger`, `events`, `static`, `preamble`, `loads`, `window`,
`outputs`, `verify.metrics`, `discovery` other than `reuse`) and unknown keys are ignored with a warning, and
`config.resolved.yaml` lists only the keys block mode reads.

## Testbench

Any SPICE (`.sp .spi .cir .spice .net .ckt`) or Spectre file that Spectre runs. The only rule: include the netlist
with the placeholder, and instantiate the block by its subckt name.

```spice
.include "/path/to/models/7nm_TT.pm"
.include "{NETLIST}"
VVDD VDD 0 0.5
...
XDUT VSS VDD CR0 CR1 VEND CHG CLK DIME NICKEL RSTN VENDFSM
.tran 1p 2.5n
.measure tran d_clk_vend trig v(CLK) val=0.25 rise=1 targ v(VEND) val=0.25 rise=1
.measure tran cr1_start find v(CR1) at=0.8n
.end
```

Per level the tool copies the testbench to `runs/<name>/<level>/sim/`, puts that level's netlist path in place of
`{NETLIST}`, and (with `init:`) adds a `nodeset`/`ic` block before `.end`. Every level is a **drop-in**: same subckt
name and port order as the DSPF (checked). The CDL level is wrapped: a copy of the CDL with its top renamed
`<top>__cdl` and a wrapper `<top>` in the DSPF port order (`runs/<name>/cdl/`); `input.cdl` is not changed.

Relative `.include` / `.inc` / `.lib` paths in your testbench are made absolute (from the testbench's folder) in the
copies, so write them relative to the testbench file.

Limits: one run per testbench. `.alter`, sweeps, `.data` and Monte Carlo (several result rows or `.mt1`...) are refused
with a message: use one config per corner. Measures are SPICE `.measure` lines (Spectre writes them to `.mt0`);
Spectre-native `export` measurements are not read.

Measure tips (Spectre reads SPICE `.measure`):
- `targ ... rise=1` counts from time 0, not from the trigger: use `td=` on both trig and targ when a signal
  switches more than once, and `cross=1` when you do not want to care about the output polarity.
- Logic levels and glitches near 0 V make relative errors meaningless: give them an `abs` tolerance.

## What it writes

`runs/<name>/`: `report/index.html` (levels table with links to each level's netlist, testbench copy, `.mt0` and
log; every measure per level; the waveform charts), `waves/` (see below), `summary.md` (one row per level: R / C / Cc / MOSFET, error per measure, worst, PASS/FAIL),
`summary.csv`, `report.json` (all measured values), `polygon/`, `tol<tol>/` (netlist + `blocks.json`, one entry per
net: how it was reduced), `cdl/`, `<level>/sim/` (testbench copy, `.mt0`, `spectre.log`).
Exit code: `verify.fail_exit_code` (1) when a reduced level FAILs; polygon FAIL is reported, cdl is INFO.
Simulations are cached: a level is rerun only when its testbench copy, the simulator args, a file the testbench
includes (nested includes and `.lib` files too; small files by content, large ones by size / time), or the content
of that level's netlist changed (`discovery.reuse: false` to always rerun).

## Waveforms

As in event mode, from the full-DSPF run of your testbench (no extra simulation): `waves/waterfall.svg` has one row
per net that switches (the inputs, the cell output nets, the outputs; up to 60 inside nets, in stage order), sorted by
the first 50 % crossing after the first input edge, with the step from the input that switched it and the critical
chain back from the slowest output in bold; later input edges are red dashed lines. `waves/neighbours.svg`: the coupled
nets that move, per victim net. Shown on the GUI Run tab (click a stage net for explain / what-if) and in the report.
The charts use what your testbench saved: Spectre saves every node by default; with your own `save` / `.probe`
lines, only the saved nets appear (the input ports at least are needed).

## Schematic, explain and what-if

- **Schematic**: `tol<tol>/schematic/index.html`, the gate-level drawing of the whole reduced block (cells from the CDL,
  RC per net; click a cell for its transistor level) and `schematic_prelayout/` (the CDL). Cells are in logic-depth
  order from the input ports; loops are cut at flip-flops / latches (they start at level 1), any other loop by a
  depth-first walk. Needs `input.cdl`. In the GUI (Explain tab) every net is coloured by how often it flips in
  the run's full-DSPF simulation (50 % crossings, `waves/toggling.json`): blue = still, red = the most frequent,
  black = between; thresholds `emit.schematic.flips: {still: 0, hot: 50%}` (a count or a share of the largest),
  overridden in the caption fields (kept in the browser). The waterfall and the colours read the full-DSPF waveform
  file; one over `emit.waves.max_gb` (default 1) is skipped, and summary.md and the Run tab say why. A schematic from before this feature has no net tags:
  run again (the netlists are rebuilt by a new tool version anyway).
  A net whose receivers are far away is joined by labels: the driver stub ends in ▷ "to CELL.PIN ..." and each
  receiving pin carries the net name.
- **Hierarchical CDL** (a top subckt that instantiates blocks, e.g. an array of PEs, over a flat DSPF): the CDL is
  flattened to its leaf cells with the names a flat DSPF uses (`XPE1_0/XFA0`, net `XPE1_0/aqn0`; a block port takes
  the parent's net), so cell names work in explain / what-if / the stage list. The drawings follow the hierarchy:
  the reduced schematic has one page per instance (`index.html` = the top subckt with every block as a box and RC on
  the top-level nets; `inst_<path>.html` per block instance with its own parasitics, local names, ports shown as
  `PIN (net)`); the pre-layout schematic one page per subckt (`sub_<subckt>.html`). Click a box to open its page.
  A level that is a regular array of blocks (every instance named `<stem><row>_<col>`, e.g. `XPE3_5`, at least
  2 x 2) is drawn as the array: column = col, one row per row index; a net to the box below in the same column
  is wired down through the gap under its driver, a net to the next column runs right.
  The explain / what-if map shows the level that contains the explained cells (their instance page).
- **Explain**: the same commands as in event mode. Stage K = the output net of the K-th cell in that order
  (`explain --list`); any net by name with `--net` (input nets too); `--inst`, `--element`, `--mode polygon` as usual.
- **What-if**: the same change files (`scale`, `set`, `devices`, `insert`, `each`, `full`). The base and changed netlists
  are written as drop-ins (flat, same port order) and **your testbench** runs on each (with `init:` as in the run);
  the result is the change of every `.measure`, e.g. `d_clk_vend 135.5p -> 148.3p (+9.46 %)`.
  Every measure is listed, a zero change too. `waves_compare.svg` (also the thumbnail in the GUI) shows the first
  input that moves, the changed nets and the outputs, base and what-if overlaid, with the 50 % crossing shift. A
  changed net that does not switch in your testbench is named in the headline (such a change cannot move a measure;
  e.g. a NAND output whose other input your testbench holds at 0).

```
pexreduce explain configs/vendfsm_block_tt0p5v_0c.yaml --list
pexreduce explain configs/vendfsm_block_tt0p5v_0c.yaml --stage 4
pexreduce whatif  configs/vendfsm_block_tt0p5v_0c.yaml --changes configs/whatif/vendfsm_block/c1_xfv_weaker_reduced.yaml
```
The GUI Explain and What-if tabs work the same way for block configs (stage list with the reduced schematic; the Run tab has the waterfall).

## Reduced level in block mode

`netblock.compact` with all devices and all nets. Per net: the driver (drain/source nodes of the instance that drives
the net; other driving instances become receivers of their own), receiver hubs per instance, R tree from the
effective-R (Ginv) matrix, taps merged when within `tol` x the net's largest R.
- **Gate fingers**: a receiving instance whose gate fingers sit at different R from the driver (long poly, fingers
  reached from both ends) gets one hub per group of fingers (`NET:INST`, `NET:INST_f2` ..).
- **Coupling** (`reduce.coupling.placement`):
  `net_pair` = one cap per net pair at the node carrying most of it (event default; small netlists);
  `distributed` = every coupling cap split onto the compact nodes its ends map to;
  `auto` (block default) = `distributed` for the pairs whose coupling is more than `share` (0.1) of either net's
  total C, `net_pair` for the rest. A strong neighbour switching the other way (Miller) needs the spread; weak
  pairs do not.
- **Large nets**: a supply net (`supplies`) with more than `max_net_nodes` nodes or `max_leaves` receivers is lumped
  to one node (ideal rail); such a signal net is kept as extracted. Both are logged and in `blocks.json`.

## Large DSPFs: reduce.engine stream

**Default (`engine: auto`):** a DSPF of 200 MiB or more runs with `stream` and `provenance: false`; a smaller one
with `memory`. Event mode with `stream`: the DSPF is indexed once and each event loads only its kept nets, their
coupled nets and its init nets (same netlists as `memory`). The choice depends on the DSPF's size only, never on the
machine, so the same input gives the same files everywhere; each run logs it (`reduce.engine stream, provenance not
stored (DSPF 407 MB; ...)`). Set `engine` / `provenance` to override. The machine sizes only `reduce.jobs`.

**Memory plan.** `pexreduce check <config>` and the start of every run (block, event, internal: the source DSPF)
print what this machine will do: engine, provenance, processes, the estimated peak memory and the memory available
now, e.g. `plan: reduce.engine stream, provenance not stored, 4 processes: DSPF 407 MB, estimated peak 2.8 GB; this
machine 8 cores, 30 GB available`. The estimate is rough and on the safe side (stream: 4x the DSPF + 0.65x per
extra process + 0.1 GB; memory engine: 14x; MAC 16x16 stream, 1 process: 6.8 GB estimated, 5.9 GB measured). When
it does not fit, a warning says so before hours of work, with what to change (stream; provenance: false; jobs: 1).
`jobs: auto` uses the same budget.

`engine: memory` reads the whole DSPF into memory (about 12x the file size, plus the polygon and reduced levels:
~25x at peak). `engine: stream` never holds the DSPF as a whole:
- pass 1 reads the file once and keeps what every net needs from the others: section offsets, which net each node
  is on, every C (packed arrays), the MOSFETs. Pass 2 reads one net section at a time (nets in name order) and runs
  the same code on it as the memory engine (lossless cleanup, the reduced level per net, polygon per net); coupling
  caps between two nets are placed at the end from both nets' node maps.
- the **reduced netlists and blocks.json are byte-identical** to `engine: memory`. The **polygon netlist has the same
  elements** (R / C between the same nodes, the same values; a value on a rounding boundary may differ in its 6th
  digit); its C are named per net (`Cg_<net>_<j>`, `Cc_<net A>__<net B>_<j>`) instead of numbered.
- **explain / what-if / GUI** load the nets they are asked about from the DSPF on demand (by the section offsets):
  same output as the memory engine for the reduced level, the polygon level of those nets is built as the run built
  it (same names and values). What-if on the polygon level edits the run's polygon netlist line by line (it needs
  `levels.polygon.netlist: true`); `full: true` edits the DSPF line by line. Not available: `exact: true`.
- `reduce.provenance: false` (stream only): the run does not store, per reduced element, the original elements it
  came from (the largest part of blocks.json and of the saved state on a big DSPF). explain rebuilds it for the nets it
  is asked about (the same result; `--net` on a big clock net takes longer). Default `auto` (see above).
- `reduce.jobs` (stream only): pass 2 reduces chunks of nets in worker processes and merges them in net-name order;
  the netlists are byte-identical for any value. Default `auto`: as many workers as the cores this process may use
  and the memory available at the start allow - the build itself needs ~4x the DSPF, each worker ~0.65x more (8 x 8,
  407 MB, on 7 GB: 4 workers; 16 x 16, 1.67 GB: 1). 1 below 200 nets. A number = exactly that many.
- pexreduce runs numpy's BLAS on one thread, always: the reduced netlist must not depend on the machine's core count
  (a multi-threaded linear solve rounds differently, and near-equal receiver merges could flip).
- block mode only (event mode cuts one path out of the netlist anyway); needs `reduce.lossless: true`.

| MAC array (ASAP7, xACT) | DSPF | memory: peak, time | stream: peak, time | stream, provenance false |
|---|---|---|---|---|
| 1 PE | 5 MB | 193 MB, 4 s | 89 MB, 3 s | |
| 2 x 2 | 25 MB | 589 MB, 17 s | 197 MB, 14 s | |
| 4 x 4 | 100 MB | 2147 MB, 77 s | 676 MB, 53 s | |
| 8 x 8 | 407 MB | out of memory (7 GB) | | 1615 MB, 172 s (4 processes; 2.65 GB with the workers) |
| 16 x 16 | 1.67 GB | out of memory | | 5923 MB, 1137 s (1 process) |

## Internal event (`mode: internal`)

A path INSIDE a block, between two internal nets, checked with the stimulus of your own block testbench (no trigger
pin, no hand-written stimulus). The yaml names a block-mode config (`source.config`), a trigger net and its edge, and
the target nets (keys: `docs/CLI_GUIDE.md`, "Internal event"). What the run does (`internal.py`):

1. **Source simulation**: your block testbench on the source level (`dspf`, or `reduced` + `tol`), with one node per
   net saved: the drain / source pin of the net's first device by name (a block port: the testbench net). The cut
   replays and probes each net at that same node, so the source and the cut are measured at the same point.
   `runs/<name>/source/sim`, cached.
2. **Trigger edge**: the mid-supply crossings of the trigger net (`edge`, `nth`, `window`, or nearest to `t`). A
   wrong choice prints the edges the net has.
3. **Path**: stages (channel-connected) reached forward from the trigger AND backward from the targets, through nets
   that switch in [trigger, trigger + window]; load stages = the other stages with a gate on a path net (their gate
   load and wiring stay). Not reached: the run names the nets the trigger does reach.
4. **Cut**: path + load transistors with their full DSPF RC (`cut/<TOP>_<name>.sp`). Every gate net of a kept
   transistor that no kept transistor drives is a boundary: its driver pin becomes a port driven by a PWL replay of
   your simulation at that pin (from t = 0, so the history is the same; the replay is cut at the window end with the
   value there interpolated, 12-digit times, error <= 0.1 % of the supply). A bulk net that no kept transistor drives
   (a switched well) is replayed too; so is a supply that moves in the window (else a DC source). Targets (and the
   trigger, with `boundary_stages` >= 1) become ports, and so does every block output port driven inside the cut,
   so every level is measured at the same point. A new port name is never the name of another node of the cut
   (case-insensitive). Coupling caps to removed nets go to the ground rail (the lowest supply of your simulation);
   with `aggressors: {replay: true}` (off by default) a removed net that switches keeps its coupling, to a port
   `AGG_<net>` replayed (PWL) from your simulation at its driver pin (below), not a logic input of the cut.
   Kept nets start from your simulation's values at t = 0 (nodeset). The testbench loads on those output ports are
   copied into the cut's testbench: every R, C, L and subckt instance connected to the port through its own nodes or
   to a rail (R + C chains, a WLPI, an inverter with its `.subckt`); an element that also touches another block port
   is not copied (the run says which).
5. **Levels**: the cut runs as a block (`cut/tb_<name>.sp`, `.measure`: `d_<target>` trigger -> target 50 % delay,
   `s_<target>` 10-90 % slew of the same transition, `pk_<target>` the peak of a target that glitches, max or min
   by the side it starts from). A target is measured on its first full edge after the trigger (it crosses
   mid-supply and reaches 90 % / 10 %), also when it comes back inside the window (a pulse: WL0 up while CLK is
   high, down after CLK falls); the run notes it. Only a target that never makes a full edge is a glitch (`pk_`,
   noted too). Levels: DSPF of the cut (reference), polygon, reduced tol. Each measure starts after the
   signal's previous crossing and ends at the window end; a measure that cannot be made on your simulation, or that
   fails on the cut's DSPF, stops the run (nothing is compared). Same report, GUI, monitor and waveform charts as
   block mode. The cut circuit is kept in `cut/circuit.pkl` (with the hash of the cut netlist): reruns, explain and
   what-if read it. The path is a relation in this simulation (nets that switch between trigger and targets), not a
   proof that the trigger alone causes the targets' edges.
6. **Two references, two errors**: the **reduction error** = each level vs the cut's DSPF (what reducing the cut
   changed: the Levels table); the **cut error** = the cut's DSPF vs your simulation (what cutting changed: coupling
   to removed nets, the ideal replay at the boundary), in the "Cut error" table; the **total error** = each level vs
   the full DSPF before the cut (cut + reduction: what you get). `summary.md`, the log and the GUI show every level
   against both references ("Every level against both references"); `verify.target` judges the **total**, and the
   exit code follows it. The full-DSPF reference is your simulation when `source.level: dspf`. With
   `source.level: reduced` your simulation is a reduced netlist and is named so (it is not the full DSPF): the full
   DSPF is measured with the same trigger edge and targets, `source.full_reference: auto` (default: the block
   run's full-DSPF simulation, when it matches; else no total, and the reduction is judged as before), `true`
   (simulated here when the block run has none), `false` (never).
7. **Aggressors** (`aggressors: {replay: true, min_cc: 0.01f}`, off by default; also per event): a removed net that
   couples to the cut by `min_cc` or more in total and swings more than 10 % of the supply up to the window end is
   replayed at its driver pin; the rest (static or small) goes to ground and is reported as the residual (fF, nets).
   The run notes the grounded coupling when it is off. An aggressor is replayed at its driver pin: replaying the
   Cc-weighted waveform of its coupling nodes instead was tried and gave the same result within 0.01 ps (and needs
   every node saved in the source run). The replay matters most on a cut whose trigger is driven by a real stage
   (`boundary_stages` >= 1).
9. **Sampling floor**: the cut is replayed from the source run's stored points, and the measures interpolate
   between them. When the source stores fewer than 10 points on the 10-90 % edge of the trigger or a target, the
   run notes it: cut errors of a few tenths of a ps are then sampling noise, not physics. A max step in the
   testbench `.tran` (`.tran 1p 2.5n 0 0.2p`) lowers the floor.
8. **pi level** (`levels: {pi: {sim: true}}`, off by default): one C1-R-C2 per net of the cut from the finest
   reduced level (as in event mode), information only (never fails the run).

Measured on VENDFSM (216 transistors, 0.7 V, 25 °C, source = DSPF):

| event | path / load stages | cut (R / C / Cc / MOS) | cut error worst | reduced tol 0.3 worst |
|---|---|---|---|---|
| XFV/CLKN fall -> VEND (flop clock to output, port with OUTPI load) | 5 / 1 | 345 / 359 / 345 / 26 | 0.99 % | 0.14 % |
| NZ fall -> VP, VD (two gates) | 4 / 1 | 573 / 997 / 446 / 24 | 0.37 % | 0.36 % |
| S1 fall -> CD, source reduced, boundary_stages 1 | 3 / 3 | 889 / 1642 / 696 / 30 | 2.58 % | 0.31 % |

With aggressor replay (cut error = the cut DSPF vs the full DSPF before the cut; source testbench as given, its
edges stored every 1.5-4 ps, and with a max step of 0.2 ps):

| event | aggressors | cut error, testbench as given | cut error, max step 0.2 ps |
|---|---|---|---|
| XFV/CLKN fall -> VEND | off / replay | 0.91 % / 0.18 % | 0.93 % / 0.05 % |
| NZ fall -> VP, VD | off / replay | 0.38 % / 0.59 % | 0.40 % / 0.24 % |
| NZ fall -> VP, VD, boundary_stages 1 | off / replay | 7.34 % (FAIL) / 0.67 % | 7.38 % (FAIL) / 0.10 % |

With the testbench as given, every replayed cut error is about 0.1-0.2 ps: the sampling floor (item 9). That
made NZ -> VP, VD look worse with replay (0.59 %, a 0.11 ps error on a 19 ps slew); with a finer source the
replay helps in every case.

boundary_stages 1 drives the trigger NZ by its real stage, so 0.53 fF of its 1.26 fF goes to ground when
aggressors are off: the trigger falls faster and the targets come 3.6 ps early. With a reduced source the same
event first looked like a source-reduction error; the full-DSPF reference showed the source agrees (61.5 vs
61.6 ps) and the cut is the error.

With a CDL in the source config: the reduced schematic of the cut is drawn with its cells; the pre-layout page is
the cut's CDL (`cut/<TOP>_<name>.cdl`: the source top reduced to the instances that hold a kept transistor, whole
cells). `levels: {cdl: {sim: true}}` (GUI: the CDL row; off by default) also simulates the cut with no parasitics:
the same transistors as the cut's DSPF, every net an ideal wire (`cdl/<TOP>_<name>_cdl.sp`, info only, like the
CDL level of a block run). Explain and what-if work on an internal run as on a block run (stages = the cut's cells; what-if runs
the cut's testbench: the replayed boundary, your measures); they read `cut/block_config.json`, written by `run`.

Run it after the block run: the internal event reuses what the block run made, when it still matches.
- The source simulation (full DSPF): the block run's `dspf/sim`, when it is the same deck (save lines aside), its
  last result is newer than the deck, every file it reads (nested includes, `.lib` corners) and the simulator
  arguments are unchanged (its reuse key), the result reaches the deck's stop time, and it saved every node the cut
  needs. A testbench without `save` lines saves every
  node; with its own `save` lines the block run has only those, and the internal event simulates the source itself
  (once; then that result is reused). The log says which.
- `source.level: reduced`: the block run's reduced netlist of that tol (and its simulation, under the same rules).
- With `levels: {cdl: {sim: true}}`: the full CDL (pre-cut) is measured too, with the same trigger edge and targets
  (the block run's `cdl/sim` reused under the same rules). The Cut error table then has the columns full DSPF (your
  simulation), cut DSPF, error, full CDL, cut CDL.
`--rerun source` simulates the source (and the full CDL) again whatever the block run has.

A large DSPF (the stream engine, `reduce.engine` of the source config, auto from 200 MiB): the DSPF is indexed
once (no R / C in memory), the path is found from the transistors, and only the cut's nets are read from the file.
`source.level: reduced` then needs the source block run first (its reduced netlist is used).

CLI: `--events NAME ...` runs only those events of an `events:` list (each in its own folder); `--sim none` builds
the cut and its netlists without simulating them (the source is still simulated: the cut needs it); a `simulator:`
section in the internal yaml (jobs, path, ...) overrides the source config's. `boundary_stages` and `monitor` may be
given per event in `events:`.

Limits now: a SPICE testbench (`.sp`) for the source.

**An event config as the source.** `source: {config: <event yaml>, event: <its event name>}` (default: the first
event): the event's stimulus (supplies, static pins, preamble, trigger edge, loads, temperature, models, init) is
written as a SPICE testbench (`source/tb_event_<event>.sp`) and the rest is the same as with a block config. Event
runs keep no full-DSPF waveforms of every node, so the source is simulated once by the internal event (then reused).
Checked on dff4: CLK -> OUT0 / OUT1 on that source within 0.6 ps of the event run's full DSPF (driver pin vs port).

## Measured (ASAP7, xACT 3D DSPF, Spectre 20.1, TT, 0 °C, tol 0.3, coupling auto)

Only VENDFSM ships as a demo; the other rows are development test vehicles (not in this repository).

| block | testbench | DSPF R / Cc | reduced R / Cc | polygon worst | reduced worst |
|---|---|---|---|---|---|
| BOTHEND (wire driven from both ends, 4 receivers) | IN pulse, 10 measures | 306 / 151 | 13 / 34 | 0.15 % | 1.29 % |
| XTALK (victim between two aggressors) | glitch + 6 delays | 309 / 267 | 11 / 59 | 1.10 % | 1.07 % |
| CLKTREE (8 flops) | CLK -> Q, skew | 2632 / 3168 | 105 / 740 | 0.05 % | 0.65 % |
| LSHIFT (0.4 -> 0.7 V) | delays, slew, VDDH charge | 682 / 616 | 13 / 96 | 0.28 % | 0.49 % |
| VENDFSM (start state by nodeset) | CLK -> VEND, CR1 | 2783 / 3855 | 107 / 918 | 0.00 % | 0.50 % |
| WLDEC6 (5 addresses) | CLK -> WL, slew, glitch | 11868 / 15210 | 441 / 3728 | 0.86 % | 2.09 % |

The SRAM array (128x40, 483k R) builds within 4.8 GB: reduced 261 s / 2.6 GB, polygon 66 s / 3.3 GB (VDD/VSS lumped
as ideal rails). Not simulated here.
