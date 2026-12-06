# Using an offline LLM with pexreduce

pexreduce itself never calls an LLM. You may use a local or offline LLM **next to it**, for two jobs:

- **Part A:** writing and changing run configs and what-if change files (everyday use).
- **Part B:** porting the tool to another simulator (NanoSpice, HSPICE) or extractor format (Glory, StarRC):
  see `docs/PORT_HANDOFF.md` (contract, sample files to collect, the self-test ladder).

Give the LLM this file, `docs/CLI_GUIDE.md` (every command and key) and `demo_new_case.sh` (a complete worked example
that writes a config and change files from zero, checks them and runs them).

**What the environment needs:** Spectre (or a ported simulator) and Python. No extraction tool: pexreduce reads DSPF
files that are given to it, and the demo DSPF files ship with the release. Where Spectre is installed, the whole demo
runs as is: `python3 -m pexreduce selftest --sim spectre`, then `./demo_new_case.sh`, then `./quickdemo.sh`
(27 checks). Spectre's location: `simulator.path` in the run config, or `PEXREDUCE_SPECTRE`, or PATH.

## Rules for the LLM (paste these into its prompt)

1. **Write YAML, not netlists.**
   - Never edit a DSPF, CDL, or a generated netlist (`runs/**/*.sp`).
   - Never hand-edit results.
2. **Never invent names.**
   - Stage numbers, net, node, element, instance and device names must be copied from the tool's own output.
   - Where to find them: `explain --list`, `explain --stage K [--mode polygon|pi]`, the schematic pages.
   - If a name is not in that output, ask; do not guess.
3. **Only use the documented keys and parameters.**
   - Keys: `docs/CLI_GUIDE.md`, the docstring at the top of `pexreduce/whatif.py`.
   - MOSFET parameters: `NFIN NF M DELVTRAND IDS0MULT U0MULT` only (another PDK's names: `device_params` in the PDK
     profile, not in the change file).
4. **Let the tool check, then report what the tool printed.** Configs: `python3 -m pexreduce check CONFIG`.
   Change files: `whatif CONFIG --changes FILE --check`.
   - Run the command and read its output: changed elements, MOSFETs changed, "outside the scope: 0", insert summary.
   - The tool refuses unknown elements, nodes and parameters. An error means the YAML is wrong: fix the YAML, not the
     tool.
5. **One change file per question.** Name it after the question, e.g. `c5_m4_AB_0p7_polygon.yaml`. Start it with
   comments: `# file: c5_m4_AB_0p7_polygon` (the GUI fills its name box from it), `# question:` what it asks, and
   `# names:` how the names were found.
6. **Code changes only for a port (`docs/PORT_HANDOFF.md`), and only in the files it names.** After any code change
   run its self-test ladder; `./quickdemo.sh` must still end with "32 of 32 checks passed".

---

## Part A: writing configs and change files

### A1. A run config for a new design

**Ask the user first.** Before writing anything, check that the request and the example config give you each of
these. For every one that is missing, ask; do not assume:
- the DSPF, the CDL and the top subckt name;
- the supply rail names and their voltages, and the corner (model file, temperature);
- the trigger: pin, rise or fall, time, edge time;
- the value (0 or 1) of every other input pin, or the bus value (`"A[5:0]": "101001"`);
- whether a stored state is needed (flops, latches): which state, set how (`preamble` or `init`);
- the output loads (subckt and which pins), and how long to observe after the trigger.

Start from the closest file in `configs/` and change only these keys:

| key | what to fill in | where it comes from |
|---|---|---|
| `name` | short run name | your choice |
| `input.netlist`, `input.cdl`, `input.top` | DSPF, CDL, top subckt | your files (paths relative to the config) |
| `simulator.includes`, `temp` | model file, temperature | your PDK / corner |
| `supplies` | e.g. `{VDD: 0.5, VSS: 0}` | corner |
| `trigger` | `{pin, edge, t, tr}` | the event to study |
| `static`, `events[].set` | every other input pin, 0 or 1 (`"A[5:0]": "101001"` for a bus) | the event |
| `preamble` / `init` | if the event needs a stored state (flops, latches) | see `configs/dff4_*.yaml` |
| `loads` | output load subckt and pin pattern | design |
| `window` | time after the trigger to observe | longer at low VDD |

Check it: `python3 -m pexreduce run CONFIG --no-verify` runs fast, with no full-DSPF simulation. Then look at the
path in `runs/<name>/<event>/tol0.3/schematic/index.html`. If the path is wrong, the static pins or the trigger are
wrong.

### A2. A what-if change file

**Step 1.** Find the stage. Run `python3 -m pexreduce explain CONFIG`. This lists `stage K: NET: DRIVER -> RECEIVER`.

**Step 2.** Find the names you need.

| change | level | where the names come from |
|---|---|---|
| layer scale (`scale: {M4.R: 0.7}`, or a list of `{layers: ..., scope: ...}` rules) | either | layer names: `explain --stage K` ("all R of stage K, by layer") |
| one element (`set:`) | reduced | element names: `explain --stage K` (`R_<NET>_<RX>`) |
| one element (`set:`) | polygon | shape names: `explain --stage K --mode polygon` (`R_<NET>_<LAYER>_<i>`) |
| parallel insert (`between: [A, B]` + inline `netlist:`) | polygon | node names in blue on the chain drawing (`NET:123`) |
| parallel insert | reduced | only `NET:drv` and `NET:<receiver>` exist |
| series insert (`series: {element, end}`) | polygon | shape name from the chain list |
| MOSFET (`devices:`) | either | scope by stage / instance; device names as on the cell's transistor page (`XOB1/MM0@2`) |

**Step 3.** Write the file. Everything goes in the file: `mode`, `scope`, `scale` / `set` / `devices` / `insert`,
`sim`, and optionally `each`, `full`, `event`, `tol`, `exact` (unknown keys are refused; the command line only has
`--changes FILE` and `--check`). An insert carries its R/C subckt inline:

```yaml
insert:
  - between: ["RDEC_CLK1:247", "RDEC_CLK1:344"]    # ports a b connect to these nodes, in order
    netlist: |
      .subckt pi200 a b
      R1 a b 200
      C1 a 0 2.5f
      C2 b 0 2.5f
      .ends
```

**Levels** (`mode:`): `polygon` (one R per layer shape), `reduced` (a few R per net), `pi` (simplest: one C1 - R - C2
per net; elements R_<NET>_pi, C_<NET>_drv_pi, C_<NET>_rx_pi, Cc_<A>__<B>; nodes <NET>:drv and the path receiver pin).

**Several cases in one file** (a sweep, or alternatives): separate them with a line `---`, at most 20. Every case is
a complete change file (nothing is inherited) and starts with `# case: <label>`; every case needs `sim: true` to be
simulated. The tool checks every case first (one bad case refuses the file), then runs the cases one after another, each as its own what-if
(own page) and writes one summary table: case, delay / slew change per output.

Only R and C lines; there is no shorthand like `pi:` or `rc:`. In series instead: `series: {element: E, end: "NODE"}`
(the end of E on that node, or `end: 1` / `2`; port a goes on the element side), or `series: {node: N, move: [E1, ..]}`
(split node N; the listed elements move to the new side). `file: x.sp` (+ `values: {R1: 200}`) reuses a file instead. Copy the closest example in `configs/whatif/` and keep its layout:

```yaml
# file: c5_m4_AB_0p7_polygon
# question: what if the M4 run between A=RDEC_CLK1:247 and B=RDEC_CLK1:249 had 30 % less R?
# names: shapes R_RDEC_CLK1_M4_1.._5 from `explain --stage 3 --mode polygon` (chain between those two nodes)
mode: polygon
scope: {stage: 3}
set: {R_RDEC_CLK1_M4_1: "*0.7", R_RDEC_CLK1_M4_2: "*0.7", R_RDEC_CLK1_M4_3: "*0.7",
      R_RDEC_CLK1_M4_4: "*0.7", R_RDEC_CLK1_M4_5: "*0.7"}
sim: true
```

**Step 4.** Check it first, without simulating:
`python3 -m pexreduce whatif CONFIG --changes FILE.yaml --check`. Check:
- the changed elements listed are the intended ones;
- "MOSFETs changed: N" is the number you expected;
- "outside the scope: 0".

**Step 5.** Run it without `--check` (the file has `sim: true`) and report the delay change the tool prints. The result page is in
`runs/<name>/report/explain/`.

### A3. Physical meaning the LLM must not get wrong

- **Vt:** `DELVTRAND > 0` lowers |Vt| for NMOS and PMOS in the ASAP7 BSIM-CMG model. "Vt −30 mV" is `+0.03`. Check
  the sign again for another PDK by simulating one device.
- **Resizing:** `NF` / `NFIN` / `M` resize the transistor. Its extracted parasitics stay as drawn; the tool reports
  this.
- **Inserts:** an insert (inline `netlist:` or a file) holds plain R and C only. A "pi" adds caps, and caps usually dominate. If the user
  asks for "a resistor", insert R only.
- **Units:** values take SPICE suffixes (`2.5f`, `300`, `1k`). Factors are written `"*0.8"`; additions are `"+0.02"`.

### A4. Prompt template for Part A

```
You help write pexreduce change files (YAML). Follow the rules in OFFLINE_LLM_GUIDE.md.
Question: <e.g. "what if XRB1's NMOS had 30 mV lower Vt, at the reduced level?">
Config: <path>
Tool output you may use for names (copied below): <explain --list / explain --stage K output>
Example change file to copy the style from: <one file from configs/whatif/>
Write: the YAML file with header comments (# file: short_name, # question:, # names: where each came from),
and the command to run it.
```


### A5. A block-mode run config (`mode: block`)

Block mode reduces the whole netlist and runs **the user's own testbench** on every level (`docs/BLOCK_MODE.md`).
There is no trigger and no event: do not write `trigger`, `events`, `static`, `preamble`, `loads`, `window` or
`outputs`.

**Ask the user first.** The testbench is the user's: the tool cannot know its stimulus or what it measures. Before
writing anything, check that the request and the example config give you each of these. For every one that is
missing, ask; do not assume:
- the DSPF, the CDL (optional) and the top subckt name;
- the testbench file (path), and that it is ready:
  - it includes the netlist with `.include "{NETLIST}"`;
  - it instantiates the block by the top subckt name, with the ports in the DSPF order;
  - it has the `.measure` lines that should be compared;
- the instance name of the block in the testbench (e.g. `XDUT`);
- the supply rail NAMES, including every extra rail (e.g. `VDDL`, `VDDH`; the testbench drives their voltages);
- whether a start state is needed (flops, latches, state machines): which nets inside the block, at what voltage, and
  `nodeset` or `ic`;
- which measures are logic levels or glitches (judged on the difference, `verify.abs`, with a value in volts or
  seconds), and the relative target for the others (default 5 %);
- the reduction tolerance or tolerances (default 0.3).

Then start from the user's block config and change only these keys:

| key | what to fill in | where it comes from |
|---|---|---|
| `name` | short run name | your choice |
| `mode` | `block` (always) | |
| `input.netlist`, `input.cdl`, `input.top` | DSPF, CDL (optional), top subckt | the user's files (paths relative to the config) |
| `testbench` | the user's testbench file, as given | the user. **Never write or change a testbench**: its stimulus, moving pins and `.measure` lines are the user's choice. If the request needs a different testbench, say so and stop |
| `supplies` | rail NAMES only, e.g. `[VDD, VSS]` (the testbench drives the voltages) | the testbench |
| `reduce.tol` | e.g. `0.3`, or a list | |
| `levels` | only `polygon`, `reduced`, `cdl` (block mode has no `pathcut`, no `pi`) | |
| `init` | `instance` (the block's instance name in the testbench), `mode: nodeset` or `ic`, `nets: {NET: volts}` | stored state of flops / latches; net names from the DSPF, values in VOLTS (not 0 / 1 logic) |
| `verify.target`, `verify.abs` | relative tolerance; `abs: {measure: value}` for measures judged on the difference (logic levels, glitches) | measure names from the testbench's `.measure` lines |
| `simulator.jobs`, `simulator.args` | parallel runs; extra Spectre arguments | |

A corner change (voltage, temperature, models) is a change of the testbench, not of the config: say which testbench
lines the user must change, do not write them. Check the config with `python3 -m pexreduce check CONFIG` (it checks that
the testbench exists, has `{NETLIST}` and `.measure` lines).

### A6. What-if in block mode

The change file is the same (A2), with these differences:
- Levels: `mode: reduced` or `mode: polygon` only (no `pi`).
- Stage K = the output net of the K-th cell, cells in logic-depth order from the inputs (`explain --list`). Any net
  also by name; `scope: {inst: X}` for one instance (e.g. a flip-flop).
- The result is the change of every `.measure` of the user's testbench (e.g. `d_clk_vend 135.5p -> 148.3p (+9.46 %)`),
  not a delay / slew per output. Report those lines as the tool prints them; a measure that does not move may simply
  not be exercised by the testbench.

---

## Part B: porting to another simulator or extractor format

Moved to `docs/PORT_HANDOFF.md`: whether a port is needed at all, the module contract (`pexreduce/backends.py`),
the sample files to collect first, the self-test ladder (`selftest`, `selftest --adapter`, `selftest --sim`,
`demo_new_case.sh`, `quickdemo.sh`) and a prompt template.
