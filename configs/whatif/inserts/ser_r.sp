* series resistors: a 500 ohm "bad via" and a near-zero one (sanity check: must not change anything)
.subckt ser500 a b
R1 a b 500
.ends ser500
.subckt ser0 a b
R1 a b 1m
.ends ser0
