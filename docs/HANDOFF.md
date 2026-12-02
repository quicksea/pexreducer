# pexreduce: handoff for another LLM session (Claude / GPT / Gemini / GLM / DeepSeek)

Read this first, then `docs/pexreduce_deck.html` (architecture, algorithm with equations, user guide, reference,
known issues, future plans; open it in a browser, arrow keys to page). This file says how to work on the project.

## 1. What the project is

`pexreduce` reduces the post-layout RC (DSPF) of a small macro to what one **event** (one trigger edge under fixed
inputs) uses, at two verified levels:
- **polygon**: one R per layer shape. It is exact in DC resistance, total C and first moment (Elmore); error vs the
  full DSPF is about 0.4 %.
- **reduced**: a few R per net, set by `tol`. It is exact in the path receiver's DC resistance and in total C; the
  Elmore error is bounded. Error is about 0.5–1.1 % at tol 0.3.

On top of that:
- `explain`: where each reduced R/C comes from (layer Pareto, original DSPF lines, chain drawing with node names).
- `whatif`: R/C layer scaling, element values, MOSFET parameters, R/C subckt inserts. Works at the reduced or polygon
  level, re-simulates base vs changed, and can split the change per stage.
- HTML reports: one page per run and one per explain / whatif call.

Environment: ASAP7 (BSIM-CMG level 72 v107 `7nm_TT.pm`), Calibre xACT DSPF, CDL, Cadence Spectre, Python 3 + numpy +
PyYAML. Optional: Node.js for Analog Canvas drawings.

## 2. Hard rules from the user (do not break)

1. **No LLM in the production flow.** Everything the tool writes is deterministic Python: notes, marks, highlights,
   drawings, reports. An LLM may only be an optional offline helper (e.g. propose a template that Python then checks).
2. **Inputs are SPF + CDL + YAML config.** Generating test inputs (configs, load subckts, insert files) is expected.
   Change tool code only for real gaps, and always re-check the WLDEC6 regression after a change (section 6).
3. **Do not interrupt running jobs.** When the user says "do not interrupt", queue the request and act after.
4. **Say what you changed by hand.** In a run folder, every command goes into `cmd.log` with its wall-clock time, via
   `scripts/logcmd`. Anything adjusted by hand (configs written, folders deleted, a tool refresh) gets a `#` note.
5. **Verify, don't claim.** A result is a simulation result, not an estimate. If something was not run, say so.
6. **Ask before you build** when the user writes "do not work yet": discuss only.
7. Keep a progress log (README) updated with each step.
8. Do not use Analog Canvas in try-out runs unless asked.

## 3. Where things are (this release)

```
pexreduce/            the package (see deck slide 4 for every file)
configs/              four example run configs (WLDEC6, DFF x4, latch x4, adder tree), configs/profiles/ (PDK profile)
configs/whatif/       change files: wldec6_stage3/ dff4_stage1/ addtree2_z1/ + multi-stage / insert examples;
                      inserts/ = small R/C subckts for --insert
inputs/               Calibre xACT DSPF + CDL of the four examples, loads_wlpi.sp (WL pi load)
models/7nm_TT.pm      ASAP7 BSIM-CMG TT model (BSD 3-Clause, header in the file)
docs/                 this file, pexreduce_deck.html, canvas_repair_guide.md
runs/                 created by the tool (not in git)
```
The original development machine also had the layout projects (asap7_wldec, asap7_dffchain, ...) and the Analog
Canvas repo (analog-canvas/, scripts/canvas-local.mjs; set PEXREDUCE_CANVAS_CLI to use it). They are not part of
this release.

## 4. How to run (from the release root; Linux + Spectre on PATH)

```bash
python3 -m pexreduce run configs/wldec6_a41_tt0p5v_0c.yaml          # ~46 s, writes runs/<name>/report/index.html
python3 -m pexreduce explain configs/wldec6_a41_tt0p5v_0c.yaml --stage 3 [--mode polygon]
python3 -m pexreduce whatif  configs/wldec6_a41_tt0p5v_0c.yaml --stage 3 --scale M4.R=0.7 --sim
python3 -m pexreduce whatif  configs/wldec6_a41_tt0p5v_0c.yaml --changes configs/whatif/wldec6_stage3/c6_pi_AB_polygon.yaml
```
Full CLI and config reference: deck slides 15-17; the `whatif.py` docstring is the authoritative change-file spec.
When working in a separate try-out folder, log every command with its wall-clock time and note hand edits
(the user's practice: a `cmd.log` per folder).

**Self-check after any code change:** `./quickdemo.sh` (21 steps, ~3 min). Its last step, `quickdemo_check.py`, compares 27
results with `quickdemo_expected.yaml`; exit 0 = all match.
Its step 23, `quickdemo_tutorial.py`, rebuilds `pexreduce_quickdemo_tutorial.html`. That is the teaching page: numbers and
drawings are read from `runs/`; the teaching text and the expected physics direction of each what-if are in its
`STUDIES` list. If you add or change a demo step, update `STUDIES` and `quickdemo_expected.yaml` together.

## 5. Architecture in one paragraph

1. **Parse** the DSPF into the IR in `ir.py`: R with layer, bbox and original names; C ground or coupling; MOSFETs.
2. **Discover** the event: simulate an ideal-wire netlist and classify each net (rise, fall, static, glitch).
3. **Classify** devices into channel-connected stages. Trace back from the outputs to find PATH stages; stages whose
   gates sit on path nets are LOAD; the rest are removed.
4. **Cut**: keep PATH + LOAD devices with the full RC of their nets. Tie settled gate nets to a rail. Coupling to
   static nets becomes ground C (Miller 1, exact).
5. **Lossless cleanup** (exact).
6. **Polygon level** (`reduce/polygon.py`): same-layer series/parallel merge, with caps split by position.
7. **Reduced level** (`reduce/netblock.py`): per net, R = G⁻¹ from the driver; agglomerative receiver tree;
   compression at tol·Rmax; caps placed by resistance height.
8. **Emit** readable netlists and schematics, plus provenance and the saved state (`state.py`).
9. **Verify** every level against the full DSPF in Spectre and write the HTML report.

`explain` / `whatif` load the saved state (0.2–0.5 s) instead of rebuilding (~20 s on WLDEC6, mostly reloading the
discovery waveforms; the DSPF parse itself is 0.3 s).

Each run report also has a **path waterfall** and **neighbour panels** (`emit/waves.py`, from the full-DSPF
simulation; drawing only, no effect on netlists or results).
Event semantics (outputs, rise / fall / glitch, static and preamble pins, coupling-cap treatment and its limits):
`docs/EVENT_AND_COUPLING.md`.

## 6. Regression you must keep

| example (config) | path cut | polygon | tol 0.3 |
|---|---|---|---|
| WLDEC6 A41 (`wldec6_a41_tt0p5v_0c.yaml`) | 0.385 % | 0.387 % | 0.441 % |
| DFF ×4 (`dff4_clk2q_tt0p5v_0c.yaml`) | 0.002 % | 0.002 % | 1.125 % |
| latch ×4 (`latch4_clk2q_tt0p5v_0c.yaml`) | 0.217 % | 0.216 % | 0.462 % |
| adder tree (`addtree2_p0rise_tt0p5v_0c.yaml`) | 0.614 % | 0.614 % | 0.537 % |

Values are the worst |error| vs the full DSPF over delay and slew metrics. The WLDEC6 tol 0.3 per-metric errors are
−0.441 / −0.434 / −0.257 %. A code change that moves these without a reason is a regression.

Known what-if reference points:
- WLDEC6 stage 3:
  - XRB1 Vt −30 mV (`DELVTRAND +0.03`), polygon: WL41 −5.00 %.
  - NMOS only, reduced: +0.22 %.
  - NF ×2, reduced: −4.33 %.
  - M4 A–B R ×0.7, polygon: −0.36 %.
  - Parallel pi (240 Ω, 2×2.5 fF), polygon: +7.69 %.
- DFF stage 1 (CK):
  - XCB NF ×2: OUT −6.3 to −6.7 %.
  - Vt −30 mV: −2.5 %.
- Adder: XUMJ0 NF ×2: Z1 −5.9 %.

## 7. Gotchas learned the hard way

- **DELVTRAND sign:** `DELVTRAND > 0` lowers |Vt| for both NMOS and PMOS in this model. Checked in Spectre; check
  again for any new PDK.
- **Unknown parameter names:** Spectre silently ignores an unknown instance parameter (e.g. `idsmult`) with only a
  warning. The tool therefore refuses names outside `DEV_PARAMS`.
- **Reduced-level node names:** only driver and receiver-pin nodes exist (`QN1:drv`, `QN1:XOB1`). For insert points
  in the middle of a wire, use `--mode polygon`, whose node names appear in blue on the chain drawing.
- **An "R only" insert must be R only.** A user once expected a resistor and got a pi with caps; the caps dominated
  the delay change. State exactly what an insert file contains.
- **What-if output folders** are `<time>_<mode>_<net>`, one per call. Do not reuse names: an earlier version
  overwrote drawings.
- **What-if simulations** run in parallel (`simulator.jobs`, default 4). The unchanged base of each level is written
  and simulated once in `<event>/whatif/_base_<level>/`; Spectre's own cache key (deck + included files' size and
  modification time) skips it on later calls. The base netlist is rewritten only when its content changes. Each
  call folder still gets its own copy of `base.sp`.
- **The state cache** key covers the inputs (size + mtime), the config and the source of the modules that build the
  state, but not `whatif.py` / `explain.py`, which do not affect the state. If in doubt, delete
  `runs/<name>/<event>/state/`.
- **Spectre operating-point parse:** when the parser returns None, read `raw/opBegin.dc` directly.
- **Headless Firefox screenshots** need `--no-remote --profile <tmpdir>`. The resvg node binding takes options as
  `JSON.stringify(...)`.
- **The user writes briefly, with typos** ("pologon" = polygon, "cinfig" = config). Read for intent. Answer with
  concrete numbers and paths, short.

## 8. Open work (priority order, from the user)

Details for items 1–4 are in deck slides 19–20.

1. **HSPICE / NanoSpice backend and StarRC / Quantus adapters.** Netlists are already HSPICE syntax; add a sim
   backend interface (`write_tb`, `run`, `waveforms`) and DSPF/SPEF adapters to the same IR.
2. **GUI:** a local web app over the existing HTML pages. Path: stage table → explain → what-if form (writes the
   same YAML) → run queue → results. Click nodes to pick insert points.
3. **Readable transistor schematics by rules:** rails/rows; Euler-path device order; stacks; patterns (INV, NAND/NOR,
   AOI, TG, cross-coupled); Manhattan routing with a crossing/overlap checker. Labels only for rails and cross-page
   nets. An LLM may only propose templates offline, which Python checks.
4. **Analog Canvas in production:** pinned release, offline bundle or container, headless batch, SVG always as the
   fallback, knob-only repair loop (`docs/canvas_repair_guide.md`), import back placement only. Also: polygon-level
   router support and a licence check.
5. Lower priority: SRAM array harness, sensitivity sweeps, multi-corner runs, transmission-gate cell support.

## 9. Offline LLM use (configs, change files, porting)

See **`docs/OFFLINE_LLM_GUIDE.md`**. It covers:
- **Part A:** how an LLM writes run configs and what-if change files. Names are taken only from the tool's explain
  output; the tool itself checks the YAML.
- **Part B:** porting to HSPICE / NanoSpice (a sim backend module) and to StarRC / Glory / other extractors (an
  adapter module).
- What the DSPF must contain for the tool to work well: layer name or number per R, coordinates, the instance/pin
  section, ground vs coupling caps, no extractor reduction.
- Prompt templates for both parts.

## 10. How to report back to the user

- Lead with the result table: example, level, R/C/Cc/MOSFET, worst error, time.
- Give clickable paths (report `index.html`, explain history, drawings).
- State what you changed by hand and why.
- If a number looks surprising, explain the physics in one sentence. Example: an NMOS Vt decrease slows a rising
  output because the lower-Vt NMOS turns off later.
- Keep answers short; the user will ask for more.
