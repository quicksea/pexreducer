#!/usr/bin/env bash
# ======================================================================================================
#  pexreduce quick demo: four small studies, step by step (about 3 minutes)
#  At the end it writes pexreduce_quickdemo_tutorial.html: the same steps explained, with charts and drawings.
#
#  How to use this file
#    ./quickdemo.sh            run every step
#    ./quickdemo.sh --step     stop before each step and wait for Enter (to read along)
#  You can also copy any `python3 -m pexreduce ...` line below and type it yourself, one at a time.
#
#  Needs: Python 3 with numpy + PyYAML (pip install -r requirements.txt), and Cadence `spectre` on PATH.
#
#  The three commands of pexreduce
#    run      reduce the DSPF of one design for one event, simulate every level against the full DSPF,
#             write the report  ->  runs/<name>/report/index.html
#    explain  where does the R / C of a stage come from (layers, original DSPF elements, drawings)
#    whatif   change something (a layer's R, a transistor's Vt or fingers, an extra RC path) and
#             re-simulate: base vs changed delay
#  Every explain / whatif call also writes a page: runs/<name>/report/explain/index.html
# ======================================================================================================
cd "$(dirname "$0")"      # run from the folder this file is in
set -e                    # stop at the first command that fails

step() {                  # prints the explanation of the next step (and waits if --step was given)
    echo
    echo "------------------------------------------------------------------------------------------"
    for line in "$@"; do echo "  $line"; done
    echo "------------------------------------------------------------------------------------------"
    if [ "${STEP_MODE:-}" = 1 ]; then read -r -p "  press Enter to run it " _; fi
}
if [ "${1:-}" = "--step" ]; then STEP_MODE=1; fi

step "0. Self-test (about 1 s, no simulator): every module imports, the GUI starts and refuses what it must."
python3 -m pexreduce selftest


# ======================================================================================================
#  Study 1: WLDEC6 word-line decoder, CLK rise -> WL41 (address 41)
# ======================================================================================================
step "1. Reduce + verify the decoder (about 45 s)." \
     "   Look at: the level table. 'pathcut' = full RC of the event path, 'polygon' = one R per layer shape," \
     "   'tol 0.3' = reduced. Worst error vs the full DSPF: 0.385 / 0.387 / 0.441 %."
python3 -m pexreduce run configs/wldec6_a41_tt0p5v_0c.yaml

step "2. Explain stage 3 at the reduced level (under 1 s)." \
     "   Stage 3 = net RDEC_CLK1, driven by cell XRB1. Look at: 'all R of stage 3, by layer' (M4 dominates)."
python3 -m pexreduce explain configs/wldec6_a41_tt0p5v_0c.yaml --stage 3

step "3. Explain stage 3 at the polygon level." \
     "   Look at: the chain of shapes from XRB1 to the receiver, with node names (e.g. RDEC_CLK1:247)." \
     "   Those node names are what you use to insert an extra RC path (step 8)."
python3 -m pexreduce explain configs/wldec6_a41_tt0p5v_0c.yaml --stage 3 --mode polygon

step "4. What if every XRB1 transistor had a 30 mV lower Vt? (polygon level, about 7 s)" \
     "   Change file: configs/whatif/wldec6_stage3/c2_vt30_polygon.yaml. Expected: WL41 delay -5.00 %."
python3 -m pexreduce whatif configs/wldec6_a41_tt0p5v_0c.yaml --changes configs/whatif/wldec6_stage3/c2_vt30_polygon.yaml

step "5. Same, NMOS only (reduced level). Expected: +0.22 % (slower: the NMOS turns off later on a rising output)."
python3 -m pexreduce whatif configs/wldec6_a41_tt0p5v_0c.yaml --changes configs/whatif/wldec6_stage3/c3_nmos_vt30_reduced.yaml

step "6. What if XRB1 had 2x fingers? (reduced level). Expected: -4.33 %."
python3 -m pexreduce whatif configs/wldec6_a41_tt0p5v_0c.yaml --changes configs/whatif/wldec6_stage3/c4_2xfinger_reduced.yaml

step "7. What if the M4 run between nodes A and B had 30 % less R? (polygon level). Expected: -0.36 %." \
     "   A = RDEC_CLK1:247, B = RDEC_CLK1:249 (from step 3)."
python3 -m pexreduce whatif configs/wldec6_a41_tt0p5v_0c.yaml --changes configs/whatif/wldec6_stage3/c5_m4_AB_0p7_polygon.yaml

step "8. What if we add a parallel path A-B: 240 ohm with 2.5 fF at each end? (polygon level). Expected: +7.69 %." \
     "   The inserted subckt is configs/whatif/wldec6_stage3/pi_240_2p5f.sp. Its caps make it slower."
python3 -m pexreduce whatif configs/wldec6_a41_tt0p5v_0c.yaml --changes configs/whatif/wldec6_stage3/c6_pi_AB_polygon.yaml


# ======================================================================================================
#  Study 2: four D flip-flops, CLK -> Q. Stage 1 = the clock net CK (the most resistive stage)
# ======================================================================================================
step "9. Reduce + verify the flip-flops (about 20 s). Worst error: 0.002 / 0.002 / 1.125 %."
python3 -m pexreduce run configs/dff4_clk2q_tt0p5v_0c.yaml

step "10. Explain stage 1 (CK), reduced level. Look at: most of CK's R is the flops' own gate poly (Gate_1)."
python3 -m pexreduce explain configs/dff4_clk2q_tt0p5v_0c.yaml --stage 1

step "11. Explain stage 1, polygon level: 67 shapes on CK."
python3 -m pexreduce explain configs/dff4_clk2q_tt0p5v_0c.yaml --stage 1 --mode polygon

step "12. What if the clock buffer XCB had 2x fingers? (reduced). Expected: OUT1 -6.28 %."
python3 -m pexreduce whatif configs/dff4_clk2q_tt0p5v_0c.yaml --changes configs/whatif/dff4_stage1/c2_2xfinger_reduced.yaml

step "13. What if XCB had a 30 mV lower Vt? (polygon). Expected: OUT1 -2.45 %."
python3 -m pexreduce whatif configs/dff4_clk2q_tt0p5v_0c.yaml --changes configs/whatif/dff4_stage1/c3_vt30_polygon.yaml

step "14. What if every V1 via on the whole path had 2x R? (polygon). Expected: OUT1 +0.04 % (vias barely matter here)."
python3 -m pexreduce whatif configs/dff4_clk2q_tt0p5v_0c.yaml --changes configs/whatif/dff4_stage1/c4_v1_r_x2_path_polygon.yaml


# ======================================================================================================
#  Study 3: 2-bit adder tree, P0 rise -> Z0..Z3. Z1 is the slowest output; its path: stages 1, 5, 8, 12, 15
# ======================================================================================================
step "15. Reduce + verify the adder (about 25 s). Worst error: 0.614 / 0.614 / 0.554 %."
python3 -m pexreduce run configs/addtree2_p0rise_tt0p5v_0c.yaml

step "16. Explain stage 12 (net WS1, the most resistive net on the Z1 path), reduced level."
python3 -m pexreduce explain configs/addtree2_p0rise_tt0p5v_0c.yaml --stage 12

step "17. Explain stage 12, polygon level (28 shapes)."
python3 -m pexreduce explain configs/addtree2_p0rise_tt0p5v_0c.yaml --stage 12 --mode polygon

step "18. Which stage's drive matters most for Z1? 10 % weaker transistors in each Z1 stage, one at a time" \
     "    and all together (7 simulations, 4 at a time, about 20 s). Expected: about +2 % each, Z1 +10.75 % together."
python3 -m pexreduce whatif configs/addtree2_p0rise_tt0p5v_0c.yaml --changes configs/whatif/addtree2_z1/c1_drive_split_z1path_reduced.yaml

step "19. What if WS1's M3 had 30 % less R? (polygon). Expected: Z1 -0.01 % (the wire is not the problem)."
python3 -m pexreduce whatif configs/addtree2_p0rise_tt0p5v_0c.yaml --changes configs/whatif/addtree2_z1/c2_ws1_m3_r_0p7_polygon.yaml

step "20. What if the shared driver XUMJ0 had 2x fingers? (reduced). Expected: Z1 -5.85 %."
python3 -m pexreduce whatif configs/addtree2_p0rise_tt0p5v_0c.yaml --changes configs/whatif/addtree2_z1/c3_xumj0_2xfinger_reduced.yaml

step "21. What if one V1 via on WS1 were bad (+500 ohm in series)? (polygon). Expected: Z1 +0.17 %."
python3 -m pexreduce whatif configs/addtree2_p0rise_tt0p5v_0c.yaml --changes configs/whatif/addtree2_z1/c4_ws1_bad_via_polygon.yaml


# ======================================================================================================
#  Study 4: block mode. A vending-machine state machine (4 flip-flops): no single trigger, a start state,
#  your own testbench. The whole netlist is reduced; the testbench runs on every level; its .measure
#  results are compared with the full DSPF (docs/BLOCK_MODE.md).
# ======================================================================================================
step "21b. Block mode: VENDFSM with its own testbench (about 20 s)." \
     "   Config: configs/vendfsm_block_tt0p5v_0c.yaml (mode: block, testbench:, init: start state credit 10c)." \
     "   Testbench: inputs/vendfsm/tb_vendfsm_block.sp ({NETLIST} = each level, .measure lines)." \
     "   Look at: per measure, value and error vs the full DSPF. Worst error: polygon 0.001 %, reduced 0.496 %."
python3 -m pexreduce run configs/vendfsm_block_tt0p5v_0c.yaml

step "21c. Explain in block mode: the stage list (cells in logic-depth order from the inputs, loops cut at the" \
     "   flip-flops), then stage 4 (VENDB, the VEND flip-flop output) by layer. Schematic: runs/vendfsm_block_tt0p5v_0c/tol0.3/schematic/"
python3 -m pexreduce explain configs/vendfsm_block_tt0p5v_0c.yaml --list
python3 -m pexreduce explain configs/vendfsm_block_tt0p5v_0c.yaml --stage 4

step "21d. What-if in block mode: the VEND flip-flop 10 % weaker. Your testbench runs on base and changed netlists." \
     "   Expected: d_clk_vend +9.45 %, s_vend +4.48 %."
python3 -m pexreduce whatif configs/vendfsm_block_tt0p5v_0c.yaml --changes configs/whatif/vendfsm_block/c1_xfv_weaker_reduced.yaml

step "21e. What-if: the VEND output inverter with 2x fingers. Expected: s_vend -22.1 % (sharper), d_clk_vend +0.80 %" \
     "   (the bigger gate loads the flip-flop output)."
python3 -m pexreduce whatif configs/vendfsm_block_tt0p5v_0c.yaml --changes configs/whatif/vendfsm_block/c2_vend_out_2xfinger_reduced.yaml

step "21f. Internal event: from the VEND flip-flop's internal clock XFV/CLKN (falling) to VEND, with the full RC of" \
     "   that path only (about 20 s). Config: configs/vendfsm_int_clkn_vend_tt0p5v_0c.yaml (mode: internal, source:" \
     "   the block run above). The tool finds the stages between the two nets, cuts them out and replays the boundary" \
     "   (and the switching neighbours: aggressors) from the block run. Look at: every level against two references:" \
     "   the cut's DSPF (reduction 0.166 %) and the full DSPF before the cut (total 0.236 %; the cut itself 0.183 %)."
python3 -m pexreduce run configs/vendfsm_int_clkn_vend_tt0p5v_0c.yaml

# ======================================================================================================
step "22. Check every result against the reference numbers (quickdemo_expected.yaml)."
python3 quickdemo_check.py

step "23. Build the tutorial page from these results: pexreduce_quickdemo_tutorial.html (open it in a browser)." \
     "    Every step above, what it means, what to look at, what changed, and whether the physics makes sense."
python3 quickdemo_tutorial.py

echo
echo "Tutorial (open in a browser):  pexreduce_quickdemo_tutorial.html"
echo "Reports (open in a browser):"
echo "  runs/wldec6_a41_tt0p5v_0c/report/index.html"
echo "  runs/dff4_clk2q_tt0p5v_0c/report/index.html"
echo "  runs/addtree2_p0rise_tt0p5v_0c/report/index.html"
echo "  (each has a link to the page of every explain / whatif call above)"
