"""Invented results for the tests of the report.

One generator makes 14 cases, one for each outcome that the report has to explain. All depots,
orders, prices and names are invented. The parts of every cost add up to the total, and every
total agrees with the routes and charging plans. The routes are not good or even possible on a
map. They only have the right form.
"""

import copy
import itertools
import random

OPTIONS = ["S1", "S2", "S3", "S4", "S5"]
SMALL_DEPOT = {
    "name": "Busy Friday",
    "currency": "EUR",
    "open_h": 8.0,
    "close_h": 18.0,
    "load_min": 20.0,
    "stop_min": 5.0,
    "extra_order_min": 1.0,
    "wage": 23.5,
    "min_paid_h": 6.0,
    "days": 300.0,
    "interest": 0.05,
    "fuel_price": 1.62,
    "fuel_factor": 3.24,
    "day_price": 0.26,
    "night_price": 0.19,
    "demand_month": 9.0,
    "grid": 0.35,
    "grid_other": [0.52, 0.61],
    "carbon_tonne": 90.0,
    "traffic": 1.0,
    "speed": None,
    "ice": {
        "name": "Conventional",
        "price": 23500.0,
        "life": 9.0,
        "payload": 820.0,
        "economy": 11.5,
        "maint": 0.062,
        "extra_full": 26.0,
        "idle_min": 3.0,
        "idle_lph": 0.9,
    },
    "ev": {
        "name": "Electric",
        "price": 31000.0,
        "life": 10.0,
        "payload": 760.0,
        "range": 118.0,
        "maint": 0.041,
        "extra_full": 37.0,
        "aux_kw": 0.2,
    },
    "battery": {
        "kwh": 21.0,
        "price_kwh": 240.0,
        "life": 10.0,
        "cycles": 2500.0,
        "reserve": 10.0,
        "margin": 10.0,
        "kg_per_kwh": 8.7,
        "step": 2.0,
        "largest": 63.0,
        "eta": 92.0,
        "dc_wear": 10.0,
    },
    "ac": {"kw": 7.4, "price": 1200.0, "life": 10.0},
    "dc": {"kw": 40.0, "price": 21000.0, "life": 10.0, "slow_at": 80.0, "tail_min": 16.0},
    "plug_min": 3.0,
    "coordinates": {},
    "source": "own",
    "times_from_speed": False,
}
SUGGESTED = {
    "kind": "suggested",
    "text": "",
    "label": "Reserve kept in the battery",
    "value": "10 %",
}
MORE_SUGGESTED = [
    ("Planning margin for each trip", "10 %"),
    ("Charging efficiency", "92 %"),
    ("Time to plug in and unplug", "3 min"),
    ("Extra mass of a larger battery", "8.7 kg/kWh"),
]


def merged(old, new):
    """A dictionary with some values replaced, also inside its inner dictionaries."""
    result = copy.deepcopy(old)
    for key, value in new.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merged(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def daily(price, life, inputs):
    """A price spread over the life with interest, per operating day."""
    i = inputs["interest"]
    return price * i * (1 + i) ** life / ((1 + i) ** life - 1) / inputs["days"]


def split(total, count, rng, spread=0.25):
    """Split a number into parts of a similar size."""
    parts = [1 + rng.uniform(-spread, spread) for _ in range(count)]
    return [total * p / sum(parts) for p in parts]


def make_option(s, spec, case, inputs, places, weights, rng):
    """One option with its plan. The specification gives vehicles, trips, distance and battery."""
    ev, bat = s != "S1", inputs["battery"]
    size = spec.get("battery", bat["kwh"])
    usable = size * (1 - bat["reserve"] / 100)
    trips = spec["trips"]
    trips = [trips] * spec["vehicles"] if isinstance(trips, int) else trips
    count, names = sum(trips), places[1:]
    kms = split(spec["distance"], count, rng, spec.get("spread", 0.2))
    borders = [
        round(sum(z))
        for z in itertools.accumulate(
            ([x] for x in split(len(names), count, rng, 0.12)), lambda a, b: [a[0] + b[0]]
        )
    ]
    borders[-1] = len(names)
    starts = [0] + borders[:-1]
    speed, load_h = case["speed_kmh"], inputs["load_min"] / 60
    if ev:
        per_km = bat["kwh"] / inputs["ev"]["range"] * spec.get("use", 1.0)
    else:
        per_km = 1 / inputs["ice"]["economy"]
    plan, n = [], 0
    sums = dict.fromkeys(
        ["driving_h", "service_h", "depot_h", "paid_h", "use", "day", "night"], 0.0
    )
    longest = 0.0
    kw = inputs["dc"]["kw"] if s == "S4" and inputs["dc"] else inputs["ac"]["kw"]
    for v, trip_count in enumerate(trips, 1):
        now = begin = inputs["open_h"]
        level, vehicle = usable, {"vehicle": v, "start_h": begin, "trips": [], "charging": []}
        for i in range(trip_count):
            stops = names[starts[n] : borders[n]]
            km = kms[n]
            use = km * per_km + (
                0.0 if ev else inputs["ice"]["idle_min"] / 60 * inputs["ice"]["idle_lph"]
            )
            wait = load_h
            if ev and i and s in ("S3", "S4") and level < use * 1.1:
                gain = min(usable - level, use * 1.25 - level)
                hours = inputs["plug_min"] / 60 + gain / (kw * bat["eta"] / 100)
                vehicle["charging"].append(
                    {
                        "from": now,
                        "to": now + hours,
                        "kwh": gain,
                        "before": level,
                        "after": level + gain,
                    }
                )
                level += gain
                sums["day"] += gain
                wait = max(wait, hours)
            assert not ev or level >= use, (s, "battery", level, use)
            drive = km / speed
            service = len(stops) * inputs["stop_min"] / 60
            trip = {
                "trip": i + 1,
                "load_from": now,
                "leave": now + wait,
                "back": now + wait + drive + service,
                "stops": stops,
                "kg": sum(weights[p] for p in stops),
                "km": km,
                "use": use,
                "battery_leave": level if ev else None,
                "battery_back": level - use if ev else None,
            }
            vehicle["trips"].append(trip)
            now, level = trip["back"], level - use
            sums["driving_h"] += drive
            sums["service_h"] += service
            sums["depot_h"] += wait
            sums["use"] += use
            n += 1
        assert now <= inputs["close_h"], (s, "closing time", now)
        longest = max(longest, now - begin)
        sums["paid_h"] += max(now - begin, inputs["min_paid_h"])
        if ev:
            vehicle["night_kwh"] = usable - level
            vehicle["night_h"] = inputs["plug_min"] / 60 + (usable - level) / (
                kw * bat["eta"] / 100
            )
            sums["night"] += usable - level
        plan.append(vehicle)
    drawn = sums["use"] / (bat["eta"] / 100) if ev else 0.0
    co2 = drawn * inputs["grid"] if ev else sums["use"] * inputs["fuel_factor"]
    chargers = spec.get("chargers", 1) if ev else 0
    parts = {
        "vehicles": 0.0,
        "drivers": sums["paid_h"] * inputs["wage"],
        "energy": sums["use"] * inputs["fuel_price"],
        "maintenance": spec["distance"] * inputs["ev" if ev else "ice"]["maint"],
        "battery": 0.0,
        "chargers": 0.0,
    }
    if ev:
        charger = inputs["dc"] if s == "S4" else inputs["ac"]
        parts["energy"] = (
            sums["day"] * inputs["day_price"] + sums["night"] * inputs["night_price"]
        ) / (bat["eta"] / 100)
        parts["battery"] = spec["vehicles"] * daily(bat["price_kwh"] * size, bat["life"], inputs)
        parts["battery"] += sums["use"] * bat["price_kwh"] / bat["cycles"]
        demand = charger["kw"] * inputs["demand_month"] * 12 / inputs["days"]
        parts["chargers"] = chargers * (daily(charger["price"], charger["life"], inputs) + demand)
    return {
        "status": "solved",
        "reason": "",
        "total": 0.0,
        "operating": 0.0,
        "carbon": co2 * inputs["carbon_tonne"] / 1000,
        "parts": parts,
        "vehicles": spec["vehicles"],
        "chargers": chargers,
        "charger_kw": kw if ev else 0.0,
        "battery_kwh": size if ev else 0.0,
        "investment": 0.0,
        "trips": count,
        "distance": sum(kms),
        "driving_h": sums["driving_h"],
        "service_h": sums["service_h"],
        "depot_h": sums["depot_h"],
        "paid_h": sums["paid_h"],
        "longest_h": longest,
        "use": sums["use"],
        "charged_day_kwh": sums["day"],
        "charged_night_kwh": sums["night"],
        "drawn_kwh": drawn,
        "co2": co2,
        "bound": None,
        "gap": None,
        "mean_total": 0.0,
        "runs_solved": case["runs"],
        "runs": case["runs"],
        "plan": plan,
        "usable_kwh": usable if ev else 0.0,
    }


def add_prices(s, option, inputs):
    """Costs that depend on the price of the vehicle, then the sums."""
    n, bat = option["vehicles"], inputs["battery"]
    if s == "S1":
        option["parts"]["vehicles"] = n * daily(
            inputs["ice"]["price"], inputs["ice"]["life"], inputs
        )
        option["investment"] = n * inputs["ice"]["price"]
    else:
        body = inputs["ev"]["price"] - bat["kwh"] * bat["price_kwh"]
        assert body > 0, "the electric vehicle costs less than its battery"
        option["parts"]["vehicles"] = n * daily(body, inputs["ev"]["life"], inputs)
        charger = inputs["dc"] if s == "S4" else inputs["ac"]
        price = inputs["ev"]["price"] + (option["battery_kwh"] - bat["kwh"]) * bat["price_kwh"]
        option["investment"] = n * price + option["chargers"] * charger["price"]
    option["operating"] = sum(option["parts"].values())
    option["total"] = option["operating"] + option["carbon"]


def make_tests(case, inputs, day, rng):
    """Results of the tests, from the cost groups of the day."""
    base = inputs["stop_min"]
    plans = [
        ("service", f"{x:g} min per stop", x)
        for x in case.get("service", [base - 1, base + 1, base + 2])
    ]
    plans += [("energy", f"Energy use {p:+.0f}%", float(p)) for p in (-20, -10, 10, 20)]
    if case.get("price_test"):
        plans.append(("prices", "Purchase subsidy", 1.0))
    rows = []
    for group, label, x in plans:
        options = {}
        for s, o in day.items():
            if o["status"] != "solved":
                options[s] = {"status": o["status"], "reason": o["reason"]}
                continue
            parts, n = dict(o["parts"]), o["vehicles"]
            if group == "service":
                parts["drivers"] *= 1 + (x / base - 1) * o["service_h"] / o["paid_h"]
            elif group == "energy" and s != "S1":
                parts["energy"] *= 1 + x / 100
                parts["battery"] *= 1 + 0.4 * x / 100
            elif group == "prices" and s != "S1":
                parts["vehicles"] *= 0.8
            more = case.get("more_vehicles", {}).get(label, {}).get(s, 0)
            for key in ("vehicles", "battery"):
                parts[key] *= (n + more) / n
            parts["drivers"] *= 1 + 0.05 * more
            operating = sum(parts.values()) * (1 + rng.uniform(0, 0.002) * (s in ("S3", "S4")))
            options[s] = {
                "status": "solved",
                "reason": "",
                "total": operating + o["carbon"],
                "operating": operating,
                "vehicles": n + more,
                "battery_kwh": o["battery_kwh"],
            }
        for later, first in case.get("same", {}).items():
            if first in options:
                options[later] = dict(options[first])
        key = f"{group}_{x:g}"
        rows.append({"key": key, "group": group, "label": label, "x": x, "options": options})
    return rows


def make_map(case, day, rng):
    """Differences for four order volumes and four distances."""
    sizes, distances = (
        case.get("sizes", [10, 20, 35, 50]),
        case.get("distances", [3.0, 6.0, 9.0, 12.0]),
    )
    electric = [s for s in OPTIONS[1:] if day[s]["status"] == "solved"]
    cells, shift = [], case.get("map_shift", 0.0)
    for size in sizes:
        for distance in distances:
            far = distance / distances[-1]
            many = size / sizes[-1]
            values = {
                "S2": -9 + 30 * max(far - 0.55, 0) / (0.3 + many) + rng.uniform(-1.5, 1.5),
                "S4": 48 - 38 * many - 14 * far + rng.uniform(-2, 2),
                "S5": -7 - 4 * far + 3 * (1 - many) + rng.uniform(-1.5, 1.5),
            }
            values["S3"] = min(values["S2"], values["S2"] * 0.6 + rng.uniform(-3, 3))
            for s in electric:
                middle, solved = values[s] + shift, 5
                if s == "S2" and far == 1 and many == 1:
                    solved = 2
                spread = rng.uniform(0.4, 2.2)
                cells.append(
                    {
                        "size": size,
                        "distance": distance,
                        "option": s,
                        "median": middle if solved >= 3 else None,
                        "lowest": middle - spread,
                        "highest": middle + 0.8 * spread,
                        "groups_solved": solved,
                        "groups_cheapest": 0,
                        "vehicles": max(
                            1, round(size * (1.2 if s == "S2" and far > 0.6 else 1) / 16)
                        ),
                        "battery_kwh": day[s]["battery_kwh"],
                    }
                )
            here = [c for c in cells if c["size"] == size and c["distance"] == distance]
            medians = [c for c in here if c["median"] is not None]
            best = min(medians, key=lambda c: c["median"])
            if best["median"] < 0:
                best["groups_cheapest"] = 4
    return {"sizes": sizes, "distances": distances, "groups": 5, "cells": cells}


def make_curve(day, inputs):
    """Vehicles and total cost for battery sizes from the standard size to above that of S5."""
    if day["S5"]["status"] != "solved" or day["S2"]["status"] not in ("solved", "not possible"):
        return []
    five, two, step = day["S5"], day["S2"], inputs["battery"]["step"]
    last, rows = five["battery_kwh"] + 3 * step, []
    size = inputs["battery"]["kwh"]
    per_kwh = five["vehicles"] * daily(
        inputs["battery"]["price_kwh"], inputs["battery"]["life"], inputs
    )
    start = two if two["status"] == "solved" else five
    while size <= last + 1e-6:
        if size < five["battery_kwh"] - 1e-6:
            extra = start["vehicles"] - (0 if start is two else -1)
            low = five["total"] * 1.04 if start is five else two["total"]
            rows.append(
                {
                    "battery_kwh": size,
                    "vehicles": extra,
                    "total": low + (size - rows[0]["battery_kwh"] if rows else 0) * per_kwh,
                }
            )
        else:
            more = (size - five["battery_kwh"]) * per_kwh
            rows.append(
                {"battery_kwh": size, "vehicles": five["vehicles"], "total": five["total"] + more}
            )
        size = round(size + step, 6)
    return rows


def crossing(day):
    """Break-even grid factors of the possible electric options."""
    return {
        s: day["S1"]["co2"] / o["drawn_kwh"]
        for s, o in day.items()
        if s != "S1" and o["status"] == "solved"
    }


def make_values(inputs, day):
    """Values that the program calculates from the inputs, with an explanation."""
    money, bat = inputs["currency"], inputs["battery"]
    body = inputs["ev"]["price"] - bat["kwh"] * bat["price_kwh"]
    per_year = "Price, spread over its life with interest"
    return [
        [
            "Conventional vehicle per day",
            daily(inputs["ice"]["price"], inputs["ice"]["life"], inputs),
            f"{money}/day",
            per_year,
        ],
        [
            "Electric vehicle per day",
            daily(body, inputs["ev"]["life"], inputs),
            f"{money}/day",
            "Price without battery, spread over its life with interest",
        ],
        [
            "Battery per day",
            daily(bat["kwh"] * bat["price_kwh"], bat["life"], inputs),
            f"{money}/day",
            "Battery price x capacity, spread over its life with interest",
        ],
        [
            "Battery wear",
            bat["price_kwh"] / bat["cycles"],
            f"{money}/kWh",
            "Battery price per kWh divided by the full cycles",
        ],
        [
            "AC charger per day",
            daily(inputs["ac"]["price"], inputs["ac"]["life"], inputs),
            f"{money}/day",
            per_year,
        ],
        [
            "Demand charge per day",
            inputs["demand_month"] * 12 / inputs["days"],
            f"{money}/kW/day",
            "Monthly charge x 12 / operating days",
        ],
        [
            "Fuel use, empty vehicle",
            0.94 / inputs["ice"]["economy"],
            "L/km",
            "Fuel economy, split into empty vehicle and load",
        ],
        [
            "Fuel use, load",
            0.12 / inputs["ice"]["economy"] / inputs["ice"]["payload"],
            "L/km/kg",
            "Fuel economy, split into empty vehicle and load",
        ],
        [
            "Energy use, empty vehicle",
            0.9 * bat["kwh"] / inputs["ev"]["range"],
            "kWh/km",
            "Battery / range, less electronics, split into empty vehicle and load",
        ],
        [
            "Energy use, load",
            0.2 * bat["kwh"] / inputs["ev"]["range"] / inputs["ev"]["payload"],
            "kWh/km/kg",
            "Battery / range, less electronics, split into empty vehicle and load",
        ],
        [
            "Usable battery energy",
            bat["kwh"] * (1 - bat["reserve"] / 100),
            "kWh",
            "Battery capacity less the reserve",
        ],
        [
            "Time for overnight charging",
            24 - inputs["close_h"] + inputs["open_h"],
            "h",
            "24 h less the opening hours",
        ],
    ]


def make_lists(day, source):
    """Short versions of the complete lists for the data folder. With distances from Google Maps
    there are no trips and no charging."""
    runs = [["run", "option", "seed", "total_cost"]]
    trips = [["run", "vehicle", "trip", "stops", "distance_km"]]
    for s, o in day.items():
        if o["status"] == "solved":
            runs += [[f"day_{s}_{i}", s, i, o["total"] * (1 + 0.002 * i)] for i in range(3)]
            for v in o["plan"]:
                trips += [
                    [f"day_{s}_0", v["vehicle"], t["trip"], " ".join(t["stops"]), t["km"]]
                    for t in v["trips"]
                ]
    lists = {"runs": runs, "bounds": [], "battery_search": []}
    return lists if source == "Google Maps" else lists | {"trips": trips, "charging": []}


OUT = {"status": "not possible"}
LEFT = {
    "status": "no charger entered",
    "reason": "No DC charger is entered, so fast charging is left out.",
}
CASES = {
    # A complete study. The larger battery wins against every other option except daytime charging.
    "electric_proven": {
        "stops": 96,
        "orders": 118,
        "speed_kmh": 25.0,
        "ratio": 0.938,
        "level": 3,
        "price_test": True,
        "options": {
            "S1": {"vehicles": 2, "trips": 2, "distance": 206.0},
            "S2": {"vehicles": 3, "trips": [2, 1, 1], "distance": 211.0},
            "S3": {"vehicles": 2, "trips": 2, "distance": 213.0, "chargers": 2},
            "S4": {"vehicles": 2, "trips": 2, "distance": 209.0},
            "S5": {"vehicles": 2, "trips": 2, "distance": 208.0, "battery": 25.0},
        },
        "inputs": {"stop_min": 5.5, "wage": 21.0, "fuel_price": 1.86, "ice": {"price": 28500.0}},
        "gaps": {"S1": 2.1, "S2": 1.6, "S3": 6.9, "S4": 1.9, "S5": 1.4},
        "titles": {
            1: "The electric fleet costs 6.2% less per day",
            5: "The emissions of the electric fleet are",
            6: "lowest total cost on this day and in all 8 tests",
        },
        "lines": ["The lower bound proves that every conventional plan has a higher total cost."],
    },
    "electric_not_proven": {
        "stops": 120,
        "orders": 120,
        "speed_kmh": 25.0,
        "ratio": 0.972,
        "level": 1,
        "runs": 3,
        "inputs": {
            "name": "Depot North & West <test>",
            "currency": "USD",
            "open_h": 7.0,
            "close_h": 19.0,
            "grid_other": [],
            "source": "openrouteservice",
            "stop_min": 4.0,
            "wage": 31.0,
            "ice": {"name": "Van 2.0", "price": 38000.0},
            "ev": {"name": "E-Van", "price": 45000.0},
        },
        "options": {
            "S1": {"vehicles": 2, "trips": 2, "distance": 226.0},
            "S2": {"vehicles": 3, "trips": [1, 2, 1], "distance": 229.0},
            "S3": {"vehicles": 2, "trips": 2, "distance": 229.0, "chargers": 2},
            "S4": {"vehicles": 2, "trips": 2, "distance": 231.0},
            "S5": {"vehicles": 2, "trips": 2, "distance": 235.0, "battery": 27.0},
        },
        "gaps": {"S1": 5.5, "S2": 4.8, "S3": 8.0, "S4": 7.0, "S5": 4.2},
        "titles": {1: "The electric fleet costs 2.8% less per day"},
        "lines": [
            "because a conventional plan with an equal or lower cost may exist."
        ],
    },
    "about_the_same": {
        "stops": 104,
        "orders": 121,
        "speed_kmh": 25.0,
        "ratio": 1.004,
        "level": 2,
        "inputs": {"name": "Tuesday", "currency": "GBP"},
        "options": {
            "S1": {"vehicles": 2, "trips": 1, "distance": 131.0},
            "S2": {"vehicles": 2, "trips": 1, "distance": 134.0},
            "S3": {"vehicles": 2, "trips": 1, "distance": 134.0},
            "S4": {"vehicles": 2, "trips": 1, "distance": 134.0},
            "S5": {"vehicles": 2, "trips": 1, "distance": 134.0},
        },
        "same": {"S3": "S2", "S5": "S2"},
        "gaps": {"S1": 2.0, "S2": 2.5, "S3": 3.1, "S4": 2.0, "S5": 2.5},
        "titles": {1: "The electric and the conventional fleet have a similar total cost per day"},
        "lines": [
            "The costs are similar only if the carbon cost is included.",
            "The difference is too small to identify a fleet with a lower cost.",
        ],
    },
    # A currency without decimals and no carbon price, so total cost and operating cost are equal.
    "conventional_cheaper": {
        "stops": 132,
        "orders": 188,
        "speed_kmh": 22.0,
        "ratio": 1.117,
        "level": 2,
        "inputs": {
            "name": "Rainy Monday",
            "currency": "JPY",
            "usd_rate": 150.0,
            "wage": 2350.0,
            "fuel_price": 172.0,
            "day_price": 27.0,
            "night_price": 19.0,
            "demand_month": 1650.0,
            "carbon_tonne": 0.0,
            "stop_min": 4.0,
            "ice": {"price": 2150000.0, "maint": 6.2},
            "ev": {"price": 4100000.0, "maint": 4.0, "range": 78.0},
            "battery": {"price_kwh": 38000.0},
            "ac": {"price": 210000.0},
            "dc": {"price": 3400000.0},
        },
        "options": {
            "S1": {"vehicles": 2, "trips": 2, "distance": 148.0},
            "S2": {"vehicles": 3, "trips": 1, "distance": 157.0},
            "S3": {"vehicles": 2, "trips": 2, "distance": 153.0, "chargers": 1},
            "S4": {"vehicles": 2, "trips": 2, "distance": 153.0},
            "S5": {"vehicles": 2, "trips": 2, "distance": 151.0, "battery": 27.0},
        },
        "gaps": {"S1": 1.2, "S2": 2.0, "S3": 4.0, "S4": 2.0, "S5": 1.8},
        "titles": {1: "The conventional fleet has the lower total cost per day. The electric fleet costs 11.7% more"},
        "lines": ["every plan of the evaluated electric options has a higher total cost."],
    },
    "carbon_decides": {
        "stops": 84,
        "orders": 84,
        "speed_kmh": 22.0,
        "ratio": 0.982,
        "more_vehicles": {"Energy use +20%": {"S3": 1}},
        "level": 3,
        "map_shift": 4.0,
        "inputs": {
            "name": "Second Saturday",
            "currency": "INR",
            "usd_rate": 85.0,
            "wage": 145.0,
            "fuel_price": 92.0,
            "day_price": 9.5,
            "night_price": 7.8,
            "demand_month": 420.0,
            "carbon_tonne": 9000.0,
            "grid": 0.42,
            "grid_other": [0.71],
            "source": "Google Maps",
            "ice": {"price": 610000.0, "maint": 1.9},
            "ev": {"price": 900000.0, "maint": 1.2},
            "battery": {"price_kwh": 11800.0},
            "ac": {"price": 42000.0},
            "dc": {"price": 990000.0},
        },
        "options": {
            "S1": {"vehicles": 2, "trips": 2, "distance": 190.0},
            "S2": {"vehicles": 3, "trips": [1, 1, 1], "distance": 193.0},
            "S3": {"vehicles": 2, "trips": 2, "distance": 204.0, "spread": 0.05, "use": 1.1},
            "S4": {"vehicles": 2, "trips": 2, "distance": 204.0, "spread": 0.05, "use": 1.1},
            "S5": {"vehicles": 2, "trips": 2, "distance": 191.0, "battery": 29.0},
        },
        "gaps": {"S1": 1.4, "S2": 1.1, "S3": 1.3, "S4": 1.0, "S5": 1.1},
        "titles": {
            1: "only because of the carbon price",
            4: "Charging between trips is not required",
            6: "The electric fleet has the lower total cost in 5 of 7 tests, both fleets are similar in 2",
        },
        "lines": [
            "every conventional plan has a higher total cost, including the carbon cost.",
            "All results include the carbon cost. Without it, the cost of the electric fleet is higher in all 7 tests.",
        ],
    },
    # Letters outside Western European, so the whole report uses another font.
    "equal_plans": {
        "stops": 78,
        "orders": 85,
        "speed_kmh": 21.0,
        "ratio": 0.955,
        "level": 2,
        "more_vehicles": {"7 min per stop": {"S5": -1}},
        "inputs": {
            "name": "\u0141\u00f3d\u017a, \u015broda przed \u015bwi\u0119tami",
            "currency": "PLN",
            "usd_rate": 3.9,
            "wage": 52.0,
            "fuel_price": 6.4,
            "day_price": 1.15,
            "night_price": 0.82,
            "demand_month": 31.0,
            "grid": 0.68,
            "grid_other": [0.79],
            "carbon_tonne": 380.0,
            "ice": {"name": "Spalinowy", "price": 98000.0},
            "ev": {"name": "Elektryczny", "price": 139000.0},
            "battery": {"price_kwh": 1050.0},
            "ac": {"price": 5200.0},
            "dc": {"price": 88000.0},
        },
        "options": {
            "S1": {"vehicles": 2, "trips": [2, 1], "distance": 139.0},
            "S2": {"vehicles": 2, "trips": [2, 1], "distance": 142.0},
            "S3": {"vehicles": 2, "trips": [2, 1], "distance": 142.0},
            "S4": {"vehicles": 2, "trips": [2, 1], "distance": 142.0},
            "S5": {"vehicles": 2, "trips": [2, 1], "distance": 142.0, "battery": 23.0},
        },
        "same": {"S3": "S2"},
        "gaps": {"S1": 1.8, "S2": 1.5, "S3": 7.0, "S4": 1.2, "S5": 4.6},
        "titles": {
            1: "The electric fleet costs 4.5% less per day",
            6: "but another electric option has the lowest total cost in 1 of them",
        },
        "lines": ["Another electric option may reach an equally low cost, namely larger battery."],
    },
    # Customers beyond the range. No DC charger. Only daytime charging and the larger battery work.
    "one_not_possible": {
        "stops": 77,
        "orders": 77,
        "speed_kmh": 38.0,
        "ratio": 0.94,
        "level": 3,
        "sizes": [12, 30, 77],
        "distances": [4.5, 9.0, 13.5, 18.0],
        "inputs": {
            "name": "Long routes to the coast and to the villages in the hills",
            "currency": "ZAR",
            "wage": 92.0,
            "fuel_price": 21.5,
            "day_price": 2.9,
            "night_price": 1.6,
            "demand_month": 160.0,
            "carbon_tonne": 236.0,
            "grid": 0.93,
            "grid_other": [],
            "dc": None,
            "ice": {"price": 330000.0, "maint": 0.9},
            "ev": {"price": 520000.0, "maint": 0.6},
            "battery": {"price_kwh": 4100.0},
            "ac": {"price": 21000.0},
        },
        "options": {
            "S1": {"vehicles": 2, "trips": 2, "distance": 262.0},
            "S2": dict(
                OUT, reason="3 delivery points are farther away than one battery charge allows"
            ),
            "S3": dict(
                OUT, reason="3 delivery points are farther away than one battery charge allows"
            ),
            "S4": LEFT,
            "S5": {"vehicles": 2, "trips": [2, 1], "distance": 246.0, "battery": 37.0},
        },
        "gaps": {"S1": 3.0, "S5": 2.2},
        "titles": {1: "The electric fleet costs 6.0% less per day"},
        "lines": ["The lower bound proves that every conventional plan has a higher total cost."],
    },
    "no_electric_option": {
        "stops": 24,
        "orders": 31,
        "speed_kmh": 41.0,
        "level": 2,
        "inputs": {
            "name": "Hill country",
            "currency": "LKR",
            "usd_rate": 300.0,
            "wage": 350.0,
            "fuel_price": 130.0,
            "day_price": 24.0,
            "night_price": 19.5,
            "demand_month": 1250.0,
            "carbon_tonne": 30000.0,
            "source": "Google Maps",
            "ice": {"price": 2900000.0, "maint": 1.8},
            "ev": {"price": 2150000.0},
            "battery": {"price_kwh": 58000.0, "kwh": 13.0, "largest": 39.0},
        },
        "options": {
            "S1": {"vehicles": 1, "trips": 2, "distance": 238.0},
            "S2": dict(
                OUT, reason="9 delivery points are farther away than one battery charge allows"
            ),
            "S3": dict(
                OUT, reason="9 delivery points are farther away than one battery charge allows"
            ),
            "S4": dict(
                OUT, reason="9 delivery points are farther away than one battery charge allows"
            ),
            "S5": {"status": "not reached", "reason": "No battery up to 39.0 kWh is large enough"},
        },
        "gaps": {"S1": 0.9},
        "titles": {1: "No electric option is feasible for this day"},
        "lines": ["The operating cost per day, excluding the carbon cost, is 7,456 LKR (conventional)."],
    },
    # One vehicle, one trip, a day of six hours and costs of about 40 EUR.
    "no_larger_battery": {
        "stops": 23,
        "orders": 47,
        "speed_kmh": 14.0,
        "ratio": 0.905,
        "level": 2,
        "inputs": {
            "name": "Small shop",
            "currency": "EUR",
            "open_h": 9.5,
            "close_h": 15.5,
            "wage": 7.4,
            "min_paid_h": 0.0,
            "load_min": 10.0,
            "stop_min": 7.0,
            "carbon_tonne": 0.0,
            "demand_month": 0.0,
            "ice": {"price": 16500.0},
            "ev": {"price": 14000.0},
            "battery": {"kwh": 8.5, "step": 0.7, "largest": 25.5},
            "ac": {"kw": 2.3, "price": 350.0},
        },
        "options": {
            "S1": {"vehicles": 1, "trips": 1, "distance": 31.0},
            "S2": {"vehicles": 1, "trips": 1, "distance": 31.4},
            "S3": {"vehicles": 1, "trips": 1, "distance": 31.4},
            "S4": {"vehicles": 1, "trips": 1, "distance": 31.4},
            "S5": {"vehicles": 1, "trips": 1, "distance": 31.4},
        },
        "same": {"S3": "S2", "S5": "S2"},
        "gaps": {"S1": 0.0, "S2": 0.0, "S3": 0.4, "S4": 0.0, "S5": 0.0},
        "titles": {
            1: "The electric fleet costs 9.5% less per day",
            3: "1 electric vehicle with a battery of 8.5 kWh, and 1 charger of 2.3 kW",
        },
        "lines": ["The lower bound proves that every conventional plan has a higher total cost."],
    },
    # A working day of 18 hours with many short trips.
    "battery_not_reached": {
        "stops": 118,
        "orders": 151,
        "speed_kmh": 22.0,
        "ratio": 0.963,
        "level": 2,
        "inputs": {
            "name": "Night shift",
            "currency": "CHF",
            "open_h": 5.0,
            "close_h": 23.0,
            "stop_min": 6.0,
            "wage": 34.0,
            "min_paid_h": 8.5,
            "fuel_price": 1.92,
            "carbon_tonne": 120.0,
            "grid": 0.11,
            "grid_other": [0.13, 0.44],
        },
        "options": {
            "S1": {"vehicles": 2, "trips": [5, 5], "distance": 312.0},
            "S2": {"vehicles": 4, "trips": [2, 3, 2, 2], "distance": 281.0, "chargers": 2},
            "S3": {"vehicles": 2, "trips": [5, 5], "distance": 291.0, "chargers": 2},
            "S4": {"vehicles": 2, "trips": [5, 5], "distance": 291.0},
            "S5": {
                "status": "not reached",
                "reason": "No battery up to 63 kWh does the work with 2 vehicles",
            },
        },
        "gaps": {"S1": 2.6, "S2": 2.4, "S3": None, "S4": 1.4},
        "titles": {
            1: "The electric fleet costs 3.7% less per day",
            4: "All electric vehicles charge between trips",
        },
        "lines": ["The lower bound proves that every conventional plan has a higher total cost."],
    },
    "higher_emissions": {
        "stops": 50,
        "orders": 65,
        "speed_kmh": 28.0,
        "ratio": 0.946,
        "level": 3,
        "map_shift": -14.0,
        "sizes": [15, 40],
        "distances": [5.0, 10.0],
        "inputs": {
            "name": "Coal region",
            "currency": "AUD",
            "wage": 30.0,
            "fuel_price": 2.45,
            "day_price": 0.31,
            "night_price": 0.17,
            "grid": 1.62,
            "grid_other": [1.05],
            "carbon_tonne": 25.0,
        },
        "options": {
            "S1": {"vehicles": 1, "trips": 2, "distance": 118.0},
            "S2": {"vehicles": 2, "trips": 1, "distance": 126.0},
            "S3": {"vehicles": 2, "trips": 1, "distance": 126.0},
            "S4": {"status": "not asked", "reason": ""},
            "S5": {"vehicles": 1, "trips": 2, "distance": 121.0, "battery": 27.0},
        },
        "same": {"S3": "S2"},
        "gaps": {"S1": 1.0, "S2": 1.0, "S3": 1.0, "S5": 1.2},
        "titles": {1: "The electric fleet costs 5.4% less per day", 5: "The emissions of the electric fleet are"},
        "lines": ["The lower bound proves that every conventional plan has a higher total cost."],
    },
    "test_changes_answer": {
        "stops": 110,
        "orders": 120,
        "speed_kmh": 24.0,
        "ratio": 0.978,
        "level": 2,
        "price_test": True,
        "more_vehicles": {"Energy use +20%": {"S5": 1, "S3": 1}, "7 min per stop": {"S5": 1}},
        "inputs": {
            "name": "Winter day",
            "currency": "SEK",
            "wage": 265.0,
            "fuel_price": 17.9,
            "day_price": 2.2,
            "night_price": 1.1,
            "demand_month": 95.0,
            "grid": 0.03,
            "grid_other": [0.41],
            "carbon_tonne": 1300.0,
            "ice": {"price": 262000.0, "maint": 0.7},
            "ev": {"price": 361000.0, "maint": 0.45, "range": 96.0},
            "battery": {"price_kwh": 2700.0},
            "ac": {"price": 13500.0},
            "dc": {"price": 236000.0},
        },
        "options": {
            "S1": {"vehicles": 2, "trips": 2, "distance": 171.0},
            "S2": {"vehicles": 3, "trips": 1, "distance": 178.0},
            "S3": {"vehicles": 2, "trips": 2, "distance": 181.0},
            "S4": {"vehicles": 2, "trips": 2, "distance": 181.0},
            "S5": {"vehicles": 2, "trips": 2, "distance": 172.0, "battery": 25.0},
        },
        "gaps": {"S1": 1.5, "S2": 1.5, "S3": 5.0, "S4": 1.5, "S5": 1.5},
        "titles": {
            1: "The electric fleet costs 2.2% less per day",
            6: "the conventional fleet in 2 (7 min per stop and energy use +20%)",
        },
        "lines": ["The lower bound proves that every conventional plan has a higher total cost."],
    },
    "forty_vehicles": {
        "stops": 640,
        "orders": 710,
        "speed_kmh": 26.0,
        "ratio": 0.887,
        "level": 2,
        "inputs": {
            "name": "City centre and all suburbs",
            "currency": "KRW",
            "stop_min": 11.0,
            "wage": 15800.0,
            "fuel_price": 1540.0,
            "day_price": 168.0,
            "night_price": 92.0,
            "demand_month": 7220.0,
            "carbon_tonne": 9200.0,
            "source": "openrouteservice",
            "ice": {"price": 24600000.0, "maint": 62.0},
            "ev": {"price": 41000000.0, "maint": 38.0},
            "battery": {"price_kwh": 330000.0},
            "ac": {"price": 1700000.0},
            "dc": {"price": 28000000.0},
        },
        "options": {
            "S1": {"vehicles": 37, "trips": 2, "distance": 4015.0},
            "S2": {"vehicles": 40, "trips": 1, "distance": 3420.0, "chargers": 9},
            "S3": {"vehicles": 38, "trips": 2, "distance": 4075.0, "chargers": 11},
            "S4": {"vehicles": 38, "trips": 2, "distance": 4080.0, "chargers": 4},
            "S5": {"vehicles": 37, "trips": 2, "distance": 4160.0, "battery": 31.0, "chargers": 10},
        },
        "gaps": {"S1": 3.4, "S2": 2.9, "S3": 9.0, "S4": 4.0, "S5": 3.0},
        "titles": {1: "The electric fleet costs 11.3% less per day"},
        "lines": ["The lower bound proves that every conventional plan has a higher total cost."],
    },
    # Only two options were asked for and the run was stopped after the first stage.
    "stopped_early": {
        "stops": 95,
        "orders": 95,
        "speed_kmh": 21.0,
        "ratio": 0.945,
        "level": 3,
        "stages": ["day"],
        "inputs": {"name": "Half a run, US$ prices", "currency": "US$", "grid_other": []},
        "options": {
            "S1": {"vehicles": 2, "trips": 1, "distance": 142.0},
            "S2": {"vehicles": 2, "trips": 1, "distance": 143.0},
            "S3": {"status": "not asked", "reason": ""},
            "S4": {"status": "not asked", "reason": ""},
            "S5": {"status": "not asked", "reason": ""},
        },
        "gaps": {"S1": None, "S2": 1.0},
        "titles": {1: "The electric fleet costs 5.5% less per day"},
        "lines": [
            "because a conventional plan with an equal or lower cost may exist."
        ],
    },
}


def set_option(case, s, status, reason=""):
    """Take the plans of one option out of the results of a case and give it another status."""
    results, empty = case["results"], {"status": status, "reason": reason}
    results["day"][s] = dict(empty)
    results["break_even"].pop(s, None)
    results["same_plan"].pop(s, None)
    for test in results["tests"]:
        test["options"][s] = dict(empty)
    if results["map"]:
        cells = [c for c in results["map"]["cells"] if c["option"] != s]
        results["map"]["cells"] = cells
    if s == "S5":
        results["battery_curve"] = []


def empty_cell(cell):
    """A combination of the map in which most groups have no plan."""
    cell.update(dict.fromkeys(["median", "lowest", "highest", "vehicles", "battery_kwh"]))
    cell.update(groups_solved=0, groups_cheapest=0)


def invented_case(name):
    """Inputs, values, notes and results of one invented case, and what the report must say."""
    case = dict({"runs": 10}, **CASES[name])
    rng = random.Random(name)
    inputs = merged(SMALL_DEPOT, case.get("inputs", {}))
    if case.get("inputs", {}).get("dc", 0) is None:
        inputs["dc"] = None
    places = ["DEPOT"] + [f"C{i:03d}" for i in range(1, case["stops"] + 1)]
    weights = {p: rng.lognormvariate(2.4, 0.5) for p in places[1:]}
    numbers = places[1:] + [rng.choice(places[1:]) for _ in range(case["orders"] - case["stops"])]
    inputs["orders"] = [[str(1001 + i), p, round(weights[p], 1)] for i, p in enumerate(numbers)]
    inputs["places"] = places
    n = len(places)
    inputs["km"] = [
        [0.0 if i == j else round(rng.uniform(0.4, 14), 1) for j in range(n)] for i in range(n)
    ]
    inputs["min"] = [[round(60 * km / case["speed_kmh"], 1) for km in row] for row in inputs["km"]]
    inputs["tests"] = {
        "level": case["level"],
        "options": [s for s in OPTIONS if case["options"][s].get("status") != "not asked"],
        "service_min": [inputs["stop_min"] + x for x in (-1, 1, 2)],
        "energy_pct": [-20.0, -10.0, 10.0, 20.0],
        "prices": None,
        "sizes": None,
        "distances": None,
        "groups": 5,
    }

    day, same = {}, case.get("same", {})
    for s in OPTIONS:
        spec = case["options"][s]
        if "status" in spec:
            day[s] = {"status": spec["status"], "reason": spec["reason"]}
        elif s in same:
            day[s] = copy.deepcopy(day[same[s]])
        else:
            day[s] = make_option(s, spec, case, inputs, places, weights, rng)
    solved = [s for s in OPTIONS if day[s]["status"] == "solved"]
    add_prices("S1", day["S1"], inputs)
    electric = [s for s in solved if s != "S1"]
    if electric:  # the price of the electric vehicle that gives the wanted difference
        goal = case["ratio"] * day["S1"]["total"]
        low, high = inputs["battery"]["kwh"] * inputs["battery"]["price_kwh"] * 1.0001, 1e9
        for _ in range(200):
            inputs["ev"]["price"] = (low + high) / 2
            for s in electric:
                add_prices(s, day[s], inputs)
            if min(day[s]["total"] for s in electric) > goal:
                high = inputs["ev"]["price"]
            else:
                low = inputs["ev"]["price"]
        inputs["ev"]["price"] = float(round(low, -1 if low > 10000 else 0))
        for s in electric:
            add_prices(s, day[s], inputs)
        assert abs(min(day[s]["total"] for s in electric) / goal - 1) < 1e-3, (
            name,
            "no price fits",
        )
    for s in solved:
        gap = case["gaps"].get(s)
        day[s]["gap"] = gap
        day[s]["bound"] = None if gap is None else day[s]["total"] * (1 - gap / 100)
        day[s]["mean_total"] = day[s]["total"] * 1.004

    stages = case.get("stages", ["day", "tests", "map"][: case["level"]])
    paid = sum(day["S1"][k] for k in ("driving_h",))
    results = {
        "level": case["level"],
        "stages": stages,
        "order_count": case["orders"],
        "stop_count": case["stops"],
        "weight": sum(weights.values()),
        "split_stops": 0,
        "speed_kmh": day["S1"]["distance"] / paid,
        "day": day,
        "tests": make_tests(case, inputs, day, rng) if "tests" in stages else [],
        "map": make_map(case, day, rng) if "map" in stages else None,
        "battery_curve": make_curve(day, inputs) if case["level"] > 1 and "tests" in stages else [],
        "break_even": crossing(day),
        "same_plan": dict(same),
        "checks": [
            {
                "check": "Every plan recalculated with separate code",
                "result": "passed",
                "detail": f"{10 * len(solved)} plans, largest difference 0.000001",
            },
            {
                "check": "Every delivery point served exactly once",
                "result": "passed",
                "detail": f"{case['stops']} delivery points",
            },
            {
                "check": "No lower bound above the best cost",
                "result": "passed",
                "detail": f"options with a bound: {len(solved)}",
            },
            {
                "check": "Cost groups add up to the total cost",
                "result": "passed",
                "detail": f"options: {len(solved)}",
            },
        ],
        "settings": {
            "runs_day": case["runs"],
            "runs_tests": 3,
            "patience": "500 + 20 x points",
            "workers": 4,
            "seconds": 1234.0,
        },
        "tables": make_lists(day, inputs["source"]),
    }
    notes = [dict(SUGGESTED)]
    notes += [
        dict(SUGGESTED, label=label, value=value)
        for label, value in MORE_SUGGESTED[: rng.randint(0, 4)]
    ]
    if day["S4"]["status"] == "no charger entered":
        text = "S4 Fast charging, because no DC charger is entered"
        notes.append({"kind": "left out", "text": text, "label": "", "value": ""})
    notes.append(
        {"kind": "corrected", "text": "Orders, 3 empty rows skipped", "label": "", "value": ""}
    )
    return {
        "inputs": inputs,
        "base": {},
        "values": make_values(inputs, day),
        "notes": notes,
        "results": results,
        "titles": case["titles"],
        "lines": case["lines"],
    }
