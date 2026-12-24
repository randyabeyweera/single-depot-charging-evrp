#!/usr/bin/env python3
# /// script
# requires-python = "==3.12.*"
# dependencies = ["numpy==2.4.6", "matplotlib==3.11.2"]
# ///
"""
Rebuild Tables 7 and 8 and Figures 4 to 7 of the paper from the published results.

This takes less than a minute and needs neither the delivery data nor the solver.

    uv run make_paper_outputs.py
    uv run make_paper_outputs.py --results output      use the results of a new run
"""

import argparse
from pathlib import Path

from evrp.paper_outputs import PaperOutputs


def main():
    root = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description="Rebuild the tables and figures of the paper")
    ap.add_argument(
        "--results", type=Path, default=root / "results", help="folder with the results"
    )
    folder = ap.parse_args().results
    PaperOutputs(folder / "data", folder / "paper").all()
    print(f"Tables and figures are in {folder / 'paper'}")


if __name__ == "__main__":
    main()
