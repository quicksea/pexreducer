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
   - Where to find them: `explain --list`, `explain --stage K [--mode polygon|pi]`, the schematic pages,
     `pin_map.csv` of the run (a device pin's net and its DSPF / polygon / reduced node; the GUI's Name lookup
     tab adds the pi and CDL names and the stage).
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
   run its self-test ladder; `./quickdemo.sh` must still end with "37 of 37 checks passed".

---

## Part A: writing configs and change files

### A0. Keys per mode

A run yaml holds the common keys plus the keys of its `mode:`. A key of the other mode, or a misspelled one, is
ignored with a warning (`pexreduce check` and the run log print it, with the nearest valid name); never write one.

| mode | top-level keys | `verify:` | `discovery:` |
|---|---|---|---|
| all | `name mode input simulator reduce emit levels output_dir init verify supplies monitor reuse_from` | | |
| event | + `trigger window static events preamble outputs loads discovery` | `target metrics auto_tol reference fail_exit_code` | `toggle settle settle_window reuse` |
| block | + `testbench discovery` | `target abs fail_exit_code` | `reuse` |
| internal | + `source trigger targets window boundary_stages events discovery` | `target abs fail_exit_code` | `toggle reuse` |

`reduce:` keys: `lossless tol r_floor engine provenance jobs coupling max_net_nodes max_leaves reuse`, plus `loads`
in event mode. `simulator:` also takes `reuse` and `reuse_from` (see Reuse below). Block mode has no `verify.measures`: every `.measure` in the testbench is compared, so the measures
are written in the testbench `.sp`, never in the yaml. `config.resolved.yaml` in the run folder shows the keys
the mode read, with their values.

`monitor:` (both modes) names nodes whose waveform is saved on every simulated level and drawn level over level
(`monitor/<name>.svg`, `monitor/monitor.csv`: the node used on each level, largest voltage difference, shift of the
50 % crossing vs the full DSPF):

```yaml
monitor: [CK, XFF0/PD1, "MXFF0/MM5:g"]          # a net, a net inside a cell, a device pin (quote names with ':')
monitor: {instance: XDUT, nodes: [PP30]}         # block mode: the block's instance in the testbench (default:
                                                 # init.instance, else the X line of the top subckt in the testbench)
```

Block mode without a `monitor:` key watches the nodes of the testbench's `.measure` lines (`v(NODE)`) by default;
write `monitor:` only for other nodes (a list replaces the default; `monitor: []` turns it off). Every node stays saved as well; to save fewer nodes the user edits the testbench `.sp` (its own `save` lines; the `monitor:` nodes are still added to them), never the yaml.

A name is a DSPF net (watched at one MOSFET pin of the net: the same point on every level), a device pin
`DEVICE:PIN` (`d g s b`), the DSPF terminal node (`XFF0/MM5:g`), or a port. Copy names from the Name lookup tab,
`pin_map.csv` or `explain --list`; never make one up. `pexreduce check` names the ones that are not in the last run's
netlists. In event mode a net must be on the kept path or load devices. Ask the user which nodes to watch when the
request does not say; the nets the user picked in the GUI (the prompt lists them) are the natural candidates.

**Reuse (default on; do not turn it off unless asked).** Netlists built before with the same inputs and netlist
settings, and simulations with the same deck and included files, are reused (this run folder or another run under
the project's `runs/`), matched by the CONTENT of the files, never by run name, config name or path. Block mode: PVT,
the testbench and its `.measure` lines do not matter for the netlists, so a corner copy of a config reuses the
netlists and simulates again; a copy that only changes `name`, `monitor` or `verify` costs nothing new. Event mode:
the netlists are reused only when the run YAML is the same as written (name and PVT included). To force a level:
`--rerun netlists,dspf,...` (GUI: the rerun column of the Run page). Off: `reduce: {reuse: false}` (netlists),
`simulator: {reuse: false}` (simulations). Other folders (another project, a colleague's runs) are searched only when
the user asks: `reuse_from: [../other_project/runs]` in the yaml AND `--reuse-from` on the command line (GUI: tick
"also search other folders"; the folders can also be typed there). Write `reuse_from` only when the user names such
a folder. `reduce.engine: auto` picks the streaming reader for a DSPF from 200 MiB in both modes; never set `engine`
unless the user asks.

The GUI's monitor table shows one chip per level (the netlist each waveform comes from); the DSPF is drawn by
default and the user clicks the levels to overlay. When asked to compare a node "on the reduced netlist", name it
in `monitor:`; the user picks the levels in the chart.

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
| `reduce.engine` | `auto` (default), `memory` or `stream` | leave it out (auto picks stream for a block DSPF from 200 MiB, else memory) unless the user asks; never change it to "fix" a result (both engines give the same reduced netlist) |
| `reduce.provenance`, `reduce.jobs` | `auto` by default; only matter with stream: `provenance: false` = smaller run, explain rebuilds per net; `jobs` = processes (auto sizes it from the machine's cores and memory) | leave them out unless the user asks (a fixed large `jobs` can run out of memory); if `check` prints a memory warning, report it and its advice, do not change the keys on your own |
| `levels` | only `polygon`, `reduced`, `cdl` (block mode has no `pathcut`, no `pi`) | to skip the polygon level entirely (large DSPF): `polygon: {netlist: false, sim: false}`; then no polygon explain / what-if |
| `init` | `instance` (the block's instance name in the testbench), `mode: nodeset` or `ic`, `nets: {NET: volts}` | stored state of flops / latches; net names from the DSPF, values in VOLTS (not 0 / 1 logic) |
| `verify.target`, `verify.abs` | relative tolerance; `abs: {measure: value}` for measures judged on the difference (logic levels, glitches) | measure names from the testbench's `.measure` lines |
| `simulator.jobs`, `simulator.args` | parallel runs; extra Spectre arguments | |

A corner change (voltage, temperature, models) is a change of the testbench, not of the config: say which testbench
lines the user must change, do not write them. Check the config with `python3 -m pexreduce check CONFIG` (it checks that
the testbench exists, has `{NETLIST}` and `.measure` lines).

### A7. An internal event (`mode: internal`)

For "how long from <internal net> to <internal net>" or "check the path inside the block from X to Y": the trigger
and targets are nets inside a block that has a block-mode config (its testbench makes the event).

```yaml
# file: fsm_clkn_vend
# question: delay from the internal clock XFV/CLKN (falling) to VEND, with the full RC of that path
# names: XFV/CLKN and VEND from the Name lookup tab of the vendfsm_block_tt0p7v_25c run
name: fsm_clkn_vend
mode: internal
source: {config: vendfsm_block_tt0p7v_25c.yaml}  # a mode: block yaml in the same folder; level: dspf (default)
trigger: {net: XFV/CLKN, edge: fall, nth: 1}     # nth edge of that kind in the source simulation
targets: [VEND]
window: 1n
reduce: {tol: 0.3}
output_dir: ../runs/{name}
```
**Ask the user first** (for each fact the request and the example config do not give, ask; do not assume):
- the trigger net (A) and the target nets (B, C, D): DSPF net names, copied from the net list of the prompt or the
  Name lookup tab; a cell pin such as `XN0P.A` is not a net name (ask for the net on it);
- which edge of A: `rise` or `fall`, and which one: the Nth such edge (`nth`), the one nearest a time (`t`), or
  within a time range (`window`). With no answer, ask; "the first one" means `nth: 1`;
- how long to watch after the trigger (`window`, default 1n) when B / C / D respond late (a later clock phase).
  A target that switches and comes back in the window (a pulse) is measured on its first edge (delay and slew);
  the run notes it. Only a target that never completes an edge gets a peak (`pk_`).

**Starting from the example config:**
- a `mode: block` yaml: the new file is `mode: internal` with `source: {config: <that file name>}` (same folder);
  copy `reduce.tol` and `verify.target` from it; drop `input`, `testbench`, `supplies`, `init`, `levels.cdl`;
- an event-mode yaml (no `mode:`, or `mode: event`): the new file is `mode: internal` with
  `source: {config: <that file name>, event: <the event whose stimulus makes the edge of A>}` (same folder);
  copy `reduce.tol` and `verify.target` (a number) from it; drop everything else of the event config;
- a `mode: internal` yaml: keep its `source:` as it is; change `name`, `trigger`, `targets`, `window`;
- "from A to B / C / D": ONE trigger, `targets: [B, C, D]`. Several triggers (A1 -> B, A2 -> C): one file each
  (preferred), or `events: [{name, trigger, targets, window}, ...]` in one file.

Rules:
- `source.config` is a `mode: block` yaml or an event-mode yaml (then `source.event` names its event; default the
  first: its generated stimulus, loads and init make the source simulation); the internal yaml has no `input`,
  `testbench`, `supplies` or `init` (they come from the source). `source.level: reduced` (with `tol`) runs the source on its reduced netlist (faster on a
  large block; then the "cut error" also holds the source's own reduction error). Default `dspf`.
- `trigger.net`, `targets`: DSPF net names (Name lookup tab, `pin_map.csv`); CDL-style `XN0P.A` is not a net name.
  The edge: `edge: rise | fall` plus `nth: N` (Nth such edge), or `t: 1.2n` (the edge nearest to that time);
  `window: [from, to]` limits the edges counted. If the user gives a time, use `t:`; if a cycle, `nth:`.
- A target must be reached from the trigger through nets that switch in `window`; the run says which nets the
  trigger reaches when it is not (pick a target from that list, or a later / other trigger edge).
- `boundary_stages: 0` (default): the trigger net is driven by a replay of its waveform at its driver pin. `1` puts
  the trigger's driver stage in the cut (its inputs are replayed instead). Leave it 0 unless the user asks.
- From an event-mode config, a path from a PIN of the circuit is a new event of that config (A1), not internal.
- Levels: `polygon`, `reduced`, and `cdl` (the cut with no parasitics, and the full CDL measured the same way; only when the user asks and the source config
  has `input.cdl`: `levels: {cdl: {sim: true}}`).
- Several events: one yaml each is preferred; `events: [{name, trigger, targets, window}]` in one yaml is allowed
  (an event may also set its own `boundary_stages` and `monitor`).
- `simulator:` in the internal yaml only when the user asks (e.g. `{jobs: 2}`): it overrides the source config's.
- A large source DSPF (stream engine) works as it is; with `source.level: reduced` the source block config must
  have been run first (say so in the assumptions).
- What-if on an internal run: as in block mode (A6); stages are the cut's cells (`explain --list` of the internal
  config), the measures are `d_<target>`, `s_<target>`, `pk_<target>`.
- The result has three numbers per level: the reduction error (vs the cut's DSPF), the cut error (the cut's DSPF
  vs the full DSPF before the cut) and the total (vs the full DSPF: cut + reduction); `verify.target` judges the
  total. Report all three. With `source.level: reduced` the full DSPF is measured only when the block run has it
  (`source.full_reference: auto`); `true` simulates it (slower on a large block). Write `full_reference` only when
  the user asks for the total on a reduced source.
- `aggressors: {replay: true}` only when the user asks about crosstalk / coupling to the rest of the block, or the
  cut error is large with `boundary_stages` >= 1 (a trigger driven by its real stage): removed nets that switch keep
  their coupling (replayed from the source simulation); `min_cc: 0.01f` leaves smaller ones to ground. Default off.
- `levels: {pi: {sim: true}}`: the pi level of the cut (one C1-R-C2 per net, information only), when asked.
- `emit: {schematic: {flips: {still: 0, hot: 50%}}}` (all modes): the GUI's schematic colours by flip count (blue
  <= still, red >= hot: a count or a share of the largest, black between). Write it only when the user asks for
  other colour thresholds; it changes no netlist and no result.
- `emit: {waves: {max_gb: 3}}` (block / internal): only when a run says "waveform charts ... skipped ... over
  emit.waves.max_gb" and the user wants the charts anyway; suggest a smaller waveform file first.
- A run note "the source simulation samples ... (N points)" means cut errors of a few tenths of a ps are sampling
  noise: do not change `boundary_stages` or `aggressors` to chase them; suggest a max step in the testbench `.tran`
  (the testbench is the user's: suggest, do not edit it).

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
