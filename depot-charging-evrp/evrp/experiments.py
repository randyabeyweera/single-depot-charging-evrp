"""Computational experiments of Section 4.

The selected day is solved first, followed by the volume and distance problems, the sensitivity
cases and the lower bounds.
"""

from .parameters import BASE, SCEN
from .problems import make_problem
from .runner import plain
from .scenarios import scenario
from .solution_check import CheckError, check_solution, trip_values


class Experiments:
    """Plans the runs, matches the battery size of S5 and collects the best solutions."""

    def __init__(self, eng, plan):
        self.e, self.plan = eng, plan
        self.problems = (
            ["day"]
            + [
                f"v{n}_g{g}_d{d}"
                for d in plan["levels"]
                for n in plan["sizes"]
                for g in range(1, plan["groups"] + 1)
            ]
            + plan["cases"]
        )
        self.s5 = {}
        self.search_log = []
        self.moved, self.probs, self.k1, self.fixed_k = {}, {}, {}, {}
        eng.future_work = self.expected

    def size(self, pr):
        """Number of delivery points of a problem."""
        return int(pr[1:].split("_")[0]) if pr.startswith("v") else 171

    def seconds(self, pr):
        """Run time of one search in seconds."""
        n = self.size(pr)
        if self.plan["speed"]:
            return self.plan["speed"]
        return round(max(n * (self.plan["day_sec"] if pr == "day" else self.plan["sec"]), 2.0), 2)

    def seeds(self, pr):
        """Number of independent runs per problem and scenario."""
        return self.plan["day_seeds"] if pr == "day" else self.plan["seeds"]

    def trial(self, pr):
        """Number of runs used to test a battery size."""
        return min(3, self.seeds(pr))

    def expected(self):
        """Estimated time of the S5 runs and lower bounds that are not queued yet."""
        x = 0.0
        for pr in self.problems:
            st = self.s5.get(pr)
            if st is None:
                x += 2.0 * self.trial(pr) * self.seconds(pr) + (
                    self.seeds(pr) - self.trial(pr)
                ) * self.seconds(pr)
            elif not st["final"]:
                x += (0.5 * self.trial(pr) + (self.seeds(pr) - self.trial(pr))) * self.seconds(pr)
        if not getattr(self, "bounds_sent", False):
            x += sum(self.bound_est(pr) * 5 for pr in self.bound_problems())
        return x

    def bound_problems(self):
        """Problems for which lower bounds are computed."""
        return ["day"] + [
            f"v{n}_g{g}_d{d}"
            for d in self.plan["levels"]
            for n in self.plan["sizes"]
            for g in range(1, self.plan["bound_groups"] + 1)
        ]

    def bound_est(self, pr):
        """Estimated time of one lower bound in seconds."""
        return 60.0 * (self.size(pr) / 171.0) ** 2 + 2

    def jid(self, pr, s, seed, extra=0):
        """Name of a run."""
        return (
            f"{pr}__{s}"
            + (f"_plus{extra}_max{self.k1.get(pr, 0)}" if s == "S5" else "")
            + f"__seed{seed}"
        )

    def start(self):
        """Queue all runs that do not depend on other results."""
        e, pl = self.e, self.plan
        for pr in self.problems:
            e.submit(f"{pr}__energy", "energy", 5, problem=pr)
            for s in ("S1", "S2", "S3", "S4"):
                for sd in range(1, self.seeds(pr) + 1):
                    e.submit(
                        self.jid(pr, s, sd),
                        "solve",
                        self.seconds(pr),
                        problem=pr,
                        scenario=s,
                        extra=0,
                        kmax=99,
                        seed=sd,
                        seconds=self.seconds(pr),
                    )
        for x in range(pl["curve"]):  # battery size curve of the selected day (Figure S2)
            for sd in range(1, self.trial("day") + 1):
                sec = pl["speed"] or round(max(171 * pl["sec"], 2.0), 2)
                e.submit(
                    f"curve_plus{x}__seed{sd}",
                    "solve",
                    sec,
                    problem="day",
                    scenario="S5",
                    extra=x,
                    kmax=99,
                    seed=sd,
                    seconds=sec,
                )

    def done(self, ids):
        """Check whether all listed runs have ended."""
        return all(i in self.e.results or i in self.e.failed for i in ids)

    def got(self, ids):
        """Return the feasible results of the listed runs."""
        r = [self.e.results[i] for i in ids if i in self.e.results]
        return [x for x in r if x.get("feasible")]

    def transfer(self, src, pr, s, extra=0, kmax=99):
        """Cost a solution of the same 171 delivery points under the values of case pr.

        Returns None when the solution breaks a limit of that case.
        """
        key = (
            src["problem"],
            src["scenario"],
            src["extra"],
            src["seed"],
            src.get("search_cost"),
            pr,
            s,
            extra,
        )
        if key not in self.moved:
            prob = self.prob(pr)
            p = scenario(s, extra, prob["case"])
            c = dict(src, problem=pr, scenario=s, extra=extra, shared=True, vehicles=[])
            for v in src["vehicles"]:
                dep = []
                if p["ev"]:
                    level = p["Bu"]
                    for r, stops in enumerate(v["trips"]):
                        level = (
                            max(level, v["depart"][r])
                            if (p["day"] and r and src["check"]["day_kwh"] > 1e-9)
                            else level
                        )
                        dep.append(min(level, p["Bu"]))
                        level = dep[-1] - trip_values(prob, p, stops)[3]
                c["vehicles"].append(dict(v, depart=dep))
            try:
                c["check"] = plain(check_solution(prob, p, c))
            except CheckError:
                c = None
            self.moved[key] = c
        c = self.moved[key]
        return c if c and c["check"]["vehicles"] <= kmax else None

    def prob(self, pr):
        """Return a problem and keep it in memory."""
        if pr not in self.probs:
            self.probs[pr] = make_problem(pr)
        return self.probs[pr]

    def curve_ids(self, x):
        """Names of the runs with a battery extension of x kWh on the selected day."""
        return (
            [f"curve_plus{x}__seed{sd}" for sd in range(1, self.trial("day") + 1)]
            if x < self.plan["curve"]
            else []
        )

    def cheapest_s1(self, pr):
        """Best conventional solution, including valid solutions of the selected day."""
        c = self.got([self.jid(pr, "S1", sd) for sd in range(1, self.seeds(pr) + 1)])
        if pr in self.plan["cases"]:
            c += [
                z
                for z in (
                    self.transfer(r, pr, "S1")
                    for r in self.got(
                        [self.jid("day", "S1", sd) for sd in range(1, self.seeds("day") + 1)]
                    )
                )
                if z
            ]
        return min(c, key=lambda z: z["check"]["total"]) if c else None

    def known_s5(self, pr, x, K1):
        """Return known solutions with a battery extension of x kWh that are valid for this problem."""
        c = []
        if pr == "day":
            c = self.got(self.curve_ids(x))
        elif pr in self.plan["cases"]:
            c = self.got(
                [self.jid("day", "S5", sd, x) for sd in range(1, self.seeds("day") + 1)]
                + self.curve_ids(x)
            )
        return [z for z in (self.transfer(r, pr, "S5", x, K1) for r in c) if z]

    def best_run(self, pr, s, extra=0):
        """Best feasible run of a problem and scenario."""
        n = self.seeds(pr)
        r = self.got([self.jid(pr, s, sd, extra) for sd in range(1, n + 1)])
        return min(r, key=lambda z: z["check"]["total"]) if r else None

    def advance(self):
        """Continue the battery search of S5 as soon as S1 and S2 are solved."""
        e = self.e
        for pr in self.problems:
            ns = range(1, self.seeds(pr) + 1)
            st = self.s5.get(pr)
            if st is None:
                need = [self.jid(pr, s, sd) for s in ("S1", "S2") for sd in ns] + [f"{pr}__energy"]
                if not self.done(need) or (
                    pr in self.plan["cases"] and not (self.s5.get("day") or {}).get("final")
                ):
                    continue
                a, b, en = (
                    self.cheapest_s1(pr),
                    self.best_run(pr, "S2"),
                    e.results.get(f"{pr}__energy"),
                )
                if a is None or en is None:
                    self.s5[pr] = dict(final=True, extra=None, reason="no conventional plan")
                    continue
                K1 = self.k1[pr] = self.fixed_k.get(pr, a["check"]["vehicles"])
                p0 = scenario("S5", 0, make_problem(pr)["case"])
                x = 0
                while x <= BASE["max_extra"]:
                    if (
                        K1 * (BASE["usable"] * (BASE["battery"] + x) - p0["mu"] * en["emin"])
                        >= en["energy"] - 1e-6
                    ):
                        break
                    self.search_log.append(
                        dict(
                            problem=pr,
                            extra=x,
                            battery=BASE["battery"] + x,
                            target=K1,
                            status="proven impossible",
                        )
                    )
                    x += 1
                plan_use = b["check"]["use"] if b else en["energy"] * 1.15
                st = self.s5[pr] = dict(final=False, extra=x, K1=K1, use=plan_use, extended=False)
                self.launch(pr, x, K1, 1, self.trial(pr))
            while not st["final"]:
                x, K1 = st["extra"], st["K1"]
                if x > BASE["max_extra"]:
                    st.update(final=True, extra=None, reason="not reached")
                    break
                ids = [self.jid(pr, "S5", sd, x) for sd in range(1, self.trial(pr) + 1)]
                if not st["extended"]:
                    if not self.done(
                        ids + (self.curve_ids(x) if pr in ["day"] + self.plan["cases"] else [])
                    ):
                        break
                    ok = self.got(ids) + self.known_s5(pr, x, K1)
                    if not ok:
                        self.search_log.append(
                            dict(
                                problem=pr,
                                extra=x,
                                battery=BASE["battery"] + x,
                                target=K1,
                                status="not found",
                            )
                        )
                        # a battery 30% larger than the energy of the solution is no longer the limit
                        if K1 * BASE["usable"] * (BASE["battery"] + x) > 1.3 * st["use"]:
                            st.update(
                                final=True,
                                extra=None,
                                reason="not reached: battery no longer the limit",
                            )
                            break
                        st["extra"] = x + 1
                        if x + 1 <= BASE["max_extra"]:
                            self.launch(pr, x + 1, K1, 1, self.trial(pr))
                        continue
                    self.search_log.append(
                        dict(
                            problem=pr,
                            extra=x,
                            battery=BASE["battery"] + x,
                            target=K1,
                            status="accepted",
                            cost=min(z["check"]["total"] for z in ok),
                        )
                    )
                    st["extended"] = True
                    self.launch(pr, x, K1, self.trial(pr) + 1, self.seeds(pr))
                if not self.done([self.jid(pr, "S5", sd, x) for sd in ns]):
                    break
                st["final"] = True

    def launch(self, pr, x, K1, a, b):
        """Queue runs a to b of S5 with a battery extension of x kWh and at most K1 vehicles."""
        for sd in range(a, b + 1):
            self.e.submit(
                self.jid(pr, "S5", sd, x),
                "solve",
                self.seconds(pr),
                front=True,
                problem=pr,
                scenario="S5",
                extra=x,
                kmax=K1,
                seed=sd,
                seconds=self.seconds(pr),
            )

    def collect(self):
        """Keep the best solution of each problem and scenario.

        A solution that is valid in another scenario is used there as well.
        """
        self.best = {}
        pool = [r for r in self.e.results.values() if isinstance(r, dict) and r.get("check")]
        for pr in self.problems:
            b = {s: self.best_run(pr, s) for s in ("S1", "S2", "S3", "S4")}
            x = (self.s5.get(pr) or {}).get("extra")
            b["S5"] = self.best_run(pr, "S5", x) if x is not None else None
            # every solution known for these points counts in each scenario where it is valid
            fam = ["day"] + self.plan["cases"] if pr in ["day"] + self.plan["cases"] else [pr]
            for s in SCEN:
                if s == "S5" and x is None:
                    continue
                c = [b[s]] if b[s] else []
                if s == "S5":
                    c += self.known_s5(pr, x, self.s5[pr]["K1"])
                for r in pool:
                    if r["problem"] not in fam or (r["scenario"] == "S1") != (s == "S1"):
                        continue
                    if s != "S1" and r["extra"] != (x if s == "S5" else 0):
                        continue
                    if r["problem"] == pr and r["scenario"] == s:
                        continue
                    if s in ("S2", "S5") and r["check"]["day_kwh"] > 1e-9:
                        continue
                    z = self.transfer(r, pr, s, r["extra"], self.s5[pr]["K1"] if s == "S5" else 99)
                    if z:
                        c.append(z)
                b[s] = min(c, key=lambda z: z["check"]["total"]) if c else None
            self.best[pr] = b
        return self.best

    def reopen(self):
        """Repeat the battery search of S5 when the fleet size of S1 has changed."""
        again = False
        for pr in self.problems:
            a, st = self.best[pr]["S1"], self.s5.get(pr)
            if (
                a
                and st
                and "K1" in st
                and st["K1"] != a["check"]["vehicles"]
                and pr not in self.fixed_k
            ):
                self.fixed_k[pr] = a["check"]["vehicles"]
                self.search_log = [x for x in self.search_log if x["problem"] != pr]
                self.s5[pr] = None
                again = True
        return again

    def same_as_s2(self, pr, s):
        """Check whether S3 or S5 uses the same solution as S2."""
        r, q = self.best[pr].get(s), self.best[pr].get("S2")
        return (
            bool(r)
            and bool(q)
            and abs(r["check"]["total"] - q["check"]["total"]) < 0.01
            and ((s == "S3" and r["check"]["day_kwh"] < 1e-6) or (s == "S5" and r["extra"] == 0))
        )

    def send_bounds(self):
        """Queue the lower bounds with the best known costs as upper limits."""
        self.bounds_sent = True
        for pr in self.bound_problems():
            for s in SCEN:
                r = self.best[pr].get(s)
                if r is None:
                    continue
                k = self.s5[pr]["K1"] if s == "S5" else 99
                self.e.submit(
                    f"{pr}__{s}__bound",
                    "bound",
                    self.bound_est(pr),
                    problem=pr,
                    scenario=s,
                    extra=r["extra"],
                    upper=round(r["check"]["total"], 6),
                    kmax=k,
                    routes=[t for v in r["vehicles"] for t in v["trips"]],
                    limit=60.0,
                )
                if pr == "day":
                    self.e.submit(
                        f"{pr}__{s}__trips", "trips", 15, problem=pr, scenario=s, extra=r["extra"]
                    )

    def bound(self, pr, s):
        """Lower bound of a problem and scenario."""
        x = self.e.results.get(f"{pr}__{s}__bound")
        if s == "S2":  # S3 costs at most as much as S2, so its bound holds too
            y = self.e.results.get(f"{pr}__S3__bound")
            if x and y:
                return max(x["bound"], y["bound"])
        return x["bound"] if x else None

    def runs(self, pr, s):
        """All feasible runs of a problem and scenario."""
        x = (self.s5.get(pr) or {}).get("extra") if s == "S5" else 0
        return (
            []
            if x is None
            else self.got([self.jid(pr, s, sd, x) for sd in range(1, self.seeds(pr) + 1)])
        )
