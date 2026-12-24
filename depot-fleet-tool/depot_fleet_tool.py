#!/usr/bin/env python3
# /// script
# requires-python = "==3.12.*"
# dependencies = [
#   "numba==0.64.0",
#   "llvmlite==0.46.0",
#   "numpy==2.4.6",
#   "highspy==1.16.1",
#   "matplotlib==3.11.2",
#   "openpyxl==3.1.5",
#   "reportlab==5.2.0",
#   "pypdf==7.4.2",
# ]
# ///
"""
Depot fleet tool

Compares a conventional delivery fleet with four electric options for one depot and one day
of orders. The model is the one of the paper cited in README.md.

    uv run depot_fleet_tool.py                       use depot_inputs.xlsx
    uv run depot_fleet_tool.py example_inputs.xlsx   use another workbook

The first start creates the workbook. The program then says what is missing, solves the day
and writes a report into the folder results.
"""

if __name__ == "__main__":
    # The compiled solver can be kept for the next start only if this file runs as a module.
    import importlib
    import sys
    from pathlib import Path

    _file = Path(__file__).resolve()
    sys.path.insert(0, str(_file.parent))
    del __file__  # the worker processes then load the module and not this short start
    sys.exit(importlib.import_module(_file.stem).start())

import collections
import concurrent.futures as cf
import csv
import datetime
import errno
import getpass
import hashlib
import io
import itertools
import json
import math
import multiprocessing as mp
import os
import platform
import re
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path

for _name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ.setdefault(_name, "1")
os.environ.setdefault(
    "NUMBA_CACHE_DIR", str(Path.home() / ".cache" / "depot-fleet-tool" / "compiled")
)

try:
    import numpy as np
    from numba import njit
except ImportError:
    sys.exit("Please start the tool with the command uv run depot_fleet_tool.py")

VERSION = "1.0.0"
OPTIONS = ["S1", "S2", "S3", "S4", "S5"]
OPTION_NAMES = {
    "S1": "S1 Conventional",
    "S2": "S2 Overnight charging",
    "S3": "S3 Daytime charging",
    "S4": "S4 Fast charging",
    "S5": "S5 Larger battery",
}


class ToolError(Exception):
    """A problem with an explanation for the user."""


def clock(hours):
    """Hours after midnight as a time of day."""
    minutes = int(round(hours * 60))
    return f"{minutes // 60 % 24:02d}:{minutes % 60:02d}"


def clock_end(hours):
    """A time of day. Midnight at the end of the day is 24:00."""
    return "24:00" if round(60 * hours) >= 1440 else clock(hours)


def duration(seconds):
    """A length of time in words."""
    seconds = int(max(seconds, 0))
    hours, minutes = seconds // 3600, seconds % 3600 // 60
    if hours:
        return f"{hours} h {minutes:02d} min"
    return f"{minutes} min" if minutes else f"{seconds} s"


def replace_file(part, path):
    """Give a finished file its name. Virus scanners can hold a new file for a moment."""
    for attempt in range(10):
        try:
            return os.replace(part, path)
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.2)


def write_text(path, text):
    """Write a text file in one step, so a stop never leaves half a file."""
    path = Path(path)
    part = path.with_name(path.name + ".part")
    part.write_text(text, encoding="utf-8")
    replace_file(part, path)

# The input workbook

WORKBOOK = "depot_inputs.xlsx"
START_SHEET = "Start"
SHEET_NAMES = [
    "General",
    "Vehicles",
    "Battery and chargers",
    "Orders",
    "Locations",
    "Distances",
    "Travel times",
    "Tests",
]
HEAD_ROW = 3  # row with the column headings in every sheet with inputs
TABLE_ROW = 4  # row with the location numbers in the sheets Distances and Travel times
ASSUMED = "Assumption"
TOOL_SETTING = "Assumption, setting of the tool"
FULL_LOAD = "Assumption, calculated from vehicle mass, rolling resistance and stops"

COLOURS = {
    "yellow": "FFF2B3",
    "orange": "F6B26B",
    "blue": "DCEAF7",
    "grey": "EBEBEB",
    "red": "F9B8B8",
    "head": "2F3E4E",
    "line": "C4C9CF",
    "text": "404A54",
}
MONEY, PRICE, FACTOR, TIME = "#,##0.00##", "#,##0", "0.00", "[hh]:mm"
CURRENCIES = (
    "AED AUD BDT BRL CAD CHF CLP CNY COP CZK DKK EGP EUR GBP GHS HKD HUF IDR ILS INR JPY KES KRW "
    "LKR MAD MXN MYR NGN NOK NPR NZD PEN PHP PKR PLN RON SAR SEK SGD THB TRY TWD TZS UAH UGX USD "
    "VND ZAR"
).split()


def field(path, what, fix="", lo=None, hi=None, usual=None, **more):
    """Describe one input cell.

    path is its place in the inputs, what its name in messages, fix the advice if it is empty.
    lo and hi are hard limits, usual the range without a warning. For prices, usd is a wide range
    of usual prices in USD. It is only used to find a wrong unit. The key need is "always", "dc" or
    "times" for values without a suggestion.
    """
    entry = dict(path=path, what=what, fix=fix, lo=lo, hi=hi, usual=usual)
    entry.update(kind="number", need="", suggested=None, scale=1.0, look="General", tag="")
    entry["usd"] = None
    entry.update(more)
    return entry


def input_row(key, label, unit, note, source, *fields):
    """Describe one row of an input sheet. A field of None is a cell that is not used."""
    return dict(key=key, label=label, unit=unit, note=note, source=source, fields=list(fields))


def general_rows():
    """Rows of the sheet General. A text alone is a heading."""
    need = dict(need="always")
    return [
        "Choose the currency first",
        input_row("currency", "Currency", "3 letters",
                  "Choose it from the list, or type another code. Enter all prices of this "
                  "workbook in this currency. The report uses it too.", "",
                  field("currency", "currency code", "Choose the currency from the list, or type "
                        "its three letters, for example EUR.", kind="currency", look="@", **need)),
        input_row("usd_rate", "Exchange rate, value of 1 USD", "currency per USD",
                  "From your bank or central bank. It fills the column In USD, where a wrong unit "
                  "is easy to see. The calculation does not use it. If you know a price only in "
                  "USD, type a formula, for example =115*General!$C$6 for 115 USD.", "",
                  field("usd_rate", "exchange rate", "", 1e-6, 1e9, look=MONEY)),
        "Needed for every run",
        input_row("open", "Opening time", "hh:mm", "When the first loading starts.", "",
                  field("open_h", "opening time", "Enter the time when the first loading starts, "
                        "for example 09:00.", 0, 23.99, kind="time", look=TIME, **need)),
        input_row("close", "Closing time", "hh:mm",
                  "When the last vehicle has to be back. For midnight type 24:00.", "",
                  field("close_h", "closing time", "Enter the time when the last vehicle has to be "
                        "back, for example 21:00.", 0, 24, kind="time", look=TIME, **need)),
        input_row("load_min", "Loading time per trip", "min",
                  "Time at the depot to load one vehicle for one trip.", "",
                  field("load_min", "loading time", "Enter the minutes to load one vehicle for one "
                        "trip.", 0, 240, (3, 90), **need)),
        input_row("stop_min", "Service time per stop", "min",
                  "Parking, walking and handing over. Use the average of at least 20 measured "
                  "stops.", "",
                  field("stop_min", "service time per stop", "Enter the average minutes per stop, "
                        "from at least 20 measured stops.", 0.1, 240, (1, 30), **need)),
        input_row("wage", "Driver cost", "currency per hour",
                  "Cost of 1 hour, not of a day or month. From payroll, with the contributions of "
                  "the employer.", "",
                  field("wage", "driver cost", "Enter the cost per hour from payroll, with the "
                        "contributions of the employer.", 1e-6, 1e9, look=MONEY, usd=(0.5, 80),
                        **need)),
        input_row("days", "Operating days", "days per year",
                  "Days per year on which the depot delivers.", "",
                  field("days", "number of operating days", "Enter the days per year on which the "
                        "depot delivers.", 1, 366, (150, 366), **need)),
        input_row("interest", "Interest rate", "% per year",
                  "Rate of a bank loan for vehicles. Type 8 for 8 %.", "",
                  field("interest", "interest rate", "Enter the rate of a bank loan for vehicles. "
                        "Type 8 for 8 %.", 0, 60, (0, 30), kind="percent", scale=100.0, **need)),
        input_row("fuel_price", "Fuel price", "currency per litre",
                  "Price of 1 litre that the company pays, without taxes that are refunded. Full "
                  "units, not cents.", "",
                  field("fuel_price", "fuel price", "Enter the price per litre that the company "
                        "pays.", 1e-6, 1e9, look=MONEY, usd=(0.2, 3), **need)),
        input_row("day_price", "Electricity price by day", "currency per kWh",
                  "Price of 1 kWh, from the electricity tariff of the depot. For 24 cents type "
                  "0.24.", "",
                  field("day_price", "electricity price by day", "Enter the price per kWh from the "
                        "electricity tariff of the depot.", 0, 1e9, look=MONEY, usd=(0.02, 0.8),
                        **need)),
        input_row("grid", "Average grid emission factor", "kg CO2e per kWh",
                  "From the national energy authority. A value of 500 g is 0.5 kg.", "",
                  field("grid", "average grid emission factor", "Enter the kg CO2e per kWh from "
                        "the national energy authority. A value of 500 g is 0.5 kg.",
                        0, 2, (0.005, 1.3), **need)),
        "Suggested values and optional inputs",
        input_row("night_price", "Electricity price at night", "currency per kWh",
                  "Price of 1 kWh when the vehicles charge overnight. For 17 cents type 0.17. If "
                  "empty, the price by day is used.", "",
                  field("night_price", "electricity price at night", "", 0, 1e9, look=MONEY,
                        usd=(0.02, 0.8))),
        input_row("demand_month", "Demand charge for peak power", "currency per kW and month",
                  "Price of 1 kW for one month, if the electricity bill has such a charge. "
                  "Otherwise 0.", ASSUMED,
                  field("demand_month", "demand charge", "", 0, 1e9, suggested=0.0, look=MONEY,
                        usd=(0.2, 50))),
        input_row("extra_order_min", "Extra time for each further order at a stop", "min",
                  "For a stop with several orders at the same address.", ASSUMED,
                  field("extra_order_min", "extra time for each further order", "", 0, 120, (0, 15),
                        suggested=1.0)),
        input_row("min_paid_h", "Minimum paid time per vehicle and day", "h",
                  "If drivers are paid for at least some hours on a working day. Otherwise 0.",
                  ASSUMED, field("min_paid_h", "minimum paid time", "", 0, 24, suggested=0.0)),
        input_row("carbon_tonne", "Carbon price", "currency per tonne CO2e",
                  "Price of 1 tonne, which is 1,000 kg. With 0, only the money that the company "
                  "pays is compared.", ASSUMED,
                  field("carbon_tonne", "carbon price", "", 0, 1e12, suggested=0.0, look=MONEY,
                        usd=(1, 1000))),
        input_row("fuel_factor", "Fuel emission factor, well to wheel", "kg CO2e per litre",
                  "The value is for diesel. Change it for petrol or gas.",
                  "Diesel. IPCC (2006) for the fuel, JEC Well-to-Tank report v5 "
                  "(Prussi et al., 2020) for its supply",
                  field("fuel_factor", "fuel emission factor", "", 0, 10, (1.5, 4.5),
                        suggested=3.36, look=FACTOR)),
        input_row("grid_other_1", "Another grid emission factor, first", "kg CO2e per kWh",
                  "For example a marginal factor. If empty, it is left out of the graph.", "",
                  field("grid_other.0", "first other grid emission factor", "", 0, 2)),
        input_row("grid_other_2", "Another grid emission factor, second", "kg CO2e per kWh",
                  "If empty, it is left out of the graph.", "",
                  field("grid_other.1", "second other grid emission factor", "", 0, 2)),
        input_row("name", "Name of the run", "text",
                  "Used in the report and for the results folder, for example Busiest day.",
                  "Setting of the tool",
                  field("name", "name of the run", kind="text", suggested="Run 1", look="@")),
        input_row("traffic", "Traffic factor for all travel times", "factor",
                  "With 1.2, all travel times are 20 % longer. Use it if the times do not include "
                  "traffic.", TOOL_SETTING,
                  field("traffic", "traffic factor", "", 0.2, 5, (0.8, 2.5), suggested=1.0)),
        input_row("speed", "Average driving speed", "km/h",
                  "Only needed if you enter distances but no travel times.", "",
                  field("speed", "average driving speed", "Enter the average driving speed in "
                        "km/h, or fill in the sheet Travel times.", 5, 100, need="times")),
    ]  # fmt: skip


def vehicle_rows():
    """Rows of the sheet Vehicles, with one column for each vehicle."""
    need = dict(need="always")

    def both(key, what, fix, lo, hi, usual=None, suggested=(None, None), **more):
        """The same value for the conventional and the electric vehicle."""
        return [
            field(f"{part}.{key}", f"{what} of the {name} vehicle", fix, lo, hi, usual,
                  suggested=value, tag=name, **more)
            for part, name, value in zip(("ice", "ev"), ("conventional", "electric"), suggested)
        ]  # fmt: skip

    return [
        "Needed for every run",
        input_row("price", "Purchase price", "currency",
                  "Full price of one vehicle, not in thousands. From a quotation, with taxes "
                  "that are not refunded. For the electric vehicle with its battery.", "",
                  *both("price", "price", "Enter the purchase price with taxes, from a quotation. "
                        "For the electric vehicle include the battery.", 1e-6, 1e13, look=PRICE,
                        usd=(1000, 300000), **need)),
        input_row("life", "Vehicle life", "years", "Years until the vehicle is replaced.", "",
                  *both("life", "life", "Enter the years until the vehicle is replaced.",
                        1, 50, (3, 25), **need)),
        input_row("payload", "Payload capacity", "kg",
                  "Heaviest load, from the data sheet of the dealer.", "",
                  *both("payload", "payload", "Enter the heaviest load in kg, from the data sheet "
                        "of the dealer.", 1, 50000, (50, 20000), look=PRICE, **need)),
        input_row("economy", "Fuel economy at half load", "km per litre",
                  "From fuel bills and km driven. If you know litres per 100 km, enter 100 divided "
                  "by that number.", "",
                  field("ice.economy", "fuel economy", "Enter the km per litre at half load, from "
                        "fuel bills and km driven.", 0.5, 100, (3, 40), **need), None),
        input_row("range", "Range in daily use at half load", "km",
                  "Distance on a full battery in daily use. The range on a data sheet is often "
                  "higher.", "",
                  None, field("ev.range", "range", "Enter the km the vehicle drives on a full "
                              "battery in daily use.", 5, 2000, (30, 600), **need)),
        input_row("maint", "Maintenance", "currency per km",
                  "Cost of 1 km, not of 100 km. Service, repairs and tyres, from workshop bills "
                  "divided by the km driven.", "",
                  *both("maint", "maintenance cost", "Enter the cost per km, from workshop bills "
                        "divided by the km driven.", 0, 1e9, look=MONEY, usd=(0.001, 0.6),
                        **need)),
        "Suggested values and optional inputs",
        input_row("extra_full", "Extra consumption of a full vehicle", "%",
                  "How much more a full vehicle uses than an empty one.", FULL_LOAD,
                  *both("extra_full", "extra consumption", "", 0, 300, (0, 120), (26.0, 37.0),
                        kind="percent")),
        input_row("idle_min", "Idling at each loading", "min",
                  "Minutes with a running engine while the vehicle is loaded.", ASSUMED,
                  field("ice.idle_min", "idling time at each loading", "", 0, 240, (0, 60),
                        suggested=0.0), None),
        input_row("idle_lph", "Fuel use while idling", "litres per hour",
                  "Often 1 to 2 for a small truck.", ASSUMED,
                  field("ice.idle_lph", "fuel use while idling", "", 0, 20, (0, 5), suggested=0.0),
                  None),
        input_row("aux", "Lights and electronics", "kW",
                  "Average power while driving and at stops.", ASSUMED,
                  None, field("ev.aux_kw", "power of lights and electronics", "", 0, 20, (0, 5),
                              suggested=0.1)),
        input_row("name", "Name in the report", "text", "For example the model.",
                  "Setting of the tool",
                  field("ice.name", "name of the conventional vehicle", kind="text", look="@",
                        suggested="Conventional"),
                  field("ev.name", "name of the electric vehicle", kind="text", look="@",
                        suggested="Electric")),
    ]  # fmt: skip


def battery_rows():
    """Rows of the sheet Battery and chargers."""
    need, dc = dict(need="always"), dict(need="dc")
    return [
        "Battery of the electric vehicle, needed for every run",
        input_row("kwh", "Battery capacity", "kWh", "From the data sheet of the dealer.", "",
                  field("battery.kwh", "battery capacity", "Enter the kWh from the data sheet of "
                        "the dealer.", 0.5, 2000, (4, 600), **need)),
        input_row("price_kwh", "Battery price", "currency per kWh",
                  "Price of 1 kWh of battery, not of the whole battery. Divide the price of a new "
                  "battery by its kWh.", "",
                  field("battery.price_kwh", "battery price", "Enter the price of a new battery "
                        "divided by its kWh.", 1e-6, 1e12, look=MONEY, usd=(40, 1200), **need)),
        input_row("life", "Battery life in years", "years",
                  "Years until the battery is replaced, even if it is used little.", "",
                  field("battery.life", "battery life", "Enter the years until the battery is "
                        "replaced.", 1, 50, (3, 20), **need)),
        input_row("cycles", "Battery life in full cycles", "cycles",
                  "Full charges until the battery is replaced, from the warranty or data sheet.",
                  "",
                  field("battery.cycles", "number of full cycles", "Enter the full cycles from the "
                        "warranty or data sheet of the battery.", 100, 100000, (500, 10000),
                        look=PRICE, **need)),
        "AC charger, needed for every run",
        input_row("ac_kw", "Power of the AC charger", "kW",
                  "Power that the vehicle can take from this charger.", "",
                  field("ac.kw", "power of the AC charger", "Enter the kW that the vehicle can "
                        "take from this charger.", 0.5, 100, (1, 44), **need)),
        input_row("ac_price", "Price of the AC charger", "currency",
                  "Full price of one charger with installation.", "",
                  field("ac.price", "price of the AC charger", "Enter the price of one charger "
                        "with installation.", 0, 1e13, look=PRICE, usd=(50, 20000), **need)),
        input_row("ac_life", "Life of the AC charger", "years",
                  "Years until the charger is replaced.", "",
                  field("ac.life", "life of the AC charger", "Enter the years until the charger is "
                        "replaced.", 1, 50, (3, 25), **need)),
        "DC charger, only for fast charging. Leave all three cells empty to leave it out",
        input_row("dc_kw", "Power of the DC charger", "kW",
                  "Power that the vehicle can take from this charger.", "",
                  field("dc.kw", "power of the DC charger", "Enter the kW that the vehicle can "
                        "take from this charger.", 1, 1000, (8, 400), **dc)),
        input_row("dc_price", "Price of the DC charger", "currency",
                  "Full price of one charger with installation.", "",
                  field("dc.price", "price of the DC charger", "Enter the price of one charger "
                        "with installation.", 0, 1e13, look=PRICE, usd=(1000, 300000), **dc)),
        input_row("dc_life", "Life of the DC charger", "years",
                  "Years until the charger is replaced.", "",
                  field("dc.life", "life of the DC charger", "Enter the years until the charger is "
                        "replaced.", 1, 50, (3, 25), **dc)),
        "Suggested values",
        input_row("reserve", "Reserve kept in the battery", "%",
                  "Share of the capacity that is never used.", ASSUMED,
                  field("battery.reserve", "reserve kept in the battery", "", 0, 80, (0, 40),
                        kind="percent", suggested=10.0)),
        input_row("margin", "Planning margin for each trip", "%",
                  "Extra energy kept for detours, traffic and cold days.", ASSUMED,
                  field("battery.margin", "planning margin", "", 0, 100, (0, 50), kind="percent",
                        suggested=10.0)),
        input_row("kg_per_kwh", "Extra mass of a larger battery", "kg per kWh",
                  "Only for the larger battery. The extra mass reduces the payload.",
                  "ICCT and EY-Parthenon (2024), lithium iron phosphate truck battery with "
                  "115 Wh/kg",
                  field("battery.kg_per_kwh", "extra mass of a larger battery", "", 0, 50, (3, 20),
                        suggested=8.7)),
        input_row("step", "Step between battery sizes", "kWh",
                  "Only for the larger battery. If empty, 8 % of the battery capacity is used.",
                  TOOL_SETTING, field("battery.step", "step between battery sizes", "", 0.1, 500)),
        input_row("largest", "Largest battery size tested", "kWh",
                  "Only for the larger battery. If empty, three times the capacity is used.",
                  TOOL_SETTING, field("battery.largest", "largest battery size", "", 0.5, 10000)),
        input_row("slow_at", "Level where DC charging slows down", "%",
                  "Above this level a DC charger can no longer use its full power.", ASSUMED,
                  field("dc.slow_at", "level where DC charging slows down", "", 10, 100, (50, 100),
                        kind="percent", suggested=80.0)),
        input_row("tail_min", "Time for the slow part of DC charging", "min",
                  "From the level above to a full battery.", ASSUMED,
                  field("dc.tail_min", "time for the slow part of DC charging", "", 0, 600, (0, 90),
                        suggested=16.0)),
        input_row("dc_wear", "Extra battery wear from DC charging", "%",
                  "Compared with AC charging.", "Shirk and Wishart (2015), Idaho National "
                  "Laboratory",
                  field("battery.dc_wear", "extra battery wear from DC charging", "", 0, 500,
                        (0, 100), kind="percent", suggested=10.0)),
        input_row("eta", "Charging efficiency", "%",
                  "Share of the electricity from the grid that reaches the battery.",
                  "Assumption, from the charging time of one light electric vehicle",
                  field("battery.eta", "charging efficiency", "", 40, 100, (75, 99),
                        kind="percent", suggested=92.0)),
        input_row("plug_min", "Time to plug in and unplug", "min",
                  "For each charging between two trips.", ASSUMED,
                  field("plug_min", "time to plug in and unplug", "", 0, 60, (0, 20),
                        suggested=3.0)),
    ]  # fmt: skip


def test_rows():
    """Rows of the sheet Tests. Lists have one value in each cell."""

    def option(key, note):
        """Row to switch one electric option on or off."""
        label = f"Compare {OPTION_NAMES[key]}"
        what = f"choice for {key}"
        return input_row(key, label, "yes or no", note, "Setting of the tool",
                         field(f"option.{key}", what, kind="yes or no", suggested="yes", look="@"),
                         None, None, None)  # fmt: skip

    def several(path, what, lo, hi, suggested=(None,) * 4, **more):
        """Four cells of one list."""
        return [
            field(f"tests.{path}.{i}", what, "", lo, hi, suggested=x, **more)
            for i, x in enumerate(suggested)
        ]

    def single(path, what, lo, hi, **more):
        """One cell, the other three are not used."""
        return [field(f"tests.{path}", what, "", lo, hi, **more), None, None, None]

    return [
        "How much to calculate",
        input_row("level", "Level of analysis", "1, 2 or 3",
                  "1 is a quick look, 2 a decision with tests, 3 the full study with the map. "
                  "If empty, the program asks.", "",
                  *single("level", "level of analysis", 1, 3, kind="whole")),
        option("S2", "Vehicles charge overnight. The conventional fleet is always included."),
        option("S3", "Vehicles charge overnight and between trips with AC chargers."),
        option("S4", "As daytime charging, with DC chargers. Needs the data of a DC charger."),
        option("S5", "As overnight charging, with a larger battery."),
        "Tests with one other input, for levels 2 and 3",
        input_row("service_min", "Other service times per stop", "min",
                  "If empty, 1 min less, 1 min more and 2 min more than in the sheet General.",
                  TOOL_SETTING, *several("service_min", "other service time", 0.1, 240)),
        input_row("energy_pct", "Change in the energy use of the electric vehicle", "%",
                  "For example 10 for 10 % more, for hills, heat or cold.", TOOL_SETTING,
                  *several("energy_pct", "change in the energy use", -80, 300,
                           (-20.0, -10.0, 10.0, 20.0), kind="percent")),
        input_row("ice_price", "Other price of the conventional vehicle", "currency",
                  "For example without a tax. If all three prices are empty, this test is left "
                  "out.", "", *single("prices.ice_price", "other price of the conventional vehicle",
                                      1e-6, 1e13, look=PRICE, usd=(1000, 300000))),
        input_row("ev_price", "Other price of the electric vehicle", "currency",
                  "Including the battery, for example with a subsidy.", "",
                  *single("prices.ev_price", "other price of the electric vehicle", 1e-6, 1e13,
                          look=PRICE, usd=(1000, 300000))),
        input_row("battery_kwh", "Other battery price", "currency per kWh",
                  "If empty, the price in the sheet Battery and chargers is used.", "",
                  *single("prices.battery_kwh", "other battery price", 1e-6, 1e12, look=MONEY,
                          usd=(40, 1200))),
        "Map of order volumes and distances, for level 3",
        input_row("sizes", "Order volumes", "delivery points",
                  "If empty, four sizes up to the number of locations are used.", TOOL_SETTING,
                  *several("sizes", "order volume", 1, 5000, kind="whole")),
        input_row("distances", "Mean road distances to the depot", "km",
                  "If empty, half, 1, 1.5 and 2 times the present mean distance are used.",
                  TOOL_SETTING, *several("distances", "mean distance", 0.05, 2000)),
        input_row("groups", "Random groups for each order volume", "groups",
                  "More groups give a more reliable result but take longer.", TOOL_SETTING,
                  *single("groups", "number of random groups", 1, 50, kind="whole",
                          suggested=5)),
    ]  # fmt: skip


INPUT_SHEETS = {
    "General": dict(
        rows=general_rows(),
        heads=["Value"],
        about="Costs, times and prices of the depot. Enter every value in the unit beside it.",
    ),
    "Vehicles": dict(
        rows=vehicle_rows(),
        heads=["Conventional", "Electric"],
        about="One conventional and one electric vehicle that could do the same work.",
    ),
    "Battery and chargers": dict(
        rows=battery_rows(),
        heads=["Value"],
        about="The battery that comes with the electric vehicle, and the chargers at the depot.",
    ),
    "Tests": dict(
        rows=test_rows(),
        heads=["Value 1", "Value 2", "Value 3", "Value 4"],
        about="Everything in this sheet is optional. It can stay as it is.",
    ),
}
LIST_SHEETS = {
    "Orders": dict(
        heads=["Order number", "Location number", "Weight (kg)"],
        about="One row for each order of one day. Orders with the same location number are "
        "delivered at one stop. Copy only these three columns, without names, addresses or phone "
        "numbers. The file orders.csv can be used instead.",
    ),
    "Locations": dict(
        heads=["Location number", "Latitude", "Longitude"],
        about="One row for the depot, named DEPOT, and one for each location with an order. "
        "Coordinates in decimal degrees, for example 52.1124 and 5.0871. Leave the coordinates "
        "empty if you enter your own distances.",
    ),
}
TABLE_SHEETS = {
    "Distances": "Road distance in km from the location of the row to the location of the column. "
    "Only needed if you have your own distances. The program can also get them from the "
    "coordinates in the sheet Locations. Paste a table with its location numbers into cell A4.",
    "Travel times": "Driving time in minutes for the same journeys, without loading or service "
    "time. Paste a table with its location numbers into cell A4. The locations may be in another "
    "order than in the sheet Distances.",
}
START_STEPS = [
    "Choose one day. The busiest day shows how many vehicles are needed. A normal day can be a "
    "second run with a second workbook.",
    "In the sheet General, choose your currency first and enter the exchange rate to USD. All "
    "units then show your currency, and every price is also shown in USD.",
    "Fill in the sheets General, Vehicles, and Battery and chargers, each value in the unit beside "
    "it. Red cells are needed. They turn yellow when they are filled in. An orange cell shows a "
    "price that is unusual, often because of a wrong unit.",
    "Copy the orders of the day into the sheet Orders, with order number, location number and weight. "
    "Leave out orders that were cancelled, returned or collected at the store.",
    "Use the same location number for all orders to one address. The depot is called DEPOT. Leave "
    "out names, addresses and phone numbers.",
    "Enter the coordinates in the sheet Locations. The program can then get the distances from a "
    "map service. If you have your own distances, use the sheets Distances and Travel times.",
    "Look at the table below. When no needed cell is empty, save and close this workbook.",
    "Go back to the terminal and press Enter. The program checks everything and tells you if "
    "something is missing.",
]


def columns_of(name):
    """Column numbers of an input sheet for the first value, unit, prices in USD, usual, note, source.

    The last one is a hidden column of the sheet General for values that other cells need.
    """
    count = len(INPUT_SHEETS[name]["heads"])
    prices = count if name == "Vehicles" else 1
    at = dict(value=3, unit=3 + count, usd=4 + count, usual=4 + count + prices)
    return dict(at, note=at["usual"] + 1, source=at["usual"] + 2, helper=at["usual"] + 3)


def place_in_general(key, column):
    """Fixed address of a cell of the sheet General, such as $C$5."""
    from openpyxl.utils import get_column_letter

    row = next(n for s, n, _, r, _ in input_places() if s == "General" and r["key"] == key)
    return f"${get_column_letter(columns_of('General')[column])}${row}"


def input_places():
    """Sheet, row number, column number, row and field of every input cell."""
    for sheet, form in INPUT_SHEETS.items():
        for number, row in enumerate(form["rows"], HEAD_ROW + 1):
            if isinstance(row, dict):
                for k, entry in enumerate(row["fields"]):
                    if entry:
                        yield sheet, number, 3 + k, row, entry


def value_at(values, path):
    """Value at a path such as ice.price in the inputs, None if it is not there."""
    for name in path.split("."):
        if isinstance(values, (list, tuple)):
            values = values[int(name)] if int(name) < len(values) else None
        else:
            values = values.get(name) if isinstance(values, dict) else None
        if values is None:
            return None
    return values


def cell_styles():
    """Fonts, colours and borders of the workbook."""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    side = Side(style="thin", color=COLOURS["line"])
    fills = {k: PatternFill("solid", start_color=v, end_color=v) for k, v in COLOURS.items()}
    return dict(
        fill=fills,
        box=Border(left=side, right=side, top=side, bottom=side),
        under=Border(bottom=Side(style="medium", color=COLOURS["head"])),
        title=Font(name="Calibri", size=18, bold=True, color=COLOURS["head"]),
        group=Font(name="Calibri", size=12, bold=True, color=COLOURS["head"]),
        head=Font(name="Calibri", size=11, bold=True, color="FFFFFF"),
        plain=Font(name="Calibri", size=11),
        strong=Font(name="Calibri", size=11, bold=True),
        small=Font(name="Calibri", size=10, color=COLOURS["text"]),
        link=Font(name="Calibri", size=11, color="1F5C99", underline="single"),
        wrap=Alignment(horizontal="left", wrap_text=True, vertical="center", indent=1),
        top=Alignment(wrap_text=True, vertical="top"),
        middle=Alignment(horizontal="center", vertical="center", wrap_text=True),
        right=Alignment(horizontal="right", vertical="center", indent=1),
        line=Alignment(vertical="center"),
        white=PatternFill("solid", start_color="FFFFFF", end_color="FFFFFF"),
    )


def colour_if(sheet, cells, formula, look, colour):
    """Give cells a colour while a formula is true."""
    from openpyxl.formatting.rule import FormulaRule

    sheet.conditional_formatting.add(cells, FormulaRule([formula], fill=look["fill"][colour]))


def red_if(sheet, cells, formula, look):
    """Colour cells red while a formula is true."""
    colour_if(sheet, cells, formula, look, "red")


def allow_only(sheet, cell, entry, unit):
    """Let Excel refuse values outside the hard limits, and show the unit at the selected cell."""
    from openpyxl.worksheet.datavalidation import DataValidation

    kind, lo, hi = entry["kind"], entry["lo"], entry["hi"]
    if kind == "currency":
        check = DataValidation(type="list", formula1=f'"{",".join(CURRENCIES)}"', allow_blank=True)
        check.showErrorMessage = False  # another code can be typed
        check.showInputMessage, check.promptTitle = True, "Currency"
        check.prompt = "Choose the currency in which you enter all prices."
        sheet.add_data_validation(check)
        check.add(cell)
        return
    elif kind == "yes or no":
        rule, text = dict(type="list", formula1='"yes,no"'), "Choose yes or no."
    elif kind == "time":
        rule = dict(type="decimal", operator="between", formula1="0", formula2="1")
        text = "Type the time with a colon, for example 09:00."
    elif entry["path"] == "tests.level":
        rule, text = dict(type="list", formula1='"1,2,3"'), "Choose 1, 2 or 3."
    elif kind == "text":
        return
    else:
        limits = [f"{x:.6f}".rstrip("0").rstrip(".") for x in (lo, hi)]
        rule = dict(type="decimal", operator="between", formula1=limits[0], formula2=limits[1])
        text = f"Enter a number from {lo:g} to {hi:g}."
        if lo == 1e-6:
            text = "Enter a number above 0."
        elif hi >= 1e9:
            text = "Enter 0 or a number above 0."
    check = DataValidation(allow_blank=True, showErrorMessage=True, **rule)
    check.errorTitle, check.error = "Please check this value", text
    if unit.startswith("currency"):
        what = f"In your currency{unit[8:]}. "
        check.prompt = what + "In full units, not in cents or thousands."
    elif kind == "percent":
        check.prompt = "In per cent. Type 8 for 8 %."
    elif kind != "yes or no":
        check.prompt = f"In {unit}." if unit not in ("1, 2 or 3", "factor") else text
    check.promptTitle, check.showInputMessage = "Unit", check.prompt is not None
    sheet.add_data_validation(check)
    check.add(cell)


def lines_needed(text, width):
    """Number of lines that a text takes in a column of this width."""
    return max(1, math.ceil(len(str(text)) / width))


def set_page(sheet, rows=None, pages=0):
    """Set the page to landscape, one page wide, with headings on every page."""
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, pages
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_margins.left = sheet.page_margins.right = 0.5
    sheet.page_margins.top, sheet.page_margins.bottom = 0.5, 0.75
    sheet.page_margins.footer = 0.35
    sheet.oddFooter.left.text = "Depot fleet tool"
    sheet.oddFooter.center.text = "&A"
    sheet.oddFooter.right.text = "Page &P of &N"
    if rows:
        sheet.print_title_rows = f"1:{rows}"
    sheet.sheet_view.showGridLines = False
    sheet.sheet_view.zoomScale = 100


def write_title(sheet, title, about, letters, look):
    """Title and explanation above the headings. The letters are the visible columns."""
    cell = sheet[f"{letters[0]}1"]
    cell.value, cell.font, cell.alignment = title, look["title"], look["line"]
    sheet.row_dimensions[1].height = 30
    cell = sheet[f"{letters[0]}2"]
    cell.value, cell.font, cell.alignment = about, look["small"], look["top"]
    sheet.merge_cells(f"{letters[0]}2:{letters[-1]}2")
    width = sum(sheet.column_dimensions[x].width for x in letters)
    sheet.row_dimensions[2].height = 6 + 14 * lines_needed(about, width)


def write_heads(sheet, row, heads, look):
    """Row with the column headings, starting in column A."""
    for k, text in enumerate(heads, 1):
        cell = sheet.cell(row, k, text or None)
        cell.fill, cell.font, cell.border = look["fill"]["head"], look["head"], look["box"]
        cell.alignment = look["middle"]
    sheet.row_dimensions[row].height = 22


def unit_formula(unit):
    """Unit of a price with the chosen currency, for example LKR per kWh."""
    cell = f"General!{place_in_general('currency', 'value')}"
    return f'=IF({cell}="","currency",{cell})&"{unit[8:]}"'


def price_in_usd(sheet, name, number, row, look):
    """Fill the columns In USD and Usual in USD of a row with a price."""
    at, rate = columns_of(name), f"General!{place_in_general('usd_rate', 'helper')}"
    entries = [(k, x) for k, x in enumerate(row["fields"]) if x and x["usd"]]
    for k, entry in entries:
        typed = sheet.cell(number, at["value"] + k).coordinate
        cell = sheet.cell(number, at["usd"] + k)
        cell.value = f'=IF(AND(ISNUMBER({typed}),ISNUMBER({rate})),{typed}/{rate},"")'
        cell.number_format, cell.alignment = entry["look"], look["right"]
        cell.fill, cell.font = look["fill"]["grey"], look["plain"]
        low, high = entry["usd"]
        here = cell.coordinate
        test = f"AND(ISNUMBER({here}),{here}>0,OR({here}<{low},{here}>{high}))"
        colour_if(sheet, here, test, look, "orange")
        usual = sheet.cell(number, at["usual"], f"{low:,g} to {high:,g}")
        usual.alignment = look["middle"]


def input_sheet(book, name, look):
    """One of the sheets with a value, unit, note and source in each row."""
    from openpyxl.utils import get_column_letter

    form, at = INPUT_SHEETS[name], columns_of(name)
    count = len(form["heads"])
    sheet = book.create_sheet(name)
    prices = at["usual"] - at["usd"]
    widths = [4, 44] + [16 if count < 3 else 11] * count + [27] + [15] * prices + [18, 62, 42]
    letters = [get_column_letter(k) for k in range(1, len(widths) + 1)]
    for letter, width in zip(letters, widths):
        sheet.column_dimensions[letter].width = width
    sheet.column_dimensions["A"].hidden = True  # the key of each input, so rows can be moved
    write_title(sheet, name, form["about"], letters[1:], look)
    in_usd = [f"{x} in USD" for x in form["heads"]] if prices > 1 else ["In USD"]
    heads = ["Key", "Input"] + form["heads"] + ["Unit"] + in_usd
    write_heads(sheet, HEAD_ROW, heads + ["Usual in USD", "Note", "Source"], look)
    sheet.row_dimensions[HEAD_ROW].height = 36 if prices > 1 else 22
    for k in (2, at["unit"], at["note"], at["source"]):
        sheet.cell(HEAD_ROW, k).alignment = look["wrap"]
    for number, row in enumerate(form["rows"], HEAD_ROW + 1):
        if isinstance(row, str):
            for k in range(2, len(widths) + 1):
                sheet.cell(number, k).border = look["under"]
            cell = sheet.cell(number, 2, row)
            cell.font, cell.alignment = look["group"], look["line"]
            sheet.row_dimensions[number].height = 26
            continue
        sheet.cell(number, 1, f"{name}.{row['key']}".lower())
        texts = {2: row["label"], at["unit"]: row["unit"], at["note"]: row["note"]}
        texts[at["source"]] = row["source"] or None
        if row["unit"].startswith("currency"):
            texts[at["unit"]] = unit_formula(row["unit"])
        for k in range(2, len(widths) + 1):
            cell = sheet.cell(number, k, texts.get(k))
            cell.border, cell.alignment = look["box"], look["wrap"]
            cell.font = look["strong" if k == at["unit"] else "plain" if k == 2 else "small"]
        for k, entry in enumerate(row["fields"]):
            cell = sheet.cell(number, at["value"] + k)
            cell.font, cell.alignment = look["strong"], look["right"]
            if entry is None:
                continue
            cell.number_format = entry["look"]
            optional = entry["need"] or entry["path"] == "usd_rate"
            cell.fill = look["fill"]["yellow" if optional else "blue"]
            cell.value = entry["suggested"]
            allow_only(sheet, cell.coordinate, entry, row["unit"])
            if entry["need"] == "always":
                red_if(sheet, cell.coordinate, f"LEN(TRIM({cell.coordinate}))=0", look)
        price_in_usd(sheet, name, number, row, look)
        lines = max(lines_needed(row["label"], 44), lines_needed(row["note"], 66),
                    lines_needed(row["source"], 46))  # fmt: skip
        sheet.row_dimensions[number].height = 7 + 14 * lines
    sheet.freeze_panes = sheet.cell(HEAD_ROW + 1, 3)
    set_page(sheet, HEAD_ROW, 1)
    return sheet


def list_sheet(book, name, look):
    """The sheet Orders or Locations. The whole columns are yellow, so any number of rows fits."""
    form = LIST_SHEETS[name]
    sheet = book.create_sheet(name)
    letters = ["A", "B", "C", "D", "E", "F"]
    for letter, width in zip(letters, (24, 24, 24, 20, 20, 20)):
        sheet.column_dimensions[letter].width = width
    kinds = ("@", "@", "General") if name == "Orders" else ("@", "General", "General")
    for letter, kind in zip("ABC", kinds):
        column = sheet.column_dimensions[letter]
        column.fill, column.border = look["fill"]["yellow"], look["box"]
        column.font, column.number_format = look["plain"], kind
    for k in range(1, 4):
        sheet.cell(1, k).fill = sheet.cell(2, k).fill = look["white"]
    write_title(sheet, name, form["about"], letters, look)
    sheet.freeze_panes = sheet.cell(HEAD_ROW + 1, 1)
    write_heads(sheet, HEAD_ROW, form["heads"], look)
    set_page(sheet, HEAD_ROW)
    first = HEAD_ROW + 1
    if name == "Orders":
        red_if(sheet, f"B{first}:C5003", f'AND(COUNTA($A{first}:$C{first})>0,B{first}="")', look)
        write_list(sheet, [[None] * 3] * 30, look, kinds)
    else:
        red_if(sheet, f"B{first}:C5003", f'AND(COUNTA($B{first}:$C{first})=1,B{first}="")', look)
        write_list(sheet, [["DEPOT", None, None]] + [[None] * 3] * 29, look, kinds)
    return sheet


def write_list(sheet, rows, look, kinds):
    """Write rows below the headings of the sheet Orders or Locations."""
    for number, row in enumerate(rows, HEAD_ROW + 1):
        for k, content in enumerate(row, 1):
            cell = sheet.cell(number, k, content)
            cell.fill, cell.border = look["fill"]["yellow"], look["box"]
            cell.font, cell.number_format = look["plain"], kinds[k - 1]
            cell.alignment = look["wrap" if kinds[k - 1] == "@" else "right"]


def table_sheet(book, name, look):
    """The sheet Distances or Travel times with room for a small table."""
    from openpyxl.utils import get_column_letter

    sheet = book.create_sheet(name)
    sheet.column_dimensions["A"].width = 18
    letters = ["A"] + [get_column_letter(k) for k in range(2, 14)]
    for letter in letters[1:]:
        sheet.column_dimensions[letter].width = 12
    write_title(sheet, name, TABLE_SHEETS[name], letters, look)
    if name == "Distances":
        cell = sheet["A3"]
        cell.value, cell.font, cell.alignment = "Source", look["strong"], look["wrap"]
        cell = sheet["B3"]
        cell.value, cell.font, cell.fill = "own", look["strong"], look["fill"]["blue"]
        cell.border, cell.number_format, cell.alignment = look["box"], "@", look["wrap"]
        cell = sheet["C3"]
        cell.value = "Write own, or openrouteservice if the distances come from there."
        cell.font, cell.alignment = look["small"], look["line"]
        sheet.row_dimensions[3].height = 20
    write_square(sheet, ["DEPOT"] + [None] * 39, [[None] * 40] * 40, look)
    sheet.freeze_panes = sheet.cell(TABLE_ROW + 1, 2)
    set_page(sheet, TABLE_ROW)
    return sheet


def write_square(sheet, names, rows, look):
    """Write a square table with its location numbers."""
    write_heads(sheet, TABLE_ROW, ["From / to"] + [x or "" for x in names], look)
    for k in range(len(names)):
        sheet.cell(TABLE_ROW, k + 2).number_format = "@"
    sample = sheet.cell(TABLE_ROW + 1, 2)
    sample.fill, sample.border, sample.font = look["fill"]["yellow"], look["box"], look["plain"]
    sample.number_format = "0.0##"
    style = sample._style
    for number, (name, row) in enumerate(zip(names, rows), TABLE_ROW + 1):
        cell = sheet.cell(number, 1, name)
        cell.fill, cell.font = look["fill"]["head"], look["head"]
        cell.border, cell.number_format, cell.alignment = look["box"], "@", look["wrap"]
        for k, content in enumerate(row, 2):
            cell = sheet.cell(number, k, content)
            cell._style = style


def blank_formula(sheet_name, need):
    """Formula that counts the empty cells of a sheet that are needed."""
    from openpyxl.utils import get_column_letter

    columns = {}
    for sheet, number, column, _, entry in input_places():
        if sheet == sheet_name and entry["need"] == need:
            columns.setdefault(column, []).append(number)
    parts = []
    for column, numbers in columns.items():
        letter, begin = get_column_letter(column), numbers[0]
        for k, number in enumerate(numbers):
            if k + 1 == len(numbers) or numbers[k + 1] != number + 1:
                parts.append(f"COUNTBLANK('{sheet_name}'!{letter}{begin}:{letter}{number})")
                begin = numbers[k + 1] if k + 1 < len(numbers) else 0
    return "+".join(parts)


def start_sheet(book, look):
    """Write the first page with the steps, the colours and what is still empty."""
    from openpyxl.worksheet.hyperlink import Hyperlink

    sheet = book[START_SHEET]
    for letter, width in zip("ABCDE", (3, 5, 30, 27, 71)):
        sheet.column_dimensions[letter].width = width
    sheet["B1"].value, sheet["B1"].font = "Depot fleet tool", look["title"]
    sheet["B1"].alignment = look["line"]
    sheet.row_dimensions[1].height = 32
    sheet["B2"].value = (
        "This workbook collects the inputs for comparing a conventional delivery fleet with "
        "electric fleets for one depot and one day of orders."
    )
    sheet["B2"].font, sheet["B2"].alignment = look["small"], look["top"]
    sheet.merge_cells("B2:E2")
    sheet.row_dimensions[2].height = 20
    row = 3

    def heading(row, text):
        """Heading of a block of the first page. Returns the narrow row below it."""
        for k in range(2, 6):
            sheet.cell(row, k).border = look["under"]
        sheet.cell(row, 2, text).font = look["group"]
        sheet.cell(row, 2).alignment = look["line"]
        sheet.row_dimensions[row].height = 28
        sheet.row_dimensions[row + 1].height = 6
        return row + 1

    row = heading(row, "Steps")
    for number, text in enumerate(START_STEPS, 1):
        row += 1
        sheet.cell(row, 2, number).font = look["strong"]
        sheet.cell(row, 2).alignment = look["middle"]
        sheet.cell(row, 3, text).font = look["plain"]
        sheet.cell(row, 3).alignment = look["wrap"]
        sheet.merge_cells(start_row=row, start_column=3, end_row=row, end_column=5)
        sheet.row_dimensions[row].height = 8 + 15 * lines_needed(text, 128)
    row = heading(row + 1, "Colours")
    for colour, name, meaning in (
        ("red", "Red", "Needed and still empty."),
        ("yellow", "Yellow", "Your own values. The note says when an empty yellow cell is needed."),
        ("blue", "Blue", "A suggested value is filled in, or the note says what is used if the "
         "cell is empty. You can change it."),
        ("grey", "Grey", "Calculated. Do not type here."),
        ("orange", "Orange", "This price is unusual in USD. Check its unit and the exchange rate. "
         "You can keep it if it is right."),
    ):  # fmt: skip
        row += 1
        cell = sheet.cell(row, 3, name)
        cell.fill, cell.border, cell.font = look["fill"][colour], look["box"], look["strong"]
        cell.alignment = look["middle"]
        sheet.cell(row, 4, meaning).font = look["plain"]
        sheet.cell(row, 4).alignment = look["wrap"]
        sheet.merge_cells(start_row=row, start_column=4, end_row=row, end_column=5)
        sheet.row_dimensions[row].height = 20
    row = heading(row + 1, "What is still empty") + 1
    for k, text in ((3, "Sheet"), (4, "Needed cells still empty"), (5, "Status")):
        cell = sheet.cell(row, k, text)
        cell.fill, cell.font, cell.border = look["fill"]["head"], look["head"], look["box"]
        cell.alignment = look["middle"] if k == 4 else look["wrap"]
    sheet.row_dimensions[row].height = 32
    first = row + 1
    for name, count, status in start_counts():
        row += 1
        cell = sheet.cell(row, 3, name)
        target = f"'{name}'!{'C5' if name in INPUT_SHEETS else 'A4'}"
        cell.hyperlink = Hyperlink(ref=cell.coordinate, location=target)
        cell.font, cell.border, cell.alignment = look["link"], look["box"], look["wrap"]
        for k, formula in ((4, count), (5, status.replace("@", f"D{row}"))):
            cell = sheet.cell(row, k, formula)
            cell.fill, cell.border = look["fill"]["grey"], look["box"]
            cell.font = look["strong"] if k == 4 else look["plain"]
            cell.alignment = look["middle"] if k == 4 else look["wrap"]
        sheet.row_dimensions[row].height = 20
    red_if(sheet, f"D{first}:D{row}", f"AND(ISNUMBER(D{first}),D{first}>0)", look)
    row += 1
    sheet.cell(row, 3, "All sheets").font = look["strong"]
    sheet.cell(row, 4, f"=SUM(D{first}:D{row - 1})").font = look["strong"]
    sheet.cell(
        row, 5, f'=IF(D{row}>0,"Fill in the red cells.",IF(COUNTA(Orders!$C$4:$C$5003)=0,"Enter '
        'the orders, or use the file orders.csv.","Complete. Save and close the workbook."))',
    ).font = look["strong"]  # fmt: skip
    for k in (3, 4, 5):
        cell = sheet.cell(row, k)
        cell.border, cell.alignment = look["box"], look["middle"] if k == 4 else look["wrap"]
        if k > 3:
            cell.fill = look["fill"]["grey"]
    red_if(sheet, f"D{row}", f"D{row}>0", look)
    sheet.row_dimensions[row].height = 22
    set_page(sheet, pages=1)


def start_counts():
    """Sheet, formula for the number of empty cells and formula for the status, for each sheet."""
    where = {(s, row["key"]): (n, c) for s, n, c, row, _ in input_places()}
    speed = where["General", "speed"][0]
    helper = place_in_general("speed", "helper")
    dc = [where["Battery and chargers", k][0] for k in ("dc_kw", "dc_life")]
    chargers = f"'Battery and chargers'!C{dc[0]}:C{dc[1]}"
    red = '=IF(@=0,"Complete","Fill in the red cells.")'
    orders = "Orders!$A$4:$A$5003"
    started = "+".join(f'({orders.replace("$A", col)}<>"")' for col in ("$A", "$B", "$C"))
    empty = "+".join(f'({orders.replace("$A", col)}="")' for col in ("$B", "$C"))
    order_rows = "Orders!$C$4:$C$5003"
    lat, lon = "Locations!$B$4:$B$5003", "Locations!$C$4:$C$5003"
    km, minutes = "Distances!$B$5:$ZZ$1004", "'Travel times'!$B$5:$ZZ$1004"
    return [
        ("General", f"={blank_formula('General', 'always')}"
         f'+IF(AND(General!{helper}=1,General!C{speed}=""),1,0)', red),
        ("Vehicles", f"={blank_formula('Vehicles', 'always')}", red),
        ("Battery and chargers", f"={blank_formula('Battery and chargers', 'always')}"
         f"+IF(COUNTBLANK({chargers})<3,COUNTBLANK({chargers}),0)", red),
        ("Orders", f'=IF(COUNTA({order_rows})=0,"none",SUMPRODUCT((({started})>0)*({empty})))',
         f'=IF(COUNTA({order_rows})=0,"No orders yet. Enter them, or use the file orders.csv.",'
         f'COUNTA({order_rows})&" orders with a weight.")'),
        ("Locations", f'=SUMPRODUCT(--(({lat}="")<>({lon}="")))',
         f'=IF(COUNTA({lat})=0,"No coordinates yet. Not needed with your own distances.",'
         f'COUNTA({lat})&" locations with coordinates.")'),
        ("Distances", None, f'=IF(COUNT({km})=0,"Empty. The program can get them from the '
         f'coordinates.",COUNT({km})&" numbers entered.")'),
        ("Travel times", None, f'=IF(COUNT({minutes})=0,IF(COUNT({km})=0,"Empty. The program can '
         f'get them from the coordinates.","Empty. The average speed in the sheet General is '
         f'needed."),COUNT({minutes})&" numbers entered.")'),
        ("Tests", None, "Optional. It can stay as it is."),
    ]  # fmt: skip


def new_workbook():
    """Build the empty workbook in memory."""
    from openpyxl import Workbook
    from openpyxl.workbook.properties import CalcProperties

    book, look = Workbook(), cell_styles()
    book.active.title = START_SHEET
    book.properties.creator = "Depot fleet tool"
    book.properties.title = "Inputs for the depot fleet tool"
    book.calculation = CalcProperties(fullCalcOnLoad=True)
    for name in SHEET_NAMES:
        if name in INPUT_SHEETS:
            input_sheet(book, name, look)
        elif name in LIST_SHEETS:
            list_sheet(book, name, look)
        else:
            table_sheet(book, name, look)
    general, battery = book["General"], book["Battery and chargers"]
    for sheet, number, _, row, entry in input_places():
        if entry["need"] == "times":
            # formats cannot look into another sheet in every version of Excel, a cell can
            helper = general[place_in_general("speed", "helper").replace("$", "")]
            helper.value = (
                "=IF(AND(COUNT(Distances!$B$5:$ZZ$1004)>0,"
                "COUNT('Travel times'!$B$5:$ZZ$1004)=0),1,0)"
            )
            empty = f"LEN(TRIM(C{number}))=0"
            test = f"AND({place_in_general('speed', 'helper')}=1,{empty})"
            red_if(general, f"C{number}", test, look)
        if row["key"] == "dc_kw":
            cells = f"$C${number}:$C${number + 2}"
            red_if(battery, f"C{number}:C{number + 2}",
                   f"AND(COUNTA({cells})>0,LEN(TRIM(C{number}))=0)", look)  # fmt: skip
    code, rate = (place_in_general(k, "value") for k in ("currency", "usd_rate"))
    helper = general[place_in_general("usd_rate", "helper").replace("$", "")]
    helper.value = f'=IF({code}="USD",1,IF(AND(ISNUMBER({rate}),N({rate})>0),{rate},""))'
    general.column_dimensions[helper.column_letter].hidden = True
    start_sheet(book, look)
    return book, look


def save_workbook(book, path):
    """Save under a temporary name first, so a stop never leaves half a workbook."""
    path = Path(path)
    part = path.with_name(path.name + ".part")
    try:
        book.save(part)
        replace_file(part, path)
    except PermissionError:
        part.unlink(missing_ok=True)
        raise ToolError(
            f"{path.name} cannot be written. Close it if it is open in another program, and check "
            "that you may write to this folder."
        ) from None
    except OSError as reason:
        raise ToolError(f"{path.name} cannot be written. {reason.strerror}.") from None


def create_workbook(path):
    """Create an empty workbook with eight sheets and a first page. An existing file is kept."""
    path = Path(path)
    if path.exists():
        raise ToolError(f"{path.name} exists already. It is not changed.")
    save_workbook(new_workbook()[0], path)

# Reading, cleaning and checking the inputs

ORDER_FILE = "orders.csv"
ANSWERS_GIVEN = {}  # avoids repeated questions after a correction of the workbook
CsvCell = collections.namedtuple("CsvCell", "value number_format")

ORDER_COLUMNS = {
    "order": ("Order number", "order number|order id|order no|order nr|order|orders"),
    "place": (
        "Location number",
        "location number|location id|location no|location nr|location|customer number|customer id"
        "|customer no|stop number|stop id|delivery point",
    ),
    "kg": (
        "Weight (kg)",
        "weight kg|weight in kg|weight|kg|order weight|order weight kg|weight g|weight in g"
        "|weight grams|weight lb|weight lbs|weight t|weight tonnes",
    ),
}
PLACE_COLUMNS = {
    "place": ORDER_COLUMNS["place"],
    "lat": ("Latitude", "latitude|lat|latitude decimal degrees"),
    "lon": ("Longitude", "longitude|long|lon|lng|longitude decimal degrees"),
}
PERSONAL_WORDS = set(
    "name names customer address street road house phone telephone tel mobile email mail contact "
    "recipient receiver surname firstname lastname nic passport".split()
)
OTHER_WEIGHTS = set("g gram grams gramme grammes lb lbs pound pounds t ton tons tonnes".split())


class Findings:
    """Notes and problems that are collected while the inputs are read."""

    def __init__(self):
        self.notes, self.problems, self.lost = [], [], []

    def note(self, kind, text, label="", value=""):
        """Add a note, for example about a correction or a suggested value."""
        self.notes.append(dict(kind=kind, text=text, label=label, value=value))

    def problem(self, place, text, fix):
        """Add a problem that stops the run, with the place and how to correct it."""
        self.problems.append(dict(place=place, problem=text, fix=fix))


def some(names, most=10):
    """Join names, the first ten and the number of the others."""
    names = [str(x) for x in names]
    if len(names) > most + 1:
        return f"{', '.join(names[:most])} and {len(names) - most} others"
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def plural(count, word, words=None):
    """A number with its word, for example 1 order or 3 orders."""
    return f"{count:,} {word if count == 1 else words or word + 's'}"


def shown(value):
    """A number as it is written in messages."""
    if isinstance(value, (int, float)):
        return f"{value:,.10g}" if abs(value) < 1e10 else f"{value:,.0f}"
    return str(value)


def plain_words(text):
    """Small letters and single spaces, to compare headings and labels."""
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def ask_once(ask, question, answers, mark):
    """Ask, or use the answer that was given earlier in this session for the same files."""
    key = (question, str(mark))
    if key not in ANSWERS_GIVEN:
        reply = ask(question, answers)
        if reply in (None, "n"):
            return reply
        ANSWERS_GIVEN[key] = reply
    return ANSWERS_GIVEN[key]


def is_blank(content):
    """True for an empty cell or a cell with spaces only."""
    return content is None or (isinstance(content, str) and not content.strip())


def clean_code(content, look=None):
    """Write an order or location number in one way. Returns it and whether it was changed."""
    if is_blank(content):
        return "", False
    if isinstance(content, (int, float)) and not isinstance(content, bool):
        if content != int(content):
            return repr(content), False
        code = str(int(content))
        zeros = str(look or "")
        return (code.zfill(len(zeros)) if re.fullmatch("0{2,}", zeros) else code), False
    text = str(content)
    code = re.sub(r"\s+", " ", text.replace("\ufeff", "")).strip().upper()
    code = re.sub(r"^(\d+)[.,]0+$", r"\1", code)
    return code, code != text


def read_number(content, unit="", style=""):
    """Read the content of a cell as a number.

    Returns the number and "" or "text" if it was stored as text. If there is no number, returns
    None and one of the reasons empty, words, two, date or error. The style is "comma" for a file with
    decimal commas and "mixed" for a file with decimal commas and points.
    """
    if is_blank(content):
        return None, "empty"
    if isinstance(content, (datetime.date, datetime.time, datetime.timedelta)):
        return None, "date"
    if isinstance(content, (int, float)):
        if isinstance(content, bool) or not math.isfinite(content):
            return None, "words"
        return float(content), ""
    text = str(content).strip()
    if text.startswith("#"):
        return None, "error"
    text = re.sub(r"[\u00a0\u202f\u2009]", " ", text).replace("\u2212", "-").replace("\u2019", "'")
    for word in filter(None, unit.split("|")):
        text = re.sub(rf"(?i)^{re.escape(word)}\s*(?=[-\d])|(?<=\d)\s*{re.escape(word)}$", "", text)
    if re.fullmatch(r"[+-]?\d{1,3}([ ']\d{3})+([.,]\d+)?", text):
        text = re.sub(r"[ ']", "", text)
    three = re.fullmatch(r"[+-]?[1-9]\d{0,2}([.,])\d{3}", text)
    if three and (three[1] == "," and style != "comma" or three[1] == "." and style):
        return None, "two"
    if re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+\.\d+|[+-]?\d{1,3}(,\d{3}){2,}", text):
        text = text.replace(",", "")
    elif re.fullmatch(r"[+-]?\d{1,3}(\.\d{3})+,\d+|[+-]?\d{1,3}(\.\d{3}){2,}", text):
        text = text.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"[+-]?\d*,\d+", text):
        text = text.replace(",", ".")
    if not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?", text):
        return None, "words"
    return float(text), "text"


def read_clock(content):
    """Read a time of day in hours. Returns the hours or None, and whether it was corrected."""
    if isinstance(content, datetime.time):
        seconds = content.hour * 3600 + content.minute * 60 + content.second
        return seconds / 3600, False
    if isinstance(content, (datetime.datetime, datetime.timedelta, int, float)):
        typed = not isinstance(content, (datetime.datetime, datetime.timedelta))
        if not typed:
            from openpyxl.utils.datetime import to_excel

            content = to_excel(content)
        if isinstance(content, bool) or content < 0:
            return None, False
        if content == 1 and not typed:
            return 24.0, False
        whole = abs(content - round(content)) < 1e-9
        if 1 <= content <= 24 and whole:  # 9 typed for 09:00
            return float(round(content)), True
        if content < 1 or (content > 1000 and not whole):  # a time, or a date with a time
            return round(content % 1 * 86400) / 3600, content > 1
        return None, False
    pattern = r"(\d{1,2})(?:\s*[:.h]\s*(\d{2}))?(?::\d{2})?\s*(?:h|uhr)?\s*([ap]\.?m\.?)?"
    found = re.fullmatch(pattern, str(content).strip().lower())
    if not found:
        return None, False
    hour, minute = int(found[1]), int(found[2] or 0)
    if found[3]:
        if not 1 <= hour <= 12:
            return None, False
        hour = hour % 12 + (12 if found[3][0] == "p" else 0)
    if minute > 59 or hour + minute / 60 > 24:
        return None, False
    return hour + minute / 60, True


class InputBook:
    """The saved contents of the workbook. The file itself is read once and closed."""

    def __init__(self, data):
        self.data = data
        self.saved = self.load(True)
        self.names = {plain_words(x): x for x in self.saved.sheetnames}
        self.rows, self.formulas = {}, {}

    def load(self, results):
        """Open the copy in memory, with the results of formulas or with the formulas."""
        import warnings

        from openpyxl import load_workbook

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return load_workbook(io.BytesIO(self.data), read_only=True, data_only=results)

    def sheet(self, name):
        """Rows of a sheet as lists of cells, None if the sheet is missing."""
        title = self.names.get(plain_words(name))
        if title is None or not hasattr(self.saved[title], "iter_rows"):
            return None
        if name not in self.rows:
            self.rows[name] = self.read_rows(self.saved[title])
        return self.rows[name]

    def read_rows(self, sheet):
        """Read all rows down to the last one with content."""
        sheet.reset_dimensions()
        rows, empty = [], 0
        for cells in sheet.iter_rows():
            if all(c.value is None for c in cells):
                empty += 1
                continue
            rows += [()] * empty
            rows.append(cells)
            empty = 0
        return rows

    def hidden_rows(self, name):
        """Numbers of the rows of a sheet that are hidden, for example by a filter."""
        with self.saved[self.names[plain_words(name)]]._get_source() as fh:
            tags = re.findall(rb"<row [^>]*>", fh.read())
        hidden = [x for x in tags if re.search(rb'hidden="(1|true)"', x)]
        return {int(re.search(rb' r="(\d+)"', x)[1]) for x in hidden if b' r="' in x}

    def no_result(self, name):
        """Row and column of all formulas of a sheet that were saved without a result."""
        if name not in self.formulas:
            book = self.load(False)
            saved, found = self.sheet(name), set()
            for r, cells in enumerate(self.read_rows(book[self.names[plain_words(name)]])):
                for c, cell in enumerate(cells):
                    if cell.data_type == "f" or str(cell.value or "").startswith("="):
                        if cell_at(saved, r, c) is None:
                            found.add((r, c))
            self.formulas[name] = found
        return self.formulas[name]


def cell_at(rows, r, c):
    """Content of a cell, None outside the used part of the sheet. Counted from 0."""
    if r < len(rows) and c < len(rows[r]):
        content = rows[r][c].value
        return None if is_blank(content) else content
    return None


def cell_name(r, c):
    """Name of a cell such as D6, counted from 0."""
    from openpyxl.utils import get_column_letter

    return f"{get_column_letter(c + 1)}{r + 1}"


def cells_at(place, cells):
    """Place in a message, such as Sheet Distances, cells C6 and D9."""
    names = [cell_name(*x) for x in cells]
    return f"{place}, cell{'' if len(names) == 1 else 's'} {some(names)}"


def open_book(path, ask, findings):
    """Open the workbook, or add the problem that prevents it."""
    name = path.name
    close = "Save the workbook, close it and check again."
    if not path.exists():
        fix = f"Put it into the folder {path.parent}, or start the program without a file name."
        findings.problem(name, "The workbook was not found.", fix)
        return None
    if path.suffix.lower() not in (".xlsx", ".xlsm"):
        fix = "Open it in Excel or LibreOffice and save it as an Excel workbook (.xlsx)."
        findings.problem(name, "This type of file cannot be read.", fix)
        return None
    locks = [path.with_name(f"~${name}"), path.with_name(f".~lock.{name}#")]
    lock = next((x for x in locks if x.exists()), None)
    if lock:
        question = (
            f"{name} seems to be open in another program. Changes that are not saved yet would be "
            "missing. Read the last saved version?"
        )
        if ask_once(ask, question, ["y", "n"], (path, path.stat().st_mtime_ns)) != "y":
            fix = f"{close} If it is not open, delete the hidden file {lock.name} in this folder."
            findings.problem(name, "The workbook seems to be open in another program.", fix)
            return None
        findings.note("warning", f"{name} was open. The last saved version was read")
    try:
        data = path.read_bytes()
    except OSError:
        findings.problem(name, "The workbook cannot be read. It may still be open.", close)
        return None
    if data[:4] == b"\xd0\xcf\x11\xe0":
        fix = "Save it without a password as an Excel workbook (.xlsx)."
        findings.problem(name, "The workbook has a password or an old file format.", fix)
        return None
    try:
        return InputBook(data)
    except Exception:  # a damaged file can fail in many ways, the advice is always the same
        fix = "Open it in Excel, save it as an Excel workbook (.xlsx) and check again."
        findings.problem(name, "The workbook is damaged or is not an Excel workbook.", fix)
        return None


def locate_inputs(rows, name):
    """Find the row of every input by its label, or by its hidden key if the label was changed.

    Returns the rows by key, the keys that appear twice, the columns of the values and the
    columns of the source and the unit.
    """
    form = INPUT_SHEETS[name]
    items = [x for x in form["rows"] if isinstance(x, dict)]
    keys = {f"{name}.{x['key']}".lower(): x["key"] for x in items}
    labels = {plain_words(x["label"]): x["key"] for x in items}
    heads = {plain_words(x): k for k, x in enumerate(form["heads"])}
    found, twice, columns, source, units = {}, {}, {}, None, None
    first = None  # column of the first value, seen from the labels or keys
    for r, cells in enumerate(rows):
        by_key = by_label = None
        texts = [str(c.value) if isinstance(c.value, str) else "" for c in cells[:12]]
        words = [plain_words(x) for x in texts]
        if not columns and sum(w in heads for w in words) >= min(2, len(heads)):
            columns = {heads[w]: c for c, w in reversed(list(enumerate(words))) if w in heads}
            source = words.index("source") if "source" in words else None
            units = words.index("unit") if "unit" in words else None
            continue
        for c, (text, word) in enumerate(zip(texts, words)):
            if text.strip().lower() in keys:
                by_key = by_key or (keys[text.strip().lower()], c + 2)
            elif word in labels:
                by_label = by_label or (labels[word], c + 1)
        key = by_label or by_key
        if key:
            first = key[1] if first is None else first
            if key[0] in found:
                twice.setdefault(key[0], [found[key[0]]]).append(r)
            found.setdefault(key[0], r)
    for k in range(len(form["heads"])):
        columns.setdefault(k, (first or 2) + k)
    return found, twice, columns, (source, units)


def other_unit(content, unit, currency):
    """True if the user typed a unit that does not agree with the unit of the program."""
    if is_blank(content):
        return False
    typed, real = (
        " ".join(x.lower().replace("/", " per ").split()) for x in (str(content), unit)
    )
    if not real.startswith("currency"):
        return typed != real
    money = {"currency", (currency or "").lower(), "\u20ac", "$", "\u00a3", "rs", "rs.", "\u20b9"}
    sign, _, rest = typed.partition(" ")
    return sign not in money or rest != real[8:].strip()


def read_entry(cell, entry, unit, place, currency, findings):
    """Read one input cell. Returns the value, or None after adding a problem."""
    content, kind = cell.value, entry["kind"]
    what, fix = entry["what"], entry["fix"] or f"Check the value. The unit is {unit}."
    spoken = f"The {what}"
    if kind == "text":
        if isinstance(content, datetime.datetime):
            return content.strftime("%Y-%m-%d")
        return re.sub(r"\s+", " ", cell_text(content))
    if kind == "currency":
        code = cell_text(content).upper()
        if re.fullmatch("[A-Z]{3}", code):
            return code
        findings.problem(place, f'"{content}" is not a currency code.', fix)
        return None
    if kind == "yes or no":
        word = plain_words("yes" if content is True else "no" if content is False else content)
        if word in ("yes", "y", "no", "n"):
            return "yes" if word[0] == "y" else "no"
        findings.problem(place, f'"{content}" is not yes or no.', "Type yes or no.")
        return None
    if kind == "time":
        value, changed = read_clock(content)
        if value is None:
            text = f'{spoken} "{cell_text(content)}" is not clear.'
            findings.problem(place, text, "Type the time as 09:00.")
            return None
        if changed:
            findings.note("corrected", f"{place}, the {what} was read as {clock_end(value)}")
    else:
        percent = kind == "percent" and "%" in str(cell.number_format or "")
        percent = percent and isinstance(content, (int, float))
        if kind == "percent" and isinstance(content, str) and content.strip().endswith("%"):
            content, percent = content.strip()[:-1], True
            value, remark = read_number(content)
        else:
            value, remark = read_number(content, unit_words(unit), "mixed")
            value = round(value * 100, 10) if percent and value is not None else value
        if value is None:
            text, advice = unreadable(remark, content)
            advice = entry["fix"] or advice if remark == "words" else advice
            findings.problem(place, text, advice)
            return None
        if percent:
            findings.note("corrected", f"{place}, {shown(value)}% was typed with the per cent sign")
        elif kind == "percent" and 0 < abs(value) < 1:
            text = f"{shown(value)} can mean {shown(value * 100)}% or {shown(value)}%."
            advice = f"Type {shown(value * 100)} or {shown(value)}%, whichever is right."
            findings.problem(place, text, advice)
            return None
        elif remark == "text":
            findings.note("corrected", f"{place}, a number stored as text was read as "
                          f"{shown(value)}")
        if kind == "whole" and value != int(value):
            findings.problem(place, f"{spoken} is {shown(value)}.", "Enter a whole number.")
            return None
        value = int(value) if kind == "whole" else value
    lo, hi, usual = entry["lo"], entry["hi"], entry["usual"]
    said = clock_end(value) if kind == "time" else with_unit(value, unit, currency)
    if value < lo or value > hi:
        limit = f"at least {shown(lo)}" if value < lo else f"at most {shown(hi)}"
        limit = "above 0" if lo == 1e-6 and value < lo else limit
        limit = f"from {clock_end(lo)} to {clock_end(hi)}" if kind == "time" else limit
        findings.problem(place, f"{spoken} is {said}. It has to be {limit}.", fix)
        return None
    if usual and not usual[0] <= value <= usual[1]:
        findings.note("warning", f"{place}, the {what} is {said}. This is unusual, please check it")
    return value / entry["scale"] if entry["scale"] != 1.0 else value


def cell_text(content):
    """Text of a cell without spaces at the ends. Whole numbers have no decimals."""
    if isinstance(content, float) and content == int(content):
        content = int(content)
    return str(content).replace("\u00a0", " ").strip()


def unit_words(unit):
    """Words that may stand behind a number in a cell with this unit."""
    known = {"litres per hour": "L/h", "km per litre": "km/L", "days per year": "days"}
    first = unit.split(" per ")[0]
    words = [unit, known.get(unit, ""), "" if first == "currency" else first]
    return "|".join(sorted({x for x in words if x}, key=len, reverse=True))


def with_unit(value, unit, currency=None):
    """A number with its unit for a message, and with the code of the currency if it is known."""
    if unit.startswith("%"):
        return f"{shown(value)}%"
    if unit.startswith("currency"):
        unit = f"{currency or ''}{unit[8:]}".strip()
    return shown(value) if unit in ("", "factor", "1, 2 or 3") else f"{shown(value)} {unit}"


def unreadable(remark, content):
    """Text and advice for a cell that should hold a number."""
    if remark == "date":
        return "Excel reads this cell as a date.", (
            "Set the format of the cell to Number and type the value again."
        )
    if remark == "error":
        return f"The formula gives the error {content}.", "Correct the formula or type the number."
    if remark == "two":
        text = str(content).strip()
        whole, part = re.split("[.,]", text)
        return f'"{text}" can mean {whole}{part} or {whole}.{part}.', (
            f"Type {whole}{part} or {whole}.{part}, whichever is right."
        )
    return f'"{cell_text(content)[:40]}" is not a number.', "Enter a number."


def read_facts(book, findings):
    """Read the sheets General, Vehicles, Battery and chargers, and Tests."""
    values, places, typed = {}, {}, {}
    for name in INPUT_SHEETS:
        rows = book.sheet(name)
        place = f"Sheet {name}"
        if rows is None:
            findings.lost.append((place, "The sheet is missing or has another name."))
            continue
        found, twice, columns, (source, units) = locate_inputs(rows, name)
        empty, waiting = [], []
        for row in INPUT_SHEETS[name]["rows"]:
            if isinstance(row, str):
                continue
            key, r = row["key"], found.get(row["key"])
            entries = [(k, x) for k, x in enumerate(row["fields"]) if x]
            if key in twice:
                lines = some([x + 1 for x in twice[key]])
                text = f'The input "{row["label"]}" is there more than once.'
                findings.problem(f"{place}, rows {lines}", text, "Delete all rows but one.")
                continue
            if r is None and any(x["need"] == "always" for _, x in entries):
                findings.lost.append((place, f'The row "{row["label"]}" is missing.'))
                continue
            unit = None if r is None or units is None else cell_at(rows, r, units)
            if other_unit(unit, row["unit"], values.get("currency")):
                right = row["unit"].replace("currency", values.get("currency") or "currency")
                text = f'The unit of "{row["label"]}" was changed to "{cell_text(unit)}".'
                fix = f"Enter the value in {right}, and type {row['unit']} as the unit again."
                findings.problem(cells_at(place, [(r, units)]), text, fix)
            # a suggested value counts as the user's own if its source was replaced
            cited = None if r is None or source is None else cell_at(rows, r, source)
            own_source = cited is not None and plain_words(cited) != plain_words(row["source"])
            for k, entry in entries:
                path = entry["path"]
                content = None if r is None else cell_at(rows, r, columns[k])
                here = place if r is None else cells_at(place, [(r, columns[k])])
                places[path] = here
                if content is not None:
                    cell, money = rows[r][columns[k]], values.get("currency")
                    values[path] = read_entry(cell, entry, row["unit"], here, money, findings)
                    changed = values[path] != entry["suggested"] or own_source
                    if own_source and name != "Tests":
                        typed[path] = " ".join(cell_text(cited).split())[:120]
                elif r is not None and (r, columns[k]) in book.no_result(name):
                    waiting.append((r, columns[k]))
                    continue
                else:
                    changed = False
                    if entry["need"] == "always":
                        empty.append(((r, columns[k]), entry))
                    elif not path.startswith("tests.energy_pct"):
                        values[path] = entry["suggested"]
                listed = entry["kind"] not in ("text", "yes or no") and name != "Tests"
                if listed and not changed and values.get(path) is not None:
                    label = row["label"] + (f", {entry['tag']}" if entry["tag"] else "")
                    value = with_unit(entry["suggested"], row["unit"], values.get("currency"))
                    value = value.replace("%", " %")
                    findings.note("suggested", f"{label}, {value}", label, value)
        report_empty(place, empty, waiting, findings)
    inputs = arrange_facts(values, places, findings)
    inputs["sources"] = typed  # what the user wrote into the source cells
    return inputs, places


def report_empty(place, empty, waiting, findings):
    """Add problems for needed cells that are empty and for formulas without a result."""
    if len(empty) > 4:
        names = [f"{cell_name(*cell)} ({entry['what']})" for cell, entry in empty]
        fix = "Fill in the red cells. The note beside each cell says where to find the value."
        findings.problem(place, f"{len(empty)} needed cells are empty, namely {some(names)}.", fix)
    else:
        for cell, entry in empty:
            text = f"The {entry['what']} is empty."
            findings.problem(cells_at(place, [cell]), text, entry["fix"])
    if waiting:
        formula_problem(cells_at(place, waiting), len(waiting), findings)


def formula_problem(place, count, findings):
    """Add the problem of formulas that were saved without a result."""
    text = "There is a formula without a saved result."
    if count > 1:
        text = "There are formulas without a saved result."
    fix = "Open the workbook in Excel, save it once and close it, or type the numbers."
    findings.problem(place, text, fix)


def arrange_facts(values, places, findings):
    """Put the values into the form of the inputs and check them against each other."""
    get = values.get
    inputs = {"name": get("name") or "Run 1"}
    for sheet, _, _, _, entry in input_places():
        path = entry["path"].split(".")
        if sheet == "Tests" or path[0] in ("grid_other", "name"):
            continue
        target = inputs
        for part in path[:-1]:
            target = target.setdefault(part, {})
        target[path[-1]] = get(entry["path"])
    inputs["grid_other"] = [
        x for x in (get("grid_other.0"), get("grid_other.1")) if x is not None
    ]
    if places and not inputs["grid_other"]:
        findings.note("left out", "Other grid emission factors, because none is entered")
    if inputs["currency"] == "USD":
        if inputs["usd_rate"] not in (None, 1):
            text = f"The currency is USD, but the value of 1 USD is {shown(inputs['usd_rate'])}."
            fix = "Choose the currency in which you enter the prices. For USD, clear this cell."
            findings.problem(places.get("usd_rate", ""), text, fix)
        inputs["usd_rate"] = 1.0
    if inputs["night_price"] is None and inputs["day_price"] is not None:
        inputs["night_price"] = inputs["day_price"]
        findings.note("suggested", "Electricity price at night, same as by day",
                      "Electricity price at night", "same as by day")  # fmt: skip
    battery, ev = inputs["battery"], inputs["ev"]
    size = battery["kwh"]
    if size:
        if battery["step"] is None:
            battery["step"] = max(round(0.08 * size, 1), 0.1)
            value = f"{shown(battery['step'])} kWh"
            label = "Step between battery sizes"
            findings.note("suggested", f"{label}, {value}", label, value)
        if battery["largest"] is None:
            battery["largest"] = round(3 * size, 1)
            value = f"{shown(battery['largest'])} kWh"
            label = "Largest battery size tested"
            findings.note("suggested", f"{label}, {value}", label, value)
        elif battery["largest"] < size:
            text = (
                f"The largest battery size tested is {shown(battery['largest'])} kWh, but the "
                f"battery has {shown(size)} kWh."
            )
            fix = "Enter a larger size, or clear the cell."
            findings.problem(places.get("battery.largest", ""), text, fix)
    if size and battery["price_kwh"] and ev["price"]:
        if size * battery["price_kwh"] >= ev["price"]:
            text = "The battery costs more than the electric vehicle."
            fix = "Enter the vehicle price including its battery, and the battery price per kWh."
            findings.problem(places.get("ev.price", ""), text, fix)
    if inputs["open_h"] is not None and inputs["close_h"] is not None:
        if inputs["close_h"] <= inputs["open_h"]:
            text = "The depot closes before it opens."
            fix = "Enter both times on the same day. For midnight type 24:00 as the closing time."
            findings.problem(places.get("close_h", ""), text, fix)
    inputs["tests"] = arrange_tests(values, inputs, places, findings)
    check_charger(inputs, places, findings)
    return inputs


def check_charger(inputs, places, findings):
    """Leave out the DC charger if none is entered, or ask for the rest of its data."""
    dc = inputs["dc"]
    facts = {"kw": "power", "price": "price", "life": "life"}
    empty = [k for k in facts if dc[k] is None]
    cells = [places[f"dc.{k}"] for k in facts if f"dc.{k}" in places]
    if any(p["place"] in cells for p in findings.problems):
        return
    if len(empty) == 3:
        inputs["dc"] = None
        only_dc = [x["label"] for x in battery_rows() if isinstance(x, dict)
                   and x["key"] in ("slow_at", "tail_min", "dc_wear")]  # fmt: skip
        findings.notes = [n for n in findings.notes if n["label"] not in only_dc]
        if cells and "S4" in inputs["tests"]["options"]:
            findings.note("left out", f"{OPTION_NAMES['S4']}, because no DC charger is entered")
    elif empty:
        verb = "is" if len(empty) == 1 else "are"
        text = f"The {some([facts[k] for k in empty])} of the DC charger {verb} missing."
        fix = "Enter all three values, or clear all three cells to leave out fast charging."
        findings.problem(places.get(f"dc.{empty[0]}", ""), text, fix)


def arrange_tests(values, inputs, places, findings):
    """The settings of the sheet Tests, with suggested values where a row is empty."""

    def several(key):
        """All values of a row, each only once."""
        row = [values.get(f"tests.{key}.{k}") for k in range(4)]
        return sorted({x for x in row if x is not None})

    def suggest(label, value):
        """Note a suggested value."""
        findings.note("suggested", f"{label}, {value}", label, value)

    known = bool(values)
    stop = inputs["stop_min"]
    service = [x for x in several("service_min") if x != stop]
    if not service and stop is not None:
        service = [round(stop + x, 6) for x in (-1, 1, 2) if stop + x > 0]
        if known:
            suggest("Other service times per stop", f"{some([shown(x) for x in service])} min")
    energy = [x for x in several("energy_pct") if x != 0]
    if not energy:
        energy = [-20.0, -10.0, 10.0, 20.0]
        if known:
            suggest("Change in the energy use", "-20, -10, 10 and 20 %")
    options = ["S1"] + [k for k in OPTIONS[1:] if values.get(f"option.{k}", "yes") != "no"]
    for k in OPTIONS[1:]:
        if k not in options:
            findings.note("left out", f"{OPTION_NAMES[k]}, as chosen in the sheet Tests")
    if len(options) == 1:
        fix = "Type yes for at least one option from S2 to S5."
        findings.problem("Sheet Tests", "No electric option is chosen.", fix)
    now = dict(
        ice_price=inputs["ice"]["price"],
        ev_price=inputs["ev"]["price"],
        battery_kwh=inputs["battery"]["price_kwh"],
    )
    prices = {k: values.get(f"tests.prices.{k}") for k in now}
    if any(x is not None for x in prices.values()):
        prices = {k: now[k] if x is None else x for k, x in prices.items()}
        size = inputs["battery"]["kwh"]
        if None not in (size, *prices.values()) and (
            prices["battery_kwh"] * size >= prices["ev_price"]
        ):
            text = "With the other prices, the battery costs more than the electric vehicle."
            fix = "Enter the vehicle price including its battery, and the battery price per kWh."
            findings.problem(places.get("tests.prices.ev_price", "Sheet Tests"), text, fix)
    else:
        prices = None
        if known:
            findings.note("left out", "Test with other prices, because none are entered")
    return dict(
        level=values.get("tests.level"),
        options=options,
        service_min=service,
        energy_pct=energy,
        prices=prices,
        sizes=several("sizes") or None,
        distances=several("distances") or None,
        groups=values.get("tests.groups") or 5,
    )


def read_csv_rows(path, findings):
    """Read a CSV file with commas, semicolons or tabs. Returns its rows and number style."""
    try:
        data = path.read_bytes()
    except OSError:
        text = "The file cannot be read. It may be open in another program."
        findings.problem(path.name, text, "Close the file and check again.")
        return None, ""
    for code in ("utf-16",) if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(code)
            break
        except UnicodeDecodeError:
            text = data.decode("latin-1")
    lines = text.splitlines()
    skip = 1 if lines and lines[0].lower().startswith("sep=") else 0
    head = next((x for x in lines[skip:] if x.strip(" ,;\t")), "")
    mark = max(";,\t", key=head.count)
    table = list(csv.reader(io.StringIO("\n".join(lines[skip:])), delimiter=mark))
    style, wide = "", len(table[0]) if table else 0
    if mark == "," and sum(len(x) > wide for x in table) > len(table) / 2:
        text = "The lines have more commas than the heading, probably because of decimal commas."
        fix = "Save the file again with semicolons between the columns, or with decimal points."
        findings.problem(path.name, text, fix)
        return None, ""
    if mark != ",":
        points = any(re.fullmatch(r"\s*-?\d+\.\d+\s*", x) for row in table for x in row)
        commas = any(re.fullmatch(r"\s*-?\d+,\d+\s*", x) for row in table for x in row)
        style = "mixed" if points and commas else "comma" if commas else ""
    rows = [()] * skip + [[CsvCell(x if x.strip() else None, None) for x in row] for row in table]
    while rows and all(c.value is None for c in rows[-1]):
        rows.pop()
    return rows, style


def find_columns(rows, columns):
    """Find the row with the headings. Returns its number, the columns and the other headings."""
    known = {word: key for key, (_, words) in columns.items() for word in words.split("|")}
    best = (0, 0, {})
    for r, cells in enumerate(rows[:40]):
        found = {}
        for c, cell in enumerate(cells):
            key = known.get(plain_words(cell.value)) if isinstance(cell.value, str) else None
            if key:
                found.setdefault(key, c)
        if len(found) > best[0]:
            best = (len(found), r, found)
    _, r, found = best
    others = {
        c: str(cell.value)
        for c, cell in enumerate(rows[r] if rows else ())
        if found and c not in found.values() and not is_blank(cell.value)
    }
    return r, found, others


def note_other_columns(name, rows, head, found, others, findings):
    """Say which columns are not used, and warn if one of them looks like personal data."""
    from openpyxl.utils import get_column_letter

    personal, unused = [], []
    width = max((len(cells) for cells in rows[head:]), default=0)
    for c in range(width):
        if c in found.values():
            continue
        contents = [cell_at(rows, r, c) for r in range(head + 1, len(rows))]
        texts = [str(x) for x in contents if x is not None]
        if not texts:
            continue
        title = f"column {get_column_letter(c + 1)}"
        if c in others:
            title += f' ("{others[c].strip()[:30]}")'
        looks = [x for x in texts if re.search(r"@\w|[^\W\d_]{2,}\W+[^\W\d_]{2,}", x)]
        phones = [x for x in texts if re.fullmatch(r"\+?[\d ()/.-]*", x)
                  and 9 <= len(re.sub(r"\D", "", x)) <= 15]  # fmt: skip
        words = set(plain_words(others.get(c, "")).split())
        if words & PERSONAL_WORDS or 2 * max(len(looks), len(phones)) > len(texts):
            personal.append(title)
        else:
            unused.append(title)
    if personal:
        text = f"{name}, {some(personal)} may hold personal data such as names, addresses or phone "
        text += "numbers. The program does not need or use this. Delete it before you share files"
        findings.note("warning", text)
    if unused:
        findings.note("corrected", f"{name}, {some(unused)} not used, because it is not needed")


def row_words(place, numbers):
    """Rows in a message, such as rows 18 and 44. Counted from 0. A CSV file has lines."""
    word = "line" if place.endswith(".csv") else "row"
    return f"{word}{'' if len(numbers) == 1 else 's'} {some([n + 1 for n in numbers])}"


def rows_at(place, numbers):
    """Place in a message, such as Sheet Orders, rows 18 and 44."""
    return f"{place}, {row_words(place, numbers)}"


def number_problems(place, bad, contents, advice, findings, what):
    """Join cells of one column that hold no clear number into one problem for each reason."""
    for remark in ("words", "two", "date", "error"):
        numbers = bad.get(remark, [])
        if not numbers:
            continue
        text, fix = unreadable(remark, contents[numbers[0]])
        if len(numbers) > 1:
            text = {
                "words": f"The {what} is not a number.",
                "two": f"The {what} can be read in two ways, for example "
                f'"{contents[numbers[0]]}".',
                "date": f"Excel reads the {what} as a date.",
                "error": f"The formula for the {what} gives an error.",
            }[remark]
            if remark == "two":
                fix = "Type the numbers without a comma or point for thousands."
        findings.problem(rows_at(place, numbers), text, f"{fix} {advice}".strip())


def read_list(book, name, columns, list_file, ask, findings):
    """Choose between a sheet and its CSV file and find the columns.

    Returns the place for messages, all rows, the number of the heading row, the columns and the
    number style, or None if there is no list or if it has a problem.
    """
    found = {}
    rows = book.sheet(name)
    if rows is not None:
        head, cols, others = find_columns(rows, columns)
        filled = any(cell_at(rows, r, c) is not None for r in range(head + 1, len(rows))
                     for c in range(len(rows[r])))  # fmt: skip
        if filled:
            found["workbook"] = (f"Sheet {name}", rows, head, cols, others, "mixed")
    if list_file and list_file.exists():
        rows_csv, style = read_csv_rows(list_file, findings)
        if rows_csv is None:
            return None
        if len(rows_csv) > 1:
            head, cols, others = find_columns(rows_csv, columns)
            found["csv"] = (list_file.name, rows_csv, head, cols, others, style)
    if len(found) == 2:
        question = f"There are {name.lower()} in the workbook and in {list_file.name}. "
        question += "Which ones should be used?"
        mark = (list_file, list_file.stat().st_mtime_ns)
        reply = ask_once(ask, question, ["workbook", "csv"], mark)
        if reply is None:
            text = f"There are {name.lower()} in the workbook and in {list_file.name}."
            fix = f"Clear the sheet {name}, or delete {list_file.name}."
            findings.problem(f"Sheet {name}", text, fix)
            return None
        found = {reply: found[reply]}
        used = "the workbook" if reply == "workbook" else list_file.name
        findings.note("found", f"{name} are read from {used}, as chosen")
    if not found:
        if rows is None:
            findings.lost.append((f"Sheet {name}", "The sheet is missing or has another name."))
        return None
    place, rows, head, cols, others, style = next(iter(found.values()))
    missing = [title for key, (title, _) in columns.items() if key not in cols]
    if missing:
        text = f'The column "{missing[0]}" is missing.'
        if len(missing) > 1:
            text = f"The columns {some([repr(x) for x in missing])} are missing.".replace("'", '"')
        if others:
            text += f" The headings {some(others.values())} were found but not understood."
        if place.startswith("Sheet"):
            findings.lost.append((place, text))
        else:
            fix = "The first line has to be order_id,location_id,weight_kg."
            findings.problem(place, text, fix)
        return None
    note_other_columns(place, rows, head, cols, others, findings)
    return place, rows, head, cols, style


def read_orders(book, folder, ask, findings):
    """Read the orders from the sheet or from orders.csv as number, location and weight."""
    before = len(findings.problems) + len(findings.lost)
    chosen = read_list(book, "Orders", ORDER_COLUMNS, folder / ORDER_FILE, ask, findings)
    if chosen is None:
        if len(findings.problems) + len(findings.lost) == before:
            fix = "Enter order number, location number and weight in kg, or put the file "
            fix += f"{ORDER_FILE} into the same folder."
            findings.problem("Sheet Orders", "There are no orders.", fix)
        return []
    place, rows, head, cols, style = chosen
    title = plain_words(rows[head][cols["kg"]].value).split()
    if OTHER_WEIGHTS & set(title) and "kg" not in title:
        text = f'The heading of the weights is "{rows[head][cols["kg"]].value}".'
        findings.problem(place, text, 'Enter the weights in kg, with the heading "Weight (kg)".')
    orders, seen, bad, contents, gaps, skipped = [], {}, {}, {}, 0, 0
    nameless, texts, changed, first_change = [], 0, 0, ""
    for r in range(head + 1, len(rows)):
        number, spot, kg = (cell_at(rows, r, cols[k]) for k in ("order", "place", "kg"))
        if number is None and spot is None and kg is None:
            gaps += 1
            continue
        skipped, gaps = skipped + gaps, 0
        cells = rows[r]
        codes = []
        for key, content in (("order", number), ("place", spot)):
            look = cells[cols[key]].number_format if content is not None else None
            code, new = clean_code(content, look)
            if isinstance(content, datetime.date) or code.startswith("#"):
                bad.setdefault("code", []).append(r)
                code, new = f"ROW {r + 1}", False
            if new:
                changed += 1
                first_change = first_change or f'"{str(content).strip()}" as {code}'
            codes.append(code)
        if not codes[0]:
            nameless.append(r)
            codes[0] = f"ROW {r + 1}"
        elif codes[0] in seen:
            seen[codes[0]].append(r)
        else:
            seen[codes[0]] = [r]
        if not codes[1]:
            bad.setdefault("place", []).append(r)
        elif codes[1] == "DEPOT":
            bad.setdefault("depot", []).append(r)
        weight, remark = read_number(kg, "kg", style)
        contents[r] = kg
        texts += remark == "text" and place.startswith("Sheet")
        if weight is None:
            if remark == "empty" and place.startswith("Sheet") and (
                (r, cols["kg"]) in book.no_result("Orders")
            ):
                remark = "formula"
            bad.setdefault(remark, []).append(r)
        elif weight <= 0:
            bad.setdefault("zero", []).append(r)
        elif r not in bad.get("code", []):
            orders.append([codes[0], codes[1], weight])
    delete = "or delete the row." if place.startswith("Sheet") else "or delete the line."
    if "place" in bad:
        text = "The location number is empty."
        fix = f"Enter it, {delete} Merged cells have to be separated."
        findings.problem(rows_at(place, bad["place"]), text, fix)
    if "code" in bad:
        text = "An order or location number was changed into a date or an error by Excel."
        fix = "Set the format of the cell to Text and type the number again."
        findings.problem(rows_at(place, sorted(set(bad["code"]))), text, fix)
    if "depot" in bad:
        text = "The location is the depot itself."
        fix = "Delete orders that were collected at the depot, or correct the location number."
        findings.problem(rows_at(place, bad["depot"]), text, fix)
    if "empty" in bad:
        fix = f"Enter the weight in kg, for example from the product list, {delete}"
        findings.problem(rows_at(place, bad["empty"]), "The weight is empty.", fix)
    if "zero" in bad:
        fix = f"Enter the weight in kg, for example from the product list, {delete}"
        findings.problem(rows_at(place, bad["zero"]), "The weight is 0 or negative.", fix)
    if "formula" in bad:
        formula_problem(rows_at(place, bad["formula"]), len(bad["formula"]), findings)
    number_problems(place, bad, contents, "The unit is kg.", findings, "weight")
    twice = [f"{k} ({row_words(place, v)})" for k, v in seen.items() if len(v) > 1]
    if twice:
        text = f"The same order number is there more than once, namely {some(twice)}."
        fix = "Delete the repeated order. If these are different orders, give each its own number."
        findings.problem(place, text, fix)
    name = place.replace("Sheet ", "")
    if skipped:
        findings.note("corrected", f"{name}, {plural(skipped, 'empty row')} skipped")
    if place.startswith("Sheet"):
        filled = {r + 1 for r in range(head + 1, len(rows)) if cell_at(rows, r, cols["place"])}
        hidden = filled & book.hidden_rows("Orders")
        if hidden:
            words = plural(len(hidden), "hidden row is", "hidden rows are")
            findings.note("warning", f"{name}, {words} included. Delete rows that do not count")
    if texts:
        words = plural(texts, "weight")
        findings.note("corrected", f"{name}, {words} stored as text read as numbers")
    if changed:
        words = plural(changed, "order or location number", "order or location numbers")
        text = f"{name}, {words} written in one way, for example {first_change}"
        findings.note("corrected", text)
    if nameless:
        text = f"{rows_at(name, nameless)}, the order number is empty. The row number is used"
        findings.note("warning", text)
    codes = {o[1] for o in orders}
    wordy = [x for x in codes if re.search(r"[^\W\d_]{2,}\W+[^\W\d_]{2,}", x)]
    if codes and 2 * len(wordy) > len(codes):
        text = f"{name}, the location numbers look like names or addresses. They are shown in the "
        findings.note("warning", text + "report. Use numbers such as C001 instead")
    return orders


def check_loads(orders, inputs, ask, findings):
    """Compare the weights with the payload of the vehicles, to find a wrong unit."""
    loads = [inputs[k]["payload"] for k in ("ice", "ev") if inputs[k]["payload"]]
    if not loads or not orders:
        return
    limit = min(loads)
    heavy = [o for o in orders if o[2] > limit]
    if 2 * len(heavy) >= len(orders):
        text = "Half of the orders or more are heavier than the vehicle can carry."
        if 0.0001 <= statistics.median(o[2] for o in orders) / 1000 / limit <= 1:
            text += " The weights look like grams."
    else:
        heavy = [o for o in heavy if o[2] > 10 * limit]
        if not heavy:
            return
        names = [f"{o[0]} with {o[2]:,.0f} kg" for o in heavy]
        text = f"More than ten vehicles would be needed for one order, namely {some(names, 3)}."
    question = f"{text}\nOne vehicle carries up to {shown(limit)} kg. Are all weights in kg?"
    if max(o[2] for o in heavy) <= 1000 * limit:
        if ask_once(ask, question, ["y", "n"], sorted(o[2] for o in heavy)[:20]) == "y":
            findings.note("found", "Very heavy orders are used, as confirmed")
            return
    fix = f"Enter the weights in kg. One vehicle carries up to {shown(limit)} kg."
    findings.problem("Sheet Orders", text, fix)


def read_locations(book, places, findings):
    """Read the coordinates of the depot and of all locations with an order."""
    if book.sheet("Locations") is None:
        return {}
    chosen = read_list(book, "Locations", PLACE_COLUMNS, None, None, findings)
    if chosen is None:
        return {}
    place, rows, head, cols, style = chosen
    wanted, coordinates, lines = set(places), {}, {}
    bad, contents, twice, outside, texts = {}, {}, [], [], 0
    for r in range(head + 1, len(rows)):
        content = cell_at(rows, r, cols["place"])
        look = rows[r][cols["place"]].number_format if content is not None else None
        code = clean_code(content, look)[0]
        pair = []
        for key in ("lat", "lon"):
            content = cell_at(rows, r, cols[key])
            value, remark = read_number(content, "", style)
            if remark == "empty" and (r, cols[key]) in book.no_result("Locations"):
                remark = "formula"
            if value is None and remark != "empty" and (code in wanted or not code):
                contents.setdefault(r, content)
                if r not in bad.setdefault(remark, []):
                    bad[remark].append(r)
            texts += remark == "text"
            pair.append(value)
        if code not in wanted:
            if not code and pair != [None, None]:
                bad.setdefault("place", []).append(r)
            continue
        if None in pair:
            continue
        if not (abs(pair[0]) <= 90 and abs(pair[1]) <= 180):
            outside.append((code, r, pair))
        elif code in coordinates and coordinates[code] != pair:
            twice.append(f"{code} (rows {lines[code] + 1} and {r + 1})")
        else:
            coordinates[code], lines[code] = pair, r
    if "place" in bad:
        fix = "Enter the location number, or delete the row."
        findings.problem(rows_at(place, bad["place"]), "The location number is empty.", fix)
    if "formula" in bad:
        formula_problem(rows_at(place, bad["formula"]), len(bad["formula"]), findings)
    advice = "Coordinates are decimal degrees such as 52.1124."
    number_problems(place, bad, contents, advice, findings, "coordinate")
    if twice:
        text = f"The same location has two different coordinates, namely {some(twice)}."
        findings.problem(place, text, "Keep the correct row and delete the other one.")
    if outside:
        swapped = all(abs(p[1]) <= 90 and abs(p[0]) <= 180 for _, _, p in outside)
        text = "The latitude has to be between -90 and 90, the longitude between -180 and 180."
        fix = "Check the decimal point. A latitude looks like 52.1124."
        if swapped:
            text = "Latitude and longitude seem to be exchanged."
            fix = "Enter the latitude in its column and the longitude in the other one."
        findings.problem(rows_at(place, [r for _, r, _ in outside]), text, fix)
    if texts:
        words = plural(texts, "coordinate")
        findings.note("corrected", f"Locations, {words} stored as text read as numbers")
    check_coordinates(coordinates, lines, place, findings)
    return coordinates


def straight_km(a, b):
    """Distance in a straight line between two coordinates in km."""
    lat1, lon1, lat2, lon2 = (math.radians(x) for x in (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2
    h += math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


def check_coordinates(coordinates, lines, place, findings):
    """Find coordinates that are far from the depot, and exchanged latitude and longitude."""
    depot = coordinates.get("DEPOT")
    if depot is None:
        return
    away = {k: straight_km(depot, c) for k, c in coordinates.items() if k != "DEPOT"}
    far = [k for k, km in away.items() if km > 300]
    swapped = [
        k for k in far
        if abs(coordinates[k][1]) <= 90 and straight_km(depot, coordinates[k][::-1]) < 150
    ]  # fmt: skip
    others = [k for k in far if k not in swapped]
    if swapped:
        text = f"Latitude and longitude seem to be exchanged for {some(swapped)}."
        fix = "Enter the latitude in its column and the longitude in the other one."
        findings.problem(rows_at(place, [lines[k] for k in swapped]), text, fix)
    if others and 2 * len(others) > len(away) and len(away) > 2:
        text = f"Most locations are far from the depot, {others[0]} for example "
        text += f"{away[others[0]]:,.0f} km. The coordinates of the depot may be wrong."
        fix = "Check latitude and longitude of DEPOT."
        findings.problem(rows_at(place, [lines["DEPOT"]]), text, fix)
        coordinates.pop("DEPOT")
        others = []
    elif others:
        text = f"{others[0]} is {away[others[0]]:,.0f} km from the depot."
        if len(others) > 1:
            text = f"These locations are more than 300 km from the depot, namely {some(others)}."
        findings.problem(
            rows_at(place, [lines[k] for k in others]), text, "Check latitude and longitude."
        )
    for k in swapped + others:  # not used for further checks
        coordinates.pop(k)
    if abs(depot[0]) > 72 and abs(depot[1]) <= 72:
        text = f"Locations, the depot is at latitude {depot[0]:g}, close to a pole. Check that "
        findings.note("warning", text + "latitude and longitude are not exchanged")


def report_lost(path, ask, findings):
    """Name missing sheets, rows and columns, and offer an empty workbook to copy them from."""
    if not findings.lost:
        return
    spare = path.with_name(f"{path.stem}_empty.xlsx")
    if not spare.exists():
        question = f"Create the empty workbook {spare.name}, to copy the missing parts from?"
        parts = some([f"{place}: {text}" for place, text in findings.lost], 3)
        if ask(f"Parts of the workbook are missing. {parts}\n{question}", ["y", "n"]) == "y":
            create_workbook(spare)
    fix = "Use the names of the original workbook again."
    if spare.exists():
        fix = f"Give it its old name again, or copy it from {spare.name}."
    findings.problems[:0] = [
        dict(place=place, problem=text, fix=fix) for place, text in findings.lost
    ]


def check_sense(inputs, places, findings):
    """Look for values that can be read but are probably wrong, such as a price in cents."""
    ice, ev, battery = inputs["ice"], inputs["ev"], inputs["battery"]
    if inputs["usd_rate"]:
        check_prices(inputs, places, findings)
    else:
        text = "Prices in USD, because no exchange rate is entered in the sheet General"
        findings.note("left out", text)
        compare_prices(inputs, findings)
    for key, what in (("price", "prices"), ("maint", "maintenance costs")):
        a, b = ice[key], ev[key]
        if max(a, b) > 10 * min(a, b) > 0:
            text = f"The {what} of both vehicles are very different, {shown(a)} and {shown(b)} "
            findings.note("warning", text + inputs["currency"])
    litres, kwh = 100 / ice["economy"], 100 * battery["kwh"] / ev["range"]
    if not 0.8 <= kwh / litres <= 8:
        text = f"The electric vehicle would need {kwh:.3g} kWh per 100 km and the conventional one "
        text += f"{litres:.3g} litres. Check the battery capacity, the range and the km per litre"
        findings.note("warning", text)
    if inputs["min_paid_h"] > inputs["close_h"] - inputs["open_h"]:
        findings.note("warning", "Drivers are paid for more hours than the depot is open")
    weights = [o[2] for o in inputs["orders"]]
    if weights and statistics.median(weights) < 0.1:
        text = f"Half of the orders weigh less than {shown(0.1)} kg. Enter the weights in kg"
        findings.note("warning", text)


def check_prices(inputs, places, findings):
    """Compare every price with a wide range of usual prices in USD."""
    money, rate, count, found = inputs["currency"], inputs["usd_rate"], 0, []
    for _, _, _, row, entry in input_places():
        value = value_at(inputs, entry["path"]) if entry["usd"] else None
        if not value:
            continue
        count += 1
        low, high = entry["usd"]
        if not low <= value / rate <= high:
            text = f"{places.get(entry['path'], '')}, the {entry['what']} is "
            dollars = f"{value / rate:,.0f}" if value / rate >= 100 else f"{value / rate:.3g}"
            text += f"{with_unit(value, row['unit'], money)}, or {dollars} USD. Usual are "
            found.append(f"{text}{low:,g} to {high:,g} USD. Check the unit")
    if len(found) > count / 2:
        text = f"Most prices are unusual in USD. Check the exchange rate, 1 USD = {shown(rate)} "
        found = [text + money]
    for text in found:
        findings.note("warning", text)


def compare_prices(inputs, findings):
    """Compare prices with each other, if there is no exchange rate."""
    money, fuel, power, wage = (inputs[k] for k in ("currency", "fuel_price", "day_price", "wage"))
    ev, battery = inputs["ev"], inputs["battery"]

    def compare(value, low, high, text):
        """Add a warning if the value is outside the limits."""
        if not low <= value <= high:
            findings.note("warning", text)

    same = f"Enter both in {money}, not in cents or thousands"
    text = f"One litre of fuel costs {shown(fuel)} {money} and one "
    compare(power / fuel, 0.005, 4, text + f"kWh by day {shown(power)} {money}. {same}")
    text += f"hour of a driver {shown(wage)} {money}. Enter the cost per hour, not per month"
    compare(wage / fuel, 0.15, 150, text)
    for vehicle, name in ((inputs["ice"], "conventional"), (ev, "electric")):
        text = f"The {name} vehicle costs {shown(vehicle['price'])} {money} and one hour of a "
        compare(vehicle["price"] / wage, 40, 300000, text + f"driver {shown(wage)} {money}. {same}")
    share = battery["price_kwh"] * battery["kwh"] / ev["price"]
    text = f"The battery costs only {100 * share:.1g}% of the price of the electric vehicle. "
    compare(share, 0.02, 1, text + "Check the battery price per kWh")
    if inputs["carbon_tonne"]:
        text = f"The carbon price is {shown(inputs['carbon_tonne'])} {money}. "
        compare(inputs["carbon_tonne"] / fuel, 0.8, 5000, text + "Enter it per tonne, not per kg")


def read_and_check(path, ask):
    """Read the workbook and the CSV files beside it, clean them and check them.

    Returns the inputs or None, the notes and the problems. The files are never changed.
    """
    path, findings = Path(path), Findings()
    for name in (ORDER_FILE, DISTANCE_FILE):
        for other in sorted(x.name for x in path.parent.glob("*") if x.name != name):
            if other.lower() in (name, f"{name}.txt") and not (path.parent / name).exists():
                text = f"The file has the name {other}, so it would not be used."
                fix = f"Rename it to {name}. Windows can hide the ending of a name in the Explorer."
                findings.problem(other, text, fix)
    book = open_book(path, ask, findings)
    if book is None:
        return None, findings.notes, findings.problems
    inputs, places = read_facts(book, findings)
    before = len(findings.problems) + len(findings.lost)
    orders = read_orders(book, path.parent, ask, findings)
    complete = before == len(findings.problems) + len(findings.lost)
    inputs["orders"] = orders
    inputs["places"] = ["DEPOT"] + sorted({o[1] for o in orders if o[1] not in ("", "DEPOT")})
    check_loads(orders, inputs, ask, findings)
    inputs["coordinates"] = read_locations(book, inputs["places"], findings)
    inputs.update(km=None, min=None, source="own", times_from_speed=False)
    count = len(inputs["places"]) - 1
    sizes = [x for x in inputs["tests"]["sizes"] or [] if x > count]
    if sizes and count and complete:
        text = f"The order volume {some(sizes)} is larger than the number of locations ({count})."
        fix = "Enter smaller numbers, or clear the row."
        findings.problem(places.get("tests.sizes.0", "Sheet Tests"), text, fix)
    if count:
        read_distances(book, path.parent, inputs, places, ask, findings)
    report_lost(path, ask, findings)
    if not findings.problems:
        check_sense(inputs, places, findings)
    return (None if findings.problems else inputs), findings.notes, findings.problems

# Distances from tables of the user, openrouteservice and Google Maps

DISTANCE_FILE = "distances.csv"
INFO_FILE = "distances_info.json"  # source, date and coordinates that belong to the list
PART_FILE = "distances_part.json"  # what was received before a request was interrupted
DISTANCE_COLUMNS = {
    "from": ("from", "from|from location|from location id|from id|origin|start"),
    "to": ("to", "to|to location|to location id|to id|destination|end"),
    "km": ("km", "km|distance|distance km|distance in km|road distance|road distance km"),
    "min": (
        "min",
        "min|minutes|time|time min|duration|duration min|travel time|travel time min|driving time",
    ),
}

# openrouteservice, hosted by HeiGIT. The former address api.openrouteservice.org was removed in
# November 2026. The limits of the free plan are listed at account.heigit.org/info/plans
ORS_URL = "https://api.heigit.org/openrouteservice/v2/matrix/driving-car"
ORS_SIDE = 59  # 59 x 59 locations, at most 3,500 distances are allowed in one request
ORS_PER_MINUTE = 40
ORS_PER_DAY = 500
# Google Maps, Routes API. It allows 625 distances per request and 3,000 per minute
GOOGLE_URL = "https://routes.googleapis.com/distanceMatrix/v2:computeRouteMatrix"
GOOGLE_SIDE = 25
GOOGLE_PER_MINUTE = 3000
# distances per month without charge, then the largest number and USD per 1,000 of each price step
GOOGLE_PRICES = {
    "n": (10_000, [(1e5, 5.0), (5e5, 4.0), (1e6, 3.0), (5e6, 1.5), (1e99, 0.38)]),
    "y": (5_000, [(1e5, 10.0), (5e5, 8.0), (1e6, 6.0), (5e6, 3.0), (1e99, 0.75)]),
}
GOOGLE_PRICE_DATE = "December 2026"
ANSWER_LIMIT = 90.0  # seconds to wait for one answer
RETRY_WAITS = [3, 10, 30]  # seconds before the next try after a server error
MINUTE = 62.0  # seconds of the window for the limits per minute, with a small reserve
GOOGLE_RECEIVED = {}  # kept in memory only, so an interrupted request is not paid twice


class ServiceStop(Exception):
    """A map service gave no usable answer. Holds the text for the user, never the key."""

    def __init__(self, text, fix, place="Distances"):
        super().__init__(text)
        self.text, self.fix, self.place = text, fix, place


# Tables and lists of the user


def read_table(book, name, findings):
    """Find the square table in a sheet. Returns None if it is empty and False if it is unclear."""
    rows, place = book.sheet(name), f"Sheet {name}"
    if rows is None:
        return None
    depots = [
        (r, c) for r, cells in enumerate(rows) for c, cell in enumerate(cells)
        if isinstance(cell.value, str) and cell.value.strip().upper() == "DEPOT"
    ]  # fmt: skip
    if not depots:
        numbers = sum(
            isinstance(c.value, (int, float)) for cells in rows[HEAD_ROW:] for c in cells
        )
        if numbers < 2:
            return None
        text = "The table has no row and no column with the name DEPOT."
        fix = "Write DEPOT in the first column and in the first row, where the depot belongs."
        findings.problem(place, text, fix)
        return False
    head, side = min(r for r, _ in depots), min(c for _, c in depots)
    if len(depots) == 1:  # one of the two names is missing
        used = [c for cells in rows[head:] for c, x in enumerate(cells) if not is_blank(x.value)]
        if side == min(used):
            head = max((r for r in range(head) if len([
                x for x in rows[r] if not is_blank(x.value)]) > 2), default=head - 1)  # fmt: skip
        else:
            side = min(used)
    lines, columns, twice = {}, {}, []
    for r in range(head + 1, len(rows)):
        if cell_at(rows, r, side) is not None:
            code = clean_code(rows[r][side].value, rows[r][side].number_format)[0]
            twice += [cell_name(r, side)] if code in lines else []
            lines.setdefault(code, r)
    for c in range(side + 1, len(rows[head]) if head >= 0 else 0):
        if cell_at(rows, head, c) is not None:
            code = clean_code(rows[head][c].value, rows[head][c].number_format)[0]
            twice += [cell_name(head, c)] if code in columns else []
            columns.setdefault(code, c)
    if all(cell_at(rows, r, c) is None for r in lines.values() for c in columns.values()):
        formulas = {(r, c) for r in lines.values() for c in columns.values()}
        waiting = sorted(formulas & book.no_result(name)) if len(lines) > 1 else []
        if waiting:
            formula_problem(cells_at(place, waiting), len(waiting), findings)
            return False
        return None
    if twice:
        text = "The same location number is there twice."
        fix = "Delete the repeated row and column."
        findings.problem(f"{place}, cells {some(twice)}", text, fix)
        return False
    return dict(name=name, place=place, rows=rows, lines=lines, columns=columns)


def table_values(book, table, places, findings):
    """Values of a table in the order of the places. Empty and unclear cells are None."""
    rows, name = table["rows"], table["name"]
    values, bad, texts, blank, diagonal = [], {}, 0, [], 0
    columns = [table["columns"].get(b) for b in places]
    for i, a in enumerate(places):
        r, line = table["lines"].get(a), []
        cells = rows[r] if r is not None else ()
        for j, c in enumerate(columns):
            content = cells[c].value if c is not None and c < len(cells) else None
            if i == j:
                diagonal += isinstance(content, (int, float)) and content != 0
                line.append(0.0)
            elif type(content) in (int, float):
                line.append(float(content))
            else:
                value, remark = read_number(content, "km" if name == "Distances" else "min")
                if remark == "empty":
                    blank += [(r, c)] if r is not None and c is not None else []
                elif value is None:
                    bad.setdefault(remark, []).append((r, c))
                texts += remark == "text"
                line.append(value)
        values.append(line)
    waiting = sorted(set(blank) & book.no_result(name)) if blank else []
    if waiting:
        formula_problem(cells_at(table["place"], waiting), len(waiting), findings)
    for remark, cells in bad.items():
        text, fix = unreadable(remark, cell_at(rows, *cells[0]))
        findings.problem(cells_at(table["place"], cells), text, fix)
    if texts:
        text = f"{name}, {plural(texts, 'cell')} stored as text read as numbers"
        findings.note("corrected", text)
    if diagonal:
        words = plural(diagonal, "value")
        text = f"{name}, {words} from a location to itself replaced by 0"
        findings.note("corrected", text)
    return values, [] if waiting or bad else blank


def read_distance_list(folder, findings):
    """Read distances.csv. Returns None if there is no list and False if it has a problem."""
    path = folder / DISTANCE_FILE
    if not path.exists():
        return None
    rows, style = read_csv_rows(path, findings)
    if rows is None:
        return False
    if len([x for x in rows if x]) < 2:
        return None
    head, found, others = find_columns(rows, DISTANCE_COLUMNS)
    if not {"from", "to", "km"} <= set(found):
        first = next(x for x in rows if x)
        names = [clean_code(x.value)[0] for x in first]
        text = "The first line has to be from,to,km,min."
        fix = "Write one line for each journey, for example DEPOT,C001,3.2,9."
        if "DEPOT" in names or len(names) > 6:
            text = "This is a square table, but the file needs one line for each journey."
            fix = (
                "Paste the table into the sheets Distances and Travel times and delete this file,\n"
                "or write a list with the first line from,to,km,min."
            )
        findings.problem(DISTANCE_FILE, text, fix)
        return False
    pairs, bad, contents, twice, nameless = {}, {}, {}, [], []
    for r in range(head + 1, len(rows)):
        a, b, km, minutes = (cell_at(rows, r, found.get(k, 999)) for k in DISTANCE_COLUMNS)
        if a is None and b is None and km is None and minutes is None:
            continue
        a, b = clean_code(a)[0], clean_code(b)[0]
        if not a or not b:
            nameless.append(r)
            continue
        numbers = []
        for content, unit in ((km, "km"), (minutes, "min")):
            value, remark = read_number(content, unit, style)
            if value is None and remark != "empty":
                contents.setdefault(r, content)
                bad.setdefault(remark, []).append(r)
            numbers.append(value)
        if a == b:
            pairs.setdefault((a, b), (0.0, 0.0))
        elif pairs.get((a, b), tuple(numbers)) != tuple(numbers):
            twice.append(r)
        else:
            pairs[a, b] = tuple(numbers)
    count = len(findings.problems)
    if nameless:
        text = "The location number is empty."
        findings.problem(rows_at(DISTANCE_FILE, nameless), text, "Enter it, or delete the line.")
    if twice:
        text = "The same journey is there twice with different values."
        findings.problem(rows_at(DISTANCE_FILE, twice), text, "Keep one line for each journey.")
    bad = {k: sorted(set(v)) for k, v in bad.items()}
    number_problems(DISTANCE_FILE, bad, contents, "", findings, "distance or travel time")
    if len(findings.problems) > count:
        return False
    journeys = {k: v for k, v in pairs.items() if k[0] != k[1]}
    if all(v == (None, None) for v in journeys.values()):
        return None
    timed = any(v[1] is not None for v in journeys.values())
    return dict(pairs=pairs, places={x for k in pairs for x in k}, timed=timed)


def read_distance_info(folder, name=INFO_FILE):
    """Read the file beside a list that came from openrouteservice, None if there is none."""
    try:
        info = json.loads((folder / name).read_text(encoding="utf-8"))
        return info if isinstance(info["coordinates"], dict) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def list_totals(pairs):
    """Number and sums of a list, to notice a change by hand."""
    known = [v for k, v in pairs.items() if k[0] != k[1]]
    return dict(
        pairs=len(known),
        km=round(sum(v[0] or 0 for v in known), 1),
        min=round(sum(v[1] or 0 for v in known), 1),
    )


def same_point(a, b):
    """True if two coordinates are equal."""
    return max(abs(a[0] - b[0]), abs(a[1] - b[1])) < 1e-7


def read_distances(book, folder, inputs, facts, ask, findings):
    """Take the distances from the sheets or from distances.csv and check them.

    The km stay None if there are no distances yet but coordinates for all locations.
    """
    places = inputs["places"]
    sheets = [read_table(book, name, findings) for name in TABLE_SHEETS]
    listed = read_distance_list(folder, findings)
    if listed is False or False in sheets:
        return
    if listed and any(sheets):
        path = folder / DISTANCE_FILE
        question = f"There are distances in the workbook and in {path.name}. "
        question += "Which ones should be used?"
        mark = (path, path.stat().st_mtime_ns)
        reply = ask_once(ask, question, ["workbook", "csv"], mark)
        if reply is None:
            text = f"There are distances in the workbook and in {path.name}."
            fix = f"Clear the sheets Distances and Travel times, or delete {path.name}."
            findings.problem("Sheet Distances", text, fix)
            return
        used = "the workbook" if reply == "workbook" else path.name
        findings.note("found", f"Distances are read from {used}, as chosen")
        if reply == "workbook":
            listed = None
    if listed:
        info = read_distance_info(folder)
        if info and places_to_renew(listed, info, inputs, folder, ask, findings):
            inputs["source"] = "openrouteservice"
            return
        if info and set(places[1:]) & set(info["coordinates"]):
            inputs["source"] = "openrouteservice"
            if info.get("totals") and info["totals"] != list_totals(listed["pairs"]):
                text = f"{DISTANCE_FILE} was changed after it came from openrouteservice. If it is "
                text += f"now a list of your own, delete {INFO_FILE}"
                findings.note("warning", text)
        use_list(listed, inputs, ask, findings, facts)
    elif any(sheets):
        source = cell_at(book.sheet("Distances") or [], TABLE_ROW - 2, 1)
        if "openrouteservice" in str(source).lower():
            inputs["source"] = "openrouteservice"
        use_sheets(book, sheets, inputs, ask, findings, facts)
    else:
        need_coordinates(book, inputs, findings)


def three_ways(names):
    """Explain the three ways to give distances."""
    return (
        "Choose one of three ways.\n"
        f"1. openrouteservice. Enter the coordinates of {names} in the sheet Locations. "
        "The key is free.\n"
        "2. Google Maps. Enter the same coordinates. You need your own Google key, which may cost "
        "money.\n"
        "3. Own distances. Fill in the sheets Distances and Travel times, or distances.csv."
    )


def name_lost_sheet(book, name, findings):
    """Name a missing sheet. True if it is missing."""
    if book.sheet(name) is None:
        findings.lost.append((f"Sheet {name}", "The sheet is missing or has another name."))
        return True
    return False


def need_coordinates(book, inputs, findings):
    """Without distances every location needs coordinates."""
    missing = [p for p in inputs["places"] if p not in inputs["coordinates"]]
    if not missing or any(p["place"].startswith("Sheet Locations") for p in findings.problems):
        return
    for name in ("Locations", *TABLE_SHEETS):
        name_lost_sheet(book, name, findings)
    if missing == inputs["places"]:
        findings.problem("Distances", "There are no distances and no coordinates yet.",
                         three_ways("the depot and all locations"))  # fmt: skip
        return
    verb = "has" if len(missing) == 1 else "have"
    text = f"There are no distances yet, and {some(missing)} {verb} no coordinates."
    findings.problem("Sheet Locations", text, three_ways("these locations"))


def places_to_renew(listed, info, inputs, folder, ask, findings):
    """Offer to get the distances of new and moved locations. True if the user agrees."""
    now, before = inputs["coordinates"], info["coordinates"]
    new = [p for p in inputs["places"] if p not in listed["places"] and p in now]
    moved = [
        p for p in inputs["places"]
        if p in now and p in before and p not in new and not same_point(now[p], before[p])
    ]  # fmt: skip
    if not new and not moved:
        return False
    parts = []
    if moved:
        parts.append(f"The coordinates of {some(moved)} changed since {DISTANCE_FILE} was made.")
    if new:
        verb = "is" if len(new) == 1 else "are"
        parts.append(f"{some(new)} {verb} not in {DISTANCE_FILE}.")
    text = " ".join(parts)
    question = f"{text} Get these distances from openrouteservice now?"
    reply = ask_once(ask, question, ["y", "n"], folder)
    if reply is None:
        fix = "Start the program in a terminal and answer y to get these distances again."
        if moved:
            fix += f"\nTo keep the present distances, delete {INFO_FILE}."
        findings.problem(DISTANCE_FILE, text, fix)
        return True
    if reply == "n" and moved:
        text = f"The distances of {some(moved)} still belong to the earlier coordinates"
        findings.note("warning", text)
    return reply == "y"


def similar_code(name, codes):
    """Another spelling of a location number, for example 7 for 007."""
    number = name.lstrip("0")
    return next((x for x in sorted(codes) if x != name and x.lstrip("0") == number), None)


def report_missing_places(place, names, codes, advice, findings):
    """Name the locations that have an order but no distances."""
    if not names:
        return
    if names == ["DEPOT"]:
        text = "The depot is missing. Its name has to be DEPOT."
    elif len(names) == 1:
        text = f"Location {names[0]} has an order but {advice[0]}."
    else:
        text = f"The locations {some(names)} have orders but {advice[0]}."
    near = similar_code(names[-1], codes)
    if near:
        text += f" There is a location {near}. If it is the same one, use one spelling."
    fix = f"{advice[1]} If the number is wrong, correct it in the orders."
    findings.problem(place, text, fix)


def use_list(listed, inputs, ask, findings, facts):
    """Fill km and min of the inputs from distances.csv."""
    places, pairs = inputs["places"], listed["pairs"]
    missing = [p for p in places if p not in listed["places"]]
    if missing:
        fix = "Add a line to and from every other location."
        if inputs["source"] == "openrouteservice":
            fix += "\nOr enter the coordinates in the sheet Locations to get the distances online."
        advice = ("no line in this file", fix)
        report_missing_places(DISTANCE_FILE, missing, listed["places"], advice, findings)
        return
    none = (None, None)
    both = [[(0.0, 0.0) if a == b else pairs.get((a, b), none) for b in places] for a in places]
    km, minutes = ([[x[k] for x in row] for row in both] for k in (0, 1))
    if not listed["timed"]:
        minutes = None

    def where(what, cells):
        """Place of missing values in the list."""
        names = [f"{places[i]} to {places[j]}" for i, j in cells]
        return DISTANCE_FILE, f"The {what} is missing for {some(names)}."

    finish_tables(km, minutes, where, DISTANCE_FILE, inputs, ask, findings, facts)


def use_sheets(book, sheets, inputs, ask, findings, facts):
    """Fill km and min of the inputs from the sheets Distances and Travel times."""
    places, count = inputs["places"], len(findings.problems)
    if not sheets[0]:
        if name_lost_sheet(book, "Distances", findings):
            return
        text = "The sheet Travel times is filled in, but there are no distances."
        fix = "Enter the distances in km for the same journeys."
        findings.problem("Sheet Distances", text, fix)
        return
    if not sheets[1] and not inputs["speed"] and name_lost_sheet(book, "Travel times", findings):
        return
    tables, lost = [], {}
    for table in filter(None, sheets):
        rows = [p for p in places if p not in table["lines"]]
        columns = [p for p in places if p not in table["columns"]]
        for p in places:
            if p in rows or p in columns:
                kind = "row or column" if p in rows and p in columns else (
                    "row" if p in rows else "column"
                )
                lost.setdefault((table["place"], kind), []).append(p)
    joined = {}  # the same location is often missing in both tables
    for (place, kind), names in lost.items():
        joined.setdefault((kind, tuple(names)), []).append(place)
    for (kind, names), at in joined.items():
        codes = {x for t in sheets if t for x in [*t["lines"], *t["columns"]]}
        place = at[0] if len(at) == 1 else "Sheets Distances and Travel times"
        fix = "Add a row and a column for each of them, in both tables."
        if len(names) == 1:
            fix = f"Add a row and a column for {names[0]}, in both tables."
        report_missing_places(place, list(names), codes, (f"no {kind}", fix), findings)
    if lost:
        return
    for table in sheets:
        tables.append(table_values(book, table, places, findings)[0] if table else None)
    if len(findings.problems) > count:
        return

    def where(what, cells):
        """Place of empty cells in the sheets."""
        table = sheets[0] if what == "distance" else sheets[1]
        named = [(table["lines"][places[i]], table["columns"][places[j]]) for i, j in cells]
        return cells_at(table["place"], named), f"The {what} is empty."

    finish_tables(*tables, where, "Sheet Distances", inputs, ask, findings, facts)


def finish_tables(km, minutes, where, place, inputs, ask, findings, facts):
    """Fill gaps with the other direction, calculate missing times and check the result."""
    gaps = {}
    for what, table in (("distance", km), ("travel time", minutes)):
        if table:
            gaps[what] = [
                (i, j) for i, row in enumerate(table) for j, x in enumerate(row) if x is None
            ]
    tables = {"distance": km, "travel time": minutes}
    ready = [(w, i, j) for w, cells in gaps.items() for i, j in cells
             if tables[w][j][i] is not None]  # fmt: skip
    if ready:
        names = [f"{inputs['places'][i]} to {inputs['places'][j]}" for _, i, j in ready]
        names = list(dict.fromkeys(names))
        words = plural(len(ready), "distance or travel time", "distances or travel times")
        verb = "is" if len(ready) == 1 else "are"
        question = f"{words} {verb} missing, namely {some(names, 3)}. Use the other direction for "
        question += "it?" if len(ready) == 1 else "them?"
        if ask_once(ask, question, ["y", "n"], place) == "y":
            for w, i, j in ready:
                tables[w][i][j] = tables[w][j][i]
            text = f"{words} taken from the other direction"
            findings.note("found", text)
            filled = set(ready)
            gaps = {w: [x for x in cells if (w, *x) not in filled] for w, cells in gaps.items()}
    for what, cells in gaps.items():
        if cells:
            at, text = where(what, cells)
            fix = "Enter the missing values. If only one direction is known, use it for both."
            findings.problem(at, text, fix)
    if any(gaps.values()):
        return
    if minutes is None:
        speed = inputs.get("speed")
        if not speed:
            at = facts.get("speed", "Sheet General")
            if not any(p["place"] == at for p in findings.problems):
                text = "There are distances but no travel times."
                fix = "Enter the average driving speed in km/h, or fill in the travel times."
                findings.problem(at, text, fix)
            return
        minutes = [[x / speed * 60.0 for x in row] for row in km]
        inputs["times_from_speed"] = True
        text = f"Travel times calculated from the average speed of {shown(speed)} km/h"
        findings.note("found", text)
    inputs["km"], inputs["min"] = km, minutes
    notes, problems = check_tables(inputs, place)
    findings.notes += notes
    findings.problems += problems


# Checks of the distances and travel times


def check_tables(inputs, place="Distances"):
    """Check km and min of the inputs. Returns notes and problems."""
    findings, names = Findings(), inputs["places"]
    km, minutes = (np.array(inputs[k], float) for k in ("km", "min"))
    other = ~np.eye(len(names), dtype=bool)
    secret = inputs["source"] == "Google Maps"  # single distances are never shown
    fetched = inputs["source"] != "own"

    def journeys(mask):
        """Names of the journeys that are marked."""
        return [f"{names[i]} to {names[j]}" for i, j in np.argwhere(mask)]

    for table, what in ((km, "distance"), (minutes, "travel time")):
        if (np.isnan(table) & other).any():
            text = f"The {what} is missing for {some(journeys(np.isnan(table) & other))}."
            findings.problem(place, text, "Enter the missing values.")
        if (table < 0).any():
            text = f"The {what} is negative for {some(journeys(table < 0))}."
            findings.problem(place, text, "Enter numbers above 0.")
    if findings.problems:
        return findings.notes, findings.problems
    hours = minutes.sum() / 60.0
    if km.sum() == 0 or hours == 0:
        what = "distances" if km.sum() == 0 else "travel times"
        findings.problem(place, f"All {what} are 0.", "Enter the real values.")
        return findings.notes, findings.problems
    speed = km.sum() / hours
    if not 5 <= speed <= 100:
        guess, fix = " Check both tables.", "Enter the distances in km and the times in minutes."
        for factor, text in (
            (1 / 1000, " The distances look like metres."),
            (1 / 60, " The travel times look like hours."),
            (60, " The travel times look like seconds."),
            (60 / 1000, " The distances look like metres and the travel times like seconds."),
        ):
            if 10 <= speed * factor <= 85:
                guess = text
                break
        value = f"{speed:,.0f}" if speed >= 1 else f"{speed:.2f}"
        findings.problem(place, f"The average speed is {value} km/h.{guess}", fix)
        return findings.notes, findings.problems
    same = other & (km == 0)
    if same.any():
        spots = inputs["coordinates"]
        near = np.array([
            [fetched or (a in spots and b in spots and straight_km(spots[a], spots[b]) < 0.1)
             for b in names] for a in names
        ])  # fmt: skip
        if (same & ~near).any():
            text = f"The distance is 0 for {some(journeys(same & ~near))}."
            fix = "Enter the distance. If both are the same address, use one location number."
            findings.problem(place, text, fix)
        elif (same & near).any():
            text = f"The distance is 0 for {some(journeys(np.triu(same & near)))}. If this is one "
            text += "address, one location number would save service time"
            findings.note("warning", text)
    fast = other & (km > 1) & (km / (minutes + 0.5) * 60 > 150)
    if fast.any() and not inputs["times_from_speed"]:
        i, j = np.argwhere(fast)[0]
        text = f"The speed is above 150 km/h for {some(journeys(fast))}."
        if not secret:
            text += f" The first one has {km[i, j]:,.4g} km in {minutes[i, j]:,.4g} min."
        findings.problem(place, text, "Check the distance and the travel time.")
    if not 10 <= speed <= 70 and not inputs["times_from_speed"]:
        text = f"The average speed is {speed:.0f} km/h. Check that the distances are in km and the "
        findings.note("warning", text + "travel times in minutes, and not in the wrong table")
    if not inputs["times_from_speed"]:
        slow = other & (km > 1) & (km / np.maximum(minutes, 1e-9) * 60 < 0.2 * speed)
        if slow.any():
            text = f"The travel time is very long for {some(journeys(slow), 3)}. Check the times"
            findings.note("warning", text)
    uneven = np.triu((np.maximum(km, km.T) > 3 * np.minimum(km, km.T)) & (abs(km - km.T) > 3))
    if uneven.any():
        text = "The way back is more than three times as long or as short as the way there for "
        findings.note("warning", text + f"{some(journeys(uneven), 3)}. Check the distances")
    check_straight_lines(inputs, km, place, secret, fetched, findings)
    check_range(inputs, km, speed / (inputs["traffic"] or 1.0), findings)
    return findings.notes, findings.problems


def check_straight_lines(inputs, km, place, secret, fetched, findings):
    """A road cannot be shorter than the straight line between two coordinates."""
    names, spots = inputs["places"], inputs["coordinates"]
    known = [i for i, p in enumerate(names) if p in spots]
    reserve = 0.8 if fetched else 0.3  # the services start at the nearest road
    short = []
    for i in known:
        for j in known:
            line = straight_km(spots[names[i]], spots[names[j]])
            if km[i, j] > 0 and km[i, j] < 0.95 * line - reserve:
                short.append((line - km[i, j], i, j, line))
    if not short:
        return
    _, i, j, line = max(short)
    text = f"{names[i]} to {names[j]} is {km[i, j]:.1f} km by road but {line:.1f} km in a straight "
    text += "line."
    if secret:
        text = f"{names[i]} to {names[j]} is shorter by road than in a straight line."
    if len(short) > 1:
        journeys = [f"{names[a]} to {names[b]}" for _, a, b, _ in short if (a, b) != (i, j)]
        text += f" The same is true for {some(journeys)}."
    findings.problem(place, text, "Check the table or the coordinates.")


def check_range(inputs, km, speed, findings):
    """Compare the range of the electric vehicle with its electronics and with the distances."""
    ev, battery = inputs["ev"], inputs["battery"]
    if None in (ev["range"], ev["aux_kw"], battery["kwh"], battery["reserve"], battery["margin"]):
        return
    if ev["aux_kw"] / speed >= battery["kwh"] / ev["range"]:
        text = "Lights and electronics alone would empty the battery before the range is reached."
        fix = "Check the range, the battery capacity and the power of lights and electronics."
        findings.problem("Sheet Vehicles", text, fix)
        return
    reach = ev["range"] * (1 - battery["reserve"] / 100) / (1 + battery["margin"] / 100)
    far = [p for p, x in zip(inputs["places"], km[0] + km[:, 0]) if x > reach]
    if far:
        words = plural(len(far), "location is", "locations are")
        text = f"{words} beyond the range of the electric vehicle, namely {some(far)}. With this "
        findings.note("warning", text + "battery, electric options will probably not be possible")


# Map services


class Pace:
    """Keeps the number of requests or distances per minute below a limit."""

    def __init__(self, limit):
        self.limit, self.sent = limit, []

    def wait(self, amount):
        """Wait until this amount may be sent."""
        while True:
            now = time.monotonic()
            self.sent = [x for x in self.sent if now - x[0] < MINUTE]
            if not self.sent or sum(x[1] for x in self.sent) + amount <= self.limit:
                self.sent.append((now, amount))
                return
            time.sleep(max(self.sent[0][0] + MINUTE - now, 0.01))


class SameAddress(urllib.request.HTTPRedirectHandler):
    """Follows no redirection, because the key would be sent to another address."""

    def redirect_request(self, *args):
        """Refuse every redirection."""
        return None


def post_json(url, headers, body):
    """Send one request. Returns the status, the headers and the decoded answer.

    The status is 0 without a connection or without a complete answer in time.
    """
    import http.client

    headers = {"Content-Type": "application/json", "Accept": "application/json", **headers}
    request = urllib.request.Request(url, json.dumps(body).encode(), headers, method="POST")
    opener = urllib.request.build_opener(SameAddress)
    end = time.monotonic() + ANSWER_LIMIT
    try:
        try:
            reply = opener.open(request, timeout=ANSWER_LIMIT)
        except urllib.error.HTTPError as refused:
            reply = refused
        with reply:
            status, data = reply.status, b""
            while piece := reply.read1(65536):
                data += piece
                if time.monotonic() > end:
                    return 0, {}, None
            size = reply.headers.get("Content-Length", "")
            if size.isdigit() and len(data) < int(size):
                return 0, {}, None
    except (OSError, http.client.HTTPException):
        return 0, {}, None
    try:
        return status, reply.headers, json.loads(data)
    except ValueError:
        return (0 if status == 200 else status), reply.headers, None


def ask_service(service, url, headers, body, refusal, say):
    """Send a request, with new tries after server errors and a pause at the limit per minute.

    The function refusal turns the status and the answer of a refused request into a ServiceStop.
    """
    waits, pauses, status = list(RETRY_WAITS), 2, 0
    while True:
        status, head, answer = post_json(url, headers, body)
        if status == 200:
            return answer
        if status == 429 and pauses:
            pauses -= 1
            say(f"{service} asks for a pause. The program continues in about a minute.")
            time.sleep(MINUTE)
        elif status in (0, 408, 500, 502, 503, 504) and waits:
            time.sleep(waits.pop(0))
        else:
            break
    if status == 0:
        raise ServiceStop(
            f"There is no answer from {service}.",
            "Check the internet connection. In a company network, the connection may be blocked.",
        )
    if status == 429:
        raise ServiceStop(f"The limit of {service} is reached.", "Try again in a few minutes.")
    if status >= 500 or status == 408:
        raise ServiceStop(f"{service} has a problem (code {status}).", "Try again later.")
    if 300 <= status < 400:
        raise ServiceStop(
            f"The request to {service} was sent to another address.",
            "Open a web page to see whether your network asks for a login, then try again.",
        )
    raise refusal(status, head, answer)


def ors_refusal(status, head, answer, names):
    """Explain why openrouteservice refused a request."""
    error = answer.get("error") if isinstance(answer, dict) else None
    message = str(error.get("message", "") if isinstance(error, dict) else error or "")
    code = error.get("code") if isinstance(error, dict) else None
    if status in (401, 403):
        if "quota" in message.lower() or str(head.get("x-ratelimit-remaining", "")).strip() == "0":
            again = "They are available again 24 hours after your first request."
            moment = str(head.get("x-ratelimit-reset", "")).strip()
            if moment.isdigit() and time.time() < int(moment) < time.time() + 2 * 86400:
                again = datetime.datetime.fromtimestamp(int(moment)).strftime(
                    "They are available again on %Y-%m-%d at %H:%M."
                )
            return ServiceStop(
                "The free requests of openrouteservice for today are used up.",
                f"{again} Then start the program again.",
            )
        return ServiceStop(
            "openrouteservice did not accept the key.",
            "Copy the key again from https://account.heigit.org and paste it completely. The same "
            "page shows how many free requests are left.",
        )
    if code in (6010, 2010) or "routable point" in message:
        found = re.search(r"coordinate (\d+)", message)
        spot = names[int(found[1])] if found and int(found[1]) < len(names) else ""
        return no_road("openrouteservice", [spot] if spot else names)
    return ServiceStop(
        f"openrouteservice refused the request (code {status}).",
        "Check the coordinates in the sheet Locations. If they are right, the service may have "
        "changed. Then use your own distances.",
    )


def google_refusal(status, head, answer):
    """Explain why Google Maps refused a request."""
    if isinstance(answer, list) and answer:
        answer = answer[0]
    error = answer.get("error") if isinstance(answer, dict) else None
    words = json.dumps(error or "").lower()
    if "billing" in words:
        text = "Google Maps needs a billing account for this key."
        fix = "Switch on billing for the project at https://console.cloud.google.com."
    elif "has not been used" in words or "disabled" in words or "not enabled" in words:
        text = "The Routes API is not switched on for this key."
        fix = "Switch on the Routes API for the project at https://console.cloud.google.com."
    elif status in (400, 401, 403) and ("key" in words or status != 400):
        text = "Google Maps did not accept the key."
        fix = "Copy the key again. Check that it may be used for the Routes API."
    else:
        text = f"Google Maps refused the request (code {status})."
        fix = "Check the coordinates in the sheet Locations, or use your own distances."
    return ServiceStop(text, fix)


def no_road(service, names):
    """The problem of locations without a road nearby."""
    names = [x for x in names if x]
    where = "location" if len(names) == 1 else "the locations"
    text = f"{service} finds no road near {where} {some(names)}."
    fix = "Correct the coordinates, so that they are on or beside a road."
    return ServiceStop(text, fix, "Sheet Locations")


def ors_block(key, spots, rows, columns, say):
    """Distances from openrouteservice from all rows to all columns, None where no road leads."""
    names = list(dict.fromkeys(rows + columns))
    index = {p: str(k) for k, p in enumerate(names)}
    body = dict(
        locations=[[round(spots[p][1], 6), round(spots[p][0], 6)] for p in names],
        sources=[index[p] for p in rows],
        destinations=[index[p] for p in columns],
        metrics=["distance", "duration"],
        units="km",
    )
    answer = ask_service("openrouteservice", ORS_URL, {"Authorization": key}, body,
                         lambda *x: ors_refusal(*x, names), say)  # fmt: skip
    found = {}
    try:
        for i, a in enumerate(rows):
            for j, b in enumerate(columns):
                km, seconds = answer["distances"][i][j], answer["durations"][i][j]
                found[a, b] = None
                if km is not None and seconds is not None:
                    found[a, b] = round(float(km), 3), round(float(seconds) / 60, 2)
    except (KeyError, IndexError, TypeError, ValueError):
        raise ServiceStop(
            "The answer of openrouteservice could not be read.",
            "Try again later, or use your own distances.",
        ) from None
    return found


def google_block(key, spots, rows, columns, traffic, say):
    """Distances from Google Maps from all rows to all columns, None where no road leads."""

    def points(names):
        """Coordinates in the form of the Routes API."""
        return [
            {"waypoint": {"location": {"latLng": {
                "latitude": round(spots[p][0], 6), "longitude": round(spots[p][1], 6)}}}}
            for p in names
        ]  # fmt: skip

    fields = "originIndex,destinationIndex,status,condition,distanceMeters,duration"
    body = dict(
        origins=points(rows),
        destinations=points(columns),
        travelMode="DRIVE",
        routingPreference="TRAFFIC_AWARE" if traffic == "y" else "TRAFFIC_UNAWARE",
    )
    headers = {"X-Goog-Api-Key": key, "X-Goog-FieldMask": fields}
    answer = ask_service("Google Maps", GOOGLE_URL, headers, body, google_refusal, say)
    found = {(a, b): None for a in rows for b in columns}
    try:
        for x in answer:
            if "error" in x:
                raise google_refusal(int(x["error"].get("code", 0)), {}, x)
            pair = rows[x.get("originIndex", 0)], columns[x.get("destinationIndex", 0)]
            if x.get("condition") == "ROUTE_EXISTS" and not x.get("status", {}).get("code"):
                seconds = float(str(x.get("duration", "0s")).rstrip("s"))
                found[pair] = (x.get("distanceMeters", 0) / 1000, seconds / 60)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        raise ServiceStop(
            "The answer of Google Maps could not be read.",
            "Try again later, or use your own distances.",
        ) from None
    return found


def blocks_to_get(places, known, side):
    """Split the missing distances into blocks. Blocks of a group with itself come first."""
    count = max(1, math.ceil(len(places) / side))
    groups = [places[len(places) * k // count : len(places) * (k + 1) // count]
              for k in range(count)]  # fmt: skip
    blocks = []
    for i, a in enumerate(groups):
        for j, b in enumerate(groups):
            missing = [(x, y) for x in a for y in b if x != y and (x, y) not in known]
            if missing:
                rows, columns = {x for x, _ in missing}, {y for _, y in missing}
                blocks.append((i != j, [x for x in a if x in rows], [y for y in b if y in columns]))
    blocks.sort(key=lambda x: x[0])
    return [(rows, columns) for _, rows, columns in blocks], sum(not x[0] for x in blocks)


def places_alone(found, rows, columns):
    """Locations of a block without any distance to or from another one."""
    linked, seen = set(), set()
    for (a, b), value in found.items():
        if a != b:
            seen |= {a, b}
            if value is not None:
                linked |= {a, b}
    if seen and not linked and min(len(rows), len(columns)) == 1:
        return {rows[0] if len(rows) == 1 else columns[0]}
    return seen - linked


def search_alone(group, send):
    """Find locations without a road in a group without any distance, by halving the group.

    One such location can make openrouteservice return no distances for the whole block.
    """
    alone, unsure, good, queue = set(), [], None, [group]
    while queue:
        part = queue.pop(0)
        half = len(part) // 2
        for names in (part[:half], part[half:]):
            if len(names) < 2:
                unsure += names
                continue
            left = places_alone(send(names, names), names, names)
            if len(left) < len(set(names)):
                alone |= left
                good = next(x for x in names if x not in left)
            elif len(names) <= 3:
                unsure += names
            else:
                queue.append(names)
    for x in unsure:
        if good is None or send([good], [x])[good, x] is None:
            alone.add(x)
    return alone


def receive_blocks(service, places, known, side, send, keep, say):
    """Get all missing distances block by block. What was received is kept after a problem."""
    blocks, first = blocks_to_get(places, known, side)
    alone, apart = set(), []
    for number, (rows, columns) in enumerate(blocks, 1):
        try:
            found = send(rows, columns)
            left = places_alone(found, rows, columns)
            if len(left) > 3 and left == set(rows) | set(columns) and set(rows) == set(columns):
                left = search_alone(rows, send)
        except ServiceStop as stop:
            if number > 1:
                stop.text += f" {number - 1} of {len(blocks)} requests are finished and kept."
            raise
        alone |= left
        # a value that is known already may have been corrected by the user
        known.update({k: v for k, v in found.items() if v is not None and k not in known})
        apart += [k for k, v in found.items() if v is None and k[0] != k[1]]
        keep()
        if number % 5 == 0 or number == len(blocks):
            say(f"  {number} of {len(blocks)} requests finished")
        if alone and number >= first:
            break
    if alone:
        raise no_road(service, sorted(alone, key=places.index))
    if apart:
        text = f"{service} finds no road for {some([f'{a} to {b}' for a, b in apart])}."
        fix = "Check the coordinates of these locations, or use your own distances."
        raise ServiceStop(text, fix, "Sheet Locations")


def read_key(ask_key, service, question):
    """Ask for the key of a service. It is only kept in memory."""
    key = (ask_key(question) or "").strip()
    if not key:
        raise ServiceStop(f"No key for {service} was entered.", "Paste the key and press Enter.")
    if not re.fullmatch(r"[\x21-\x7e]+", key):
        fix = f"Copy only the key of {service}, without spaces or other text."
        raise ServiceStop("The key contains a character that cannot be part of a key.", fix)
    return key


def agree(ask, question):
    """Ask for a clear yes or no before anything is sent."""
    reply = ask(question, ["y", "n"])
    if reply is None:
        raise ServiceStop("There are no distances yet, and nobody answered.", nobody_there())
    return reply


def nobody_there():
    """Advice for a run without a person at the keyboard."""
    return (
        "Start the program in a terminal to get the distances from the coordinates,\n"
        "or fill in the sheets Distances and Travel times, or distances.csv."
    )


def earlier_pairs(folder, spots):
    """Distances from openrouteservice of an earlier start that belong to the same coordinates."""
    known, before = {}, {}
    info, listed = read_distance_info(folder), None
    if info:
        listed = read_distance_list(folder, Findings())
        if listed:
            before = dict(info["coordinates"])
            known = {k: v for k, v in listed["pairs"].items() if None not in v}
    moved = {p for p, x in before.items() if p in spots and not same_point(x, spots[p])}
    known = {k: v for k, v in known.items() if not moved & set(k) and set(k) <= set(before)}
    part = read_distance_info(folder, PART_FILE)
    if part:
        same = {p for p, x in part["coordinates"].items() if p in spots and same_point(x, spots[p])}
        for a, b, km, minutes in part.get("pairs", []):
            if a in same and b in same:
                known[a, b] = (km, minutes)
    return known, {**before, **spots}


def save_part(folder, known, spots):
    """Keep what was received so far, so the next try continues there."""
    data = dict(coordinates=spots, pairs=[[*k, *v] for k, v in known.items()])
    write_text(folder / PART_FILE, json.dumps(data))


def save_distance_list(folder, known, spots):
    """Save the finished list as distances.csv, with its source and coordinates beside it."""
    order = sorted({x for k in known for x in k}, key=lambda x: (x != "DEPOT", x))
    out = io.StringIO()
    table = csv.writer(out, lineterminator="\n")
    table.writerow(["from", "to", "km", "min"])
    for a in order:
        for b in order:
            if a != b and (a, b) in known:
                table.writerow([a, b, *known[a, b]])
    info = dict(
        source="openrouteservice",
        date=datetime.date.today().isoformat(),
        attribution="openrouteservice by HeiGIT, map data from OpenStreetMap contributors",
        licence="CC BY-SA 4.0",
        totals=list_totals(known),
        coordinates={p: spots[p] for p in order},
    )
    try:
        write_text(folder / DISTANCE_FILE, out.getvalue())
        write_text(folder / INFO_FILE, json.dumps(info, indent=1, ensure_ascii=False))
        (folder / PART_FILE).unlink(missing_ok=True)
    except OSError:
        raise ServiceStop(
            f"{DISTANCE_FILE} cannot be written. It may be open in another program.",
            "Close the file and try again. The distances are kept and not requested again.",
            DISTANCE_FILE,
        ) from None


def fill_tables(inputs, known, source):
    """Write received distances into the inputs."""
    places = inputs["places"]
    for k, key in enumerate(("km", "min")):
        inputs[key] = [[0.0 if a == b else known[a, b][k] for b in places] for a in places]
    inputs.update(source=source, times_from_speed=False)


def from_openrouteservice(inputs, folder, ask, ask_key, say):
    """Get the distances from openrouteservice and save them. False if the user does not agree."""
    places = inputs["places"]
    spots = {p: list(inputs["coordinates"][p]) for p in places}
    path = folder / DISTANCE_FILE
    if path.exists() and not read_distance_info(folder):
        if read_distance_list(folder, Findings()) is not None:
            fix = f"Rename {DISTANCE_FILE} if you want to keep it, or delete it."
            raise ServiceStop("There is already a list of your own.", fix, DISTANCE_FILE)
    known, all_spots = earlier_pairs(folder, spots)
    count = len(blocks_to_get(places, known, ORS_SIDE)[0])
    if count:
        kept = sum(a in spots and b in spots and a != b for a, b in known)
        minutes = max(1, round(count / ORS_PER_MINUTE))
        say(
            f"\nopenrouteservice, {len(places)} locations, {plural(count, 'request')}, "
            f"about {minutes} min."
        )
        if kept:
            say(f"{kept:,} distances from an earlier start are used again.")
        if count > ORS_PER_DAY:
            say(f"This takes several days, because {ORS_PER_DAY} requests per day are free.")
        say(
            "Only coordinates are sent. Location numbers, weights and prices stay on this "
            "computer.\n"
            "The terms of the service do not allow personal data. If your locations are private "
            "homes,\n"
            "check first whether you may share their coordinates.\n"
            "The times are for cars without present traffic. If roads are busy, set the traffic "
            "factor\n"
            "in the sheet General.\n"
            f"The distances are saved in {DISTANCE_FILE}. You can correct them there.\n"
            "You need a free key. Create an account at https://account.heigit.org and copy the key."
        )
        if agree(ask, "Continue?") == "n":
            return False
        question = "Paste the openrouteservice key and press Enter. It is not shown."
        key = read_key(ask_key, "openrouteservice", question)
        pace = Pace(ORS_PER_MINUTE)

        def send(rows, columns):
            """Request one block."""
            pace.wait(1)
            return ors_block(key, spots, rows, columns, say)

        receive_blocks("openrouteservice", places, known, ORS_SIDE, send,
                       lambda: save_part(folder, known, all_spots), say)  # fmt: skip
    save_distance_list(folder, known, all_spots)
    say(f"The distances are saved in {DISTANCE_FILE}. The source is openrouteservice with OpenStreetMap.")
    fill_tables(inputs, known, "openrouteservice")
    return True


def google_price(count, traffic):
    """Expected price in USD, if the free amount of the month is not used yet."""
    free, steps = GOOGLE_PRICES[traffic]
    price, begin = 0.0, free
    for end, per_thousand in steps:
        price += max(min(count, end) - begin, 0) * per_thousand / 1000
        begin = max(begin, end)
    return price


def from_google(inputs, folder, ask, ask_key, say):
    """Get the distances from Google Maps into memory. False if the user does not agree."""
    places = inputs["places"]
    spots = {p: tuple(inputs["coordinates"][p]) for p in places}

    def received(traffic):
        """Distances of the same coordinates from an earlier try of this session."""
        return {
            (a, b): GOOGLE_RECEIVED[traffic, spots[a], spots[b]]
            for a in places for b in places if (traffic, spots[a], spots[b]) in GOOGLE_RECEIVED
        }  # fmt: skip

    def amount(traffic):
        """Number of distances that have to be requested."""
        blocks, _ = blocks_to_get(places, received(traffic), GOOGLE_SIDE)
        return sum(len(rows) * len(columns) for rows, columns in blocks)

    counts = {traffic: amount(traffic) for traffic in ("n", "y")}
    prices = {traffic: google_price(n, traffic) for traffic, n in counts.items()}
    minutes = max(1, math.ceil(max(counts.values()) / GOOGLE_PER_MINUTE))
    say(
        f"\nGoogle Maps, {len(places)} locations, {counts['n']:,} distances, about {minutes} min.\n"
        f"The expected price is USD {prices['n']:,.0f} without traffic, USD {prices['y']:,.0f} with "
        "traffic,\n"
        "if the free amount of this month is not used yet. These are the list prices of "
        f"{GOOGLE_PRICE_DATE}.\n"
        "They can change. Google charges your account, not this program.\n"
        "Only coordinates are sent. The distances are used for the calculation and not saved. If "
        "the\n"
        "program is closed and started again, they are requested and charged again.\n"
        "Without traffic means free roads. With traffic means the traffic at this moment, so "
        "start\n"
        "at the usual delivery hour.\n"
        "You need a key of the Google Maps Platform with the Routes API switched on."
    )
    traffic = agree(ask, "Get the travel times with traffic?")
    price = f"about USD {prices[traffic]:,.0f}"
    if agree(ask, f"Request {counts[traffic]:,} distances for {price}. Continue?") == "n":
        return False
    known = received(traffic)
    if counts[traffic]:
        question = "Paste the Google Maps key and press Enter. It is not shown."
        key = read_key(ask_key, "Google Maps", question)
        pace = Pace(GOOGLE_PER_MINUTE)

        def send(rows, columns):
            """Request one block."""
            pace.wait(len(rows) * len(columns))
            return google_block(key, spots, rows, columns, traffic, say)

        def keep():
            """Remember the received distances until the program is closed."""
            GOOGLE_RECEIVED.update(
                {(traffic, spots[a], spots[b]): v for (a, b), v in known.items()}
            )

        receive_blocks("Google Maps", places, known, GOOGLE_SIDE, send, keep, say)
    fill_tables(inputs, known, "Google Maps")
    return True


def get_distances(inputs, folder, ask, ask_key, say):
    """Get distances from a map service, or explain how to enter own distances.

    Returns the problems. Without problems, km, min and source of the inputs are filled in.
    """
    folder = Path(folder)
    missing = [p for p in inputs["places"] if p not in inputs["coordinates"]]
    if missing:
        text = f"{some(missing)} {'has' if len(missing) == 1 else 'have'} no coordinates."
        return [dict(place="Sheet Locations", problem=text, fix=three_ways("these locations"))]
    # after the question about new or moved locations, the service is already chosen
    chosen = "1" if inputs["source"] == "openrouteservice" else None
    while True:
        if chosen is None:
            say(
                "\nNo distances found. How do you want to add them?\n\n"
                " 1  openrouteservice, from the coordinates in the sheet Locations.\n"
                "    Free key. The distances are saved and used again.\n"
                " 2  Google Maps, from the coordinates in the sheet Locations.\n"
                "    Your own Google key, may cost money. The distances are not saved.\n"
                " 3  My own distances and times.\n"
                "    Fill in distances.csv, or the sheets Distances and Travel times.\n"
            )
            chosen = ask("Type 1, 2 or 3 and press Enter.", ["1", "2", "3"])
        if chosen is None:
            text = "There are no distances yet, and nobody answered."
            return [dict(place="Distances", problem=text, fix=nobody_there())]
        if chosen == "3":
            fix = (
                "Fill in the sheets Distances and Travel times, with DEPOT and every location of "
                "the orders,\n"
                "or put distances.csv into the same folder, with the first line from,to,km,min."
            )
            text = "There are no distances yet."
            return [dict(place="Distances", problem=text, fix=fix)]
        get = from_openrouteservice if chosen == "1" else from_google
        try:
            if get(inputs, folder, ask, ask_key, say):
                return []
        except ServiceStop as stop:
            service = "yes" if stop.place == "Distances" else ""  # the workbook is fine
            return [dict(place=stop.place, problem=stop.text, fix=stop.fix, service=service)]
        chosen = None

# Conversion of prices, vehicle data and tariffs into the values of the model


def yearly_share(rate, years):
    """Share of a price that is paid each year when it is spread over its life with interest."""
    if rate < 1e-9:
        return 1.0 / years
    return rate / -math.expm1(-years * math.log1p(rate))


def average_speed(inputs):
    """Average driving speed of the tables in km/h, after the traffic factor. None without times."""
    km = float(np.sum(np.asarray(inputs["km"], float)))
    hours = float(np.sum(np.asarray(inputs["min"], float))) / 60.0 * inputs["traffic"]
    return km / hours if km > 0 and hours > 0 else None


def model_values(inputs):
    """Turn the facts of the workbook into the values of the model (Table 5 of the paper)."""
    ice, ev, bat, ac, dc = (inputs[k] for k in ("ice", "ev", "battery", "ac", "dc"))
    rate, days = inputs["interest"], inputs["days"]
    work_h = inputs["close_h"] - inputs["open_h"]

    def per_day(price, life):
        """Price as a cost per operating day."""
        return price * yearly_share(rate, life) / days

    battery_price = bat["price_kwh"] * bat["kwh"]
    if battery_price > ev["price"]:
        raise ToolError(
            "The battery costs more than the electric vehicle. "
            "Enter the vehicle price including its battery."
        )
    # consumption is given at half load, so half of the extra use is already in it
    fuel_empty = 1.0 / ice["economy"] / (1.0 + ice["extra_full"] / 200.0)
    speed = average_speed(inputs)
    at_half = bat["kwh"] / ev["range"] - (ev["aux_kw"] / speed if speed else 0.0)
    if at_half <= 0:
        raise ToolError(
            "Lights and electronics alone would empty the battery before the range is reached. "
            "Check the range, the battery capacity and the power of lights and electronics."
        )
    energy_empty = at_half / (1.0 + ev["extra_full"] / 200.0)
    wear = bat["price_kwh"] / bat["cycles"]
    idle_l = ice["idle_min"] * ice["idle_lph"] / 60.0  # fuel for idling at each loading
    return dict(
        stop_min=inputs["stop_min"],
        extra_order_min=inputs["extra_order_min"],
        load_min=inputs["load_min"],
        work_h=work_h,
        night_h=24.0 - work_h,
        wage=inputs["wage"],
        min_paid_h=inputs["min_paid_h"],
        ice_Q=ice["payload"],
        f0=fuel_empty,
        f1=fuel_empty * ice["extra_full"] / 100.0 / ice["payload"],
        idle_l=idle_l,
        diesel=inputs["fuel_price"],
        ice_F=per_day(ice["price"], ice["life"]),
        ice_maint=ice["maint"],
        phi_F=inputs["fuel_factor"],
        ev_Q=ev["payload"],
        e0=energy_empty,
        e1=energy_empty * ev["extra_full"] / 100.0 / ev["payload"],
        aux_kw=ev["aux_kw"],
        battery=bat["kwh"],
        usable=1.0 - bat["reserve"] / 100.0,
        margin=bat["margin"] / 100.0,
        plug_min=inputs["plug_min"],
        eta=bat["eta"] / 100.0,
        ev_F=per_day(ev["price"] - battery_price, ev["life"]),
        ev_maint=ev["maint"],
        phi_E=inputs["grid"],
        ac_kw=ac["kw"],
        dc_kw=dc["kw"] if dc else None,
        dc_bulk_share=dc["slow_at"] / 100.0 if dc else None,
        dc_tail_min=dc["tail_min"] if dc else None,
        charger_ac=per_day(ac["price"], ac["life"]),
        charger_dc=per_day(dc["price"], dc["life"]) if dc else None,
        demand=inputs["demand_month"] * 12.0 / days,
        day_price=inputs["day_price"],
        night_price=inputs["night_price"],
        bat_day=per_day(battery_price, bat["life"]),
        wear_ac=wear,
        wear_dc=wear * (1.0 + bat["dc_wear"] / 100.0),
        scc=inputs["carbon_tonne"] / 1000.0,
        kg_per_kwh=bat["kg_per_kwh"],
        step=bat["step"],
        max_extra=max(bat["largest"] - bat["kwh"], 0.0),
    )


def values_table(inputs, base):
    """List the calculated values with unit and calculation, for the report."""
    money, days = inputs["currency"], f"{inputs['days']:g} days"
    rate = f"{100 * inputs['interest']:g}% interest"
    ice, ev, bat, ac, dc = (inputs[k] for k in ("ice", "ev", "battery", "ac", "dc"))
    speed = average_speed(inputs)

    def spread(life):
        """Text for a price that is spread over its life."""
        return f"spread over {life:g} years with {rate}, divided by {days}"

    rows = [
        ["Conventional vehicle", base["ice_F"], f"{money}/day", f"Price {spread(ice['life'])}"],
        [
            "Electric vehicle without its battery",
            base["ev_F"],
            f"{money}/day",
            f"Price less {bat['kwh']:g} kWh of battery, {spread(ev['life'])}",
        ],
        [
            "Battery of the electric vehicle",
            base["bat_day"],
            f"{money}/day",
            f"Price per kWh x {bat['kwh']:g} kWh, {spread(bat['life'])}",
        ],
        [
            "Battery wear with AC charging",
            base["wear_ac"],
            f"{money}/kWh",
            f"Battery price per kWh / {bat['cycles']:g} full cycles",
        ],
    ]
    if dc:
        rows.append(
            [
                "Battery wear with DC charging",
                base["wear_dc"],
                f"{money}/kWh",
                f"Wear with AC charging plus {bat['dc_wear']:g}%",
            ]
        )
    rows.append(["AC charger", base["charger_ac"], f"{money}/day", f"Price {spread(ac['life'])}"])
    if dc:
        rows.append(
            ["DC charger", base["charger_dc"], f"{money}/day", f"Price {spread(dc['life'])}"]
        )
    electronics = f", less electronics at {speed:.0f} km/h" if speed else ""
    rows += [
        ["Demand charge", base["demand"], f"{money}/kW and day", f"Monthly charge x 12 / {days}"],
        [
            "Fuel use of the empty vehicle",
            100 * base["f0"],
            "L/100 km",
            f"1 / fuel economy, a full vehicle needs {ice['extra_full']:g}% more than an empty one",
        ],
        [
            "Extra fuel use per 100 kg of load",
            1e4 * base["f1"],
            "L/100 km",
            f"{ice['extra_full']:g}% of the empty vehicle / {ice['payload']:g} kg",
        ],
        [
            "Energy use of the empty electric vehicle",
            100 * base["e0"],
            "kWh/100 km",
            f"Battery / range{electronics}, a full vehicle needs {ev['extra_full']:g}% more",
        ],
        [
            "Extra energy use per 100 kg of load",
            1e4 * base["e1"],
            "kWh/100 km",
            f"{ev['extra_full']:g}% of the empty vehicle / {ev['payload']:g} kg",
        ],
        [
            "Usable battery capacity",
            base["usable"] * bat["kwh"],
            "kWh",
            f"Battery less a reserve of {bat['reserve']:g}%",
        ],
        ["Time for overnight charging", base["night_h"], "h", "24 h less the opening hours"],
        ["Cost of carbon", base["scc"], f"{money}/kg CO2e", "Price per tonne / 1,000"],
    ]
    return rows

# Options S1 to S5, the day, the tests and the groups for the map

NEAT = [1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50, 60, 75, 80, 100, 120, 150, 200, 250]
NEAT += [300, 400, 500, 600, 800, 1000, 1200, 1500, 2000, 2500, 3000]
NEAT_KM = [0.2, 0.4, 0.6, 0.8, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 16, 18, 20, 24, 30]
NEAT_KM += [40, 50, 60, 80, 100, 120, 150, 200]
FEWEST_FOR_MAP = 10  # with fewer locations the groups for the map would hardly differ


def option_values(s, extra, base, case=None):
    """Return the values of an option in kWh, km, kg, h and money.

    The battery is larger than the standard one by extra kWh.

    Names of all options are load loading time, Tw opening hours, TN hours of the night, wage and Tpay cost
    and shortest paid time of a driver, scc carbon price per kg, phi emissions per kWh or litre,
    Q payload, u0 and u1 use per km and per km and kg, aux power of the electronics, idle fuel for
    idling per loading, F and bat cost of vehicle and battery per day, wear battery wear per kWh,
    maint maintenance per km, price price per kWh at night or per litre.
    Names of electric options are B and Bu total and usable capacity, mu planning margin, plug time to plug
    in, eta efficiency of charging, day True if vehicles charge between trips, price_day price per
    kWh by day, kw rated power, charger cost per day, p1 and p2 power into the battery below and
    above the level kink, end battery level that is needed in the evening.
    """
    b = dict(base)
    case = dict(case or {})
    en = case.pop("energy", 1.0)
    b.update(case)
    p = dict(
        s=s,
        extra=extra,
        ev=s != "S1",
        load=b["load_min"] / 60,
        Tw=b["work_h"],
        TN=b["night_h"],
        wage=b["wage"],
        Tpay=b["min_paid_h"],
        scc=b["scc"],
    )
    if s == "S1":
        p.update(
            Q=b["ice_Q"],
            u0=b["f0"],
            u1=b["f1"],
            aux=0.0,
            idle=b["idle_l"],
            F=b["ice_F"],
            bat=0.0,
            wear=0.0,
            maint=b["ice_maint"],
            price=b["diesel"],
            phi=b["phi_F"],
        )
        return p
    B = b["battery"] + extra
    dc = s == "S4"
    p.update(
        Q=b["ev_Q"] - b["kg_per_kwh"] * extra,
        u0=en * (b["e0"] + b["kg_per_kwh"] * b["e1"] * extra),
        u1=en * b["e1"],
        aux=en * b["aux_kw"],
        idle=0.0,
        F=b["ev_F"],
        bat=b["bat_day"] * B / b["battery"],
        wear=b["wear_dc"] if dc else b["wear_ac"],
        maint=b["ev_maint"],
        B=B,
        Bu=b["usable"] * B,
        mu=b["margin"],
        plug=b["plug_min"] / 60,
        eta=b["eta"],
        day=s in ("S3", "S4"),
        price_day=b["day_price"],
        price=b["night_price"],
        phi=b["phi_E"],
        kw=b["dc_kw"] if dc else b["ac_kw"],
        charger=(b["charger_dc"] + b["demand"] * b["dc_kw"])
        if dc
        else (b["charger_ac"] + b["demand"] * b["ac_kw"]),
    )
    p["p1"] = p["p2"] = p["kw"] * b["eta"]
    p["kink"] = p["Bu"]
    if dc and b["dc_bulk_share"] < 1 and b["dc_tail_min"] > 0:
        # constant power up to the level where charging slows down, then the tail
        p["kink"] = min(max((b["dc_bulk_share"] - (1 - b["usable"])) * B, 0.0), p["Bu"])
        p["p2"] = min((1 - b["dc_bulk_share"]) * B / (b["dc_tail_min"] / 60), p["p1"])
    p["end"] = lowest_end_level(p)
    return p


def lowest_end_level(p):
    """Battery level a vehicle must keep at the end of the day to be full again after the night."""
    first, rest = p["kink"] / p["p1"], (p["Bu"] - p["kink"]) / p["p2"]
    hours = first + rest + p["plug"] - p["TN"]  # charging that does not fit into the night
    if hours <= 0:
        return 0.0
    if hours <= first:
        return min(hours * p["p1"], p["Bu"])
    return min(p["kink"] + (hours - first) * p["p2"], p["Bu"])


def shortest_paths(M):
    """Shortest path length between all points."""
    S = M.copy()
    for k in range(len(S)):
        S = np.minimum(S, S[:, k : k + 1] + S[k : k + 1, :])
    return S


def out_of_reach(prob, p):
    """Stops that no trip of an option can serve, as lists for the limits time, battery and load."""
    D, T, q, s = prob["D"], prob["T"], prob["q"], prob["s"]

    def blocked(go_h, back_h, go_km, back_km):
        """Test a round trip to every stop against the working day and the battery."""
        hours = go_h + back_h + s
        late = p["load"] + hours > p["Tw"] + 1e-7
        far = np.zeros(len(q), bool)
        if p["ev"]:
            use = p["u0"] * (go_km + back_km) + p["u1"] * q * go_km + p["aux"] * hours
            far = np.maximum((1 + p["mu"]) * use, use + p["end"]) > p["Bu"] + 1e-7
        late[0] = far[0] = False
        return late, far

    late, far = blocked(T[0], T[:, 0], D[0], D[:, 0])
    if late.any() or far.any():  # a road through other places may be shorter in some tables
        ways_h, ways_km = shortest_paths(T), shortest_paths(D)
        l2, f2 = blocked(ways_h[0], ways_h[:, 0], ways_km[0], ways_km[:, 0])
        late, far = late & l2, far & f2
    heavy = q > p["Q"] + 1e-7
    return dict(time=np.where(late)[0], battery=np.where(far)[0], load=np.where(heavy)[0])


def build_day(inputs, base):
    """Build the day from the orders. Orders of one location form one stop.

    Returns the day, notes for the user and problems that stop the run.
    """
    notes, problems = [], []
    index = {name: i for i, name in enumerate(inputs["places"])}
    weight, orders = np.zeros(len(index)), np.zeros(len(index))
    for _, place, kg in inputs["orders"]:
        weight[index[place]] += kg
        orders[index[place]] += 1
    limit = min(base["ice_Q"], base["ev_Q"])
    ix, q, o, split = [0], [0.0], [1.0], 0
    for i in range(1, len(index)):
        if orders[i] == 0:
            continue
        parts = max(1, math.ceil(weight[i] / limit - 1e-9))
        if parts > 1:
            split += 1
            notes.append(
                dict(
                    kind="corrected",
                    text=f"{inputs['places'][i]} has {shown(weight[i])} kg, more than one vehicle "
                    f"can carry. It is split into {parts} equal deliveries",
                    label="",
                    value="",
                )
            )
        ix += [i] * parts
        q += [weight[i] / parts] * parts
        o += [max(orders[i] / parts, 1.0)] * parts
    if len(ix) == 1:
        problems.append(
            dict(place="Sheet Orders", problem="There are no orders.", fix="Enter the orders.")
        )
        return None, notes, problems
    ix = np.array(ix)
    day = dict(
        name="day",
        case={},
        places=[inputs["places"][i] for i in ix],
        ids=np.arange(1, len(ix)),
        factor=1.0,
        D=np.asarray(inputs["km"], float)[np.ix_(ix, ix)],
        T=np.asarray(inputs["min"], float)[np.ix_(ix, ix)] / 60.0 * inputs["traffic"],
        q=np.array(q),
        orders=np.array(o),
        order_count=int(orders.sum()),
        split_stops=split,
    )
    day["s"] = stop_hours(day["orders"], base["stop_min"], base["extra_order_min"])
    p = option_values("S1", 0.0, base)
    for i in out_of_reach(day, p)["time"]:
        if i > 1 and day["places"][i] == day["places"][i - 1]:
            continue
        hours = p["load"] + day["T"][0, i] + day["s"][i] + day["T"][i, 0]
        # the time of one journey from Google Maps must not be written to a file
        takes = "too long" if inputs["source"] == "Google Maps" else f"{hours:.1f} h"
        problems.append(
            dict(
                place=f"Location {day['places'][i]}",
                problem=f"A round trip of the conventional vehicle takes {takes} with "
                f"loading, but the depot is open for {p['Tw']:.1f} h.",
                fix="Check the travel times and the opening hours, or remove the orders of this "
                "location.",
            )
        )
    return day, notes, problems


def stop_hours(orders, stop_min, extra_order_min):
    """Service time of every stop in hours."""
    s = (stop_min + extra_order_min * (orders - 1)) / 60.0
    s[0] = 0.0
    return s


def mean_depot_distance(D, ids=None):
    """Mean road distance between the depot and the stops in km."""
    x = (D[0, 1:] + D[1:, 0]) / 2
    return float(x.mean() if ids is None else x[np.asarray(ids) - 1].mean())


def list_tests(inputs, base):
    """Tests of the sheet Tests, or the suggested ones, with the values that each test changes."""
    wanted, found = inputs["tests"], []
    minutes = wanted.get("service_min")
    if minutes is None:
        minutes = [base["stop_min"] + x for x in (-1, 1, 2)]
    for x in sorted({float(m) for m in minutes}):
        if x > 0 and abs(x - base["stop_min"]) > 1e-9:
            found.append(
                dict(
                    key=f"service_{x:g}",
                    group="service",
                    label=f"{x:g} min per stop",
                    x=x,
                    case=dict(stop_min=x),
                )
            )
    changes = wanted.get("energy_pct")
    if changes is None:
        changes = [-20, -10, 10, 20]
    for x in sorted({float(c) for c in changes}):
        if x > -100 and abs(x) > 1e-9:
            found.append(
                dict(
                    key=f"energy_{x:+g}",
                    group="energy",
                    label=f"Energy use {x:+g}%",
                    x=x,
                    case=dict(energy=1 + x / 100),
                )
            )
    prices = {k: v for k, v in (wanted.get("prices") or {}).items() if v is not None}
    if prices:
        other = dict(inputs, ice=dict(inputs["ice"]), ev=dict(inputs["ev"]))
        other["battery"] = dict(inputs["battery"])
        for part, name, key in (
            ("ice", "price", "ice_price"),
            ("ev", "price", "ev_price"),
            ("battery", "price_kwh", "battery_kwh"),
        ):
            other[part][name] = prices.get(key, other[part][name])
        values = model_values(other)
        case = {k: values[k] for k in ("ice_F", "ev_F", "bat_day", "wear_ac", "wear_dc")}
        found.append(
            dict(key="prices", group="prices", label="Other purchase prices", x=None, case=case)
        )
    return found


def suggested_sizes(n):
    """Four rounded order volumes below the number of stops."""
    shares = (0.15, 0.3, 0.6, 0.9) if 0.15 * n >= 3 else (0.3, 0.5, 0.7, 0.9)
    return sorted({max(x for x in NEAT if x <= max(share * n, 1)) for share in shares})


def suggested_distances(mean):
    """Half, one, one and a half and two times the present mean depot distance, rounded."""
    near = min(NEAT_KM, key=lambda x: abs(math.log(x / max(mean, 1e-3))))
    return [round(near * f, 2) for f in (0.5, 1.0, 1.5, 2.0)]


def make_problem(name, data):
    """Build a problem from its name, which is day, the key of a test or map_size_group_level."""
    day = data["day"]
    if name == "day":
        return day
    if not name.startswith("map_"):
        case = data["cases"][name]
        s = day["s"]
        if "stop_min" in case:
            s = stop_hours(day["orders"], case["stop_min"], data["base"]["extra_order_min"])
        return dict(day, name=name, case=case, s=s)
    n, g, level = (int(x) for x in name.split("_")[1:])
    ids = np.sort(np.random.default_rng([2022, n, g]).choice(day["ids"], n, replace=False))
    f = data["levels"][level] / mean_depot_distance(day["D"], ids)
    ix = np.concatenate([[0], ids])
    return dict(
        name=name,
        case={},
        places=[day["places"][i] for i in ix],
        ids=ids,
        factor=f,
        D=day["D"][np.ix_(ix, ix)] * f,
        T=day["T"][np.ix_(ix, ix)] * f,
        q=day["q"][ix].copy(),
        orders=day["orders"][ix].copy(),
        s=day["s"][ix].copy(),
    )

# Hybrid genetic search of the paper (Section 3.2, after Vidal, 2022)
#
# A solution is held in the arrays of Sol. A trip is a list of stops and a duty is the list of trips
# of one vehicle.

EPS = 1e-7

# Positions in the parameter vector P. Money is in the currency of the inputs.
(
    iEV,    # 1 for an electric vehicle, 0 for a conventional one
    iQ,     # payload of a vehicle in kg
    iA0,    # energy or fuel of the empty vehicle per km
    iA1,    # extra energy or fuel per km and kg of payload
    iAUX,   # power of lights and electronics in kW, on during driving and service
    iFIX,   # cost of a vehicle with its battery per day
    iCD,    # cost of a driver per hour
    iTPAY,  # shortest time in hours that is paid
    iTW,    # opening hours of the depot, the longest working day
    iTL,    # loading time per trip in hours
    iCM,    # maintenance cost per km
    iUSE,   # cost per kWh or litre used, with energy at the night price, carbon and wear
    iIDLE,  # fuel for idling at each loading in litres
    iBU,    # usable battery capacity in kWh
    iMU,    # planning margin on the energy of a trip, as a share
    iTPL,   # time to plug in and out in hours
    iPW1,   # charging power into the battery in kW, up to iKINK
    iKINK,  # battery level in kWh where charging slows down
    iPW2,   # charging power into the battery in kW, above iKINK
    iPREM,  # extra price of a kWh charged by day instead of at night
    iDAY,   # 1 if vehicles may charge between trips
    iTN,    # hours of the night for charging
    iCHG,   # cost of a charger per day, with the demand charge
    iMAXR,  # most trips of one vehicle
    iKMAX,  # most vehicles
    iGRID,  # number of start times tested when chargers are shared
    iEND,   # battery level in kWh a vehicle needs at the end of the day
) = range(27)

# Problem data. DT holds distance and time, q payload, s service time, nb nearest points.
Dat = collections.namedtuple("Dat", "DT q s nb")
# Current solution. seq and ln hold the stops and length of each trip, F the running sums, tm the
# trip totals, tr and pos the trip and position of each stop, veh the vehicle of each trip, vt and
# vn the trips of each vehicle, vc and vs its cost and totals, mod the time of the last change. The
# other fields are work space.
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
def trip_limit(P):
    """Largest energy use of one trip that starts with a full battery."""
    return min(P[iBU] / (1 + P[iMU]), P[iBU] - P[iEND])


@njit(cache=True, inline="always")
def day_tariff(P, least, most):
    """Lower limit on the extra cost of charging between least and most kWh by day."""
    return P[iPREM] * (least if P[iPREM] > 0 else most)


@njit(cache=True, inline="always")
def charges_by_day(P, nt, worst):
    """Return True if a duty of nt trips charges by day, by need or because it is cheaper."""
    return P[iDAY] > 0 and nt > 1 and (worst > P[iBU] + EPS or P[iPREM] < 0)


@njit(cache=True)
def trim_charging(P, nt, E, lv):
    """Lower the departure levels lv as far as the later trips allow, without losing time.

    Returns the energy charged by day. Later charging is reduced first, because it is needed by the
    fewest trips.
    """
    cut = np.zeros(nt)
    room = 1e18
    for r in range(nt - 1, 0, -1):
        need = (1 + P[iMU]) * E[r]
        if r == nt - 1:
            need = max(need, E[r] + P[iEND])
        room = min(room, lv[r] - need)
        cut[r] = max(min(lv[r] - lv[r - 1] + E[r - 1], room), 0.0)
        room -= cut[r]
    down = 0.0
    used = 0.0
    for r in range(1, nt):
        down += cut[r]
        used += E[r - 1]
        lv[r] -= down
    return max(lv[nt - 1] - (P[iBU] - used), 0.0)


@njit(cache=True)
def charge_dp(P, wT, nt, E, T, G, out, lim):
    """Best charging plan for trips in a given order, by dynamic programming on the battery level.

    The departure level of trip r is written to out[r]. Returns the cost of paid time, day tariff
    and overtime, the duration of the duty and the energy charged by day. Plans that must cost at
    least lim are dropped on the way. For more than five trips, only the fastest plans are kept, and
    the energy that they do not need is taken out at the end.
    """
    Bu, mu, tl, tpl = P[iBU], P[iMU], P[iTL], P[iTPL]
    lean = nt > 5
    cap = max(6 * (G + 4), nt * (G + 3))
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
    more_e = max(P[iMU] * E[nt - 1], P[iEND])  # energy that is still needed after the trips
    more_t = 0.0
    used = 0.0
    for r in range(1, nt):
        more_e += E[r]
        more_t += T[r] + tl
    least = max(E[0] + more_e - Bu, 0.0)
    cl = np.empty(room)
    ct_ = np.empty(room)
    cp = np.empty(room, np.int64)
    for r in range(1, nt):
        need = (1 + mu) * E[r]
        if r == nt - 1:
            need = max(need, E[r] + P[iEND])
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
        more_t -= T[r] + tl
        used += E[r - 1]
        k = 0
        for j in range(m):  # drop plans that cannot stay below the limit
            short = max(more_e - cl[j], 0.0)
            D = ct_[j] + more_t + max(short / P[iPW1] - (nt - 1 - r) * max(tl - tpl, 0.0), 0.0)
            g = used + more_e
            if P[iPREM] > 0:
                g = least if lean else cl[j] - (Bu - used) + short
            low = P[iCD] * max(D, P[iTPAY]) + P[iPREM] * g + wT * max(D - P[iTW], 0.0)
            if low < lim + 1e-9:
                cl[k] = cl[j]
                ct_[k] = ct_[j]
                cp[k] = cp[j]
                k += 1
        m = k
        more_e -= E[r]
        # discard plans that are slower and leave less energy than another plan
        order = np.argsort(-cl[:m])
        k = 0
        bt = 1e18
        for z in range(m):
            j = order[z]
            if ct_[j] < bt - 1e-12 or (
                not lean and k > 0 and ct_[j] <= bt + 1e-12 and cl[j] < lev[r, k - 1] - 1e-9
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
    path = np.empty(nt)
    for i in range(cnt[nt - 1]):
        D = tim[nt - 1, i]
        g = max(lev[nt - 1, i] - (Bu - sE), 0.0)
        if lean and P[iPREM] > 0:
            j = i
            for r in range(nt - 1, -1, -1):
                path[r] = lev[r, j]
                j = par[r, j]
            g = trim_charging(P, nt, E, path)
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
    if lean and P[iPREM] > 0:
        trim_charging(P, nt, E, out)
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
    lower limit on its cost reaches the best plan or lim. More than five trips are driven in the
    order of their energy use, with a grid that is five times coarser.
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
    need = max(sE + max(P[iMU] * E[:nt].min(), P[iEND]) - P[iBU], 0.0)
    hide = max(P[iTL] - P[iTPL], 0.0)  # charging hours that fit into the loading time
    fl = sT + nt * P[iTL] + max(need / P[iPW1] - (nt - 1) * hide, 0.0)
    floor = P[iCD] * max(fl, P[iTPAY]) + day_tariff(P, need, sE) + wT * max(fl - P[iTW], 0.0)
    if nt <= 5:
        a = np.arange(nt)
    else:
        G = G // 5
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
            if i == nt - 1:
                x = max(x, run + P[iEND] - P[iBU])
            if x > 0:
                more = max(more, x)
                extra = max(extra, x / P[iPW1] - i * hide) if i > 0 else 1e6
        fl = sT + nt * P[iTL] + extra
        low = P[iCD] * max(fl, P[iTPAY]) + day_tariff(P, more, sE) + wT * max(fl - P[iTW], 0.0)
        c = 1e18
        D = 0.0
        g = 0.0
        if low < min(best, lim) - 1e-9:
            c, D, g = charge_dp(P, wT, nt, e, t, G, out, min(best, lim))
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
    if P[iEV] > 0 and (
        sE * (1 + P[iMU]) > P[iBU] or sE > P[iBU] - P[iEND] + EPS or charges_by_day(P, nt, 0.0)
    ):
        cap = trip_limit(P)
        z0 = ck.shape[0]
        half = (cv.shape[0] - z0) // 2
        e = cv[z0 : z0 + half]  # scratch space after the memory table
        sC = 0.0
        for r in range(nt):
            e[r] = E[r]
            if E[r] > cap + EPS:
                pen += W[1] * (1 + P[iMU]) * (E[r] - cap)
                e[r] = cap
            sC += e[r]
        # most demanding order first is the best order when nothing is charged by day
        es = cv[z0 + half : z0 + 2 * half]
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
        worst = max(worst, run + P[iEND])
        over = worst - P[iBU]
        if over > EPS or charges_by_day(P, nt, worst):
            if charges_by_day(P, nt, worst):
                need = max(sC + max(P[iMU] * es[nt - 1], P[iEND]) - P[iBU], 0.0)
                hide = max(P[iTL] - P[iTPL], 0.0)
                fl = sT + nt * P[iTL] + max(need / P[iPW1] - (nt - 1) * hide, 0.0)
                f = (
                    c
                    + pen
                    + P[iCD] * max(fl, P[iTPAY])
                    + day_tariff(P, need, sC)
                    + W[2] * max(fl - P[iTW], 0.0)
                )
                if f >= limit:
                    return f
                if nt == 2 and P[iPREM] >= 0:  # with one stop, charging just enough is best
                    x = 1e18
                    for r in range(2):
                        left = P[iBU] - e[r]
                        up = max((1 + P[iMU]) * e[1 - r], e[1 - r] + P[iEND])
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
        if k > P[iMAXR]:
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
            D += max(need / P[iPW1] - (n - 1) * max(P[iTL] - P[iTPL], 0.0), 0.0)
    return (
        P[iFIX]
        + P[iCM] * (vs[v, 0] + dd)
        + (P[iUSE] + min(P[iPREM], 0.0)) * (vs[v, 2] + dE)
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
def may_improve(
    DT, nq, ns_, seq, F, tm, vs, vc, veh, vn, P, W, sa, na, sb, nb_, ta, tb, vnew, m1, m2
):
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
                if tried_new or S.vn[a] == 1:
                    continue
                tried_new = True
                if used_vehicles(S) >= kmax:
                    continue
            if S.vn[b] >= P[iMAXR]:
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
    """Improve a solution until no move lowers the cost.

    The moves are relocate, swap, 2-opt*, a new trip, and trips moved between vehicles.
    """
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
                    if may_improve(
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
                        if c < 0 or S.vn[c] >= P[iMAXR]:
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
    cap = trip_limit(P) if P[iEV] > 0 else 1e18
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
    R = int(P[iMAXR])
    K = min(kmax, nt)
    if K * R < nt:
        K = min(nt, (nt + R - 1) // R)
    C = np.full((nt + 1, R + 1), 1e18)
    qq = np.empty(R)
    dd_ = np.empty(R)
    tt_ = np.empty(R)
    ee = np.empty(R)
    P0 = P.copy()
    P0[iDAY] = 0
    for i in range(nt):
        hours = 0.0
        for r in range(1, R + 1):
            if i + r > nt:
                break
            hours += S.tm[i + r - 1, 2] + P[iTL]
            qq[r - 1] = S.tm[i + r - 1, 0]
            dd_[r - 1] = S.tm[i + r - 1, 1]
            tt_[r - 1] = S.tm[i + r - 1, 2]
            ee[r - 1] = S.tm[i + r - 1, 3]
            # the charging plan is left out for duties that are much too long anyway
            Pr = P0 if r > 8 and hours > 1.2 * P[iTW] else P
            C[i, r] = duty_cost(Pr, W, r, qq, dd_, tt_, ee, ck, cv, 1e18)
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
def violations(P, S):
    """Total payload, battery and time violations of the solution."""
    xq = 0.0
    xe = 0.0
    xt = 0.0
    cap = trip_limit(P) if P[iEV] > 0 else 1e18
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
            worst = max(worst, run + P[iEND])
            if worst > P[iBU] + EPS:
                if charges_by_day(P, k, worst):
                    bo = np.empty(k, np.int64)
                    bl = np.empty(k)
                    _, D, _ = day_plan(P, 1e6, k, e, T, int(P[iGRID]), bo, bl, 1e18)
                else:
                    xe += worst - P[iBU]
        xt += max(D - P[iTW] - EPS, 0.0)
    return xq, xe, xt


@njit(cache=True)
def pack_night(h, k, TN, place):
    """Fewest chargers that restore all vehicles overnight.

    The charger of each vehicle is written to place. A first plan puts the longest charging times
    first. A search with a limited number of steps then tries to do with fewer chargers.
    """
    if k == 0:
        return 0
    lb = max(1, int(np.ceil(h[:k].sum() / TN - 1e-9)))
    for c in range(1, k):  # a charger serves at most c vehicles that need more than TN / (c + 1)
        many = 0
        for i in range(k):
            if h[i] > TN / (c + 1) + 1e-9:
                many += 1
        lb = max(lb, (many + c - 1) // c)
    o = np.argsort(-h[:k])
    load = np.zeros(k)
    m = 0
    for i in o:
        for b in range(k):
            if load[b] + h[i] <= TN + 1e-9 or load[b] == 0:
                load[b] += h[i]
                place[i] = b
                m = max(m, b + 1)
                break
    steps = 0
    for cap in range(lb, m):
        ch = np.zeros(k, np.int64) - 1
        used = np.zeros(k + 1, np.int64)
        ld = np.zeros(cap)
        i = 0
        while i >= 0:
            if i == k:
                for r in range(k):
                    place[o[r]] = ch[r]
                return cap
            steps += 1
            if steps > 20000:
                return m
            x = h[o[i]]
            if ch[i] >= 0:
                ld[ch[i]] -= x
            ch[i] += 1
            last = min(used[i], cap - 1)  # one empty charger is as good as another
            while ch[i] <= last and ld[ch[i]] + x > TN + 1e-9:
                ch[i] += 1
            if ch[i] > last:
                ch[i] = -1
                i -= 1
            else:
                ld[ch[i]] += x
                used[i + 1] = max(used[i], ch[i] + 1)
                i += 1
    return m


@njit(cache=True)
def stagger(ia, ib, ni, slack, K, st):
    """Choose start times so that as few vehicles as possible charge at once.

    Every vehicle in turn takes the best of all start times in steps of five minutes. Returns the
    largest number of vehicles that charge at the same time.
    """
    step = 1.0 / 12
    tot = ni[:K].sum()
    fa = np.empty(tot)
    fb = np.empty(tot)
    count = np.empty(tot, np.int64)
    pk = tot
    for sweep in range(4):
        for x in range(K):
            if ni[x] == 0:
                continue
            m = 0
            for y in range(K):
                if y != x:
                    for i in range(ni[y]):
                        fa[m] = st[y] + ia[y, i]
                        fb[m] = st[y] + ib[y, i]
                        m += 1
            alone = 0
            base = 0.0
            for i in range(m):
                count[i] = 0
                for j in range(m):
                    if fa[j] <= fa[i] + 1e-9 and fa[i] < fb[j] - 1e-9:
                        count[i] += 1
                    if j < i:
                        base += max(0.0, min(fb[i], fb[j]) - max(fa[i], fa[j]))
                alone = max(alone, count[i])
            bestp = tot + 1
            bs = st[x]
            bover = 1e18
            for z in range(int(slack[x] / step + 1e-9) + 2):
                s0 = min(z * step, slack[x])
                p = max(alone, 1)
                ov = base
                for i in range(ni[x]):
                    a = s0 + ia[x, i]
                    b = s0 + ib[x, i]
                    c = 1
                    for j in range(m):
                        if fa[j] <= a + 1e-9 and a < fb[j] - 1e-9:
                            c += 1
                        if a <= fa[j] + 1e-9 and fa[j] < b - 1e-9:
                            p = max(p, count[j] + 1)
                        ov += max(0.0, min(b, fb[j]) - max(a, fa[j]))
                    p = max(p, c)
                if p < bestp or (p == bestp and ov < bover - 1e-9):
                    bestp = p
                    bs = s0
                    bover = ov
            st[x] = bs
            pk = bestp
        if pk <= 1:
            break
    return pk


@njit(cache=True)
def finish_plan(P, S, G, starts, orders, levels, place):
    """Set the charging plans, start times and chargers of a complete solution."""
    K = 0
    MV = S.vn.shape[0]
    R = S.vt.shape[1]
    kv = used_vehicles(S)
    night = np.zeros(kv)
    slack = np.zeros(kv)
    ia = np.zeros((kv, R))
    ib = np.zeros((kv, R))
    ni = np.zeros(kv, np.int64)
    ids = np.zeros(kv, np.int64)
    prem = 0.0
    for v in range(MV):
        k = S.vn[v]
        starts[v] = 0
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
            worst = max(worst, run + P[iEND])
            if charges_by_day(P, k, worst):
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
        slack[K] = max(P[iTW] - D, 0.0)
        for r in range(k):
            orders[v, r] = o[r]
            if P[iEV] > 0:
                levels[v, r] = lv[r]
        K += 1
    nu = 0
    if P[iEV] > 0:
        bins = np.zeros(K, np.int64)
        nu = pack_night(night, K, P[iTN], bins)
        for x in range(K):
            place[ids[x]] = bins[x]
        if ni.sum() > 0:
            st = np.zeros(K)
            nu = max(nu, stagger(ia, ib, ni, slack, K, st))
            for x in range(K):
                starts[ids[x]] = st[x]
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
def store_plan(S, tour, mark):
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
def restore_plan(A, P, W, S, tour, mark, ck, cv):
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
    xq, xe, xt = violations(P, S)
    g = 0 if (xq + xe + xt) == 0 else 1
    i = pop.size[g]
    store_plan(S, pop.tour[g, i], pop.mark[g, i])
    cost = pen_total(S)
    K = used_vehicles(S)
    better = False
    if g == 0:
        MV = S.vn.shape[0]
        if P[iEV] > 0 and P[iCHG] > 0:
            R = S.vt.shape[1]
            K, nu, _ = finish_plan(
                P,
                S,
                int(P[iGRID]),
                np.zeros(MV),
                np.zeros((MV, R), np.int64),
                np.zeros((MV, R)),
                np.zeros(MV, np.int64),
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
def pick_parent(pop, W, bf0, bf1):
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
                if v != v0 and 0 < S.vn[v] < P[iMAXR]:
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
            g1, i1 = pick_parent(pop, W, bf0, bf1)
            g2, i2 = pick_parent(pop, W, bf0, bf1)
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
        x = violations(P, S)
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
            y = violations(P, S)
            if y[0] + y[1] + y[2] == 0:
                for v in range(S.vn.shape[0]):
                    if S.vn[v] > 0:
                        recost(P, W, S, v, ck, cv)
                g, better = add_ind(A, P, W, S, pop)
        if g == 0 and (better or np.random.random() < 0.05) and used_vehicles(S) > 1:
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


def new_state(n, trips):
    """Allocate the working arrays for n stops and at most the given trips per vehicle.

    Every stop can have its own trip, so the number of trips on a day has no other limit.
    """
    m = n + 3
    S = Sol(
        np.zeros((m, n + 3), np.int64),
        np.zeros(m, np.int64),
        np.zeros((m, n + 3, 4)),
        np.zeros((m, 4)),
        np.zeros(n + 1, np.int64),
        np.zeros(n + 1, np.int64),
        np.full(m, -1, np.int64),
        np.zeros((m, trips + 1), np.int64),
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
        np.zeros(trips + 2),
        np.zeros(trips + 2),
        np.zeros(trips + 2),
        np.zeros(trips + 2),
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
    return S, pop, np.zeros(1 << 15, np.uint64), np.zeros((1 << 15) + 2 * (trips + 2))


def neighbours(D, k=20):
    """The k nearest stops of each stop."""
    n = D.shape[0] - 1
    M = np.minimum(D, D.T).astype(float).copy()
    np.fill_diagonal(M, 1e18)
    M[:, 0] = 1e18
    k = min(k, n - 1)
    nb = np.full((n + 1, max(k, 1)), -1, np.int64)
    for i in range(1, n + 1):
        nb[i, :k] = np.argsort(M[i], kind="stable")[:k]
    return nb


def most_trips(prob, p):
    """Largest number of trips that one vehicle can make on a day, from time and payload."""
    T, q = prob["T"], prob["q"]
    shortest = np.sort(p["load"] + T[0, 1:].min() + prob["s"][1:] + T[1:, 0].min())
    by_time = int(np.sum(np.cumsum(shortest) <= p["Tw"] + 1e-9))
    # two trips that fit into one are joined, so all but one are more than half full or half empty
    by_use = 2 * math.ceil(q.sum() / p["Q"]) + 2
    if p["ev"] and p["day"]:
        by_use += math.ceil(2 * (p["Bu"] + p["p1"] * p["Tw"]) / max(trip_limit_of(p), 1e-6))
    return max(min(by_time, by_use), 8)


def trip_limit_of(p):
    """Largest energy use of one trip in kWh."""
    return min(p["Bu"] / (1 + p["mu"]), p["Bu"] - p["end"])


def scale_prices(p):
    """Multiply all prices by a power of ten and return the values and the factor.

    The cost of a day then has the size for which the search was built, so the currency has no
    influence.
    """
    day_cost = p["F"] + p["bat"] + p["wage"] * p["Tw"]
    f = 10.0 ** -round(math.log10(day_cost / 4000.0)) if day_cost > 0 else 1.0
    prices = ("F", "bat", "wage", "maint", "price", "price_day", "scc", "wear", "charger")
    return dict(p, **{k: f * p[k] for k in prices if k in p}), f


def parameter_vector(p, kmax, trips):
    """Parameter vector P of the compiled functions."""
    P = np.zeros(27)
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
    P[iMAXR] = trips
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
        P[iEND] = p["end"]
    else:
        P[iUSE] = p["price"] + p["scc"] * p["phi"]
    return P


def search_once(prob, p, kmax, seed, rule):
    """Run the hybrid genetic search once and return the best solution found.

    The rule holds the iterations without improvement after which the run stops (patience), those
    without any solution (first) and the largest number (most). With only_first the run stops at the
    first solution.
    """
    A = Dat(
        np.stack([prob["D"], prob["T"]], axis=2).copy(), prob["q"], prob["s"], neighbours(prob["D"])
    )
    n = len(prob["q"]) - 1
    trips = most_trips(prob, p)
    p, f = scale_prices(p)
    P = parameter_vector(p, min(kmax, n), trips)
    S, pop, ck, cv = new_state(n, trips)
    unit = (P[iFIX] + P[iCD] * max(P[iTPAY], P[iTW] / 2)) or 1.0
    W = np.array(
        [
            unit / (0.1 * P[iQ]),
            unit / (0.1 * P[iBU]) if P[iEV] else 1.0,
            unit / (0.1 * P[iTW]),
        ]
    )
    stat = np.zeros(6)
    restart_after, last_gain = 2000 + 20 * n, 0
    seed_rng(seed)
    t0 = time.perf_counter()
    trace, best, blocks = [], 1e18, 0
    while True:
        kred = 0
        # one block in four tries to serve the day with one vehicle fewer
        if blocks % 4 == 3 and pop.info[0] < 1e17 and pop.info[1] > 1:
            kred = int(pop.info[1]) - 1
        evolve(A, P, W, S, pop, ck, cv, 5, stat, kred)
        blocks += 1
        done = int(stat[0])
        if pop.info[0] < best - 1e-6:
            best = float(pop.info[0])
            trace.append((round(time.perf_counter() - t0, 3), done, best / f))
            last_gain = done
            if rule["only_first"]:
                break
        elif done - last_gain > restart_after:
            pop.size[:] = 0
            stat[5] = 0
            last_gain = done
        if done >= rule["most"] or done - last_gain >= rule["patience" if trace else "first"]:
            break
        if not trace and done >= rule["first"]:
            break
    res = dict(
        seed=seed,
        iterations=done,
        seconds=round(time.perf_counter() - t0, 4),
        trace=trace,
        feasible=bool(trace),
    )
    if not trace:
        return res, []
    restore_plan(A, P, W, S, pop.best[0], pop.best[1], ck, cv)
    res["search_cost"] = best / f
    # the charging levels are refined at the end, and the plan of the search is kept as a reserve
    return res, [read_plan(P, S, grid) for grid in (400, int(P[iGRID]))]


def read_plan(P, S, grid):
    """Read the solution from the compiled arrays, with charging levels on the given grid."""
    MV, R = S.vt.shape
    start, order, level = np.zeros(MV), np.zeros((MV, R), np.int64), np.zeros((MV, R))
    place = np.zeros(MV, np.int64)
    _, nu, _ = finish_plan(P, S, grid, start, order, level, place)
    vehicles = []
    for v in range(MV):
        if S.vn[v] == 0:
            continue
        trips = [S.vt[v, order[v, r]] for r in range(S.vn[v])]
        vehicles.append(
            dict(
                start=float(start[v]),
                trips=[[int(x) for x in S.seq[t, 1 : S.ln[t] + 1]] for t in trips],
                depart=[float(level[v, r]) for r in range(S.vn[v])] if P[iEV] else [],
                charger=int(place[v]),
            )
        )
    return dict(vehicles=vehicles, chargers=int(nu))


def solve_once(prob, p, kmax, seed, rule):
    """Solve one problem and option and check the solution with separate code."""
    r, plans = search_once(prob, p, kmax, seed, rule)
    for plan in plans:
        r.update(plan)
        r["check"] = check_solution(prob, p, r)
        if r["check"]["total"] <= r["search_cost"] * (1 + 1e-6):
            return r
    if plans:
        raise CheckError("the recalculated cost is higher than the cost of the search")
    return r

# Solution check, which recalculates every limit and cost in plain Python
#
# This part does not use any function of the search.


class CheckError(Exception):
    """Raised when a solution breaks a limit of the model."""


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


def fewest_chargers_possible(hours, night):
    """Simple lower limit on the number of chargers that restore all vehicles overnight."""
    least = max(1, math.ceil(sum(hours) / night - 1e-6))
    for c in range(1, len(hours)):  # at most c vehicles above night / (c + 1) share a charger
        least = max(least, math.ceil(sum(h > night / (c + 1) + 1e-6 for h in hours) / c))
    return least


def check_solution(prob, p, sol):
    """Test every limit of a solution and compute its cost, Equations (1) to (12)."""
    tol = 1e-6
    n = len(prob["q"]) - 1
    seen = sorted(i for v in sol["vehicles"] for t in v["trips"] for i in t)
    if seen != list(range(1, n + 1)):
        raise CheckError("a delivery point is missing or served twice")
    if any(not t for v in sol["vehicles"] for t in v["trips"] or [[]]):
        raise CheckError("a vehicle or trip without a stop")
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
    for k, v in enumerate(sol["vehicles"]):
        clock_h = v["start"]
        if clock_h < -tol:
            raise CheckError("start before the working day")
        level = p.get("Bu", 0.0)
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
                        raise CheckError("daytime charging in an option without it")
                    h = p["plug"] + charge_hours(p, dep) - charge_hours(p, max(level, 0.0))
                    events.append((k, clock_h, clock_h + h, dep - level, level, dep))
                    tot["day_kwh"] += dep - level
                    wait = max(wait, h)
                    level = dep
                if (1 + p["mu"]) * use > level + tol:
                    raise CheckError("a trip needs more energy than the battery holds")
            tot["depot"] += wait
            clock_h += wait
            trips_out.append(
                dict(
                    vehicle=k + 1,
                    trip=r + 1,
                    start=clock_h,
                    end=clock_h + hours,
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
            clock_h += hours
            level -= use
            tot["distance"] += dist
            tot["drive_service"] += hours
            tot["driving"] += hours - sum(prob["s"][i] for i in stops)
            tot["use"] += use
        if clock_h > p["Tw"] + tol:
            raise CheckError(f"the working day ends after {clock_h:.3f} hours")
        duty = clock_h - v["start"]
        longest = max(longest, duty)
        tot["paid"] += max(duty, p["Tpay"])
        if p["ev"]:
            nights.append(p["plug"] + charge_hours(p, p["Bu"]) - charge_hours(p, max(level, 0.0)))
            tot["night_kwh"] += p["Bu"] - level
    c["labour"] = p["wage"] * tot["paid"]
    c["maintenance"] = p["maint"] * tot["distance"]
    nu = least = 0
    if p["ev"]:
        if abs(tot["day_kwh"] + tot["night_kwh"] - tot["use"]) > 1e-5:
            raise CheckError("day and night energy do not add up")
        nu = int(sol["chargers"])
        booked = [0.0] * nu
        for v, h in zip(sol["vehicles"], nights):
            if not 0 <= v["charger"] < nu:
                raise CheckError("a vehicle has no charger for the night")
            booked[v["charger"]] += h
        if max(booked) > p["TN"] + tol:
            raise CheckError(f"a charger is needed for {max(booked):.3f} hours of the night")
        peak = 0
        for e in events:
            peak = max(peak, sum(1 for x in events if x[1] <= e[1] + 1e-9 and e[1] < x[2] - 1e-9))
        if nu < peak:
            raise CheckError(f"{nu} chargers reported, {peak} needed by day")
        least = max(peak, fewest_chargers_possible(nights, p["TN"]))
        if nu < least:
            raise CheckError(f"{nu} chargers reported, at least {least} needed")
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
        chargers_least=least,
        trips=len(trips_out),
        longest=longest,
        trips_list=trips_out,
        events=[list(e) for e in events],
        nights=nights,
        **tot,
    )

# Lower bounds on the total cost (Section 3.3 of the paper)
#
# The bound comes from a linear relaxation with load flows, rounded capacity cuts and pricing.


class OutOfTime(Exception):
    """Raised when a lower bound is not finished within its time."""


class Relaxation:
    """Linear relaxation for a fleet of K vehicles.

    Arcs between stops are added by pricing. The final value is corrected so that it stays
    a valid bound even if an arc with a small negative reduced cost is left out.
    """

    def __init__(self, prob, p, routes, deadline):
        self.p, self.D, self.T, self.q, self.s = p, prob["D"], prob["T"], prob["q"], prob["s"]
        self.N = len(self.q)
        self.deadline = deadline
        self.kmin = math.ceil(self.q.sum() / p["Q"] - 1e-9)
        self.up = self.down = 0.0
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
        for stops in routes:
            for a, b in zip([0] + stops, stops + [0]):
                have[a, b] = True
        self.start = have
        self.cuts = {}
        if p["ev"]:
            u = p["u0"] * shortest_paths(self.D) + p["aux"] * shortest_paths(self.T)
            self.emin = float(
                min(u[0, i] + u[i, 0] + p["aux"] * self.s[i] for i in range(1, self.N))
            )

    def too_few(self, K):
        """Check by simple arithmetic whether K vehicles are too few."""
        p = self.p
        off = self.T + np.diag(np.full(self.N, 1e9))
        m0 = max(K, self.kmin)
        lo = self.s.sum() + off[:, 1:].min(axis=0).sum() + m0 * p["load"]
        if lo > K * p["Tw"] + 1e-6:
            return True
        if p["ev"] and not p["day"]:
            d = self.D + np.diag(np.full(self.N, 1e9))
            e = p["u0"] * d[:, 1:].min(axis=0).sum() + p["aux"] * self.s.sum()
            return e > K * p["Bu"] + 1e-6
        return False

    def solve(self, K, goal="cost"):
        """Return a valid lower bound on the cost or energy, or None if K vehicles are too few."""
        have = self.start.copy()
        total = None
        for _ in range(12):
            z, rc = self._solve_lp(have, K, goal)
            if z is None:
                if have[1:, 1:].sum() >= (self.N - 1) * (self.N - 2):
                    return None
                have[1:, 1:] = ~np.eye(self.N - 1, dtype=bool)  # prove it with every arc
                continue
            rc[have] = 0.0
            np.fill_diagonal(rc, 0.0)
            corr = float(np.minimum(rc[1:, 1:].min(axis=0), 0.0).sum()) if self.N > 2 else 0.0
            total = z + corr
            if corr > -1e-6 * max(abs(z), 1.0):
                break
            have[1:, 1:] |= rc[1:, 1:] < -1e-9
        self.start = have
        return total

    def _solve_lp(self, have, K, goal):
        """Solve the relaxation with the given arcs and add cuts until none is violated."""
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
        rdep = add(dep, np.ones(len(dep)), max(K if goal == "cost" else 1, self.kmin), np.inf)
        per_k = []  # rows whose limit grows with the number of vehicles, with the growth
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
            cap = trip_limit_of(p)  # largest energy use of one trip
            gx = -ex.copy()
            gx[dep] += cap
            r = add(np.r_[allx, allf], np.r_[gx, -ef], e0, np.inf)
            erows.append((r, -1.0))
            if goal == "cost":
                fast = p["p1"]
                left = max(p["mu"] * self.emin, p["end"])  # energy left at the end of the day
                r = add(
                    np.r_[allx, allf, iG],
                    np.r_[ex, ef, -1.0],
                    -np.inf,
                    K * (p["Bu"] - left) - e0,
                )
                erows.append((r, 1.0))
                per_k.append((r, p["Bu"] - left))
                # each stop hides at most (loading - plug-in) hours of charging
                hide = max(p["load"] - p["plug"], 0.0)
                r = add(
                    np.r_[iW, iG, dep],
                    np.r_[1.0, -1 / fast, np.full(len(dep), hide - p["load"])],
                    K * hide,
                    np.inf,
                )
                per_k.append((r, hide))
                slow = 1 / fast + p["plug"] / p["Bu"]
                r = add([iW, iG], [1.0, -slow], K * p["load"], np.inf)
                per_k.append((r, p["load"]))
                r = add(
                    np.r_[iN, allx, allf, iG],
                    np.r_[p["TN"], -ex / fast, -ef / fast, 1 / fast],
                    K * p["plug"] + e0 / fast,
                    np.inf,
                )
                erows.append((r, -1.0 / fast))
                per_k.append((r, p["plug"]))
                if p["price_day"] < p["price"]:  # no more energy is charged than used
                    r = add(np.r_[iG, allx, allf], np.r_[1.0, -ex, -ef], -np.inf, e0)
                    erows.append((r, -1.0))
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
        if not self._run(h):
            return None, None
        h.setOptionValue("solver", "simplex")
        z, sol = h.getInfo().objective_function_value, h.getSolution()
        y, reduced = np.array(sol.row_dual), np.array(sol.col_dual)
        while True:
            x = np.array(sol.col_value[:A])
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
            if not self._run(h):
                return None, None
            z, sol = h.getInfo().objective_function_value, h.getSolution()
            y, reduced = np.array(sol.row_dual), np.array(sol.col_dual)
        if goal == "cost":  # least change of the bound with one vehicle more or less
            slope = p["F"] + p["bat"] + sum(y[r] * a for r, a in per_k)
            slope += reduced[iP] * p["Tpay"] + reduced[iT] * p["Tw"]
            self.up = slope + (y[rdep] if K >= self.kmin else 0.0)
            self.down = slope + y[rdep]
        # reduced cost of every arc between two stops, with its best load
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

    def _run(self, h):
        """Solve the linear programme with several solver settings.

        Returns True for optimal and False for proven infeasible.
        """
        import highspy

        st = highspy.HighsModelStatus
        for k in range(5):
            left = self.deadline - time.perf_counter()
            if left <= 0:
                raise OutOfTime
            h.setOptionValue("time_limit", h.getRunTime() + left)
            h.run()
            m = h.getModelStatus()
            if m == st.kOptimal:
                return True
            if m == st.kInfeasible:
                return False
            if m == st.kTimeLimit:
                raise OutOfTime
            h.clearSolver()
            h.setOptionValue("solver", ["simplex", "ipm", "simplex", "ipm", "simplex"][k])
            h.setOptionValue("presolve", "off" if k >= 2 else "on")
        raise RuntimeError("the model of the lower bound could not be solved")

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


def lower_bound(prob, p, upper, vehicles, kmax, routes, seconds):
    """Lower bound on the total cost over all numbers of vehicles.

    The number of vehicles of the best solution comes first. Other numbers follow only if the bound
    could be lower there, which the dual values of the relaxation show.
    """
    p, f = scale_prices(p)
    R = Relaxation(prob, p, routes, time.perf_counter() + seconds)
    upper *= f
    fixed = p["F"] + p["bat"] + p["wage"] * p["Tpay"]
    per_k = {}

    def evaluate(K):
        """Bound for K vehicles, or None if they are too few."""
        per_k[K] = None if R.too_few(K) else R.solve(K)
        return per_k[K]

    first = evaluate(vehicles)
    if first is None:
        raise RuntimeError("the lower bound contradicts a solution")
    down, K = R.down, vehicles
    while R.up < 0 and K < min(kmax, R.N - 1) and (K + 1) * fixed < upper:
        K += 1
        evaluate(K)
    K, v = vehicles, first
    while K > 1:
        best = min([upper] + [x for x in per_k.values() if x is not None])
        if v is not None and v - (K - 1) * max(down, 0.0) >= best:
            break
        K -= 1
        v = evaluate(K)
        down = R.down
        if v is None and K <= R.kmin:  # fewer vehicles are then too few as well
            break
    best = min([upper] + [x for x in per_k.values() if x is not None])
    return dict(
        bound=float(best / f),
        per_k={K: None if v is None else v / f for K, v in sorted(per_k.items())},
        cuts=len(R.cuts),
        arcs=int(R.start.sum()),
    )


def least_energy(prob, p, p_largest, seconds):
    """Least battery energy of any electric fleet, and the least energy of a single trip.

    The largest battery limits the energy of a trip, so the result holds for every battery size.
    """
    R = Relaxation(prob, dict(p, Bu=p_largest["Bu"], end=0.0), (), time.perf_counter() + seconds)
    v = R.solve(1, "energy")
    return dict(energy=float(v or 0.0), emin=R.emin)

# Parallel runs, saved runs, the battery search of S5, stages and results

STAGES = {1: ["day"], 2: ["day", "tests"], 3: ["day", "tests", "map"]}
BOUND_SECONDS = 900  # longest time for one lower bound
# mean length of a run in units of its patience, from the runs of the paper
LENGTH_SIZES = [25, 50, 100, 150]
LENGTH_SHORT, LENGTH_LONG = [1.05, 1.3, 2.3, 2.8], [1.05, 1.2, 2.1, 2.35]
# speed of a complete run against the speed of its first iterations, from the same runs
SPEED_LATER = {"S1": 1.15, "S2": 1.0, "S3": 0.95, "S4": 1.8, "S5": 1.15}


def stop_rule(n, level):
    """Iterations after which a run stops. The patience grows with the number of stops."""
    patience = 300 + 10 * n if level == 1 else 500 + 20 * n
    return dict(patience=patience, first=3 * patience, most=5 * patience, only_first=False)


def test_rule(n, level):
    """Rule for the short test of a battery size, which only asks whether there is a solution."""
    patience = stop_rule(n, level)["patience"]
    return dict(patience=patience, first=patience, most=patience, only_first=True)


def measured_iterations(n):
    """Iterations for one measurement of the speed, about equally long for every size."""
    return int(min(100 * max(171 / n, 1) ** 1.5, 1000))


def plain_types(o):
    """Convert NumPy values to standard Python types."""
    if isinstance(o, dict):
        return {str(k): plain_types(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [plain_types(v) for v in o]
    if isinstance(o, np.ndarray):
        return plain_types(o.tolist())
    if isinstance(o, (np.floating, np.integer, np.bool_)):
        return o.item()
    return o


def model_code():
    """Text of the parts that decide the results, from the facts to the lower bounds."""
    text = Path(__file__).read_text(encoding="utf-8")
    return text[text.index("def yearly_share(") : text.index("STAGES = {")]


def number_of_workers():
    """Number of cores to use. On Apple computers only performance cores are counted."""
    if sys.platform == "darwin":
        try:
            answer = subprocess.run(
                ["sysctl", "-n", "hw.perflevel0.physicalcpu"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            return max(1, int(answer.stdout))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    cores = os.cpu_count() or 1
    return cores - 1 if cores > 2 else cores


def lock_folder(folder):
    """Lock a folder for this program. The system releases the lock when the program ends."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        lock = open(folder / ".lock", "a+", encoding="utf-8")
    except OSError as e:
        raise ToolError(
            f"Nothing can be written in {folder}. {e.strerror or e}. Copy the "
            "program and the workbook into a folder of your own, for example in Documents."
        ) from None
    try:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        if e.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return lock  # some network drives have no locks
        lock.close()
        raise ToolError(
            "The program is already running in this folder, probably in another window. "
            "Close it there, or copy the program and the workbook into another folder."
        ) from None
    return lock


def stay_awake(on):
    """Keep the computer awake during the runs. Returns the helper process on a Mac."""
    if sys.platform == "darwin" and on and shutil.which("caffeinate"):
        return subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    if os.name == "nt":
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)
    return None


WORKER_DATA = {}  # filled once in every worker process


def start_worker(data):
    """Prepare a worker process. The data arrive in memory and are never written to a file."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the main process handles Control and C
    WORKER_DATA.update(data)

    def watch(parent):
        """End the worker when the main process has ended."""
        parent.join()
        os._exit(0)

    if mp.parent_process() is not None:
        threading.Thread(target=watch, args=(mp.parent_process(),), daemon=True).start()


def compile_solver():
    """Compile the search with a small invented problem, or load the compiled functions."""
    n = 6
    place = np.arange(n + 1) * 1.0
    km = np.abs(place[:, None] - place[None, :])
    prob = dict(D=km, T=km / 25, q=np.r_[0.0, np.full(n, 100.0)], s=np.r_[0.0, np.full(n, 0.1)])
    p = option_values("S1", 0.0, WORKER_DATA["base"])
    p.update(Q=250.0, Tw=12.0, load=0.25)
    solve_once(prob, p, n, 1, dict(patience=20, first=20, most=20, only_first=False))
    return dict(ok=True)


def run_job(job):
    """Execute one job in a worker process. Errors are returned as text."""
    kind, a = job["kind"], job["args"]
    try:
        if kind == "compile":
            return dict(ok=True, result=compile_solver())
        prob = make_problem(a["problem"], WORKER_DATA)
        base = WORKER_DATA["base"]
        p = option_values(a["option"], a["extra"], base, prob["case"])
        if kind == "solve":
            r = solve_once(prob, p, a["kmax"], a["seed"], a["rule"])
        elif kind == "speed":
            n = len(prob["ids"])
            most = measured_iterations(n)
            rule = dict(patience=most, first=most, most=most, only_first=False)
            r, _ = search_once(prob, p, n, 1, rule)
        elif kind == "energy":
            largest = option_values(a["option"], base["max_extra"], base, prob["case"])
            r = least_energy(prob, p, largest, BOUND_SECONDS / 3)
        else:
            r = lower_bound(
                prob, p, a["upper"], a["vehicles"], a["kmax"], a["routes"], BOUND_SECONDS
            )
        return dict(ok=True, result=plain_types(r))
    except CheckError as e:
        return dict(ok=False, final=True, error=f"the solution failed the check, {e}")
    except OutOfTime:
        return dict(ok=False, final=True, error="not finished in time")
    except Exception:
        return dict(ok=False, final=False, error=traceback.format_exc())


class Runner:
    """Runs jobs in parallel and saves each result when it is ready."""

    def __init__(self, folder, data, workers, log, save=True):
        self.folder, self.data, self.workers, self.log = folder, data, workers, log
        self.save = save
        self.results, self.failed, self.queue, self.running = {}, {}, collections.deque(), {}
        self.same, self.finished = {}, {}  # jobs with the same contents, and their results
        self.known = set()  # names of all jobs
        self.pool, self.crashes = None, 0
        self.pace = [1.0, 1.0]  # expected and true seconds of the finished runs
        self.code = hashlib.sha256((VERSION + model_code()).encode()).hexdigest()
        self.problem_hash = {}

    def signature(self, kind, args):
        """Hash of the model code, the data and the settings of a job."""
        name, x = args["problem"], dict(args)
        prob = make_problem(x.pop("problem"), self.data)
        if name not in self.problem_hash:
            parts = [np.ascontiguousarray(prob[k]).tobytes() for k in ("D", "T", "q", "s")]
            self.problem_hash[name] = hashlib.sha256(b"".join(parts)).hexdigest()
        option, extra = x.pop("option"), x.pop("extra")
        p = option_values(option, extra, self.data["base"], prob["case"])
        values = {k: v for k, v in p.items() if k not in ("s", "extra")}
        if kind == "energy":
            values["largest"] = self.data["base"]["max_extra"]
        text = json.dumps(
            [self.code, self.problem_hash[name], kind, plain_types(values), plain_types(x)],
            sort_keys=True,
        )
        return hashlib.sha256(text.encode()).hexdigest()[:32]

    def submit(self, name, kind, seconds, front=False, **args):
        """Queue a job, or take its saved result. Jobs with the same contents run only once."""
        if name in self.known:
            return
        self.known.add(name)
        args = plain_types(args)
        job = dict(name=name, kind=kind, args=args, seconds=float(seconds), tries=0, crash=0)
        job["signature"] = self.signature(kind, args) if args else name
        sig = job["signature"]
        if sig in self.finished:
            self.keep(name, args, sig)
            return
        if sig in self.same:
            self.same[sig].append((name, args))
            return
        saved = self.folder / f"{sig}.json"
        if self.save and kind not in ("compile", "speed") and saved.exists():
            try:
                x = json.loads(saved.read_text(encoding="utf-8"))
                if x["signature"] == sig and self.still_right(kind, args, x["result"]):
                    self.finished[sig] = x["result"]
                    self.keep(name, args, sig)
                    return
            except (ValueError, KeyError, TypeError, IndexError, OSError, CheckError):
                self.log(f"the saved run {saved.name} cannot be used and is repeated")
        self.same[sig] = [(name, args)]
        (self.queue.appendleft if front else self.queue.append)(job)

    def still_right(self, kind, args, result):
        """Check the plan of a saved run again before it is used."""
        if kind != "solve" or not result["feasible"]:
            return True
        prob = make_problem(args["problem"], self.data)
        p = option_values(args["option"], args["extra"], self.data["base"], prob["case"])
        total = check_solution(prob, p, result)["total"]
        return abs(total - result["check"]["total"]) <= 1e-6 * max(total, 1.0)

    def forget(self, name):
        """Remove a finished job, so that it can be queued with other values."""
        for names in (self.results, self.failed):
            names.pop(name, None)
        self.known.discard(name)

    def keep(self, name, args, sig):
        """Give a finished result its name, problem and option."""
        where = {k: args[k] for k in ("problem", "option", "extra") if k in args}
        self.results[name] = dict(self.finished[sig], name=name, key=sig, **where)

    def store(self, job, result):
        """Keep the result of a job, and save it for the next start.

        Nothing is saved if the distances come from Google Maps, because single distances could
        be calculated from the trips.
        """
        sig = job["signature"]
        self.finished[sig] = result
        for name, args in self.same.pop(sig):
            self.keep(name, args, sig)
        if self.save and job["kind"] not in ("compile", "speed"):
            text = dict(name=job["name"], signature=sig, version=VERSION, result=result)
            write_text(self.folder / f"{sig}.json", json.dumps(text))

    def give_up(self, job, error):
        """Note a job that has no result."""
        for name, _ in self.same.pop(job["signature"]):
            self.failed[name] = error

    def start(self, job):
        """Send a job to the worker processes. Returns False if they have to be started again."""
        main = threading.current_thread() is threading.main_thread()
        before = signal.signal(signal.SIGINT, signal.SIG_IGN) if main else None
        try:  # a new worker process then never reacts to Control and C, not even while it starts
            if self.pool is None:
                self.pool = cf.ProcessPoolExecutor(
                    self.workers,
                    mp_context=mp.get_context("spawn"),
                    initializer=start_worker,
                    initargs=(self.data,),
                )
            self.running[self.pool.submit(run_job, job)] = (job, time.time())
            return True
        except cf.process.BrokenProcessPool:
            self.pool = None
            return False
        finally:
            if main:
                signal.signal(signal.SIGINT, before)

    def run(self, advance=lambda: None, tick=lambda: None):
        """Execute all queued jobs. The function advance may queue more after each result."""
        advance()
        while self.queue or self.running:
            while self.queue and len(self.running) < self.workers:
                job = self.queue.popleft()
                if not self.start(job):
                    self.queue.appendleft(job)
                    break
            done, _ = cf.wait(list(self.running), timeout=0.5, return_when=cf.FIRST_COMPLETED)
            for future in done:
                self.finish(*self.running.pop(future), future)
            if self.crashes > 6:
                raise ToolError(
                    "The calculation stops again and again, perhaps because the memory is full. "
                    "Close other programs and start again. Finished runs are kept."
                )
            if done:
                advance()
            tick()

    def finish(self, job, started, future):
        """Take the result of a job, or queue the job again after a problem."""
        try:
            answer = future.result()
        except Exception as e:  # a worker process ended unexpectedly
            self.log(f"worker stopped during {job['name']}: {e!r}")
            self.crashes += self.pool is not None  # all running jobs report the same stop
            self.pool = None
            job["crash"] += 1
            if job["crash"] <= 6:
                self.queue.append(job)
                return
            answer = dict(ok=False, final=True, error=f"worker stopped: {e!r}")
        if answer["ok"]:
            if job["kind"] == "solve":
                self.pace[0] += job["seconds"]
                self.pace[1] += time.time() - started
            self.store(job, answer["result"])
            return
        job["tries"] += 1
        self.log(f"problem in {job['name']}: {answer['error']}")
        if answer["final"] or job["tries"] >= 2:
            self.give_up(job, answer["error"])
        else:
            self.queue.appendleft(job)

    def seconds_open(self):
        """Expected working time of the queued and running jobs in seconds."""
        now, f = time.time(), min(max(self.pace[1] / self.pace[0], 0.2), 5.0)
        x = sum(f * job["seconds"] for job in self.queue)
        for job, started in self.running.values():
            x += max(f * job["seconds"] - (now - started), 0.05 * f * job["seconds"])
        return x

    def stop(self):
        """End all worker processes and empty the queue. Finished runs are kept."""
        if self.pool is not None:
            if self.running:  # idle workers end by themselves
                for process in list((getattr(self.pool, "_processes", None) or {}).values()):
                    try:
                        process.terminate()
                    except (OSError, ValueError):
                        pass
            end = threading.Thread(
                target=self.pool.shutdown, kwargs=dict(wait=True, cancel_futures=True), daemon=True
            )
            end.start()
            end.join(20)
            self.pool = None
        for jobs in (self.running, self.queue, self.same):
            jobs.clear()
        self.known = {*self.results, *self.failed}


class Study:
    """Plans the runs of all stages, finds the battery size of S5 and collects the results."""

    def __init__(self, inputs, base, day, level, folder, workers=None, log=print):
        self.inputs, self.base, self.day, self.level, self.log = inputs, base, day, level, log
        self.n = len(day["ids"])
        wanted = inputs["tests"]
        asked = wanted.get("options") or OPTIONS
        self.asked = [s for s in OPTIONS if s == "S1" or s in asked]
        self.tests = list_tests(inputs, base) if level >= 2 else []
        self.map_note, self.sizes, self.levels, self.groups = "", [], [], 0
        if level >= 3:
            self.plan_map(wanted)
        self.data = dict(
            day=day, base=base, cases={t["key"]: t["case"] for t in self.tests}, levels=self.levels
        )
        self.problems = dict(
            day=["day"],
            tests=[t["key"] for t in self.tests],
            map=[
                f"map_{n}_{g}_{k}"
                for k in range(len(self.levels))
                for n in self.sizes
                for g in range(1, self.groups + 1)
            ],
        )
        self.seeds_day, self.seeds = (3, 3) if level == 1 else (10, 3)
        self.workers = min(workers or number_of_workers(), 60)  # Windows allows no more than 61
        folder = Path(folder)
        self.lock = lock_folder(folder)
        self.google = inputs.get("source") == "Google Maps"
        self.runner = Runner(folder, self.data, self.workers, log, save=not self.google)
        self.probs, self.closed, self.s5, self.k1, self.fixed_k1 = {}, {}, {}, {}, {}
        self.best, self.moved, self.search_log, self.larger = {}, {}, [], {}
        self.stages, self.speed = [], {}
        self.awake = None

    def plan_map(self, wanted):
        """Choose order volumes, distances and groups for the map."""
        mean = mean_depot_distance(self.day["D"])
        sizes = wanted.get("sizes") or suggested_sizes(self.n)
        self.sizes = sorted({int(n) for n in sizes if 1 <= int(n) <= self.n})
        self.levels = sorted({float(d) for d in wanted.get("distances") or [] if d > 0})
        self.levels = self.levels or suggested_distances(mean)
        self.groups = int(wanted.get("groups") or 5)
        if self.n < FEWEST_FOR_MAP:
            self.map_note = f"The map needs at least {FEWEST_FOR_MAP} stops, but there are {self.n}"
        elif mean <= 0:
            self.map_note = "All distances to the depot are zero, so there is nothing to compare"
        elif not self.sizes:
            self.map_note = f"All order volumes for the map are larger than the {self.n} stops"
        if self.map_note:
            self.sizes, self.levels, self.groups = [], [], 0

    # Problems and options

    def prob(self, pr):
        """Return a problem and keep it in memory."""
        if pr not in self.probs:
            self.probs[pr] = make_problem(pr, self.data)
        return self.probs[pr]

    def values(self, pr, s, x=0):
        """Values of an option for a problem, with a battery that is x steps larger."""
        return option_values(s, x * self.base["step"], self.base, self.prob(pr)["case"])

    def size(self, pr):
        """Number of stops of a problem."""
        return int(pr.split("_")[1]) if pr.startswith("map_") else self.n

    def seed_count(self, pr):
        """Number of independent runs of a problem and option."""
        return self.seeds_day if pr == "day" else self.seeds

    def why_not(self, pr, s):
        """Return status and reason if an option is left out of a problem, else None."""
        if (pr, s) not in self.closed:
            self.closed[pr, s] = self.find_reason(pr, s)
        return self.closed[pr, s]

    def find_reason(self, pr, s):
        """Test whether an option is asked for and can reach every location."""
        if s not in self.asked:
            return "not asked", "This option was not selected in the workbook."
        if s == "S4" and self.base["dc_kw"] is None:
            return "no charger entered", "No DC charger is entered in the workbook."
        if s == "S5":
            return None
        out = out_of_reach(self.prob(pr), self.values(pr, s))
        places = self.prob(pr)["places"]
        for limit, text in (
            ("battery", "out of range of the electric vehicle"),
            ("time", "too far for a round trip within the opening hours"),
            ("load", "too heavy for the vehicle"),
        ):
            names = list(dict.fromkeys(places[i] for i in out[limit]))
            if names and limit == "battery" and self.values(pr, s)["end"] > 0:
                text = "out of reach, because the night is too short to charge the battery"
            if len(names) == 1:
                return "not possible", f"Location {names[0]} is {text}."
            if names:
                total = len(set(places)) - 1
                return "not possible", f"{len(names)} of {total} locations are {text}."
        return None

    # Queue of the runs

    def name(self, pr, s, seed, x=0, rule="full"):
        """Name of a run."""
        larger = f"_plus{x}_max{self.k1.get(pr, 0)}" if s == "S5" else ""
        return f"{pr}__{s}{larger}__{rule}__seed{seed}"

    def send(self, pr, s, seeds, x=0, rule="full", front=False):
        """Queue the runs of a problem and option."""
        n = self.size(pr)
        r = stop_rule(n, self.level) if rule != "test" else test_rule(n, self.level)
        kmax = self.k1[pr] if s == "S5" and rule != "curve" else n
        for seed in seeds:
            self.runner.submit(
                self.name(pr, s, seed, x, rule),
                "solve",
                self.run_seconds(n, s, rule),
                front=front,
                problem=pr,
                option=s,
                extra=x * self.base["step"],
                kmax=kmax,
                seed=seed,
                rule=r,
            )

    def done(self, names):
        """Check whether all listed runs have ended."""
        return all(i in self.runner.results or i in self.runner.failed for i in names)

    def got(self, names):
        """Return the solutions of the listed runs."""
        found = [self.runner.results.get(i) for i in names]
        return [r for r in found if r and r["feasible"]]

    def full_names(self, pr, s, x=0, rule="full", count=None):
        """Names of the runs of a problem and option."""
        return [self.name(pr, s, k, x, rule) for k in range(1, (count or self.seed_count(pr)) + 1)]

    def send_stage(self, stage):
        """Queue all runs of a stage that do not depend on other results."""
        for pr in self.problems[stage]:
            for s in ("S1", "S2", "S3", "S4"):
                if self.why_not(pr, s) is None:
                    self.send(pr, s, range(1, self.seed_count(pr) + 1))
            if "S5" in self.asked:
                self.runner.submit(
                    f"{pr}__energy",
                    "energy",
                    self.bound_seconds(self.size(pr)) / 4,
                    problem=pr,
                    option="S5",
                    extra=0.0,
                )
        if stage == "tests" and "S5" in self.asked:
            for x in self.curve_steps():
                self.send("day", "S5", range(1, self.seeds + 1), x, "curve")

    def curve_steps(self):
        """Battery sizes for the graph of the battery size, up to three steps above that of S5."""
        st, last = self.s5["day"], self.last_step()
        top = min(st["x"] + 3 if st["x"] is not None else max(st["tried"], 3), last)
        steps = set(range(top + 1))
        if top > 7:  # all sizes near the result, and a few below
            near = range(max(top - 4, 0), top + 1)
            steps = {0, *near, *(round(k * (top - 4) / 3) for k in (1, 2))}
        return [x for x in sorted(steps) if not self.blocked("day", x)]

    # Battery search of S5

    def last_step(self):
        """Number of battery steps up to the largest size."""
        step = self.base["step"]
        return int(self.base["max_extra"] / step + 1e-9) if step > 0 else 0

    def blocked(self, pr, x):
        """Limit that makes S5 impossible with x battery steps, or an empty text."""
        out = out_of_reach(self.prob(pr), self.values(pr, "S5", x))
        return next((k for k in ("load", "battery", "time") if len(out[k])), "")

    def note_size(self, pr, x, status, cost=None):
        """Note the result for one battery size."""
        kwh = self.base["battery"] + x * self.base["step"]
        self.search_log.append([pr, round(kwh, 6), self.k1.get(pr), status, cost])

    def end_search(self, pr, x, reason="", status="not reached"):
        """End the battery search of a problem with x steps, or with a reason."""
        self.s5[pr].update(final=True, x=x, reason=reason, status=status)

    def start_search(self, pr):
        """Start the battery search when S1 and S2 are solved. Returns False if it has to wait."""
        need = [f"{pr}__energy"]
        for s in ("S1", "S2"):
            if self.why_not(pr, s) is None:
                need += self.full_names(pr, s)
        if not self.done(need):
            return False
        st = self.s5[pr] = dict(final=False, x=None, phase="test", tried=0, reason="", status="")
        a = self.cheapest_s1(pr)
        if a is None:
            self.end_search(pr, None, "There is no conventional plan to compare with.")
            return True
        self.k1[pr] = k1 = self.fixed_k1.get(pr, a["check"]["vehicles"])
        s2 = self.got(self.full_names(pr, "S2"))
        if s2:
            st["use"] = min(s2, key=lambda z: z["check"]["total"])["check"]["use"]
        else:
            p = self.values(pr, "S5")
            st["use"] = sum(
                trip_values(self.prob(pr), p, t)[3] for v in a["vehicles"] for t in v["trips"]
            )
        st["x"] = -1
        self.next_size(pr)
        if not st["final"] and st["x"] == 0:
            fit = [z for z in s2 if z["check"]["vehicles"] <= k1]
            if fit:  # the standard battery is large enough
                self.note_size(pr, 0, "accepted", min(z["check"]["total"] for z in fit))
                if min(s2, key=lambda z: z["check"]["total"])["check"]["vehicles"] <= k1:
                    self.end_search(pr, 0)
                else:
                    st["phase"] = "full"
                    self.send(pr, "S5", range(1, self.seed_count(pr) + 1), 0, front=True)
                return True
        if not st["final"]:
            self.send(pr, "S5", range(1, 4), st["x"], "test", front=True)
        return True

    def next_size(self, pr):
        """Go to the next battery size that could be enough, or end the search with a reason."""
        st, k1, en = self.s5[pr], self.k1[pr], self.runner.results.get(f"{pr}__energy")
        prob, step, limit = self.prob(pr), self.base["step"], ""
        vehicles = "1 vehicle" if k1 == 1 else f"{k1} vehicles"
        x = st["x"] + 1
        while x <= self.last_step():
            limit = self.blocked(pr, x)
            if limit == "load":
                self.note_size(pr, x, "payload too small")
                heaviest = prob["q"].max()
                kwh = self.base["battery"] + (x - 1) * step
                self.end_search(
                    pr,
                    None,
                    f"With more than {kwh:g} kWh the battery is so heavy that the vehicle cannot "
                    f"carry the heaviest delivery of {heaviest:,.0f} kg. Smaller batteries are not "
                    f"enough for {vehicles}, the fleet size of S1.",
                )
                return
            p = self.values(pr, "S5", x)
            if limit:
                self.note_size(pr, x, "locations out of reach")
            elif en and k1 * (p["Bu"] - p["mu"] * en["emin"]) < en["energy"] - 1e-6:
                self.note_size(pr, x, "proven impossible")
            else:
                st["x"] = x
                st["tried"] = max(st["tried"], x)
                return
            x += 1
        largest = self.base["battery"] + self.last_step() * step
        if limit:
            text = f"Some locations are out of reach even with a battery of {largest:g} kWh."
        else:
            text = (
                f"The electric fleet needs more than {vehicles}, the fleet size of S1, with every "
                f"battery up to the largest size of {largest:g} kWh."
            )
        self.end_search(pr, None, text)

    def advance_search(self, pr):
        """Take the next steps of the battery search that the finished runs allow."""
        st = self.s5.get(pr)
        if st is None:
            if pr != "day" and not (self.s5.get("day") or {}).get("final"):
                return
            if not self.start_search(pr):
                return
            st = self.s5[pr]
        k1, seeds = self.k1.get(pr), range(1, self.seed_count(pr) + 1)
        while not st["final"]:
            x = st["x"]
            if st["phase"] == "test":
                names = self.full_names(pr, "S5", x, "test", 3)
                if not self.done(names):
                    return
                ok = self.got(names) + self.known_s5(pr, x)
                if ok:
                    self.note_size(pr, x, "accepted", min(z["check"]["total"] for z in ok))
                    st["phase"] = "full"
                    self.send(pr, "S5", seeds, x, front=True)
                    if x > 0 and self.was_tested(pr, x - 1):
                        self.send(pr, "S5", range(1, 4), x - 1, front=True)
                    continue
                self.note_size(pr, x, "not found")
                p = self.values(pr, "S5", x)
                if k1 * p["Bu"] > 1.3 * st["use"]:  # the battery is no longer the limit
                    self.end_search(
                        pr,
                        None,
                        f"A larger battery does not help. With {p['B']:g} kWh the batteries hold "
                        f"30% more energy than the routes need, and {k1} electric "
                        f"{'vehicle is' if k1 == 1 else 'vehicles are'} still not enough.",
                    )
                    return
                self.next_size(pr)
                if not st["final"]:
                    self.send(pr, "S5", range(1, 4), st["x"], "test", front=True)
            elif st["phase"] == "full":
                names, below = self.full_names(pr, "S5", x), []
                if x > 0 and self.was_tested(pr, x - 1):
                    below = self.full_names(pr, "S5", x - 1, count=3)
                if not self.done(names + below):
                    return
                if self.got(below):  # the longer runs found a solution with the smaller battery
                    st["x"], st["phase"] = x - 1, "below"
                    cost = min(z["check"]["total"] for z in self.got(below))
                    self.note_size(pr, x - 1, "accepted after longer runs", cost)
                    self.send(pr, "S5", seeds, x - 1, front=True)
                    continue
                self.end_search(pr, x)
            else:
                if not self.done(self.full_names(pr, "S5", x)):
                    return
                self.end_search(pr, x)

    def was_tested(self, pr, x):
        """Check whether a battery size was tested without success."""
        kwh = round(self.base["battery"] + x * self.base["step"], 6)
        return any(r[0] == pr and r[1] == kwh and r[3] == "not found" for r in self.search_log)

    def known_s5(self, pr, x):
        """Solutions of the day with x battery steps that are valid for this problem."""
        if pr == "day" or pr.startswith("map_"):
            return []
        day = [
            r
            for r in self.runner.results.values()
            if r.get("problem") == "day"
            and r.get("option") == "S5"
            and r.get("feasible")
            and abs(r["extra"] - x * self.base["step"]) < 1e-9
            and "__curve__" not in r["name"]
        ]
        return [z for z in (self.transfer(r, pr, "S5", x, self.k1[pr]) for r in day) if z]

    # Best solutions

    def transfer(self, src, pr, s, x=0, kmax=10**9):
        """Cost a solution of the same stops under the values of another problem or option.

        Returns None when the solution breaks a limit there.
        """
        key = (src["key"], pr, s, x)
        if key not in self.moved:
            prob, p = self.prob(pr), self.values(pr, s, x)
            c = dict(src, problem=pr, option=s, extra=x * self.base["step"], key=str(key))
            c["shared"], c["vehicles"], nights = src["name"], [], []
            by_day = p["ev"] and p["day"] and src["check"]["day_kwh"] > 1e-9
            for v in src["vehicles"]:
                dep = []
                if p["ev"]:
                    level = p["Bu"]
                    for r, stops in enumerate(v["trips"]):
                        if by_day and r:
                            level = max(level, v["depart"][r])
                        dep.append(min(level, p["Bu"]))
                        level = dep[-1] - trip_values(prob, p, stops)[3]
                    nights.append(
                        p["plug"] + charge_hours(p, p["Bu"]) - charge_hours(p, max(level, 0.0))
                    )
                c["vehicles"].append(dict(v, depart=dep, charger=0))
            if p["ev"]:
                places, c["chargers"] = share_chargers(nights, p["TN"])
                if by_day:
                    c["chargers"] = max(c["chargers"], src["chargers"])
                for v, k in zip(c["vehicles"], places):
                    v["charger"] = k
            try:
                c["check"] = plain_types(check_solution(prob, p, c))
            except CheckError:
                c = None
            self.moved[key] = c
        c = self.moved[key]
        return c if c and c["check"]["vehicles"] <= kmax else None

    def cheapest_s1(self, pr):
        """Best conventional solution, including valid solutions of the day."""
        c = self.got(self.full_names(pr, "S1"))
        if pr != "day" and not pr.startswith("map_") and self.why_not(pr, "S1") is None:
            day = self.got(self.full_names("day", "S1"))
            c += [z for z in (self.transfer(r, pr, "S1") for r in day) if z]
        return min(c, key=lambda z: z["check"]["total"]) if c else None

    def collect(self, problems):
        """Keep the best solution of each problem and option.

        A solution that is valid in another option or test is used there as well.
        """
        pool = [r for r in self.runner.results.values() if r.get("check")]
        family = {"day", *self.problems["tests"]}
        for pr in problems:
            b = dict.fromkeys(OPTIONS)
            st = self.s5.get(pr) or {}
            for s in OPTIONS:
                x = st.get("x") if s == "S5" else 0
                if self.why_not(pr, s) or x is None:
                    continue
                extra, kmax = x * self.base["step"], self.k1[pr] if s == "S5" else 10**9
                c = []
                for r in pool:
                    if r["problem"] != pr and not (pr in family and r["problem"] in family):
                        continue
                    if (r["option"] == "S1") != (s == "S1") or abs(r["extra"] - extra) > 1e-9:
                        continue
                    if r["problem"] == pr and r["option"] == s:
                        c += [r] if r["check"]["vehicles"] <= kmax else []
                    elif s not in ("S2", "S5") or r["check"]["day_kwh"] <= 1e-9:
                        z = self.transfer(r, pr, s, x, kmax)
                        c += [z] if z else []
                b[s] = min(c, key=lambda z: (z["check"]["total"], z["key"])) if c else None
                if b[s] and b["S2"] and s in ("S3", "S5"):  # prefer the plan of S2 if it is as good
                    z = self.transfer(b["S2"], pr, s, x, kmax) if x == 0 else None
                    if z and z["check"]["total"] <= b[s]["check"]["total"] * (1 + 1e-7):
                        b[s] = z
            self.best[pr] = b

    def fleet_changed(self, problems):
        """Restart the battery search, once, where the fleet size of S1 has changed."""
        again = False
        for pr in problems:
            a, st = self.best[pr]["S1"], self.s5.get(pr)
            if a and st and pr not in self.fixed_k1:
                if self.k1.get(pr) not in (None, a["check"]["vehicles"]):
                    self.fixed_k1[pr] = a["check"]["vehicles"]
                    self.search_log = [r for r in self.search_log if r[0] != pr]
                    self.s5[pr] = None
                    again = True
        return again

    def bound_problems(self, stage):
        """Problems with lower bounds, the day and one group of each combination."""
        if stage == "map":
            return [pr for pr in self.problems["map"] if pr.split("_")[2] == "1"]
        return ["day"]

    def send_bounds(self, stage):
        """Queue the lower bounds with the best known costs as upper limits."""
        for pr in self.bound_problems(stage):
            for s, r in self.best[pr].items():
                if r is None:
                    continue
                self.runner.forget(f"{pr}__{s}__bound")
                self.runner.submit(
                    f"{pr}__{s}__bound",
                    "bound",
                    self.bound_seconds(self.size(pr)),
                    problem=pr,
                    option=s,
                    extra=r["extra"],
                    upper=round(r["check"]["total"], 6),
                    vehicles=r["check"]["vehicles"],
                    kmax=self.k1[pr] if s == "S5" else self.size(pr),
                    routes=[t for v in r["vehicles"] for t in v["trips"]],
                )

    def bound(self, pr, s):
        """Lower bound of a problem and option, or None."""
        x = self.runner.results.get(f"{pr}__{s}__bound")
        if s == "S2":  # S3 costs at most as much as S2, so its bound holds too
            y = self.runner.results.get(f"{pr}__S3__bound")
            if x and y:
                return max(x["bound"], y["bound"])
        return x["bound"] if x else None

    def option_runs(self, pr, s):
        """All complete runs of an option, with S2 for S5 if the standard battery is enough."""
        x = (self.s5.get(pr) or {}).get("x") if s == "S5" else 0
        if x is None or self.why_not(pr, s):
            return []
        names = self.full_names(pr, s, x)
        if s == "S5" and x == 0 and not any(i in self.runner.known for i in names):
            names = self.full_names(pr, "S2")
        return [self.runner.results[i] for i in names if i in self.runner.results]

    # Expected time

    def run_seconds(self, n, s, rule="full"):
        """Expected time of one run in seconds."""
        patience = stop_rule(n, self.level)["patience"]
        length = np.interp(n, LENGTH_SIZES, LENGTH_SHORT if self.level == 1 else LENGTH_LONG)
        return 0.02 + patience * (1.0 if rule == "test" else length) / self.speed_at(n, s)

    def speed_at(self, n, s):
        """Iterations per second for n stops, from the measured sizes."""
        known = self.speed.get("S2" if s == "S5" else s) or self.speed.get("S1") or {}
        if not known:
            return 35.0 * (171.0 / n) ** 1.5 * SPEED_LATER[s]
        m = sorted(known)
        if len(m) == 1 or not m[0] <= n <= m[-1]:
            near = min(m, key=lambda k: abs(math.log(k / n)))
            v = known[near] * (near / n) ** 1.5
        else:
            v = math.exp(np.interp(math.log(n), np.log(m), [math.log(known[k]) for k in m]))
        return v * SPEED_LATER[s]

    def bound_seconds(self, n):
        """Expected time of one lower bound in seconds."""
        slower = 35.0 * (171.0 / n) ** 1.5 / (self.speed_at(n, "S1") / SPEED_LATER["S1"])
        return 0.3 + 12.0 * (n / 171.0) ** 2.3 * slower

    def search_seconds(self, pr):
        """Expected working time and duration of a battery search that has not started."""
        if "S5" not in self.asked or not self.needs_larger_battery(pr):
            return 0.0, 0.0
        n, w, k = self.size(pr), self.workers, self.seed_count(pr)
        short, full = self.run_seconds(n, "S5", "test"), self.run_seconds(n, "S5")
        below = 9 * stop_rule(n, self.level)["patience"] / self.speed_at(n, "S5")
        work = 6 * short + k * full + 0.7 * below
        last = 2 * short * math.ceil(3 / w) + max((k * full + 0.7 * below) / w, full, below / 4)
        return work, last

    def needs_larger_battery(self, pr):
        """Estimate from a simple route plan whether S5 has to test larger batteries."""
        if pr not in self.larger:
            prob, p, q = self.prob(pr), self.values(pr, "S5"), self.values(pr, "S1")
            km, hours, trips = nearest_stop_plan(prob, q["Q"])
            vehicles = math.ceil((0.9 * hours + trips * q["load"]) / q["Tw"])
            use = 0.85 * km * (p["u0"] + p["u1"] * p["Q"] / 2) + p["aux"] * hours
            self.larger[pr] = use > vehicles * p["Bu"] or bool(self.blocked(pr, 0))
        return self.larger[pr]

    def expected_seconds(self):
        """Expected time of each stage of the level in seconds."""
        out = {}
        for stage in STAGES[self.level]:
            work, chain = 0.0, 0.0
            for pr in self.problems[stage]:
                n, k, first = self.size(pr), self.seed_count(pr), 0.0
                for s in ("S1", "S2", "S3", "S4"):
                    if self.why_not(pr, s) is not None:
                        continue
                    if s == "S1" and self.same_as_day(pr):
                        continue
                    x = k * self.run_seconds(n, s)
                    work += x
                    first += x if s in ("S1", "S2") else 0.0
                x, last = self.search_seconds(pr)
                work += x + self.bound_seconds(n) / 4
                chain = max(chain, first / self.workers + last)
            if stage == "tests" and "S5" in self.asked:
                work += 6 * self.seeds * self.run_seconds(self.n, "S5")
            bounds = [self.bound_seconds(self.size(pr)) for pr in self.bound_problems(stage)]
            bounds = [x * len(self.asked) for x in bounds] if stage != "tests" else []
            if self.problems[stage]:
                out[stage] = max(work / self.workers, chain) + sum(bounds) / self.workers + 1.0
            else:
                out[stage] = 0.0
        return {k: round(float(v), 1) for k, v in out.items()}

    def same_as_day(self, pr):
        """Check whether a test leaves the conventional fleet unchanged."""
        case = self.prob(pr)["case"]
        return pr != "day" and not pr.startswith("map_") and set(case) == {"energy"}

    # Stages

    def prepare(self, show):
        """Compile the solver, or load it, and measure the speed with the data of the user."""
        text = "Preparing the solver. The first start takes 1 to 4 minutes"
        started, last = time.time(), [0.0]

        def tick(share, text):
            """Show the progress about once a second."""
            if time.time() - last[0] >= 1.0:
                last[0] = time.time()
                show(share, None, text)

        self.keep_awake()
        try:
            self.runner.submit("compile", "compile", 60)
            self.runner.run(
                tick=lambda: tick(min((time.time() - started) / 240.0, 1.0) * 0.8, text)
            )
            if "compile" in self.runner.failed:
                raise ToolError(
                    "The solver could not be prepared. Details are in the log. "
                    "Check that the disk is not full, then start again."
                )
            wanted = {("day", s) for s in ("S1", "S2", "S3", "S4")}
            for pr in self.problems["map"]:
                _, _, g, k = pr.split("_")
                if g == "1" and int(k) in (0, len(self.levels) - 1):
                    wanted |= {(pr, s) for s in ("S1", "S2", "S3", "S4")}
            wanted = sorted(w for w in wanted if self.why_not(*w) is None)
            for pr, s in wanted:
                self.runner.submit(f"{pr}__{s}__speed", "speed", 5, problem=pr, option=s, extra=0.0)
            text = "Measuring the speed of this computer"
            self.runner.run(tick=lambda: tick(0.9, text))
        except KeyboardInterrupt:
            self.runner.stop()
            raise
        rates = {}
        for pr, s in wanted:
            r = self.runner.results.get(f"{pr}__{s}__speed")
            if r:
                rate = r["iterations"] / max(r["seconds"], 1e-4)
                rates.setdefault(s, {}).setdefault(self.size(pr), []).append(rate)
        self.speed = {
            s: {n: statistics.harmonic_mean(v) for n, v in x.items()} for s, x in rates.items()
        }
        show(1.0, 0, "The solver is ready")

    def keep_awake(self):
        """Keep the computer awake until the study is closed."""
        if self.awake is None:
            self.awake = stay_awake(True) or True

    def run(self, stage, show):
        """Solve a stage, which is day, tests or map."""
        if stage != "day" and "day" not in self.stages:
            self.run("day", show)
        e, problems, started = self.runner, self.problems[stage], time.time()
        family = ["day"] + problems if stage == "tests" else problems
        progress = dict(shown=0.0, last=0.0, expected=self.expected_seconds()[stage], step="")
        self.keep_awake()
        searching = "S5" in self.asked
        known = len(e.results) + len(e.failed)

        def advance():
            """Continue the battery searches."""
            if searching:
                for pr in family:
                    self.advance_search(pr)

        def tick(force=False):
            """Show the progress about once a second."""
            now = time.time()
            if not force and now - progress["last"] < 1.0:
                return
            progress["last"] = now
            left = e.seconds_open() / self.workers
            for pr in problems if searching else []:
                st = self.s5.get(pr)
                if st is None:
                    left += self.search_seconds(pr)[0] / self.workers
                elif not st["final"] and st["phase"] == "test":
                    left += 0.7 * self.search_seconds(pr)[0] / self.workers
            if progress["step"] != "bounds" and stage != "tests":
                count = len(self.bound_problems(stage)) * len(self.asked)
                left += count * self.bound_seconds(self.size(problems[0])) / self.workers
            used = now - started
            share = min(used / max(used + left, 1e-9), 0.999)
            progress["shown"] = max(progress["shown"], share)
            ready = len(e.results) + len(e.failed) - known
            total = ready + len(e.queue) + len(e.running)
            words = "Lower bounds, " if progress["step"] == "bounds" else ""
            show(float(progress["shown"]), float(left), f"{words}{ready} of about {total} runs")

        try:
            if problems:
                self.send_stage(stage)
                e.run(advance, tick)
                self.collect(family)
                if self.fleet_changed(family):
                    e.run(advance, tick)
                    self.collect(family)
                progress["step"] = "bounds"
                self.send_bounds(stage)
                e.run(tick=tick)
        except KeyboardInterrupt:
            e.stop()
            raise
        if stage not in self.stages:
            self.stages.append(stage)
        show(1.0, 0, "Finished")

    def close(self):
        """Stop the worker processes and release the folder."""
        self.runner.stop()
        if self.awake is not None:
            if hasattr(self.awake, "terminate"):
                self.awake.terminate()
            stay_awake(False)
            self.awake = None
        self.lock.close()

    # Results

    def results(self):
        """Results of the stages finished so far, as plain Python types for the report."""
        return plain_types(study_results(self))


def option_result(st, s):
    """Result of an option for the day."""
    closed, r, search = st.why_not("day", s), st.best.get("day", {}).get(s), st.s5.get("day") or {}
    if closed:
        return dict(status=closed[0], reason=closed[1])
    if r is None:
        if s == "S5":
            return dict(status="not reached", reason=search.get("reason") or "No plan was found.")
        return dict(status="no plan found", reason="No plan was found in any run.")
    c, x = r["check"], round(r["extra"] / st.base["step"]) if s == "S5" else 0
    p, dc, inputs = st.values("day", s, x), s == "S4", st.inputs
    runs = st.option_runs("day", s)
    solved = [z["check"]["total"] for z in runs if z["feasible"]]
    bound = st.bound("day", s)
    if s == "S1":
        kw = battery = usable = 0.0
        investment = c["vehicles"] * inputs["ice"]["price"]
    else:
        kw, battery, usable = p["kw"], p["B"], p["Bu"]
        investment = (
            c["vehicles"] * (inputs["ev"]["price"] + r["extra"] * inputs["battery"]["price_kwh"])
            + c["chargers"] * inputs["dc" if dc else "ac"]["price"]
        )
    k = c["components"]
    return dict(
        status="solved",
        reason="The standard battery is large enough." if s == "S5" and x == 0 else "",
        total=c["total"],
        operating=c["operating"],
        carbon=c["carbon"],
        parts=dict(
            vehicles=k["vehicle"],
            drivers=k["labour"],
            energy=k["energy"],
            maintenance=k["maintenance"],
            battery=k["battery"],
            chargers=k["charger"],
        ),
        vehicles=c["vehicles"],
        chargers=c["chargers"],
        charger_kw=kw,
        battery_kwh=battery,
        investment=investment,
        trips=c["trips"],
        distance=c["distance"],
        driving_h=c["driving"],
        service_h=c["drive_service"] - c["driving"],
        depot_h=c["depot"],
        paid_h=c["paid"],
        longest_h=c["longest"],
        use=c["use"],
        charged_day_kwh=c["day_kwh"],
        charged_night_kwh=c["night_kwh"],
        drawn_kwh=c["source"] if s != "S1" else 0.0,
        co2=c["co2"],
        bound=bound,
        gap=100 * (c["total"] - bound) / c["total"] if bound else None,
        mean_total=statistics.fmean(solved) if solved else c["total"],
        runs_solved=len(solved),
        runs=len(runs),
        plan=day_plan_list(st, r, p),
        usable_kwh=usable,
    )


def day_plan_list(st, r, p):
    """Trips and charging of every vehicle, with clock hours and the location numbers."""
    c, places, open_h = r["check"], st.day["places"], st.inputs["open_h"]
    plan = []
    for k, v in enumerate(r["vehicles"], 1):
        trips = [
            dict(
                trip=t["trip"],
                load_from=open_h + t["start"] - p["load"],
                leave=open_h + t["start"],
                back=open_h + t["end"],
                stops=[places[i] for i in t["stops"]],
                kg=t["load"],
                km=t["distance"],
                use=t["use"],
                battery_leave=t["b_depart"],
                battery_back=t["b_return"],
            )
            for t in c["trips_list"]
            if t["vehicle"] == k
        ]
        charging = [
            {
                "from": open_h + a,
                "to": open_h + b,
                "kwh": kwh,
                "before": before,
                "after": after,
            }
            for i, a, b, kwh, before, after in c["events"]
            if i == k - 1
        ]
        night_kwh = p["Bu"] - trips[-1]["battery_back"] if p["ev"] else 0.0
        plan.append(
            dict(
                vehicle=k,
                start_h=open_h + v["start"],
                trips=trips,
                charging=charging,
                night_kwh=night_kwh,
                night_h=c["nights"][k - 1] if p["ev"] else 0.0,
            )
        )
    return plan


def short_result(st, pr, s):
    """Result of an option for a test."""
    closed, r = st.why_not(pr, s), st.best.get(pr, {}).get(s)
    out = dict(status="solved", reason="", total=None, operating=None, vehicles=None)
    out["battery_kwh"] = None
    if closed:
        out.update(status=closed[0], reason=closed[1])
    elif r is None and s == "S5":
        reason = (st.s5.get(pr) or {}).get("reason") or "No plan was found."
        out.update(status="not reached", reason=reason)
    elif r is None:
        out.update(status="no plan found", reason="No plan was found in any run.")
    else:
        c = r["check"]
        out.update(total=c["total"], operating=c["operating"], vehicles=c["vehicles"])
        out["battery_kwh"] = st.base["battery"] + r["extra"] if s != "S1" else 0.0
    return out


def map_cells(st):
    """Cost differences against S1 in every combination of order volume and distance."""
    cells = []
    for k, distance in enumerate(st.levels):
        for size in st.sizes:
            groups = [st.best[f"map_{size}_{g}_{k}"] for g in range(1, st.groups + 1)]
            groups = [b for b in groups if b["S1"]]
            wins = collections.Counter()
            for b in groups:
                cost = {s: b[s]["check"]["total"] for s in OPTIONS if b[s]}
                low = min(cost.values()) * (1 + 1e-6)
                order = [s for s in ("S1", "S2", "S3", "S5", "S4") if s in cost]
                wins[next(s for s in order if cost[s] <= low)] += 1
            for s in OPTIONS[1:]:
                found = [b for b in groups if b[s]]
                change = [
                    100 * (b[s]["check"]["total"] / b["S1"]["check"]["total"] - 1) for b in found
                ]
                enough = len(found) >= max(st.groups / 2, 1)
                batteries = [st.base["battery"] + b[s]["extra"] for b in found]
                cells.append(
                    dict(
                        size=size,
                        distance=distance,
                        option=s,
                        median=statistics.median(change) if enough else None,
                        lowest=min(change) if enough else None,
                        highest=max(change) if enough else None,
                        groups_solved=len(found),
                        groups_cheapest=wins[s],
                        vehicles=statistics.median_low([b[s]["check"]["vehicles"] for b in found])
                        if enough
                        else None,
                        battery_kwh=statistics.median_low(batteries) if enough else None,
                    )
                )
    return cells


def battery_curve(st):
    """Vehicles and cost of the day for every battery size of the graph."""
    points, last = [], st.last_step()
    if "tests" not in st.stages or "S5" not in st.asked:
        return points
    for x in range(last + 1):
        names = st.full_names("day", "S5", x, "curve", st.seeds)
        if not any(name in st.runner.known for name in names):
            continue
        found = [
            z
            for r in st.runner.results.values()
            if r.get("check")
            and r["problem"] == "day"
            and r["option"] in ("S2", "S5")
            and abs(r["extra"] - x * st.base["step"]) < 1e-9
            for z in [st.transfer(r, "day", "S5", x)]
            if z
        ]
        if found:
            c = min((z["check"] for z in found), key=lambda c: c["total"])
            kwh = st.base["battery"] + x * st.base["step"]
            points.append(dict(battery_kwh=kwh, vehicles=c["vehicles"], total=c["total"]))
    return points


def equal_plans(best):
    """Options that have the same plan and cost as an earlier option."""
    same = {}
    for s in ("S3", "S5"):
        for a in ("S2", "S3"):
            if a == s or not best.get(a) or not best.get(s) or a in same:
                continue
            u, v = best[a]["check"], best[s]["check"]
            plan = [[x["trips"] for x in best[k]["vehicles"]] for k in (a, s)]
            if plan[0] == plan[1] and abs(u["total"] - v["total"]) <= 1e-6 * u["total"]:
                same[s] = a
                break
    return same


def quality_checks(st):
    """Quality checks of the calculation, with an explanation."""
    e, checks = st.runner, []

    def add(check, good, detail, bad="warning"):
        """Add the result of one check."""
        checks.append(dict(check=check, result="passed" if good else bad, detail=detail))

    runs = [r for r in e.results.values() if r.get("check")]
    wrong = [t for t in e.failed.values() if "failed the check" in t]
    more = f", {len(wrong)} wrong runs were discarded" if wrong else ""
    add("Every plan recalculated with separate code", not wrong, f"{len(runs)} plans{more}")
    best = [(pr, s, r) for pr, b in st.best.items() for s, r in b.items() if r]
    parts = [
        abs(sum(r["check"]["components"].values()) + r["check"]["carbon"] - r["check"]["total"])
        / r["check"]["total"]
        for _, _, r in best
        if r["check"]["total"] > 0
    ]
    add(
        "Cost parts add up to the total cost",
        max(parts, default=0) < 1e-6,
        f"{len(best)} best plans",
        "failed",
    )
    lost = [name for name, t in e.failed.items() if "failed the check" not in t]
    helpers = [name for name in lost if name.endswith(("__bound", "__energy"))]
    late = [name for name in helpers if e.failed[name] == "not finished in time"]
    lost = [name for name in lost if name not in helpers]
    add(
        "All runs finished",
        not lost,
        f"{len(runs)} runs with a plan" + (f", {len(lost)} runs stopped" if lost else ""),
    )
    pairs = [
        (st.bound(pr, s), r["check"]["total"])
        for pr, s, r in best
        if e.results.get(f"{pr}__{s}__bound")
    ]
    add(
        "No lower bound above the lowest cost found",
        all(0 < b <= t * (1 + 1e-6) for b, t in pairs),
        plural(len(pairs), "lower bound"),
        "failed",
    )
    if late:
        add("All lower bounds finished", False, f"{len(late)} were not finished in time")
    if len(helpers) > len(late):
        text = f"{len(helpers) - len(late)} stopped with an error, see log.txt"
        add("Lower bounds calculated without an error", False, text, "failed")
    pairs = [(b["S1"], b["S5"]) for b in st.best.values() if b["S1"] and b["S5"]]
    if pairs:
        add(
            "The larger battery needs no more vehicles than the conventional fleet",
            all(b["check"]["vehicles"] <= a["check"]["vehicles"] for a, b in pairs),
            plural(len(pairs), "battery size") + " found",
            "failed",
        )
    pairs = [(b["S2"], b["S3"]) for b in st.best.values() if b["S2"] and b["S3"]]
    if pairs:
        add(
            "Daytime charging never costs more than overnight charging",
            all(b["check"]["total"] <= a["check"]["total"] * (1 + 1e-6) for a, b in pairs),
            plural(len(pairs), "comparison"),
            "failed",
        )
    spread = []
    for s, r in st.best.get("day", {}).items():
        totals = [z["check"]["total"] for z in st.option_runs("day", s) if z["feasible"]]
        if r and totals:
            spread.append((100 * (statistics.fmean(totals) / r["check"]["total"] - 1), s))
    if spread:
        worst, s = max(spread)
        add(
            "Independent runs agree for the day",
            worst <= 2,
            f"The average run is at most {worst:.1f}% above the best plan ({s})",
        )
    closed = [(pr, s) for pr in st.best for s in st.asked if st.why_not(pr, s)]
    closed = [k for k in closed if st.why_not(*k)[0] == "not possible"]
    add(
        "Every option can reach all locations",
        not closed,
        f"{len(closed)} of {len(st.best) * len(st.asked)} combinations are not possible"
        if closed
        else "in every problem",
    )
    if st.map_note:
        add("Map of order volume and distance", False, st.map_note + ". The map is left out")
    elif "map" in st.stages and st.n in st.sizes and st.groups > 1:
        add(
            "Different groups for the map",
            False,
            f"An order volume of {st.n} uses all stops, so its {st.groups} groups are equal",
        )
    return checks


def data_tables(st):
    """Complete lists of runs, trips, charging, bounds and battery sizes for the data folder."""
    costs = "vehicle_cost driver_cost energy_cost maintenance_cost battery_cost charger_cost"
    runs = [
        "run problem option battery_kwh seed solved total_cost operating_cost carbon_cost".split()
        + costs.split()
        + "co2_kg fuel_l_or_energy_kwh charged_by_day_kwh charged_overnight_kwh vehicles".split()
        + "chargers trips distance_km driving_h depot_h paid_h longest_day_h".split()
        + ["iterations", "seconds"]
    ]
    trips = [
        "run vehicle trip leave_h back_h load_kg distance_km driving_and_service_h".split()
        + ["fuel_l_or_energy_kwh", "battery_leave_kwh", "battery_back_kwh", "stops"]
    ]
    charging = [
        "run vehicle period from_h to_h energy_kwh battery_before_kwh battery_after_kwh".split()
        + ["charger", "hours"]
    ]
    bounds = ["problem option lower_bound capacity_cuts arcs vehicles value".split()]
    kinds = ("vehicle", "labour", "energy", "maintenance", "battery", "charger")
    open_h = st.inputs["open_h"]
    for name, r in sorted(st.runner.results.items()):
        if name.endswith("__bound"):
            for k, v in r["per_k"].items():
                where = [r["problem"], r["option"], r["bound"], r["cuts"], r["arcs"]]
                bounds.append(where + [int(k), "too few" if v is None else v])
        if "feasible" not in r or name.endswith("__speed"):
            continue
        battery = st.base["battery"] + r["extra"] if r["option"] != "S1" else 0.0
        head = [name, r["problem"], r["option"], round(battery, 6), r["seed"]]
        if not r["feasible"]:
            runs.append(head + ["no"] + [None] * 21 + [r["iterations"], r["seconds"]])
            continue
        c, places = r["check"], st.prob(r["problem"])["places"]
        runs.append(
            head
            + ["yes", c["total"], c["operating"], c["carbon"]]
            + [c["components"][k] for k in kinds]
            + [c[k] for k in ("co2", "use", "day_kwh", "night_kwh", "vehicles", "chargers")]
            + [c[k] for k in ("trips", "distance", "driving", "depot", "paid", "longest")]
            + [r["iterations"], r["seconds"]]
        )
        for t in c["trips_list"]:
            trips.append(
                [name, t["vehicle"], t["trip"], open_h + t["start"], open_h + t["end"]]
                + [t[k] for k in ("load", "distance", "hours", "use", "b_depart", "b_return")]
                + [" ".join(places[i] for i in t["stops"])]
            )
        for k, a, b, kwh, before, after in c["events"]:
            when = [open_h + a, open_h + b]
            charging.append([name, k + 1, "day", *when, kwh, before, after, None, b - a])
        for k, h in enumerate(c["nights"]):
            charger = r["vehicles"][k]["charger"] + 1
            charging.append([name, k + 1, "night"] + [None] * 5 + [charger, h])
    search = [["problem", "battery_kwh", "vehicles_allowed", "result", "lowest_cost"]]
    tables = dict(
        runs=runs,
        trips=trips,
        charging=charging,
        bounds=bounds,
        battery_search=search + sorted(st.search_log, key=lambda r: (r[0], r[1])),
    )
    if st.google:  # single distances could be calculated from the trips of all runs
        del tables["trips"], tables["charging"]
    return tables


def study_results(st):
    """Results of the finished stages in the format that the report reads."""
    best = st.best.get("day", {})
    done = [stage for stage in STAGES[st.level] if stage in st.stages]
    s1 = best.get("S1")
    tests = []
    if "tests" in done:
        for t in st.tests:
            options = {s: short_result(st, t["key"], s) for s in OPTIONS}
            tests.append({k: t[k] for k in ("key", "group", "label", "x")} | {"options": options})
    grid = None
    if "map" in done and st.sizes:
        grid = dict(sizes=st.sizes, distances=st.levels, groups=st.groups, cells=map_cells(st))
    a, b = ("300", "10") if st.level == 1 else ("500", "20")
    return dict(
        level=st.level,
        stages=done,
        order_count=st.day["order_count"],
        stop_count=st.n,
        weight=float(st.day["q"].sum()),
        split_stops=st.day["split_stops"],
        speed_kmh=average_speed(st.inputs),
        day={s: option_result(st, s) for s in OPTIONS},
        tests=tests,
        map=grid,
        battery_curve=battery_curve(st),
        break_even={
            s: s1["check"]["co2"] / best[s]["check"]["source"]
            for s in OPTIONS[1:]
            if s1 and best.get(s) and best[s]["check"]["source"] > 0
        },
        same_plan=equal_plans(best),
        checks=quality_checks(st),
        settings=dict(
            runs_day=st.seeds_day,
            runs_tests=st.seeds,
            patience=f"{a} + {b} x stops",
            workers=st.workers,
            seconds=round(sum(r.get("seconds") or 0 for r in st.runner.results.values()), 1),
        ),
        tables=data_tables(st),
    )


def nearest_stop_plan(prob, payload):
    """Distance, hours and trips if every trip goes on to the nearest stop until it is full."""
    D, T, q, s = prob["D"], prob["T"], prob["q"], prob["s"]
    free = np.ones(len(q), bool)
    free[0] = False
    here, load, km, hours, trips = 0, 0.0, 0.0, 0.0, 1
    while free.any():
        i = int(np.where(free, D[here], np.inf).argmin())
        if here and load + q[i] > payload:
            km, hours, trips = km + D[here, 0], hours + T[here, 0], trips + 1
            here, load = 0, 0.0
            continue
        km, hours = km + D[here, i], hours + T[here, i] + s[i]
        here, load, free[i] = i, load + q[i], False
    return km + D[here, 0], hours + T[here, 0], trips


def share_chargers(hours, night):
    """Give every vehicle a charger for the night, the longest charging times first."""
    free, places = [], [0] * len(hours)
    for i in sorted(range(len(hours)), key=lambda i: -hours[i]):
        b = next((k for k, x in enumerate(free) if hours[i] <= x + 1e-7), None)
        if b is None:
            b = len(free)
            free.append(night)
        free[b] -= hours[i]
        places[i] = b
    return places, len(free)

# Facts, rounding, main results and tables of the report

ABOUT_SAME = 1.0  # a smaller difference in total cost (%) counts as about the same
MINUS = "\u2212"
FLEET_NAMES = {
    "S1": "Conventional fleet",
    "S2": "Electric fleet charged overnight",
    "S3": "Electric fleet with daytime charging",
    "S4": "Electric fleet with fast charging",
    "S5": "Electric fleet with a larger battery",
}
SHORT_NAMES = {s: name[3:] for s, name in OPTION_NAMES.items()}
MEANINGS = {
    "S1": "Vehicles with an internal combustion engine.",
    "S2": "Standard battery, charged overnight at the depot with AC chargers.",
    "S3": "Standard battery, charged overnight and between trips with AC chargers.",
    "S4": "Standard battery, charged overnight and between trips with DC fast chargers.",
    "S5": "Larger battery in every vehicle, charged overnight, so that the fleet requires no more "
    "vehicles than the conventional fleet.",
}
STATUS_WORDS = {
    "not possible": "infeasible",
    "no plan found": "no feasible plan found",
    "no charger entered": "not evaluated, no DC charger specified",
    "not reached": "no tested battery size is sufficient",
    "not asked": "not evaluated",
}
SIMPLEST_FIRST = ["S1", "S2", "S3", "S5", "S4"]  # the simpler option wins a tie
COST_PARTS = [  # key, label in charts, name in sentences, colour, pattern
    ("drivers", "Driver wages", "driver wages", "#ededed", None),
    ("energy", "Energy", "energy", "#c98619", None),
    ("maintenance", "Maintenance", "maintenance", "#f2d184", None),
    ("vehicles", "Vehicles", "vehicles", "#2f3f66", None),
    ("battery", "Battery", "the battery", "#8db9de", None),
    ("chargers", "Chargers and demand charge", "chargers", "#9f3a4d", None),
    ("carbon", "Carbon cost", "the carbon cost", "#ffffff", "////"),
]
NO_DECIMALS = set(
    "BIF CLP DJF GNF IDR ISK JPY KMF KRW LAK LBP PYG RWF UGX UZS VND VUV XAF XOF XPF".split()
)
STAGE_NAMES = {"day": "the day", "tests": "the tests", "map": "the map"}
SOURCES = {
    "own": "Distances and travel times provided by the user",
    "openrouteservice": "Distances and travel times \u00a9 openrouteservice.org by HeiGIT, "
    "map data \u00a9 OpenStreetMap contributors",
    "Google Maps": "Distances and travel times from Google Maps",
}
MAIN_TITLES = {
    1: "Comparison of total cost",
    2: "Cost structure",
    3: "Fleet and charging requirements",
    4: "Daily fleet operation",
    5: "Greenhouse gas emissions",
    6: "Sensitivity analysis",
    7: "Methodology and assumptions",
    8: "Appendix. Detailed results",
}
HOW_TO_READ = {
    "options": "The bars show the total cost per day of each option. The values in brackets are "
    "the differences from the conventional fleet.",
    "daily_cost": "Each bar represents the total cost of one working day, divided into its "
    "components.",
    "difference": "Components to the left of zero are savings and components to the right are "
    "additional costs relative to the conventional fleet. The diamond marks the net difference.",
    "one_day": "Each row represents one vehicle. The height of the blue area indicates the battery "
    "level, and grey areas indicate loading.",
    "one_day_charging": "Each row represents one vehicle. The height of the blue area indicates the "
    "battery level. Grey areas indicate loading, and dark red areas indicate charging.",
    "one_day_conventional": "Each row represents one vehicle. Orange areas indicate delivery trips, and "
    "grey areas indicate loading.",
    "break_even": "The horizontal line shows the emissions of the conventional fleet. At its "
    "intersection with the rising line, both fleets cause equal emissions.",
    "tests": "Each row changes one input. Negative values indicate a lower total cost of the "
    "electric option.",
    "map": "Blue indicates a lower total cost of the electric option, and orange a lower total cost "
    "of the conventional fleet.",
    "map_none": "Blue indicates a lower total cost of the electric option, and orange a lower total "
    "cost of the conventional fleet. In grey cells, fewer than half of the groups "
    "have a feasible plan.",
    "battery_size": "The upper panel shows the number of vehicles required with each battery size. "
    "The lower panel shows the corresponding total cost per day.",
}
CHECK_FAILED = (
    "A quality check of the calculation failed. The results should not be used until the cause "
    "is known. All checks are listed in the appendix."
)

# One number or text of the report. The text is the value rounded to the given digits.
Fact = collections.namedtuple("Fact", "value digits text signed", defaults=[False])


def number_text(value, digits=0):
    """A number with thousands separators, rounded once."""
    text = f"{value:,.{digits}f}"
    if float(text.replace(",", "")) == 0:
        text = text.lstrip("-")
    return text.replace("-", MINUS)


def signed_text(value, digits=1):
    """A difference with its sign."""
    text = number_text(value, digits)
    return "+" + text if value > 0 and float(text.replace(",", "")) != 0 else text


def short_digits(value, most=4):
    """Fewest decimals that show an entered value completely, four at most."""
    for digits in range(most):
        if abs(round(value, digits) - value) <= 1e-9 * max(1.0, abs(value)):
            return digits
    return most


def hours_text(hours):
    """A length of time in hours and minutes."""
    minutes = int(round(hours * 60))
    if minutes < 60:
        return f"{minutes}\u00a0min"
    return f"{minutes // 60}\u00a0h\u00a0{minutes % 60:02d}\u00a0min"


def count_text(number, one, many=None):
    """A count with its noun, such as 1 vehicle or no chargers."""
    many = many or one + "s"
    return f"no {many}" if number == 0 else f"{number:,}\u00a0{one if number == 1 else many}"


def join_words(words):
    """A list of words as in a sentence."""
    words = list(words)
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def clean_text(text, longest=None):
    """Text from the user or another part on one line, shortened if it is too long."""
    text = "".join(c if c.isprintable() or c in "\u00a0\u200c\u200d" else " " for c in str(text))
    text = re.sub(" +", " ", text).strip()
    if longest and len(text) > longest:
        text = text[: longest - 3]
        if " " in text[longest // 2 :]:
            text = text[: text.rindex(" ")]
        text = text.rstrip(" ,.") + "..."
    return text


def ascii_text(text):
    """Text for the log and the terminal."""
    text = text.replace(MINUS, "-").replace("\u00a0", " ").replace("\u00a9", "(c)")
    return text.encode("ascii", "replace").decode("ascii")


class Facts(dict):
    """All numbers and texts of the report. Every number is rounded here and nowhere else."""

    def number(self, key, value, digits=0):
        """Store a number."""
        self[key] = Fact(value, digits, number_text(value, digits))

    def signed(self, key, value, digits=1):
        """Store a difference that is shown with its sign."""
        self[key] = Fact(value, digits, signed_text(value, digits), True)

    def entered(self, key, value):
        """Store a number as the user entered it."""
        self.number(key, value, short_digits(value))

    def words(self, key, text, longest=None):
        """Store a text."""
        self[key] = Fact(None, None, clean_text(text, longest))

    def fill(self, template):
        """Fill the gaps of a sentence. A tilde in the sentence is a space without a line break.

        A full stop after a gap is left out if the text of the gap already ends with one.
        """

        def found(match):
            """Text of one gap."""
            if match[1] not in self:
                raise ToolError(f"The report needs the value {match[1]}, but it is missing.")
            text = self[match[1]].text
            return text if text.endswith(".") else text + match[2]

        return re.sub(r"\{([^{}]*)\}(\.?)", found, template.replace("~", "\u00a0"))


def about_same(change):
    """True if a difference in per cent counts as about the same, rounded as it is shown."""
    return abs(round(change, 1)) <= ABOUT_SAME


def status_of(day, s):
    """Status of an option on the day."""
    return day.get(s, {}).get("status", "not asked")


def compare_fleets(inputs, results):
    """Determine the fleet with the lower cost and what is proven, from the exact costs and bounds."""
    day, price = results["day"], inputs.get("carbon_tonne") or 0
    solved = [s for s in OPTIONS if status_of(day, s) == "solved"]
    first = {}
    for s in solved:
        first[s] = s
        while results.get("same_plan", {}).get(first[s]) in solved and len(first) <= 9:
            first[s] = results["same_plan"][first[s]]
    shown = [s for s in OPTIONS if status_of(day, s) != "not asked" and first.get(s, s) == s]
    electric = [s for s in solved if s != "S1"]
    view = {
        "solved": solved,
        "shown": shown,
        "own": [s for s in shown if s in solved],
        "same": {s: [t for t in solved if t != s and first[t] == s] for s in shown},
        "first": first,
        "electric": electric,
        "best": None,
        "verdict": "none",
        "cheapest": "S1",
        "unproven": [],
        "maybe": [],
        # options that no bound covers, because they have no plan although one may exist
        "open": [s for s in OPTIONS[1:] if status_of(day, s) not in ("solved", "not possible")],
        "failed": any(c["result"] == "failed" for c in results.get("checks") or []),
        "carbon": price > 0,
        "carbon_decides": False,
        "carbon_matters": False,  # operating and total cost favour different fleets
    }
    if not electric:
        return view
    own = [s for s in SIMPLEST_FIRST if s in electric and first[s] == s]
    best = own[0]
    for s in own[1:]:
        if day[s]["total"] < day[best]["total"] * (1 - 1e-7):
            best = s
    view["best"] = best
    one, two = day["S1"], day[best]
    change = percent_change(two["total"], one["total"])
    view["paid_change"] = percent_change(two["operating"], one["operating"])
    view["cheapest"] = "S1" if one["total"] <= two["total"] else best
    if about_same(change):
        view["verdict"] = "same"
        view["carbon_matters"] = view["carbon"] and not about_same(view["paid_change"])
        return view
    view["verdict"] = "electric" if change < 0 else "conventional"
    winner, other = (two, one) if change < 0 else (one, two)

    def open_rival(s):
        """True if the lower bound does not rule out that this option costs as little."""
        bound = day[s].get("bound")
        return bound is None or bound <= winner["total"]

    view["unproven"] = [s for s in (["S1"] if change < 0 else electric) if open_rival(s)]
    if change < 0:
        view["maybe"] = [s for s in electric if first[s] != best and open_rival(s)]
    view["carbon_decides"] = winner["operating"] > other["operating"]
    view["carbon_matters"] = view["carbon_decides"]
    return view


def cheapest_of(names, costs):
    """Cheapest of the named options. The first one wins a tie."""
    have = [s for s in names if s in costs]
    if not have:
        return None
    low = min(costs[s] for s in have)
    return next(s for s in have if costs[s] <= low * (1 + 1e-6))


def test_outcomes(results, view):
    """For every test the cheapest option, the cheapest electric option, the fleet that costs less
    and the difference in operating cost (%)."""
    rows = []
    order = [s for s in (view["cheapest"], view["best"]) if s] + SIMPLEST_FIRST
    for test in results.get("tests") or []:
        solved = {s: o for s, o in test["options"].items() if o.get("status") == "solved"}
        costs = {s: o["total"] for s, o in solved.items()}
        cheapest = cheapest_of(order, costs)
        electric = cheapest_of([s for s in order if s != "S1"], costs)
        paid = None
        if electric and "S1" in costs:
            fleet = "conventional" if cheapest == "S1" else "electric"
            if about_same(percent_change(costs[electric], costs["S1"])):
                fleet = "same"
            least = min(o["operating"] for s, o in solved.items() if s != "S1")
            paid = percent_change(least, solved["S1"]["operating"])
        else:
            fleet = "only electric" if electric else "only conventional" if costs else "none"
        row = {"test": test, "cheapest": cheapest, "electric": electric}
        rows.append(row | {"fleet": fleet, "paid": paid})
    return rows


def map_outcomes(results):
    """For every combination of the map the option with the lowest median cost and the fleet that
    costs less. Both follow the rules of the tests."""
    found, chart = {}, results.get("map")
    if not chart:
        return found
    for place in itertools.product(chart["sizes"], chart["distances"]):
        medians = {
            c["option"]: c["median"]
            for c in chart["cells"]
            if (c["size"], c["distance"]) == place and c.get("median") is not None
        }
        if not medians:
            found[place] = None, "none"
            continue
        electric = min(medians.values())
        medians["S1"] = 0.0
        low = min(medians.values())
        best = next(s for s in SIMPLEST_FIRST if s in medians and medians[s] <= low + 1e-4)
        fleet = "electric" if electric < 0 else "conventional"
        found[place] = best, "same" if about_same(electric) else fleet
    return found


def check_results(results):
    """Stop if a needed value is missing or the costs do not add up."""
    day = results.get("day", {})
    if day.get("S1", {}).get("status") != "solved":
        raise ToolError("The report needs a plan for the conventional fleet, but there is none.")
    for s, o in day.items():
        if o.get("status") != "solved":
            continue
        name = OPTION_NAMES[s]
        needed = "total operating carbon parts vehicles investment trips distance co2 plan"
        needed += " longest_h paid_h use" + (" chargers battery_kwh" if s != "S1" else "")
        missing = [k for k in needed.split() if o.get(k) is None]
        if missing:
            raise ToolError(f"The report cannot be written. {name} has no value for {missing[0]}.")
        room = 0.01 + 1e-6 * abs(o["total"])
        sums = [
            ("The total cost", o["total"], o["operating"] + o["carbon"], room),
            ("The money paid", o["operating"], sum(o["parts"].values()), room),
            ("The number of vehicles", o["vehicles"], len(o["plan"]), 0),
            ("The number of trips", o["trips"], sum(len(v["trips"]) for v in o["plan"]), 0),
            (
                "The distance",
                o["distance"],
                sum(t["km"] for v in o["plan"] for t in v["trips"]),
                0.1 + 0.001 * o["distance"],
            ),
        ]
        for what, value, parts, room in sums:
            if not abs(value - parts) <= room:
                raise ToolError(
                    f"The report cannot be written. {what} of {name} is not the sum of its parts."
                )


def money_digits(currency, reference):
    """Decimals for costs of about this size in this currency."""
    if currency.upper() in NO_DECIMALS:
        return 0 if abs(reference) >= 10 else 1
    size = abs(reference)
    return 4 if size < 0.1 else 2 if size < 100 else 0


def collect_facts(inputs, values, notes, results, view, date):
    """Collect every number and text of the report from the exact results."""
    f, day, currency = Facts(), results["day"], clean_text(inputs["currency"], 12)
    one = day["S1"]
    orders = max(int(results["order_count"]), 1)
    f.words("name", inputs.get("name") or "Run 1", 40)
    f.words("currency", currency)
    f.words("version", VERSION)
    f.words("date", date)
    f.words("source", SOURCES.get(inputs.get("source"), SOURCES["own"]))
    f.words("ice_name", inputs["ice"].get("name") or "Conventional", 40)
    f.words("ev_name", inputs["ev"].get("name") or "Electric", 40)
    f.words("orders", count_text(orders, "order"))
    f.words("stops", count_text(int(results["stop_count"]), "delivery point"))
    f.entered("carbon_price", inputs.get("carbon_tonne") or 0)
    f.number("about_same", ABOUT_SAME, 0)
    f.entered("demand", inputs.get("demand_month") or 0)
    f.number("battery.standard", inputs["battery"]["kwh"], 1)
    f.entered("battery.step", inputs["battery"]["step"])

    digits = money_digits(currency, one["total"])
    order_digits = money_digits(currency, one["total"] / orders)
    if order_digits == 0 and one["total"] / orders < 1000 and currency.upper() not in NO_DECIMALS:
        order_digits = 1
    co2_digits = 3 if one["co2"] < 1 else 2 if one["co2"] < 10 else 1 if one["co2"] < 1000 else 0
    largest = max(day[s]["investment"] for s in view["solved"])
    word, scale, invest_digits = next(
        z
        for z in (("billion ", 1e9, 2), ("million ", 1e6, 2), ("", 1, 0))
        if largest >= z[1] or z[1] == 1
    )
    f.words("investment_unit", word + currency)
    rate = inputs.get("usd_rate")
    if rate and currency.upper() != "USD":
        f.entered("usd_rate", rate)
        usd_digits = money_digits("USD", one["total"] / rate)
        for s in view["solved"]:
            f.number(f"{s}.usd", day[s]["total"] / rate, usd_digits)
    for s in view["solved"]:
        o = day[s]
        for key in ("total", "operating", "carbon"):
            f.number(f"{s}.{key}", o[key], digits)
        costs = dict(o["parts"], carbon=o["carbon"])
        for key, *_ in COST_PARTS:
            f.number(f"{s}.part.{key}", costs[key], digits)
            f.signed(f"{s}.diff.{key}", part_cost(o, key) - part_cost(one, key), digits)
        f.number(f"{s}.order_total", o["total"] / orders, order_digits)
        f.number(f"{s}.order_operating", o["operating"] / orders, order_digits)
        f.number(f"{s}.vehicles", o["vehicles"])
        f.number(f"{s}.chargers", o.get("chargers") or 0)
        f.number(f"{s}.investment", o["investment"] / scale, invest_digits)
        f.number(f"{s}.trips", o["trips"])
        for key in ("distance", "driving_h", "service_h", "depot_h", "paid_h", "use"):
            f.number(f"{s}.{key}", o.get(key) or 0, 1)
        f.words(f"{s}.longest", hours_text(o["longest_h"]))
        f.number(f"{s}.longest_h", o["longest_h"], 2)
        f.number(f"{s}.co2", o["co2"], co2_digits)
        for key, places in (("bound", digits), ("gap", 1), ("mean_total", digits)):
            if o.get(key) is not None:
                f.number(f"{s}.{key}", o[key], places)
        f.number(f"{s}.runs", o.get("runs") or 0)
        f.number(f"{s}.runs_solved", o.get("runs_solved") or 0)
        for key in ("total", "operating"):
            f.signed(f"{s}.{key}.change", percent_change(o[key], one[key]))
            f.signed(f"{s}.{key}.diff", o[key] - one[key], digits)
        f.words(f"{s}.total.words", change_words(o["total"], one["total"]))
        f.words(f"{s}.investment.words", change_words(o["investment"], one["investment"]))
        f.words(f"{s}.order.words", change_words(o["total"], one["total"]))
        f.words(f"{s}.co2.words", change_words(o["co2"], one["co2"]))
        f.number(f"{s}.co2.size", abs(percent_change(o["co2"], one["co2"])), 1)
        f.number(f"{s}.total.gap", abs(o["total"] - one["total"]), digits)
        f.number(f"{s}.operating.gap", abs(o["operating"] - one["operating"]), digits)
        extra = o["vehicles"] - one["vehicles"]
        f.words(
            f"{s}.vehicles.diff",
            "the same" if not extra else f"{abs(extra)} {'more' if extra > 0 else 'fewer'}",
        )
        if s != "S1":
            f.number(f"{s}.battery_kwh", o["battery_kwh"], 1)
            f.entered(f"{s}.charger_kw", round(o.get("charger_kw") or 0, 2))
            for key in ("charged_day_kwh", "charged_night_kwh", "drawn_kwh"):
                f.number(f"{s}.{key}", o.get(key) or 0, 1)
            if results.get("break_even", {}).get(s) is not None:
                f.number(f"{s}.break_even", results["break_even"][s], 2)
        plan_facts(f, s, o, inputs.get("source") == "Google Maps")
        fine = digits + (
            digits == 0 and one["total"] < 1000 and currency.upper() not in NO_DECIMALS
        )
        if o.get("bound") is not None:
            for t in view["solved"]:
                if t != s and day[t].get("bound") is not None:
                    f.signed(f"{s}-{t}.diff", o["total"] - day[t]["total"], fine)
                    f.signed(f"{s}-{t}.low", o["bound"] - day[t]["total"], fine)
                    f.signed(f"{s}-{t}.high", o["total"] - day[t]["bound"], fine)
    for s in OPTIONS[1:]:
        reason = day.get(s, {}).get("reason") or STATUS_WORDS.get(status_of(day, s))
        if reason:
            reason = full_stop(plain_names(reason))
            f.words(f"{s}.reason", reason[0].upper() + reason[1:])
            small = reason[0].lower() if reason[1:2].islower() or reason[1:2] == " " else reason[0]
            f.words(f"{s}.reason.inside", small + reason[1:])
    best = view["best"]
    if best:
        power = day[best].get("drawn_kwh") or 0
        factors = [inputs["grid"]] + [g for g in inputs.get("grid_other") or []]
        for i, factor in enumerate(factors):
            f.number(f"grid.{i}", factor, max(2, short_digits(factor)))
            f.number(f"grid.{i}.co2", factor * power, co2_digits)
            f.words(f"grid.{i}.words", change_words(factor * power, one["co2"]))
    title_facts(f, day, view)
    other_facts(f, inputs, values, notes, results, digits)
    return f


def part_cost(option, key):
    """Cost of one group, the carbon cost included."""
    return option["carbon"] if key == "carbon" else option["parts"][key]


def percent_change(value, reference):
    """Difference from a reference in per cent."""
    return 100 * (value / reference - 1) if reference else 0.0


def change_words(value, reference):
    """Difference from a reference such as 6.2% less."""
    change = percent_change(value, reference)
    text = number_text(abs(change), 1)
    if text == "0.0":
        return "the same"
    return f"{text}% {'less' if change < 0 else 'more'}"


def full_stop(text):
    """A sentence that ends with a full stop."""
    text = clean_text(text)
    return text if not text or text[-1] in ".!?" else text + "."


def plain_names(text):
    """Names of the options in place of the codes S1 to S5."""
    names = {s: name.lower() for s, name in SHORT_NAMES.items()} | {"S1": "the conventional fleet"}
    text = text.replace("the fleet size of S1", "the size of the conventional fleet")
    return re.sub(r"\bS[1-5]\b", lambda match: names[match[0]], text)


def one_stop(trip):
    """True if a trip serves one location. Its distance is the one to this location and back."""
    return len(set(trip["stops"])) == 1


def plan_facts(f, s, o, google):
    """Facts of the routes and the charging plan of one option.

    With Google Maps a trip with one stop has no distance, time of return or energy, and its
    vehicle has no battery levels, because they show the energy of this trip.
    """
    small = 2 if o["distance"] / max(o["trips"], 1) < 1 else 1
    for v in o["plan"]:
        hidden = [t for t in v["trips"] if google and one_stop(t)]
        ends = [round(60 * t["back"]) for t in hidden]
        for i, t in enumerate(v["trips"], 1):
            key = f"{s}.{v['vehicle']}.{i}"
            if round(60 * t["load_from"]) not in ends:
                f.words(f"{key}.load_from", clock_end(t["load_from"]))
            f.words(f"{key}.leave", clock_end(t["leave"]))
            f.number(f"{key}.stops", len(t["stops"]))
            f.number(f"{key}.kg", t["kg"], 1)
            if t not in hidden:
                f.words(f"{key}.back", clock_end(t["back"]))
                f.number(f"{key}.km", t["km"], small)
                f.number(f"{key}.km0", t["km"], 0 if o["distance"] / o["trips"] >= 10 else 1)
                f.number(f"{key}.use", t["use"], 1)
            if s != "S1" and t.get("battery_leave") is not None and not hidden:
                f.number(f"{key}.battery_leave", t["battery_leave"], 1)
                f.number(f"{key}.battery_back", t["battery_back"], 1)
            for j, stop in enumerate(t["stops"]):
                f.words(f"{key}.stop.{j}", stop, 40)
        for i, c in enumerate(v.get("charging") or [], 1):
            key = f"{s}.{v['vehicle']}.charge.{i}"
            if round(60 * c["from"]) not in ends:
                f.words(f"{key}.from", clock_end(c["from"]))
                f.number(f"{key}.hours", c["to"] - c["from"], 2)
            f.words(f"{key}.to", clock_end(c["to"]))
            for k in ("kwh",) if hidden else ("kwh", "before", "after"):
                f.number(f"{key}.{k}", c[k], 1)
        if v.get("night_kwh") is not None and len(hidden) < len(v["trips"]):
            f.number(f"{s}.{v['vehicle']}.night_kwh", v["night_kwh"], 1)
            f.number(f"{s}.{v['vehicle']}.night_h", v.get("night_h") or 0, 2)


def other_facts(f, inputs, values, notes, results, digits):
    """Facts of the tests, the map, the battery sizes, the inputs, the notes and the checks."""
    for i, test in enumerate(results.get("tests") or []):
        label = re.sub(r"(?<!\w)-(?=\d)", MINUS, clean_text(test["label"], 40))
        label = re.sub(rf" (?=[+{MINUS}]\d)", "\u00a0", label)
        f.words(f"test.{i}.label", label)
        f.words(f"test.{i}.inside", label[0].lower() + label[1:])
        base = test["options"].get("S1", {}).get("total")
        for s, o in test["options"].items():
            if o.get("status") == "solved":
                f.number(f"test.{i}.{s}.total", o["total"], digits)
                f.number(f"test.{i}.{s}.operating", o["operating"], digits)
                f.number(f"test.{i}.{s}.vehicles", o["vehicles"])
                f.number(f"test.{i}.{s}.battery_kwh", o.get("battery_kwh") or 0, 1)
                if base:
                    f.signed(f"test.{i}.{s}.change", percent_change(o["total"], base))
    chart = results.get("map")
    if chart:
        for i, size in enumerate(chart["sizes"]):
            f.entered(f"map.size.{i}", size)
        for i, distance in enumerate(chart["distances"]):
            f.number(f"map.distance.{i}", distance, short_digits(round(distance, 1), 1))
        for i, c in enumerate(chart["cells"]):
            for key in ("median", "lowest", "highest"):
                if c.get(key) is not None:
                    f.signed(f"map.{i}.{key}", c[key], 1)
            for key in ("groups_solved", "groups_cheapest", "vehicles"):
                if c.get(key) is not None:
                    f.number(f"map.{i}.{key}", c[key], short_digits(c[key], 1))
            if c.get("battery_kwh") is not None:
                f.number(f"map.{i}.battery_kwh", c["battery_kwh"], 1)
    for i, c in enumerate(results.get("battery_curve") or []):
        f.number(f"curve.{i}.battery_kwh", c["battery_kwh"], 1)
        f.number(f"curve.{i}.vehicles", c["vehicles"])
        f.number(f"curve.{i}.total", c["total"], digits)
    for i, (name, value, unit, how) in enumerate(values or []):
        f.words(f"value.{i}.name", name)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            size = abs(value)
            places = max(0, 2 - math.floor(math.log10(size))) if size else 0
            f.number(f"value.{i}.value", value, min(places, short_digits(value, 7)))
        else:
            f.words(f"value.{i}.value", value)
        f.words(f"value.{i}.unit", unit)
        f.words(f"value.{i}.how", how)
    for i, note in enumerate(notes or []):
        f.words(f"note.{i}.text", full_stop(clean_text(note.get("text", ""), 600)))
        f.words(f"note.{i}.label", note.get("label") or note.get("text", ""))
        f.words(f"note.{i}.value", re.sub(r"(?<=\d) %", "%", note.get("value") or ""))
    for i, check in enumerate(results.get("checks") or []):
        f.words(f"check.{i}.check", check["check"])
        f.words(f"check.{i}.result", check["result"])
        f.words(f"check.{i}.detail", check.get("detail") or "")
    settings = results.get("settings") or {}
    f.words("run_time", duration(settings.get("seconds") or 0))
    f.number("runs_day", settings.get("runs_day") or 0)
    f.number("runs_tests", settings.get("runs_tests") or 0)
    kinds = ["test"] * bool(results.get("tests")) + ["cell of the map"] * bool(chart)
    text = " and each ".join(kinds) or "test"
    text = f"Each {text} is a complete optimisation with new routes. "
    text += f"The number of runs per option is {settings.get('runs_tests') or 0}. "
    if chart:
        groups = count_text(chart["groups"], "random group")
        text += f"The map shows the median over {groups} of delivery points. "
    text += "All values are given in results.xlsx."
    f.words("changes.technical", text)
    for i, (section, label, value, unit, source) in enumerate(input_rows(inputs, notes, results)):
        f.words(f"input.{i}.section", section)
        f.words(f"input.{i}.label", label)
        if isinstance(value, (int, float)):
            f.entered(f"input.{i}.value", value)
        else:
            f.words(f"input.{i}.value", value, 40)
        f.words(f"input.{i}.unit", unit)
        f.words(f"input.{i}.source", source)


def input_rows(inputs, notes, results):
    """All inputs as sheet, label, value, unit and source, in the order of the workbook."""
    money, rows = clean_text(inputs["currency"], 12), []
    suggested = {plain_words(n.get("label") or "") for n in notes or [] if n["kind"] == "suggested"}
    given = inputs.get("sources") or {}
    for sheet, _, _, row, entry in input_places():
        value = value_at(inputs, entry["path"])
        if sheet == "Tests" or value is None:
            continue
        label = row["label"] + (f", {entry['tag']}" if entry["tag"] else "")
        if not entry["tag"] and sum(1 for x in row["fields"] if x) > 1:
            label = entry["what"][0].upper() + entry["what"][1:]
        unit = "" if entry["kind"] in ("text", "time", "currency") else row["unit"]
        unit = re.sub(r"^currency\b", lambda _: money, unit)
        if entry["kind"] == "time":
            value = clock_end(value)
        elif isinstance(value, (int, float)):
            value = round(value * entry["scale"], 9)
        source = given.get(entry["path"]) or "Provided by the user"
        if {plain_words(label), plain_words(row["label"])} & suggested:
            source = "Suggested. " + (row["source"] or "Setting of the tool")
        rows.append((sheet, label, value, unit, source))
    own = inputs.get("source") not in ("openrouteservice", "Google Maps")
    entered, found = "Provided by the user", "Calculated from the inputs"
    rows += [
        ("Orders and distances", "Orders", results["order_count"], "", entered),
        ("Orders and distances", "Delivery points", results["stop_count"], "", entered),
        (
            "Orders and distances",
            "Weight of all orders",
            round(results["weight"], 1),
            "kg",
            entered,
        ),
        ("Orders and distances", "Average speed", round(results["speed_kmh"], 1), "km/h", found),
        (
            "Orders and distances",
            "Distances and travel times",
            "own values" if own else inputs["source"],
            "",
            entered if own else "Obtained by the program",
        ),
    ]
    tests, stages = inputs.get("tests") or {}, results["stages"]
    lists = [
        ("tests", "Service times per stop in the tests", "service_min", "min"),
        ("tests", "Changes in the energy use in the tests", "energy_pct", "%"),
        ("map", "Order volumes of the map", "sizes", "delivery points"),
        ("map", "Mean distances to the depot of the map", "distances", "km"),
    ]
    for stage, label, key, unit in lists:
        if stage in stages and tests.get(key):
            text = join_words(number_text(x, short_digits(x)) for x in tests[key])
            rows.append(("Tests", label, text, unit, "Sheet Tests"))
    return rows


def choose_titles(inputs, results, notes, view):
    """Main result, small lines and warnings of every page, chosen by fixed rules."""
    day, best = results["day"], view["best"]
    wanted = STAGES.get(results.get("level"), ["day"])
    missing = [STAGE_NAMES[s] for s in wanted if s not in results["stages"]]
    titles = {
        1: title_cost(day, view),
        2: title_money(day, view),
        3: title_buy(view),
        4: title_day(day, view),
        7: title_method(notes, missing),
    }
    lines, warnings = {n: [] for n in MAIN_TITLES}, {n: [] for n in MAIN_TITLES}
    lines[1] = answer_lines(day, view)
    if best:
        titles[5] = title_emissions(day, view, results)
    outcomes, cells = test_outcomes(results, view), map_outcomes(results)
    works = any(o["electric"] for o in outcomes) or any(option for option, _ in cells.values())
    if works or best and (outcomes or cells):
        titles[6], lines[6] = title_changes(view, outcomes, cells)
        if not best:
            lines[1].append(
                f'An electric option is feasible under other conditions, see "{MAIN_TITLES[6]}".'
            )
    if missing:
        done = join_words(STAGE_NAMES[s] for s in wanted if s in results["stages"])
        warnings[1].append(f"This report covers {done}. It does not include {join_words(missing)}.")
    if results.get("level") == 1:
        warnings[1].append(
            "These are preliminary results from few and short runs. Level 2 is recommended as the "
            "basis for a decision."
        )
    for s in [s for s in (best, "S1") if s]:
        last = max((t["back"] for v in day[s]["plan"] for t in v["trips"]), default=0)
        if 60 * (inputs["close_h"] - last) < 15:
            who = "electric" if s != "S1" else "conventional"
            warnings[4].append(
                f"The last {who} vehicle returns less than 15 minutes before the depot closes. "
                "Delays on the road may require an additional vehicle."
            )
    if results.get("split_stops"):
        warnings[4].append(
            "Deliveries that exceed the payload of one vehicle were divided into several deliveries."
        )
    if inputs.get("times_from_speed"):
        warnings[7].append(
            "Travel times were not provided and were calculated from the average driving speed."
        )
    return titles, lines, warnings


def answer_lines(day, view):
    """Small lines below the main result of page 1. A failed check comes first."""
    best, lines = view["best"], []
    if view["failed"]:
        lines.append(CHECK_FAILED)
    if view["carbon"]:
        text = "The operating cost per day, excluding the carbon cost, is "
        if best:
            text += f"{{{best}.operating}}~{{currency}} (electric) and "
        lines.append(text + "{S1.operating}~{currency} (conventional).")
    if view["verdict"] == "same":
        if view["carbon_matters"]:
            word = "higher" if view["paid_change"] > 0 else "lower"
            lines.append(
                "The costs are similar only if the carbon cost is included. The operating cost of the "
                f"electric fleet is {{{best}.operating.gap}}~{{currency}} {word} per day."
            )
        lines.append("The difference is too small to identify a fleet with a lower cost.")
    elif best and not view["failed"]:
        lines += proof_lines(day, view)
    if not best:
        reasons = collections.defaultdict(list)
        for s in OPTIONS[1:]:
            if status_of(day, s) != "not asked":
                reasons[day[s].get("reason") or day[s]["status"]].append(s)
        for names in reasons.values():
            words = join_words(SHORT_NAMES[s].lower() for s in names)
            lines.append(f"{words[0].upper()}{words[1:]}. {{{names[0]}.reason}}")
        names = [SHORT_NAMES[s].lower() for s in OPTIONS[1:] if status_of(day, s) == "not asked"]
        if names:
            lines.append(f"The report does not evaluate {join_words(names)}.")
    return lines


def proof_lines(day, view):
    """What the lower bounds prove about the main result, and what they do not cover."""
    electric = view["verdict"] == "electric"
    if view["unproven"]:
        plan = "a conventional plan" if electric else "an electric plan"
        lines = [f"This result is not proven, because {plan} with an equal or lower cost may exist."]
    else:
        where = ", including the carbon cost," if view["carbon_decides"] else ""
        plans = "conventional plan" if electric else "plan of the evaluated electric options"
        lines = [f"The lower bound proves that every {plans} has a higher total cost{where}."]
        lines = [lines[0].replace(",.", ".")]
    if view["open"] and not electric:
        names = [
            f"{SHORT_NAMES[s].lower()} ({STATUS_WORDS[status_of(day, s)]})" for s in view["open"]
        ]
        lines.append(f"This proof does not cover {join_words(names)}.")
    if view["maybe"]:
        names = join_words([SHORT_NAMES[s].lower() for s in view["maybe"]])
        word = "Another electric option" if len(view["maybe"]) == 1 else "Other electric options"
        lines.append(f"{word} may reach an equally low cost, namely {names}.")
    return lines


def title_cost(day, view):
    """Main result of page 1."""
    best = view["best"]
    if not best:
        found = {status_of(day, s) for s in OPTIONS[1:]}
        if found <= {"not asked", "no charger entered"}:
            return "No electric option was evaluated"
        if "no plan found" in found:
            return "No feasible plan with electric vehicles was found for this day"
        if found & {"not asked", "no charger entered"}:
            return "None of the evaluated electric options is feasible for this day"
        return "No electric option is feasible for this day"
    pair = f"({{{best}.total}}~{{currency}} compared with {{S1.total}}~{{currency}})"
    if view["verdict"] == "same":
        return f"The electric and the conventional fleet have a similar total cost per day {pair}"
    if view["verdict"] == "electric":
        text = f"The electric fleet costs {{{best}.total.words}} per day than the conventional fleet {pair}"
        if view["carbon_decides"]:
            text = (
                f"The electric fleet costs {{{best}.total.words}} per day {pair}, but only because of "
                f"the carbon price. Its operating cost is {{{best}.operating.gap}}~{{currency}} higher."
            )
        return text
    text = "The conventional fleet has the lower total cost per day. The electric fleet costs "
    text += f"{{{best}.total.words}} {pair}."
    if view["carbon_decides"]:
        text = (
            "The conventional fleet has the lower total cost per day, but only because of the carbon "
            f"price. The electric fleet costs {{{best}.total.words}} {pair}, and its operating cost "
            f"is {{{best}.operating.gap}}~{{currency}} lower."
        )
    return text


def title_money(day, view):
    """Main result of page 2."""
    best, one = view["best"], day["S1"]
    keys = [k for k, *_ in COST_PARTS if k != "carbon" or view["carbon"]]
    names = {k: name for k, _, name, _, _ in COST_PARTS}
    if not best:
        largest = max(keys, key=lambda k: part_cost(one, k))
        return f"The largest cost component of the conventional fleet is {names[largest]} " + (
            f"({{S1.part.{largest}}}~{{currency}} per day)"
        )
    change = {k: part_cost(day[best], k) - part_cost(one, k) for k in keys}
    small = 0.0005 * one["total"]
    low, high = min(keys, key=change.get), max(keys, key=change.get)
    texts = []
    if change[low] < -small:
        texts.append(
            f"The largest saving of the electric fleet is in {names[low]} "
            "({saving}~{currency} per day)"
        )
    if change[high] > small:
        text = f"he largest additional cost is in {names[high]} ({{extra}}~{{currency}} per day)"
        nothing = "No cost component is lower with the electric fleet, and t"
        texts.append("T" + text if texts else nothing + text)
    elif texts:
        texts.append("No cost component is higher")
    if not texts:
        return "All cost components are similar for the electric and the conventional fleet"
    end = "." if len(texts) > 1 or ". " in texts[0] else ""
    return (
        (". ".join(texts) + end)
        .replace("{saving}", f"{{{best}.gap.{low}}}")
        .replace("{extra}", f"{{{best}.gap.{high}}}")
    )


def title_buy(view):
    """Main result of page 3."""
    best = view["best"]
    if not best:
        return "{buy.S1}"
    if view["verdict"] == "electric":
        return f"{{buy.{best}}}"
    if view["verdict"] == "conventional":
        return f"{{buy.S1}}. The best electric option requires {{need.{best}}}."
    return f"{{buy.S1}}, or {{need.{best}}}"


def title_day(day, view):
    """Main result of page 4."""
    best = view["best"]
    if not best:
        return "The longest working day of the conventional fleet is {S1.longest}"
    count = sum(1 for v in day[best]["plan"] if v.get("charging"))
    if count == 0:
        text = "Charging between trips is not required."
    elif count == day[best]["vehicles"]:
        many = "All electric vehicles charge between trips."
        text = "The electric vehicle charges between trips." if count == 1 else many
    else:
        text = f"{{{best}.charging.words}} between trips."
    return (
        f"The longest working day is {{{best}.longest}} for the electric fleet and {{S1.longest}} for "
        f"the conventional fleet. {text}"
    )


def title_emissions(day, view, results):
    """Main result of page 5."""
    best = view["best"]
    change = percent_change(day[best]["co2"], day["S1"]["co2"])
    if abs(change) < 1:
        text = "The emissions of both fleets are similar"
    else:
        word = "lower" if change < 0 else "higher"
        text = f"The emissions of the electric fleet are {{{best}.co2.size}}% {word}"
    if results.get("break_even", {}).get(best) is not None:
        text += (
            f". The break-even grid emission factor is {{{best}.break_even}}~kg~CO2e per kWh."
        )
    return text


def title_changes(view, outcomes, cells):
    """Main result of page 6 and its small lines."""
    texts = [t for t in (title_tests(view, outcomes), title_map(cells)) if t]
    lines = [text + "." for text in texts[1:]]
    if view["carbon_matters"]:
        text = "All results include the carbon cost."
        paid = [o["paid"] for o in outcomes if o["paid"] is not None]
        if paid:
            count = sum(x > 0 for x in paid)
            word, count = ("higher", count) if 2 * count >= len(paid) else ("lower", len(paid) - count)
            where = all_tests(count) if count == len(paid) else f"{count} of {len(paid)} tests"
            text += f" Without it, the cost of the electric fleet is {word} in {where}."
        lines.append(text)
    return texts[0] + ("." if ". " in texts[0] else ""), lines


def all_tests(count):
    """All tests in words."""
    return "the test" if count == 1 else "both tests" if count == 2 else f"all {count} tests"


def title_map(cells):
    """Count in how many combinations of the map each fleet costs less."""
    kinds = collections.Counter(fleet for _, fleet in cells.values())
    total, where = len(cells), "combinations of order volume and distance"
    words = {
        "electric": ("An electric option has the lowest cost", "electric"),
        "conventional": ("The conventional fleet has the lowest cost", "conventional"),
        "same": ("Both fleets have a similar total cost", "similar"),
    }
    found = [k for k in words if kinds[k]]
    if not found:
        return None
    if kinds[found[0]] == total:
        return f"{words[found[0]][0]} in every combination of order volume and distance"
    text = f"{words[found[0]][0]} in {kinds[found[0]]} of {total} {where}"
    text += "".join(f", {words[k][1]} in {kinds[k]}" for k in found[1:])
    if kinds["none"]:
        text += f". In {kinds['none']}, no electric option is feasible for at least half of the groups"
    return text


def title_tests(view, outcomes):
    """Tell if the tests give the same answer as the day, or name the tests that change it."""
    count, day = len(outcomes), view["verdict"]
    works = [i for i, o in enumerate(outcomes) if o["electric"]]
    if not count or day == "none" and not works:
        return None

    def names(tests):
        """The names of one or two tests in brackets."""
        gaps = join_words(f"{{test.{i}.inside}}" for i in tests)
        return f" ({gaps})" if len(tests) <= 2 < count else ""

    if day == "none":
        if len(works) == count:
            return f"An electric option is feasible in {all_tests(count)}, but not on this day"
        return f"An electric option is feasible in {len(works)} of {count} tests{names(works)}"
    words = {
        "electric": ("The electric fleet has the lower total cost", "the electric fleet"),
        "conventional": ("The conventional fleet has the lower total cost", "the conventional fleet"),
        "same": ("Both fleets have a similar total cost", "both fleets are similar"),
        "only electric": ("Only the electric fleet is feasible", "only the electric fleet is feasible"),
        "only conventional": ("Only the conventional fleet is feasible", "only the conventional fleet is feasible"),
        "none": ("No fleet is feasible", "no fleet is feasible"),
    }
    found = {k: [i for i, o in enumerate(outcomes) if o["fleet"] == k] for k in words}
    every = all_tests(count)
    if len(found[day]) == count:
        if day == "same":
            return f"{words[day][0]} on this day and in {every}"
        option = [o for o in outcomes if o["cheapest"] != view["cheapest"]]
        if not option:
            return f"{FLEET_NAMES[view['cheapest']]} with the lowest total cost on this day and in {every}"
        text = f"{words[day][0]} in {every}, but another electric option has the lowest total cost"
        return text + ("" if count == 1 else f" in {len(option)} of them")
    other = [k for k in words if found[k] and k != day]
    if len(found[other[0]]) == count:
        text = words[other[0]][0]
        return f"In contrast to this day, {text[0].lower()}{text[1:]} in {every}"
    parts = [f"{words[day][0]} in {len(found[day])} of {count} tests"] if found[day] else []
    for k in other:
        long, short = words[k]
        if not parts:
            parts.append(f"{long} in {len(found[k])} of {count} tests{names(found[k])}")
            continue
        text = long[0].lower() + long[1:] if day == "same" else short
        parts.append(f"{text} in {len(found[k])}{names(found[k])}")
    return ", ".join(parts)


def title_method(notes, missing):
    """Main result of page 7. Missing are the names of the stages that did not finish."""
    kinds = collections.Counter(n["kind"] for n in notes or [])
    n, k = kinds["suggested"], kinds["left out"]
    text = "All inputs were provided by the user"
    if n:
        text = "One input is a suggested value" if n == 1 else f"{n} inputs are suggested values"
    parts = [text]
    if k:
        parts.append("one part was omitted" if k == 1 else f"{k} parts were omitted")
    if missing:
        verb = "is" if len(missing) == 1 and not missing[0].endswith("s") else "are"
        parts.append(f"{join_words(missing)} {verb} not completed")
    return ", ".join(parts if len(parts) > 1 else [text, "no part was omitted"])


def title_facts(f, day, view):
    """Phrases that only the main results use."""
    best, one = view["best"], day["S1"]
    digits = f["S1.total"].digits
    n = one["vehicles"]
    f.words("buy.S1", count_text(n, "conventional vehicle"))
    if not best:
        return
    o = day[best]
    n, size = o["vehicles"], f[f"{best}.battery_kwh"].text
    each = "" if n == 1 else " each"
    chargers = "no charger"
    if o["chargers"]:
        kw = f[f"{best}.charger_kw"].text
        chargers = f"{count_text(o['chargers'], 'charger')} of {kw}\u00a0kW"
    text = f"{count_text(n, 'electric vehicle')} with a battery of {size}\u00a0kWh{each}"
    f.words(f"buy.{best}", f"{text}, and {chargers}")
    f.words(f"need.{best}", f"{text} and {chargers}")
    count = sum(1 for v in o["plan"] if v.get("charging"))
    f.words(
        f"{best}.charging.words",
        f"{count} of {n} electric vehicles charge" + ("s" if count == 1 else ""),
    )
    for key, *_ in COST_PARTS:
        f.number(f"{best}.gap.{key}", abs(part_cost(o, key) - part_cost(one, key)), digits)


def report_tables(values, results, view, facts):
    """All tables of the report, the workbook and the data folder. Every cell is a sentence
    with gaps, so a number is the same wherever it is shown."""
    day, solved = results["day"], view["solved"]
    asked = [s for s in OPTIONS if status_of(day, s) != "not asked"]
    tables = {"comparison": comparison_table(day, view, facts, asked)}

    rows = []
    for s in solved:
        row = [OPTION_NAMES[s]]
        for key in ("total", "bound", "gap", "mean_total", "runs_solved", "runs"):
            row.append(f"{{{s}.{key}}}" if f"{s}.{key}" in facts else "-")
        rows.append(row)
    heads = ["Option", "Total cost ({currency}/day)", "Lower bound ({currency}/day)", "Gap (%)"]
    heads += ["Average of all runs ({currency}/day)", "Runs with a plan", "Runs"]
    tables["bounds"] = (heads, rows)

    pairs = [(s, "S1") for s in solved if s != "S1"]
    if view["best"]:
        pairs += [(view["best"], s) for s in solved if s not in ("S1", view["best"])]
    rows = []
    for a, b in pairs:
        if f"{a}-{b}.low" not in facts:
            continue
        low, high = facts[f"{a}-{b}.low"].value, facts[f"{a}-{b}.high"].value
        row = [OPTION_NAMES[a], OPTION_NAMES[b]] + [
            f"{{{a}-{b}.{k}}}" for k in ("diff", "low", "high")
        ]
        result = "proven" if low > 0 or high < 0 else "not proven"
        if view["first"][a] == view["first"][b]:
            result = "same plan"
        rows.append(row + ["check failed" if view["failed"] else result])
    heads = [
        "Option",
        "Compared with",
        "Difference ({currency}/day)",
        "Lower limit",
        "Upper limit",
    ]
    tables["cost_differences"] = (heads + ["Result"], rows)

    trips, charging = [], []

    def cells(key, names):
        """Gaps for the named facts, or a dash where there is none."""
        return [f"{{{key}.{k}}}" if f"{key}.{k}" in facts else "-" for k in names]

    for s in solved:
        for v in day[s]["plan"]:
            who = [OPTION_NAMES[s], str(v["vehicle"])]
            key = f"{s}.{v['vehicle']}"
            names = ("load_from", "leave", "back", "stops", "kg", "km", "use", "battery_leave")
            for i, t in enumerate(v["trips"], 1):
                row = who + [str(i)] + cells(f"{key}.{i}", names + ("battery_back",))
                stops = ", ".join(f"{{{key}.{i}.stop.{j}}}" for j in range(len(t["stops"])))
                trips.append(row + [stops])
            names = ("from", "to", "hours", "kwh", "before", "after")
            for i, _ in enumerate(v.get("charging") or [], 1):
                charging.append(who + ["between trips"] + cells(f"{key}.charge.{i}", names))
            if s != "S1" and v.get("night_kwh") is not None:
                night = cells(key, ("night_h", "night_kwh"))
                charging.append(who + ["overnight", "-", "-"] + night + ["-", "-"])
    heads = ["Option", "Vehicle", "Trip", "Loading from", "Leaves", "Back", "Stops", "Load (kg)"]
    heads += ["Distance (km)", "Fuel (L) or energy (kWh)", "Battery when leaving (kWh)"]
    tables["routes"] = (heads + ["Battery when back (kWh)", "Delivery order"], trips)
    heads = ["Option", "Vehicle", "When", "From", "To", "Hours", "Energy (kWh)"]
    tables["charging_plan"] = (heads + ["Battery before (kWh)", "Battery after (kWh)"], charging)

    tests = results.get("tests") or []
    if tests:
        outcomes = test_outcomes(results, view)
        heads = ["Test", "S1 total cost ({currency}/day)"]
        electric = [s for s in asked if s != "S1"]
        heads += [f"{s} difference (%)" for s in electric] + [f"{s} vehicles" for s in asked]
        heads += (["S5 battery (kWh)"] if "S5" in asked else []) + ["Lowest total cost"]
        cell = lambda key, empty="-": f"{{{key}}}" if key in facts else empty
        words = {"not possible": "infeasible", "no plan found": "no plan"} | {"not reached": "no battery"}
        row = ["Base case", "{S1.total}"]
        row += [cell(f"{s}.total.change") for s in electric] + [
            cell(f"{s}.vehicles") for s in asked
        ]
        row += [cell("S5.battery_kwh")] if "S5" in asked else []
        rows = [row + [OPTION_NAMES[view["cheapest"]]]]
        for i, o in enumerate(outcomes):
            why = {s: words.get(z.get("status"), "-") for s, z in o["test"]["options"].items()}
            row = [f"{{test.{i}.label}}", cell(f"test.{i}.S1.total", why.get("S1", "-"))]
            row += [cell(f"test.{i}.{s}.change", why.get(s, "-")) for s in electric]
            row += [cell(f"test.{i}.{s}.vehicles") for s in asked]
            row += [cell(f"test.{i}.S5.battery_kwh")] if "S5" in asked else []
            rows.append(row + [OPTION_NAMES[o["cheapest"]] if o["cheapest"] else "no plan"])
        tables["tests"] = (heads, rows)
    chart = results.get("map")
    if chart:
        rows = []
        for i, c in enumerate(chart["cells"]):
            at = chart["sizes"].index(c["size"]), chart["distances"].index(c["distance"])
            row = [f"{{map.size.{at[0]}}}", f"{{map.distance.{at[1]}}}", OPTION_NAMES[c["option"]]]
            keys = ("median", "lowest", "highest", "groups_solved", "groups_cheapest", "vehicles")
            for key in keys + ("battery_kwh",):
                row.append(f"{{map.{i}.{key}}}" if f"map.{i}.{key}" in facts else "-")
            rows.append(row)
        heads = ["Delivery points", "Mean distance to the depot (km)", "Option"]
        heads += ["Difference from conventional, median (%)", "Lowest (%)", "Highest (%)"]
        heads += ["Groups with a plan", "Groups with the lowest cost", "Vehicles", "Battery (kWh)"]
        tables["map"] = (heads, rows)
    curve = results.get("battery_curve") or []
    if curve:
        rows = [
            [f"{{curve.{i}.{k}}}" for k in ("battery_kwh", "vehicles", "total")]
            for i in range(len(curve))
        ]
        tables["battery_sizes"] = (
            ["Battery (kWh)", "Vehicles", "Total cost ({currency}/day)"],
            rows,
        )

    count = sum(1 for k in facts if k.startswith("input.") and k.endswith(".label"))
    keys = ("section", "label", "value", "unit", "source")
    rows = [[f"{{input.{i}.{k}}}" for k in keys] for i in range(count)]
    tables["inputs_used"] = (["Sheet", "Input", "Value", "Unit", "Source"], rows)
    rows = [
        [f"{{value.{i}.{k}}}" for k in ("name", "value", "unit", "how")]
        for i in range(len(values or []))
    ]
    tables["calculated_values"] = (["Value", "Result", "Unit", "How it was calculated"], rows)
    rows = [
        [f"{{check.{i}.{k}}}" for k in ("check", "result", "detail")]
        for i in range(len(results.get("checks") or []))
    ]
    tables["checks"] = (["Check", "Result", "Detail"], rows)
    return tables


def comparison_table(day, view, facts, asked):
    """The complete comparison, like Table 7 of the paper."""
    has = lambda key: any(f"{s}.{key}" in facts for s in asked)

    def row(label, key, electric=False):
        """One row with a value for every option."""
        cells = []
        for s in asked:
            empty = f"{s}.{key}" not in facts or electric and s == "S1"
            cells.append("-" if empty else f"{{{s}.{key}}}")
        return [label] + cells

    money = "({currency}/day)"
    plan = ["Result"]
    for s in asked:
        if s in view["solved"]:
            first = view["first"][s]
            plan.append("solved" if first == s else f"same plan as {first}")
        else:
            plan.append(STATUS_WORDS[day[s]["status"]])
    rows = [plan, ["Cost"]]
    for key, label, *_ in COST_PARTS[:-1]:
        name = charger_label(key, label, facts)
        rows.append(row(f"{name} {money}", f"part.{key}", key in ("battery", "chargers")))
    rows += [
        row(f"Operating cost {money}", "operating"),
        row(f"Carbon cost {money}", "carbon"),
        row(f"Total cost {money}", "total"),
        row("Total cost, difference from S1 (%)", "total.change", True),
        row("Operating cost, difference from S1 (%)", "operating.change", True),
        row("Total cost per order ({currency})", "order_total"),
        row("Operating cost per order ({currency})", "order_operating"),
        ["Fleet"],
        row("Vehicles", "vehicles"),
        row("Battery per vehicle (kWh)", "battery_kwh", True),
        row("Chargers", "chargers", True),
        row("Power of one charger (kW)", "charger_kw", True),
        row("Investment ({investment_unit})", "investment"),
        ["Operation"],
        row("Trips", "trips"),
        row("Total distance (km)", "distance"),
        row("Driving time (h)", "driving_h"),
        row("Service time at the stops (h)", "service_h"),
        row("Time at the depot (h)", "depot_h"),
        row("Paid driver time (h)", "paid_h"),
        row("Longest working day (h)", "longest_h"),
        ["Fuel used (L)"] + ["{S1.use}" if s == "S1" else "-" for s in asked],
        row("Energy charged between trips (kWh)", "charged_day_kwh", True),
        row("Energy charged overnight (kWh)", "charged_night_kwh", True),
        row("Electricity drawn from the grid (kWh)", "drawn_kwh", True),
        ["Emissions"],
        row("Emissions (kg CO2e/day)", "co2"),
    ]
    if has("break_even"):
        rows.append(row("Break-even grid factor (kg CO2e/kWh)", "break_even", True))
    if has("usd"):
        k = next(k for k, r in enumerate(rows) if r[0].startswith("Total cost per order"))
        rows.insert(k, row("Total cost (USD/day)", "usd"))
    if not view["carbon"]:
        skip = (
            "Carbon cost",
            "Operating cost",
        )
        rows = [r for r in rows if not r[0].startswith(skip)]
    return ["Metric"] + [OPTION_NAMES[s] for s in asked], rows

# Charts of the report

INK, EDGE, BAND = "#111111", "#555555", "#ededed"
LOADING, CHARGING, SOFT = "#cfcfcf", "#9f3a4d", "#6b6b6b"
OPTION_COLOURS = {
    "S1": "#de8240",
    "S2": "#86bfe3",
    "S3": "#4a9ccf",
    "S4": "#0b4470",
    "S5": "#0072b2",
}
CHART_WIDTH = 6.77  # inches, the width of the text on the page and of a journal page
FIGURE_DPI = 600
ROWS_PER_PAGE = 24  # vehicles in one chart of the day
CHART_STYLE = {
    "font.family": "sans-serif",
    "font.sans-serif": ["Arial", "Helvetica", "Liberation Sans", "DejaVu Sans"],
    "font.size": 8,
    "mathtext.default": "regular",
    "text.color": INK,
    "axes.labelcolor": INK,
    "axes.labelsize": 9,
    "axes.linewidth": 0.7,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "xtick.major.width": 0.7,
    "ytick.major.width": 0.7,
    "hatch.linewidth": 0.6,
    "legend.frameon": False,
    "legend.fontsize": 8,
    "pdf.fonttype": 42,
    "axes.unicode_minus": True,
}


def chart_style():
    """Fonts and lines of all charts, used while a chart is drawn and saved."""
    import logging

    import matplotlib

    logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
    logging.getLogger("matplotlib.backends.backend_pdf").setLevel(logging.ERROR)
    return matplotlib.rc_context(CHART_STYLE)


def new_figure(height):
    """An empty figure with the width of the page."""
    from matplotlib.figure import Figure

    return Figure(figsize=(CHART_WIDTH, height))


def text_width(text, size=8, bold=False):
    """Width of a text in inches."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    figure = Figure(figsize=(1, 1), dpi=100)
    FigureCanvasAgg(figure)
    item = figure.text(0, 0, text, size=size, weight="bold" if bold else "normal")
    return item.get_window_extent().width / 100


def chart_text(text):
    """A text of the user in which a currency sign does not start a formula."""
    return text.replace("$", r"\$")


def dark(colour):
    """True if white text is easier to read on this colour than black text."""
    from matplotlib.colors import to_rgb

    parts = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in to_rgb(colour)]
    light = 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]
    return 1.05 / (light + 0.05) > (light + 0.05) / 0.0558


def axis_unit(largest):
    """Divisor and word for an axis with large costs."""
    if largest >= 2e9:
        return 1e9, "billion "
    return (1e6, "million ") if largest >= 2e6 else (1.0, "")


def set_ticks(axis, low, high, count, scale=1.0):
    """Round tick values between two limits, with labels that fit to the step."""
    from matplotlib.ticker import MaxNLocator

    low, high = low / scale, high / scale
    ticks = MaxNLocator(count, steps=[1, 2, 2.5, 5, 10]).tick_values(low, high)
    ticks = [t for t in ticks if low - 1e-9 <= t <= high + 1e-9]
    step = ticks[1] - ticks[0] if len(ticks) > 1 else 1.0
    digits = next((d for d in range(7) if abs(round(step, d) - step) < 1e-9 * step), 6)
    axis.set_ticks([t * scale for t in ticks], [number_text(t, digits) for t in ticks])


def row_label(view, s):
    """Name of an option in a chart, with the options that have the same plan."""
    return "\n".join(SHORT_NAMES[t] for t in [s] + view["same"].get(s, []))


def chart_options(facts, view, results):
    """Total cost of all options as one bar each."""
    rows = view["shown"]
    lines = [row_label(view, s).count("\n") + 1 for s in rows]
    heights = [0.27 if n == 1 else 0.14 * n + 0.08 for n in lines]
    fig = new_figure(sum(heights) + 0.04)
    left = max(text_width(SHORT_NAMES[s], 9) for s in SHORT_NAMES) + 0.12
    notes, keys = {}, []
    for s in rows:
        if s in view["own"]:
            notes[s] = f"{facts[f'{s}.total'].text} {facts['currency'].text}"
            keys.append(f"{s}.total")
            if s != "S1":
                notes[s] += f"  ({facts[f'{s}.total.change'].text}%)"
                keys.append(f"{s}.total.change")
        else:
            notes[s] = STATUS_WORDS[results["day"][s]["status"]]
    room = CHART_WIDTH - left - max(text_width(chart_text(notes[s])) for s in view["own"]) - 0.15
    ax = fig.add_axes([left / CHART_WIDTH, 0.0, 1 - left / CHART_WIDTH, 1.0])
    ax.set_axis_off()
    largest = max(results["day"][s]["total"] for s in view["solved"])
    y = 0.0
    for s, height in zip(rows, heights):
        middle = y + height / 2
        ax.text(-0.09, middle, row_label(view, s), ha="right", va="center", size=9, linespacing=1.1)
        if s in view["solved"]:
            width = room * results["day"][s]["total"] / largest
            ax.barh(middle, width, 0.17, color=OPTION_COLOURS[s], ec=EDGE, lw=0.5)
            ax.text(width + 0.08, middle, chart_text(notes[s]), va="center")
        else:
            ax.text(0.03, middle, notes[s], va="center", color=SOFT)
        y += height
    ax.axvline(0, color=INK, lw=0.7)
    ax.set(xlim=(0, CHART_WIDTH - left), ylim=(y + 0.02, -0.02))
    return fig, keys


def chart_daily_cost(facts, view, results):
    """Cost groups of every option and the difference from the conventional fleet."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    day, solved = results["day"], view["own"]
    rows = view["shown"] if view["best"] else ["S1"]
    parts = [p for p in COST_PARTS if any(part_cost(day[s], p[0]) for s in solved)]
    largest = max(day[s]["total"] for s in solved)
    unit, word = axis_unit(largest)
    currency = chart_text(facts["currency"].text)
    height = 0.42 * len(rows) + 1.32
    fig = new_figure(height)
    names = max(text_width(SHORT_NAMES[s], 9) for s in SHORT_NAMES)
    left, bottom, top = names + 0.14, 1.02, height - 0.28
    both = bool(view["electric"])
    width = 2.2 if both else CHART_WIDTH - left - 0.25
    a = fig.add_axes(
        [left / CHART_WIDTH, bottom / height, width / CHART_WIDTH, (top - bottom) / height]
    )
    keys = [f"{s}.total" for s in solved]
    value_room = max(text_width(facts[k].text) for k in keys) + 0.12
    a.set_xlim(0, largest * width / (width - value_room))
    b, start = None, left + width + 0.33
    if both:
        size = [start / CHART_WIDTH, bottom / height, (CHART_WIDTH - 0.16 - start) / CHART_WIDTH]
        b = fig.add_axes(size + [(top - bottom) / height])
    ends = [0.0]
    for y, s in enumerate(rows):
        if s not in solved:
            words = STATUS_WORDS[day[s]["status"]]
            a.text(0.03 * a.get_xlim()[1], y, words, va="center", color=SOFT)
            continue
        x = up = down = 0.0
        for key, _, _, colour, hatch in parts:
            look = dict(height=0.58, color=colour, hatch=hatch, edgecolor=EDGE, linewidth=0.5)
            cost = part_cost(day[s], key)
            a.barh(y, cost, left=x, **look)
            x += cost
            d = cost - part_cost(day["S1"], key)
            if s != "S1" and abs(d) > 0.0005 * day["S1"]["total"]:
                b.barh(y, d, left=up if d > 0 else down, **look)
                up, down = (up + d, down) if d > 0 else (up, down + d)
        ends += [up, down]
        a.text(x + 0.05 * largest / width, y, facts[f"{s}.total"].text, va="center")
        if s != "S1":
            net = day[s]["total"] - day["S1"]["total"]
            b.plot(net, y, "D", ms=6, mfc="white", mec=INK, mew=1.3, zorder=5)
            ends.append(net)
    a.set_yticks(range(len(rows)), [row_label(view, s) for s in rows], size=9, linespacing=1.1)
    a.tick_params(axis="y", length=0)
    a.set_xlabel(f"Total cost ({word}{currency}/day)")
    axes = [(a, 0.0, largest, 4)]
    if both:
        low, high = min(ends), max(ends)
        pad = 0.06 * (high - low or 0.2 * largest)
        b.set_xlim(low - pad, high + pad)
        b.set_xlabel(f"Difference from conventional ({word}{currency}/day)")
        b.set_yticks([])
        b.spines["left"].set_visible(False)
        b.axvline(0, color=INK, lw=1, zorder=4)
        b.grid(axis="x", color="#e0e0e0", lw=0.6)
        b.set_axisbelow(True)
        axes.append((b, low - pad, high + pad, 6))
    for ax, low, high, count in axes:
        ax.set_ylim(len(rows) - 0.45, -0.55)
        room = (ax.get_position().width * CHART_WIDTH) / (
            1.45 * 0.062 * len(number_text(high / unit)) + 0.1
        )
        set_ticks(ax.xaxis, low, high, max(2, min(count, int(room))), unit)
    if both:
        fig.text(0.006, 1 - 0.14 / height, "(a)", weight="bold", size=9, va="center")
        fig.text(
            (start - 0.18) / CHART_WIDTH,
            1 - 0.14 / height,
            "(b)",
            weight="bold",
            size=9,
            va="center",
        )
    handles = [
        Patch(fc=c, ec=EDGE, lw=0.5, hatch=h, label=charger_label(k, n, facts))
        for k, n, _, c, h in parts
    ]
    if both:
        net = Line2D([], [], marker="D", ls="", ms=6, mfc="white", mec=INK, mew=1.3)
        net.set_label("Net difference")
        handles.append(net)
    half = (len(handles) + 1) // 2
    order = [z for pair in itertools.zip_longest(handles[:half], handles[half:]) for z in pair if z]
    fig.legend(handles=order, loc="lower center", ncol=half, columnspacing=2.0)
    return fig, keys


def charger_label(key, label, facts):
    """Name of a cost group. Without a demand charge only the chargers are named."""
    return "Chargers" if key == "chargers" and not facts["demand"].value else label


def chart_one_day(facts, inputs, results, groups):
    """Trips, loading, charging and battery level. Groups are pairs of option and vehicles."""
    from matplotlib.patches import Patch, Rectangle

    day = results["day"]
    count = sum(len(vehicles) for _, vehicles in groups)
    pitch = min(0.38, 6.3 / count)
    gap = 0.3 / pitch * 0.38
    height = pitch * (count + gap * (len(groups) - 1)) + 1.05
    left = max(text_width(SHORT_NAMES[s], 9) for s, _ in groups) + 0.42
    fig = new_figure(height)
    wide, bottom = CHART_WIDTH - left - 0.24, 0.80
    ax = fig.add_axes(
        [left / CHART_WIDTH, bottom / height, wide / CHART_WIDTH, (height - bottom - 0.25) / height]
    )
    start, end = inputs["open_h"], inputs["close_h"]
    per_hour, h, row = wide / (end - start), 0.84, 0.84 * pitch
    keys, y, chargers, electric = [], 0.0, False, None
    ax.text(
        -0.13 / wide,
        -0.16 / pitch,
        "Vehicle",
        ha="right",
        va="center",
        transform=ax.get_yaxis_transform(),
    )
    for s, vehicles in groups:
        o, colour = day[s], OPTION_COLOURS[s]
        inside = "white" if dark(colour) else INK
        electric = s if s != "S1" else electric
        ax.text(
            -(left - 0.02) / wide,
            y + 0.5,
            SHORT_NAMES[s],
            va="center",
            size=9,
            transform=ax.get_yaxis_transform(),
        )
        plans = {v["vehicle"]: v for v in o["plan"]}
        for number in vehicles:
            v, base = plans[number], y + 1 - (1 - h) / 2
            ax.text(
                -0.13 / wide,
                base - h / 2,
                str(number),
                ha="right",
                va="center",
                transform=ax.get_yaxis_transform(),
            )
            ax.add_patch(Rectangle((start, base - h), end - start, h, color="#f4f4f4", lw=0))
            events, taken = v.get("charging") or [], []
            for i, t in enumerate(v["trips"], 1):
                a, b = t["leave"], t["back"]
                key = f"{s}.{number}.{i}.km0"
                label = f"{facts[key].text} km" if key in facts else ""
                need, room = text_width(label), (b - a) * per_hour
                if s == "S1":
                    ax.add_patch(Rectangle((a, base - h), b - a, h, fc=colour, ec="white", lw=0.8))
                    if label and need < room - 0.04:
                        ax.text((a + b) / 2, base - h / 2, label, ha="center", va="center")
                        keys.append(key)
                else:
                    full = max(
                        o.get("usable_kwh") or 0, max(z["battery_leave"] for z in v["trips"])
                    )
                    p, q = (h * max(t[k], 0) / full for k in ("battery_leave", "battery_back"))
                    ax.fill([a, a, b, b], [base, base - p, base - q, base], color=colour, lw=0)
                    if label and need < room - 0.09:
                        far = (0.05 + need) / room
                        level = (p + (q - p) * far) * pitch
                        if level > 0.135:
                            spot, shade = base - 0.075 / pitch, inside
                        elif row - p * pitch > 0.135:
                            spot, shade = base - p - 0.075 / pitch, INK
                        else:
                            continue
                        ax.text(a + 0.05 / per_hour, spot, label, va="center", color=shade)
                        keys.append(key)
                        taken.append((spot, a + (0.1 + need) / per_hour, b))
                busy = [
                    c for c in events if c["from"] < a - 1e-6 and c["to"] > t["load_from"] + 1e-6
                ]
                first = (
                    max([t["load_from"]] + [a - inputs["load_min"] / 60])
                    if busy
                    else t["load_from"]
                )
                ax.add_patch(
                    Rectangle(
                        (first, base - h), a - first, h, fc=LOADING, ec="#8f8f8f", lw=0.6, zorder=3
                    )
                )
            for i, c in enumerate(events, 1):
                chargers = True
                after = min(
                    (t["leave"] for t in v["trips"] if t["leave"] > c["from"]), default=c["to"]
                )
                loading = max(c["from"], after - inputs["load_min"] / 60)
                alone = max(min(c["to"], loading) - c["from"], 0)
                if (
                    c["to"] < after - 0.02
                ):  # shorter than loading, so the end of loading stays visible
                    alone = c["to"] - c["from"]
                ax.add_patch(
                    Rectangle((c["from"], base - h), alone, h, color=CHARGING, lw=0, zorder=4)
                )
                if c["to"] > loading and c["to"] >= after - 0.02:
                    ax.add_patch(
                        Rectangle(
                            (loading, base - h / 2),
                            c["to"] - loading,
                            h / 2,
                            color=CHARGING,
                            lw=0,
                            zorder=4,
                        )
                    )
                key = f"{s}.{number}.charge.{i}.kwh"
                label = f"{facts[key].text} kWh"
                before = [t for t in v["trips"] if t["back"] <= c["from"] + 1e-6]
                if not before:
                    continue
                t, need = before[-1], text_width(label)
                x = (c["from"] - t["leave"]) * per_hour - need - 0.05
                if x > 0.05:
                    level = t["battery_leave"] + (t["battery_back"] - t["battery_leave"]) * x / (
                        (t["back"] - t["leave"]) * per_hour
                    )
                    spot, begin = base - h + 0.075 / pitch, t["leave"] + x / per_hour
                    clear = all(
                        abs(spot - z[0]) * pitch > 0.12 or begin > z[1] or c["from"] > z[2] + 0.01
                        for z in taken
                    )
                    if clear and row * (1 - level / full) > 0.15:
                        ax.text(
                            c["from"] - 0.05 / per_hour,
                            spot,
                            label,
                            color=CHARGING,
                            ha="right",
                            va="center",
                        )
                        keys.append(key)
            y += 1
        y += gap
    ax.set(xlim=(start, end), ylim=(y - gap, 0), xlabel="Time of day")
    span = end - start
    step = 1 if span <= 12.5 else 2 if span <= 20 else 3
    hours = list(range(math.ceil(start - 1e-6), math.floor(end + 1e-6) + 1, step))
    ax.set_xticks(hours, [clock_end(t) for t in hours])
    ax.set_yticks([])
    ax.spines["left"].set_visible(False)
    handles = []
    if any(s == "S1" for s, _ in groups):
        handles.append(Patch(fc=OPTION_COLOURS["S1"], label="Conventional trip"))
    if electric:
        handles.append(
            Patch(fc=OPTION_COLOURS[electric], label="Electric trip, height indicates battery level")
        )
    handles.append(Patch(fc=LOADING, ec="#8f8f8f", label="Loading"))
    if chargers:
        handles.append(Patch(fc=CHARGING, label="Charging"))
    fig.legend(handles=handles, loc="lower center", ncol=4, columnspacing=2.2)
    about = ("one_day_charging" if chargers else "one_day") if electric else "one_day_conventional"
    fig.set_label(about)
    return fig, keys


def chart_break_even(facts, view, inputs, results):
    """Emissions of both fleets at different grid emission factors."""
    best, day = view["best"], results["day"]
    flat, power = day["S1"]["co2"], day[best].get("drawn_kwh") or 0
    if not flat or not power or results.get("break_even", {}).get(best) is None:
        return None
    cross = flat / power
    factors = [inputs["grid"]] + list(inputs.get("grid_other") or [])
    right = 1.12 * max(1.3 * cross, max(factors))
    height = 3.15
    fig = new_figure(height)
    ax = fig.add_axes([0.095, 0.62 / height, 0.885, (height - 1.16) / height])
    ax.set(xlim=(0, right), ylim=(0, 1.12 * max(flat, power * right)))
    if len(factors) > 1:
        ax.axvspan(min(factors), max(factors), color=BAND, lw=0)
    taken, keys = [], []
    for i in sorted(range(len(factors)), key=lambda i: factors[i]):
        ax.axvline(factors[i], color="#8a8a8a", lw=0.8, ls=(0, (2, 2)), zorder=1)
        text = ("Base case " if i == 0 else "") + facts[f"grid.{i}"].text
        half, at = text_width(text) / 2, factors[i] / right * 0.885 * CHART_WIDTH
        at = min(max(at, half - 0.1), 0.885 * CHART_WIDTH - half + 0.1)
        level = 0
        while any(level == z[2] and at - half < z[1] + 0.06 for z in taken):
            level += 1
        taken.append((at - half, at + half, level))
        if level < 3:
            ax.text(
                at / (0.885 * CHART_WIDTH),
                1.045 + 0.075 * level,
                text,
                ha="center",
                va="center",
                color="#444444",
                transform=ax.transAxes,
            )
            keys.append(f"grid.{i}")
    ax.plot([0, right], [flat, flat], color=OPTION_COLOURS["S1"], lw=2.2)
    ax.plot([0, right], [0, power * right], color=OPTION_COLOURS[best], lw=2.2)
    ax.plot(cross, flat, "D", ms=6.5, mfc="white", mec=INK, mew=1.4, zorder=5)
    top, inch = ax.get_ylim()[1], right / (0.885 * CHART_WIDTH)  # data units of one inch
    line = 0.11 * top / (height - 1.16)

    def clear(x, width):
        """True if no vertical line of a grid factor runs through a text."""
        return not any(x - 0.04 * inch < g < x + width + 0.04 * inch for g in factors)

    def place(text, spots, colour):
        """Write a text at the first free spot, or at the first spot if none is free."""
        width = text_width(text) * inch
        spots = [(x, y) for x, y in spots if x > 0 and x + width < right] or spots[:1]
        x, y = next((z for z in spots if clear(z[0], width)), spots[0])
        ax.text(x, y, text, color=colour, va="center")

    wide = text_width("Conventional fleet") * inch
    left = [0.08 * inch + i * 0.1 * inch for i in range(60)]
    spots = [(x, flat + 1.2 * line) for x in left if x + wide < cross - 0.15 * inch]
    spots += [
        (right - wide - x, flat - 1.2 * line) for x in left if right - wide - x > cross + 1.4 * inch
    ]
    place("Conventional fleet", spots or [(right - wide - left[0], flat - 1.2 * line)], "#a34700")
    label = f"Break-even {facts[f'{best}.break_even'].text}"
    wide = text_width(label) * inch
    spots = [
        (cross + 0.08 * inch, flat - 1.2 * line),
        (cross - wide - 0.1 * inch, flat + 1.4 * line),
    ]
    place(label, spots, INK)
    keys.append(f"{best}.break_even")
    wide = text_width(FLEET_NAMES[best]) * inch
    steps = sorted((cross * i / 40 for i in range(4, 60)), key=lambda x: abs(x - 0.5 * cross))
    spots = [(x + 0.18 * inch, power * x - 0.5 * line) for x in steps]
    spots = [z for z in spots if 0.7 * line < z[1] < flat - 2.6 * line]
    place(FLEET_NAMES[best], spots or [(0.6 * cross, 0.7 * line)], "#005a8c")
    ax.set(
        xlabel="Grid emission factor (kg CO$_2$e/kWh)", ylabel="Fleet emissions (kg CO$_2$e/day)"
    )
    set_ticks(ax.xaxis, 0, right, 8)
    set_ticks(ax.yaxis, 0, top, 5)
    return fig, keys


def chart_tests(facts, view, results):
    """Difference in total cost for the day and for every test."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    outcomes, best = test_outcomes(results, view), view["best"]
    works = [o["electric"] for o in outcomes if o["electric"]]
    if not outcomes or not works and not best:
        return None
    best = best or max(SIMPLEST_FIRST, key=works.count)
    heads = {"service": "Service time per stop", "energy": "Energy use", "prices": "Purchase prices"}
    rows = [("head", "Reference", None), ("day", "Base case", None)]
    group = None
    for i, o in enumerate(outcomes):
        if o["test"]["group"] != group:
            group = o["test"]["group"]
            rows.append(("head", heads.get(group, "Other tests"), None))
        rows.append(("test", facts[f"test.{i}.label"].text, i))
    places, y = [], 0.0
    for kind, _, _ in rows:
        places.append(y + (0.10 if kind == "head" and y else 0))
        y = places[-1] + (0.20 if kind == "head" else 0.235)
    height = y + 1.0
    fig = new_figure(height)
    names = max(text_width(r[1]) for r in rows) + 0.2
    left, last = min(names, 2.6), 1.5
    wide = CHART_WIDTH - left - last
    ax = fig.add_axes([left / CHART_WIDTH, 0.74 / height, wide / CHART_WIDTH, (y + 0.05) / height])
    side = ax.get_yaxis_transform()
    values, marks, keys, others, empty, rivals = [0.0], [], [], set(), [], {}
    short = {"no plan found": "no plan found", "not reached": "no battery is large enough"}
    for (kind, label, i), at in zip(rows, places):
        middle = at + 0.11
        if kind == "head":
            ax.text(-left / wide, middle, label, weight="bold", va="center", transform=side)
            continue
        ax.text(-(left - 0.12) / wide, middle, chart_text(label), va="center", transform=side)
        if kind == "day":
            key, rival, options = f"{best}.total.change", None, results["day"]
            fleet, cheapest = view["verdict"], view["cheapest"]
        else:
            o = outcomes[i]
            options, fleet, cheapest = o["test"]["options"], o["fleet"], o["cheapest"]
            key = f"test.{i}.{best}.change"
            rival = o["electric"] if o["electric"] not in (None, best) else None
        words = SHORT_NAMES[cheapest] if cheapest else "Infeasible"
        same = fleet == view["verdict"] and (fleet == "same" or cheapest == view["cheapest"])
        ax.text(
            1 + 0.12 / wide,
            middle,
            "Similar cost" if fleet == "same" else words,
            va="center",
            transform=side,
            weight="normal" if same else "bold",
        )
        if key in facts:
            values.append(facts[key].value)
            marks.append((middle, facts[key]))
            keys.append(key)
        else:
            one = options.get("S1", {}).get("status")
            words = short.get(options.get(best, {}).get("status"), "infeasible")
            if one != "solved" and options.get(best, {}).get("status") == "solved":
                words = f"conventional {short.get(one, 'infeasible')}"
            empty.append([middle, words, 0.0])
        if rival and f"test.{i}.{rival}.change" in facts:
            change = facts[f"test.{i}.{rival}.change"].value
            if key not in facts:
                empty[-1][2] = change
            values.append(change)
            others.add(rival)
            ax.plot(change, middle, "D", ms=5, mfc="white", mec=INK, mew=1.1, zorder=5)
            rivals[middle] = change
    low, high = min(values), max(values)
    if high - low < 2:  # very small differences must not look large
        low, high = low - 1, high + 1
    span = high - low
    label_room = 0.42 / wide
    share = 1 - 2 * label_room - 0.04
    ax.set_xlim(
        low - span * label_room / share - 0.02 * span,
        high + span * label_room / share + 0.02 * span,
    )
    limits = ax.get_xlim()
    for middle, words, change in empty:  # on the side with more room, behind another mark
        right = limits[1] - max(change, 0) > min(change, 0) - limits[0]
        start = max(change, 0) if right else min(change, 0)
        ax.annotate(
            words,
            (start, middle),
            xytext=((8 if change and start else 4) * (1 if right else -1), 0),
            textcoords="offset points",
            ha="left" if right else "right",
            va="center",
            color=SOFT,
            zorder=6,
        )
    for middle, fact in marks:
        value = fact.value
        ax.barh(middle, value, 0.15, color=OPTION_COLOURS[best], ec=EDGE, lw=0.5, zorder=3)
        diamond = rivals.get(middle, 0.0)  # the number stands behind a diamond on the same side
        near = diamond * value > 0 and abs(diamond) > abs(value) - 0.03 * span
        end = max(value, diamond, key=abs) if near else value
        ax.annotate(
            fact.text,
            (end, middle),
            xytext=((8 if near else 4) * (1 if value >= 0 else -1), 0),
            textcoords="offset points",
            ha="left" if value >= 0 else "right",
            va="center",
            zorder=6,
        )
    ax.text(1 + 0.12 / wide, -0.09, "Lowest cost", weight="bold", va="center", transform=side)
    ax.axvline(0, color=INK, lw=1, zorder=4)
    ax.grid(axis="x", color="#e0e0e0", lw=0.6)
    ax.set_axisbelow(True)
    ax.set_ylim(y + 0.03, -0.02)
    ax.set_yticks([])
    ax.spines["left"].set_visible(False)
    ax.set_xlabel("Difference in total cost from the conventional fleet (%)")
    set_ticks(ax.xaxis, limits[0], limits[1], 6)
    handles = [Patch(fc=OPTION_COLOURS[best], ec=EDGE, lw=0.5, label=FLEET_NAMES[best])]
    if others:
        rival = Line2D([], [], marker="D", ls="", ms=5, mfc="white", mec=INK, mew=1.1)
        rival.set_label("Electric option with the lowest cost, if different")
        handles.append(rival)
    fig.legend(handles=handles, loc="lower center", ncol=2, columnspacing=2.2)
    return fig, keys


def chart_map(facts, results):
    """Difference in total cost by order volume and distance, one panel for each option."""
    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import LinearSegmentedColormap, Normalize
    from matplotlib.patches import Patch, Rectangle

    chart = results.get("map")
    if not chart or all(c.get("median") is None for c in chart["cells"]):
        return None
    sizes, distances = chart["sizes"], chart["distances"]
    options = [s for s in OPTIONS if any(c["option"] == s for c in chart["cells"])]
    lowest = map_outcomes(results)
    scale = LinearSegmentedColormap.from_list("cost", ["#1f6fb2", "#ffffff", "#d0691a"])
    norm = Normalize(-20, 20)
    across = 4 if len(distances) <= 4 else 2 if len(distances) <= 9 else 1
    across = min(across, len(options))
    title_room = max(text_width(SHORT_NAMES[s], 9) for s in options) + 0.27
    lines = -(-len(options) // across)
    left, gap, cell = 0.62, 0.14, 0.33
    wide = (CHART_WIDTH - left - 0.05 - gap * (across - 1)) / across
    wide = min(wide, max(0.62 * len(distances), title_room))
    panel = cell * len(sizes)
    height = lines * (panel + 0.52) + 0.80
    fig = new_figure(height)
    index = {(c["option"], c["size"], c["distance"]): i for i, c in enumerate(chart["cells"])}
    keys, empty, limits = [], False, [0.0]
    for k, s in enumerate(options):
        line, column = divmod(k, across)
        x = left + column * (wide + gap)
        bottom = height - (line + 1) * (panel + 0.52) + 0.24
        ax = fig.add_axes([x / CHART_WIDTH, bottom / height, wide / CHART_WIDTH, panel / height])
        for i, size in enumerate(sizes):
            for j, distance in enumerate(distances):
                n = index.get((s, size, distance))
                value = chart["cells"][n]["median"] if n is not None else None
                if value is None:
                    empty = True
                    ax.add_patch(Rectangle((j - 0.475, i - 0.475), 0.95, 0.95, fc="#e6e6e6", lw=0))
                    ax.text(j, i, "none", ha="center", va="center", color="#555555")
                    continue
                limits.append(value)
                colour = scale(norm(value))
                ax.add_patch(Rectangle((j - 0.475, i - 0.475), 0.95, 0.95, fc=colour, lw=0))
                key = f"map.{n}.median"
                text = facts[key].text if abs(value) < 99.95 else signed_text(value, 0)
                ax.text(
                    j, i, text, ha="center", va="center", color="white" if dark(colour) else INK
                )
                if abs(value) < 99.95:
                    keys.append(key)
                if lowest[size, distance][0] == s:
                    ax.add_patch(
                        Rectangle(
                            (j - 0.46, i - 0.46), 0.92, 0.92, fill=False, ec=INK, lw=1.6, zorder=5
                        )
                    )
        ax.set(xlim=(-0.5, len(distances) - 0.5), ylim=(len(sizes) - 0.5, -0.5))
        ax.set_xticks(
            range(len(distances)), [facts[f"map.distance.{j}"].text for j in range(len(distances))]
        )
        labels = [facts[f"map.size.{i}"].text for i in range(len(sizes))] if column == 0 else []
        ax.set_yticks(range(len(sizes)) if column == 0 else [], labels)
        ax.tick_params(length=0)
        ax.spines[:].set_visible(False)
        title = SHORT_NAMES[s]
        if len(options) > 1:
            fig.text(
                x / CHART_WIDTH,
                (bottom + panel + 0.09) / height,
                f"({'abcd'[k]})",
                weight="bold",
                size=9,
            )
            x += 0.24
        fig.text(x / CHART_WIDTH, (bottom + panel + 0.09) / height, title, size=9)
        if column == 0:
            fig.text(
                0.13 / CHART_WIDTH,
                (bottom + panel / 2) / height,
                "Delivery points",
                rotation=90,
                size=9,
                ha="center",
                va="center",
            )
    middle = left + (across * (wide + gap) - gap) / 2
    middle = max(middle, left + 1.0)
    fig.text(
        middle / CHART_WIDTH,
        0.66 / height,
        "Mean distance to the depot (km)",
        ha="center",
        va="center",
        size=9,
    )
    fig.text(
        0.13 / CHART_WIDTH,
        0.24 / height,
        "Difference in total cost\nfrom conventional (%)",
        linespacing=1.15,
        va="center",
    )
    ends = {
        (False, False): "neither",
        (True, False): "min",
        (False, True): "max",
        (True, True): "both",
    }
    bar = fig.add_axes([1.62 / CHART_WIDTH, 0.26 / height, 2.05 / CHART_WIDTH, 0.10 / height])
    extend = ends[min(limits) < -20, max(limits) > 20]
    colours = fig.colorbar(
        ScalarMappable(norm, scale), cax=bar, orientation="horizontal", extend=extend
    )
    colours.set_ticks(
        [-20, -10, 0, 10, 20], labels=[signed_text(v, 0) for v in (-20, -10, 0, 10, 20)]
    )
    bar.tick_params(length=2, pad=1.5)
    handles = [Patch(fill=False, ec=INK, lw=1.6, label="Lowest total cost")]
    if empty:
        handles.append(Patch(fc="#e6e6e6", label="none, too few plans"))
    fig.legend(
        handles=handles,
        loc="center left",
        bbox_to_anchor=(3.95 / CHART_WIDTH, 0.25 / height),
        ncol=2,
        handlelength=1.2,
        handleheight=1.2,
        columnspacing=1.4,
    )
    fig.set_label("map_none" if empty else "map")
    return fig, keys


def chart_battery_size(facts, view, results):
    """Number of vehicles and total cost for every tested battery size."""
    from matplotlib.lines import Line2D

    curve = sorted(results.get("battery_curve") or [], key=lambda c: c["battery_kwh"])
    if len(curve) < 2:
        return None
    x = [c["battery_kwh"] for c in curve]
    largest = max(c["total"] for c in curve)
    unit, word = axis_unit(largest)
    height = 2.75
    fig = new_figure(height)
    left = 0.95
    rects = [(1.86, 0.70), (0.72, 0.98)]
    a, b = (
        fig.add_axes(
            [left / CHART_WIDTH, y / height, (CHART_WIDTH - left - 0.2) / CHART_WIDTH, h / height]
        )
        for y, h in rects
    )
    colour = OPTION_COLOURS["S5"]
    vehicles = [c["vehicles"] for c in curve]
    a.vlines(x, 0, vehicles, color="#b9b9b9", lw=1)
    a.plot(x, vehicles, "o", ms=5, color=INK)
    a.set_ylim(0, max(vehicles) * 1.18 + 0.2)
    step = max(1, math.ceil(max(vehicles) / 4))
    ticks = list(range(0, max(vehicles) + 1, step))
    a.set_yticks(ticks, [number_text(t) for t in ticks])
    a.set_ylabel("Vehicles")
    costs = [c["total"] / unit for c in curve]
    b.plot(x, costs, "-o", ms=4, lw=1.8, color=colour)
    middle = (max(costs) + min(costs)) / 2  # a very small difference must not look large
    room = 0.65 * max(max(costs) - min(costs), 0.05 * max(costs))
    b.set_ylim(middle - room, middle + room)
    set_ticks(b.yaxis, *b.get_ylim(), 4)
    currency = chart_text(facts["currency"].text)
    b.set_ylabel(f"Total cost\n({word}{currency}/day)")
    b.set_xlabel("Battery per vehicle (kWh)")
    span = x[-1] - x[0]
    for ax in (a, b):
        ax.set_xlim(x[0] - 0.05 * span, x[-1] + 0.05 * span)
        ax.grid(color="#e8e8e8", lw=0.6)
        ax.set_axisbelow(True)
        set_ticks(ax.xaxis, *ax.get_xlim(), 8)
    a.tick_params(labelbottom=False)
    handles = [
        Line2D([], [], marker="o", ls="", ms=5, color=INK, label="Vehicles required"),
        Line2D([], [], marker="o", ms=4, lw=1.8, color=colour, label="Total cost"),
    ]
    chosen = results["day"].get("S5", {})
    if "S5" in view["solved"]:
        near = min(range(len(x)), key=lambda i: abs(x[i] - chosen["battery_kwh"]))
        if abs(x[near] - chosen["battery_kwh"]) < 0.05:
            b.plot(x[near], costs[near], "D", ms=7, mfc="white", mec=INK, mew=1.4, zorder=5)
            mark = Line2D([], [], marker="D", ls="", ms=6.5, mfc="white", mec=INK, mew=1.4)
            mark.set_label("Selected larger battery")
            handles.append(mark)
    fig.legend(handles=handles, loc="lower center", ncol=3, columnspacing=2.2)
    return fig, []


def chart_problems(fig):
    """Texts of a chart that leave the figure, and pairs of texts that overlap."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.text import Text

    FigureCanvasAgg(fig)
    fig.canvas.draw()
    width, height = fig.canvas.get_width_height()
    boxes = []
    for item in fig.findobj(Text):
        text = item.get_text().strip()
        if text and item.get_visible() and (item.axes is None or item.axes.get_visible()):
            box = item.get_window_extent()
            if box.width and box.height:
                boxes.append((text, box))
    outside = [
        text for text, b in boxes if b.x0 < -1 or b.y0 < -1 or b.x1 > width + 1 or b.y1 > height + 1
    ]
    pairs = []
    for (one, a), (two, b) in itertools.combinations(boxes, 2):
        across = min(a.x1, b.x1) - max(a.x0, b.x0)
        up = min(a.y1, b.y1) - max(a.y0, b.y0)
        if across > 1 and up > 2:
            pairs.append((one, two))
    return outside, pairs


def rounded_results(results, facts):
    """Results with every number rounded as in the report.

    The lines of a chart keep all digits. With distances from Google Maps the charts are drawn
    from these rounded results, so no single distance can be calculated from a figure.
    """
    cost = facts["S1.total"].digits
    places = {key: cost for key, *_ in COST_PARTS} | {"total": cost, "operating": cost}
    places["co2"] = facts["S1.co2"].digits

    def rounded(value, key):
        """One value, or all values of a list or dictionary."""
        if isinstance(value, dict):
            return {k: rounded(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [rounded(v, key) for v in value]
        if not isinstance(value, float):
            return value
        if key in ("load_from", "leave", "back", "from", "to"):
            return round(60 * value) / 60
        return round(value, places.get(key, 1))

    kept = {k: results[k] for k in results if k not in ("day", "tests", "map", "battery_curve")}
    new = kept | {k: rounded(results[k], k) for k in results if k not in kept}
    for s, option in new["day"].items():
        for v in option.get("plan") or []:
            blur_vehicle(v, option.get("usable_kwh") if s != "S1" else None)
    return new


def blur_vehicle(v, usable):
    """Draw a trip with one stop roughly, to a quarter of an hour and a tenth of the battery."""
    trips = v["trips"]
    single = [t for t in trips if one_stop(t)]
    for t in single:
        later = [z["leave"] for z in trips if z["leave"] > t["leave"]]
        old, t["back"] = t["back"], min([max(round(4 * t["back"]), 4 * t["leave"] + 1) / 4] + later)
        for z, key in [(z, "load_from") for z in trips] + [(z, "from") for z in v["charging"]]:
            if abs(z[key] - old) < 1e-6:
                z[key] = t["back"]
    if single and usable:
        for t in trips:
            for key in ("battery_leave", "battery_back"):
                t[key] = round(10 * t[key] / usable) * usable / 10


def draw_charts(facts, view, inputs, results, say):
    """Draw every chart that has results."""
    best, day = view["best"], results["day"]
    charts = {}
    if best:
        charts["options"] = chart_options(facts, view, results)
    charts["daily_cost"] = chart_daily_cost(facts, view, results)
    order = [s for s in (best, "S1") if s]
    first = [(s, [v["vehicle"] for v in day[s]["plan"][:12]]) for s in order]
    charts["one_day"] = chart_one_day(facts, inputs, results, first)
    more = [(s, v["vehicle"]) for s in order for v in day[s]["plan"][12:]]
    for n in range(0, len(more), ROWS_PER_PAGE):
        part = more[n : n + ROWS_PER_PAGE]
        groups = [
            (s, [v for t, v in part if t == s]) for s in order if any(t == s for t, _ in part)
        ]
        name = f"one_day_part_{n // ROWS_PER_PAGE + 2}"
        charts[name] = chart_one_day(facts, inputs, results, groups)
    charts["battery_size"] = chart_battery_size(facts, view, results)
    if best:
        charts["break_even"] = chart_break_even(facts, view, inputs, results)
    charts["tests"] = chart_tests(facts, view, results)
    charts["map"] = chart_map(facts, results)
    for name in [n for n, c in charts.items() if c is None]:
        say(f"chart {name} left out, no results for it")
        del charts[name]
    return charts


def save_charts(charts, folder):
    """Save every chart as PDF and PNG and return the PDF pages for the report."""
    folder.mkdir(parents=True, exist_ok=True)
    pages = {}
    for name, (fig, keys) in charts.items():
        outside, pairs = chart_problems(fig)
        buffer = io.BytesIO()
        fig.savefig(
            buffer, format="pdf", metadata={"CreationDate": None, "Creator": "Depot fleet tool"}
        )
        (folder / f"{name}.pdf").write_bytes(buffer.getvalue())
        fig.savefig(
            folder / f"{name}.png", dpi=FIGURE_DPI, metadata={"Software": "Depot fleet tool"}
        )
        pages[name] = {
            "pdf": buffer.getvalue(),
            "width": fig.get_figwidth() * 72,
            "height": fig.get_figheight() * 72,
            "keys": keys,
            "about": fig.get_label(),
            "outside": outside,
            "pairs": pairs,
        }
    return pages

# Pages of the report

PAGE_WIDTH, PAGE_HEIGHT = 595.28, 841.89  # A4 in points
PAGE_LEFT = (PAGE_WIDTH - 72 * CHART_WIDTH) / 2
PAGE_RIGHT = PAGE_WIDTH - PAGE_LEFT
BODY_BOTTOM = 86.0  # above the small line for researchers
LAST_LINE = 60.0  # lowest text on pages without this line
RULE, FAINT = "#9a9a9a", "#dedede"


class ReportPages:
    """Places texts, tables and charts on A4 pages and remembers where everything was placed."""

    def __init__(self, facts, charts, target):
        from reportlab.pdfgen.canvas import Canvas

        self.facts, self.charts, self.placed = facts, charts, []
        self.fonts, self.show = report_fonts(facts)
        self.canvas = Canvas(target, pagesize=(PAGE_WIDTH, PAGE_HEIGHT), lang="en-GB")
        self.canvas.setTitle(REPORT_TITLE)
        self.canvas.setAuthor("Depot fleet tool")
        self.canvas.setCreator("Depot fleet tool")
        self.canvas.setSubject("Cost and emissions of conventional and electric delivery fleets")
        self.page, self.y, self.main, self.bottom = 0, 0.0, "", BODY_BOTTOM

    def width(self, text, size, bold=False):
        """Width of a text in points. The 2 of CO2 is set lower and smaller."""
        from reportlab.pdfbase.pdfmetrics import stringWidth

        font, total = self.fonts[bold], 0.0
        for run, low in split_runs(text):
            total += stringWidth(run, font, 0.7 * size if low else size)
        return total

    def draw(self, x, y, text, size, bold=False, colour=INK):
        """Draw one line of text that is ready to be shown."""
        item = self.canvas.beginText(x, y)
        item.setFillColor(colour)
        for run, low in split_runs(text):
            item.setFont(self.fonts[bold], 0.7 * size if low else size)
            item.setRise(-0.16 * size if low else 0)
            item.textOut(run)
        self.canvas.drawText(item)

    def remember(self, template, x, y, width, height):
        """Note the text and its box for the check of the finished report."""
        box = (x, y, x + width, y + height)
        self.placed.append({"page": self.page, "template": template, "chart": None, "box": box})

    def line(self, template, x, y, size=9, bold=False, colour=INK, align="left"):
        """One line of text at a fixed place. Returns its width."""
        text = self.show(self.facts.fill(template))
        width = self.width(text, size, bold)
        x -= {"left": 0, "right": width, "center": width / 2}[align]
        self.draw(x, y, text, size, bold, colour)
        self.remember(template, x, y - 0.22 * size, width, 0.95 * size)
        return width

    def wrap(self, text, size, width, bold=False, first=0.0):
        """Break a text into lines. Words that are too long are broken as well."""
        if "\n" in text:
            return [row for part in text.split("\n") for row in self.wrap(part, size, width, bold)]
        lines, now, room = [], "", width - first
        for word in text.split(" "):
            trial = f"{now} {word}" if now else word
            if self.width(trial, size, bold) <= room:
                now = trial
                continue
            if now:
                lines.append(now)
                now, room = "", width
            elif not lines and first:
                lines.append("")
                room = width
            while len(word) > 1 and self.width(word, size, bold) > room:
                cut = len(word) - 1
                while cut > 1 and self.width(word[:cut], size, bold) > room:
                    cut -= 1
                lines.append(word[:cut])
                word, room = word[cut:], width
            now = word
        return lines + [now]

    def paragraph(self, template, size=9, colour=INK, lead="", x=None, top=None, after=6):
        """A text over the width of the page, with a bold beginning if there is a lead.

        With a top it is placed there and the rest of the page stays as it is.
        """
        x = PAGE_LEFT if x is None else x
        width, bold = PAGE_RIGHT - x, False
        step, text = 1.36 * size, self.show(self.facts.fill(template))
        head = self.show(self.facts.fill(lead))
        first = self.width(head + " ", size, True) if lead else 0.0
        lines = self.wrap(text, size, width, bold, first)
        fixed = top is not None
        if not fixed:
            self.room(step * len(lines))
            top = self.y
        if lead:
            self.draw(x, top - size, head, size, True, colour)
            self.remember(lead, x, top - 1.22 * size, first - 1, 0.95 * size)
        for i, row in enumerate(lines):
            self.draw(x + (first if i == 0 else 0), top - size - i * step, row, size, bold, colour)
        low = top - size - (len(lines) - 1) * step - 0.22 * size
        start = x + first if lead and len(lines) == 1 else x
        wide = max(self.width(row, size, bold) for row in lines)
        self.remember(
            template,
            start,
            low,
            wide,
            top - low - (step if lead and len(lines) > 1 else 0.27 * size),
        )
        if not fixed:
            self.y = top - step * len(lines) - after

    def heading(self, template, need=60.0):
        """A small heading inside a page, kept together with what follows."""
        self.room(need)
        self.y -= 4
        self.line(template, PAGE_LEFT, self.y - 10.5, 10.5, True)
        self.y -= 20

    def warning(self, template):
        """A sentence the reader must not miss, marked with a line at its side."""
        lines = self.wrap(self.show(self.facts.fill(template)), 9, 72 * CHART_WIDTH - 10, False, 60)
        height = 1.36 * 9 * len(lines)
        self.room(height + 8)
        self.canvas.setStrokeColor(CHARGING)
        self.canvas.setLineWidth(1.6)
        self.canvas.line(PAGE_LEFT + 1, self.y - 1, PAGE_LEFT + 1, self.y - height - 1)
        self.paragraph(template, 9, lead="Note.", x=PAGE_LEFT + 10, after=8)

    def room(self, height):
        """Start a new page if the height does not fit on this one."""
        if height > PAGE_HEIGHT - 110 - BODY_BOTTOM:
            raise ToolError(
                "The report cannot be written. One text or table row is longer than a page."
            )
        if self.y - height < self.bottom:
            self.next_page()

    def start_page(self):
        """An empty page with its small header and footer."""
        if self.page:
            self.canvas.showPage()
        self.page += 1
        self.line("{name}, {orders} at {stops}", PAGE_LEFT, PAGE_HEIGHT - 38, 7.5, colour=SOFT)
        self.line("{date}", PAGE_RIGHT, PAGE_HEIGHT - 38, 7.5, colour=SOFT, align="right")
        self.line("{source}", PAGE_LEFT, 38, 7, colour=SOFT)
        self.line(f"Page~{self.page}", PAGE_RIGHT, 38, 7, colour=SOFT, align="right")

    def next_page(self):
        """Continue on a new page under the same main title."""
        self.start_page()
        self.bottom = LAST_LINE
        self.line(f"{self.main} (continued)", PAGE_LEFT, PAGE_HEIGHT - 66, 11, True, SOFT)
        self.y = PAGE_HEIGHT - 84

    def new_page(self, main, second=None, small=(), technical=None):
        """A page with its heading, its main result, small lines and the line for researchers."""
        self.start_page()
        self.main, self.bottom = main, BODY_BOTTOM if technical else LAST_LINE
        self.canvas.bookmarkPage(f"page{self.page}")
        self.canvas.addOutlineEntry(main, f"page{self.page}")
        top = PAGE_HEIGHT - 72
        if self.page == 1:
            self.line(REPORT_TITLE, PAGE_LEFT, top - 6, 21, True)
            self.line(REPORT_SUBTITLE, PAGE_LEFT, top - 24, 11, colour="#333333")
            self.canvas.setStrokeColor(RULE)
            self.canvas.setLineWidth(0.7)
            self.canvas.line(PAGE_LEFT, top - 34, PAGE_RIGHT, top - 34)
            top -= 58
        self.line(main, PAGE_LEFT, top, 16, True)
        self.y = top - 10
        if second:
            self.y -= 2
            self.paragraph(second, 12, "#333333", after=6)
        for text in small:
            if text == CHECK_FAILED:
                self.warning(text)
            else:
                self.paragraph(text, 9.5, "#333333", after=2)
        self.y -= 10
        if technical:
            self.paragraph(technical, 7, SOFT, top=79.0)

    def chart(self, name, after=8):
        """Reserve the place of a chart. It is put there when all pages are ready."""
        chart = self.charts[name]
        self.room(chart["height"] + 26)
        self.y -= chart["height"]
        box = (PAGE_LEFT, self.y, PAGE_LEFT + chart["width"], self.y + chart["height"])
        self.placed.append({"page": self.page, "template": None, "chart": name, "box": box})
        self.y -= after

    def how_to_read(self, name, lead="Interpretation."):
        """The fixed description below a chart."""
        self.paragraph(HOW_TO_READ[name], 8.5, "#444444", lead=lead)

    def day_chart(self, name):
        """A chart of the day with the description that fits to its fleets."""
        self.chart(name)
        self.how_to_read(self.charts[name]["about"])

    def table(
        self,
        heads,
        rows,
        widths,
        align=None,
        size=8,
        marks=None,
        title=None,
        after=12,
        strong=(),
        total=None,
    ):
        """A table that continues on the next page with its heading repeated.

        A row with one cell is a small heading inside the table. Marks are colours below the
        headings of the options. Rows whose first cell is in strong are bold.
        """
        total = total or 72 * CHART_WIDTH
        widths = [w * total / sum(widths) for w in widths]
        align = align or "l" + "r" * (len(heads) - 1)
        pad, step = 4.0, 1.3 * size
        widths = self.fit_columns(heads, rows, widths, size, pad)
        starts = [PAGE_LEFT + sum(widths[:i]) for i in range(len(widths))]
        ends = [x + w - pad for x, w in zip(starts, widths)]
        ends[-1] += pad

        def prepare(cells, bold):
            """Lines of every cell of a row and the height of the row."""
            found = []
            for i, cell in enumerate(cells):
                inner = (
                    ends[i] - starts[i] - (pad if i else 0) if len(cells) > 1 else 72 * CHART_WIDTH
                )
                found.append(self.wrap(self.show(self.facts.fill(cell)), size, inner, bold))
            return found, step * max(len(z) for z in found) + 5.0

        def put(cells, lines, height, bold, bottom=False):
            """Draw one row."""
            for i, (cell, parts) in enumerate(zip(cells, lines)):
                down = height - 5.0 - step * len(parts) if bottom else 0.0
                y = self.y - 2.5 - down - 0.95 * size
                wide = max(self.width(p, size, bold) for p in parts)
                left = starts[i] + (pad if i else 0)
                right = ends[i]
                for j, part in enumerate(parts):
                    x = left
                    if align[i] == "r" and len(cells) > 1:
                        x = right - self.width(part, size, bold)
                    self.draw(x, y - j * step, part, size, bold)
                x = right - wide if align[i] == "r" and len(cells) > 1 else left
                if wide:
                    low = y - (len(parts) - 1) * step - 0.22 * size
                    self.remember(cell, x, low, wide, (len(parts) - 1) * step + 0.95 * size)

        def rule(y, colour, thick, x0=PAGE_LEFT, x1=PAGE_LEFT + total):
            """A horizontal line."""
            self.canvas.setStrokeColor(colour)
            self.canvas.setLineWidth(thick)
            self.canvas.line(x0, y, x1, y)

        head_lines, head_height = prepare(heads, True)

        def put_head():
            """Heading of the table at the present place."""
            put(heads, head_lines, head_height, True, True)
            self.y -= head_height
            for i, colour in enumerate(marks or []):
                if colour:
                    rule(self.y - 1.0, colour, 2.2, starts[i] + pad, ends[i])
            self.y -= 2.5 if marks else 0
            rule(self.y, RULE, 0.7)
            self.y -= 1.5

        bold_rows = [len(cells) == 1 or cells[0] in strong for cells in rows]
        ready = [(cells, *prepare(cells, bold)) for cells, bold in zip(rows, bold_rows)]
        least = head_height + sum(z[2] for z in ready[: 2 if len(ready) > 8 else 8]) + 6
        if title:
            self.heading(title, least + 24)
        self.room(least)
        put_head()
        for n, (cells, lines, height) in enumerate(ready):
            section = len(cells) == 1
            extra = 4 if section and n else 0
            follow = ready[n + 1][2] if section and n + 1 < len(ready) else 0
            if self.y - height - extra - follow < self.bottom:
                page = self.page
                self.room(height + extra + follow)
                if self.page == page:
                    self.next_page()
                extra = 0
                put_head()
            self.y -= extra
            put(cells, lines, height, bold_rows[n])
            self.y -= height
            if n + 1 < len(ready):
                rule(self.y, FAINT, 0.4)
        rule(self.y, RULE, 0.7)
        self.y -= after

    def fit_columns(self, heads, rows, widths, size, pad):
        """Take width from wide columns for those in which a word would be broken."""
        need = [0.0] * len(widths)
        for cells in [heads] + [r for r in rows if len(r) == len(heads)]:
            for i, cell in enumerate(cells):
                for word in self.show(self.facts.fill(cell)).split():
                    room = self.width(word, size, cells is heads) + 2 * pad + 0.5
                    need[i] = max(need[i], min(room, 130))
        lack = sum(max(n - w, 0) for n, w in zip(need, widths))
        spare = sum(max(w - n, 0) for n, w in zip(need, widths))
        if not lack or lack > spare:
            return widths
        return [n if w < n else w - (w - n) * lack / spare for n, w in zip(need, widths)]

    def finish(self):
        """Close the last page."""
        self.canvas.save()


def split_runs(text):
    """Parts of a text, with a mark for the lowered 2 of CO2."""
    parts, start = [], 0
    for match in re.finditer("CO2", text):
        parts += [(text[start : match.end() - 1], False), ("2", True)]
        start = match.end()
    return [p for p in parts + [(text[start:], False)] if p[0]]


def font_letters():
    """Letters that DejaVu Sans can show. The fonts come with matplotlib."""
    import unicodedata

    import matplotlib
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    folder, known = Path(matplotlib.get_data_path()) / "fonts" / "ttf", set(range(0x10000))
    for name in ("DejaVuSans", "DejaVuSans-Bold"):
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(folder / f"{name}.ttf")))
        known &= set(pdfmetrics.getFont(name).face.charToGlyph)
    # Letters that are written from right to left would come out in the wrong order.
    return {chr(n) for n in known if unicodedata.bidirectional(chr(n)) not in ("R", "AL", "AN")}


def report_fonts(facts):
    """Fonts of the report and a function that prepares a text for them.

    Helvetica is used if it has every letter, else DejaVu Sans for the whole report.
    """
    if all(can_encode(c) for fact in facts.values() for c in fact.text):
        # The built-in Helvetica has no minus sign. Its short dash is as wide as a digit.
        return ("Helvetica", "Helvetica-Bold"), lambda text: text.replace(MINUS, "\u2013")
    font_letters()
    return ("DejaVuSans", "DejaVuSans-Bold"), lambda text: text


def facts_for_pdf(facts):
    """Facts for the pages and charts, and True if some letters cannot be shown there.

    A name with such letters gets a general word, and other texts get a question mark.
    """
    if all(can_encode(c) for fact in facts.values() for c in fact.text):
        return facts, False
    known, paper = font_letters() | {"\u00a0"}, Facts(facts)
    words = {"name": "Run 1", "ice_name": "Conventional", "ev_name": "Electric"}
    words = {k: w for k, w in (words | {"currency": "currency units"}).items()}
    swap = {facts[k].text: words[k] for k in sorted(words, key=lambda k: -len(facts[k].text))}
    for key, fact in facts.items():
        if set(fact.text) - known:
            text = words.get(key, fact.text)
            for old in [old for old in swap if set(old) - known]:
                text = text.replace(old, swap[old])
            text = re.sub("[\u200c\u200d]", "", text)
            paper[key] = fact._replace(text="".join(c if c in known else "?" for c in text))
    return paper, paper != facts


def can_encode(letter):
    """True if a letter is a minus sign or part of the Western European character set."""
    if letter == MINUS:
        return True
    try:
        letter.encode("cp1252")
    except UnicodeEncodeError:
        return False
    return True


def write_pages(
    target, inputs, notes, results, view, facts, titles, lines, warnings, tables, charts
):
    """Write all pages with texts and tables and return the pages with their places for charts."""
    p = ReportPages(facts, charts, target)
    page_answer(p, results, view, titles, lines, warnings)
    page_money(p, view, titles, lines, warnings)
    page_buy(p, view, titles, lines, warnings)
    page_day(p, view, titles, lines, warnings)
    if 5 in titles:
        page_emissions(p, inputs, view, titles, lines, warnings)
    if 6 in titles:
        page_changes(p, titles, lines, warnings)
    page_method(p, notes, results, view, titles, lines, warnings)
    page_numbers(p, notes, view, tables)
    p.finish()
    return p


def quality_line(view, facts):
    """Gap and number of runs of the compared fleets, for researchers."""
    texts = []
    for s in [s for s in (view["best"], "S1") if s]:
        who = "conventional" if s == "S1" else "electric"
        gap = f"optimality gap {{{s}.gap}}%" if f"{s}.gap" in facts else "no lower bound available"
        texts.append(f"{who} fleet with {gap} and {{{s}.runs_solved}} of {{{s}.runs}} feasible runs")
    return (
        "Solution quality, Equation (13). "
        + ". ".join(t[0].upper() + t[1:] for t in texts)
        + "."
    )


def page_answer(p, results, view, titles, lines, warnings):
    """Write page 1 with the comparison of total cost."""
    f, best = p.facts, view["best"]
    technical = quality_line(view, f) + " Equation numbers refer to the paper cited in README.md."
    technical += " Totals may differ slightly because of rounding."
    if "usd_rate" in f:
        technical += " 1~USD = {usd_rate}~{currency}."
    p.new_page(MAIN_TITLES[1], titles[1], lines[1], technical)
    columns = [(best, 122.0), ("S1", 256.0)] if best else [("S1", 122.0)]
    c, top = p.canvas, p.y
    for s, x in columns:
        c.setFillColor(OPTION_COLOURS[s])
        c.setStrokeColor(EDGE)
        c.setLineWidth(0.5)
        c.rect(PAGE_LEFT + x, top - 10.5, 8.5, 8.5, stroke=1, fill=1)
        for i, text in enumerate(p.wrap(FLEET_NAMES[s], 9.5, 114, True)):
            p.line(text, PAGE_LEFT + x + 13, top - 10 - 12 * i, 9.5, True)
    if best:
        p.line("Difference", PAGE_LEFT + 390, top - 10, 9.5, True)
    p.y = top - 32

    def rule(colour=FAINT, thick=0.6):
        """A line between two rows."""
        c.setStrokeColor(colour)
        c.setLineWidth(thick)
        c.line(PAGE_LEFT, p.y, PAGE_RIGHT, p.y)

    rule(RULE, 0.7)
    base = p.y - 25
    p.line("Total cost per day", PAGE_LEFT, base, 10, True)
    if view["carbon"]:
        p.line("including the carbon cost", PAGE_LEFT, base - 13, 8, colour=SOFT)
    for s, x in columns:
        width = p.line(f"{{{s}.total}}", PAGE_LEFT + x, base, 18, True)
        beside = width + 4 + p.width(f["currency"].text, 9) < 128
        p.line(
            "{currency}", PAGE_LEFT + x + (width + 4 if beside else 0), base - 13 * (not beside), 9
        )
        if f"{s}.usd" in f:
            low = base - (13 if beside else 23)
            p.line(f"{{{s}.usd}}~USD", PAGE_LEFT + x, low, 8, colour=SOFT)
    if best:
        p.line(f"{{{best}.total.words}}", PAGE_LEFT + 390, base, 13, True)
        if f[f"{best}.total.words"].text != "the same":
            p.line(
                f"{{{best}.total.gap}}~{{currency}} per day",
                PAGE_LEFT + 390,
                base - 13,
                8,
                colour=SOFT,
            )
    p.y -= 48
    things = "vehicles, batteries, chargers" if best else "purchase price of vehicles"
    rows = [
        ("Total cost per order", "", "order_total", "{currency}", "order.words"),
        ("Vehicles", "", "vehicles", "", "vehicles.diff"),
        ("Investment", things, "investment", "{investment_unit}", "investment.words"),
        ("Emissions per day", "", "co2", "kg~CO2e", "co2.words"),
    ]
    for label, small, key, unit, words in rows:
        rule()
        base = p.y - 17
        p.line(label, PAGE_LEFT, base, 10)
        if small:
            for i, text in enumerate(p.wrap(small, 8, 112)):
                p.line(text, PAGE_LEFT, base - 11 - 9.5 * i, 8, colour=SOFT)
                p.y -= 9.5
        for s, x in columns:
            width = p.line(f"{{{s}.{key}}}", PAGE_LEFT + x, base, 12.5)
            if unit:
                beside = width + 4 + p.width(f.fill(unit), 9) < 128
                p.line(unit, PAGE_LEFT + x + (width + 4) * beside, base - 11 * (not beside), 9)
        if best:
            p.line(f"{{{best}.{words}}}", PAGE_LEFT + 390, base, 10.5)
        p.y -= 26
    rule(RULE, 0.7)
    p.y -= 14
    if "options" in p.charts:
        p.heading("Total cost of all options")
        p.chart("options", 6)
        p.how_to_read("options")
        p.y -= 2
    p.heading("Definition of the options")
    day = results["day"]
    for s in OPTIONS:
        if status_of(day, s) == "not asked":
            continue
        text, first = MEANINGS[s], view["first"].get(s, s)
        if s == "S5" and first != s:
            text = (
                f"Not required. The best plan is identical to that of {SHORT_NAMES[first].lower()}."
            )
        elif s == "S5" and s in view["solved"]:
            text = (
                "{S5.battery_kwh}~kWh per vehicle instead of {battery.standard}~kWh, charged "
                "overnight. This is the smallest battery found with which the fleet requires no more "
                "vehicles than the conventional fleet."
            )
        elif first != s:
            text += f" The best plan is identical to that of {SHORT_NAMES[first].lower()}."
        if best and s not in view["solved"] and f"{s}.reason" in f:
            text += f" {{{s}.reason}}"
        p.paragraph(text, 8.5, lead=SHORT_NAMES[s] + ".", after=2.5)
    p.y -= 6
    for text in warnings[1]:
        p.warning(text)


def page_money(p, view, titles, lines, warnings):
    """Write page 2 with cost groups."""
    best = view["best"]
    technical = "Cost model of Equations (1) to (12). Totals may differ slightly because of rounding."
    p.new_page(MAIN_TITLES[2], titles[2], lines[2], technical)
    p.chart("daily_cost")
    if best:
        p.how_to_read("daily_cost", "Panel (a).")
        p.how_to_read("difference", "Panel (b).")
    else:
        text = (
            "The bar represents the total cost of one working day, divided into its components."
        )
        p.paragraph(text, 8.5, "#444444", lead="Interpretation.")
    p.y -= 8
    parts = [z for z in COST_PARTS[:-1] if best or p.facts[f"S1.part.{z[0]}"].value]
    heads, rows = ["Cost per day ({currency})"], []
    fleets = [best, "S1"] if best else ["S1"]
    heads += [FLEET_NAMES[s] for s in fleets] + (["Difference"] if best else [])
    for key, label, *_ in parts:
        row = [charger_label(key, label, p.facts)] + [f"{{{s}.part.{key}}}" for s in fleets]
        rows.append(row + ([f"{{{best}.diff.{key}}}"] if best else []))
    totals = [("Operating cost", "operating"), ("Carbon cost", "carbon")] if view["carbon"] else []
    for label, key in totals + [("Total cost", "total")]:
        row = [label] + [f"{{{s}.{key}}}" for s in fleets]
        end = f"{{{best}.diff.carbon}}" if key == "carbon" else f"{{{best}.{key}.diff}}"
        rows.append(row + ([end] if best else []))
    marks = [None] + [OPTION_COLOURS[s] for s in fleets] + ([None] if best else [])
    widths = [165, 122, 110, 90] if best else [165, 122]
    p.table(
        heads,
        rows,
        widths,
        size=9,
        marks=marks,
        strong=("Operating cost", "Total cost"),
        total=None if best else 287,
    )
    for text in warnings[2]:
        p.warning(text)


def page_buy(p, view, titles, lines, warnings):
    """Write page 3 with vehicles, batteries and chargers."""
    f = p.facts
    technical = "The investment is based on the stated purchase prices, without interest."
    if "battery_size" in p.charts:
        technical += " Battery sizes were evaluated in steps of {battery.step}~kWh."
    p.new_page(MAIN_TITLES[3], titles[3], lines[3], technical)
    rows = []
    for s in view["shown"]:
        if s not in view["solved"]:
            continue
        name = ", ".join(SHORT_NAMES[t] for t in [s] + view["same"].get(s, []))
        cells = [name, f"{{{s}.vehicles}}"]
        for key in ("battery_kwh", "chargers", "charger_kw"):
            empty = s == "S1" or key == "charger_kw" and not f[f"{s}.chargers"].value
            cells.append("-" if empty else f"{{{s}.{key}}}")
        rows.append(cells + [f"{{{s}.investment}}"])
    heads = ["Option", "Vehicles", "Battery per vehicle (kWh)", "Chargers", "Charger power (kW)"]
    heads.append("Investment\n({investment_unit})")
    text = (
        "The investment comprises the purchase prices of the vehicles, including their batteries, "
        f'and of the chargers. The section "{MAIN_TITLES[2]}" gives the daily cost, including '
        "battery wear" + (" and the demand charge." if f["demand"].value else ".")
    )
    if view["best"]:
        p.table(heads, rows, [150, 60, 80, 60, 67, 90], size=9)
    else:
        rows = [[row[0], row[1], row[-1]] for row in rows]
        p.table([heads[0], heads[1], heads[-1]], rows, [150, 60, 90], size=9, total=300)
        text = "The investment comprises the purchase prices of the vehicles."
    p.paragraph(text, 8.5, "#444444")
    if (f["ice_name"].text, f["ev_name"].text) != ("Conventional", "Electric"):
        text = "The conventional vehicle is {ice_name}, and the electric vehicle is {ev_name}."
        p.paragraph(text, 8.5, "#444444")
    if "battery_size" in p.charts:
        p.y -= 6
        p.heading("Effect of the battery size", 250)
        p.chart("battery_size")
        p.how_to_read("battery_size")
    for text in warnings[3]:
        p.warning(text)


def page_day(p, view, titles, lines, warnings):
    """Write page 4 with the day of every vehicle."""
    technical = (
        "Loads, times and battery levels follow Equations (3) to (5) and were verified independently."
    )
    p.new_page(MAIN_TITLES[4], titles[4], lines[4], technical)
    p.day_chart("one_day")
    if any(name.startswith("one_day_part_") for name in p.charts):
        p.paragraph(
            "The figure shows the first 12 vehicles of each fleet. The appendix shows the others.",
            8.5,
            "#444444",
        )
    p.y -= 4
    for text in warnings[4]:
        p.warning(text)
    fleets = [s for s in (view["best"], "S1") if s]
    rows = [
        ["Trips"] + [f"{{{s}.trips}}" for s in fleets],
        ["Distance (km)"] + [f"{{{s}.distance}}" for s in fleets],
        ["Driving time (h)"] + [f"{{{s}.driving_h}}" for s in fleets],
        ["Service time at stops (h)"] + [f"{{{s}.service_h}}" for s in fleets],
        ["Loading, charging and waiting at depot (h)" if view["best"] else "Loading (h)"]
        + [f"{{{s}.depot_h}}" for s in fleets],
        ["Paid driver time (h)"] + [f"{{{s}.paid_h}}" for s in fleets],
    ]
    if p.y - 190 > p.bottom:  # with many vehicles these numbers are only in the appendix
        heads = ["Fleet total per day"] + [FLEET_NAMES[s] for s in fleets]
        marks = [None] + [OPTION_COLOURS[s] for s in fleets]
        widths = [227, 130, 130][: len(heads)]
        p.table(heads, rows, widths, size=9, marks=marks, total=sum(widths))


def page_emissions(p, inputs, view, titles, lines, warnings):
    """Write page 5 with emissions and the break-even factor."""
    best = view["best"]
    technical = "The break-even grid emission factor follows Equation (15)."
    p.new_page(MAIN_TITLES[5], titles[5], lines[5], technical)
    if "break_even" in p.charts:
        p.chart("break_even")
        p.how_to_read("break_even")
        p.y -= 8
    rows = []
    for i in range(1 + len(inputs.get("grid_other") or [])):
        name = "Base case" if i == 0 else "Alternative grid factor"
        rows.append([name, f"{{grid.{i}}}", f"{{grid.{i}.co2}}", "{S1.co2}", f"{{grid.{i}.words}}"])
    heads = ["Electricity", "Grid factor (kg~CO2e/kWh)", "Electric fleet (kg~CO2e/day)"]
    heads += ["Conventional fleet (kg~CO2e/day)", "Difference"]
    marks = [None, None, OPTION_COLOURS[best], OPTION_COLOURS["S1"], None]
    p.table(heads, rows, [122, 98, 92, 102, 73], size=9, marks=marks)
    p.paragraph(
        "The emissions include fuel supply and electricity generation. The production of vehicles "
        "and batteries is excluded.",
        8.5,
        "#444444",
    )
    for text in warnings[5]:
        p.warning(text)


def page_changes(p, titles, lines, warnings):
    """Write page 6 with tests and map."""
    p.new_page(MAIN_TITLES[6], titles[6], lines[6], "{changes.technical}")
    if "tests" in p.charts:
        p.chart("tests")
        p.how_to_read("tests")
        p.y -= 6
    if "map" in p.charts:
        p.heading("Effect of order volume and distance", p.charts["map"]["height"] + 60)
        p.chart("map")
        p.how_to_read(p.charts["map"]["about"])
    for text in warnings[6]:
        p.warning(text)


METHOD = [
    (
        "Planning.",
        "The model plans the deliveries of one day. It determines the assignment of delivery "
        "points to vehicles, the sequence of stops, the number of trips and the charging times.",
    ),
    (
        "Cost.",
        "Purchase prices are converted into daily costs over the service life of each vehicle, "
        "battery and charger, including interest. Wages, energy, maintenance and battery wear are "
        "added.",
    ),
    (
        "Optimisation.",
        "A heuristic search evaluates a large number of plans for each option and retains the "
        "plan with the lowest total cost. A plan with a slightly lower cost may exist.",
    ),
    (
        "Lower bound.",
        "The lower bound is a cost that no feasible plan can fall below. A result is proven if "
        "the lower bound of one fleet exceeds the cost of the other fleet.",
    ),
    (
        "Similar cost.",
        "Differences in total cost of up to {about_same}% are reported as similar.",
    ),
]
REPORT_TITLE = "Conventional and Electric Delivery Fleets"
REPORT_SUBTITLE = "Total cost, fleet requirements and emissions for {orders} at {stops}"
LIMITS = [
    "The results apply to the orders of one day. Other days may require a different fleet.",
    "The results and their proof apply to the stated inputs. Other prices or another vehicle "
    "range may change them.",
    "All vehicles are assumed to be purchased new. Existing vehicles are not considered.",
    "Delivery time windows are not modelled. Fixed delivery hours may require additional vehicles.",
    "Driver breaks and shift lengths are not modelled. Only the paid hours are included.",
    "Travel times are average values. Congestion on individual days is not included.",
]


def page_method(p, notes, results, view, titles, lines, warnings):
    """Write page 7 with the method, the suggested values and the limits."""
    technical = (
        "Depot fleet tool {version}. Hybrid genetic search and lower bounds as in Section 3 of the "
        "paper cited in README.md. Each option has {runs_day} runs for the day"
    )
    technical += ", {runs_tests} for each test" if "tests" in results["stages"] else ""
    technical += ". Total computing time {run_time}."
    p.new_page(MAIN_TITLES[7], titles[7], lines[7], technical)
    for lead, text in METHOD:
        p.paragraph(text, 9, lead=lead, after=4)
    if view["carbon"]:
        text = (
            "The total cost includes the emissions at {carbon_price}~{currency} per tonne CO2e."
        )
    else:
        text = "No carbon price was specified. The total cost therefore equals the operating cost."
    p.paragraph(text, 9, lead="Carbon price.", after=4)
    p.y -= 4
    kinds = {
        k: [i for i, n in enumerate(notes or []) if n["kind"] == k]
        for k in ("suggested", "left out", "warning")
    }
    if kinds["suggested"]:
        rows = [[f"{{note.{i}.label}}", f"{{note.{i}.value}}"] for i in kinds["suggested"]]
        half = (len(rows) + 1) // 2
        rows = [a + (b or ["", ""]) for a, b in itertools.zip_longest(rows[:half], rows[half:])]
        heads = ["Input", "Value used"] * 2
        if half == len(kinds["suggested"]):
            heads = ["Input", "Value used", "", ""]
        p.table(heads, rows, [170, 74] * 2, "llll", title="Suggested values")
    if kinds["left out"]:
        p.heading("Omitted parts")
        for i in kinds["left out"]:
            p.paragraph(f"{{note.{i}.text}}", 9, after=3)
        p.y -= 4
    p.heading("Limits", 90)
    larger = (
        "The option with a larger battery uses the smallest battery found with which the fleet "
        "requires no more vehicles than the conventional fleet. Another size may cost less."
    )
    asked = status_of(results["day"], "S5") != "not asked"
    for text in LIMITS + [larger] * asked:
        p.paragraph(text, 9, after=3)
    p.y -= 4
    for text in warnings[7]:
        p.warning(text)
    for i in kinds["warning"]:
        p.warning(f"{{note.{i}.text}}")
    checks = results.get("checks") or []
    if checks:
        good = sum(c["result"] == "passed" for c in checks)
        text = (
            "All quality checks of the calculation were passed."
            if good == len(checks)
            else (f"{good} of {len(checks)} quality checks of the calculation were passed.")
        )
        text += " They are listed in the appendix, together with all inputs and derived values."
        p.paragraph(text, 9, lead="Checks.")


def page_numbers(p, notes, view, tables):
    """Write the appendix with every number, route, charging event, input and check."""
    f, best = p.facts, view["best"]
    technical = "The first table corresponds to Table 7 of the paper. "
    technical += "Totals may differ slightly because of rounding."
    p.new_page(MAIN_TITLES[8], technical=technical)
    heads, rows = tables["comparison"]
    marks = [None] + [OPTION_COLOURS[h[:2]] for h in heads[1:]]
    widths = [487 - 63 * min(len(heads) - 1, 5)] + [63] * (len(heads) - 1)
    heads = [h.replace(" ", "\n", 1) for h in heads]
    strong = ("Operating cost ({currency}/day)", "Total cost ({currency}/day)")
    p.table(heads, rows, widths, marks=marks, title="Comparison of all options", strong=strong)

    heads, rows = tables["bounds"]
    p.table(heads, rows, [110, 75, 75, 50, 85, 50, 42], title="Lower bounds and optimality gaps")
    text = "The gap is the largest possible saving of a better plan as a share of the total cost, "
    text += "Equation (13)."
    p.paragraph(text, 8.5, "#444444")
    heads, rows = tables["cost_differences"]
    if rows:
        p.table(
            heads,
            rows,
            [105, 105, 80, 65, 65, 67],
            "llrrrl",
            title="Proof of the differences in total cost",
        )
        p.paragraph(
            "The true difference between two options lies between the lower and the upper limit, "
            "Equation (14). It is proven if both limits have the same sign.",
            8.5,
            "#444444",
        )
    if "tests" in tables:
        heads, rows = tables["tests"]
        codes = {name: s for s, name in OPTION_NAMES.items()}
        rows = [row[:-1] + [codes.get(row[-1], row[-1])] for row in rows]
        heads = [
            h.replace(" total cost ", " cost ").replace("difference (%)", "(%)") for h in heads
        ]
        heads = [h.replace(" vehicles", " veh.").replace("battery (kWh)", "kWh") for h in heads]
        widths = [33 if "%" in h else 27 if "veh." in h or "kWh" in h else 60 for h in heads]
        widths[0] = 487 - sum(widths[1:])
        heads[-1] = "Cheapest"
        p.table(heads, rows, widths, size=7.5, title="Tests")
        p.paragraph(
            "The columns with (%) show the difference in total cost from S1. The columns with "
            "veh. show the number of vehicles, and S5 kWh is the battery size.",
            8.5,
            "#444444",
        )
    if "battery_sizes" in tables and "battery_size" not in p.charts:
        heads, rows = tables["battery_sizes"]
        p.table(heads, rows, [160, 160, 167], "rrr", title="Battery sizes")
    more = sorted(
        (n for n in p.charts if n.startswith("one_day_part_")),
        key=lambda n: int(n.rsplit("_", 1)[1]),
    )
    for i, name in enumerate(more):
        if i == 0:
            p.heading("Operation of the remaining vehicles", min(p.charts[name]["height"] + 50, 640))
        p.day_chart(name)

    heads, rows = tables["routes"]
    for s in [s for s in (best, "S1") if s]:
        chosen = [split_stops(r) for r in rows if r[0] == OPTION_NAMES[s]]
        electric = s != "S1"
        columns = [1, 2, 4, 5, 6, 7, 8] + ([10, 11] if electric else []) + [12]
        names = {
            1: "Vehicle",
            2: "Trip",
            4: "Leaves",
            5: "Back",
            6: "Stops",
            7: "Load (kg)",
            8: "km",
        }
        names.update({10: "kWh out", 11: "kWh back", 12: "Delivery order, location numbers"})
        widths = {
            1: 38,
            2: 26,
            4: 36,
            5: 34,
            6: 32,
            7: 42,
            8: 36,
            10: 32,
            11: 32,
            12: 179 if electric else 243,
        }
        cells = [[r[c] for c in columns] for part in chosen for r in part]
        p.table(
            [names[c] for c in columns],
            cells,
            [widths[c] for c in columns],
            "r" * (len(columns) - 1) + "l",
            size=7.5,
            title=f"Routes of the {FLEET_NAMES[s].lower()}",
        )
    if any(row[8] == "-" for row in rows):
        text = "Trips with one stop have no distance, time of return or energy here, because "
        p.paragraph(text + "distances from Google Maps are not stored.", 8.5, "#444444")
    if best:
        heads, rows = tables["charging_plan"]
        rows = [r[1:] for r in rows if r[0] == OPTION_NAMES[best]]
        heads = ["Vehicle", "When", "From", "To", "Hours", "Energy (kWh)", "Battery before (kWh)"]
        heads, widths = heads + ["Battery after (kWh)"], [45, 82, 45, 45, 45, 65, 80, 80]
        if all(row[1] == "overnight" for row in rows):
            keep = [0, 1, 4, 5]
            heads, widths = [heads[i] for i in keep], [60, 140, 120, 167]
            rows = [[row[i] for i in keep] for row in rows]
        title = f"Charging plan of the {FLEET_NAMES[best].lower()}"
        p.table(
            heads,
            rows,
            widths,
            "rl" + "r" * (len(heads) - 2),
            size=7.5,
            title=title,
            total=300 if len(heads) == 4 else None,
        )
        p.paragraph("All batteries are fully recharged overnight.", 8.5, "#444444")
    p.paragraph(
        "The file results.xlsx contains the routes and charging plans of all options.", 8.5, "#444444"
    )

    others = [i for i, n in enumerate(notes or []) if n["kind"] in ("corrected", "found")]
    if others:
        p.heading("Notes on the inputs", 40)
        for i in others:
            p.paragraph(f"{{note.{i}.text}}", 8.5, after=3)

    heads, rows = tables["inputs_used"]
    cells, section = [], None
    for i, row in enumerate(rows):
        now = f[f"input.{i}.section"].text
        if now != section:
            cells.append([row[0]])
            section = now
        cells.append(row[1:])
    p.table(heads[1:], cells, [185, 80, 85, 137], "lrll", title="Inputs used")
    heads, rows = tables["calculated_values"]
    if rows:
        p.table(heads, rows, [125, 60, 92, 210], "lrll", title="Values derived from the inputs")
    heads, rows = tables["checks"]
    if rows:
        p.table(heads, rows, [190, 50, 247], "lll", title="Quality checks")


def split_stops(row, longest=60):
    """A trip with very many stops as several table rows, so no row is longer than a page."""
    stops = row[-1].split(", ")
    parts = [stops[i : i + longest] for i in range(0, len(stops), longest)]
    rows = [row[:-1] + [", ".join(parts[0])]]
    return rows + [[""] * (len(row) - 1) + [", ".join(part)] for part in parts[1:]]


def join_charts(source, target, pages, charts):
    """Put the charts as vector graphics on their places in the finished pages."""
    import pypdf

    writer = pypdf.PdfWriter(clone_from=pypdf.PdfReader(source))
    for item in pages.placed:
        if item["chart"]:
            chart = pypdf.PdfReader(io.BytesIO(charts[item["chart"]]["pdf"])).pages[0]
            move = pypdf.Transformation().translate(item["box"][0], item["box"][1])
            writer.pages[item["page"] - 1].merge_transformed_page(chart, move, over=True)
    for page in writer.pages:
        page.compress_content_streams()
    writer.add_metadata({"/Producer": "Depot fleet tool"})
    with open(target, "wb") as fh:
        writer.write(fh)

# Results workbook, data folder and check of the finished files


SHEETS = [  # name of the sheet, tables below each other, short explanation
    ("Comparison", ["comparison"], "Costs and operating figures of all options for one day"),
    ("Routes", ["routes"], "Every trip of every vehicle, stops in delivery order"),
    ("Charging", ["charging_plan"], "Charging between trips and overnight"),
    ("Bounds", ["bounds", "cost_differences"], "Lower bounds, gaps and proven differences"),
    ("Tests", ["tests"], "Results after a change in one input"),
    ("Map", ["map"], "Results for other order volumes and distances"),
    ("Battery size", ["battery_sizes"], "Vehicles and total cost for each evaluated battery size"),
    (
        "Inputs used",
        ["inputs_used", "calculated_values"],
        "All inputs and the values derived from them",
    ),
    ("Checks", ["checks"], "Quality checks of the calculation"),
]
TABLE_TITLES = {
    "cost_differences": "Proven differences, Equation (14)",
    "calculated_values": "Values derived from the inputs",
}


def cell_value(facts, cell, exact=False):
    """Value of a table cell with its number format, or its text if it is not one number."""
    if cell.isascii() and cell.isdigit():
        return int(cell), "0"
    match = re.fullmatch(r"\{([^{}]+)\}", cell)
    fact = facts.get(match[1]) if match else None
    if fact is None or fact.digits is None:
        return facts.fill(cell).replace("\u00a0", " "), None
    value = float(f"{fact.value:.10g}") if exact else round(fact.value, fact.digits)
    form = "#,##0" + ("." + "0" * fact.digits if fact.digits else "")
    if fact.signed:
        form = "+@;-@;@".replace("@", form)
    return (int(value) if float(value).is_integer() else value), form


def safe_cell(value):
    """A text that Excel would read as a formula gets an apostrophe."""
    if isinstance(value, str) and value.lstrip()[:1] in ("=", "+", "-", "@"):
        try:
            float(value.replace(",", ""))
        except ValueError:
            return "'" + value
    return value


def write_table(path, header, rows, safe=True):
    """Write one table as CSV that Excel opens with the right letters."""
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        for row in itertools.chain([header], rows):
            writer.writerow([safe_cell(x) for x in row] if safe else row)


def rounded_rows(rows, facts):
    """Rows of a complete list, rounded as in the report. Costs are rounded like the total cost."""
    cost, co2 = facts["S1.total"].digits, facts["S1.co2"].digits
    digits = [
        cost if h.endswith(("cost", "bound", "value")) else co2 if h.startswith("co2") else 1
        for h in rows[0]
    ]
    return rows[:1] + [
        [round(x, d) if isinstance(x, float) else x for x, d in zip(row, digits)]
        for row in rows[1:]
    ]


def write_data(folder, inputs, results, tables, facts):
    """Write every table and the complete lists of the solver as CSV files.

    Distance and energy of a trip are sums of the same journeys. With all digits the single
    distances could be calculated from them, so results with Google Maps are rounded.
    """
    folder.mkdir(parents=True, exist_ok=True)
    google = inputs.get("source") == "Google Maps"
    for name, (heads, rows) in tables.items():
        rows = [
            ["" if c == "-" else cell_value(facts, c, exact=not google)[0] for c in r]
            for r in rows
            if len(r) > 1
        ]
        write_table(folder / f"{name}.csv", [cell_value(facts, h)[0] for h in heads], rows)
    for name, rows in (results.get("tables") or {}).items():
        if not rows or google and name in ("trips", "charging"):
            continue
        rows = rounded_rows(rows, facts) if google else rows
        file = f"all_{re.sub(r'[^a-z0-9_]+', '_', name.lower())}.csv"
        write_table(folder / file, rows[0], rows[1:])
    if not google and inputs.get("km") and inputs.get("min"):
        places = inputs["places"]
        rows = (
            [a, b, inputs["km"][i][j], inputs["min"][i][j]]
            for i, a in enumerate(places)
            for j, b in enumerate(places)
            if i != j
        )
        write_table(folder / "distances_used.csv", ["from", "to", "km", "min"], rows, safe=False)


def write_workbook(path, tables, facts):
    """Write all tables as formatted sheets."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    book = Workbook()
    book.remove(book.active)
    grey = PatternFill("solid", fgColor="EDEDED")
    thin, soft = Side(style="thin", color="9A9A9A"), Side(style="hair", color="C8C8C8")
    strong = ("Operating cost (", "Total cost (")

    def font(**look):
        """The one font of the workbook."""
        return Font(name="Calibri", **look)

    def put(sheet, row, column, value, form=None):
        """Write one cell. A text is never read as a formula."""
        cell = sheet.cell(row, column)
        cell.value = value
        if isinstance(value, str):
            cell.data_type = "s"
        elif form is not None:
            cell.number_format = form
        return cell

    for title, names, words in SHEETS:
        names = [n for n in names if n in tables and tables[n][1]]
        if not names:
            continue
        sheet = book.create_sheet(title)
        sheet.sheet_view.showGridLines = False
        put(sheet, 1, 1, f"{words}, {facts['name'].text}").font = font(bold=True, size=13)
        words = f"{facts['source'].text}. Values are rounded, so sums can differ in the last digit."
        put(sheet, 2, 1, words).font = font(color="6B6B6B", size=9)
        row, widths, head_rows = 4, {}, []
        for number, name in enumerate(names):
            heads, rows = tables[name]
            if number:
                row += 2
                put(sheet, row, 1, TABLE_TITLES[name]).font = font(bold=True, size=11)
                row += 1
            texts = [cell_value(facts, head)[0] for head in heads]
            head_rows.append((row, texts))
            values = [[cell_value(facts, text) for text in cells] for cells in rows]
            numeric = [
                name == "comparison" or any(len(r) > i and r[i][1] is not None for r in values)
                for i in range(len(heads))
            ]
            for i, text in enumerate(texts, 1):
                cell = put(sheet, row, i, text)
                option = next((s for s in OPTIONS if text == OPTION_NAMES[s]), None)
                colour = OPTION_COLOURS[option] if option else None
                cell.fill = PatternFill("solid", fgColor=colour[1:]) if colour else grey
                cell.font = font(bold=True, color="FFFFFF" if colour and dark(colour) else "111111")
                right = numeric[i - 1] and i > 1
                cell.alignment = Alignment(
                    "right" if right else "left",
                    "center",
                    wrap_text=True,
                    indent=0 if right or i == 1 else 1,
                )
                cell.border = Border(bottom=thin)
                widths[i] = max(widths.get(i, 0), min(14, len(text) + 2))
            if number == 0:
                sheet.freeze_panes = sheet.cell(row + 1, 2)
                if len(names) == 1 and name != "comparison":
                    last = f"{get_column_letter(len(heads))}{row + len(rows)}"
                    sheet.auto_filter.ref = f"A{row}:{last}"
            for cells in values:
                row += 1
                for i, (value, form) in enumerate(cells, 1):
                    value = None if value == "-" and name in ("routes", "charging_plan") else value
                    cell = put(sheet, row, i, value, form)
                    cell.border = Border(bottom=soft)
                    label = str(cells[0][0])
                    bold = name == "comparison" and (len(cells) == 1 or label.startswith(strong))
                    cell.font = font(bold=bold)
                    right = i > 1 and numeric[i - 1]
                    long = isinstance(value, str) and len(value) > 60
                    cell.alignment = Alignment(
                        "right" if right else "left",
                        "top",
                        wrap_text=long,
                        indent=0 if right or i == 1 else 1,
                    )
                    digits = len(form.split(";")[0].partition(".")[2]) if form else 0
                    shown = len(value or "" if form is None else f"{value:+,.{digits}f}") + 3
                    widths[i] = max(widths.get(i, 0), min(70, shown))
        for i, width in widths.items():
            sheet.column_dimensions[get_column_letter(i)].width = max(width, 9)
        for place, texts in head_rows:
            count = max(math.ceil(1.35 * len(t) / widths[i]) for i, t in enumerate(texts, 1))
            sheet.row_dimensions[place].height = 6 + 15 * max(count, 1)
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
        sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 0
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.print_title_rows = "4:4"
    book.properties.creator = "Depot fleet tool"
    book.properties.title = "Depot fleet results"
    book.save(path)


def report_failed(reason):
    """The message for a finished report that is not right."""
    return ToolError(f"The new report was not kept, because a check failed. {reason}")


def check_facts(facts, placed):
    """Count the numbers that are shown and stop if one of them is empty."""
    count = 0
    for item in placed:
        for key in re.findall(r"\{([^{}]+)\}", item["template"] or ""):
            if facts[key].text.strip() in ("None", "nan", "inf", MINUS + "inf"):
                raise report_failed(f"The value {key} is empty.")
            count += facts[key].digits is not None
    return count


def check_boxes(placed):
    """Texts and charts that cross a margin or lie on another one."""
    pages, remarks = collections.defaultdict(list), []
    for item in placed:
        x0, y0, x1, y1 = item["box"]
        name = ascii_text(item["chart"] or item["template"])[:40]
        if x0 < PAGE_LEFT - 1 or x1 > PAGE_RIGHT + 1 or y0 < 30 or y1 > PAGE_HEIGHT - 28:
            remarks.append(f"page {item['page']}, '{name}' crosses the margin")
        pages[item["page"]].append((y0, y1, x0, x1, name))
    for page, boxes in pages.items():
        boxes.sort()
        for i, (y0, y1, x0, x1, name) in enumerate(boxes):
            for b in boxes[i + 1 :]:
                if b[0] > y1 - 1:
                    break
                if min(x1, b[3]) - max(x0, b[2]) > 1 and min(y1, b[1]) - b[0] > 1:
                    remarks.append(f"page {page}, '{name}' and '{b[4]}' overlap")
    return remarks


def squeeze(text):
    """Text without spaces and line breaks."""
    return "".join(text.split())


def compare_page(text, wanted):
    """Compare the text of a page with the texts that were placed on it.

    Wanted are pairs of a text and the numbers in it, by name. A number that is not on the page
    stops the report. Returns the first letters of other texts that were not found.
    """
    if text == "".join(part for part, _ in wanted):
        return []
    lost, numbers = [], []
    for part, inside in sorted(wanted, key=lambda z: -len(z[0])):
        if part in text:
            text = text.replace(part, " ", 1)
        elif part:
            lost.append(ascii_text(part)[:40])
            numbers += inside.items()
    for key, number in sorted(numbers, key=lambda z: -len(z[1])):
        if number not in text:
            raise report_failed(f"The value {key} is missing or shows another number.")
        text = text.replace(number, " ", 1)
    return lost or ["order of the texts"]


def check_report(path, pages, charts, facts, expected):
    """Read the finished PDF and compare it with the facts.

    A wrong number, an empty gap or a missing page stops the report. Returns the count of numbers
    and remarks on the layout, which do not stop it.
    """
    import pypdf

    reader = pypdf.PdfReader(path)
    if len(reader.pages) != pages.page:
        raise report_failed(f"It has {len(reader.pages)} pages, {pages.page} were expected.")
    count, remarks, drawn = check_facts(facts, pages.placed), check_boxes(pages.placed), {}
    for name, chart in charts.items():
        text = pypdf.PdfReader(io.BytesIO(chart["pdf"])).pages[0].extract_text()
        drawn[name] = squeeze(text)
        remarks += [f"chart {name}, '{x}' crosses the edge" for x in chart["outside"]]
        remarks += [f"chart {name}, '{a}' and '{b}' touch" for a, b in chart["pairs"]]
        for key in chart["keys"]:
            if squeeze(facts[key].text) not in drawn[name]:
                raise report_failed(f"The chart {name} does not show the value {key}.")

    def numbers(keys):
        """Texts of the numbers and times of day, as they stand on the page."""
        texts = {k: squeeze(pages.show(facts[k].text)) for k in keys}
        is_time = re.compile(r"\d\d:\d\d").fullmatch
        return {k: t for k, t in texts.items() if facts[k].digits is not None or is_time(t)}

    for number, page in enumerate(reader.pages, 1):
        wanted = []
        here = [z for z in pages.placed if z["page"] == number]
        for z in sorted(here, key=lambda z: z["chart"] is not None):  # charts were added last
            if z["chart"]:
                part, keys = drawn[z["chart"]], charts[z["chart"]]["keys"]
            else:
                part = squeeze(facts.fill(z["template"]))
                keys = re.findall(r"\{([^{}]+)\}", z["template"])
            wanted.append((pages.show(part), numbers(keys)))
        for part in compare_page(pages.show(squeeze(page.extract_text())), wanted):
            remarks.append(f"page {number}, text not read again: {part}")
    shown = {z["template"] for z in pages.placed} | {z["chart"] for z in pages.placed}
    for title in expected:
        if title not in shown:
            raise report_failed(f"The page '{title}' is missing.")
    remarks += [f"chart {name} is not in the report" for name in charts if name not in shown]
    return count, remarks


def free_name(source, target, log):
    """Move a finished file to its place, or next to it if the old one is open."""
    move = os.replace if target.name == "report.pdf" else replace_file
    for number in range(1, 100):
        name = target.name if number == 1 else f"{target.stem}_{number}{target.suffix}"
        try:
            move(source, target.with_name(name))
        except PermissionError:
            continue
        for old in range(number + 1, 10):  # an earlier file that was written beside an open one
            try:
                target.with_name(f"{target.stem}_{old}{target.suffix}").unlink(missing_ok=True)
            except OSError:
                break
        if number > 1:
            log(f"{target.name} is open in another program, saved as {name}")
        return target.with_name(name)
    raise ToolError(f"{target.name} cannot be written. Close it in all programs and try again.")


def write_report(inputs, base, values, notes, results, folder, log):
    """Write report.pdf, results.xlsx, figures and data, check them and replace the old files."""
    import logging
    import warnings

    folder, begin = Path(folder), time.time()
    part = folder / "report_unfinished"

    def say(text):
        """One line of the log in plain letters."""
        log(ascii_text(text))

    try:
        folder.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir(exist_ok=True)
        logging.getLogger("pypdf").setLevel(logging.ERROR)
        with warnings.catch_warnings():  # font warnings do not concern the user
            warnings.simplefilter("ignore")
            return build_report(inputs, values, notes, results, folder, part, say, begin)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
        say(f"report not written, {type(error).__name__}: {error}")
        raise ToolError(
            "The report could not be written, because a result is missing or has a wrong form. "
            "The finished runs are kept. The log names the reason."
        ) from error
    except OSError as error:
        raise ToolError(
            f"The report could not be written into {folder.name}. {error.strerror or 'Disk error'}."
        ) from error
    finally:
        shutil.rmtree(part, ignore_errors=True)


def build_report(inputs, values, notes, results, folder, part, say, begin):
    """All steps of a report, from the facts to the finished files in their places."""
    date = datetime.date.today().isoformat()
    say("report started, stages: " + ", ".join(results["stages"]))
    check_results(results)
    view = compare_fleets(inputs, results)
    facts = collect_facts(inputs, values, notes, results, view, date)
    say(f"facts: {len(facts)} collected, costs add up")
    for s, same in view["same"].items():
        if same:
            say(f"equal plans: {', '.join(same)} = {s}, shown once")
    titles, lines, warnings = choose_titles(inputs, results, notes, view)
    tables = report_tables(values, results, view, facts)
    paper, replaced = facts_for_pdf(facts)
    if replaced:
        say("some letters cannot be shown in the PDF, results.xlsx has all names as entered")
        warnings[7].append(
            "Some names or the currency have letters that this report cannot show. General words "
            "or question marks stand in their place. The file results.xlsx has them as entered."
        )
    drawn = rounded_results(results, facts) if inputs.get("source") == "Google Maps" else results
    with chart_style():
        charts = save_charts(draw_charts(paper, view, inputs, drawn, say), part / "figures")
    log_titles(view, facts, titles, results, say)
    buffer = io.BytesIO()
    pages = write_pages(
        buffer, inputs, notes, results, view, paper, titles, lines, warnings, tables, charts
    )
    if pages.fonts[0] != "Helvetica":
        say("letters outside Western European, the report uses DejaVu Sans")
    buffer.seek(0)
    join_charts(buffer, part / "report.pdf", pages, charts)
    write_workbook(part / "results.xlsx", tables, facts)
    write_data(part / "data", inputs, results, tables, facts)

    expected = [MAIN_TITLES[n] for n in sorted(titles.keys() | {8})]
    count, remarks = check_report(part / "report.pdf", pages, charts, paper, expected)
    for text in remarks:
        say(f"layout: {text}")
    more = f", {len(remarks)} remarks on the layout" if remarks else ""
    say(f"checks passed: {pages.page} pages, {len(charts)} charts, {count} numbers{more}")

    for name in ("figures", "data"):
        (folder / name).mkdir(exist_ok=True)
        for file in sorted((part / name).iterdir()):
            free_name(file, folder / name / file.name, say)
    free_name(part / "results.xlsx", folder / "results.xlsx", say)
    place = free_name(part / "report.pdf", folder / "report.pdf", say)
    say(f"{place.name} written in {duration(time.time() - begin)}")
    filled = {n: paper.fill(text).replace("\u00a0", " ") for n, text in sorted(titles.items())}
    return {"pages": pages.page, "titles": filled, "file": place}


def log_titles(view, facts, titles, results, say):
    """Tell the log why the report says what it says."""
    best = view["best"]
    say(f"page 1: {facts.fill(titles[1])}")
    if view["failed"]:
        say("page 1: a check of the calculation failed, no proof is named")
    if view["unproven"]:
        say(f"page 1: not proven against {', '.join(view['unproven'])}")
    if view["maybe"]:
        say(f"page 1: another electric option may cost as little ({', '.join(view['maybe'])})")
    if view["open"]:
        say(f"page 1: not compared or without a plan: {', '.join(view['open'])}")
    for n in (5, 6):
        if n not in titles:
            why = "no electric option" if not best else f"no tests at level {results.get('level')}"
            if n == 6 and best and results.get("level", 1) > 1:
                why = "no tests finished"
            say(f"page {n} left out: {why}")

# The main program

LEVEL_TEXT = {
    1: "Quick look with short runs for the day",
    2: "Decision with longer runs and tests of other inputs",
    3: "Full study with other order volumes and distances",
}


class Dialogue:
    """Prints to the terminal, asks questions and keeps the log of the run."""

    def __init__(self, yes=False):
        self.yes = yes
        self.lines = []
        self.path = None
        self.bar_shown = False
        self.last_bar = 0.0
        self.someone = sys.stdin is not None and sys.stdin.isatty()

    def log(self, text):
        """Write one entry to the log, or keep it until the results folder exists."""
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        entry = "\n".join(f"{stamp}  {x}" for x in str(text).strip("\n").split("\n"))
        if self.path is None:
            self.lines.append(entry)
            return
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(entry + "\n")

    def keep_log(self, path):
        """Start the log file with everything that was said before."""
        self.path = Path(path)
        write_text(self.path, "".join(x + "\n" for x in self.lines))
        self.lines = []

    def say(self, text=""):
        """Print a text and write it to the log."""
        self.clear_bar()
        print(text, flush=True)
        if str(text).strip():
            self.log(text)

    def ask(self, question, answers):
        """Ask until one of the answers is given. None if nobody is there."""
        if not self.someone:
            return None
        self.clear_bar()
        while True:
            try:
                reply = input(f"{question} ({'/'.join(answers)}) ").strip().lower()
            except EOFError:
                self.someone = False
                return None
            for a in answers:
                if reply and reply == a.lower():
                    self.log(f"{question} {a}")
                    return a
            words = [a for a in answers if reply and a.lower().startswith(reply)]
            if reply in ("yes", "no"):
                words += [a for a in answers if a == reply[0]]
            if len(words) == 1:
                self.log(f"{question} {words[0]}")
                return words[0]
            print(f"Please type {' or '.join(answers)} and press Enter.")

    def ask_key(self, question):
        """Ask for a service key without showing it. It is not written to the log."""
        if not self.someone:
            return None
        self.clear_bar()
        try:
            return getpass.getpass(f"{question} ").strip() or None
        except EOFError:
            return None

    def wait(self, text):
        """Wait for Enter. False if the user wants to stop or nobody is there."""
        if not self.someone:
            return False
        print(text, flush=True)
        try:
            return input("> ").strip().lower() not in ("q", "quit", "exit")
        except EOFError:
            return False

    def bar(self, share, seconds_left, text):
        """Show the progress in one line, or once a minute if the output goes to a file."""
        now = time.time()
        share = min(max(share, 0.0), 1.0)
        left = f", about {duration(seconds_left)} left" if seconds_left else ""
        done = int(share * 25)
        line = f"[{'#' * done}{'.' * (25 - done)}] {100 * share:3.0f}%  {text}{left}"
        if sys.stdout.isatty():
            width = shutil.get_terminal_size((100, 20)).columns - 1
            print("\r" + line[:width].ljust(width), end="", flush=True)
            self.bar_shown = True
        elif now - self.last_bar >= 60:
            self.last_bar = now
            print(line, flush=True)

    def clear_bar(self):
        """Remove the progress line before other text is printed."""
        if self.bar_shown:
            width = shutil.get_terminal_size((100, 20)).columns - 1
            print("\r" + " " * width + "\r", end="", flush=True)
            self.bar_shown = False


def open_for_user(path):
    """Open a file or folder with the program of the system. Nothing happens if this fails."""
    try:
        if sys.platform == "darwin":
            subprocess.run(["open", str(path)], check=False, capture_output=True)
        elif os.name == "nt":
            os.startfile(str(path))
        elif os.environ.get("DISPLAY") and shutil.which("xdg-open"):
            subprocess.Popen(
                ["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
    except OSError:
        pass


def show_problems(talk, problems, folder):
    """Print all problems and write them to a file beside the workbook."""
    n = len(problems)
    out = [f"The inputs are not complete yet. {plural(n, 'problem')} found.", ""]
    if all(p.get("service") for p in problems):
        out = ["The workbook is fine, but there are no distances yet.", ""]
    for i, p in enumerate(problems, 1):
        head = f"{p['place']}. " if p.get("place") else ""
        out.append(f"{i:>2}  {head}{p['problem']}")
        out += [f"    {x}" for x in str(p.get("fix", "")).split("\n") if x]
    path = Path(folder) / "input_problems.txt"
    try:
        write_text(path, "\n".join(out) + "\n")
        out += ["", f"This list is also in {path.name}."]
    except OSError:
        pass
    talk.say()
    talk.say("\n".join(out))


def key_figures(inputs):
    """Values worked out from the inputs. A wrong unit is easy to see in them."""
    litres, kwh = 100 / inputs["ice"]["economy"], 100 * inputs["battery"]["kwh"]
    weights = [o[2] for o in inputs["orders"]]
    money, rate = inputs["currency"], inputs["usd_rate"]
    if rate and money != "USD":
        money += f", 1 USD = {shown(rate)} {money}"
    return [
        ("Currency", money),
        ("Average speed", f"{average_speed(inputs):.0f} km/h"),
        ("Conventional vehicle", f"{litres:.1f} litres per 100 km"),
        ("Electric vehicle", f"{kwh / inputs['ev']['range']:.1f} kWh per 100 km"),
        ("Average order", f"{sum(weights) / len(weights):.3g} kg"),
    ]


def show_notes(talk, inputs, notes):
    """Print what is going to be used, before the user confirms it."""
    weight = sum(o[2] for o in inputs["orders"])
    kg = f"{weight:,.0f} kg" if weight >= 100 else f"{weight:.1f} kg"
    orders, places = len(inputs["orders"]), len(inputs["places"]) - 1
    out = ["", f"The inputs are complete with {orders} orders, {places} locations, {kg}.", ""]
    out += ["Worked out from your inputs"]
    out += [f"  {label.ljust(20)}  {value}" for label, value in key_figures(inputs)]
    heads = [
        ("suggested", "Suggested values used"),
        ("left out", "Left out"),
        ("found", "Filled in with your permission"),
        ("corrected", "Corrected"),
        ("warning", "Please check"),
    ]
    for kind, head in heads:
        chosen = [n for n in notes if n["kind"] == kind]
        if not chosen:
            continue
        out += ["", f"{head} ({len(chosen)})"]
        wide = max((len(n.get("label") or "") for n in chosen), default=0)
        for n in chosen:
            if n.get("label"):
                out.append(f"  {n['label'].ljust(wide)}  {n.get('value', '')}".rstrip())
            else:
                out.append(f"  {n['text']}")
    talk.say("\n".join(out))


def same_places(kept, inputs):
    """True if distances in memory cover all locations with unchanged coordinates."""
    if not kept:
        return False
    now = inputs.get("coordinates") or {}
    return all(
        p in kept["index"] and p in now and list(now[p]) == kept["coordinates"][p]
        for p in inputs["places"]
    )


def distances_from_memory(kept, inputs):
    """Use distances again that were fetched since the program was started."""
    ix = [kept["index"][p] for p in inputs["places"]]
    for key in ("km", "min"):
        inputs[key] = [[kept[key][i][j] for j in ix] for i in ix]
    inputs["source"] = kept["source"]


def input_files(book, inputs):
    """Contents of the files that were read, for the results folder."""
    names = [ORDER_FILE] + [DISTANCE_FILE] * (inputs["source"] != "Google Maps")
    found = {x: (book.parent / x).read_bytes() for x in names if (book.parent / x).is_file()}
    return {"inputs_used.xlsx": book.read_bytes()} | found


def prepare_inputs(talk, book):
    """Repeat reading and checking until nothing is missing and the user confirms the inputs.

    Returns inputs, base, day, notes and the input files, or None if the user stops.
    """
    folder = book.parent
    kept = None
    if not book.exists():
        if book.name != WORKBOOK:
            raise ToolError(f"The workbook {book} was not found.")
        create_workbook(book)
        talk.say(f"A new workbook was created at {book}")
        talk.say("Fill in the red cells. The first page explains each step.")
        open_for_user(book)
        if not talk.wait(
            "Save and close the workbook, then press Enter. To stop, type q and press Enter."
        ):
            talk.say("Stopped. Start the program again when the workbook is filled in.")
            return None
    while True:
        talk.say(f"Reading {book.name}")
        inputs, notes, problems = read_and_check(book, talk.ask)
        base = day = None
        if inputs is not None and not problems and inputs["km"] is None:
            if same_places(kept, inputs):
                distances_from_memory(kept, inputs)
            else:
                problems = get_distances(inputs, folder, talk.ask, talk.ask_key, talk.say)
                if not problems and inputs["source"] == "openrouteservice":
                    inputs, notes, problems = read_and_check(book, talk.ask)
            if not problems and inputs["source"] == "Google Maps":
                kept = {
                    "index": {p: i for i, p in enumerate(inputs["places"])},
                    "coordinates": {p: list(inputs["coordinates"][p]) for p in inputs["places"]},
                    "km": inputs["km"],
                    "min": inputs["min"],
                    "source": inputs["source"],
                }
                more, problems = check_tables(inputs)
                notes = notes + more
        if inputs is not None and not problems:
            base = model_values(inputs)
            day, more, problems = build_day(inputs, base)
            notes = notes + more
        text = "Correct the workbook, save and close it, then press Enter to check again."
        if problems:
            show_problems(talk, problems, folder)
            if all(p.get("service") for p in problems):
                text = "Press Enter to try again."
        else:
            (folder / "input_problems.txt").unlink(missing_ok=True)
            files = input_files(book, inputs)
            show_notes(talk, inputs, notes)
            if inputs["source"] == "Google Maps":
                talk.say("\nThe distances from Google Maps are not saved.")
                talk.say("If you close the program, they have to be requested and paid again.")
            talk.say()
            reply = "y" if talk.yes else talk.ask("Are these inputs right?", ["y", "n"])
            if reply == "y":
                return inputs, base, day, notes, files
            if reply is None:
                talk.say("Nobody confirmed the inputs. Use --yes to start without a question.")
                return None
            text = "Correct the workbook, save and close it, then press Enter to check again."
        talk.say()
        if not talk.wait(f"{text}\nTo stop, type q and press Enter."):
            talk.say("Stopped. Start the program again when the inputs are corrected.")
            return None


def choose_level(talk, inputs, level):
    """Level of analysis from the command, the workbook or the user."""
    level = level or inputs["tests"].get("level")
    if level in LEVEL_TEXT:
        return level
    talk.say()
    talk.say("How much should be calculated?")
    for k, text in LEVEL_TEXT.items():
        talk.say(f"  {k}  {text}")
    reply = talk.ask("Level", [str(k) for k in LEVEL_TEXT])
    return int(reply) if reply else 1


def results_folder(folder, name):
    """A new folder for every run, named by date, time and the name of the run."""
    stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M")
    plain = re.sub(r"[^\w-]+", "_", name, flags=re.UNICODE).strip("_").lower()[:40]
    path = folder / "results" / (f"{stamp}_{plain}" if plain else stamp)
    k = 2
    while path.exists():
        path = path.with_name(f"{stamp}_{plain}_{k}" if plain else f"{stamp}_{k}")
        k += 1
    path.mkdir(parents=True)
    return path


def run_study(talk, book, level, workers):
    """Everything from the workbook to the finished report. Returns the exit code."""
    ready = prepare_inputs(talk, book)
    if ready is None:
        return 1
    inputs, base, day, notes, files = ready
    folder = book.parent
    level = choose_level(talk, inputs, level)
    values = values_table(inputs, base)
    study = Study(inputs, base, day, level, folder / "saved_runs", workers, talk.log)
    try:
        talk.say("Preparing the solver. This takes a few minutes the first time.")
        study.prepare(talk.bar)
        seconds = study.expected_seconds()
        total = sum(seconds.values())
        talk.say()
        talk.say(f"Level {level}. {LEVEL_TEXT[level]}.")
        text = f"The expected time is about {duration(total)}."
        if len(seconds) > 1:
            text += f" The first report is ready after about {duration(seconds['day'])}."
        talk.say(text)
        out = results_folder(folder, inputs["name"])
        talk.keep_log(out / "log.txt")
        for name, content in files.items():
            (out / name).write_bytes(content)
        talk.say(f"The results folder is {out}")
        kept = "Nothing is kept" if inputs["source"] == "Google Maps" else "Finished runs are kept"
        talk.say(f"Press Control and C to stop. {kept} for the next start.")
        done = None
        for stage in seconds:
            study.run(stage, talk.bar)
            talk.clear_bar()
            results = study.results()
            if any(c["result"] == "failed" for c in results["checks"]):
                talk.log("A quality check failed. " + json.dumps(results["checks"]))
            try:
                done = write_report(inputs, base, values, notes, results, out, talk.log)
                talk.say(f"The report is ready at {done['file']}")
            except ToolError as problem:
                talk.say(str(problem))
        if done is None:
            return 2
        talk.say()
        talk.say(f"Finished. All files are in {out}")
        if talk.someone and not talk.yes:
            open_for_user(done["file"])
        return 0
    finally:
        study.close()


def start(argv=None):
    """Start from the terminal."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    import argparse

    about = argparse.ArgumentParser(
        prog="depot_fleet_tool.py",
        description="Compares a conventional delivery fleet with electric fleets for one depot.",
    )
    about.add_argument(
        "workbook", nargs="?", default="", help=f"input workbook, {WORKBOOK} if it is left out"
    )
    about.add_argument("--level", type=int, choices=[1, 2, 3], help="level of analysis")
    about.add_argument("--yes", action="store_true", help="start without a question")
    about.add_argument("--workers", type=int, help="number of processor cores to use")
    about.add_argument("--version", action="version", version=f"Depot fleet tool {VERSION}")
    a = about.parse_args(argv)
    if a.workers is not None and a.workers < 1:
        about.error("--workers must be 1 or more")
    book = Path(a.workbook).expanduser() if a.workbook else Path(__file__).parent / WORKBOOK
    book = book.resolve()
    talk = Dialogue(a.yes)
    print(f"Depot fleet tool {VERSION}")
    try:
        return run_study(talk, book, a.level, a.workers)
    except KeyboardInterrupt:
        talk.say("\nStopped. Start the program again to continue.")
        return 130
    except ToolError as problem:
        talk.say(str(problem))
        return 1
    except Exception:
        details = traceback.format_exc().replace(str(Path.home()), "~")
        talk.log(details)
        path = book.parent / "error_details.txt"
        try:
            write_text(path, f"Depot fleet tool {VERSION}, {platform.platform()}\n\n{details}")
            where = f"The details are in {path}."
        except OSError:
            where = details
        talk.say(
            f"The program stopped because of an unexpected problem.\n{where}\n"
            "Please report it on the issue page of the repository."
        )
        return 3
