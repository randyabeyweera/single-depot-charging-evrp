"""Published CVRP benchmark instances (Uchoa et al., 2017) and distance-only runs."""

import json

import numpy as np

from .hybrid_genetic_search import solve_distance
from .parameters import REF_DISTANCE
from .problems import DATA, base_day


def benchmarks():
    """Return the benchmark instances by name."""
    return json.loads(
        (DATA / "benchmarks" / "cvrplib_x_instances.json").read_text(encoding="utf-8")
    )


def benchmark_run(name, seed, seconds):
    """Solve one benchmark instance for distance only and compare it with the best-known value.

    The names day750 and day688 stand for the selected day with that payload capacity.
    """
    if name.startswith("day"):
        Q = float(name[3:])
        b = base_day()
        r = solve_distance(b["D"], b["q"], Q, seed, seconds)
        return dict(
            instance=name,
            best_known=REF_DISTANCE[int(Q)],
            distance=r["distance"],
            routes=r["routes"],
            iterations=r["iterations"],
        )
    x = benchmarks()[name]
    c = np.array(x["coordinates"], float)
    D = np.floor(np.sqrt(((c[:, None] - c[None]) ** 2).sum(-1)) + 0.5)
    r = solve_distance(D, np.array(x["demand"], float), x["capacity"], seed, seconds)
    return dict(
        instance=name,
        best_known=x["best_known_distance"],
        distance=r["distance"],
        routes=r["routes"],
        iterations=r["iterations"],
    )
