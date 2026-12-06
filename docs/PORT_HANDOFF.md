# Port handoff: NanoSpice (simulator) and Glory (extractor format)

For an offline LLM (and the engineer supervising it) adapting pexreduce in a production environment.
pexreduce itself never calls an LLM. Read this file, `docs/CLI_GUIDE.md`, `pexreduce/backends.py`, `pexreduce/ir.py`
and the module you mirror. Work in this order and do not skip a check.

## 0. Do you need a port at all?

- **The extractor is never run by pexreduce.** It reads DSPF files that are given to it. The demo DSPF files ship
  with the release (written by Calibre xACT), so the demo needs no extractor licence.
- **If Spectre is installed:** nothing to port for simulation. Point the tool at it (`simulator.path` in the run
  config, or `PEXREDUCE_SPECTRE`, or `spectre` on PATH) and run the ladder below from step 1; steps 2 and 3 for
  Spectre are `selftest --sim spectre` only.
- **A Glory port** is needed only for DSPF files written by Glory (your own designs). **A NanoSpice port** is needed
  only where Spectre is not available.

## 1. The contract (what you write)

Everything outside these two modules stays unchanged. If `reduce/`, `path.py`, `whatif.py`, `explain*.py` or
`run.py` seem to need a change, the new module is filling the data wrongly: fix the module.

### Extractor reader: `pexreduce/adapters/glory_dspf.py`
```
read(path, ground='VSS') -> ir.Circuit
```
Mirror `pexreduce/adapters/xact_dspf.py` (128 lines). Fill the IR (`pexreduce/ir.py`):
- `Circuit(name, ports, ground)`; ports = the pins of the top subckt, in order.
- `nets[name] = Net(name, total_c)`: total_c as the file reports it (F), 0 if it does not.
- `nodes[n] = Node(n, net, kind, xy, inst, term)`; `kind` = `'port'`, `'devterm'` (a device pin: `inst` = device
  name, `term` = `g d s b`) or `'sub'`; `xy` = coordinates if printed.
- `res.append(Res(name, n1, n2, ohm, layer, meta))`: `layer` = the layer **name** (map numbers through the file's
  layer map); `meta` = bbox / w / l as strings.
- `caps.append(Cap(name, n1, n2, farad, layers, xy, coupling))`: `coupling=False` when n2 is ground.
- `devices.append(Device(name, 'M', {'d','g','s','b'}, model, params))` and `lines[element] = line number`.

Register it: one line in `backends.py` `READERS` (`'glory-dspf': 'pexreduce.adapters.glory_dspf'`), then
`input.format: glory-dspf` in the run config. Layer names for reports and what-ifs: `layer_names` in a PDK profile
(copy `configs/profiles/pdk_template.yaml`); never put layer names in code.

What the DSPF must contain (ask for these extraction options; look the option names up in the Glory manual, do not
guess them):

| needed in the DSPF | used for | without it |
|---|---|---|
| layer name / number + layer map per resistor | polygon level, layer Pareto, `M4.R` what-ifs | no polygon level, no layer what-ifs |
| coordinates (R bbox or ends, cap x,y, pin x,y) | drawings, shape lengths | drawings without positions |
| ground vs coupling caps distinguishable | coupling treatment | all coupling grounded |
| instance section with MOSFETs and their pins | drivers, receivers, path | **required** |
| no RC reduction by the extractor | exact path cut | hidden shapes |

### Simulator backend: `pexreduce/sim/nanospice.py`
Mirror `pexreduce/sim/spectre.py` (≈170 lines):
```
deck(netlist, event, workdir, saves=(), save_all=False, stop=None, init_nodes=None) -> Path   testbench
run(workdir) -> None          launch; raise RuntimeError on failure; skip if REUSE and the deck is unchanged
waveforms(workdir) -> {name: [values], 'time': [...]}   top-level names as saved; internal as XDUT.<node>
REUSE = True                  module attribute
configure(sim_cfg)            optional: read simulator.path (executable) and simulator.args from the run config
# block mode (mode: block, docs/BLOCK_MODE.md) also needs:
run_testbench(workdir, name)  run the user's testbench file as it is; skip if REUSE and unchanged
measures(workdir, name) -> {measure name (lower case): value or None if it failed}   (.measure results)
init_lines(instance, [(node, volts)], mode, spice) -> [lines]   nodeset / ic on nodes inside the instance
SPICE_EXT = ('.sp', ...)      optional: testbench extensions read as SPICE (decides spice=True above)
```
- What changes: deck syntax (`.tran`, `.option post`, PWL sources, `.ic` / `.nodeset`, `.include`, `.temp`), the
  launcher, the waveform reader (NanoSpice output format: get a sample first).
- What does not change: the netlists. They are SPICE syntax already (Spectre reads them in `lang=spice`).
- Port names: a CDL may spell `clk` where the config says `CLK`; save and return the names the caller asked for
  (see `_port_case` in `spectre.py`).
- MOSFET instance parameters: the tool's names are `NFIN NF M DELVTRAND IDS0MULT U0MULT`; if the PDK / simulator
  uses others, fill `device_params` in the PDK profile. Test each one: change it and see the current change
  (simulators may ignore unknown names silently).

Register it: one line in `backends.py` `SIMULATORS` (`'nanospice': 'pexreduce.sim.nanospice'`), then
`simulator.backend: nanospice` and `simulator.path: /path/to/nanospice` in the run config. A module outside the
package also works: `simulator.backend: mysite.nanospice` (dotted path).

## 2. Sample files to collect first (from the production environment)

No LLM can port a format it has not seen. Before writing code, collect:
1. One **small** Glory DSPF (an inverter chain or the DFF chain), extracted with layer and coordinate output on and
   RC reduction off. Paste its header, the layer map, one full net block and the instance section.
2. One **NanoSpice run** of `selftest --sim`'s inverter deck: the deck as NanoSpice wants it, the run log, and the
   waveform output file (or its documented format).
3. The PDK's MOSFET instance line (model name and parameter names) and the layer table of the extraction rule deck.

## 3. The self-test ladder (run after every change; do not go to the next step until this one passes)

| step | command | passes when | if it fails |
|---|---|---|---|
| 1 | `python3 -m pexreduce selftest` | `N of N checks passed` | an import error: fix the syntax / import in the new module |
| 2 | `python3 -m pexreduce selftest --adapter FILE.dspf --format glory-dspf [--profile P]` | `0 fail`; WARN only for missing coordinates if the DSPF has none | the FAIL line names what is missing (layer, device pin net, node) |
| 3 | `python3 -m pexreduce selftest --sim nanospice --sim-path EXE --models models/7nm_TT.pm` | delay within 2 %, slew within 5 % of the Spectre reference (13.33 ps / 18.40 ps) | deck, launcher or waveform reader; read the simulator log in the printed folder |
| 4 | `./demo_new_case.sh` (with the run config's backend / format set to yours) | all PASS | the step that fails names the command; run it alone |
| 5 | `./quickdemo.sh` | `32 of 32 checks passed` (Spectre) | see below for a new simulator |

**A new simulator and step 5:** `quickdemo_expected.yaml` was recorded with Spectre. First run the demo with the new
backend and compare every level's error with the Spectre values: each should agree within about 1 percentage point
(same models, same netlists). Only after a person has reviewed that comparison, save the new numbers as
`quickdemo_expected_nanospice.yaml` and use it as that simulator's reference. Never edit the Spectre file to make a
check pass.

**A new extractor and step 5:** the demo inputs are xACT files, so step 5 stays as it is (it guards against breaking
the xACT path). For the Glory reader, use your own small design: path cut vs full DSPF error below ~1 %, polygon vs
path cut equal within ~0.01 percentage points (that holds only if layers were read correctly), and
`explain --stage K --mode polygon` shows sensible layers and lengths.

## 3b. Offline install (no internet in production)

- The package is pure Python (+ the GUI's HTML / JS / CSS): no compiled code, so it runs on x86-64 and ARM64 alike.
- Needs Python ≥ 3.8, numpy ≥ 1.20, PyYAML ≥ 5.4. On a machine with internet, download wheels for the production
  CPU and Python, e.g. `pip download --only-binary=:all: --platform manylinux2014_aarch64 --python-version 3.9
  numpy pyyaml -d wheels/` (x86: `manylinux2014_x86_64`); in production: `pip install --no-index -f wheels/ .`
- The state cache (`runs/*/state/`) is bound to the Python version, not the CPU: delete it after a Python change.

## 4. Rules for the LLM

1. Change only the new module, one line in `backends.py`, and a PDK profile. Nothing else.
2. Never invent option names of the extractor or simulator; list what must be looked up in the manual.
3. Never edit DSPF, CDL or generated netlists; never edit expected results to make a check pass.
4. After each change run the ladder from step 1 and report the tool's own output, not a summary of it.
5. Prefer a refusal with a clear one-line message over a guess (the tool's style: name the key and what is allowed).

## 5. Prompt template

```
You are porting pexreduce (deterministic Python) to <NanoSpice | Glory DSPF>.
Read: docs/PORT_HANDOFF.md, docs/CLI_GUIDE.md, pexreduce/backends.py, pexreduce/ir.py and the file to mirror:
<pexreduce/sim/spectre.py | pexreduce/adapters/xact_dspf.py>.
Samples: <paste the files from section 2>.
Write only <pexreduce/sim/nanospice.py | pexreduce/adapters/glory_dspf.py>, the one registration line in
backends.py, and (if needed) a PDK profile from configs/profiles/pdk_template.yaml.
Then give the self-test ladder commands (section 3) in order. Do not guess option names; list what must be checked in
the manual.
```
