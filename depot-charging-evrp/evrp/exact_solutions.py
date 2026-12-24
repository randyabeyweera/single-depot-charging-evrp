"""Proven optima of small cases by route enumeration and set partitioning."""

import itertools

import numpy as np

from .hybrid_genetic_search import duty_cost, iGRID, solve, vector
from .lower_bounds import lower_bound
from .problems import base_day, mean_depot_distance
from .scenarios import scenario
from .solution_check import trip_values


def small_problem(i):
    """Build a case with seven delivery points.

    Payloads and distances are enlarged so that several trips, several vehicles and daytime
    charging are needed.
    """
    b = base_day()
    rng = np.random.default_rng([77, i])
    ids = np.sort(rng.choice(np.arange(1, len(b["q"])), 7, replace=False))
    ix = np.r_[0, ids]
    f = [14, 18, 22, 26][i % 4] / mean_depot_distance(b["D"], ids)
    q = b["q"][ix].copy()
    q *= [1500, 1900][i % 2] / q.sum()
    q = np.minimum(q, 560.0)
    s = np.full(8, [40, 70][(i // 2) % 2] / 60.0)
    s[0] = 0
    return dict(
        name=f"small{i + 1}",
        case={},
        ids=ids,
        factor=f,
        D=b["D"][np.ix_(ix, ix)] * f,
        T=b["T"][np.ix_(ix, ix)] * f,
        q=q,
        s=s,
    )


def exact(prob, s, extra=0):
    """Enumerate all useful trips and duties and select the best set with a mixed-integer programme."""
    import highspy

    p = scenario(s, extra, prob["case"])
    n = len(prob["q"]) - 1
    trips = {}
    for m in range(1, 1 << n):
        S_ = [i + 1 for i in range(n) if m >> i & 1]
        if sum(prob["q"][S_]) > p["Q"] + 1e-9:
            continue
        opts = []
        for o in itertools.permutations(S_):
            v = trip_values(prob, p, o)
            if p["ev"] and (1 + p["mu"]) * v[3] > p["Bu"] + 1e-9:
                continue
            opts.append(v)
        opts.sort(key=lambda v: (v[1], v[2], v[3]))
        keep = []
        for v in opts:
            if not any(
                w[1] <= v[1] + 1e-12 and w[2] <= v[2] + 1e-12 and w[3] <= v[3] + 1e-12 for w in keep
            ):
                keep.append(v)
        if keep:
            trips[m] = keep
    P = vector(p)
    W = np.array([1e6, 1e6, 1e6])
    ck, cv = np.zeros(1 << 12, np.uint64), np.zeros((1 << 12) + 64)
    P[iGRID] = 200
    duties = {}
    ms = sorted(trips)

    def extend(mask, chosen, last):
        """Add trips to a duty as long as the working day allows it."""
        for a in range(last, len(ms)):
            m = ms[a]
            if mask & m:
                continue
            c = chosen + [m]
            hrs = sum(min(v[2] for v in trips[x]) + p["load"] for x in c)
            if hrs > p["Tw"] + 1e-9:
                continue
            best = 1e17
            for combo in itertools.product(*(trips[x] for x in c)):
                arr = np.array(combo)
                q_, d_, T_, E_ = (np.ascontiguousarray(arr[:, z]) for z in range(4))
                best = min(best, duty_cost(P, W, len(c), q_, d_, T_, E_, ck, cv, 1e18))
            if best < 1e5:
                k = mask | m
                if best < duties.get(k, 1e17):
                    duties[k] = best
            if len(c) < 4:
                extend(mask | m, c, a + 1)

    extend(0, [], 0)
    keys = list(duties)
    h = highspy.Highs()
    h.setOptionValue("output_flag", False)
    h.setOptionValue("mip_rel_gap", 0.0)
    h.setOptionValue("threads", 1)
    for k in keys:
        h.addVar(0.0, 1.0)
    for a, k in enumerate(keys):
        h.changeColCost(a, float(duties[k]))
        h.changeColIntegrality(a, highspy.HighsVarType.kInteger)
    for i in range(n):
        ids = np.array([a for a, k in enumerate(keys) if k >> i & 1], np.int32)
        h.addRow(1.0, 1.0, len(ids), ids, np.ones(len(ids)))
    h.run()
    if h.getModelStatus() != highspy.HighsModelStatus.kOptimal:
        return None
    # one charger is the least any electric fleet can have
    return float(h.getInfo().objective_function_value) + (p["charger"] if p["ev"] else 0.0)


def exact_case(i, s, seconds=6.0):
    """Compare the search and the lower bound with the proven optimum of one small case."""
    prob = small_problem(i)
    extra = 3 if s == "S5" else 0
    opt = exact(prob, s, extra)
    out = dict(problem=prob["name"], scenario=s, optimum=opt)
    if opt is None:
        r = solve(prob, s, extra, 99, 1, seconds)
        out.update(
            found=None if not r["feasible"] else r["check"]["total"], status="no plan exists"
        )
        return out
    r = min(
        (solve(prob, s, extra, 99, sd, seconds) for sd in (1, 2)),
        key=lambda z: z["check"]["total"] if z["feasible"] else 1e18,
    )
    f = r["check"]
    lb = lower_bound(prob, s, extra, f["total"], 99, limit=20)["bound"]
    out.update(
        found=f["total"],
        bound=lb,
        vehicles=f["vehicles"],
        trips=f["trips"],
        chargers=f["chargers"],
        day_kwh=f["day_kwh"],
        seconds=seconds,
        status="exact" if f["chargers"] <= 1 else "exact without charger limit",
    )
    return out
