# Canvas drawing: repair guide (for a person or a local LLM)

The gate-level canvas drawing is produced by plain Python (`pexreduce/emit/canvas_gate.py`) plus the Analog Canvas
command line (Node.js). No LLM is needed. In most cases the engine finishes with **0 overlaps** by itself.
When it cannot, it still writes a valid drawing and reports exactly what is left. This guide explains how to
finish the job **by turning documented knobs only**.

## 0. Hard rules (never break these)

1. **Never edit the reduced netlist** (`*_tol*.sp`). It is the authoritative result and was verified by simulation.
   The drawing is only a view of it.
2. Never add, remove or reconnect a connection in the drawing by hand. Only placement, spacing and label
   positions may change.
3. After every change, re-run the engine and read the new report. Do not judge "looks fine" yourself:
   the checker decides.
4. Stop after **5** of your own attempts. If overlaps remain, report the last `canvas_report.json` as is.
   A drawing with a few overlaps is acceptable; a wrong drawing is not.

## 1. What you get

```
<run>/<event>/tol<t>/canvas_gate/
  project.icproj.json   canvas project (open with File -> Import -> Project File)
  schematic.svg         rendered drawing (the checker reads this)
  schematic.png         optional raster
  canvas_report.json    status + remaining overlaps + the knobs used
```

`canvas_report.json`:
```json
{"status": "clean" | "overlaps_remain",
 "attempts": 4,
 "overlaps": ["text/text: \"VSS\" x \"VDD\"", "text/wire: \"0.12fF\" crosses a wire at (2030,110)-(2030,0)", ...],
 "warnings": ["XFOO: no symbol for master 'ABC_X1' (skipped)"],
 "knobs": {"column": 440, "row": 210, "label_clearance": 80}}
```

## 2. Overlap types and what to do

| Report line | Meaning | Fix (in order of preference) |
|---|---|---|
| `text/text: "VDD" x "VSS"` (or VSS/VSS) | tie labels of one cell's tied inputs overlap (pins are only 10 units apart) | increase the tie-label stagger (`TIE_STAGGER` in `layout()`), or put every second tie label on the right (alternate sides) |
| `text/text: "<cell label>" x "<net label>"` | a cell name and a net name/Cc label collide | increase `rowh`, or move net labels higher (`y - 34` in `layout()`) |
| `text/wire: "<cell name>" crosses a wire` | a routed wire runs through a cell's name label | increase `label_clearance`; if it is a fanout net (many receivers in one column), increase `rowh` |
| `text/wire: "<value>" crosses a wire` (e.g. `0.12fF`) | a cap or R value sits on a wire | move that net's cap stubs further out (`x + 10` / `x + 90` offsets) or increase `colw` |
| `text/symbol: "<text>" overlaps symbol <id>` | a label covers another symbol (often a ground) | increase `rowh`; for caps, lower the ground symbol by 10 |
| `canvas refused: route-net: no clear path ...` | the canvas router could not route a net | increase `colw` and `rowh`; if it names two ports at the same spot, check the output-port spacing (one row per port) |
| warning `no symbol for master` | the cell's master is not in `SYMBOLS` | add an entry: `('MASTERSUBSTRING', '<canvas symbol>', {CDL pin: symbol pin}, [output pins])`; available symbols: `node canvas-local.mjs call <ws> resource analog-canvas://catalog/builtins` |

## 3. Knobs

| Knob | Where | Effect |
|---|---|---|
| `colw` (column width) | `draw()` start value 300 | space between logic levels |
| `rowh` (row height) | `draw()` start value 150 | space between cells in a column |
| `clear` (label clearance) | `draw()` start value 20 | gap between a cell's name label and its net's RC block |
| tie-label stagger | `layout()`, tied-input loop | horizontal spacing of VDD/VSS labels (each label is pinned at its stub end) |
| output-port rows | `layout()`, `used_port_y` | output ports never share a row (step = half a row) |
| fanout trunk | `layout()`, `rn['trunk']` | net with ≥3 receivers in one column: vertical trunk left of the widest name label |
| cap offsets | `layout()`, RC block | `x + 10` (C_near) and `x + 90` (C_far) |
| cell order | `layout()`, column sort | `(path first, barycenter, name)`; swapping two cells can remove a crossing |
| `max_tries` | `draw()` | automatic repair attempts (each grows column, row and clearance) |

## 4. How to re-run

The drawing is part of `pexreduce run` when the config has `emit: {canvas: {enable: true}}`:
```bash
cd <release root>
python3 -m pexreduce run configs/<config>.yaml                       # reduce + verify + draw (cached sims are reused)
python3 experiments/canvas_gate_demo.py configs/<config>.yaml        # draw only (no verification)
cat runs/<name>/<event>/tol0.3/canvas_gate/canvas_report.json
```
Config keys (`emit.canvas`): `enable`, `level` (gate; transistor not implemented yet), `events`, `tol`, `svg_only`,
`max_tries`, `cli` (path to canvas-local.mjs), `version` (pin the canvas release to match the editor that opens the file).
Without Node.js or the canvas CLI, or without a CDL, the drawing is skipped with a message; the run itself does not fail.

## 5. Example session (what a good repair looks like)

1. Report: `text/text: "VSS" x "VDD"` ×4 on cells `XRN0..XRN3` (NAND3, two tied inputs).
2. Change: tie-label stagger from one label width to 1.5 label widths. Nothing else.
3. Re-run, read the report: `status: clean`. Done; report the change made.
