# Using an offline LLM with pexreduce

pexreduce itself never calls an LLM. You may use a local or offline LLM **next to it**, for two jobs:

- **Part A:** writing and changing run configs and what-if change files (everyday use).
- **Part B:** porting the tool to another simulator (HSPICE, NanoSpice) or extractor (StarRC, Glory, others).

Give the LLM this file, `docs/HANDOFF.md`, and the files named in the relevant part.

## Rules for the LLM (paste these into its prompt)

1. **Write YAML, not netlists.**
   - Never edit a DSPF, CDL, or a generated netlist (`runs/**/*.sp`).
   - Never hand-edit results.
2. **Never invent names.**
   - Stage numbers, net, node, element, instance and device names must be copied from the tool's own output.
   - Where to find them: `explain --list`, `explain --stage K [--mode polygon]`, the schematic pages.
   - If a name is not in that output, ask; do not guess.
3. **Only use the documented keys and parameters.**
   - Keys: README, `docs/pexreduce_deck.html` slides 15–17, the docstring at the top of `pexreduce/whatif.py`.
   - MOSFET parameters: `NFIN NF M DELVTRAND IDS0MULT U0MULT` only.
4. **Let the tool check, then report what the tool printed.**
   - Run the command and read its output: changed elements, MOSFETs changed, "outside the scope: 0", insert summary.
   - The tool refuses unknown elements, nodes and parameters. An error means the YAML is wrong: fix the YAML, not the
     tool.
5. **One change file per question.** Name it after the question, e.g. `c5_m4_AB_0p7_polygon.yaml`. Start it with a
   comment saying what it asks and how the names were found.
6. **Code changes only in Part B, and only in the files it names.** After any code change, `./quickdemo.sh` must
   still end with "27 of 27 checks passed".

---

## Part A: writing configs and change files

### A1. A run config for a new design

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
| layer scale (`scale: M4.R: 0.7`) | either | layer names: `explain --stage K` ("all R of stage K, by layer") |
| one element (`set:`) | reduced | element names: `explain --stage K` (`R_<NET>_<RX>`) |
| one element (`set:`) | polygon | shape names: `explain --stage K --mode polygon` (`R_<NET>_<LAYER>_<i>`) |
| parallel insert (`between: [A, B]`) | polygon | node names in blue on the chain drawing (`NET:123`) |
| parallel insert | reduced | only `NET:drv` and `NET:<receiver>` exist |
| series insert (`series: {element, end}`) | polygon | shape name from the chain list |
| MOSFET (`devices:`) | either | scope by stage / instance; device names as on the cell's transistor page (`XOB1/MM0@2`) |

**Step 3.** Write the file. Copy the closest example in `configs/whatif/` and keep its layout:

```yaml
# question: what if the M4 run between A=RDEC_CLK1:247 and B=RDEC_CLK1:249 had 30 % less R?
# names: shapes R_RDEC_CLK1_M4_1.._5 from `explain --stage 3 --mode polygon` (chain between those two nodes)
mode: polygon
scope: {stage: 3}
set: {R_RDEC_CLK1_M4_1: "*0.7", R_RDEC_CLK1_M4_2: "*0.7", R_RDEC_CLK1_M4_3: "*0.7",
      R_RDEC_CLK1_M4_4: "*0.7", R_RDEC_CLK1_M4_5: "*0.7"}
sim: true
```

**Step 4.** Run it without `--sim` first:
`python3 -m pexreduce whatif CONFIG --changes FILE.yaml` with `sim: false`, or remove `sim`. Check:
- the changed elements listed are the intended ones;
- "MOSFETs changed: N" is the number you expected;
- "outside the scope: 0".

**Step 5.** Run it with `sim: true` and report the delay change the tool prints. The result page is in
`runs/<name>/report/explain/`.

### A3. Physical meaning the LLM must not get wrong

- **Vt:** `DELVTRAND > 0` lowers |Vt| for NMOS and PMOS in the ASAP7 BSIM-CMG model. "Vt −30 mV" is `+0.03`. Check
  the sign again for another PDK by simulating one device.
- **Resizing:** `NF` / `NFIN` / `M` resize the transistor. Its extracted parasitics stay as drawn; the tool reports
  this.
- **Inserts:** an insert file holds plain R and C only. A "pi" adds caps, and caps usually dominate. If the user
  asks for "a resistor", insert R only.
- **Units:** values take SPICE suffixes (`2.5f`, `300`, `1k`). Factors are written `"*0.8"`; additions are `"+0.02"`.

### A4. Prompt template for Part A

```
You help write pexreduce change files (YAML). Follow the rules in OFFLINE_LLM_GUIDE.md.
Question: <e.g. "what if XRB1's NMOS had 30 mV lower Vt, at the reduced level?">
Config: <path>
Tool output you may use for names (copied below): <explain --list / explain --stage K output>
Example change file to copy the style from: <one file from configs/whatif/>
Write: the YAML file with a header comment (question + where each name came from), and the command to run it.
```

---

## Part B: porting to HSPICE / NanoSpice and StarRC / Glory / other extractors

### B0. What makes a port work well: the extracted netlist must carry geometry

pexreduce works best when the SPF/DSPF has, on every R and C:

| needed in the DSPF | used for | without it |
|---|---|---|
| **layer name or layer number + layer map**, per resistor | polygon level (same-layer merge), layer Pareto, layer what-ifs (`M4.R`) | polygon level degrades to lossless only; no layer what-ifs |
| **coordinates** (resistor bbox or end points; cap x,y; pin / instance-pin x,y) | polygon chain drawings, shape length, positions | drawings without positions; level results unchanged |
| ground caps vs coupling caps distinguishable | Miller handling, Cc to toggling nets | all coupling treated as ground |
| per-layer coupling info (layer1 / layer2) | C layer Pareto | C explained by net only |
| instance section with the MOSFETs and their pins (`*|I` lines) | device terminals, driver / receiver detection | **required**: the tool cannot work without it |
| no reduction by the extractor | exact path cut | the extractor's own reduction hides shapes |

How each extractor provides this:
- **Calibre xACT:** prints all of the above, e.g. `$lvl=` + a layer map in the header, `$llx $lly $urx $ury`,
  `$X $Y`, `// layer1= layer2=`.
- **StarRC, Glory and others:** turn on the options that print layer and coordinate information per element. Also
  print the instance/pin section, and switch off RC reduction. Option names differ by tool and version: look them
  up in that tool's manual. Do not guess them.

### B1. A new extractor = one new adapter file

- Add `pexreduce/adapters/<tool>_dspf.py` with `read(path, ground) -> Circuit`. Use `adapters/xact_dspf.py` as the
  pattern.
- Select the reader by `input.format` in the config. Today the xACT reader is called directly in two places:
  - `run.py`: the format check, which refuses anything but `xact-dspf`, then `xact_dspf.read(...)`;
  - `explain.py`: `Context`, used when the saved state must be rebuilt.

  Replace both with one small lookup, e.g. `adapters.read(cfg)`.
- Fill the IR (`pexreduce/ir.py`):
  - `Circuit(name, ports, ground)`.
  - `nets[name] = Net(name, total_c)`.
  - `nodes[n] = Node(n, net, kind, xy, inst, term)`. `kind` is `'port'`, `'devterm'` (a device pin: set `inst` and
    `term` to `g`, `d`, `s` or `b`) or `'sub'`.
  - `res.append(Res(name, n1, n2, ohm, layer, meta))`. `layer` is the layer **name** (map numbers through the
    header's layer map). `meta` holds the bbox / w / l attributes as strings.
  - `caps.append(Cap(name, n1, n2, farad, layers, xy, coupling))`. Set `coupling=False` when n2 is ground.
  - `devices.append(Device(name, 'M', {d, g, s, b}, model, params))`.
  - `lines[element] = line number` (used by `explain --lines`).
- Add a PDK profile `profiles/<pdk>_<tool>.yaml` with layer groups using that tool's layer names. Layer names never
  go into code.
- **Do not change** `reduce/`, `path.py`, `whatif.py` or `explain*.py` for a new extractor. If they seem to need a
  change, the adapter is filling the IR wrongly.

Check:
- `run CONFIG` passes, and the full-DSPF delay is plausible.
- **Path cut vs full:** error below ~1 %.
- **Polygon vs path cut:** the same error within ~0.01 percentage points. That holds only if layers were read
  correctly.
- `explain --stage K --mode polygon` shows sensible layers and lengths.

### B2. A new simulator = one new backend module

Today `pexreduce/sim/spectre.py` provides three functions, used by `run.py`, `path.py`, `whatif.py` and
`explain.py`:

```
deck(netlist, event, workdir, saves=(), save_all=False, ...)   write the testbench (sources, PWL, loads, .tran, init)
run(workdir)                                                    run the simulator (cached by a hash of the deck)
waveforms(workdir) -> {signal: [values], 'time': [...]}         read the transient result
```

To port:
- Add `sim/hspice.py`, with the same three functions; NanoSpice can usually reuse the HSPICE deck. Then select the
  backend by `simulator.backend` in the config and replace the direct `spectre` imports with a lookup.
- **What changes:**
  - deck syntax: `.tran`, `.option post`, PWL sources, `.ic` / `.nodeset`, `.include`, `.temp`;
  - the launcher command;
  - the waveform reader (`.tr0` / `.csv`, or `.measure` results).
- **What does not change:** the netlists. They are already HSPICE syntax; Spectre reads them through
  `simulator lang=spice`.
- **MOSFET parameter names:** check that the simulator accepts `nfin nf m delvtrand ids0mult u0mult` on BSIM-CMG
  instances. Spectre silently ignores unknown names, and other simulators may too, so test each one: change it and
  see the current change.

Check:
- `run` on the four examples with the new backend. Each level's error vs that simulator's own full-DSPF result
  should be close to the reference numbers in `quickdemo_expected.yaml`. Small differences between simulators are
  normal.
- One what-if per kind (layer scale, MOSFET, insert): the sign and size should match the Spectre results.

### B3. Prompt template for Part B

```
You are porting pexreduce (deterministic Python) to <HSPICE | NanoSpice | StarRC | Glory>.
Read: docs/HANDOFF.md, docs/OFFLINE_LLM_GUIDE.md part B, pexreduce/ir.py, and the file to mirror:
<pexreduce/adapters/xact_dspf.py | pexreduce/sim/spectre.py>.
Sample input (first 200 lines + one full *|NET block): <paste>
Write only: <pexreduce/adapters/<tool>_dspf.py | pexreduce/sim/<tool>.py> and the small dispatch change.
Do not change reduce/, path.py, whatif.py, explain*.py. Do not guess extractor or simulator option names;
list what must be checked in the manual.
Then give the commands to verify (run on one example; quickdemo for Spectre regressions).
```
