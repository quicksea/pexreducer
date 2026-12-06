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
2. **Inputs are SPF + CDL + YAML config.** No extractor is run: DSPF files are given (the demo ones ship). Generating test inputs (configs, load subckts, insert files) is expected.
   Change tool code only for real gaps, and always re-check the WLDEC6 regression after a change (section 6).
3. **Do not interrupt running jobs.** When the user says "do not interrupt", queue the request and act after.
4. **Say what you changed by hand.** In a run folder, every command goes into `cmd.log` with its wall-clock time, via
   `scripts/logcmd`. Anything adjusted by hand (configs written, folders deleted, a tool refresh) gets a `#` note.
5. **Verify, don't claim.** A result is a simulation result, not an estimate. If something was not run, say so.
6. **Ask before you build** when the user writes "do not work yet": discuss only.
7. Keep a progress log (README) updated with each step.
8. Do not use Analog Canvas in try-out runs unless asked.
9. **Never touch the user's GUI server or their configs / runs** in a try-out folder: refresh code and docs only, then
   ask the user to restart the GUI. Commit / push only when the user asks; git author "Alex Liu".

## 3. Where things are (this release)

```
pexreduce/            the package (see deck slide 4 for every file); gui/ = the local web app
configs/              four example run configs (WLDEC6, DFF x4, latch x4, adder tree) with a levels: section;
                      configs/profiles/ (asap7_xact.yaml, pdk_template.yaml)
configs/whatif/       change files: wldec6_stage3/ dff4_stage1/ addtree2_z1/ + multi-stage / insert examples;
                      inserts/ = small R/C subckts for insert: in a change file
inputs/               Calibre xACT DSPF + CDL of the four examples, loads_wlpi.sp (WL pi load)
models/7nm_TT.pm      ASAP7 BSIM-CMG TT model (BSD 3-Clause, header in the file)
docs/                 this file, pexreduce_deck.html (algorithm), pexreduce_gui_deck.html, CLI_GUIDE.md,
                      PORT_HANDOFF.md, OFFLINE_LLM_GUIDE.md, EVENT_AND_COUPLING.md, canvas_repair_guide.md
demo_new_case.sh      a case from zero (write, check, run, explain, what-if, sweep; PASS/FAIL table)
runs/                 created by the tool (not in git)
```
The original development machine also had the layout projects (asap7_wldec, asap7_dffchain, ...) and the Analog
Canvas repo (analog-canvas/, scripts/canvas-local.mjs; set PEXREDUCE_CANVAS_CLI to use it). They are not part of
this release.

## 4. How to run (from the release root; Linux + Spectre: simulator.path, PEXREDUCE_SPECTRE or PATH)

```bash
python3 -m pexreduce selftest                                         # 2 s; --sim spectre: the simulator works
python3 -m pexreduce check configs/wldec6_a41_tt0p5v_0c.yaml
python3 -m pexreduce run configs/wldec6_a41_tt0p5v_0c.yaml          # ~60 s, writes runs/<name>/report/index.html
python3 -m pexreduce explain configs/wldec6_a41_tt0p5v_0c.yaml --stage 3 [--mode polygon|pi]
python3 -m pexreduce whatif  configs/wldec6_a41_tt0p5v_0c.yaml --changes configs/whatif/wldec6_stage3/c6_pi_AB_polygon.yaml [--check]
python3 -m pexreduce gui                                              # local web app over these commands
```
CLI rule (v0.2): YAML describes the experiment (run config; what-if change file incl. sim / each / full / event / tol /
exact); the command line only picks what to do in this call: `run --events --sim --netlists`, `explain` selectors,
`whatif --changes FILE --check`. Removed in v0.2: run --tol --jobs, all whatif change / scope / sim flags, --canvas.
Full CLI and config reference: `docs/CLI_GUIDE.md`; the `whatif.py` docstring is the authoritative change-file spec.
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
9. **Pi level** (`reduce/pi.py`): from the reduced level, one C1 - R - C2 per net; R = driver -> path receiver,
   caps split by shared resistance (total C and Elmore to the receiver kept exactly); provenance kept.
10. **Verify** the levels `levels:` asks for (and the CDL, as is) against the full DSPF and write the HTML report.

The simulator and the DSPF reader are chosen in one place, `backends.py` (`simulator.backend`, `input.format`);
`portcheck.py` checks a new one (`selftest --adapter`, `selftest --sim`). Ports: `docs/PORT_HANDOFF.md`.

`explain` / `whatif` load the saved state (0.2–0.5 s) instead of rebuilding (~20 s on WLDEC6, mostly reloading the
discovery waveforms; the DSPF parse itself is 0.3 s).

Each run report also has a **path waterfall** and **neighbour panels** (`emit/waves.py`, from the full-DSPF
simulation; drawing only, no effect on netlists or results).
**Block mode** (`mode: block`, `block.py`, `docs/BLOCK_MODE.md`): no trigger, no discovery, no path cut. The whole
netlist is reduced (polygon; netblock with all devices and nets, coupling placement `auto`); the user's testbench
runs on every level (`{NETLIST}` placeholder) and its `.measure` results are compared with the full DSPF.
Explain / what-if / schematics work on block runs through stand-ins (`block.BlockEvent`, `block.BlockSel`: every input
port a source, every transistor kept); stages = cells in logic-depth order (`canvas_gate.levels_bfs`, loops cut at
flip-flops); what-if simulates the user's testbench (`whatif._simulate_block`).

Event semantics (outputs, rise / fall / glitch, static and preamble pins, coupling-cap treatment and its limits):
`docs/EVENT_AND_COUPLING.md`.

## 6. Regression you must keep

| example (config) | path cut | polygon | tol 0.3 | pi (info) | CDL (info) |
|---|---|---|---|---|---|
| WLDEC6 A41 (`wldec6_a41_tt0p5v_0c.yaml`) | 0.385 % | 0.387 % | 0.441 % | 0.339 % | 58 % |
| DFF ×4 (`dff4_clk2q_tt0p5v_0c.yaml`) | 0.002 % | 0.002 % | 1.125 % | 0.974 % | 51 % |
| latch ×4 (`latch4_clk2q_tt0p5v_0c.yaml`) | 0.217 % | 0.216 % | 0.496 % | 0.687 % | 48 % |
| adder tree (`addtree2_p0rise_tt0p5v_0c.yaml`) | 0.614 % | 0.614 % | 0.554 % | 0.575 % | 52 % |
| VENDFSM block mode (`vendfsm_block_tt0p5v_0c.yaml`) | – | 0.001 % | 0.496 % | – | INFO |

Values are the worst |error| vs the full DSPF over delay and slew metrics. The WLDEC6 tol 0.3 per-metric errors are
−0.441 / −0.434 / −0.257 %. A code change that moves these without a reason is a regression.
Simulator acceptance: `selftest --sim spectre` = inverter delay 13.325 ps, slew 18.396 ps (ASAP7 TT, 0.7 V, 25 °C).
Stress test (pi level, 0.5 V 0 °C): pi with R = C = 0 equals the CDL within +0.11 / 0.00 / −0.82 % (WLDEC6 / DFF /
adder); the full DSPF with R = C = 0 equals the CDL exactly.

Known what-if reference points:
- WLDEC6 stage 3:
  - XRB1 Vt −30 mV (`DELVTRAND +0.03`), polygon: WL41 −5.00 %.
  - NMOS only, reduced: +0.22 %.
  - NF ×2, reduced: −4.33 %.
  - M4 A–B R ×0.7, polygon: −0.36 %.
  - Parallel pi (240 Ω, 2×2.5 fF), polygon: +7.69 %.
- DFF stage 1 (CK):
  - XCB NF ×2: OUT −6.3 to −6.7 % (OUT1 −6.28 % since the gate-finger split, v0.3).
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
- **`spectre` is a link to Cadence's launcher** (`.cdnWrapperIndep`), which finds its install by the name it is
  called with: never resolve the link (`simulator.path` is kept as written, made absolute only).
- **Choice-valued keys must be checked, not compared.** Before v0.2, `trigger.edge: rising` was silently simulated as a
  falling trigger (anything but `rise` counted as fall); likewise unknown `verify.metrics` types, `at` values and
  `init.mode`. The loader now refuses them. Any new key with a fixed set of values: refuse the rest in `config.load`.
- **CDL port names may differ in case** (`clk` vs `CLK`); Spectre is case-sensitive in `save`. The deck writes the
  netlist's own spelling and the waveform reader maps the names back.
- **Headless Firefox screenshots** need `--no-remote --profile <tmpdir>`. The resvg node binding takes options as
  `JSON.stringify(...)`.
- **The user writes briefly, with typos** ("pologon" = polygon, "cinfig" = config). Read for intent. Answer with
  concrete numbers and paths, short.

## 8. Open work (priority order, from the user)

Details: deck slides 22–23.

1. **NanoSpice backend and Glory reader** in the production environment, following `docs/PORT_HANDOFF.md` (the
   lookup table and the port checks are in place since v0.2).
2. **Readable transistor schematics by rules:** rails/rows; Euler-path device order; stacks; patterns (INV, NAND/NOR,
   AOI, TG, cross-coupled); Manhattan routing with a crossing/overlap checker. An LLM may only propose templates
   offline, which Python checks.
3. **Analog Canvas in production:** pinned release, offline bundle, headless batch, SVG always as the fallback.
4. GUI: compare panel across what-if files; shared-server mode.
5. Lower priority: unit tests + CI, SRAM array harness, multi-corner runs, transmission-gate cell support.

## 9. Offline LLM use (configs, change files, porting)

- `docs/OFFLINE_LLM_GUIDE.md`: rules and prompts for writing run configs and change files (names only from the
  tool's explain output; the tool checks the YAML: `check`, `whatif --check`).
- `docs/CLI_GUIDE.md`: every command and key. `demo_new_case.sh`: a complete worked example.
- `docs/PORT_HANDOFF.md`: NanoSpice / Glory ports: contract, sample files, the self-test ladder.

## 10. How to report back to the user

- Lead with the result table: example, level, R/C/Cc/MOSFET, worst error, time.
- Give clickable paths (report `index.html`, explain history, drawings).
- State what you changed by hand and why.
- If a number looks surprising, explain the physics in one sentence. Example: an NMOS Vt decrease slows a rising
  output because the lower-Vt NMOS turns off later.
- Keep answers short; the user will ask for more.
