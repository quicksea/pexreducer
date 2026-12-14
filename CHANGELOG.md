# Changelog

## 0.4.2 (2026-12-13)

Fixes from five rounds of outside review (ChatGPT, Gemini) of 0.4.1 and of these fixes. Each report was checked in
the code first; the last round found no new defect. Reduced netlists for Calibre xACT DSPFs are unchanged.

**Wrong results (fixed).**
- Internal targets: each waveform (source, cut levels, full DSPF, CDL) finds its own glitch and edge. After a
  skipped glitch the slew starts at the glitch's return. An edge with no 10 % / 90 % crossing of its own is not
  given a slew (with a note), and a glitch alone is not an edge.
- Two references: a level that was only written (not simulated) shows "not simulated" in the total and does not
  fail the run. A measure the cut has but the full reference lacks fails the total as
  "FAIL (reference missing: ...)".
- Reduction:
  - receivers that share a DSPF node are one hub behind the wire R (was: a 1 mohm short to the driver);
  - an output port on a receiver's node keeps its name;
  - a coupling cap with both ends on one net is kept between the compact nodes its ends map to (`Cs_*`; was:
    twice its value to ground).
- DSPF readers (memory and stream alike):
  - indented `+` lines and indented elements are read, and so are CRLF files;
  - `*|POWER_NET` / `*|INSTANCE_SECTION` are not node lines;
  - MOSFET `$X=.. $Y=..` and `//` comments are not parameters (a what-if parameter is written before the
    comment);
  - a net in two `*|NET` sections is one net (memory) or refused with a message (stream).
- CDL: `/CELL`, `/ CELL` and `$` comments on X lines.
- PSF: a crossing is never earlier than its start time; a trace with a non-numeric value is not used.
- Monitor: a sample exactly on the threshold counts only when the waveform goes on to the other side.

**Caches.** Simulation keys follow includes inside large files too (`.inc`, nested `.lib`; a 1-2 GB DSPF is
scanned for them in a few seconds, once per process), and the cross-run reuse key follows a large wrapper's
children. File-version checks also use ctime and inode.

**Also.**
- CLI: internal mode: `--sim` overrides YAML `dspf.sim: false`; `--netlists pi` writes the pi level; `pi: true`
  shorthand.
- Stream engine: init nets that have only R / C are found (a node the polygon netlist still has), and the pick
  does not depend on earlier `focus()`.
- Name lookup:
  - RC counts every pin of a net (not the 12 shown);
  - nets that differ only in case are one row;
  - per-event stage numbers;
  - the pi and internal-event reduced files are found.
- Pin map index version 3: it is rebuilt on first use.
- GUI: results are never deleted through a `runs/` that links into or above the project. Readable netlists use
  unique subckt names and correct nested node names. The gate schematic no longer hangs on R loops.

## 0.4.1 (2026-12-13)

Fixes from an outside review (Gemini) of 0.4.0, each checked in the code first (one report was not a defect).

**Wrong results (fixed).**
- Internal events: a block run whose simulation was linked from another run that simulated again since (another
  PVT) is no longer used as the source.
- What-if `full: true` in block / internal mode simulates the full DSPF with the run's `init.nets` (it had none).
- Stream engine (DSPF from 200 MiB) with `init.nets`: the nodeset / ic reach the DSPF level (they were dropped) and
  the polygon level no longer crashes; the waterfall and schematic colours have every net (were ports only).
- Internal targets: a glitch past 50 % before the real edge is skipped (the measures start after it); a renamed
  target port (net X/Q, port XQ) is an output, not an input; `discovery.reuse: false` and `--rerun source` hold for
  the source and the full references too.
- Event mode: a nested .lib / .include under `simulator.includes` is part of the netlist and state keys.

**Safety.** The GUI never moves a results folder outside runs/ (an `output_dir` pointing at the project or
configs/ is refused). The SVG sanitizer keeps only the drawing elements the tool writes (any letter case) and drops
event handlers, srcdoc and scheme links. Event names and net names from the GUI cannot become command-line options;
`/api/locate` takes no path from the request.

**Also.** `--netlists` alone keeps the simulations and `--sim` no longer turns the pi level on (internal);
`--rerun pi`; summary.md lists the run's notes (a skipped waterfall); failed what-if reasons understand SPICE units
(250m) and continuation lines; event mode + stream: explain / what-if use the event's own polygon level;
`simulator.reuse: false` no longer turns off netlist reuse; `reduce.provenance` and per-event `boundary_stages`
are validated; GUI: `.yml` names, multi-event internal configs, pi / cdl in "found", old null metrics, the empty
trash message, and a progress bar that never goes back.

## 0.4.0 (2026-12-08)

**Internal events (`mode: internal`).** From a net inside a block to one or more others (`trigger.net`,
`targets`), with the full RC of that path only. The block run is the source: the tool picks the trigger edge in its
simulation, finds the stages between trigger and targets that switch and their loads, cuts them out, replays the
boundary nets as PWL at their driver pins, and reduces the cut like a block.
- Every level is shown against two references: the cut's DSPF (reduction error) and the full DSPF before the cut
  (total = cut + reduction); `verify.target` judges the total. A reduced source is named so;
  `source.full_reference: auto | true | false` measures the full DSPF for it.
- `boundary_stages`: the trigger's driver stages in the cut too.
- `aggressors: {replay: true, min_cc}` (default off): removed nets that switch keep their coupling to the cut,
  replayed from the source; the rest goes to ground and is reported. On VENDFSM NZ -> VP, VD with
  `boundary_stages: 1` the cut error drops from 7.4 % to 0.1 %.
- `levels.pi` (information), the CDL of the cut and the full CDL (no parasitics).
- A target that switches and comes back inside the window (a pulse) is measured on its first edge (delay, slew),
  with a note; only a target that never completes an edge is a glitch (peak).
- A note when the source stores fewer than 10 points on a trigger / target edge: cut errors of a few tenths of a
  ps are then sampling noise (a `.tran` max step lowers it).
- Demo: `configs/vendfsm_int_clkn_vend_tt0p5v_0c.yaml` (quickdemo step 21f).

**Large DSPFs.** `reduce.engine: stream` reads the DSPF one net at a time (same reduced netlists as `memory`,
block and event mode); `provenance: false` keeps runs small (explain rebuilds it per net); `jobs` runs the per-net
pass in processes. Default `engine: auto`: stream from 200 MiB (by DSPF size only, so the same files on every
machine); `jobs: auto` from the free cores and memory. `pexreduce check` and every run print the memory plan
(estimated peak vs available) and warn before a run that will not fit. Measured: MAC 16x16 array, 1.67 GB DSPF,
5.9 GB peak.

**Also new.**
- `monitor:` waveforms of chosen nets / device pins on every level.
- `pin_map.csv` per reduced level (device pin -> node on each level) and the GUI "Name lookup" tab.
- Reuse of netlists and simulations with the same inputs (by content), `--rerun`, `--reuse-from`.
- `simulator.args` (e.g. `[+aps]`).
- GUI: the schematic coloured by how often each net flips in the run (blue still, black, red most;
  `emit.schematic.flips`, overridable in the GUI); "Watch waveform" in the stage / net menu (Run tab, zoomed and
  framed); the Explain table's inputs / stages groups fold; "Search existing results" shows the source simulation
  of an internal run.
- What-if: a measure that fails is shown as failed (CLI, page, GUI, sweep tables; blank where a case has no such
  metric) with the reason against the original run, e.g. "WL0 never crosses 0.35 V in the what-if: it stays at
  0.00 V; in the original it goes 0..0.70 V and crosses at 141.7 ps"; the headline names the failures first.
- What-if tab: delete a change file from its row, or "remove all" of the design (to the trash; examples kept).
- GUI: a running job shows an approximate progress bar (% and time left: the last run of the same command, else
  milestones in its log).
- Block / internal: a waveform file over `emit.waves.max_gb` (default 1) skips the waterfall and the schematic
  colours with the reason in summary.md and the Run tab.

**Fixes from the 0.4.0 review.** `discovery.reuse: false` simulates every level again (it no longer links
another run's results); cached netlists list a schematic folder file by file (each file checked by content, never
a folder linked into another run); `--rerun reduced` with an integer tol; a chart setting (`emit.waves`) no longer
rebuilds the netlists; event-mode what-if: a measure with no crossing is "failed" (was NaN, which also broke the
GUI history); the GUI rerun box of an internal source works; monitor names are case-insensitive
(`v(xdut.net)` with `XDUT ...`); a per-event `monitor:` is parsed like the top-level one. The GUI's SVG sanitizer also drops animate / set / use elements; the memory plan
says "provenance stored" for event mode (it always is). Simulation folders made
before 0.4.0 are not reused across runs (their key used another formula): they are simulated again once.

**Fixes** from a code review: correctness of the cut and of reuse, simulation reuse keyed by the content of every
included file, a failed measure in an internal run is an error, and more (selftest 125 checks).

## 0.3.0 (2026-12-05)
Block mode (`mode: block`): the whole netlist reduced, your own testbench run on every level.

## 0.2.0
GUI, pi and CDL levels, `levels:` per run, port checks.
