"""Write example_inputs.xlsx again.

    uv run --no-project --python 3.12 --with-requirements tests/requirements.txt tests/make_example.py

All customers, orders and prices are invented. The distances are straight lines times 1.3, not
real roads.
"""

import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import depot_fleet_tool as tool  # noqa: E402

CUSTOMERS = 25
DEPOT = (52.0, 5.0)


def straight_line(a, b):
    """Distance in km between two points given as latitude and longitude."""
    north = (a[0] - b[0]) * 111.2
    east = (a[1] - b[1]) * 111.2 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.hypot(north, east)


def example_values(customers=CUSTOMERS, seed=7):
    """Inputs of an invented depot with one day of orders."""
    draw = random.Random(seed)
    places = ["DEPOT"] + [f"C{i:03d}" for i in range(1, customers + 1)]
    points = {"DEPOT": list(DEPOT)}
    for p in places[1:]:
        angle, far = draw.uniform(0, 2 * math.pi), draw.uniform(2.5, 11)
        points[p] = [
            round(DEPOT[0] + far * math.sin(angle) / 111.2, 5),
            round(DEPOT[1] + far * math.cos(angle) / 68.5, 5),
        ]
    km = [
        [0.0 if a == b else round(1.3 * straight_line(points[a], points[b]), 1) for b in places]
        for a in places
    ]
    minutes = [[0.0 if d == 0 else round(1.0 + d * 60 / 32, 1) for d in row] for row in km]
    orders = []
    for p in places[1:]:
        for _ in range(draw.choice([1, 1, 1, 2, 2, 3])):
            orders.append([str(1001 + len(orders)), p, round(draw.uniform(15, 110), 1)])
    return {
        "name": "Example day",
        "currency": "EUR",
        "usd_rate": 0.9,
        "open_h": 8.0,
        "close_h": 17.0,
        "load_min": 20.0,
        "stop_min": 9.0,
        "extra_order_min": 1.0,
        "wage": 21.0,
        "min_paid_h": 4.0,
        "days": 300.0,
        "interest": 0.05,
        "fuel_price": 1.65,
        "fuel_factor": 3.36,
        "day_price": 0.24,
        "night_price": 0.17,
        "demand_month": 9.0,
        "grid": 0.30,
        "grid_other": [0.45],
        "carbon_tonne": 100.0,
        "traffic": 1.0,
        "speed": None,
        "ice": {
            "name": "Diesel van",
            "price": 25000.0,
            "life": 9.0,
            "payload": 800.0,
            "economy": 12.0,
            "maint": 0.07,
            "extra_full": 26.0,
            "idle_min": 3.0,
            "idle_lph": 1.2,
        },
        "ev": {
            "name": "Electric van",
            "price": 22000.0,
            "life": 9.0,
            "payload": 700.0,
            "range": 68.0,
            "maint": 0.045,
            "extra_full": 37.0,
            "aux_kw": 0.2,
        },
        "battery": {
            "kwh": 14.0,
            "price_kwh": 260.0,
            "life": 9.0,
            "cycles": 2000.0,
            "reserve": 10.0,
            "margin": 10.0,
            "kg_per_kwh": 8.7,
            "step": 1.0,
            "largest": 28.0,
            "eta": 92.0,
            "dc_wear": 10.0,
        },
        "ac": {"kw": 3.7, "price": 1100.0, "life": 10.0},
        "dc": {"kw": 25.0, "price": 16000.0, "life": 10.0, "slow_at": 80.0, "tail_min": 16.0},
        "plug_min": 3.0,
        "orders": orders,
        "places": places,
        "coordinates": points,
        "km": km,
        "min": minutes,
        "source": "own",
        "times_from_speed": False,
        "sources": {},
        "tests": {
            "level": None,
            "options": ["S1", "S2", "S3", "S4", "S5"],
            "service_min": [8.0, 10.0, 11.0],
            "energy_pct": [-20.0, -10.0, 10.0, 20.0],
            "prices": {"ice_price": 25000.0, "ev_price": 19000.0, "battery_kwh": 260.0},
            "sizes": None,
            "distances": None,
            "groups": 5,
        },
    }


def fill_workbook(path, values):
    """Write given inputs into a new workbook, used for the example and in tests.

    The source of a suggested value is removed if another value is given.
    """
    book, look = tool.new_workbook()
    tests = values.get("tests") or {}
    chosen = {f"option.{k}": "yes" if k in tests.get("options", tool.OPTIONS) else "no" for k in tool.OPTIONS}
    for sheet, number, column, row, entry in tool.input_places():
        path_in = entry["path"]
        content = chosen.get(path_in, tool.value_at(values, path_in))
        if content is not None and entry["kind"] == "time":
            content = content / 24.0
        elif content is not None and entry["scale"] != 1.0:
            content = round(content * entry["scale"], 10)
        given = path_in in chosen or path_in.split(".")[0] in values
        if content is not None or (given and not path_in.startswith("dc.")):
            book[sheet].cell(number, column).value = content
            own = content is not None and content != entry["suggested"]
            typed = (values.get("sources") or {}).get(path_in)
            source = book[sheet].cell(number, tool.columns_of(sheet)["source"])
            if typed:
                source.value = typed
            elif own and row["source"] and entry["kind"] not in ("text", "yes or no"):
                source.value = None
    if values.get("orders"):
        rows = [[str(number), str(place), kg] for number, place, kg in values["orders"]]
        tool.write_list(book["Orders"], rows, look, ("@", "@", "General"))
    if values.get("coordinates"):
        rows = [[place, *values["coordinates"][place]] for place in sorted(
            values["coordinates"], key=lambda x: (x != "DEPOT", x))]  # fmt: skip
        tool.write_list(book["Locations"], rows, look, ("@", "General", "General"))
    # distances from Google Maps are never written to a file
    if values.get("km") and values.get("source") != "Google Maps":
        tool.write_square(book["Distances"], values["places"], values["km"], look)
        book["Distances"]["B3"].value = values.get("source") or "own"
        if values.get("min") and not values.get("times_from_speed"):
            tool.write_square(book["Travel times"], values["places"], values["min"], look)
    tool.save_workbook(book, path)


if __name__ == "__main__":
    fill_workbook(ROOT / "example_inputs.xlsx", example_values())
    print("example_inputs.xlsx written")
