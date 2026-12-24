#!/usr/bin/env python3
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "numba==0.64.0",
#   "llvmlite==0.46.0",
#   "numpy==2.4.6",
#   "matplotlib==3.11.2",
#   "highspy==1.16.1",
# ]
# ///
"""
Run the complete study and write all tables and figures.

    uv run run_experiments.py --test      short test of the whole program (minutes)
    uv run run_experiments.py             full study (about 61 core hours)
    uv run run_experiments.py --report    rebuild tables and figures from saved runs

A stopped run continues when the same command is given again.
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser(
        description="Depot charging options for a last-mile delivery fleet"
    )
    ap.add_argument("--test", action="store_true", help="short test of the whole program")
    ap.add_argument(
        "--report", action="store_true", help="only rebuild tables and figures from finished runs"
    )
    ap.add_argument(
        "--workers",
        type=int,
        default=0,
        help="number of cores (default: all, or the performance cores of a Mac)",
    )
    ap.add_argument(
        "--out", default="", help="output folder (default: output, or output_test with --test)"
    )
    a = ap.parse_args()
    if a.workers < 0:
        ap.error("--workers must be 1 or more")
    if not all(
        (ROOT / "data" / f).is_file()
        for f in ("delivery_points.csv", "distance_matrix_m.csv", "travel_time_matrix_s.csv")
    ):
        sys.exit(
            "The distance and travel time matrices are not in the data folder. See data/README.md.\n"
            "The tables and figures can be rebuilt without them with  uv run make_paper_outputs.py"
        )
    out = (
        Path(a.out).expanduser().resolve()
        if a.out
        else ROOT / ("output_test" if a.test else "output")
    )
    out.mkdir(parents=True, exist_ok=True)
    job = dict(out=str(out), test=a.test, report=a.report, workers=a.workers, quiet=True)
    env = dict(os.environ, PYTHONUTF8="1", PYTHONPATH=str(ROOT))
    p = subprocess.Popen([sys.executable, "-m", "evrp.main", json.dumps(job)], env=env, cwd=ROOT)
    while True:
        try:
            return p.wait()
        except KeyboardInterrupt:
            continue  # the study saves its work and ends by itself


if __name__ == "__main__":
    sys.exit(main())
