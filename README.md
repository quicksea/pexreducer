# pexreduce

Event-driven reduction of post-layout RC (DSPF) for a critical path. It comes with explain, what-if and HTML
reports. Deterministic Python; no LLM in the flow.

- **Input:** Calibre xACT DSPF + CDL + one YAML config.
- **Simulator:** Cadence Spectre (BSIM-CMG).
- **Output:** two verified netlist levels per event:
  - **polygon**: one R per layer shape; ~0.4 % worst delay/slew error vs the full DSPF;
  - **reduced**: a few R per net; ~0.5–1.1 % at tol 0.3;
  - plus per-element provenance back to the original DSPF.

| example | R: path cut / polygon / reduced | worst error vs full DSPF |
|---|---|---|
| WLDEC6 CLK→WL41 | 2090 / 1221 / 31 | 0.385 / 0.387 / 0.441 % |
| DFF ×4 CLK→Q | 1368 / 864 / 39 | 0.002 / 0.002 / 1.125 % |
| latch ×4 CLK→Q | 1071 / 664 / 30 | 0.217 / 0.216 / 0.462 % |
| 2-bit adder tree P0→Z | 1552 / 967 / 42 | 0.614 / 0.614 / 0.537 % |

## Documents
- `docs/pexreduce_deck.html`: slides covering:
  - architecture, files and outputs;
  - the reduction algorithm with equations (what each level preserves: DC resistance, total C, Elmore delay);
  - user guide, command / config / change-file reference;
  - known issues and future plans.

  Open it in a browser; arrow keys to page, `P` to print to PDF.
- `docs/HANDOFF.md`: for the next developer or LLM session: rules, layout, regression numbers, gotchas, open work.
- `docs/EVENT_AND_COUPLING.md`: how an event is treated: trigger, which outputs count (rise / fall / glitch), static
  and preamble pins, path / load / removed stages, and what happens to each coupling cap.
- `docs/OFFLINE_LLM_GUIDE.md`: using a local / offline LLM to write configs and what-if change files, or to port
  the tool to HSPICE / NanoSpice and StarRC / Glory. The tool works best when the DSPF prints the layer
  (name or number) and the coordinates of every R and C.

## Requirements
- Linux, Python ≥ 3.8, `pip install -r requirements.txt` (numpy, PyYAML).
- `spectre` on PATH for simulation. Without it, `run --no-verify` writes the netlists only.
- Optional: Node.js + Analog Canvas (`emit.canvas.enable`). Off by default; SVG/HTML schematics are always written.

## Tutorial (start here)
Open **`pexreduce_quickdemo_tutorial.html`** in a browser. It walks through the three demo studies:
- what each step runs and what it means;
- what to look at, and what gets changed;
- whether the physics makes sense, checked by code from the measured change;
- charts, tables and the tool's own drawings.

Study 1 (the word-line decoder) goes step by step; the flip-flop and adder studies are compact. The page in this
folder was built from a full demo run. `./quickdemo.sh` rebuilds it from your own run (its last step).

## Quick demo
```bash
./quickdemo.sh            # 21 steps on three examples, ~3 min, then checks every result
./quickdemo.sh --step     # same, but explains each step and waits for Enter before running it
```
Each step is one plain `python3 -m pexreduce ...` command, with a comment on what it does and what to look at.
You can copy the commands from `quickdemo.sh` and type them yourself.
The last step, `python3 quickdemo_check.py`, compares the results with the reference numbers in
`quickdemo_expected.yaml` (±0.02 percentage points) and prints a PASS/FAIL table.

## Quick start (from this folder)
```bash
python3 -m pexreduce run configs/dff4_clk2q_tt0p5v_0c.yaml             # ~20 s -> runs/dff4_clk2q_tt0p5v_0c/report/index.html
python3 -m pexreduce explain configs/dff4_clk2q_tt0p5v_0c.yaml          # stage list
python3 -m pexreduce explain configs/dff4_clk2q_tt0p5v_0c.yaml --stage 1 --mode polygon
python3 -m pexreduce whatif configs/dff4_clk2q_tt0p5v_0c.yaml --stage 1 --dev NF=*2 --sim
python3 -m pexreduce whatif configs/dff4_clk2q_tt0p5v_0c.yaml --changes configs/whatif/dff4_stage1/c3_vt30_polygon.yaml
```
Each explain / what-if call also writes an HTML page; the list is in `runs/<name>/report/explain/index.html`.

## Example what-ifs (`configs/whatif/`)

**WLDEC6, `wldec6_stage3/`** (results are WL41 delay):

| change file | level | change | WL41 delay |
|---|---|---|---|
| `c2_vt30_polygon` | polygon | Vt −30 mV | −5.00 % |
| `c3_nmos_vt30_reduced` | reduced | NMOS Vt −30 mV | +0.22 % |
| `c4_2xfinger_reduced` | reduced | 2× fingers | −4.33 % |
| `c5_m4_AB_0p7_polygon` | polygon | M4 A–B R ×0.7 | −0.36 % |
| `c6_pi_AB_polygon` | polygon | parallel pi insert | +7.69 % |

**DFF ×4, `dff4_stage1/`** (clock buffer):

| change file | change | OUT0–OUT3 delay |
|---|---|---|
| `c2_2xfinger_reduced` | NF ×2 | −6.3 to −6.7 % |
| `c3_vt30_polygon` | Vt −30 mV | −2.5 % |
| `c4_v1_r_x2_path_polygon` | V1 R ×2 on the whole path | +0.04 % |

**Adder tree, `addtree2_z1/`** (Z1 critical path):

| change file | change | delay |
|---|---|---|
| `c1_drive_split_z1path_reduced` | weaker drive, per stage | Z1 ~+2 % per stage |
| `c2_ws1_m3_r_0p7_polygon` | WS1 M3 R ×0.7 | Z1 −0.01 % |
| `c3_xumj0_2xfinger_reduced` | XUMJ0 NF ×2 | Z1 −5.9 % |
| `c4_ws1_bad_via_polygon` | 500 Ω bad via | Z1 +0.17 % |

**Other examples:** `dff_multistage.yaml`, `dff_insert_polygon.yaml`, `dff_qn1_*.yaml`; insert subckts are in
`inserts/`.

## Contents
```
pexreduce/      the package           configs/    run configs, profiles/, whatif/
quickdemo.sh    step-by-step demo; quickdemo_check.py + quickdemo_expected.yaml check its results;
                quickdemo_tutorial.py -> pexreduce_quickdemo_tutorial.html (the tutorial page)
inputs/         DSPF + CDL examples   models/     ASAP7 7nm_TT.pm (BSD 3-Clause, ASAP7 PDK)
docs/           deck + handoff        runs/       created by the tool (git-ignored)
```

## License
BSD 3-Clause, see `LICENSE`. Exception: `models/7nm_TT.pm` is the ASAP7 PDK model and keeps its own BSD 3-Clause
notice (in the file header).
