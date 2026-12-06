* VENDFSM (vending machine, 4 flip-flops) block-mode testbench for pexreduce (mode: block).
* pexreduce runs this file once per level, with {NETLIST} replaced by that level's netlist.
* Start state: credit 10c (set by init: in the config, as nodeset on the flops' slave latches).
* Stimulus: DIME is held high; the first CLK rise takes credit 10c + 10c -> VEND = 1 and credit back to 0.
.include "../../models/7nm_TT.pm"
.include "{NETLIST}"

* output load: 1 fF - 100 ohm - 1 fF on each output
.subckt OUTPI in far gnd
C1 in gnd 1f
R1 in far 100
C2 far gnd 1f
.ends OUTPI

.temp 0
VVDD VDD 0 0.5
VVSS VSS 0 0
VRSTN RSTN 0 0.5
VNICKEL NICKEL 0 0
VDIME DIME 0 0.5
VCLK CLK 0 PWL(0 0 0.99n 0 1.01n 0.5 1.99n 0.5 2.01n 0)
XDUT VSS VDD CR0 CR1 VEND CHG CLK DIME NICKEL RSTN VENDFSM
XL0 CR0 CR0f 0 OUTPI
XL1 CR1 CR1f 0 OUTPI
XL2 VEND VENDf 0 OUTPI
XL3 CHG CHGf 0 OUTPI
.tran 1p 2.5n

* the start state held (volts, judged on the difference: verify.abs in the config)
.measure tran cr1_start find v(CR1) at=0.8n
.measure tran vend_start find v(VEND) at=0.8n
* CLK -> outputs (relative error)
.measure tran d_clk_vend trig v(CLK) val=0.25 rise=1 targ v(VEND) val=0.25 rise=1
.measure tran d_clk_cr1 trig v(CLK) val=0.25 rise=1 targ v(CR1) val=0.25 fall=1
.measure tran s_vend trig v(VEND) val=0.05 rise=1 targ v(VEND) val=0.45 rise=1
.end
