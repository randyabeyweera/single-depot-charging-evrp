"""Hybrid genetic search for the multi-trip problem with depot charging (Section 3.2).

The search follows Vidal (2022) and is compiled with Numba. A solution is held in the arrays of
Sol, where a trip is a list of stops and a duty is the list of trips of one vehicle.
"""

import collections
import time

import numpy as np
from numba import njit

from .scenarios import scenario
from .solution_check import CheckError, check_solution

MAXR = 8  # largest number of trips in a duty
MAXT = 90  # largest number of trips in a solution
EPS = 1e-7

# Positions in the parameter vector P
(
    iEV,
    iQ,
    iA0,
    iA1,
    iAUX,
    iFIX,
    iCD,
    iTPAY,
    iTW,
    iTL,
    iCM,
    iUSE,
    iIDLE,
    iBU,
    iMU,
    iTPL,
    iPW1,
    iKINK,
    iPW2,
    iPREM,
    iDAY,
    iTN,
    iCHG,
    iMAXR,
    iKMAX,
    iGRID,
) = range(26)

# Problem data. DT holds distance and time, q payload, s service time, nb nearest points.
Dat = collections.namedtuple("Dat", "DT q s nb")
# Current solution. seq and ln hold the stops and length of each trip, F the running sums, tm the trip
# totals, tr and pos the trip and position of each point, veh the vehicle of each trip, vt and vn the
# trips of each vehicle, vc and vs its cost and totals, mod the time of the last change. The other
# fields are work space.
Sol = collections.namedtuple(
    "Sol", "seq ln F tm tr pos veh vt vn vc mod vs m1 m2 sa sb b1 b2 bq bd bT bE"
)
# Population with a feasible and an infeasible group.
Pop = collections.namedtuple("Pop", "tour mark succ cost ex size dist best info")


@njit(cache=True)
def h_time(P, b):
    """Charging time from the reserve level to battery level b."""
    k = P[iKINK]
    if b <= k:
        return b / P[iPW1]
    return k / P[iPW1] + (b - k) / P[iPW2]


@njit(cache=True)
def h_inv(P, h):
    """Battery level reached after charging for h hours from the reserve level."""
    k = P[iKINK]
    hk = k / P[iPW1]
    if h <= hk:
        return h * P[iPW1]
    return k + (h - hk) * P[iPW2]


@njit(cache=True)
def charge_dp(P, wT, nt, E, T, G, out):
    """Best charging plan for trips in a given order, by dynamic programming on the battery level.

    The departure level of trip r is written to out[r]. Returns the cost of paid time, day tariff
    and overtime, the duration of the duty and the energy charged by day.
    """
    Bu, mu, tl, tpl = P[iBU], P[iMU], P[iTL], P[iTPL]
    cap = 6 * (G + 4)
    lev = np.empty((nt, cap))
    tim = np.empty((nt, cap))
    par = np.empty((nt, cap), np.int64)
    cnt = np.zeros(nt, np.int64)
    lev[0, 0] = Bu
    tim[0, 0] = tl + T[0]
    par[0, 0] = -1
    cnt[0] = 1
    gt = np.empty(G + 1)
    gp = np.empty(G + 1, np.int64)
    room = 3 * cap + G + 2
    cl = np.empty(room)
    ct_ = np.empty(room)
    cp = np.empty(room, np.int64)
    for r in range(1, nt):
        need = (1 + mu) * E[r]
        gt[:] = 1e18
        m = 0
        for i in range(cnt[r - 1]):
            a = lev[r - 1, i] - E[r - 1]
            t0 = tim[r - 1, i] + T[r]
            if a >= need - 1e-9:  # leave without charging
                cl[m] = a
                ct_[m] = t0 + tl
                cp[m] = i
                m += 1
            ha = h_time(P, max(a, 0.0))
            if need > a + 1e-9:  # charge just enough
                cl[m] = need
                ct_[m] = t0 + max(tl, tpl + h_time(P, need) - ha)
                cp[m] = i
                m += 1
            f = min(Bu, h_inv(P, ha + tl - tpl))  # charge while loading
            if f > a + 1e-9 and f >= need - 1e-9:
                cl[m] = f
                ct_[m] = t0 + tl
                cp[m] = i
                m += 1
            g0 = int(max(a, need) / Bu * G) + 1
            for g in range(max(g0, 1), G + 1):
                c = Bu * g / G
                if c <= a + 1e-9 or c < need - 1e-9:
                    continue
                w = t0 + max(tl, tpl + h_time(P, c) - ha)
                if w < gt[g]:
                    gt[g] = w
                    gp[g] = i
        for g in range(1, G + 1):
            if gt[g] < 1e17:
                cl[m] = Bu * g / G
                ct_[m] = gt[g]
                cp[m] = gp[g]
                m += 1
        # discard plans that are slower and leave less energy than another plan
        order = np.argsort(-cl[:m])
        k = 0
        bt = 1e18
        for z in range(m):
            j = order[z]
            if ct_[j] < bt - 1e-12 or (
                k > 0 and ct_[j] <= bt + 1e-12 and cl[j] < lev[r, k - 1] - 1e-9
            ):
                if ct_[j] < bt:
                    bt = ct_[j]
                if k < cap:
                    lev[r, k] = cl[j]
                    tim[r, k] = ct_[j]
                    par[r, k] = cp[j]
                    k += 1
        cnt[r] = k
        if k == 0:
            return 1e15, 1e6, 0.0
    sE = 0.0
    for r in range(nt - 1):
        sE += E[r]
    best = 1e18
    bi = 0
    bD = 0.0
    bg = 0.0
    for i in range(cnt[nt - 1]):
        D = tim[nt - 1, i]
        g = max(lev[nt - 1, i] - (Bu - sE), 0.0)
        c = P[iCD] * max(D, P[iTPAY]) + P[iPREM] * g + wT * max(D - P[iTW], 0.0)
        if c < best - 1e-9:
            best = c
            bi = i
            bD = D
            bg = g
    i = bi
    for r in range(nt - 1, -1, -1):
        out[r] = lev[r, i]
        i = par[r, i]
    return best, bD, bg


@njit(cache=True)
def next_perm(a, n):
    """Change a to the next permutation in lexicographic order."""
    i = n - 2
    while i >= 0 and a[i] >= a[i + 1]:
        i -= 1
    if i < 0:
        return False
    j = n - 1
    while a[j] <= a[i]:
        j -= 1
    a[i], a[j] = a[j], a[i]
    l, r = i + 1, n - 1
    while l < r:
        a[l], a[r] = a[r], a[l]
        l += 1
        r -= 1
    return True


@njit(cache=True)
def mix(x):
    """Hash function for the memory table."""
    x = np.uint64(x)
    x ^= x >> np.uint64(30)
    x *= np.uint64(0xBF58476D1CE4E5B9)
    x ^= x >> np.uint64(27)
    x *= np.uint64(0x94D049BB133111EB)
    return x ^ (x >> np.uint64(31))


@njit(cache=True)
def day_plan(P, wT, nt, E, T, G, bo, bl, lim):
    """Cheapest charging plan over all orders of up to five trips.

    The best order is written to bo and the departure levels to bl. An order is skipped only when a
    lower limit on its cost reaches the best plan or lim.
    """
    a = np.argsort(-E[:nt]).astype(np.int64)
    e = np.empty(nt)
    t = np.empty(nt)
    out = np.empty(nt)
    best = 1e18
    bD = 0.0
    bg = 0.0
    sE = E[:nt].sum()
    sT = T[:nt].sum()
    need = max(sE + P[iMU] * E[:nt].min() - P[iBU], 0.0)
    fl = sT + nt * P[iTL] + max(need / P[iPW1] - (nt - 1) * (P[iTL] - P[iTPL]), 0.0)
    floor = P[iCD] * max(fl, P[iTPAY]) + P[iPREM] * need + wT * max(fl - P[iTW], 0.0)
    if nt <= 5:
        a = np.arange(nt)
    hide = P[iTL] - P[iTPL]
    skipped = 1e18
    while True:
        run = 0.0
        more = 0.0
        extra = 0.0
        for i in range(nt):
            e[i] = E[a[i]]
            t[i] = T[a[i]]
            run += e[i]
            x = run + P[iMU] * e[i] - P[iBU]  # energy that must have been added before this trip
            if x > 0:
                more = max(more, x)
                extra = max(extra, x / P[iPW1] - i * hide) if i > 0 else 1e6
        fl = sT + nt * P[iTL] + extra
        low = P[iCD] * max(fl, P[iTPAY]) + P[iPREM] * more + wT * max(fl - P[iTW], 0.0)
        c = 1e18
        D = 0.0
        g = 0.0
        if low < min(best, lim) - 1e-9:
            c, D, g = charge_dp(P, wT, nt, e, t, G, out)
        else:
            skipped = min(skipped, low)
        if c < best - 1e-9:
            best = c
            bD = D
            bg = g
            for i in range(nt):
                bo[i] = a[i]
                bl[i] = out[i]
            if best <= floor + 1e-6:
                break
        if nt > 5 or not next_perm(a, nt):
            break
    if best >= lim:
        best = min(best, max(skipped, lim))  # no improvement, so the exact value is not needed
    return best, bD, bg


@njit(cache=True)
def duty_cost(P, W, nt, q, d, T, E, ck, cv, limit):
    """Cost of one duty without chargers, Equations (1) to (12), plus penalties.

    Returns a lower limit on the cost when that already exceeds limit.
    """
    if nt == 0:
        return 0.0
    dist = 0.0
    sE = 0.0
    sT = 0.0
    pen = 0.0
    for r in range(nt):
        dist += d[r]
        sE += E[r]
        sT += T[r]
        if q[r] > P[iQ] + EPS:
            pen += W[0] * (q[r] - P[iQ])
    if nt > P[iMAXR]:
        return 1e6 * (nt - P[iMAXR]) + 1e7
    c = P[iFIX] + P[iCM] * dist + P[iUSE] * sE
    D = sT + nt * P[iTL]
    if P[iEV] > 0 and sE * (1 + P[iMU]) > P[iBU]:
        cap = P[iBU] / (1 + P[iMU])
        z0 = ck.shape[0]
        e = cv[z0 : z0 + 32]  # scratch space after the memory table
        sC = 0.0
        for r in range(nt):
            e[r] = E[r]
            if E[r] > cap + EPS:
                pen += W[1] * (1 + P[iMU]) * (E[r] - cap)
                e[r] = cap
            sC += e[r]
        # most demanding order first is the best order when nothing is charged by day
        es = cv[z0 + 32 : z0 + 64]
        for r in range(nt):
            x = e[r]
            k = r
            while k > 0 and es[k - 1] < x:
                es[k] = es[k - 1]
                k -= 1
            es[k] = x
        run = 0.0
        worst = 0.0
        for r in range(nt):
            run += es[r]
            worst = max(worst, run + P[iMU] * es[r])
        over = worst - P[iBU]
        if over > EPS:
            if P[iDAY] > 0 and nt <= P[iMAXR]:
                need = max(sC + P[iMU] * es[nt - 1] - P[iBU], 0.0)
                fl = sT + nt * P[iTL] + max(need / P[iPW1] - (nt - 1) * (P[iTL] - P[iTPL]), 0.0)
                f = (
                    c
                    + pen
                    + P[iCD] * max(fl, P[iTPAY])
                    + P[iPREM] * need
                    + W[2] * max(fl - P[iTW], 0.0)
                )
                if f >= limit:
                    return f
                if nt == 2:  # with one stop, charging just enough is always best
                    x = 1e18
                    for r in range(2):
                        left = P[iBU] - e[r]
                        up = (1 + P[iMU]) * e[1 - r]
                        g = max(up - left, 0.0)
                        w = P[iTL]
                        if g > 1e-9:
                            w = max(w, P[iTPL] + h_time(P, up) - h_time(P, left))
                        D2 = sT + P[iTL] + w
                        x = min(
                            x,
                            P[iCD] * max(D2, P[iTPAY])
                            + P[iPREM] * g
                            + W[2] * max(D2 - P[iTW], 0.0),
                        )
                    return c + pen + x
                key = np.uint64(nt)
                for r in range(nt):
                    key += mix(
                        np.uint64(int(e[r] * 1e8)) * np.uint64(0x9E3779B97F4A7C15)
                        ^ np.uint64(int(T[r] * 1e8))
                    )
                slot = np.int64(key % np.uint64(ck.shape[0]))
                if ck[slot] == key:
                    return c + pen + cv[slot]
                bo = np.empty(nt, np.int64)
                bl = np.empty(nt)
                x, _, _ = day_plan(P, W[2], nt, e, T, int(P[iGRID]), bo, bl, limit - c - pen)
                if x < limit - c - pen:
                    ck[slot] = key
                    cv[slot] = x
                return c + pen + x
            pen += W[1] * over
    if D > P[iTW] + EPS:
        pen += W[2] * (D - P[iTW])
    return c + pen + P[iCD] * max(D, P[iTPAY])


# Trips are stored with running sums, so a changed trip is evaluated in constant time.
@njit(cache=True)
def build_trip(A, P, S, t):
    """Update the running sums and totals of trip t."""
    L = S.ln[t]
    S.seq[t, 0] = 0
    S.seq[t, L + 1] = 0
    S.F[t, 0, 0] = 0
    S.F[t, 0, 1] = 0
    S.F[t, 0, 2] = 0
    S.F[t, 0, 3] = 0
    for i in range(1, L + 2):
        a = S.seq[t, i - 1]
        b = S.seq[t, i]
        S.F[t, i, 0] = S.F[t, i - 1, 0] + A.DT[a, b, 0]
        S.F[t, i, 1] = S.F[t, i - 1, 1] + A.DT[a, b, 1] + A.s[b]
        S.F[t, i, 2] = S.F[t, i - 1, 2] + A.q[b]
        S.F[t, i, 3] = S.F[t, i - 1, 3] + A.q[b] * S.F[t, i, 0]
        if i <= L:
            S.tr[b] = t
            S.pos[b] = i
    d = S.F[t, L + 1, 0]
    tt = S.F[t, L + 1, 1]
    S.tm[t, 0] = S.F[t, L + 1, 2]
    S.tm[t, 1] = d
    S.tm[t, 2] = tt
    S.tm[t, 3] = P[iA0] * d + P[iA1] * S.F[t, L + 1, 3] + P[iAUX] * tt + P[iIDLE]


@njit(cache=True, inline="always")
def seg3(a, k, t, i, j):
    """Store the segment from position i to j of trip t."""
    a[k, 0] = t
    a[k, 1] = i
    a[k, 2] = j


@njit(cache=True, inline="always")
def seg_sum(DT, nq, ns_, seq, F, P, sg, ns, out):
    """Payload, distance, time and energy of a trip made of segments.

    A segment is given by its trip and its first and last position.
    """
    last = 0
    d = 0.0
    tt = 0.0
    q = 0.0
    w = 0.0
    cust = -2
    for k in range(ns):
        t = sg[k, 0]
        i = sg[k, 1]
        j = sg[k, 2]
        f = seq[t, i]
        if k > 0:
            d += DT[last, f, 0]
            tt += DT[last, f, 1]
        c0 = F[t, i, 0]
        qs = F[t, j, 2] - F[t, i, 2] + nq[f]
        w += F[t, j, 3] - F[t, i, 3] + nq[f] * c0 - c0 * qs + qs * d
        d += F[t, j, 0] - c0
        tt += F[t, j, 1] - F[t, i, 1] + ns_[f]
        q += qs
        last = seq[t, j]
        cust += j - i + 1
    out[0] = q
    out[1] = d
    out[2] = tt
    out[3] = P[iA0] * d + P[iA1] * w + P[iAUX] * tt + P[iIDLE]
    return cust


@njit(cache=True)
def eval_segs(A, P, S, sg, ns, out):
    """Evaluate a list of segments of the current solution."""
    return seg_sum(A.DT, A.q, A.s, S.seq, S.F, P, sg, ns, out)


@njit(cache=True)
def veh_cost(P, W, S, v, t1, n1, m1, t2, n2, m2, tnew, ck, cv, limit):
    """Cost of vehicle v when trips t1 and t2 take new values.

    A trip with n = 0 is removed. With tnew = 1, trip t2 is added to the vehicle.
    """
    q = S.bq
    d = S.bd
    T = S.bT
    E = S.bE
    k = 0
    for r in range(S.vn[v]):
        t = S.vt[v, r]
        if t == t1:
            if n1 == 0:
                continue
            q[k] = m1[0]
            d[k] = m1[1]
            T[k] = m1[2]
            E[k] = m1[3]
        elif t == t2:
            if n2 == 0:
                continue
            q[k] = m2[0]
            d[k] = m2[1]
            T[k] = m2[2]
            E[k] = m2[3]
        else:
            q[k] = S.tm[t, 0]
            d[k] = S.tm[t, 1]
            T[k] = S.tm[t, 2]
            E[k] = S.tm[t, 3]
        k += 1
    if tnew:
        if k > MAXR:
            return 1e15
        q[k] = m2[0]
        d[k] = m2[1]
        T[k] = m2[2]
        E[k] = m2[3]
        k += 1
    return duty_cost(P, W, k, q, d, T, E, ck, cv, limit)


@njit(cache=True)
def recost(P, W, S, v, ck, cv):
    """Recompute the cost and totals of vehicle v."""
    S.vc[v] = veh_cost(P, W, S, v, -1, 1, S.m1, -1, 1, S.m1, 0, ck, cv, 1e18)
    S.vs[v, :] = 0
    for r in range(S.vn[v]):
        t = S.vt[v, r]
        S.vs[v, 0] += S.tm[t, 1]
        S.vs[v, 1] += S.tm[t, 2] + P[iTL]
        S.vs[v, 2] += S.tm[t, 3]


@njit(cache=True, inline="always")
def floor_cost(P, W, vs, v, n, dd, dT, dE):
    """Lower limit on the cost of vehicle v with n trips, from its totals only."""
    if n == 0:
        return 0.0
    D = vs[v, 1] + dT
    if P[iDAY] > 0 and W[1] * P[iPW1] > P[iCD] + W[2] + P[iPREM] * P[iPW1]:
        need = vs[v, 2] + dE - P[iBU]  # energy that must be added during the day
        if need > 0:
            D += max(need / P[iPW1] - (n - 1) * (P[iTL] - P[iTPL]), 0.0)
    return (
        P[iFIX]
        + P[iCM] * (vs[v, 0] + dd)
        + P[iUSE] * (vs[v, 2] + dE)
        + P[iCD] * max(D, P[iTPAY])
        + W[2] * max(D - P[iTW] - EPS, 0.0)
        + (W[1] * max(vs[v, 2] + dE - P[iBU] - EPS, 0.0) if P[iEV] > 0 and P[iDAY] == 0 else 0.0)
    )


@njit(cache=True)
def drop_empty(S, t):
    """Remove trip t from its vehicle."""
    v = S.veh[t]
    k = 0
    for r in range(S.vn[v]):
        if S.vt[v, r] != t:
            S.vt[v, k] = S.vt[v, r]
            k += 1
    S.vn[v] = k
    S.veh[t] = -1
    S.ln[t] = 0


@njit(cache=True)
def write_segs(S, sg, ns, buf):
    """Copy the stops of the segments to buf and return their number."""
    k = 0
    for z in range(ns):
        t = sg[z, 0]
        for i in range(sg[z, 1], sg[z, 2] + 1):
            c = S.seq[t, i]
            if c > 0:
                buf[k] = c
                k += 1
    return k


@njit(cache=True, inline="always")
def quick(DT, nq, ns_, seq, F, tm, vs, vc, veh, vn, P, W, sa, na, sb, nb_, ta, tb, vnew, m1, m2):
    """Return True if a move might lower the cost.

    A move is rejected only when a lower limit on its new cost reaches the present cost, so no
    improving move is lost.
    """
    n1 = seg_sum(DT, nq, ns_, seq, F, P, sa, na, m1)
    va = veh[ta]
    vb = va
    tl = P[iTL]
    pen = max(m1[0] - P[iQ] - EPS, 0.0)
    if n1 == 0:
        d1 = -tm[ta, 1]
        t1 = -tm[ta, 2] - tl
        e1 = -tm[ta, 3]
        k1 = vn[va] - 1
    else:
        d1 = m1[1] - tm[ta, 1]
        t1 = m1[2] - tm[ta, 2]
        e1 = m1[3] - tm[ta, 3]
        k1 = vn[va]
    d2 = 0.0
    t2 = 0.0
    e2 = 0.0
    k2 = 0
    if tb >= 0:
        n2 = seg_sum(DT, nq, ns_, seq, F, P, sb, nb_, m2)
        pen += max(m2[0] - P[iQ] - EPS, 0.0)
        if vnew >= 0:
            vb = vnew
            d2 = m2[1]
            t2 = m2[2] + tl
            e2 = m2[3]
            k2 = 1
        else:
            vb = veh[tb]
            if n2 == 0:
                d2 = -tm[tb, 1]
                t2 = -tm[tb, 2] - tl
                e2 = -tm[tb, 3]
                k2 = -1
            else:
                d2 = m2[1] - tm[tb, 1]
                t2 = m2[2] - tm[tb, 2]
                e2 = m2[3] - tm[tb, 3]
    if va == vb:
        return (
            floor_cost(P, W, vs, va, k1 + k2, d1 + d2, t1 + t2, e1 + e2) + W[0] * pen
            < vc[va] - 1e-4
        )
    return (
        floor_cost(P, W, vs, va, k1, d1, t1, e1)
        + floor_cost(P, W, vs, vb, vn[vb] + k2, d2, t2, e2)
        + W[0] * pen
        < vc[va] + vc[vb] - 1e-4
    )


@njit(cache=True)
def try_pair(A, P, W, S, sa, na, sb, nb_, ta, tb, vnew, ck, cv, clock):
    """Evaluate a move that rewrites trips ta and tb, and apply it if the cost falls.

    With vnew >= 0, trip tb is a new trip of vehicle vnew.
    """
    m1 = S.m1
    m2 = S.m2
    n1 = eval_segs(A, P, S, sa, na, m1)
    n2 = 1
    va = S.veh[ta]
    vb = va
    isnew = 1 if vnew >= 0 else 0
    if tb >= 0:
        n2 = eval_segs(A, P, S, sb, nb_, m2)
        vb = vnew if isnew else S.veh[tb]
    old = S.vc[va] + (S.vc[vb] if vb != va else 0.0)
    if va == vb:
        new = veh_cost(P, W, S, va, ta, n1, m1, tb, n2, m2, isnew, ck, cv, old - 1e-4)
    else:
        new = veh_cost(P, W, S, va, ta, n1, m1, -1, 1, m2, 0, ck, cv, old - 1e-4)
        if new >= old - 1e-4:
            return False
        new += veh_cost(
            P, W, S, vb, -1, 1, m1, tb if not isnew else -1, n2, m2, isnew, ck, cv, old - new - 1e-4
        )
    if new >= old - 1e-4:
        return False
    b1 = S.b1
    b2 = S.b2
    k1 = write_segs(S, sa, na, b1)
    k2 = 0
    if tb >= 0:
        k2 = write_segs(S, sb, nb_, b2)
        if isnew:
            S.veh[tb] = vnew
            S.vt[vnew, S.vn[vnew]] = tb
            S.vn[vnew] += 1
        S.ln[tb] = k2
        S.seq[tb, 1 : k2 + 1] = b2[:k2]
        build_trip(A, P, S, tb)
    S.ln[ta] = k1
    S.seq[ta, 1 : k1 + 1] = b1[:k1]
    build_trip(A, P, S, ta)
    if k1 == 0:
        drop_empty(S, ta)
    if tb >= 0 and k2 == 0:
        drop_empty(S, tb)
    S.mod[ta] = clock
    if tb >= 0:
        S.mod[tb] = clock
    recost(P, W, S, va, ck, cv)
    if vb != va:
        recost(P, W, S, vb, ck, cv)
    return True


@njit(cache=True)
def free_trip(S):
    """Index of an unused trip, or -1."""
    for t in range(S.ln.shape[0]):
        if S.veh[t] < 0:
            return t
    return -1


@njit(cache=True)
def used_vehicles(S):
    """Number of vehicles with at least one trip."""
    k = 0
    for v in range(S.vn.shape[0]):
        if S.vn[v] > 0:
            k += 1
    return k


@njit(cache=True)
def empty_vehicle(S):
    """Index of an unused vehicle, or -1."""
    for v in range(S.vn.shape[0]):
        if S.vn[v] == 0:
            return v
    return -1


@njit(cache=True)
def trip_moves(A, P, W, S, kmax, ck, cv, clock):
    """Move a trip to another vehicle or exchange two trips between vehicles."""
    z = np.zeros(4)
    gain = False
    if P[iMAXR] < 2:
        return False
    for t in range(S.ln.shape[0]):
        a = S.veh[t]
        if a < 0:
            continue
        done = False
        tried_new = False
        for b in range(S.vn.shape[0]):
            if b == a or done:
                continue
            if S.vn[b] == 0:
                if tried_new or S.vn[a] == 1 or used_vehicles(S) >= kmax:
                    continue
                tried_new = True
            if S.vn[b] >= MAXR:
                continue
            old = S.vc[a] + S.vc[b]
            m = S.tm[t].copy()
            new = veh_cost(P, W, S, a, t, 0, z, -1, 1, z, 0, ck, cv, old)
            if new < old - 1e-4:
                new += veh_cost(P, W, S, b, -1, 1, z, -1, 1, m, 1, ck, cv, old - new)
            if new < old - 1e-4:
                L = S.ln[t]
                drop_empty(S, t)
                S.ln[t] = L
                S.veh[t] = b
                S.vt[b, S.vn[b]] = t
                S.vn[b] += 1
                recost(P, W, S, a, ck, cv)
                recost(P, W, S, b, ck, cv)
                S.mod[t] = clock
                gain = True
                done = True
                continue
            for r in range(S.vn[b]):
                u = S.vt[b, r]
                m2 = S.tm[u].copy()
                new = veh_cost(P, W, S, a, t, 1, m2, -1, 1, z, 0, ck, cv, old)
                if new >= old - 1e-4:
                    continue
                new += veh_cost(P, W, S, b, u, 1, m, -1, 1, z, 0, ck, cv, old - new)
                if new < old - 1e-4:
                    for k in range(S.vn[a]):
                        if S.vt[a, k] == t:
                            S.vt[a, k] = u
                    S.vt[b, r] = t
                    S.veh[t] = b
                    S.veh[u] = a
                    recost(P, W, S, a, ck, cv)
                    recost(P, W, S, b, ck, cv)
                    S.mod[t] = clock
                    S.mod[u] = clock
                    gain = True
                    done = True
                    break
    return gain


@njit(cache=True)
def local_search(A, P, W, S, kmax, ck, cv):
    """Improve a solution by relocate, swap, 2-opt*, new-trip and trip moves until none lowers the cost."""
    n = A.q.shape[0] - 1
    sa = S.sa
    sb = S.sb
    m1 = S.m1
    m2 = S.m2
    DT = A.DT
    nq = A.q
    ns_ = A.s
    seq = S.seq
    F = S.F
    tm = S.tm
    vs = S.vs
    vc = S.vc
    veh = S.veh
    vn = S.vn
    nbr = A.nb
    tr = S.tr
    pos = S.pos
    ln = S.ln
    mod = S.mod
    tested = np.zeros(n + 1, np.int64) - 1
    clock = 1
    S.mod[:] = 0
    order = np.random.permutation(n) + 1
    improved = True
    loops = 0
    full = True  # the last pass always tests every move
    while loops < 200:
        if not improved:
            if full:
                break
            tested[:] = -1
            full = True
        elif loops > 0:
            full = False
        improved = False
        loops += 1
        for u in order:
            lt = tested[u]
            tested[u] = clock
            for kk in range(nbr.shape[1]):
                v = nbr[u, kk]
                if v < 0:
                    break
                tu = tr[u]
                pu = pos[u]
                tv = tr[v]
                pv = pos[v]
                if mod[tu] <= lt and mod[tv] <= lt:
                    continue
                Lu = ln[tu]
                Lv = ln[tv]
                hit = False
                for mv in range(9):
                    na = 0
                    nb_ = 0
                    ta = tu
                    tb = tv
                    if mv < 6:  # relocate 1 to 3 points, after or before v
                        L = mv // 2 + 1
                        p = pv - mv % 2
                        e = pu + L - 1
                        if e > Lu or (tu == tv and (pu <= pv <= e or pu - 1 <= p <= e)):
                            continue
                        if tu != tv:
                            seg3(sa, 0, tu, 0, pu - 1)
                            seg3(sa, 1, tu, e + 1, Lu + 1)
                            na = 2
                            seg3(sb, 0, tv, 0, p)
                            seg3(sb, 1, tu, pu, e)
                            seg3(sb, 2, tv, p + 1, Lv + 1)
                            nb_ = 3
                        else:
                            tb = -1
                            na = 4
                            if p < pu:
                                seg3(sa, 0, tu, 0, p)
                                seg3(sa, 1, tu, pu, e)
                                seg3(sa, 2, tu, p + 1, pu - 1)
                                seg3(sa, 3, tu, e + 1, Lu + 1)
                            else:
                                seg3(sa, 0, tu, 0, pu - 1)
                                seg3(sa, 1, tu, e + 1, p)
                                seg3(sa, 2, tu, pu, e)
                                seg3(sa, 3, tu, p + 1, Lu + 1)
                    elif mv == 6:  # swap u and v
                        if tu != tv:
                            seg3(sa, 0, tu, 0, pu - 1)
                            seg3(sa, 1, tv, pv, pv)
                            seg3(sa, 2, tu, pu + 1, Lu + 1)
                            na = 3
                            seg3(sb, 0, tv, 0, pv - 1)
                            seg3(sb, 1, tu, pu, pu)
                            seg3(sb, 2, tv, pv + 1, Lv + 1)
                            nb_ = 3
                        else:
                            tb = -1
                            a = min(pu, pv)
                            b = max(pu, pv)
                            seg3(sa, 0, tu, 0, a - 1)
                            seg3(sa, 1, tu, b, b)
                            na = 2
                            if b > a + 1:
                                seg3(sa, na, tu, a + 1, b - 1)
                                na += 1
                            seg3(sa, na, tu, a, a)
                            seg3(sa, na + 1, tu, b + 1, Lu + 1)
                            na += 2
                    else:  # 2-opt* exchanges the ends of two trips
                        if tu == tv:
                            break
                        na = 2
                        nb_ = 2
                        if mv == 7:
                            seg3(sa, 0, tu, 0, pu)
                            seg3(sa, 1, tv, pv, Lv + 1)
                            seg3(sb, 0, tv, 0, pv - 1)
                            seg3(sb, 1, tu, pu + 1, Lu + 1)
                        else:
                            ta = tv
                            tb = tu
                            seg3(sa, 0, tv, 0, pv)
                            seg3(sa, 1, tu, pu, Lu + 1)
                            seg3(sb, 0, tu, 0, pu - 1)
                            seg3(sb, 1, tv, pv + 1, Lv + 1)
                    if quick(
                        DT,
                        nq,
                        ns_,
                        seq,
                        F,
                        tm,
                        vs,
                        vc,
                        veh,
                        vn,
                        P,
                        W,
                        sa,
                        na,
                        sb,
                        nb_,
                        ta,
                        tb,
                        -1,
                        m1,
                        m2,
                    ):
                        if try_pair(A, P, W, S, sa, na, sb, nb_, ta, tb, -1, ck, cv, clock + 1):
                            hit = True
                            break
                if hit:
                    clock += 1
                    improved = True
            # open a new trip with u alone, or with u and everything after it
            tu = S.tr[u]
            pu = S.pos[u]
            Lu = S.ln[tu]
            if Lu > 1 and S.mod[tu] > lt:
                tn = free_trip(S)
                if tn >= 0:
                    va = S.veh[tu]
                    cand = np.array([va, -1])
                    if used_vehicles(S) < kmax:
                        cand[1] = empty_vehicle(S)
                    for c in cand:
                        if c < 0 or S.vn[c] >= MAXR:
                            continue
                        seg3(sa, 0, tu, 0, pu - 1)
                        seg3(sa, 1, tu, pu + 1, Lu + 1)
                        seg3(sb, 0, tu, 0, 0)
                        seg3(sb, 1, tu, pu, pu)
                        seg3(sb, 2, tu, Lu + 1, Lu + 1)
                        hit = try_pair(A, P, W, S, sa, 2, sb, 3, tu, tn, c, ck, cv, clock + 1)
                        if not hit and 1 < pu < Lu:
                            seg3(sa, 0, tu, 0, pu - 1)
                            seg3(sa, 1, tu, Lu + 1, Lu + 1)
                            seg3(sb, 0, tu, 0, 0)
                            seg3(sb, 1, tu, pu, Lu + 1)
                            hit = try_pair(A, P, W, S, sa, 2, sb, 2, tu, tn, c, ck, cv, clock + 1)
                        if hit:
                            clock += 1
                            improved = True
                            break
        if trip_moves(A, P, W, S, kmax, ck, cv, clock + 1):
            clock += 1
            improved = True


@njit(cache=True)
def clear_sol(S):
    """Empty the current solution."""
    S.ln[:] = 0
    S.veh[:] = -1
    S.vn[:] = 0
    S.vc[:] = 0


@njit(cache=True)
def decode(A, P, W, S, tour, kmax, ck, cv):
    """Build a solution from a giant tour.

    The tour is split into trips (Prins, 2004) and the trips are then split into duties.
    """
    n = A.q.shape[0] - 1
    V = np.full(n + 1, 1e18)
    pr = np.zeros(n + 1, np.int64)
    V[0] = 0
    price = P[iCD] + P[iFIX] / P[iTW]
    cap = P[iBU] / (1 + P[iMU]) if P[iEV] > 0 else 1e18
    for i in range(n):
        q = 0.0
        d = 0.0
        t = 0.0
        w = 0.0
        last = 0
        for j in range(i + 1, n + 1):
            c = tour[j - 1]
            q += A.q[c]
            if q > 1.5 * P[iQ] and j > i + 1:
                break
            d += A.DT[last, c, 0]
            t += A.DT[last, c, 1] + A.s[c]
            w += A.q[c] * d
            last = c
            dd = d + A.DT[c, 0, 0]
            tt = t + A.DT[c, 0, 1]
            e = P[iA0] * dd + P[iA1] * w + P[iAUX] * tt + P[iIDLE]
            g = P[iCM] * dd + price * (tt + P[iTL]) + P[iUSE] * e
            if q > P[iQ] + EPS:
                g += W[0] * (q - P[iQ])
            if e > cap:
                g += W[1] * (1 + P[iMU]) * (e - cap)
            if V[i] + g < V[j]:
                V[j] = V[i] + g
                pr[j] = i
    clear_sol(S)
    cuts = np.empty(n + 2, np.int64)
    k = 0
    j = n
    while j > 0:
        cuts[k] = j
        k += 1
        j = pr[j]
    nt = k
    lim = S.ln.shape[0] - 2
    if nt > lim:
        nt = lim
    b = 0
    for t in range(nt):
        e_ = cuts[k - 1 - t] if t < nt - 1 else n
        L = e_ - b
        S.ln[t] = L
        for i in range(L):
            S.seq[t, i + 1] = tour[b + i]
        b = e_
        build_trip(A, P, S, t)
    # trips into duties
    R = min(int(P[iMAXR]), MAXR)
    K = min(kmax, nt)
    if K * R < nt:
        K = min(nt, (nt + R - 1) // R)
    C = np.full((nt + 1, R + 1), 1e18)
    qq = np.empty(R)
    dd_ = np.empty(R)
    tt_ = np.empty(R)
    ee = np.empty(R)
    for i in range(nt):
        for r in range(1, R + 1):
            if i + r > nt:
                break
            qq[r - 1] = S.tm[i + r - 1, 0]
            dd_[r - 1] = S.tm[i + r - 1, 1]
            tt_[r - 1] = S.tm[i + r - 1, 2]
            ee[r - 1] = S.tm[i + r - 1, 3]
            C[i, r] = duty_cost(P, W, r, qq, dd_, tt_, ee, ck, cv, 1e18)
    U = np.full((K + 1, nt + 1), 1e18)
    pu = np.zeros((K + 1, nt + 1), np.int64)
    U[0, 0] = 0
    for k_ in range(1, K + 1):
        for i in range(nt):
            if U[k_ - 1, i] > 1e17:
                continue
            for r in range(1, R + 1):
                if i + r > nt:
                    break
                c = U[k_ - 1, i] + C[i, r]
                if c < U[k_, i + r]:
                    U[k_, i + r] = c
                    pu[k_, i + r] = i
    kb = 1
    for k_ in range(1, K + 1):
        if U[k_, nt] < U[kb, nt]:
            kb = k_
    j = nt
    for k_ in range(kb, 0, -1):
        i = pu[k_, j]
        v = k_ - 1
        for t in range(i, j):
            S.vt[v, S.vn[v]] = t
            S.vn[v] += 1
            S.veh[t] = v
        recost(P, W, S, v, ck, cv)
        j = i


@njit(cache=True)
def excess(P, S):
    """Total payload, battery and time violations of the solution."""
    xq = 0.0
    xe = 0.0
    xt = 0.0
    cap = P[iBU] / (1 + P[iMU]) if P[iEV] > 0 else 1e18
    for v in range(S.vn.shape[0]):
        k = S.vn[v]
        if k == 0:
            continue
        if k > P[iMAXR]:
            xq += 1e6
            continue
        e = np.empty(k)
        T = np.empty(k)
        sT = 0.0
        for r in range(k):
            t = S.vt[v, r]
            xq += max(S.tm[t, 0] - P[iQ] - EPS, 0.0)
            e[r] = S.tm[t, 3]
            T[r] = S.tm[t, 2]
            sT += T[r]
            if P[iEV] > 0 and e[r] > cap + EPS:
                xe += e[r] - cap
                e[r] = cap
        D = sT + k * P[iTL]
        if P[iEV] > 0:
            es = np.sort(e)[::-1]
            run = 0.0
            worst = 0.0
            for r in range(k):
                run += es[r]
                worst = max(worst, run + P[iMU] * es[r])
            if worst > P[iBU] + EPS:
                if P[iDAY] > 0:
                    bo = np.empty(k, np.int64)
                    bl = np.empty(k)
                    _, D, _ = day_plan(P, 1e6, k, e, T, int(P[iGRID]), bo, bl, 1e18)
                else:
                    xe += worst - P[iBU]
        xt += max(D - P[iTW] - EPS, 0.0)
    return xq, xe, xt


@njit(cache=True)
def pack_night(h, k, TN):
    """Fewest chargers that restore all vehicles overnight.

    The result is exact for up to 12 vehicles.
    """
    if k == 0:
        return 0
    tot = h[:k].sum()
    lb = max(1, int(np.ceil(tot / TN - 1e-9)))
    o = np.argsort(-h[:k])
    load = np.zeros(k)
    m = 0
    for i in o:
        for b in range(k):
            if load[b] + h[i] <= TN + 1e-9:
                load[b] += h[i]
                m = max(m, b + 1)
                break
    if m <= lb or k > 12:
        return m
    for cap in range(lb, m):  # try to do better by depth-first search
        ch = np.zeros(k, np.int64) - 1
        ld = np.zeros(cap)
        i = 0
        while i >= 0:
            if i == k:
                return cap
            x = h[o[i]]
            if ch[i] >= 0:
                ld[ch[i]] -= x
            ch[i] += 1
            while ch[i] < cap and ld[ch[i]] + x > TN + 1e-9:
                ch[i] += 1
            if ch[i] >= cap:
                ch[i] = -1
                i -= 1
            else:
                ld[ch[i]] += x
                i += 1
    return m


@njit(cache=True)
def peak_overlap(a, b, m):
    """Largest number of overlapping intervals."""
    best = 0
    for i in range(m):
        c = 0
        for j in range(m):
            if a[j] <= a[i] + 1e-9 and a[i] < b[j] - 1e-9:
                c += 1
        best = max(best, c)
    return best


@njit(cache=True)
def finish(A, P, S, G, starts, orders, levels, dur):
    """Set the charging plans, start times and number of chargers of a complete solution."""
    K = 0
    MV = S.vn.shape[0]
    night = np.zeros(MV)
    ia = np.zeros((MV, MAXR))
    ib = np.zeros((MV, MAXR))
    ni = np.zeros(MV, np.int64)
    ids = np.zeros(MV, np.int64)
    prem = 0.0
    for v in range(MV):
        k = S.vn[v]
        starts[v] = 0
        dur[v] = 0
        if k == 0:
            continue
        ids[K] = v
        e = np.empty(k)
        T = np.empty(k)
        for r in range(k):
            t = S.vt[v, r]
            e[r] = S.tm[t, 3]
            T[r] = S.tm[t, 2]
        o = np.argsort(-e) if P[iEV] > 0 else np.arange(k)
        lv = np.empty(k)
        D = T.sum() + k * P[iTL]
        if P[iEV] > 0:
            run = 0.0
            worst = 0.0
            for r in range(k):
                lv[r] = P[iBU] - run
                run += e[o[r]]
                worst = max(worst, run + P[iMU] * e[o[r]])
            if worst > P[iBU] + EPS and P[iDAY] > 0:
                bo = np.empty(k, np.int64)
                _, D, g = day_plan(P, 1e6, k, e, T, G, bo, lv, 1e18)
                o = bo
                prem += P[iPREM] * g
                clock = P[iTL] + T[o[0]]
                for r in range(1, k):
                    a = lv[r - 1] - e[o[r - 1]]
                    w = P[iTL]
                    if lv[r] > a + 1e-9:
                        c = P[iTPL] + h_time(P, lv[r]) - h_time(P, a)
                        ia[K, ni[K]] = clock
                        ib[K, ni[K]] = clock + c
                        ni[K] += 1
                        w = max(w, c)
                    clock += w + T[o[r]]
            end = lv[k - 1] - e[o[k - 1]]
            night[K] = P[iTPL] + h_time(P, P[iBU]) - h_time(P, max(end, 0.0))
        dur[v] = D
        for r in range(k):
            orders[v, r] = o[r]
            if P[iEV] > 0:
                levels[v, r] = lv[r]
        K += 1
    nu = 0
    if P[iEV] > 0:
        nu = pack_night(night, K, P[iTN])
        tot = ni.sum()
        if tot > 0:
            # stagger the start times so that as few vehicles as possible charge at once
            step = 1.0 / 12
            fa = np.empty(tot)
            fb = np.empty(tot)
            st = np.zeros(K)
            pk = 99
            for sweep in range(4):
                for x in range(K):
                    if ni[x] == 0:
                        continue
                    slack = max(P[iTW] - dur[ids[x]], 0.0)
                    bestp = 99
                    bs = st[x]
                    bover = 1e18
                    m_ = int(slack / step + 1e-9)
                    for z in range(m_ + 2):
                        s0 = min(z * step, slack)
                        c = 0
                        for y in range(K):
                            sy = s0 if y == x else st[y]
                            for i in range(ni[y]):
                                fa[c] = sy + ia[y, i]
                                fb[c] = sy + ib[y, i]
                                c += 1
                        p = peak_overlap(fa, fb, c)
                        ov = 0.0
                        for i in range(c):
                            for j in range(i):
                                ov += max(0.0, min(fb[i], fb[j]) - max(fa[i], fa[j]))
                        if p < bestp or (p == bestp and ov < bover - 1e-9):
                            bestp = p
                            bs = s0
                            bover = ov
                    st[x] = bs
                    pk = bestp
                if pk <= 1:
                    break
            for x in range(K):
                starts[ids[x]] = st[x]
            nu = max(nu, pk)
    return K, nu, prem


@njit(cache=True)
def pen_total(S):
    """Penalised cost of all vehicles."""
    c = 0.0
    for v in range(S.vn.shape[0]):
        if S.vn[v] > 0:
            c += S.vc[v]
    return c


@njit(cache=True)
def store(A, S, tour, mark):
    """Save the solution as a giant tour with marks.

    Mark 1 ends a trip and mark 2 ends a duty.
    """
    k = 0
    for v in range(S.vn.shape[0]):
        for r in range(S.vn[v]):
            t = S.vt[v, r]
            for i in range(1, S.ln[t] + 1):
                tour[k] = S.seq[t, i]
                mark[k] = 0
                k += 1
            mark[k - 1] = 2 if r == S.vn[v] - 1 else 1
    return k


@njit(cache=True)
def restore(A, P, W, S, tour, mark, ck, cv):
    """Rebuild a solution from a giant tour with marks."""
    clear_sol(S)
    t = 0
    v = 0
    L = 0
    for k in range(tour.shape[0]):
        L += 1
        S.seq[t, L] = tour[k]
        if mark[k] > 0:
            S.ln[t] = L
            build_trip(A, P, S, t)
            S.veh[t] = v
            S.vt[v, S.vn[v]] = t
            S.vn[v] += 1
            if mark[k] == 2:
                recost(P, W, S, v, ck, cv)
                v += 1
            t += 1
            L = 0


@njit(cache=True)
def biased(pop, g, W, out):
    """Rank the individuals of a group by cost and diversity."""
    m = pop.size[g]
    c = np.empty(m)
    dv = np.empty(m)
    for i in range(m):
        c[i] = (
            pop.cost[g, i]
            + W[0] * pop.ex[g, i, 0]
            + W[1] * pop.ex[g, i, 1]
            + W[2] * pop.ex[g, i, 2]
        )
        row = np.sort(pop.dist[g, i, :m])
        k = min(5, m - 1)
        dv[i] = row[1 : k + 1].mean() if k > 0 else 1.0
    rc = np.empty(m)
    rd = np.empty(m)
    a = np.argsort(c)
    b = np.argsort(-dv)
    for r in range(m):
        rc[a[r]] = r / max(m - 1, 1)
        rd[b[r]] = r / max(m - 1, 1)
    for i in range(m):
        out[i] = rc[i] + (1 - min(4, m) / m) * rd[i]
    return a[0]


@njit(cache=True)
def remove_ind(pop, g, i):
    """Remove individual i from group g."""
    l = pop.size[g] - 1
    if i != l:
        pop.tour[g, i] = pop.tour[g, l]
        pop.mark[g, i] = pop.mark[g, l]
        pop.succ[g, i] = pop.succ[g, l]
        pop.cost[g, i] = pop.cost[g, l]
        pop.ex[g, i] = pop.ex[g, l]
        pop.dist[g, i, :l] = pop.dist[g, l, :l]
        pop.dist[g, :l, i] = pop.dist[g, :l, l]
        pop.dist[g, i, i] = 0
    pop.size[g] = l


@njit(cache=True)
def add_ind(A, P, W, S, pop):
    """Add the current solution to the feasible (0) or infeasible (1) group."""
    n = A.q.shape[0] - 1
    xq, xe, xt = excess(P, S)
    g = 0 if (xq + xe + xt) == 0 else 1
    i = pop.size[g]
    store(A, S, pop.tour[g, i], pop.mark[g, i])
    cost = pen_total(S)
    K = used_vehicles(S)
    better = False
    if g == 0:
        MV = S.vn.shape[0]
        if P[iEV] > 0 and P[iCHG] > 0:
            K, nu, _ = finish(
                A,
                P,
                S,
                int(P[iGRID]),
                np.zeros(MV),
                np.zeros((MV, MAXR), np.int64),
                np.zeros((MV, MAXR)),
                np.zeros(MV),
            )
            cost += P[iCHG] * nu
        pop.cost[g, i] = cost
        pop.ex[g, i] = 0
        if cost < pop.info[0] - 1e-6 and K <= P[iKMAX]:
            pop.info[0] = cost
            pop.info[1] = K
            better = True
            pop.best[0] = pop.tour[g, i]
            pop.best[1] = pop.mark[g, i]
    else:
        # cost without the penalties, which are added again with the current weights
        pop.ex[g, i, 0] = xq
        pop.ex[g, i, 1] = xe * (1 + P[iMU])
        pop.ex[g, i, 2] = xt
        pop.cost[g, i] = cost - W[0] * xq - W[1] * xe * (1 + P[iMU]) - W[2] * xt
    su = pop.succ[g, i]
    last = 0
    for k in range(n):
        c = pop.tour[g, i, k]
        if last > 0:
            su[last] = c
        last = c if pop.mark[g, i, k] == 0 else 0
        if last == 0:
            su[c] = 0
    for j in range(i):
        df = 0
        sj = pop.succ[g, j]
        for c in range(1, n + 1):
            if su[c] != sj[c]:
                df += 1
        pop.dist[g, i, j] = df / n
        pop.dist[g, j, i] = df / n
    pop.dist[g, i, i] = 0
    pop.size[g] = i + 1
    if pop.size[g] >= 65:
        bf = np.empty(65)
        while pop.size[g] > 25:
            m = pop.size[g]
            top = biased(pop, g, W, bf)
            w = -1
            wv = -1.0
            for z in range(m):
                if z == top:
                    continue
                clone = False
                for y in range(m):
                    if y != z and pop.dist[g, z, y] < 1e-9:
                        clone = True
                        break
                x = bf[z] + (100 if clone else 0)
                if x > wv:
                    wv = x
                    w = z
            remove_ind(pop, g, w)
    return g, better


@njit(cache=True)
def pick(pop, W, bf0, bf1):
    """Select a parent by binary tournament."""
    m0 = pop.size[0]
    m = m0 + pop.size[1]
    i = np.random.randint(0, m)
    j = np.random.randint(0, m)
    fi = bf0[i] if i < m0 else bf1[i - m0]
    fj = bf0[j] if j < m0 else bf1[j - m0]
    z = i if fi <= fj else j
    return (0, z) if z < m0 else (1, z - m0)


@njit(cache=True)
def crossover(a, b, child):
    """Order crossover of two giant tours."""
    n = a.shape[0]
    i = np.random.randint(0, n)
    j = np.random.randint(0, n)
    used = np.zeros(n + 1, np.bool_)
    k = i
    while True:
        child[k] = a[k]
        used[a[k]] = True
        if k == j:
            break
        k = (k + 1) % n
    p = (j + 1) % n
    for z in range(n):
        c = b[(j + 1 + z) % n]
        if not used[c]:
            child[p] = c
            p = (p + 1) % n


@njit(cache=True)
def remove_vehicle(A, P, W, S, S2, ck, cv):
    """Remove the vehicle with the shortest duty and reinsert its stops at least cost."""
    K = used_vehicles(S)
    if K < 2:
        return False
    n = A.q.shape[0] - 1
    v0 = -1
    b0 = 1e18
    for v in range(S.vn.shape[0]):
        if S.vn[v] > 0:
            T = 0.0
            for r in range(S.vn[v]):
                T += S.tm[S.vt[v, r], 2]
            if T < b0:
                b0 = T
                v0 = v
    lst = np.empty(n, np.int64)
    m = 0
    while S.vn[v0] > 0:
        t = S.vt[v0, 0]
        for i in range(1, S.ln[t] + 1):
            lst[m] = S.seq[t, i]
            m += 1
        drop_empty(S, t)
    S.vc[v0] = 0
    out = np.empty(4)
    z = np.zeros(4)
    sg = np.zeros((3, 3), np.int64)
    for x in np.random.permutation(m):
        u = lst[x]
        bc = 1e18
        bt = -1
        bp = 0
        bv = -1
        S.seq[S.seq.shape[0] - 1, 1] = u
        h = S.seq.shape[0] - 1  # helper row, never a real trip
        S.seq[h, 0] = 0
        S.F[h, 1, 0] = 0
        S.F[h, 1, 1] = A.s[u]
        S.F[h, 1, 2] = A.q[u]
        S.F[h, 1, 3] = 0
        for t in range(h):
            v = S.veh[t]
            if v < 0:
                continue
            for p in range(S.ln[t] + 1):
                seg3(sg, 0, t, 0, p)
                seg3(sg, 1, h, 1, 1)
                seg3(sg, 2, t, p + 1, S.ln[t] + 1)
                eval_segs(A, P, S, sg, 3, out)
                c = veh_cost(P, W, S, v, t, 1, out, -1, 1, z, 0, ck, cv, bc + S.vc[v]) - S.vc[v]
                if c < bc:
                    bc = c
                    bt = t
                    bp = p
                    bv = v
        tn = free_trip(S)
        if 0 <= tn < h:
            d = A.DT[0, u, 0] + A.DT[u, 0, 0]
            tt = A.DT[0, u, 1] + A.DT[u, 0, 1] + A.s[u]
            out[0] = A.q[u]
            out[1] = d
            out[2] = tt
            out[3] = P[iA0] * d + P[iA1] * A.q[u] * A.DT[0, u, 0] + P[iAUX] * tt + P[iIDLE]
            for v in range(S.vn.shape[0]):
                if v != v0 and 0 < S.vn[v] < MAXR:
                    c = (
                        veh_cost(P, W, S, v, -1, 1, z, -1, 1, out, 1, ck, cv, bc + S.vc[v])
                        - S.vc[v]
                    )
                    if c < bc:
                        bc = c
                        bt = tn
                        bp = 0
                        bv = v
        L = S.ln[bt] if S.veh[bt] >= 0 else 0
        for i in range(L, bp, -1):
            S.seq[bt, i + 1] = S.seq[bt, i]
        S.seq[bt, bp + 1] = u
        S.ln[bt] = L + 1
        if S.veh[bt] < 0:
            S.veh[bt] = bv
            S.vt[bv, S.vn[bv]] = bt
            S.vn[bv] += 1
        build_trip(A, P, S, bt)
        recost(P, W, S, bv, ck, cv)
    return True


@njit(cache=True)
def seed_rng(s):
    """Set the seed of the compiled random number generator."""
    np.random.seed(s)


@njit(cache=True)
def evolve(A, P, W, S, pop, ck, cv, nit, stat, kred):
    """Create nit offspring.

    The array stat holds the number of offspring (0), the violations since the last penalty update
    (1 to 3), and the offspring since that update (4) and since the last restart (5). With kred >= 1
    the offspring use at most kred vehicles.
    """
    n = A.q.shape[0] - 1
    child = np.empty(n, np.int64)
    bf0 = np.empty(70)
    bf1 = np.empty(70)
    kmax = int(P[iKMAX])
    if kred > 0:
        kmax = min(kmax, kred)
    for it in range(nit):
        if stat[5] < 100 or pop.size[0] + pop.size[1] < 4 or np.random.random() < min(0.3, 2.0 / n):
            child[:] = np.random.permutation(n) + 1
        else:
            biased(pop, 0, W, bf0) if pop.size[0] > 0 else 0
            biased(pop, 1, W, bf1) if pop.size[1] > 0 else 0
            g1, i1 = pick(pop, W, bf0, bf1)
            g2, i2 = pick(pop, W, bf0, bf1)
            crossover(pop.tour[g1, i1], pop.tour[g2, i2], child)
        if np.random.random() < 0.2:  # one offspring in five is built with strict limits
            W20 = W * 20
            ck[:] = 0
            decode(A, P, W20, S, child, kmax, ck, cv)
            local_search(A, P, W20, S, kmax, ck, cv)
            ck[:] = 0
            for v in range(S.vn.shape[0]):
                if S.vn[v] > 0:
                    recost(P, W, S, v, ck, cv)
        else:
            decode(A, P, W, S, child, kmax, ck, cv)
            local_search(A, P, W, S, kmax, ck, cv)
        g, better = add_ind(A, P, W, S, pop)
        x = excess(P, S)
        stat[0] += 1
        stat[4] += 1
        stat[5] += 1
        for z in range(3):
            if x[z] <= 0:
                stat[1 + z] += 1
        if g == 1 and np.random.random() < 0.5:
            W10 = W * 10
            ck[:] = 0
            for v in range(S.vn.shape[0]):
                if S.vn[v] > 0:
                    recost(P, W10, S, v, ck, cv)
            local_search(A, P, W10, S, kmax, ck, cv)
            ck[:] = 0
            y = excess(P, S)
            if y[0] + y[1] + y[2] == 0:
                for v in range(S.vn.shape[0]):
                    if S.vn[v] > 0:
                        recost(P, W, S, v, ck, cv)
                g, better = add_ind(A, P, W, S, pop)
        if (
            g == 0
            and P[iMAXR] > 1
            and (better or np.random.random() < 0.05)
            and used_vehicles(S) > 1
        ):
            K = used_vehicles(S)
            if remove_vehicle(A, P, W, S, S, ck, cv):
                local_search(A, P, W, S, K - 1, ck, cv)
                add_ind(A, P, W, S, pop)
        if stat[4] >= 100:
            for z in range(3):
                f = stat[1 + z] / stat[4]
                if f < 0.15:
                    W[z] = min(W[z] * 1.2, 1e7)
                elif f > 0.25:
                    W[z] = max(W[z] * 0.85, 0.1)
                stat[1 + z] = 0
            stat[4] = 0
            ck[:] = 0


def new_state(n, trips=None):
    """Allocate the working arrays for n delivery points."""
    m = min(40, n + 3) if trips is None else min(trips, n + 3)
    S = Sol(
        np.zeros((m, n + 3), np.int64),
        np.zeros(m, np.int64),
        np.zeros((m, n + 3, 4)),
        np.zeros((m, 4)),
        np.zeros(n + 1, np.int64),
        np.zeros(n + 1, np.int64),
        np.full(m, -1, np.int64),
        np.zeros((m, MAXR + 1), np.int64),
        np.zeros(m, np.int64),
        np.zeros(m),
        np.zeros(m, np.int64),
        np.zeros((m, 3)),
        np.zeros(4),
        np.zeros(4),
        np.zeros((5, 3), np.int64),
        np.zeros((5, 3), np.int64),
        np.zeros(n + 3, np.int64),
        np.zeros(n + 3, np.int64),
        np.zeros(MAXR + 2),
        np.zeros(MAXR + 2),
        np.zeros(MAXR + 2),
        np.zeros(MAXR + 2),
    )
    pop = Pop(
        np.zeros((2, 66, n), np.int64),
        np.zeros((2, 66, n), np.int64),
        np.zeros((2, 66, n + 1), np.int64),
        np.zeros((2, 66)),
        np.zeros((2, 66, 3)),
        np.zeros(2, np.int64),
        np.zeros((2, 66, 66)),
        np.zeros((2, n), np.int64),
        np.array([1e18, 0.0]),
    )
    return S, pop, np.zeros(1 << 15, np.uint64), np.zeros((1 << 15) + 64)


def neighbours(D, k=20):
    """The k nearest delivery points of each point."""
    n = D.shape[0] - 1
    M = np.minimum(D, D.T).astype(float).copy()
    np.fill_diagonal(M, 1e18)
    M[:, 0] = 1e18
    k = min(k, n - 1)
    nb = np.full((n + 1, max(k, 1)), -1, np.int64)
    for i in range(1, n + 1):
        nb[i, :k] = np.argsort(M[i], kind="stable")[:k]
    return nb


def search(prob, P, seed, seconds, max_iter=None):
    """Run the hybrid genetic search once and return the best solution found."""
    A = Dat(
        np.stack([prob["D"], prob["T"]], axis=2).copy(), prob["q"], prob["s"], neighbours(prob["D"])
    )
    n = len(prob["q"]) - 1
    S, pop, ck, cv = new_state(n, MAXT if P[iMAXR] < 2 else None)
    unit = P[iFIX] + P[iCD] * P[iTPAY]
    if P[iMAXR] < 2:  # distance-only benchmark
        unit = 5.0 * float(np.mean(prob["D"]))
    W = np.array(
        [
            unit / (0.1 * P[iQ]),
            unit / (0.1 * max(P[iBU], 1e-9)) if P[iEV] else 1.0,
            unit / (0.1 * P[iTW]),
        ]
    )
    stat = np.zeros(6)
    patience, last_gain = 2000 + 20 * n, 0  # offspring without improvement before a fresh start
    evolve(
        A, P, W, S, pop, ck, cv, 0, stat, 0
    )  # compiles or loads the engine before the clock starts
    seed_rng(seed)
    t0 = time.perf_counter()
    trace, restarts = [], 0
    chunk, best, blocks = 5, 1e18, 0
    while True:
        kred = 0
        # one block in four tries to serve the day with one vehicle fewer
        if P[iMAXR] > 1 and blocks % 4 == 3 and pop.info[0] < 1e17 and pop.info[1] > 1:
            kred = int(pop.info[1]) - 1
        nit = chunk if max_iter is None else min(chunk, max_iter - int(stat[0]))
        evolve(A, P, W, S, pop, ck, cv, nit, stat, kred)
        blocks += 1
        el = time.perf_counter() - t0
        if pop.info[0] < best - 1e-6:
            best = float(pop.info[0])
            trace.append((round(el, 3), int(stat[0]), round(best, 4)))
            last_gain = int(stat[0])
        elif stat[0] - last_gain > patience:
            pop.size[:] = 0
            stat[5] = 0
            last_gain = int(stat[0])
            restarts += 1
        if (max_iter is not None and stat[0] >= max_iter) or (max_iter is None and el >= seconds):
            break
    res = {
        "seed": seed,
        "iterations": int(stat[0]),
        "seconds": round(time.perf_counter() - t0, 2),
        "trace": trace,
        "restarts": restarts,
        "feasible": best < 1e17,
    }
    if not res["feasible"]:
        return res
    restore(A, P, W, S, pop.best[0], pop.best[1], ck, cv)
    MV = S.vn.shape[0]
    st, od, lv, du = (
        np.zeros(MV),
        np.zeros((MV, MAXR), np.int64),
        np.zeros((MV, MAXR)),
        np.zeros(MV),
    )
    K, nu, _ = finish(A, P, S, 400, st, od, lv, du)
    veh = []
    for v in range(MV):
        if S.vn[v] == 0:
            continue
        trips = [S.vt[v, od[v, r]] for r in range(S.vn[v])]
        veh.append(
            {
                "start": float(st[v]),
                "trips": [[int(x) for x in S.seq[t, 1 : S.ln[t] + 1]] for t in trips],
                "depart": [float(lv[v, r]) for r in range(S.vn[v])] if P[iEV] else [],
            }
        )
    res.update(vehicles=veh, chargers=int(nu), search_cost=best)
    return res


def vector(p, kmax=99, distance_only=False):
    """Parameter vector P of the compiled functions."""
    P = np.zeros(26)
    if distance_only:
        P[iQ] = p["Q"]
        P[iCM] = 1.0
        P[iTW] = 1e6
        P[iMAXR] = 1
        P[iKMAX] = 999
        P[iGRID] = 40
        P[iPW1] = P[iPW2] = 1.0
        return P
    P[iEV] = 1.0 if p["ev"] else 0.0
    P[iQ] = p["Q"]
    P[iA0] = p["u0"]
    P[iA1] = p["u1"]
    P[iAUX] = p["aux"]
    P[iIDLE] = p["idle"]
    P[iFIX] = p["F"] + p["bat"]
    P[iCD] = p["wage"]
    P[iTPAY] = p["Tpay"]
    P[iTW] = p["Tw"]
    P[iTL] = p["load"]
    P[iCM] = p["maint"]
    P[iMAXR] = MAXR
    P[iKMAX] = kmax
    P[iGRID] = 40
    P[iPW1] = P[iPW2] = 1.0
    if p["ev"]:
        P[iUSE] = (p["price"] + p["scc"] * p["phi"]) / p["eta"] + p["wear"]
        P[iPREM] = (p["price_day"] - p["price"]) / p["eta"]
        P[iBU] = p["Bu"]
        P[iMU] = p["mu"]
        P[iTPL] = p["plug"]
        P[iPW1] = p["p1"]
        P[iPW2] = p["p2"]
        P[iKINK] = p["kink"]
        P[iDAY] = 1.0 if p["day"] else 0.0
        P[iTN] = p["TN"]
        P[iCHG] = p["charger"]
    else:
        P[iUSE] = p["price"] + p["scc"] * p["phi"]
    return P


def solve(prob, s, extra, kmax, seed, seconds, max_iter=None):
    """Solve one problem and scenario and check the solution independently."""
    p = scenario(s, extra, prob["case"])
    r = search(prob, vector(p, kmax), seed, seconds, max_iter)
    r.update(problem=prob["name"], scenario=s, extra=extra)
    if r["feasible"]:
        r["check"] = check_solution(prob, p, r)
        r["agreement"] = r["check"]["total"] - r["search_cost"]
    return r


def solve_distance(D, q, Q, seed, seconds):
    """Solve a capacitated routing problem for distance only."""
    n = len(q) - 1
    prob = dict(D=D, T=np.zeros_like(D), q=q, s=np.zeros(n + 1))
    r = search(prob, vector(dict(Q=float(Q)), distance_only=True), seed, seconds)
    if r["feasible"]:
        routes = [t for v in r["vehicles"] for t in v["trips"]]
        if sorted(i for t in routes for i in t) != list(range(1, n + 1)) or any(
            q[t].sum() > Q + 1e-6 for t in routes
        ):
            raise CheckError("benchmark solution not valid")
        r["distance"] = float(sum(D[a, b] for t in routes for a, b in zip([0] + t, t + [0])))
        r["routes"] = len(routes)
    return r
