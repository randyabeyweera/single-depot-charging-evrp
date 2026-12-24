"""Comparison of the compiled cost function with the plain Python version."""

import numpy as np

from .hybrid_genetic_search import duty_cost, vector
from .parameters import SCEN
from .scenarios import scenario
from .solution_check import CheckError, reference_duty


def compare_cost_functions(s, n_fast, n_dp):
    """Compare the cost of random duties in both versions."""
    p = scenario(s, 3 if s == "S5" else 0)
    P = vector(p)
    W = np.array([1e12, 1e12, 1e12])  # large weights make every violation visible
    rng = np.random.default_rng([3, SCEN.index(s)])
    ck, cv = np.zeros(1 << 12, np.uint64), np.zeros((1 << 12) + 64)
    worst, done, charged, fine = 0.0, 0, 0, 0.0
    target = n_dp if p["ev"] and p["day"] else n_fast
    tries = 0
    while done < target and tries < 60 * target:
        tries += 1
        k = int(rng.integers(1, 4))
        q = rng.uniform(50, p["Q"], k)
        d = rng.uniform(5, 75, k)
        T = d / 24 + rng.uniform(0.3, 3.0, k)
        E = p["u0"] * d + p["u1"] * q * d * 0.6 + p["aux"] * T + p["idle"]
        ref = reference_duty(p, list(zip(q, d, T, E)))
        x = duty_cost(P, W, k, q, d, T, E, ck, cv, 1e18)
        if ref is None:
            if x < 1e5:
                raise CheckError("the engine accepted a duty that the check rejects")
            continue
        if x > 1e5:  # within rounding of a limit, so both answers are accepted
            if min(abs(x - ref) / 1e12, 1.0) > 1e-6:
                raise CheckError("the engine rejected a duty that the check accepts")
            continue
        worst = max(worst, abs(x - ref))
        done += 1
        if p["ev"] and p["day"] and sum(E) + p["mu"] * min(E) > p["Bu"]:
            charged += 1
            if charged <= 25:
                fine = max(fine, ref - reference_duty(p, list(zip(q, d, T, E)), G=1000))
    return dict(scenario=s, duties=done, charged=charged, worst=worst, fine_grid_loss=fine)
