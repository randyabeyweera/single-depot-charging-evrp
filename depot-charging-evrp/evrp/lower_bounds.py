"""Lower bounds on the total cost (Section 3.3).

The bound comes from a linear relaxation with load flows, rounded capacity cuts and column pricing.
"""

import math
import time

import numpy as np

from .scenarios import scenario


def shortest_paths(M):
    """Shortest path length between all points."""
    S = M.copy()
    for k in range(len(S)):
        S = np.minimum(S, S[:, k : k + 1] + S[k : k + 1, :])
    return S


class Relaxation:
    """Linear relaxation for a fleet of K vehicles.

    Arcs between delivery points are added by pricing. The final value is corrected so that it stays
    a valid bound even if an arc with a small negative reduced cost is left out.
    """

    def __init__(self, prob, p, arcs_from=()):
        self.p, self.D, self.T, self.q, self.s = p, prob["D"], prob["T"], prob["q"], prob["s"]
        self.N = len(self.q)
        n = self.N - 1
        M = np.minimum(self.D, self.D.T).copy()
        np.fill_diagonal(M, 1e9)
        near = np.argsort(M[1:, 1:], axis=1)[:, : min(8, max(n - 1, 0))] + 1
        have = np.zeros((self.N, self.N), bool)
        have[0, 1:] = have[1:, 0] = True
        for i in range(1, self.N):
            for j in near[i - 1]:
                if i != j:
                    have[i, j] = have[j, i] = True
        for route in arcs_from:
            for a, b in zip(route[:-1], route[1:]):
                have[a, b] = True
        self.start = have
        self.cuts = {}
        self.stats = dict(rounds=0)
        if p["ev"]:
            u = p["u0"] * shortest_paths(self.D) + p["aux"] * shortest_paths(self.T)
            self.emin = float(
                min(u[0, i] + u[i, 0] + p["aux"] * self.s[i] for i in range(1, self.N))
            )

    def quick_infeasible(self, K):
        """Check by simple arithmetic whether K vehicles are too few."""
        p = self.p
        off = self.T + np.diag(np.full(self.N, 1e9))
        m0 = max(K, math.ceil(self.q.sum() / p["Q"] - 1e-9))
        lo = self.s.sum() + off[:, 1:].min(axis=0).sum() + m0 * p["load"]
        if lo > K * p["Tw"] + 1e-6:
            return True
        if p["ev"] and not p["day"]:
            d = self.D + np.diag(np.full(self.N, 1e9))
            e = p["u0"] * d[:, 1:].min(axis=0).sum() + p["aux"] * self.s.sum()
            return e > K * p["Bu"] + 1e-6
        return False

    def solve(self, K, goal="cost", limit=120.0):
        """Return a valid lower bound on the cost, trips or energy, or None if K vehicles are too few."""
        have = self.start.copy()
        t0 = time.perf_counter()
        total = None
        for rnd in range(12):
            z, info = self._solve_lp(have, K, goal, max(limit - (time.perf_counter() - t0), 5.0))
            self.stats["rounds"] = rnd + 1
            if z is None:
                if have[1:, 1:].sum() >= (self.N - 1) * (self.N - 2):
                    return None
                have[1:, 1:] = ~np.eye(self.N - 1, dtype=bool)  # prove infeasibility with every arc
                continue
            rc = info
            rc[have] = 0.0
            np.fill_diagonal(rc, 0.0)
            corr = float(np.minimum(rc[1:, 1:].min(axis=0), 0.0).sum()) if self.N > 2 else 0.0
            total = z + corr
            if corr > -1e-6 * max(abs(z), 1.0) or (time.perf_counter() - t0 > limit and rnd >= 2):
                break
            have[1:, 1:] |= rc[1:, 1:] < -1e-9
        self.start = have
        return total

    def _solve_lp(self, have, K, goal, limit):
        """Solve the relaxation with the given arcs and add cuts and arcs until the bound is proven."""
        import highspy

        # loads are counted in units of 100 kg, which keeps the numbers well scaled
        p, D, T, q, s, N = self.p, self.D, self.T, self.q / 100.0, self.s, self.N
        Q, u1 = p["Q"] / 100.0, p["u1"] * 100.0
        I, J = np.where(have)
        A = len(I)
        ev = p["ev"]
        d, t = D[I, J], T[I, J]
        iP, iT, iW, iG, iN = (
            2 * A,
            2 * A + 1,
            2 * A + 2,
            2 * A + 3,
            2 * A + 4,
        )  # paid, total, depot, day kWh, chargers
        V = 2 * A + 5
        rows, cols, vals, lo, hi = [], [], [], [], []

        def add(c, v, l, h):
            """Add one row to the linear programme."""
            rows.extend([len(lo)] * len(c))
            cols.extend(c)
            vals.extend(v)
            lo.append(l)
            hi.append(h)
            return len(lo) - 1

        inn = [np.where(J == i)[0] for i in range(N)]
        out = [np.where(I == i)[0] for i in range(N)]
        rin = np.zeros(N, int)
        rout = np.zeros(N, int)
        rflow = np.zeros(N, int)
        for i in range(1, N):
            rin[i] = add(inn[i], np.ones(len(inn[i])), 1, 1)
            rout[i] = add(out[i], np.ones(len(out[i])), 1, 1)
            rflow[i] = add(
                np.r_[A + inn[i], A + out[i]],
                np.r_[np.ones(len(inn[i])), -np.ones(len(out[i]))],
                q[i],
                q[i],
            )
        dep = out[0]
        add(np.r_[dep, inn[0]], np.r_[np.ones(len(dep)), -np.ones(len(inn[0]))], 0, 0)
        kmin = math.ceil(q.sum() / Q - 1e-9)
        add(dep, np.ones(len(dep)), max(K if goal == "cost" else 1, kmin), np.inf)
        # energy use as a linear function of arcs and loads
        ex, ef, e0 = p["u0"] * d + p["aux"] * t, u1 * d, p["aux"] * s.sum()
        allx, allf = np.arange(A), np.arange(A, 2 * A)
        erows = []  # rows that contain the energy use, with their factor
        rtime = -1
        if goal == "cost":
            rtime = add(np.r_[iT, iW, allx], np.r_[1.0, -1.0, -t], s.sum(), s.sum())
            add(np.r_[iW, dep], np.r_[1.0, -np.full(len(dep), p["load"])], 0, np.inf)
            add([iP, iT], [1.0, -1.0], 0, np.inf)
        if ev:
            cap = p["Bu"] / (1 + p["mu"])  # largest energy use of one trip
            gx = -ex.copy()
            gx[dep] += cap
            r = add(np.r_[allx, allf], np.r_[gx, -ef], e0, np.inf)
            erows.append((r, -1.0))
            if goal == "cost":
                fast = p["p1"]
                r = add(
                    np.r_[allx, allf, iG],
                    np.r_[ex, ef, -1.0],
                    -np.inf,
                    K * (p["Bu"] - p["mu"] * self.emin) - e0,
                )
                erows.append((r, 1.0))
                # each stop hides at most (loading - plug-in) hours of charging
                hide = p["load"] - p["plug"]
                add(
                    np.r_[iW, iG, dep],
                    np.r_[1.0, -1 / fast, np.full(len(dep), hide - p["load"])],
                    K * hide,
                    np.inf,
                )
                add([iW, iG], [1.0, -(1 / fast + p["plug"] / p["Bu"])], K * p["load"], np.inf)
                r = add(
                    np.r_[iN, allx, allf, iG],
                    np.r_[p["TN"], -ex / fast, -ef / fast, 1 / fast],
                    K * p["plug"] + e0 / fast,
                    np.inf,
                )
                erows.append((r, -1.0 / fast))
        c = np.zeros(V)
        off = 0.0
        if goal == "cost":
            unit = (
                ((p["price"] + p["scc"] * p["phi"]) / p["eta"] + p["wear"])
                if ev
                else p["price"] + p["scc"] * p["phi"]
            )
            c[:A] = p["maint"] * d + unit * ex
            c[A : 2 * A] = unit * ef
            c[iP] = p["wage"]
            off = K * (p["F"] + p["bat"]) + unit * e0
            if ev:
                c[iN] = p["charger"]
                c[iG] = (p["price_day"] - p["price"]) / p["eta"]
            else:
                c[dep] += unit * p["idle"]
        elif goal == "trips":
            c[dep] = 1.0
        else:
            c[:A] = ex
            c[A : 2 * A] = ef
            off = e0
        rcut = []
        for S_, need in self.cuts.items():
            inside = np.zeros(N, bool)
            inside[list(S_)] = True
            ids = np.where(inside[J] & ~inside[I])[0]
            rcut.append((add(ids, np.ones(len(ids)), need, np.inf), inside))
        # load limits of each arc
        k = np.where(J > 0)[0]
        r0 = len(lo)
        m = len(k)
        rows.extend(np.repeat(np.arange(r0, r0 + 2 * m), 2))
        cc = np.empty((2 * m, 2), int)
        vv = np.empty((2 * m, 2))
        cc[:m, 0] = A + k
        cc[:m, 1] = k
        vv[:m, 0] = 1
        vv[:m, 1] = -(Q - q[I[k]])
        cc[m:, 0] = A + k
        cc[m:, 1] = k
        vv[m:, 0] = 1
        vv[m:, 1] = -q[J[k]]
        cols.extend(cc.ravel())
        vals.extend(vv.ravel())
        lo.extend([-np.inf] * m + [0.0] * m)
        hi.extend([0.0] * m + [np.inf] * m)
        lb, ub = np.zeros(V), np.full(V, np.inf)
        ub[A + np.where(J == 0)[0]] = 0.0
        if goal == "cost":
            lb[iP] = K * p["Tpay"]
            ub[iT] = K * p["Tw"]
            if ev:
                lb[iN] = 1.0
        ub[iG] = np.inf if (ev and p["day"] and goal == "cost") else 0.0
        order = np.argsort(np.asarray(rows), kind="stable")
        rr = np.asarray(rows)[order]
        R = len(lo)
        lp = highspy.HighsLp()
        lp.num_col_, lp.num_row_ = V, R
        lp.col_cost_, lp.offset_ = c, off
        lp.col_lower_, lp.col_upper_ = lb, ub
        lp.row_lower_, lp.row_upper_ = np.asarray(lo, float), np.asarray(hi, float)
        lp.a_matrix_.format_ = highspy.MatrixFormat.kRowwise
        lp.a_matrix_.start_ = np.searchsorted(rr, np.arange(R + 1)).astype(np.int32)
        lp.a_matrix_.index_ = np.asarray(cols, np.int32)[order]
        lp.a_matrix_.value_ = np.asarray(vals, float)[order]
        h = highspy.Highs()
        h.setOptionValue("output_flag", False)
        h.setOptionValue("threads", 1)
        if h.passModel(lp) != highspy.HighsStatus.kOk:
            raise RuntimeError("the lower-bound model is not valid")
        h.setOptionValue("solver", "ipm" if A > 1500 else "simplex")
        ok = self._run(h)
        if ok is False:
            return None, None
        if ok is None:
            raise RuntimeError("the lower-bound model could not be solved")
        h.setOptionValue("solver", "simplex")
        z, y = h.getInfo().objective_function_value, np.array(h.getSolution().row_dual)
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < limit:
            x = np.array(h.getSolution().col_value[:A])
            new = self._separate(I, J, x)
            if not new:
                break
            for S_, need in new:
                inside = np.zeros(N, bool)
                inside[list(S_)] = True
                ids = np.where(inside[J] & ~inside[I])[0].astype(np.int32)
                h.addRow(float(need), np.inf, len(ids), ids, np.ones(len(ids)))
                self.cuts[S_] = need
                rcut.append((h.getNumRow() - 1, inside))
            ok = self._run(h)
            if ok is False:
                return None, None
            if ok is None:  # keep the last proven value
                rcut = rcut[: len(rcut) - len(new)]
                break
            z, y = h.getInfo().objective_function_value, np.array(h.getSolution().row_dual)
        # reduced cost of every arc between two delivery points, with its best load
        fx = p["u0"] * D + p["aux"] * T
        ff = u1 * D
        ye = sum(y[r] * a for r, a in erows)
        rx = -ye * fx - y[rin][None, :] - y[rout][:, None]
        rf = -ye * ff - y[rflow][None, :] + y[rflow][:, None]
        if goal == "cost":
            rx = rx + p["maint"] * D + unit * fx + y[rtime] * T
            rf = rf + unit * ff
        elif goal == "energy":
            rx = rx + fx
            rf = rf + ff
        for r, inside in rcut:
            if abs(y[r]) > 1e-12:
                rx -= y[r] * (inside[None, :] & ~inside[:, None])
        rc = rx + np.minimum(rf * q[None, :], rf * (Q - q)[:, None])
        rc[0, :] = 0
        rc[:, 0] = 0
        return z, rc

    @staticmethod
    def _run(h):
        """Solve the linear programme with several solver settings.

        Returns True for optimal, False for proven infeasible and None for not solved.
        """
        import highspy

        st = highspy.HighsModelStatus
        h.run()
        for k in range(4):
            m = h.getModelStatus()
            if m == st.kOptimal:
                return True
            if m == st.kInfeasible:
                return False
            h.clearSolver()
            h.setOptionValue("solver", ["simplex", "ipm", "simplex", "ipm"][k])
            h.setOptionValue("presolve", "off" if k >= 2 else "on")
            h.run()
        return {st.kOptimal: True, st.kInfeasible: False}.get(h.getModelStatus())

    def _separate(self, I, J, x):
        """Find violated rounded capacity inequalities by growing sets of points."""
        N, q, Q = self.N, self.q, self.p["Q"]
        X = np.zeros((N, N))
        X[I, J] = x
        Y = X + X.T
        found = {}
        for sd in range(1, N):
            S_, inside, load = [sd], 0.0, q[sd]
            w = Y[sd].copy()
            used = np.zeros(N, bool)
            used[0] = used[sd] = True
            while len(S_) < N - 1:
                ww = np.where(used, -1.0, w)
                j = int(ww.argmax())
                if ww[j] <= 1e-9:
                    break
                inside += w[j]
                S_.append(j)
                used[j] = True
                load += q[j]
                w = w + Y[j]
                need = math.ceil(load / Q - 1e-9)
                if need - (len(S_) - inside) > 0.02:
                    f = frozenset(S_)
                    if f not in self.cuts:
                        found[f] = (need - (len(S_) - inside), need)
        best = sorted(found.items(), key=lambda z: -z[1][0])[:60]
        return [(S_, need) for S_, (_, need) in best]


def lower_bound(prob, s, extra, upper, kmax, routes=(), limit=120.0):
    """Bound on the total cost over all possible numbers of vehicles."""
    p = scenario(s, extra, prob["case"])
    R = Relaxation(prob, p, routes)
    best, per_k, K = upper, {}, 1
    while K <= kmax and K * (p["F"] + p["bat"] + p["wage"] * p["Tpay"]) < upper:
        if R.quick_infeasible(K):
            per_k[K] = None
        else:
            v = R.solve(K, "cost", limit)
            per_k[K] = v
            if v is not None:
                best = min(best, v)
        K += 1
    return dict(bound=float(best), per_k=per_k, cuts=len(R.cuts), arcs=int(R.start.sum()))


def fewest_trips(prob, s, extra, limit=60.0):
    """Least number of trips of any solution."""
    p = scenario(s, extra, prob["case"])
    v = Relaxation(prob, p).solve(1, "trips", limit)
    return int(math.ceil(v - 1e-4))


def least_energy(prob, limit=60.0):
    """Least battery energy of any electric solution with the standard battery."""
    p = scenario("S2", 0, prob["case"])
    R = Relaxation(prob, p)
    return dict(energy=float(R.solve(1, "energy", limit)), emin=R.emin)
