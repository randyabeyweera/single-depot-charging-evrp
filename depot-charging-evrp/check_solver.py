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
Check the solver without the delivery data. This takes about 5 to 10 minutes.

The first part compares the compiled cost function with the plain Python version on random duties.
The second part solves ten published instances (Uchoa et al., 2017) for distance only.

    uv run check_solver.py
    uv run check_solver.py --seconds 60     longer benchmark runs
"""

import argparse

from evrp.benchmarks import benchmark_run, benchmarks
from evrp.parameters import SCEN
from evrp.verification import compare_cost_functions


def main():
    ap = argparse.ArgumentParser(description="Checks the solver without the delivery data")
    ap.add_argument("--seconds", type=float, default=30.0, help="run time per benchmark instance")
    a = ap.parse_args()
    ok = True
    print("Preparing the solver. The first start takes 1 to 4 minutes.", flush=True)
    for s in SCEN:
        r = compare_cost_functions(s, 300, 20)
        good = r["worst"] < 0.01
        ok &= good
        print(
            f"{s}: {r['duties']} random duties, largest cost difference LKR {r['worst']:.6f}   "
            f"{'pass' if good else 'FAIL'}",
            flush=True,
        )
    gaps = []
    for name in benchmarks():
        r = benchmark_run(name, 1, a.seconds)
        gaps.append(100 * (r["distance"] / r["best_known"] - 1))
        print(
            f"{name}: distance {r['distance']:,.0f}, best known {r['best_known']:,.0f}, gap "
            f"{gaps[-1]:.2f}%",
            flush=True,
        )
    print(f"Average gap to the best-known values: {sum(gaps) / len(gaps):.2f}%")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
