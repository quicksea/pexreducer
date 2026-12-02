* parallel path WITH its own wire cap: pi model, 200 ohm and 0.05 fF at each end (the caps add load)
.subckt par_rc a b
R1 a b 200
C1 a 0 0.05f
C2 b 0 0.05f
.ends par_rc
