# How pexreduce treats an event: trigger, outputs, static pins, coupling

This describes the **current** behaviour (code: `config.py`, `path.py`, `reduce/netblock.py`, `run.py`).
A "proposed" section at the end lists changes under discussion; they are not implemented.

## 1. What one event is

One config `events:` entry = one trigger edge under fixed conditions:

```yaml
trigger: {pin: CLK, edge: rise, t: 1n, tr: 20p}   # the only pin that moves in the observed window
window: 2n                                        # observed time after the trigger
static:  {CEN: 0, "A[5:0]": "000000"}             # every other input: logic 0 / 1, held for the whole simulation
events:
  - name: A41
    set: {"A[5:0]": "101001"}                     # per-event override of static pins
preamble: {D: [[0, 0], [0.3n, 1]]}                # optional logic steps BEFORE the trigger (build a state)
init: {mode: nodeset, nets: {...}}                # optional initial node voltages (bistable nodes)
```

Rules the config loader enforces:
- Static values are logic 0 / 1 (driven at VSS / VDD). `"A[5:0]": "101001"` expands MSB first to A5..A0.
- A `preamble` starts at time 0, has logic levels only, and must **end before the trigger**. Its last level must
  equal the pin's static value; if the pin has no static value, the last level becomes it.
- A preamble on the trigger pin must end at the level before the edge (0 for a rising trigger).
- **One moving input per event.** Every preamble step of a non-trigger pin must be at or before
  t_trig − `discovery.settle_window` (default 200 ps before the trigger). A step that overlaps the trigger or comes
  after it is refused with an error. Reason: with two inputs moving together, races and partial glitches make the
  propagation path ill-defined (try-out 2026-12-02: an adder input stepping 3 ps before the trigger gave +3.1 % on
  one output, and stepping after it gave hidden second output edges).
- No analog PWL on input pins.

## 2. Discovery: which nets move

The tool simulates the circuit once with **ideal wires** (all R shorted, all C dropped) and classifies every net.
Let span = VDD − VSS.

| quantity | measured over |
|---|---|
| pre | mean voltage in the settle window: [t_trig − `settle_window`, t_trig − tr] (default 200 ps) |
| swing | max − min in [t_trig − tr, t_trig + window] |
| post | the last value of the window |

| class | condition (defaults: `discovery.toggle` = 0.5, `discovery.settle` = 0.1) |
|---|---|
| **rise / fall** | swing > 0.5·span and \|post − pre\| > 0.5·span; direction from the sign |
| **glitch** | swing > 0.5·span but it returns (\|post − pre\| ≤ 0.5·span) |
| **static** | swing ≤ 0.5·span |
| *settled* (flag) | (max − min) in the settle window < 0.1·span |

"Toggling" = rise, fall or glitch. A net that is neither settled nor toggling gives the warning
`net X not settled before trigger`.

## 3. Outputs

- `outputs: auto` (default): every top-level port except the trigger, the static pins and the supplies that is
  **toggling** in discovery. `outputs: [WL41, ...]` restricts the candidates to that list (still only the toggling
  ones are used).
- **Rise or fall does not matter to the tool.** Each output is measured in the direction it actually moved:
  - delay = time from the trigger's 50 % crossing to the output's `th` crossing (default 50 %), searched in the
    output's own direction (final value above or below its pre-trigger value);
  - slew = 10–90 % (configurable) in the same direction.
- It matters to the **physics**: one event has one direction per output. For the other edge, add another event.
- A **glitch** output ends near where it started, so its direction is ambiguous. Its delay / slew are either NaN
  or the crossing of one glitch edge: do not trust them without looking at the waveform.
- Discovery uses ideal wires: an output that would move only because of RC effects is not detected.

## 4. Path, load and removed stages

1. Devices are grouped into stages: transistors joined through source / drain (supplies excluded).
2. **PATH:** trace back from all outputs together: a stage driving a path net is on the path; its toggling gate
   nets become path nets; repeat until the trigger.
3. **LOAD:** a stage not on the path with a gate on a path net (it loads the path).
4. **REMOVED:** everything else.
5. Gate nets of kept devices that no kept stage drives are **tied**:
   - a static top-level port: tied to the port itself, so the testbench drives it (with its preamble);
   - an internal net: to VDD or VSS by its pre-trigger level.
   - If such a gate net toggles, it is still tied to its pre-trigger value, with the warning
     `gate net X toggles but is not on the path; tied to its pre-trigger value`.

## 5. Coupling capacitors

| the other side of a coupling cap | treatment | exact? |
|---|---|---|
| a static net, or a tied net | ground C on the kept side (**Miller factor 1**) | yes: a quiet net is AC ground |
| a kept toggling net (path or load) | kept as an explicit Cc. At the reduced level: one Cc per net pair, at each net's compact node | yes (up to the reduction tolerance) |
| a removed net that toggles | ground C, factor 1 (**no warning today**) | no, if it moves while the victim switches |
| between two cell instances' internal nodes, below `reduce.coupling.cross_instance_ground_below` (default 10 aF) | both sides to ground (readability) | negligible by construction |

Total C is never lost: each cap either stays or becomes ground C of the same value.

**Pi level** (one C1 - R - C2 per net, built from the reduced level): every cap, ground or coupling, is split
between the net's two ends by its position (the share of resistance it has in common with the driver -> receiver
path). A coupling cap is split at both of its ends, so a Cc between two pi nets can become up to four smaller Cc
between their ends; a Cc whose two ends land on the same node disappears (it no longer couples anything); parallel
caps between the same two nodes are summed. Total C per net is kept exactly.

**CDL level:** the pre-layout netlist has no parasitics at all, so no coupling: it shows how much the wiring and
coupling add (about half of the delay in the demo examples).

## 6. How errors would show

Verification compares every level with the **full DSPF** under the same stimulus. The full DSPF includes every
real coupling, so a wrong treatment of a moving neighbour shows up as a larger "path cut vs full" error. In the four
examples that error is 0.002–0.61 %. The levels after the path cut (polygon, reduced, pi) are compared with the
same full DSPF, so their errors include the cut's.

## 7. Waveform charts (run report)

Each event's report has a **path waterfall** and **neighbour panels**, from the full-DSPF simulation. They change
no netlist or result.
- **Waterfall:** one row per path net (trigger, stage boundaries, outputs), sorted by its first 50 % crossing.
  Each row shows the time after the trigger and the step from the row above. A net with more than one crossing is
  marked ×N.
- **Neighbours:** each coupled net that moves (top by Cc, ≥ 1 % of the path net's C) is drawn against its path
  net's 10–90 % edge. The panel says whether the cut kept the cap as Cc or grounded it, and gives
  k = 1 − ΔV_aggressor / ΔV_victim over the edge. k is information only; the tool does not apply it.

## 8. Open (discussed, not implemented)

Shelved by the user (2026-12-02, "not clearly formulated"): inputs that move together with or after the trigger
(quasi-static / co-trigger pins). Not to be pursued until it is reformulated.

- Delay to the **last** edge after which the output is stable, instead of the first crossing; a glitch count per
  output.
- Selection by the active fan-in cone (keep every stage in the outputs' cone that is not truly quiet) instead of
  tracing through nets that swing more than 50 %.
- Miller factor applied to grounded couplings to moving removed nets (today: shown as information only).
