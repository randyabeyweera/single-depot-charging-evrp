"""Tests of the model, the search, the solution check and the lower bounds, with invented data."""

import copy
import itertools
import json
import math
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))
import depot_fleet_tool as tool

PAPER = dict(
    stop_min=4.0, extra_order_min=1.0, load_min=20.0, work_h=12.0, night_h=12.0, wage=333.0,
    min_paid_h=6.0, ice_Q=750.0, f0=0.0493, f1=0.0000168, idle_l=0.28 / 3, diesel=121.0, ice_F=877.0,
    ice_maint=1.66, phi_F=3.36, ev_Q=688.0, e0=0.0916, e1=0.0000498, aux_kw=0.1, battery=12.4,
    usable=0.90, margin=0.10, plug_min=3.0, eta=0.92, ev_F=414.0, ev_maint=1.14, phi_E=0.50,
    ac_kw=3.0, dc_kw=27.0, dc_bulk_share=0.80, dc_tail_min=16.0, charger_ac=37.0,
    charger_dc=1184.0, demand=36.2, day_price=21.80, night_price=18.70, bat_day=312.0,
    wear_ac=30.9, wear_dc=33.9, scc=37.5, kg_per_kwh=8.7, max_extra=24, step=1.0,
)  # fmt: skip


def invented(n, seed=1, spread=6.0, kg=(5, 40), level=1, **changes):
    """Inputs of an invented depot with n customers in a square around it."""
    rng = np.random.default_rng(seed)
    xy = np.vstack([[0, 0], rng.uniform(-spread, spread, (n, 2))])
    km = np.hypot(*(xy[:, None] - xy[None]).transpose(2, 0, 1)) * 1.3
    places = ["DEPOT"] + [f"C{i:03d}" for i in range(1, n + 1)]
    inputs = {
        "name": "Invented day", "currency": "EUR", "open_h": 8.0, "close_h": 18.0,
        "load_min": 15.0, "stop_min": 5.0, "extra_order_min": 1.0, "wage": 22.0,
        "min_paid_h": 4.0, "days": 300.0, "interest": 0.05, "fuel_price": 1.7, "fuel_factor": 3.2,
        "day_price": 0.28, "night_price": 0.22, "demand_month": 9.0, "grid": 0.35,
        "grid_other": [], "carbon_tonne": 100.0, "traffic": 1.0, "speed": None,
        "ice": {"name": "Conventional", "price": 30000.0, "life": 10.0, "payload": 700.0,
                "economy": 11.0, "maint": 0.06, "extra_full": 26.0, "idle_min": 2.0,
                "idle_lph": 1.0},
        "ev": {"name": "Electric", "price": 36000.0, "life": 10.0, "payload": 600.0,
               "range": 120.0, "maint": 0.04, "extra_full": 37.0, "aux_kw": 0.2},
        "battery": {"kwh": 30.0, "price_kwh": 250.0, "life": 10.0, "cycles": 2000.0,
                    "reserve": 10.0, "margin": 10.0, "kg_per_kwh": 6.0, "step": 3.0,
                    "largest": 60.0, "eta": 92.0, "dc_wear": 10.0},
        "ac": {"kw": 7.4, "price": 900.0, "life": 10.0},
        "dc": {"kw": 50.0, "price": 25000.0, "life": 10.0, "slow_at": 80.0, "tail_min": 20.0},
        "plug_min": 2.0,
        "orders": [
            [str(100 + i), places[i], round(float(rng.uniform(*kg)), 1)] for i in range(1, n + 1)
        ],
        "places": places, "coordinates": {}, "km": km.tolist(),
        "min": (km / 25 * 60 + 0.5 * (km > 0)).tolist(), "source": "own",
        "times_from_speed": False,
        "tests": {"level": level, "options": ["S1", "S2", "S3", "S4", "S5"], "service_min": None,
                  "energy_pct": None, "prices": None, "sizes": None, "distances": None,
                  "groups": 5},
    }  # fmt: skip
    for key, value in changes.items():
        inputs[key] = dict(inputs[key], **value) if isinstance(value, dict) else value
    return inputs


def problem(inputs):
    """Values of the model and the day for some inputs."""
    base = tool.model_values(inputs)
    day, _, problems = tool.build_day(inputs, base)
    assert not problems
    return base, day


def solve(prob, p, seed=1, patience=300):
    """One run of the search with the separate check."""
    rule = dict(patience=patience, first=5 * patience, most=5 * patience, only_first=False)
    return tool.solve_once(prob, p, len(prob["q"]) - 1, seed, rule)


def study(inputs, folder, workers=1, show=lambda *a: None):
    """Run all stages of the level and return the results."""
    base, day = problem(inputs)
    st = tool.Study(inputs, base, day, inputs["tests"]["level"], folder, workers, lambda t: None)
    try:
        st.prepare(lambda *a: None)
        for stage in tool.STAGES[inputs["tests"]["level"]]:
            st.run(stage, show)
        return st.results()
    finally:
        st.close()


def costs(results):
    """Costs, vehicles and plans of the day, without values that depend on the computer."""
    keys = ("status", "total", "vehicles", "battery_kwh", "bound", "mean_total", "plan")
    return {s: [o.get(k) for k in keys] for s, o in results["day"].items()}


# Values of the model


def test_values_of_the_paper():
    """The facts of the paper give the values of Table 5."""
    inputs = invented(2)
    inputs.update(
        currency="LKR", open_h=9.0, close_h=21.0, load_min=20.0, stop_min=4.0, wage=333.0,
        min_paid_h=6.0, days=365.0, interest=0.08, fuel_price=121.0, fuel_factor=3.36,
        day_price=21.80, night_price=18.70, demand_month=1100.0, grid=0.50,
        carbon_tonne=37500.0, plug_min=3.0,
        ice=dict(price=2740000.0, life=15.0, payload=750.0, economy=18.0, maint=1.66,
                 extra_full=26.0, idle_min=3.0, idle_lph=1.89),
        ev=dict(price=1960000.0, life=13.0, payload=688.0, range=110.0, maint=1.14,
                extra_full=37.0, aux_kw=0.1),
        battery=dict(kwh=12.4, price_kwh=61700.0, life=10.0, cycles=2000.0, reserve=10.0,
                     margin=10.0, kg_per_kwh=8.7, step=1.0, largest=36.4, eta=92.0, dc_wear=10.0),
        ac=dict(kw=3.0, price=90000.0, life=10.0),
        dc=dict(kw=27.0, price=2900000.0, life=10.0, slow_at=80.0, tail_min=16.0),
    )  # fmt: skip
    km = np.array([[0.0, 24.0, 12.0], [24.0, 0.0, 12.0], [12.0, 12.0, 0.0]])
    inputs["km"], inputs["min"] = km.tolist(), (km / 24 * 60).tolist()  # 24 km/h on average
    base = tool.model_values(inputs)
    assert set(base) == set(PAPER)
    for key, value in PAPER.items():
        assert base[key] == pytest.approx(value, rel=0.02), key
    assert base["idle_l"] == pytest.approx(3.0 * 1.89 / 60)
    rows = tool.values_table(inputs, base)
    assert all(len(row) == 4 and math.isfinite(row[1]) for row in rows)


def test_no_interest():
    """Without interest a price is spread evenly over its life."""
    inputs = invented(3, interest=0.0)
    base = tool.model_values(inputs)
    assert base["ice_F"] == pytest.approx(30000.0 / 10 / 300)
    assert tool.model_values(dict(inputs, interest=1e-7))["ice_F"] == pytest.approx(base["ice_F"])


def test_impossible_facts():
    """Facts that contradict each other give a message instead of a result."""
    with pytest.raises(tool.ToolError):
        tool.model_values(invented(3, battery={"price_kwh": 2000.0}))
    with pytest.raises(tool.ToolError):
        tool.model_values(invented(3, ev={"aux_kw": 20.0}))


def test_heavy_stop_is_split():
    """A stop above the payload of one vehicle becomes equal deliveries of the same location."""
    inputs = invented(4)
    inputs["orders"].append(["999", "C002", 1300.0])
    base = tool.model_values(inputs)
    day, notes, problems = tool.build_day(inputs, base)
    assert not problems and len(notes) == 1 and "C002" in notes[0]["text"]
    assert day["places"].count("C002") == 3 and day["split_stops"] == 1
    assert day["q"].max() <= base["ev_Q"]
    assert day["q"].sum() == pytest.approx(sum(kg for _, _, kg in inputs["orders"]))


def test_customer_too_far_for_the_day():
    """A customer beyond the working day of the conventional vehicle is a problem of the inputs."""
    inputs = invented(4)
    for i in range(5):
        for j in range(5):
            if (i == 3) != (j == 3):
                inputs["km"][i][j], inputs["min"][i][j] = 200.0, 320.0
    _, _, problems = tool.build_day(inputs, tool.model_values(inputs))
    assert len(problems) == 1 and "C003" in problems[0]["place"]
    assert set(problems[0]) == {"place", "problem", "fix"}


def test_suggestions():
    """Neat order volumes and distances, and no service time of zero or less."""
    assert tool.suggested_sizes(171) == [25, 50, 100, 150]
    assert tool.suggested_distances(8.35) == [4, 8, 12, 16]
    for n in range(10, 400):
        sizes = tool.suggested_sizes(n)
        assert len(sizes) == 4 and sizes[-1] < n
    inputs = invented(3, stop_min=1.0)
    tests = tool.list_tests(inputs, tool.model_values(inputs))
    assert [t["x"] for t in tests] == [2.0, 3.0, -20.0, -10.0, 10.0, 20.0]


# Search against exact optima


def exact_cost(prob, p):
    """Proven least cost of a small problem with at most one charger.

    All trips and duties are enumerated. The best set of duties follows by dynamic programming.
    """
    n = len(prob["q"]) - 1
    trips = {}
    for m in range(1, 1 << n):
        stops = [i + 1 for i in range(n) if m >> i & 1]
        if prob["q"][stops].sum() > p["Q"] + 1e-9:
            continue
        keep = []
        for order in itertools.permutations(stops):
            v = tool.trip_values(prob, p, order)
            if p["ev"] and (1 + p["mu"]) * v[3] > p["Bu"] + 1e-9:
                continue
            if any(all(w[k] <= v[k] + 1e-12 for k in (1, 2, 3)) for w in keep):
                continue
            keep = [w for w in keep if not all(v[k] <= w[k] + 1e-12 for k in (1, 2, 3))] + [v]
        if keep:
            trips[m] = keep
    scaled, f = tool.scale_prices(p)
    P = tool.parameter_vector(scaled, n, 8)
    P[tool.iGRID] = 200
    W = np.full(3, 1e6)
    ck, cv = np.zeros(1 << 12, np.uint64), np.zeros((1 << 12) + 40)
    duties = {}
    masks = sorted(trips)

    def extend(mask, chosen, last):
        """Add trips to a duty as long as the working day allows it."""
        for a in range(last, len(masks)):
            m = masks[a]
            if mask & m:
                continue
            c = chosen + [m]
            if sum(min(v[2] for v in trips[x]) + p["load"] for x in c) > p["Tw"] + 1e-9:
                continue
            best = 1e17
            for combination in itertools.product(*(trips[x] for x in c)):
                q, d, T, E = (np.array(x) for x in zip(*combination, strict=True))
                best = min(best, tool.duty_cost(P, W, len(c), q, d, T, E, ck, cv, 1e18))
            if best < 1e5:
                duties[mask | m] = min(best, duties.get(mask | m, 1e17))
            if len(c) < n:
                extend(mask | m, c, a + 1)

    extend(0, [], 0)
    least = [0.0] + [1e17] * ((1 << n) - 1)
    for m in range(1, 1 << n):
        low = m & -m
        part = m
        while part:
            if part & low and part in duties:
                least[m] = min(least[m], duties[part] + least[m ^ part])
            part = (part - 1) & m
    return least[-1] / f + (p["charger"] if p["ev"] else 0.0)


SMALL = [
    dict(seed=1, spread=12.0, kg=(60, 250)),
    dict(seed=2, spread=16.0, kg=(100, 300), stop_min=40.0),
    dict(seed=3, spread=20.0, kg=(60, 250), stop_min=60.0),
    dict(seed=4, spread=14.0, kg=(150, 350), ev={"range": 90.0}),
    dict(seed=5, spread=10.0, kg=(200, 400), ev={"range": 60.0}, close_h=16.0),
]


@pytest.mark.parametrize("case", SMALL, ids=lambda c: f"case {c['seed']}")
def test_search_finds_the_optimum(case):
    """Search, check and lower bound agree with the proven optimum of small cases."""
    base, day = problem(invented(6, **case))
    for s in tool.OPTIONS:
        p = tool.option_values(s, 9.0 if s == "S5" else 0.0, base)
        assert not any(len(x) for x in tool.out_of_reach(day, p).values())
        optimum = exact_cost(day, p)
        found = min((solve(day, p, seed) for seed in (1, 2)), key=lambda r: r["check"]["total"])
        c = found["check"]
        assert c["total"] >= optimum - 1e-6 * optimum
        if c["chargers"] <= 1:
            assert c["total"] == pytest.approx(optimum, rel=1e-5), s
        routes = [t for v in found["vehicles"] for t in v["trips"]]
        b = tool.lower_bound(day, p, c["total"], c["vehicles"], 6, routes, 60)["bound"]
        assert 0 < b <= optimum * (1 + 1e-6)


def reference_duty(p, trips, grid=40):
    """Cost of one duty without chargers in plain Python, for trips of load, km, hours and use."""
    cost = p["F"] + p["bat"] + sum(p["maint"] * t[1] for t in trips)
    if not p["ev"]:
        cost += sum((p["price"] + p["scc"] * p["phi"]) * t[3] for t in trips)
        hours = sum(t[2] + p["load"] for t in trips)
        return cost + p["wage"] * max(hours, p["Tpay"]) if hours <= p["Tw"] else None
    cost += sum(((p["price"] + p["scc"] * p["phi"]) / p["eta"] + p["wear"]) * t[3] for t in trips)
    extra = (p["price_day"] - p["price"]) / p["eta"]
    best = None
    for order in itertools.permutations(trips):
        if (1 + p["mu"]) * order[0][3] > p["Bu"] + 1e-9:
            continue
        states = {p["Bu"]: p["load"] + order[0][2]}
        for a, b in itertools.pairwise(order):
            new, need = {}, (1 + p["mu"]) * b[3]
            for level, t in states.items():
                left = level - a[3]
                h0 = tool.charge_hours(p, max(left, 0.0))
                levels = [left]
                if p["day"]:
                    low, high = max(left, 0.0), p["Bu"]
                    for _ in range(60):  # level reached when loading ends
                        mid = (low + high) / 2
                        fits = tool.charge_hours(p, mid) - h0 <= p["load"] - p["plug"]
                        low, high = (mid, high) if fits else (low, mid)
                    levels += [need, low] + [p["Bu"] * i / grid for i in range(1, grid + 1)]
                for x in levels:
                    if x < need - 1e-9 or x > p["Bu"] + 1e-9 or x < left - 1e-9:
                        continue
                    charging = p["plug"] + tool.charge_hours(p, x) - h0
                    wait = p["load"] if x <= left + 1e-9 else max(p["load"], charging)
                    y = round(x, 10)
                    new[y] = min(new.get(y, 1e9), t + wait + b[2])
            states = new
        used = sum(t[3] for t in order[:-1])
        for level, t in states.items():
            if t <= p["Tw"] + 1e-9:
                c = p["wage"] * max(t, p["Tpay"]) + extra * max(level - (p["Bu"] - used), 0.0)
                best = c if best is None else min(best, c)
    return None if best is None else cost + best


@pytest.mark.parametrize("s", tool.OPTIONS)
def test_cost_of_a_duty(s):
    """The compiled cost function agrees with plain Python for random duties."""
    p, _ = tool.scale_prices(tool.option_values(s, 9.0 if s == "S5" else 0.0, PAPER))
    P = tool.parameter_vector(p, 99, 8)
    W = np.full(3, 1e12)  # large weights make every violation visible
    rng = np.random.default_rng([3, tool.OPTIONS.index(s)])
    ck, cv = np.zeros(1 << 12, np.uint64), np.zeros((1 << 12) + 40)
    compared = 0
    while compared < (25 if s in ("S3", "S4") else 300):
        k = int(rng.integers(1, 4))
        q, d = rng.uniform(50, p["Q"], k), rng.uniform(5, 75, k)
        T = d / 24 + rng.uniform(0.3, 3.0, k)
        E = p["u0"] * d + p["u1"] * q * d * 0.6 + p["aux"] * T + p["idle"]
        expected = reference_duty(p, list(zip(q, d, T, E, strict=True)))
        found = tool.duty_cost(P, W, k, q, d, T, E, ck, cv, 1e18)
        if expected is None:
            assert found > 1e5
        elif found < 1e5:
            assert found == pytest.approx(expected, abs=0.01)
            compared += 1


# Solution check


def test_check_rejects_wrong_plans():
    """Every kind of wrong plan is rejected."""
    small = dict(ev={"range": 50.0}, battery={"kwh": 12.0, "largest": 24.0, "step": 1.0})
    base, day = problem(invented(12, 7, 12.0, (100, 250), **small))
    p = tool.option_values("S3", 0.0, base)
    r = solve(day, p)
    assert r["check"]["day_kwh"] > 0
    tool.check_solution(day, p, r)

    def rejected(change, option=p):
        """Check that the changed plan is not accepted."""
        wrong = copy.deepcopy(r)
        change(wrong)
        with pytest.raises(tool.CheckError):
            tool.check_solution(day, option, wrong)

    vehicles = range(len(r["vehicles"]))
    charged = next(k for k in vehicles if len(r["vehicles"][k]["trips"]) > 1)
    rejected(lambda w: w["vehicles"][0]["trips"][0].pop())
    rejected(lambda w: w["vehicles"][0]["trips"][0].append(w["vehicles"][-1]["trips"][-1][0]))
    rejected(lambda w: w["vehicles"][0]["trips"].append([]))
    rejected(lambda w: w["vehicles"][0].update(start=-0.5))
    rejected(lambda w: w["vehicles"][0].update(start=9.0))
    rejected(lambda w: w["vehicles"][0].update(charger=w["chargers"]))
    rejected(lambda w: w.update(chargers=0))
    rejected(lambda w: w["vehicles"][charged]["depart"].__setitem__(0, p["Bu"] - 1))
    rejected(lambda w: w["vehicles"][charged]["depart"].__setitem__(1, p["Bu"] + 1))
    rejected(lambda w: w["vehicles"][charged]["depart"].__setitem__(1, 0.0))
    rejected(lambda w: None, dict(p, Q=100.0))
    rejected(lambda w: None, dict(p, Tw=2.0))
    rejected(lambda w: None, dict(p, day=False))
    rejected(lambda w: None, dict(p, TN=0.5))


def test_check_counts_chargers():
    """Two vehicles that need the charger for longer than the night cannot share it."""
    base, day = problem(invented(2, 3, 40.0, load_min=10.0, ac={"kw": 2.0}))
    p = tool.option_values("S2", 0.0, base)
    use = [tool.trip_values(day, p, [i])[3] for i in (1, 2)]
    hours = sum(u / p["p1"] + p["plug"] for u in use)
    vehicles = [dict(start=0.0, trips=[[i]], depart=[p["Bu"]], charger=0) for i in (1, 2)]
    plan = dict(vehicles=vehicles, chargers=1)
    tool.check_solution(day, dict(p, TN=hours + 0.01), plan)
    with pytest.raises(tool.CheckError):
        tool.check_solution(day, dict(p, TN=hours - 0.01), plan)
    vehicles[1]["charger"] = 1
    tool.check_solution(day, dict(p, TN=hours - 0.01), dict(plan, chargers=2))


# Unusual depots


def test_many_short_trips():
    """One vehicle makes more than eight short trips, with and without charging by day."""
    small = dict(ice={"payload": 60.0}, ev={"payload": 60.0, "range": 40.0})
    battery = {"kwh": 6.0, "largest": 12.0, "step": 1.0, "price_kwh": 250.0}
    base, day = problem(invented(20, 5, 1.5, (25, 55), battery=battery, **small))
    trips = {}
    for s in ("S1", "S3", "S4"):
        r = solve(day, tool.option_values(s, 0.0, base), patience=100)
        trips[s] = r["check"]["trips"] / r["check"]["vehicles"]
        assert r["check"]["trips"] >= 12
    assert trips["S1"] >= 10 and trips["S3"] > 8


def test_twenty_similar_vehicles():
    """The night of many similar vehicles is planned and confirmed without a long search."""
    places = invented(24, 6, 1.0, (400, 420), min_paid_h=0.0, stop_min=420.0, ac={"kw": 1.5})
    base, day = problem(places)
    r = solve(day, tool.option_values("S2", 0.0, base), patience=60)
    c = r["check"]
    assert c["vehicles"] >= 20 and c["chargers"] >= c["chargers_least"] >= 1
    hours = np.full(20, 5.1)
    place = np.zeros(20, np.int64)
    assert tool.pack_night(hours, 20, 14.0, place) == 10
    assert np.bincount(place).max() == 2


def test_night_too_short():
    """Vehicles never use more energy than the night can bring back."""
    base, day = problem(invented(15, 8, 12.0, (20, 60), ac={"kw": 1.0}, close_h=20.0))
    p = tool.option_values("S2", 0.0, base)
    assert p["end"] > 0
    r = solve(day, p)
    assert r["feasible"] and max(r["check"]["nights"]) <= p["TN"] + 1e-6
    always_open = tool.option_values("S2", 0.0, dict(base, night_h=0.0))
    assert len(tool.out_of_reach(day, always_open)["battery"]) == 15


def test_currency_has_no_influence():
    """The same plan is found if all prices are given in another currency."""
    base, day = problem(invented(15, 9, 10.0, (50, 150)))
    prices = "wage diesel ice_F ice_maint ev_F ev_maint charger_ac charger_dc demand day_price"
    prices += " night_price bat_day wear_ac wear_dc scc"
    other = dict(base, **{k: 1000 * base[k] for k in prices.split()})
    for s in ("S1", "S3"):
        a, b = (solve(day, tool.option_values(s, 0.0, x)) for x in (base, other))
        assert b["check"]["total"] == pytest.approx(1000 * a["check"]["total"])


# Complete studies


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    """Folder that is shared by studies that may use the same runs."""
    return tmp_path_factory.mktemp("saved_runs")


@pytest.mark.parametrize("n", [1, 2, 3])
def test_few_customers(n, runs):
    """Depots with one to three customers get a complete result without a map."""
    r = study(invented(n, n, level=3 if n == 1 else 1), runs)
    assert r["day"]["S1"]["status"] == "solved" and r["stop_count"] == n
    if n == 1:
        assert r["map"] is None and any("map" in c["detail"].lower() for c in r["checks"])
    json.dumps(r)


def test_far_customers_and_no_dc(runs):
    """Options that cannot reach a customer are named with the number of locations."""
    inputs = invented(10, 4, 18.0, dc=None, ev={"range": 45.0}, battery={"kwh": 12.0})
    r = study(inputs, runs)
    day = r["day"]
    assert day["S1"]["status"] == "solved"
    assert day["S2"]["status"] == day["S3"]["status"] == "not possible"
    assert "of 10 locations are out of range" in day["S2"]["reason"]
    assert day["S4"]["status"] == "no charger entered"
    assert day["S5"]["status"] == "solved" and day["S5"]["battery_kwh"] > 12.0
    assert day["S5"]["vehicles"] <= day["S1"]["vehicles"]
    assert set(r["break_even"]) == {"S5"}


def test_s5_not_reached(runs):
    """The battery search ends with a reason if no size is enough."""
    battery = {"kwh": 8.0, "largest": 9.0, "step": 1.0}
    inputs = invented(8, 5, 12.0, (150, 250), ev={"range": 50.0}, battery=battery)
    inputs["tests"]["options"] = ["S1", "S2", "S5"]
    s5 = study(inputs, runs)["day"]["S5"]
    assert s5["status"] == "not reached" and "largest" in s5["reason"]
    battery = {"kwh": 8.0, "largest": 40.0, "step": 4.0, "kg_per_kwh": 60.0}
    inputs["battery"].update(battery)
    s5 = study(inputs, runs)["day"]["S5"]
    assert s5["status"] == "not reached" and "heavy" in s5["reason"]


def test_same_result_with_two_workers_and_after_a_stop(tmp_path):
    """The number of workers and a stop do not change the result, and saved runs hold no list."""
    small = dict(ev={"range": 60.0}, battery={"kwh": 14.0, "largest": 40.0, "step": 2.0})
    inputs = invented(9, 7, 11.0, (80, 220), **small)
    one = study(inputs, tmp_path / "one")
    two = study(inputs, tmp_path / "two", workers=2)
    assert costs(one) == costs(two)
    assert one["tables"]["battery_search"] == two["tables"]["battery_search"]

    def stop(share, left, text):
        """Act like Control and C after some finished runs."""
        if len(list((tmp_path / "three").glob("*.json"))) >= 5:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        study(inputs, tmp_path / "three", show=stop)
    before = {f.name: f.stat().st_mtime_ns for f in (tmp_path / "three").glob("*.json")}
    assert len(before) >= 5
    three = study(inputs, tmp_path / "three")
    assert costs(one) == costs(three)
    after = {f.name: f.stat().st_mtime_ns for f in (tmp_path / "three").glob("*.json")}
    assert all(after[name] == t for name, t in before.items()) and len(after) > len(before)

    day = one["day"]
    for s, option in day.items():
        assert option["bound"] <= option["total"] * (1 + 1e-6), s
        assert sum(option["parts"].values()) == pytest.approx(option["operating"])
        stops = sorted(x for v in option["plan"] for t in v["trips"] for x in t["stops"])
        assert stops == inputs["places"][1:]
    assert all(c["result"] == "passed" for c in one["checks"])
    text = " ".join(f.read_text(encoding="utf-8") for f in (tmp_path / "one").glob("*.json"))
    for i, j in ((0, 1), (2, 5), (7, 3)):
        assert f"{inputs['km'][i][j]:.6f}"[:-1] not in text


def test_folder_is_locked(tmp_path):
    """Two programs cannot use the same folder at once."""
    inputs = invented(2)
    base, day = problem(inputs)
    first = tool.Study(inputs, base, day, 1, tmp_path, 1, lambda t: None)
    with pytest.raises(tool.ToolError):
        tool.Study(inputs, base, day, 1, tmp_path, 1, lambda t: None)
    first.close()
    tool.Study(inputs, base, day, 1, tmp_path, 1, lambda t: None).close()


def test_no_single_distance_from_google_maps_can_be_found(tmp_path):
    """Neither saved runs nor lists of trips exist, because distances follow from both."""
    inputs = invented(6, 3)
    inputs["source"] = "Google Maps"
    results = study(inputs, tmp_path)
    assert not list(tmp_path.glob("*.json"))
    assert not {"trips", "charging"} & set(results["tables"])
    assert results["day"]["S1"]["status"] == "solved"


def test_travel_time_of_google_maps_is_not_in_a_message():
    inputs = invented(3)
    for row in inputs["min"]:
        row[2] = 700.0
    for source, shown in (("own", True), ("Google Maps", False)):
        inputs["source"] = source
        problems = tool.build_day(inputs, tool.model_values(inputs))[2]
        assert len(problems) == 1
        assert ("takes too long" not in problems[0]["problem"]) == shown


def test_wrong_saved_run_is_not_used(tmp_path):
    """A saved run is checked again, and calculated again if its cost is not right."""
    inputs = invented(4, 5)
    first = study(inputs, tmp_path)
    changed = 0
    for f in tmp_path.glob("*.json"):
        x = tool.json.loads(f.read_text())
        if x["result"].get("feasible"):
            x["result"]["check"]["total"] *= 0.5
            f.write_text(tool.json.dumps(x))
            changed += 1
    assert changed > 3
    assert costs(study(inputs, tmp_path)) == costs(first)


def test_failed_bound_is_reported(tmp_path):
    inputs = invented(3)
    base, day = problem(inputs)
    st = tool.Study(inputs, base, day, 1, tmp_path, 1, lambda t: None)
    try:
        st.runner.failed["day__S1__bound"] = "not finished in time"
        found = {c["check"]: c["result"] for c in tool.quality_checks(st)}
        assert found["All lower bounds finished"] == "warning"
        st.runner.failed["day__S2__bound"] = "RuntimeError: the lower bound contradicts a solution"
        found = {c["check"]: c["result"] for c in tool.quality_checks(st)}
        assert found["Lower bounds calculated without an error"] == "failed"
    finally:
        st.close()


def test_stopped_worker_is_counted_once(tmp_path):
    runner = tool.Runner(tmp_path, {}, 40, lambda t: None)
    runner.pool = object()

    class Broken:
        def result(self):
            raise tool.cf.process.BrokenProcessPool("stopped")

    for k in range(40):
        runner.finish(dict(name=str(k), kind="solve", crash=0, tries=0), 0.0, Broken())
    assert runner.crashes == 1 and len(runner.queue) == 40
