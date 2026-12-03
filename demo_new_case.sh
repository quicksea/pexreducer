#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
# ======================================================================================================
#  pexreduce: a NEW case from zero, the way a user (or an offline LLM) does it
#
#  quickdemo.sh replays finished examples. This script instead WRITES every file itself, checks it, runs it and
#  reads the names it needs from the tool's own output:
#     1. write a run config                    5. write a what-if change file, --check it, run it
#     2. check it (and see a refusal)          6. write a several-case sweep, check it, run it
#     3. run it (levels: pick what to simulate) 7. PASS / FAIL table
#     4. explain: stage list, one stage at the pi level
#  Everything goes into demo_case/ (deleted and rebuilt on every call). About 2 minutes with Spectre.
#
#  ./demo_new_case.sh            all steps
#  ./demo_new_case.sh --no-sim   only what needs no simulator: write + check the config and the change files' YAML
#
#  For an offline LLM: the heredocs below are complete, commented examples of a run config and of change files
#  (single and several cases); the comments name every key. docs/CLI_GUIDE.md is the reference.
# ======================================================================================================
cd "$(dirname "$0")"
NOSIM=0; [ "${1:-}" = "--no-sim" ] && NOSIM=1
D=demo_case
CFG=$D/dff_new.yaml
declare -a RESULT
ok()   { RESULT+=("PASS  $1"); echo "  -> PASS: $1"; }
bad()  { RESULT+=("FAIL  $1"); echo "  -> FAIL: $1"; }
skip() { RESULT+=("SKIP  $1"); echo "  -> SKIP: $1 (--no-sim)"; }
step() { echo; echo "------------------------------------------------------------------------------------------";
         for l in "$@"; do echo "  $l"; done
         echo "------------------------------------------------------------------------------------------"; }
show() { echo "  --- $1:"; sed 's/^/  | /' "$1"; }

rm -rf "$D"; mkdir -p "$D"

# ----------------------------------------------------------------------------------------------------
step "1. Write a run config for a new case: the DFF chain, clock to Q, 0.5 V, 0 C." \
     "   Paths are relative to the config's own folder (demo_case/)."
cat > "$CFG" <<'EOF'
# file: dff_new                 (one event = one trigger edge under fixed conditions)
name: dff_new                   # results go to output_dir (default runs/{name}, next to this file)
input:
  netlist: ../inputs/dffchain4/DFFCHAIN4_xact3d.dspf   # the extracted netlist (Calibre xACT DSPF)
  format: xact-dspf
  top: DFFCHAIN4                                       # top subckt in the DSPF
  cdl: ../inputs/dffchain4/DFFCHAIN4.cdl               # pre-layout netlist: cell names, pins; also the CDL level
  pdk_profile: ../configs/profiles/asap7_xact.yaml     # layer groups, optional name maps
simulator:
  backend: spectre
  includes: [../models/7nm_TT.pm]                      # model files (.include)
  temp: 0
supplies: {VDD: 0.5, VSS: 0}                           # supply ports and their volts
trigger: {pin: CLK, edge: rise, t: 2n, tr: 20p}        # the ONLY pin that moves in the observed window
window: 2n                                             # observed time after the trigger
preamble:                       # steps before the trigger set the state; every step ends before t - settle_window
  CLK: [[0, 0], [0.5n, 1], [1.0n, 0]]                  # first clock edge loads D = 0101
  D0:  [[0, 1], [1.3n, 0]]                             # then D changes to 1010; the trigger edge loads it
  D1:  [[0, 0], [1.3n, 1]]
  D2:  [[0, 1], [1.3n, 0]]
  D3:  [[0, 0], [1.3n, 1]]
events:
  - {name: Q0101to1010}
loads:
  file: ../inputs/loads_wlpi.sp                        # load subckts on output pins (pin -> pin_far)
  map: {"OUT*": WLPI}
levels:                         # write the netlist / simulate it and compare with the full DSPF
  dspf:     {sim: true}         #   the reference; every comparison needs it
  pathcut:  {netlist: false, sim: false}
  polygon:  {netlist: true, sim: true}
  reduced:  {sim: true, tol: [0.3]}
  pi:       {netlist: true, sim: true}
  cdl:      {sim: true}         #   no parasitics: how much the wiring adds
verify:
  target: 0.05                  # PASS if every metric is within 5 % of the full DSPF
  metrics:
    - {type: delay, from: trigger, to: output, at: [pin, far], th: 0.5}
    - {type: slew,  at: pin, lo: 0.1, hi: 0.9}
EOF
show "$CFG"
[ -s "$CFG" ] && ok "1 config written" || bad "1 config written"

# ----------------------------------------------------------------------------------------------------
step "2. Check it (no simulation). Then a broken copy without supplies: the check refuses it in one line." \
     "   Fix the line it names, check again; that is the whole loop with an LLM."
if python3 -m pexreduce check "$CFG"; then ok "2a check accepts the config"; else bad "2a check accepts the config"; fi
grep -v '^supplies' "$CFG" > "$D/broken.yaml"
if python3 -m pexreduce check "$D/broken.yaml"; then bad "2b check refuses the broken copy"; else ok "2b check refuses the broken copy"; fi

if [ $NOSIM = 1 ]; then
    for s in "3 run" "4 explain" "5 what-if" "6 sweep"; do skip "$s"; done
else
# ----------------------------------------------------------------------------------------------------
step "3. Run: discovery, reduction, every level of levels: simulated and compared (about 40 s)." \
     "   The command line can override levels for one call, e.g. --sim dspf,pi --netlists pi."
if python3 -m pexreduce run "$CFG" | tee "$D/run.log" | grep -E "^   (cdl|pi |tol|polygon|full)|^levels"; then
    grep -q FAIL "$D/run.log" && bad "3 run (a level FAILED)" || ok "3 run, every level within target"
else bad "3 run"; fi

# ----------------------------------------------------------------------------------------------------
step "4. Explain: the stage list, then stage 1 at the pi level (one C1 - R - C2)." \
     "   The names a change file needs are read from this output, not guessed."
python3 -m pexreduce explain "$CFG" --list --no-page | head -6
python3 -m pexreduce explain "$CFG" --stage 1 --mode pi --no-page > "$D/explain_pi.txt" && sed -n 2p "$D/explain_pi.txt"
R=$(grep -o 'R_[A-Za-z0-9_]*_pi' "$D/explain_pi.txt" | head -1)
RX=$(sed -n 2p "$D/explain_pi.txt" | sed -E 's/.* -- ([^ ;]+);.*/\1/')
echo "  pi resistor: $R   receiver end: $RX"
[ -n "$R" ] && [ -n "$RX" ] && ok "4 explain gives the pi names ($R, $RX)" || bad "4 explain gives the pi names"

# ----------------------------------------------------------------------------------------------------
step "5. One what-if: 20 % less M1 resistance on stage 1, pi level. --check first (shows the change, no" \
     "   simulation), then the simulation."
cat > "$D/m1_r_0p8.yaml" <<'EOF'
# file: m1_r_0p8
# question: how much faster is CLK -> Q if M1 on the clock net (stage 1) had 20 % less resistance?
mode: pi                        # polygon | reduced | pi: the level the change is made on
scope: {stage: 1}               # which net(s): stage K, inst, net
scale:
  - {layers: {M1.R: 0.8}}       # layer.R or layer.C, a factor; a pi value changes by its M1 share
sim: true                       # simulate (false: show the change only)
EOF
show "$D/m1_r_0p8.yaml"
if python3 -m pexreduce whatif "$CFG" --changes "$D/m1_r_0p8.yaml" --check --no-page | tail -3 &&
   python3 -m pexreduce whatif "$CFG" --changes "$D/m1_r_0p8.yaml" | grep -E "delay|page:" | head -4; then
    ok "5 what-if checked and simulated"; else bad "5 what-if"; fi

# ----------------------------------------------------------------------------------------------------
step "6. A sweep: a soft open of 1k / 3k / 10k in series at the receiver end of $R." \
     "   Several cases in one file, separated by ---; each case complete; all checked before any runs."
for r in 1k 3k 10k; do
cat >> "$D/soft_open_sweep.yaml" <<EOF
# case: $r
mode: pi
scope: {stage: 1}
sim: true
insert:
  - series: {element: $R, end: "$RX"}   # cut $R at its receiver end and put the subckt in between
    netlist: |
      .subckt rsoft a b
      R1 a b $r
      .ends
---
EOF
done
sed -i '$ d' "$D/soft_open_sweep.yaml"                  # no separator after the last case
show "$D/soft_open_sweep.yaml"
if python3 -m pexreduce whatif "$CFG" --changes "$D/soft_open_sweep.yaml" --check --no-page > /dev/null &&
   python3 -m pexreduce whatif "$CFG" --changes "$D/soft_open_sweep.yaml" | sed -n '/=== summary/,$p'; then
    ok "6 sweep checked and simulated"; else bad "6 sweep"; fi
fi

# ----------------------------------------------------------------------------------------------------
step "7. Result"
printf '  %s\n' "${RESULT[@]}"
echo "  files: $D/ (config, change files, runs/dff_new/report/index.html)"
for r in "${RESULT[@]}"; do [ "${r:0:4}" = FAIL ] && exit 1; done
exit 0
