"""Delivery data and problem instances (Section 4)."""

import csv
from pathlib import Path

import numpy as np

from .parameters import BASE, CASES

_BASE_DAY = None
DATA = Path(__file__).resolve().parent.parent / "data"
DAY_FILES = ("delivery_points.csv", "distance_matrix_m.csv", "travel_time_matrix_s.csv")


def data_available():
    """Check whether the delivery data are in the data folder."""
    return all((DATA / f).is_file() for f in DAY_FILES)


def _matrix(name):
    """Read a square matrix with point numbers in the first row and column."""
    with open(DATA / name, newline="", encoding="utf-8") as fh:
        return np.array([[int(x) for x in r[1:]] for r in list(csv.reader(fh))[1:]], float)


def base_day():
    """Return the selected day.

    Point 0 is the depot. Orders for the same location are combined.
    """
    global _BASE_DAY
    if _BASE_DAY is None:
        if not data_available():
            raise FileNotFoundError("The matrices are not in the data folder. See data/README.md.")
        with open(DATA / DAY_FILES[0], newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        q = np.array([float(r["payload_kg"]) for r in rows])
        o = np.array([float(r["orders"]) for r in rows])
        o[0] = 1.0
        _BASE_DAY = dict(
            D=_matrix(DAY_FILES[1]) / 1000.0, T=_matrix(DAY_FILES[2]) / 3600.0, q=q, orders=o
        )
    return _BASE_DAY


def mean_depot_distance(D, ids=None):
    """Mean road distance between the depot and the delivery points (km)."""
    x = (D[0, 1:] + D[1:, 0]) / 2
    return float(x.mean() if ids is None else x[np.asarray(ids) - 1].mean())


def make_problem(name):
    """Build a problem from its name.

    The name is day, a sensitivity case, or v100_g2_d8 for 100 points, group 2 and a mean depot
    distance of 8 km.
    """
    b = base_day()
    case = CASES.get(name, {})
    ids = np.arange(1, len(b["q"]))
    f = 1.0
    if name.startswith("v"):
        n, g, lv = (int(x[1:]) for x in name.split("_"))
        ids = np.sort(np.random.default_rng([2022, n, g]).choice(ids, n, replace=False))
        f = lv / mean_depot_distance(b["D"], ids)
    ix = np.concatenate([[0], ids])
    s = (
        case.get("stop_min", BASE["stop_min"]) + BASE["extra_order_min"] * (b["orders"][ix] - 1)
    ) / 60.0
    s[0] = 0.0
    return dict(
        name=name,
        case=case,
        ids=ids,
        factor=f,
        D=b["D"][np.ix_(ix, ix)] * f,
        T=b["T"][np.ix_(ix, ix)] * f,
        q=b["q"][ix].copy(),
        s=s,
    )
