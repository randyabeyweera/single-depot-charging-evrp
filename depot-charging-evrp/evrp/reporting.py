"""Quality checks, tables and data files."""

import collections
import csv
import json
import math

import numpy as np

from .parameters import (
    BASE,
    REF_DISTANCE,
    SCEN,
    SCEN_NAME,
    VERSION,
)
from .problems import base_day, make_problem, mean_depot_distance
from .scenarios import scenario
from .solution_check import trip_values

PAIRS = [
    ("S2", "S1"),
    ("S3", "S1"),
    ("S4", "S1"),
    ("S5", "S1"),
    ("S5", "S2"),
    ("S5", "S3"),
    ("S3", "S2"),
    ("S4", "S2"),
    ("S4", "S5"),
]
COMP = [
    ("vehicle", "Vehicles"),
    ("labour", "Driver wages"),
    ("energy", "Energy"),
    ("maintenance", "Maintenance"),
    ("battery", "Battery wear"),
    ("charger", "Chargers"),
]


def breakeven(a, b):
    """Grid emission factor at which solutions a and b have equal emissions, Equation (15)."""
    return a["check"]["co2"] / b["check"]["source"]


def num(x, d=0):
    """Format a number for a table."""
    if x is None or (isinstance(x, float) and not math.isfinite(x)):
        return "-"
    t = f"{x:,.{d}f}"
    return t.replace("-", "\u2212") if float(t.replace(",", "") or 0) != 0 else t.replace("-", "")


class Reporting:
    """Checks the results and writes the data files."""

    def __init__(self, study, out, test, log):
        self.s, self.out, self.test, self.log = study, out, test or bool(study.plan["speed"]), log
        self.best = study.best
        self.checks, self.tables = [], []

    def record(self, g, name, ok, detail, hard=True):
        """Record the result of one quality check."""
        self.checks.append(
            dict(
                group=g,
                check=name,
                result="PASS" if ok else ("FAIL" if hard else "WARNING"),
                detail=detail,
            )
        )

    def run_checks(self):
        """Run all quality checks. Returns True when every required check passes."""
        s, e, b = self.s, self.s.e, base_day()
        x = b["q"][1:]
        qs = np.percentile(x, [25, 50, 75])
        self.record(
            1,
            "Delivery data match Table 4",
            len(x) == 171
            and abs(x.sum() - 2417.12) < 0.01
            and np.allclose(np.round(qs, 2), [8.33, 12.09, 16.90], atol=0.011)
            and round(x.max(), 2) == 120.02,
            f"{len(x)} points, {x.sum():.2f} kg, quartiles {qs[0]:.2f}, {qs[1]:.2f}, {qs[2]:.2f} "
            f"kg, {int(b['orders'][1:].sum())} orders in the file",
        )
        off = ~np.eye(len(b["D"]), dtype=bool)
        self.record(
            1,
            "No missing or zero distance or time",
            bool((b["D"][off] > 0).all() and (b["T"][off] > 0).all()),
            "all pairs positive",
        )
        crf = lambda i, n: i * (1 + i) ** n / ((1 + i) ** n - 1)
        der = {
            "vehicle ICEV": (2.74e6 * crf(0.08, 15) / 365, BASE["ice_F"], 0.6),
            "vehicle EV": ((1.96e6 - 61700 * 12.4) * crf(0.08, 13) / 365, BASE["ev_F"], 0.6),
            "battery day": (61700 * 12.4 * crf(0.08, 10) / 365, BASE["bat_day"], 0.6),
            "battery kWh": (61700 / 2000, BASE["wear_ac"], 0.06),
            "charger AC": (9e4 * crf(0.08, 10) / 365, BASE["charger_ac"], 0.6),
            "charger DC": (2.9e6 * crf(0.08, 10) / 365, BASE["charger_dc"], 0.6),
            "wage": (65000 / 195, BASE["wage"], 0.6),
            "night tariff": ((1.5 * 26.6 + 7 * 15.4 + 3.5 * 21.8) / 12, BASE["night_price"], 0.06),
            "demand charge": (1100 * 12 / 365, BASE["demand"], 0.06),
            "diesel factor": (43 * 0.84 * 0.0741 + 18.9 * 43 * 0.84 / 1000, BASE["phi_F"], 0.006),
            "carbon": (0.185 * 202.54, BASE["scc"], 0.06),
            "planning range": (BASE["usable"] * 12.4 / 1.1 / 0.113, 90, 0.6),
        }
        bad = [k for k, (u, v, t) in der.items() if abs(u - v) > t]
        self.record(
            1,
            "Derived values match Table 5",
            not bad,
            f"{len(der)} values recomputed" + (f", mismatch: {bad}" if bad else ""),
        )
        worst, reach = 0.0, 0
        for pr in s.problems:
            P = make_problem(pr)
            if pr.startswith("v"):
                worst = max(worst, abs(mean_depot_distance(P["D"]) - int(pr.split("_d")[1])))
            p = scenario("S2", 0, P["case"])
            reach += sum(
                1
                for i in range(1, len(P["q"]))
                if (1 + p["mu"]) * trip_values(P, p, [i])[3] > p["Bu"]
            )
        self.record(
            2,
            "Mean depot distance equals its level",
            worst < 1e-3,
            f"largest difference {worst * 1000:.4f} m over "
            f"{sum(p.startswith('v') for p in s.problems)} problems",
        )
        self.record(
            2, "Every point reachable on one charge", reach == 0, f"{reach} points out of reach"
        )
        g3 = [e.results.get(f"compare_cost_functions__{x_}") for x_ in SCEN]
        ok = all(g3) and all(z["worst"] < 0.01 and z["duties"] > 0 for z in g3)
        self.record(
            3,
            "Search engine and plain Python agree",
            ok,
            ", ".join(
                f"{z['scenario']}: {z['duties']} duties, {z['charged']} with daytime charging, "
                f"largest difference LKR {z['worst']:.6f}"
                for z in g3
                if z
            ),
        )
        if all(g3):
            self.record(
                3,
                "Charging grid fine enough",
                max(z["fine_grid_loss"] for z in g3) < 5,
                f"largest loss against a grid 25 times finer: LKR "
                f"{max(z['fine_grid_loss'] for z in g3):.2f} per duty",
            )
        ex = [e.results[k] for k in sorted(e.results) if k.startswith("exact__")]
        self.exact = ex
        has = [z for z in ex if z["optimum"] is not None]
        hit = sum(abs(z["found"] - z["optimum"]) < 0.05 for z in has)
        self.record(
            4,
            "Optima of the small instances found",
            hit == len(has),
            f"{hit} of {len(has)}, {sum(z.get('day_kwh', 0) > 0 for z in has)} with daytime "
            f"charging, {sum(z.get('vehicles', 0) > 1 for z in has)} with two or more vehicles",
            hard=False,
        )
        self.record(
            4,
            "No solution below a proven optimum",
            all(z["found"] > z["optimum"] - 0.05 for z in has if z["status"] == "exact"),
            "small instances",
        )
        for q, d in REF_DISTANCE.items():
            v = [z["distance"] for k, z in e.results.items() if k.startswith(f"bench__day{q}")]
            if v:
                self.record(
                    4,
                    f"Distance only, {q} kg, within 1% of HGS-CVRP",
                    min(v) <= d * 1.01,
                    f"{min(v):.1f} km against {d} km",
                    hard=False,
                )
        n = sum(1 for k, r in e.results.items() if isinstance(r, dict) and "check" in r)
        ag = [
            r["agreement"] for r in e.results.values() if isinstance(r, dict) and "agreement" in r
        ]
        self.record(
            5,
            "Every solution passed the independent check",
            not any("CheckError" in t for t in e.failed.values()),
            f"{n} solutions recomputed from their stop lists",
        )
        self.record(
            5,
            "Recomputed cost never above the search cost",
            max(ag, default=0) < 0.01,
            f"largest difference LKR {max(ag, default=0):.6f}",
        )
        k5 = [
            pr
            for pr in s.problems
            if self.best[pr]["S5"]
            and self.best[pr]["S1"]
            and self.best[pr]["S5"]["check"]["vehicles"] > self.best[pr]["S1"]["check"]["vehicles"]
        ]
        nr = [pr for pr in s.problems if s.s5[pr]["extra"] is None]
        self.record(
            6,
            "S5 needs no more vehicles than S1",
            not k5,
            f"{len(s.problems) - len(nr)} battery sizes found, {len(nr)} not reached"
            + (f": {', '.join(nr)}" if nr else ""),
        )
        bd = [(pr, sc) for pr in s.bound_problems() for sc in SCEN if s.bound(pr, sc) is not None]
        badb = [
            z
            for z in bd
            if s.bound(*z) > self.best[z[0]][z[1]]["check"]["total"] + 0.01 or s.bound(*z) <= 0
        ]
        self.record(7, "No bound above the best cost", not badb, f"{len(bd)} bounds")
        self.record(
            7,
            "No bound above an exact optimum",
            all(z["bound"] <= z["optimum"] + 0.05 for z in has if z.get("bound")),
            f"{len(has)} small instances",
        )
        tr = [(sc, e.results.get(f"day__{sc}__trips")) for sc in SCEN]
        self.record(
            7,
            "Trips found not below the proven minimum",
            all(
                self.best["day"][sc] is None
                or t is None
                or t["trips"] <= self.best["day"][sc]["check"]["trips"]
                for sc, t in tr
            ),
            "selected day",
        )
        miss = [
            f"{pr} {sc}"
            for pr in s.problems
            for sc in ("S1", "S2", "S3", "S4")
            if self.best[pr][sc] is None
        ]
        self.record(
            8,
            "Every scenario solved for every problem",
            not miss,
            "complete" if not miss else ", ".join(miss[:10]),
        )
        self.record(
            8,
            "No failed jobs",
            not e.failed,
            f"{len(e.results)} jobs finished, {len(e.failed)} failed"
            + (": " + ", ".join(list(e.failed)[:5]) if e.failed else ""),
        )
        inc = [
            (r["check"]["total"], sum(r["check"]["components"].values()) + r["check"]["carbon"])
            for v in self.best.values()
            for r in v.values()
            if r
        ]
        self.record(
            8,
            "Cost components add to the total",
            all(abs(u - v) < 0.01 for u, v in inc),
            f"{len(inc)} best solutions",
        )
        o = [
            pr
            for pr in s.problems
            if self.best[pr]["S3"]
            and self.best[pr]["S2"]
            and self.best[pr]["S3"]["check"]["total"] > self.best[pr]["S2"]["check"]["total"] + 0.01
        ]
        self.record(8, "S3 never costs more than S2", not o, "by construction")
        return not any(g["result"] == "FAIL" for g in self.checks)

    def lowest_cost_option(self, n, d):
        """Scenario with the lowest median cost and the number of groups in which it is best."""
        prs = [f"v{n}_g{g}_d{d}" for g in range(1, self.s.plan["groups"] + 1)]
        med, wins = {}, collections.Counter()
        for sc in SCEN:  # a scenario without a solution has infinite cost
            v = float(
                np.median(
                    [self.best[p][sc]["check"]["total"] if self.best[p][sc] else 1e15 for p in prs]
                )
            )
            if v < 1e14:
                med[sc] = v
        order = ["S1", "S2", "S3", "S5", "S4"]
        for p in prs:
            c = {sc: self.best[p][sc]["check"]["total"] for sc in SCEN if self.best[p][sc]}
            lo = min(c.values())
            wins[next(sc for sc in order if sc in c and c[sc] <= lo + 0.01)] += 1
        if not med:
            return None, 0, None, prs
        lo = min(med.values())
        win = next(sc for sc in order if sc in med and med[sc] <= lo + 0.01)
        diff = [
            100 * (self.best[p][win]["check"]["total"] / self.best[p]["S1"]["check"]["total"] - 1)
            for p in prs
            if self.best[p][win]
        ]
        return win, wins[win], float(np.median(diff)), prs

    def write_data(self):
        """Write the results as CSV files.

        The columns are described in results/README.md.
        """
        dd = self.out / "data"
        dd.mkdir(exist_ok=True)

        def dump(name, header, rows):
            """Write one CSV file."""
            with open(dd / name, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(header)
                w.writerows(rows)

        self.write_best(dump)
        self.write_solution_quality(dump)
        runs, trips, charging, conv = [], [], [], []
        for jid, r in sorted(self.s.e.results.items()):
            if "check" not in r:
                if "feasible" in r:
                    runs.append(
                        [jid, r["problem"], r["scenario"], r["extra"], r["seed"], "no"]
                        + [""] * 21
                        + [r["iterations"], r["seconds"], VERSION]
                    )
                continue
            z = r["check"]
            runs.append(
                [
                    jid,
                    r["problem"],
                    r["scenario"],
                    r["extra"],
                    r["seed"],
                    "yes",
                    z["total"],
                    z["operating"],
                    z["carbon"],
                ]
                + [z["components"][k] for k, _ in COMP]
                + [
                    z["co2"],
                    z["use"],
                    z["day_kwh"],
                    z["night_kwh"],
                    z["vehicles"],
                    z["chargers"],
                    z["trips"],
                    z["distance"],
                    z["driving"],
                    z["depot"],
                    z["paid"],
                    z["longest"],
                    r["iterations"],
                    r["seconds"],
                    VERSION,
                ]
            )
            ids = self.s.prob(r["problem"])["ids"]  # numbers as in delivery_points.csv
            for t in z["trips_list"]:
                trips.append(
                    [
                        jid,
                        t["vehicle"],
                        t["trip"],
                        t["start"],
                        t["end"],
                        t["load"],
                        t["distance"],
                        t["hours"],
                        t["use"],
                        t["b_depart"],
                        t["b_return"],
                        " ".join(str(ids[i - 1]) for i in t["stops"]),
                    ]
                )
            for k, a, b, g, l0, l1 in z["events"]:
                charging.append([jid, k + 1, "day", a, b, g, l0, l1, ""])
            for k, h in enumerate(z["nights"]):
                charging.append([jid, k + 1, "night", "", "", "", "", "", h])
            for a, b, x in r["trace"]:
                conv.append([jid, a, b, x])
        dump(
            "solver_runs.csv",
            [
                "run",
                "problem",
                "scenario",
                "battery_extension_kwh",
                "seed",
                "feasible",
                "total_cost_lkr",
                "operational_cost_lkr",
                "carbon_cost_lkr",
            ]
            + [f"{k}_cost_lkr" for k, _ in COMP]
            + [
                "emissions_kg_co2e",
                "fuel_l_or_energy_kwh",
                "daytime_charging_kwh",
                "overnight_charging_kwh",
                "vehicles",
                "chargers",
                "trips",
                "distance_km",
                "driving_h",
                "depot_h",
                "paid_driver_h",
                "longest_duty_h",
                "iterations",
                "run_time_s",
                "version",
            ],
            runs,
        )
        dump(
            "trips.csv",
            [
                "run",
                "vehicle",
                "trip",
                "start_h",
                "end_h",
                "load_kg",
                "distance_km",
                "driving_and_service_h",
                "fuel_l_or_energy_kwh",
                "battery_at_departure_kwh",
                "battery_at_return_kwh",
                "stop_sequence",
            ],
            trips,
        )
        dump(
            "charging_events.csv",
            [
                "run",
                "vehicle",
                "period",
                "start_h",
                "end_h",
                "energy_kwh",
                "battery_before_kwh",
                "battery_after_kwh",
                "overnight_charging_h",
            ],
            charging,
        )
        dump("convergence.csv", ["run", "run_time_s", "iterations", "best_cost_lkr"], conv)
        dump(
            "lower_bounds.csv",
            [
                "problem",
                "scenario",
                "lower_bound_lkr",
                "capacity_cuts",
                "arcs",
                "bound_by_fleet_size",
            ],
            [
                [
                    k.split("__")[0],
                    k.split("__")[1],
                    r["bound"],
                    r["cuts"],
                    r["arcs"],
                    json.dumps(r["per_k"]),
                ]
                for k, r in sorted(self.s.e.results.items())
                if k.endswith("__bound")
            ],
        )
        pr = [make_problem(p) for p in self.s.problems]
        dump(
            "problem_instances.csv",
            [
                "problem",
                "delivery_points",
                "distance_factor",
                "mean_depot_distance_km",
                "payload_kg",
                "point_ids",
            ],
            [
                [
                    p["name"],
                    len(p["ids"]),
                    p["factor"],
                    mean_depot_distance(p["D"]),
                    p["q"].sum(),
                    " ".join(map(str, p["ids"])),
                ]
                for p in pr
            ],
        )
        dump(
            "battery_search.csv",
            [
                "problem",
                "battery_extension_kwh",
                "battery_kwh",
                "allowed_vehicles",
                "status",
                "best_cost_lkr",
            ],
            [
                [
                    x["problem"],
                    x["extra"],
                    x["battery"],
                    x["target"],
                    x["status"],
                    x.get("cost", ""),
                ]
                for x in sorted(self.s.search_log, key=lambda z: (z["problem"], z["extra"]))
            ],
        )
        dump(
            "benchmark_results.csv",
            ["run", "instance", "best_known_distance", "distance", "routes", "iterations"],
            [
                [k, r["instance"], r["best_known"], r["distance"], r["routes"], r["iterations"]]
                for k, r in sorted(self.s.e.results.items())
                if k.startswith("bench__")
            ],
        )

    def write_solution_quality(self, dump):
        """Write the intervals of Equation (14) and the small instances with their optima."""
        rows, day = [], self.best["day"]
        for a, b in PAIRS:
            if not day[a] or not day[b]:
                continue
            za, zb = day[a]["check"]["total"], day[b]["check"]["total"]
            la, lb = self.s.bound("day", a), self.s.bound("day", b)
            if la is None or lb is None:
                continue
            low, high = la - zb, za - lb
            if (a, b) == ("S3", "S2"):
                high = min(high, 0.0)  # every S2 solution is valid in S3
            result = "established" if low > 0 or high < 0 else "unresolved"
            rows.append([a, b, za - zb, 100 * (za / zb - 1), low, high, result])
        dump(
            "cost_difference_intervals.csv",
            [
                "scenario",
                "compared_with",
                "difference_lkr",
                "difference_percent",
                "interval_low_lkr",
                "interval_high_lkr",
                "result",
            ],
            rows,
        )
        dump(
            "small_instances.csv",
            [
                "instance",
                "scenario",
                "optimum_lkr",
                "best_cost_lkr",
                "lower_bound_lkr",
                "vehicles",
                "trips",
                "daytime_charging_kwh",
            ],
            [
                [z["problem"], z["scenario"], z["optimum"], z["found"], z["bound"]]
                + [z["vehicles"], z["trips"], z["day_kwh"]]
                for z in self.exact
                if z["optimum"] is not None
            ],
        )

    def write_best(self, dump):
        """Write the best solution of every problem and the schedule of the selected day."""
        s, rows, steps = self.s, [], []
        for pr in s.problems:
            p = make_problem(pr)
            volume = pr.startswith("v")
            for sc in SCEN:
                r = self.best[pr][sc]
                if not r:
                    continue
                z, lb = r["check"], s.bound(pr, sc)
                runs = [x["check"]["total"] for x in s.runs(pr, sc)]
                electric = sc != "S1"
                rows.append(
                    [
                        pr,
                        len(p["ids"]),
                        int(pr.split("_d")[1]) if volume else "",
                        int(pr.split("_g")[1].split("_")[0]) if volume else "",
                        sc,
                        r["extra"] if electric else "",
                        BASE["battery"] + r["extra"] if electric else "",
                        z["total"],
                        z["operating"],
                        z["carbon"],
                    ]
                    + [z["components"][k] for k, _ in COMP]
                    + [
                        z["co2"],
                        z["use"],
                        breakeven(self.best[pr]["S1"], r) if electric else "",
                        z["day_kwh"],
                        z["night_kwh"],
                        z["vehicles"],
                        z["chargers"],
                        z["trips"],
                        z["distance"],
                        z["paid"],
                        z["longest"],
                        "yes" if s.same_as_s2(pr, sc) else "no",
                        float(np.mean(runs)) if runs else "",
                        lb if lb else "",
                        100 * (z["total"] - lb) / z["total"] if lb else "",
                    ]
                )
                if pr != "day":
                    continue
                for t in z["trips_list"]:
                    steps.append(
                        [sc, t["vehicle"], "trip", t["start"], t["end"], t["distance"]]
                        + [
                            "" if not electric else t["b_depart"],
                            "" if not electric else t["b_return"],
                        ]
                        + [""]
                    )
                for k, a, b, g, _, _ in z["events"]:
                    steps.append([sc, k + 1, "charging", a, b, "", "", "", g])
        dump(
            "best_solutions.csv",
            [
                "problem",
                "delivery_points",
                "distance_level_km",
                "group",
                "scenario",
                "battery_extension_kwh",
                "battery_kwh",
                "total_cost_lkr",
                "operational_cost_lkr",
                "carbon_cost_lkr",
            ]
            + [f"{k}_cost_lkr" for k, _ in COMP]
            + [
                "emissions_kg_co2e",
                "fuel_l_or_energy_kwh",
                "break_even_grid_factor",
                "daytime_charging_kwh",
                "overnight_charging_kwh",
                "vehicles",
                "chargers",
                "trips",
                "distance_km",
                "paid_driver_h",
                "longest_duty_h",
                "same_solution_as_s2",
                "average_total_cost_lkr",
                "lower_bound_lkr",
                "gap_percent",
            ],
            rows,
        )
        dump(
            "selected_day_schedule.csv",
            [
                "scenario",
                "vehicle",
                "activity",
                "start_h",
                "end_h",
                "distance_km",
                "battery_at_departure_kwh",
                "battery_at_return_kwh",
                "energy_kwh",
            ],
            steps,
        )

    def write_check_log(self):
        """Write the results of the quality checks."""
        with open(self.out / "quality_checks.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["group", "check", "result", "detail"])
            for g in self.checks:
                w.writerow([g["group"], g["check"], g["result"], g["detail"]])

    def write_summary(self, ok):
        """Write the summary of the main results."""
        L = []
        if self.test:
            L += [
                "TEST RUN: numbers come from very short runs. They are for testing the program.",
                "",
            ]
        L += [
            f"Quality checks: "
            f"{'all required checks passed' if ok else 'AT LEAST ONE REQUIRED CHECK FAILED, see quality_checks.csv'}",
            "",
        ]
        d = self.best["day"]
        L.append("Selected day")
        for sc in SCEN:
            if d[sc]:
                z = d[sc]["check"]
                L.append(
                    f"  {SCEN_NAME[sc]:22s} LKR {z['total']:>9,.0f}   "
                    f"{100 * (z['total'] / d['S1']['check']['total'] - 1):+6.1f}% against S1   "
                    f"{z['vehicles']} vehicles, {z['chargers']} charger(s), {z['trips']} trips, "
                    f"{z['distance']:.1f} km"
                    + (
                        ""
                        if sc == "S1"
                        else f", battery {BASE['battery'] + d[sc]['extra']:.1f} kWh, emissions {100 * (z['co2'] / d['S1']['check']['co2'] - 1):+.0f}%, break-even {breakeven(d['S1'], d[sc]):.2f}"
                    )
                    + (" (same solution as S2)" if self.s.same_as_s2("day", sc) else "")
                )
            else:
                L.append(f"  {SCEN_NAME[sc]:22s} not reached")
        L += [
            f"  Longest conventional duty: {d['S1']['check']['longest']:.2f} h, "
            f"{60 * d['S1']['check']['slack']:.0f} minutes below the 12-hour limit",
            "",
            "Lowest-cost option by points and distance",
        ]
        for n in self.s.plan["sizes"]:
            for lv in self.s.plan["levels"]:
                w_, a, df, prs = self.lowest_cost_option(n, lv)
                L.append(
                    f"  {n:>3} points, {lv:>2} km: {w_}, {a} of {len(prs)} groups agree, "
                    f"{df:+.1f}% against S1"
                )
        (self.out / "Key_results.txt").write_text("\n".join(L) + "\n", encoding="utf-8")
        return L
