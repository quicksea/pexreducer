* decomposition of par_rc: the 200 ohm alone, and the two 0.05 fF caps alone
.subckt par_r a b
R1 a b 200
.ends par_r
.subckt par_c a b
C1 a 0 0.05f
C2 b 0 0.05f
.ends par_c
