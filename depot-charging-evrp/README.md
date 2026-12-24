# Depot charging of electric last-mile delivery fleets

Model, solver and results for the paper

> Abeyweera, R., Perera, L. and Mudith W. Depot charging of electric last-mile delivery fleets: Cost and emissions in Colombo, Sri Lanka. Manuscript submitted for publication.

The study compares ways of charging a small electric delivery fleet at its depot with a conventional diesel fleet. Routes, trips, vehicles, chargers and charging are optimised together on total cost, which includes the carbon cost.

| Scenario | Vehicles | Charging |
|---|---|---|
| S1 Conventional | ICEV | None |
| S2 Overnight AC | EV | Overnight |
| S3 Daytime AC | EV | Overnight and between trips on AC chargers |
| S4 Daytime DC | EV | Overnight and between trips on DC fast chargers |
| S5 Larger battery | EV with a larger battery | Overnight |

## Getting started

Install [uv](https://docs.astral.sh/uv/). It sets up Python 3.12 and all packages automatically, and no compiler is needed.

**Rebuild the tables and figures of the paper.** This takes less than a minute.

```
uv run make_paper_outputs.py
```

**Check the solver.** The first part compares two separate versions of the cost function. The second part solves published benchmark instances. This takes about 5 to 10 minutes. With the short runs of this check the average gap is about 1%. The paper reports 0.34% for the best of three longer runs.

```
uv run check_solver.py
```

**Run the study.** The inputs are described in [data/README.md](data/README.md). The complete study takes about 15 hours on a laptop with four performance cores, and an interrupted study continues when the command is repeated.

```
uv run run_experiments.py --test
uv run run_experiments.py
```

## From the paper to the files

| Paper | File |
|---|---|
| Tables 3, 5 and 6, parameters and scenarios | `evrp/parameters.py`, `evrp/scenarios.py` |
| Table 4, order data of the selected day | `data/delivery_points.csv` |
| Table 7, results for the selected day | `results/paper/tables/Table_7.csv` |
| Table 8, sensitivity analysis | `results/paper/tables/Table_8.csv` |
| Figures 4 to 7 | `results/paper/figures` |
| Equations (1) to (12), cost and constraints | `evrp/solution_check.py` |
| Section 3.2, hybrid genetic search | `evrp/hybrid_genetic_search.py` |
| Section 3.3, lower bound | `evrp/lower_bounds.py` |
| Section 3.3, small instances and benchmark | `evrp/exact_solutions.py`, `evrp/benchmarks.py` |
| Equation (14), cost difference intervals | `results/data/cost_difference_intervals.csv` |
| Equation (15), break-even grid factor | `evrp/reporting.py` |
| Section 3.4, Monte Carlo analysis | `evrp/problems.py`, `evrp/experiments.py` |

## Structure

```
make_paper_outputs.py    tables and figures of the paper
check_solver.py          solver checks without the case study data
run_experiments.py       complete study
evrp/                    model, solver, experiments and reporting
data/                    order data and benchmark instances
results/                 results of the study
```

## Data availability

The order data of the selected day and all results are included with the permission of the retailer. Customer names, addresses and coordinates were removed.

## Reproducibility

Random seeds are fixed and package versions are pinned. The length of a run is set by time, as in Table 3, so the number of iterations depends on the computer. The published results were obtained on an Apple MacBook Air with an M1 processor.

## Authors

- Randula Abeyweera, Department of Civil Engineering, University of Moratuwa, Sri Lanka
- Loshaka Perera, Department of Finance, Supply Chain and Transportation, North Dakota State University, ND, USA

## Licence and citation

The code is released under the MIT licence. The order data and results may be used with a citation of the paper. Citation details are in `CITATION.cff`.

## References

Uchoa, E., Pecin, D., Pessoa, A., Poggi, M., Vidal, T. and Subramanian, A. (2017). New benchmark instances for the capacitated vehicle routing problem. *European Journal of Operational Research*, 257(3), 845-858. https://doi.org/10.1016/j.ejor.2016.08.012

Vidal, T. (2022). Hybrid genetic search for the CVRP. Open-source implementation and SWAP* neighborhood. *Computers & Operations Research*, 140, 105643. https://doi.org/10.1016/j.cor.2021.105643
