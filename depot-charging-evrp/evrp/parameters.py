"""Model parameters (Table 5), sensitivity cases and run lengths.

All input values of the study are set in this file.
"""

import collections

VERSION = "1.0.0"

BASE = dict(
    # Times
    stop_min=4.0,  # time per delivery stop (min)
    extra_order_min=1.0,  # extra time per additional order at the same stop (min)
    load_min=20.0,  # loading time before each trip (min)
    work_h=12.0,  # length of the working day (h)
    night_h=12.0,  # time available for overnight charging (h)
    # Drivers
    wage=333.0,  # LKR per hour
    min_paid_h=6.0,  # least paid time per vehicle (h)
    # Conventional vehicle
    ice_Q=750.0,  # payload capacity (kg)
    f0=0.0493,  # fuel use when empty (L/km)
    f1=0.0000168,  # extra fuel use per kg of load (L/km/kg)
    f_idle=0.28,  # fuel use while idling (L/h)
    diesel=121.0,  # LKR per litre
    ice_F=877.0,  # ownership cost (LKR per day)
    ice_maint=1.66,  # maintenance (LKR/km)
    phi_F=3.36,  # well-to-wheel emissions (kg CO2e/L)
    # Electric vehicle
    ev_Q=688.0,  # payload capacity (kg)
    e0=0.0916,  # energy use when empty (kWh/km)
    e1=0.0000498,  # extra energy use per kg of load (kWh/km/kg)
    aux_kw=0.1,  # auxiliary power (kW)
    battery=12.4,  # nominal battery size (kWh)
    usable=0.90,  # usable share of the battery
    margin=0.10,  # energy margin of each trip
    plug_min=3.0,  # time to plug in and unplug (min)
    eta=0.92,  # charging efficiency
    ev_F=414.0,  # ownership cost without battery (LKR per day)
    ev_maint=1.14,  # maintenance (LKR/km)
    phi_E=0.50,  # grid emission factor, national average (kg CO2e/kWh)
    # Charging
    ac_kw=3.0,  # AC charger power (kW)
    dc_kw=27.0,  # DC charger power (kW)
    dc_bulk_share=0.80,  # battery level at which DC charging slows down
    dc_tail_min=16.0,  # time from that level to full (min)
    charger_ac=37.0,  # AC charger (LKR per day)
    charger_dc=1184.0,  # DC charger (LKR per day)
    demand=36.2,  # maximum demand charge (LKR per kW and day)
    day_price=21.80,  # electricity by day (LKR/kWh)
    night_price=18.70,  # electricity by night (LKR/kWh)
    # Battery cost
    bat_day=312.0,  # calendar ageing of the standard battery (LKR per day)
    wear_ac=30.9,  # cycling wear with AC charging (LKR/kWh)
    wear_dc=33.9,  # cycling wear with DC charging (LKR/kWh)
    # Carbon
    scc=37.5,  # social cost of carbon (LKR/kg CO2e)
    # Larger battery (S5)
    kg_per_kwh=8.7,  # added mass per kWh of battery (kg)
    max_extra=24,  # largest battery extension tested (kWh)
)

# Purchase prices (LKR), used for the investment in Table 7
PRICE = dict(
    icev=2_740_000,  # conventional vehicle
    ev=1_960_000,  # electric vehicle with the standard battery
    battery_per_kwh=61_700,  # added battery capacity
    ac_charger=90_000,
    dc_charger=2_900_000,
)

# Grid emission factors (kg CO2e/kWh)
GRID = {"Average": 0.50, "Combined margin": 0.86, "Operating margin": 0.95}

# Costs without import taxes
NO_TAX = dict(ice_F=518.5, ev_F=304.3, bat_day=249.9, wear_ac=24.68, wear_dc=27.15)

SCEN = ["S1", "S2", "S3", "S4", "S5"]
SCEN_NAME = {
    "S1": "S1 Conventional",
    "S2": "S2 Overnight AC",
    "S3": "S3 Daytime AC",
    "S4": "S4 Daytime DC",
    "S5": "S5 Larger battery",
}

# Sensitivity cases (Section 4.3)
CASES = collections.OrderedDict(
    [
        ("stop3", dict(stop_min=3.0)),
        ("stop5", dict(stop_min=5.0)),
        ("stop6", dict(stop_min=6.0)),
        ("energy-20", dict(energy=0.8)),
        ("energy-10", dict(energy=0.9)),
        ("energy+10", dict(energy=1.1)),
        ("energy+20", dict(energy=1.2)),
        ("notax", dict(NO_TAX)),
    ]
)
CASE_NAME = {
    "day": "Base case",
    "stop3": "3 min per stop",
    "stop5": "5 min per stop",
    "stop6": "6 min per stop",
    "energy-20": "EV energy use -20%",
    "energy-10": "EV energy use -10%",
    "energy+10": "EV energy use +10%",
    "energy+20": "EV energy use +20%",
    "notax": "Without import taxes",
}

# Shortest distance (km) found by HGS-CVRP for each payload capacity (kg)
REF_DISTANCE = {750: 210.8, 688: 215.4}


def plan_of_runs(test):
    """Return the number and length of the runs for the short test or the full study.

    Run times are in seconds per delivery point.
    """
    if test:
        return dict(
            day_seeds=2,
            seeds=1,
            day_sec=0.12,
            sec=0.10,
            sizes=[25, 50],
            levels=[4, 16],
            groups=1,
            cases=["stop5", "energy+20", "notax"],
            bench=2,
            bench_seeds=1,
            bench_sec=0.10,
            exact=2,
            curve=2,
            bound_groups=1,
        )
    return dict(
        day_seeds=10,
        seeds=3,
        day_sec=2.4,
        sec=1.2,
        sizes=[25, 50, 100, 150],
        levels=[4, 8, 12, 16],
        groups=5,
        cases=list(CASES),
        bench=10,
        bench_seeds=3,
        bench_sec=2.4,
        exact=8,
        curve=7,
        bound_groups=1,
    )
