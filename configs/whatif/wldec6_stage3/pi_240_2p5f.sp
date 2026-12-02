* parallel pi ladder: 0.8 x 300 ohm = 240 ohm, 2.5 fF at each end (2 x 2.5 fF)
.subckt pi_240_2p5f a b
R1 a b 240
C1 a 0 2.5f
C2 b 0 2.5f
.ends pi_240_2p5f
