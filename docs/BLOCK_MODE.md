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
  measures: all                   # or a list of .measure names
simulator: {jobs: 2, args: [+aps]}              # args: added to every Spectre command line
output_dir: runs/{name}
```

`pexreduce check <config>` checks a block config too: the testbench exists, has `{NETLIST}` and `.measure` lines.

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
includes (size / time), or the content of that level's netlist changed (`discovery.reuse: false` to always rerun).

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
  depth-first walk. Needs `input.cdl`.
  A net whose receivers are far away is joined by labels: the driver stub ends in ▷ "to CELL.PIN ..." and each
  receiving pin carries the net name.
- **Hierarchical CDL** (a top subckt that instantiates blocks, e.g. an array of PEs, over a flat DSPF): the CDL is
  flattened to its leaf cells with the names a flat DSPF uses (`XPE1_0/XFA0`, net `XPE1_0/aqn0`; a block port takes
  the parent's net), so cell names work in explain / what-if / the stage list. The drawings follow the hierarchy:
  the reduced schematic has one page per instance (`index.html` = the top subckt with every block as a box and RC on
  the top-level nets; `inst_<path>.html` per block instance with its own parasitics, local names, ports shown as
  `PIN (net)`); the pre-layout schematic one page per subckt (`sub_<subckt>.html`). Click a box to open its page.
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
