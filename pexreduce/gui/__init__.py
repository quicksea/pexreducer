# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2026 Alex Liu
"""pexreduce GUI: a local web app over the CLI (python3 -m pexreduce gui).

The GUI computes nothing itself. It runs the same `python3 -m pexreduce ...` commands a user would type (one job at a
time, each logged to cmd.log) and shows what those commands write (summary.csv, reports, drawings).

  server.py   HTTP server on 127.0.0.1 only: JSON API + static page + read-only project files
  jobs.py     job queue: one worker, subprocess, live log, cmd.log
  project.py  reads configs and run outputs (P2: stages, explain / what-if history)
  static/     index.html, app.js, app.css (no external files, works offline)

Phases: P1 run (this) · P2 explain + what-if (YAML change files, Check then Simulate) + LLM prompt builder ·
P3 click on drawings to select.
"""
