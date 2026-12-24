"""Independent check of a solution in plain Python.

The check does not share code with the search.
"""

import itertools


class CheckError(Exception):
    """Raised when a solution breaks a limit of the model."""

    pass


def charge_hours(p, b):
    """Charging time from the reserve level to battery level b."""
    lo = min(b, p["kink"])
    return lo / p["p1"] + max(b - p["kink"], 0.0) / p["p2"]


def trip_values(prob, p, stops):
    """Payload, distance, time and energy or fuel use of a trip, Equations (3) to (5)."""
    D, T, q, s = prob["D"], prob["T"], prob["q"], prob["s"]
    route = [0] + list(stops) + [0]
    load = sum(q[i] for i in stops)
    full = load
    dist = hours = use = 0.0
    for a, b in zip(route[:-1], route[1:]):
        dist += D[a, b]
        hours += T[a, b] + s[b]
        use += (p["u0"] + p["u1"] * load) * D[a, b]
        load -= q[b]
    if abs(load) > 1e-6:
        raise CheckError("load does not return to zero")
    use += p["aux"] * hours + p["idle"]
    return full, dist, hours, use


def fewest_chargers(hours, TN):
    """Fewest chargers that restore all vehicles overnight."""
    hours = sorted(hours, reverse=True)
    for m in range(1, len(hours) + 1):
        bins = [0.0] * m

        def place(i):
            """Assign vehicle i and all later vehicles to chargers."""
            if i == len(hours):
                return True
            seen = set()
            for b in range(m):
                if round(bins[b], 9) in seen:
                    continue
                seen.add(round(bins[b], 9))
                if bins[b] + hours[i] <= TN + 1e-6:
                    bins[b] += hours[i]
                    if place(i + 1):
                        return True
                    bins[b] -= hours[i]
            return False

        if place(0):
            return m
    raise CheckError("overnight charging does not fit")


def check_solution(prob, p, sol):
    """Test every limit of a solution and compute its cost from the lists of stops."""
    tol = 1e-6
    n = len(prob["q"]) - 1
    seen = sorted(i for v in sol["vehicles"] for t in v["trips"] for i in t)
    if seen != list(range(1, n + 1)):
        raise CheckError("a delivery point is missing or served twice")
    K = len(sol["vehicles"])
    c = dict(
        vehicle=p["F"] * K,
        labour=0.0,
        energy=0.0,
        maintenance=0.0,
        battery=p["bat"] * K,
        charger=0.0,
    )
    tot = dict(
        distance=0.0,
        drive_service=0.0,
        depot=0.0,
        paid=0.0,
        use=0.0,
        day_kwh=0.0,
        night_kwh=0.0,
        driving=0.0,
    )
    events, nights, trips_out, longest = [], [], [], 0.0
    ntrips = 0
    for k, v in enumerate(sol["vehicles"]):
        clock = v["start"]
        if clock < -tol:
            raise CheckError("start before the working day")
        level = p.get("Bu", 0.0)
        duty_use = 0.0
        for r, stops in enumerate(v["trips"]):
            load, dist, hours, use = trip_values(prob, p, stops)
            if load > p["Q"] + tol:
                raise CheckError(f"payload {load:.2f} kg above {p['Q']:.2f} kg")
            wait = p["load"]
            if p["ev"]:
                dep = v["depart"][r]
                if r == 0 and abs(dep - p["Bu"]) > tol:
                    raise CheckError("the vehicle does not start with a full battery")
                if dep < level - tol or dep > p["Bu"] + tol:
                    raise CheckError("battery level outside its limits")
                if dep > level + tol:
                    if not p["day"] or r == 0:
                        raise CheckError("daytime charging in a scenario without it")
                    h = p["plug"] + charge_hours(p, dep) - charge_hours(p, max(level, 0.0))
                    events.append((k, clock, clock + h, dep - level, level, dep))
                    tot["day_kwh"] += dep - level
                    wait = max(wait, h)
                    level = dep
                if (1 + p["mu"]) * use > level + tol:
                    raise CheckError("a trip needs more energy than the battery holds")
            tot["depot"] += wait
            clock += wait
            trips_out.append(
                dict(
                    vehicle=k + 1,
                    trip=r + 1,
                    start=clock,
                    end=clock + hours,
                    load=load,
                    distance=dist,
                    hours=hours,
                    use=use,
                    b_depart=level if p["ev"] else None,
                    b_return=level - use if p["ev"] else None,
                    wait=wait,
                    stops=list(stops),
                )
            )
            clock += hours
            level -= use
            duty_use += use
            tot["distance"] += dist
            tot["drive_service"] += hours
            tot["driving"] += hours - sum(prob["s"][i] for i in stops)
            tot["use"] += use
            ntrips += 1
        if clock > p["Tw"] + tol:
            raise CheckError(f"duty ends after {clock:.3f} hours")
        duty = clock - v["start"]
        longest = max(longest, duty)
        tot["paid"] += max(duty, p["Tpay"])
        if p["ev"]:
            nights.append(p["plug"] + charge_hours(p, p["Bu"]) - charge_hours(p, max(level, 0.0)))
            tot["night_kwh"] += p["Bu"] - level
    c["labour"] = p["wage"] * tot["paid"]
    c["maintenance"] = p["maint"] * tot["distance"]
    nu = 0
    if p["ev"]:
        if abs(tot["day_kwh"] + tot["night_kwh"] - tot["use"]) > 1e-5:
            raise CheckError("day and night energy do not add up")
        peak = 0
        for e in events:
            peak = max(peak, sum(1 for x in events if x[1] <= e[1] + 1e-9 and e[1] < x[2] - 1e-9))
        need = max(peak, fewest_chargers(nights, p["TN"]))
        nu = int(sol["chargers"])
        if nu < need:
            raise CheckError(f"{nu} chargers reported, {need} needed")
        c["energy"] = (p["price_day"] * tot["day_kwh"] + p["price"] * tot["night_kwh"]) / p["eta"]
        c["battery"] += p["wear"] * tot["use"]
        c["charger"] = p["charger"] * nu
        source = tot["use"] / p["eta"]
    else:
        c["energy"] = p["price"] * tot["use"]
        source = tot["use"]
    co2 = p["phi"] * source
    oc = sum(c.values())
    if min(c.values()) < 0:
        raise CheckError("negative cost component")
    return dict(
        components=c,
        operating=oc,
        carbon=p["scc"] * co2,
        total=oc + p["scc"] * co2,
        co2=co2,
        source=source,
        vehicles=K,
        chargers=nu,
        trips=ntrips,
        longest=longest,
        trips_list=trips_out,
        slack=p["Tw"] - longest,
        events=[list(e) for e in events],
        nights=nights,
        **tot,
    )


def reference_duty(p, trips, G=40):
    """Cost of one duty without chargers.

    Each trip is given by payload, distance, time and energy or fuel use.
    """
    base = p["F"] + p["bat"] + sum(p["maint"] * t[1] for t in trips)
    if not p["ev"]:
        base += sum((p["price"] + p["scc"] * p["phi"]) * t[3] for t in trips)
        D = sum(t[2] + p["load"] for t in trips)
        return base + p["wage"] * max(D, p["Tpay"]) if D <= p["Tw"] else None
    unit = (p["price"] + p["scc"] * p["phi"]) / p["eta"] + p["wear"]
    prem = (p["price_day"] - p["price"]) / p["eta"]
    base += sum(unit * t[3] for t in trips)
    best = None
    for o in itertools.permutations(trips):
        states = {p["Bu"]: p["load"] + o[0][2]}
        if (1 + p["mu"]) * o[0][3] > p["Bu"] + 1e-9:
            continue
        for a, b in zip(o[:-1], o[1:]):
            new = {}
            need = (1 + p["mu"]) * b[3]
            for lv, t in states.items():
                left = lv - a[3]
                options = [left]
                if p["day"]:
                    # level reached when loading ends
                    free = p["load"] - p["plug"]
                    h0 = charge_hours(p, max(left, 0.0))
                    lo, hi = max(left, 0.0), p["Bu"]
                    if charge_hours(p, hi) - h0 <= free:
                        lo = hi
                    else:
                        for _ in range(60):
                            mid = (lo + hi) / 2
                            if charge_hours(p, mid) - h0 <= free:
                                lo = mid
                            else:
                                hi = mid
                    options += [need, lo] + [p["Bu"] * i / G for i in range(1, G + 1)]
                for x in options:
                    if x < need - 1e-9 or x > p["Bu"] + 1e-9 or x < left - 1e-9:
                        continue
                    w = (
                        p["load"]
                        if x <= left + 1e-9
                        else max(
                            p["load"],
                            p["plug"] + charge_hours(p, x) - charge_hours(p, max(left, 0.0)),
                        )
                    )
                    y = round(x, 10)
                    if t + w + b[2] < new.get(y, 1e9):
                        new[y] = t + w + b[2]
            states = new
        used = sum(t[3] for t in o[:-1])
        for lv, t in states.items():
            if t <= p["Tw"] + 1e-9:
                c = p["wage"] * max(t, p["Tpay"]) + prem * max(lv - (p["Bu"] - used), 0.0)
                if best is None or c < best:
                    best = c
    return None if best is None else base + best
