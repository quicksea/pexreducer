# pexreduce

Event-driven reduction of post-layout RC (DSPF) for a critical path, with explain, what-if and HTML reports.
Deterministic Python; no LLM in the flow. Author: Alex Liu. License: BSD 3-Clause.

- **Input:** a DSPF file (Calibre xACT format) + CDL + one YAML config. The demo inputs are included.
- **Simulator:** Cadence Spectre (BSIM-CMG).
- **Output:** netlist levels per event, each simulated and compared with the full DSPF:
  - **path cut**: the path with its full RC, nothing reduced;
  - **polygon**: one R per layer shape;
  - **reduced**: a few R per net (tol 0.3);
  - **pi**: the simplest, one C1-R-C2 per net (total C and Elmore delay kept; shown as info);
  - **CDL**: the pre-layout netlist as it is, no parasitics (shown as info: how much the wiring adds).
- Every element traces back to the original DSPF elements and layers.

| example (0.5 V, 0 °C) | R: path cut / polygon / reduced / pi | worst error vs full DSPF | CDL (no RC) delay |
|---|---|---|---|
| WLDEC6 CLK→WL41 | 2090 / 1221 / 31 / 9 | 0.385 / 0.387 / 0.441 / 0.339 % | −58 % |
| DFF ×4 CLK→Q | 1368 / 864 / 51 / 35 | 0.002 / 0.002 / 1.125 / 0.974 % | −51 % |
| latch ×4 CLK→Q | 1071 / 664 / 38 / 27 | 0.217 / 0.216 / 0.496 / 0.687 % | −48 % |
| 2-bit adder tree P0→Z | 1552 / 967 / 42 / 33 | 0.614 / 0.614 / 0.554 / 0.575 % | −52 % |

Configs: `configs/wldec6_a41_tt0p5v_0c.yaml`, `configs/dff4_clk2q_tt0p5v_0c.yaml`, `configs/latch4_clk2q_tt0p5v_0c.yaml`,
`configs/addtree2_p0rise_tt0p5v_0c.yaml` (protected in the GUI: copy one to start your own).

**Block mode** (`mode: block`), for blocks with no single trigger (state machines, level shifters, clock trees,
crosstalk): the whole netlist is reduced, your own testbench (`{NETLIST}` placeholder, `.measure` lines) runs on every
level, and each measure is compared with the full DSPF; an optional start state is set by nodeset / ic. Demo: vending
FSM (`configs/vendfsm_block_tt0p5v_0c.yaml`): polygon 0.001 %, reduced 0.496 % (R 2783 → 107). Gate-level schematic (a hierarchical CDL: one page per subckt), explain and what-if work on
the whole block too. See `docs/BLOCK_MODE.md`.

**Internal events** (`mode: internal`): from a net inside a block to others (`trigger.net: XFV/CLKN`,
`targets: [VEND]`), with the full RC of that path only. The block run is the source; the tool finds the stages
between the two, cuts them out and replays the boundary from the block run's simulation. Each level is shown
against the cut's DSPF and the full DSPF before the cut. Demo: `configs/vendfsm_int_clkn_vend_tt0p5v_0c.yaml`:
cut 0.183 %, reduced total 0.236 %.

**Large DSPFs**: `reduce.engine: stream` (automatic from 200 MiB) reads the DSPF one net at a time; `pexreduce check`
prints the memory plan for this machine. What changed in each version: `CHANGELOG.md`.

## Start here: the GUI
```bash
pip install -r requirements.txt
python3 -m pexreduce gui          # opens http://127.0.0.1:8765/ (local only)
```
- **Run:** pick a config, tick the levels to write and simulate, Run. The table shows every level against the full
  DSPF, with the path waterfall (click a net or a stage for explain / what-if).
- **Explain:** one stage at the polygon, reduced or pi level: what each R and C is made of (layers), with a drawing.
- **What-if:** change files (scale by layer, set values, device changes, inserts such as a soft open); several cases
  in one file for a sweep; results as a table with links to each page.
- **LLM prompt:** builds a prompt (with the element names of the stages you picked) for your own LLM to write a config
  or a change file; paste the answer back, Check, Save. The tool never calls an LLM.
- Removed items go to `trash/`; the example configs are protected.

## Tutorial
Open **`pexreduce_quickdemo_tutorial.html`** in a browser: the demo studies step by step, what each step means,
what to look at, and whether the physics makes sense (checked by code). `./quickdemo.sh` rebuilds it from your own run.

## Quick demo (command line)
```bash
./quickdemo.sh            # self-test, then the steps on four examples (~3 min), then checks every result
./quickdemo.sh --step     # same, explains each step and waits for Enter
```
The last step, `python3 quickdemo_check.py`, compares the results with `quickdemo_expected.yaml` (±0.02 percentage
points) and prints a PASS/FAIL table.

## Command line
YAML describes the experiment; the command line only picks what to do in this call.
```bash
python3 -m pexreduce selftest                                            # imports + GUI checks, no simulator needed
python3 -m pexreduce check configs/dff4_clk2q_tt0p5v_0c.yaml             # config + files, before a run
python3 -m pexreduce run configs/dff4_clk2q_tt0p5v_0c.yaml               # -> runs/dff4_clk2q_tt0p5v_0c/report/index.html
python3 -m pexreduce run configs/dff4_clk2q_tt0p5v_0c.yaml --sim dspf,polygon,cdl --netlists polygon
python3 -m pexreduce explain configs/dff4_clk2q_tt0p5v_0c.yaml           # stage list
python3 -m pexreduce explain configs/dff4_clk2q_tt0p5v_0c.yaml --stage 1 --mode pi       # polygon | reduced | pi
python3 -m pexreduce whatif configs/dff4_clk2q_tt0p5v_0c.yaml --changes configs/whatif/dff4_stage1/c2_2xfinger_reduced.yaml --check
python3 -m pexreduce whatif configs/dff4_clk2q_tt0p5v_0c.yaml --changes configs/whatif/dff4_stage1/c2_2xfinger_reduced.yaml
```
Levels in the config (the GUI grid writes the same section):
```yaml
levels:
  dspf:     {sim: true}
  pathcut:  {netlist: true, sim: true}
  polygon:  {netlist: true, sim: true}
  reduced:  {sim: true}            # optional tol: [0.3]
  pi:       {netlist: true, sim: true}
  cdl:      {sim: true}
```
Each explain / what-if call also writes an HTML page; the list is in `runs/<name>/report/explain/index.html`.

## Example what-ifs (`configs/whatif/`)

| folder / change file | level | change | delay |
|---|---|---|---|
| `wldec6_stage3/c2_vt30_polygon` | polygon | Vt −30 mV | WL41 −5.00 % |
| `wldec6_stage3/c4_2xfinger_reduced` | reduced | 2× fingers | WL41 −4.33 % |
| `wldec6_stage3/c6_pi_AB_polygon` | polygon | parallel pi insert | WL41 +7.69 % |
| `wldec6_stage3/soft_open_sweep_pi` | pi | soft open 1k / 3k / 10k (one file, 3 cases) | +1.5 / +4.7 / +16.9 % |
| `dff4_stage1/c2_2xfinger_reduced` | reduced | NF ×2 | OUT1 −6.28 % |
| `dff4_stage1/c3_vt30_polygon` | polygon | Vt −30 mV | OUT1 −2.45 % |
| `addtree2_z1/c3_xumj0_2xfinger_reduced` | reduced | XUMJ0 NF ×2 | Z1 −5.85 % |
| `addtree2_z1/c4_ws1_bad_via_polygon` | polygon | 500 Ω bad via | Z1 +0.17 % |

The sweep: `configs/whatif/wldec6_stage3/soft_open_sweep_pi.yaml`. The rest of each folder, `dff_*.yaml` and the insert
subckts in `inserts/` are further examples.

## Known limits
- The reduced and pi netlists keep the path and its loads; transistors on quiet nets off the path are left out.
  With all R and C removed this is worth up to 0.8 % (adder tree, 88 of 264 transistors); with the wiring it is
  inside the level's error above.
- One moving input per event; other inputs must settle before the trigger (see `docs/EVENT_AND_COUPLING.md`).
- Internal events: tested on VENDFSM and DFF chains; on a large DSPF (the MAC arrays) the full flow is still to be
  proven. The cut's error has a floor set by how finely the source simulation stores its edges (a run note says so).
- Init nets mapped to CDL names (CDL simulation) are not covered by the demo.

## Documents
- `docs/pexreduce_deck.html`: architecture, the reduction algorithm with equations, user guide, reference, known
  issues. Open it in a browser; arrow keys to page, `P` to print to PDF.
- `docs/HANDOFF.md`: for the next developer or LLM session: rules, layout, regression numbers, open work.
- `docs/BLOCK_MODE.md`: block mode: config, testbench, what it writes, schematic / explain / what-if on a whole
  block, the reduced level, large DSPFs (stream engine), internal events, measured results.
- `CHANGELOG.md`: what changed in each version.
- `docs/EVENT_AND_COUPLING.md`: how an event is treated (trigger, outputs, static and preamble pins, couplings).
- `docs/pexreduce_gui_deck.html`: the GUI walkthrough with screenshots.
- `docs/CLI_GUIDE.md`: every command, config key and change-file key; what a run writes.
- `docs/OFFLINE_LLM_GUIDE.md`: using a local / offline LLM to write configs and change files.
- `docs/PORT_HANDOFF.md`: porting to NanoSpice / Glory (contract, sample files, the self-test ladder).
- `demo_new_case.sh`: creates a new case from zero and runs it (a worked example for people and LLMs).

## Requirements
- Linux, Python ≥ 3.8, `pip install -r requirements.txt` (numpy, PyYAML). A browser for the GUI and the pages.
- `spectre` for simulation: `simulator.path` in the run config, or `PEXREDUCE_SPECTRE=/path/to/spectre`, or on
  PATH (in that order). Check it with
  `python3 -m pexreduce selftest --sim spectre`. Without it, `run --sim none` writes the netlists only.
- No extraction tool is needed: the demo DSPF files are included (written by Calibre xACT). Your own designs need
  a DSPF in a format the tool reads (xACT today; other extractors: `docs/PORT_HANDOFF.md`).
- Optional: Node.js (`node --check` in the self-test; Analog Canvas drawings, off by default).

## Contents
```
pexreduce/      the package (gui/ = the local web app)      configs/    run configs, profiles/, whatif/
quickdemo.sh    step-by-step demo; quickdemo_check.py + quickdemo_expected.yaml check its results;
                quickdemo_tutorial.py -> pexreduce_quickdemo_tutorial.html (the tutorial page)
inputs/         DSPF + CDL examples   models/     ASAP7 7nm_TT.pm (BSD 3-Clause, ASAP7 PDK)
docs/           deck + guides         runs/, trash/, cmd.log   created by the tool (git-ignored)
```

## License and citation
BSD 3-Clause, Copyright (c) 2026 Alex Liu, see `LICENSE`. `models/7nm_TT.pm` is the ASAP7 PDK model and keeps its
own BSD 3-Clause notice (in the file header). To cite: `CITATION.cff`.
