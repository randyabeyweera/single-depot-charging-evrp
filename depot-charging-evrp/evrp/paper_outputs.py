"""Tables 7 and 8 and Figures 4 to 7 of the paper.

Everything is drawn from the CSV files of a finished study, so the delivery data and the solver
are not needed. Colours, fonts and sizes are set in this file.
"""

import csv
import logging
import statistics
from collections import defaultdict
from pathlib import Path

from .parameters import CASE_NAME, CASES, GRID, PRICE, SCEN, SCEN_NAME

INK, EDGE, BAND = "#111111", "#555555", "#ededed"
ICEV, EV, LOADING, DC = "#de8240", "#0072b2", "#cfcfcf", "#9f3a4d"

# Cost components of Figure 4 in the order of the bars. The hatch marks the carbon cost.
COMPONENTS = [
    ("labour_cost_lkr", "Driver wages", "#ededed", None),
    ("energy_cost_lkr", "Energy", "#c98619", None),
    ("maintenance_cost_lkr", "Maintenance", "#f2d184", None),
    ("vehicle_cost_lkr", "Vehicles", "#2f3f66", None),
    ("battery_cost_lkr", "Battery", "#8db9de", None),
    ("charger_cost_lkr", "Chargers and demand charge", "#9f3a4d", None),
    ("carbon_cost_lkr", "Carbon cost", "white", "////"),
]

# Break-even grid factors of other studies in Figure 6 (kg CO2e/kWh)
OTHER_STUDIES = [
    ("Heavy trucks (Deshpande et al., 2023)", 0.53, 0.53),
    ("Heavy trucks (Khawaldeh et al., 2026)", 0.75, 0.75),
    ("Cars (Khawaldeh et al., 2026)", 0.96, 0.96),
    ("Buses (Khawaldeh et al., 2026)", 1.22, 1.22),
    ("Range for cars (Knobloch et al., 2020)", 0.70, 1.50),
]


def read(path):
    """Read a CSV file and convert numbers."""

    def value(x):
        """Return a number where possible."""
        try:
            return float(x)
        except ValueError:
            return x

    with open(path, newline="", encoding="utf-8") as fh:
        return [{k: value(v) for k, v in r.items()} for r in csv.DictReader(fh)]


def signed(x, digits=1):
    """Format a difference with its sign."""
    return f"{x:+.{digits}f}".replace("-", "\u2212")


def investment(r):
    """Purchase price of vehicles, batteries and chargers in LKR million."""
    if r["scenario"] == "S1":
        return r["vehicles"] * PRICE["icev"] / 1e6
    charger = PRICE["dc_charger"] if r["scenario"] == "S4" else PRICE["ac_charger"]
    extra = r["battery_extension_kwh"] * PRICE["battery_per_kwh"]
    return (r["vehicles"] * (PRICE["ev"] + extra) + r["chargers"] * charger) / 1e6


class PaperOutputs:
    """Writes the tables and figures from the results in a folder."""

    def __init__(self, data, out):
        self.data, self.out = Path(data), Path(out)
        self.best = defaultdict(dict)
        for r in read(self.data / "best_solutions.csv"):
            self.best[r["problem"]][r["scenario"]] = r
        self.day = self.best["day"]
        self.cases = [c for c in CASES if c in self.best]
        self.tests = {k: v for k, v in self.best.items() if k.startswith("v")}

    def all(self):
        """Write every table and figure."""
        self.table7()
        self.table8()
        self.start_plots()
        self.figure4()
        self.figure5()
        self.figure6()
        self.figure7()

    def change(self, problem, scenario):
        """Difference in total cost from S1 in per cent."""
        b = self.best[problem]
        return 100 * (b[scenario]["total_cost_lkr"] / b["S1"]["total_cost_lkr"] - 1)

    def write(self, name, header, rows):
        """Write one table as CSV."""
        (self.out / "tables").mkdir(parents=True, exist_ok=True)
        with open(self.out / "tables" / f"{name}.csv", "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows)

    def table7(self):
        """Table 7. Results for the selected day."""
        have = [s for s in SCEN if s in self.day]
        base = self.day["S1"]

        def row(label, f, digits=0, electric=False):
            """One row with a value per scenario."""
            cells = []
            for s in have:
                x = None if electric and s == "S1" else f(self.day[s])
                cells.append("-" if x is None or x == "" else f"{x:.{digits}f}")
            return [label] + cells

        def total(*keys):
            """Sum of several columns."""
            return lambda r: sum(r[k] for k in keys)

        def against(key):
            """Difference from S1 in per cent."""
            return lambda r: 100 * (r[key] / base[key] - 1)

        direct = total("labour_cost_lkr", "energy_cost_lkr", "maintenance_cost_lkr")
        rows = [
            row("Direct operating cost (LKR/day)", direct),
            row("Ownership cost (LKR/day)", total("vehicle_cost_lkr", "battery_cost_lkr")),
            row("Charging equipment (LKR/day)", total("charger_cost_lkr"), 0, True),
            row("Operational cost (LKR/day)", total("operational_cost_lkr")),
            row("Carbon cost (LKR/day)", total("carbon_cost_lkr")),
            row("Total cost (LKR/day)", total("total_cost_lkr")),
            row("Operational cost per order (LKR)", lambda r: r["operational_cost_lkr"] / 202, 1),
            row(
                "Operational cost, difference from S1 (%)", against("operational_cost_lkr"), 1, True
            ),
            row("Total cost, difference from S1 (%)", against("total_cost_lkr"), 1, True),
            row("Vehicles", total("vehicles")),
            row("Battery per vehicle (kWh)", total("battery_kwh"), 1, True),
            row("Chargers", total("chargers"), 0, True),
            row("Investment in vehicles and chargers (LKR million)", investment, 1),
            row("Trips", total("trips")),
            row("Total distance (km)", total("distance_km"), 1),
            row("Energy charged between trips (kWh)", total("daytime_charging_kwh"), 1, True),
            row("Emissions (kg CO2e/day)", total("emissions_kg_co2e"), 1),
            row(
                "Break-even grid factor (kg CO2e/kWh)",
                lambda r: r["break_even_grid_factor"],
                2,
                True,
            ),
            row("Average total cost of all runs (LKR/day)", lambda r: r["average_total_cost_lkr"]),
            row("Gap to the lower bound (%)", lambda r: r["gap_percent"], 1),
        ]
        self.write("Table_7", ["Metric"] + [SCEN_NAME[s] for s in have], rows)

    def table8(self):
        """Table 8. Results of the sensitivity analysis."""
        ev = SCEN[1:]
        rows = []
        for p in ["day"] + self.cases:
            b = self.best[p]
            rows.append(
                [CASE_NAME[p], f"{b['S1']['total_cost_lkr']:.0f}"]
                + [f"{self.change(p, s):.1f}" if s in b else "-" for s in ev]
                + [f"{b[s]['vehicles']:.0f}" if s in b else "-" for s in SCEN]
                + [f"{b['S5']['battery_kwh']:.1f}" if "S5" in b else "-"]
            )
        self.write(
            "Table_8",
            ["Case", "S1 total cost (LKR/day)"]
            + [f"{s} difference from S1 (%)" for s in ev]
            + [f"{s} vehicles" for s in SCEN]
            + ["S5 battery (kWh)"],
            rows,
        )

    def start_plots(self):
        """Set the plot style."""
        logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        self.plt = plt
        plt.rcParams.update(
            {
                "font.family": "sans-serif",
                "font.sans-serif": ["Arial", "Liberation Sans", "Helvetica", "DejaVu Sans"],
                "font.size": 8,
                "mathtext.default": "regular",
                "text.color": INK,
                "axes.labelcolor": INK,
                "axes.labelsize": 9,
                "axes.linewidth": 0.7,
                "axes.spines.top": False,
                "axes.spines.right": False,
                "hatch.linewidth": 0.6,
                "legend.frameon": False,
                "pdf.fonttype": 42,
            }
        )
        (self.out / "figures").mkdir(parents=True, exist_ok=True)

    def save(self, fig, number):
        """Save a figure as PDF and as PNG at 600 dpi."""
        for kind in ("pdf", "png"):
            info = {"CreationDate": None} if kind == "pdf" else None  # same file at every run
            fig.savefig(self.out / "figures" / f"Figure_{number}.{kind}", dpi=600, metadata=info)
        self.plt.close(fig)

    def figure4(self):
        """Figure 4. Daily cost by scenario."""
        fig, (a, b) = self.plt.subplots(1, 2, figsize=(6.77, 3.385), width_ratios=[1, 1.435])
        fig.subplots_adjust(left=0.18, right=0.985, top=0.92, bottom=0.30, wspace=0.18)
        have = [s for s in SCEN if s in self.day]
        base = self.day["S1"]
        for y, s in enumerate(have):
            r, x, up, down = self.day[s], 0.0, 0.0, 0.0
            for key, label, color, hatch in COMPONENTS:
                look = dict(height=0.58, color=color, hatch=hatch, edgecolor=EDGE, linewidth=0.5)
                a.barh(y, r[key], left=x, label=label if y == 0 else None, **look)
                x += r[key]
                d = r[key] - base[key]
                if s != "S1" and abs(d) > 25:
                    b.barh(y, d, left=up if d > 0 else down, **look)
                    up, down = (up + d, down) if d > 0 else (up, down + d)
            a.text(x + 250, y, f"{x:,.0f}", va="center")
            if s != "S1":
                net = r["total_cost_lkr"] - base["total_cost_lkr"]
                b.plot(net, y, "D", ms=6, mfc="white", mec=INK, mew=1.3, zorder=5)
        a.set(xlim=(0, 17000), xticks=[0, 5000, 10000, 15000], xlabel="Total cost (LKR/day)")
        a.set_yticks(range(len(have)), [SCEN_NAME[s] for s in have])
        a.tick_params(axis="y", length=0)
        b.set(
            xlabel="Difference from the conventional fleet (LKR/day)",
            xticks=range(-3000, 4000, 1000),
        )
        b.set_yticks([])
        b.spines["left"].set_visible(False)
        b.axvline(0, color=INK, lw=1, zorder=4)
        b.grid(axis="x", color="#e0e0e0", lw=0.6)
        b.set_axisbelow(True)
        for ax in (a, b):
            ax.set_ylim(len(have) - 0.45, -0.55)
            ax.xaxis.set_major_formatter(lambda v, _: f"{v:,.0f}".replace("-", "\u2212"))
        fig.text(0.006, 0.95, "(a)", weight="bold", size=9)
        fig.text(0.53, 0.95, "(b)", weight="bold", size=9)
        handles, _ = a.get_legend_handles_labels()
        net = self.plt.Line2D([], [], marker="D", ls="", ms=6, mfc="white", mec=INK, mew=1.3)
        net.set_label("Net difference")
        order = [0, 3, 1, 4, 2, 5, 6]
        fig.legend(
            handles=[handles[i] for i in order] + [net],
            loc="lower center",
            ncol=4,
            fontsize=8,
            columnspacing=2.2,
        )
        self.save(fig, 4)

    def figure5(self):
        """Figure 5. One day of operation in each scenario."""
        steps = defaultdict(list)
        for r in read(self.data / "selected_day_schedule.csv"):
            steps[r["scenario"], int(r["vehicle"])].append(r)
        same = "S3" in self.day and self.day["S3"]["same_solution_as_s2"] == "yes"
        groups = [s for s in SCEN if s in self.day and not (s == "S3" and same)]
        count = sum(k[0] in groups for k in steps)
        fig, ax = self.plt.subplots(figsize=(6.77, 0.38 * count + 1.27))
        fig.subplots_adjust(left=0.25, right=0.965, top=0.95, bottom=0.87 / (0.38 * count + 1.27))
        y, h = 0.0, 0.84
        for s in groups:
            top = y + 0.62
            ax.text(-4.1, top, SCEN_NAME[s] + ("\n" + SCEN_NAME["S3"] if s == "S2" and same else ""),
                    va="center" if not (s == "S2" and same) else "top", size=9)  # fmt: skip
            capacity = 0.9 * self.day[s]["battery_kwh"] if s != "S1" else 1.0
            for v in sorted(k[1] for k in steps if k[0] == s):
                base = y + 1
                ax.text(-0.2, base - h / 2, str(v), ha="right", va="center")
                ax.add_patch(self.plt.Rectangle((0, base - h), 12, h, color="#f4f4f4", lw=0))
                for r in steps[s, v]:
                    a, b = r["start_h"], r["end_h"]
                    if r["activity"] == "charging":
                        ax.add_patch(
                            self.plt.Rectangle((a, base - h), b - a, h, color=DC, lw=0, zorder=4)
                        )
                        ax.text(a - 0.08, base - h + 0.17, f"{r['energy_kwh']:.1f} kWh", color=DC,
                                ha="right", va="center")  # fmt: skip
                        continue
                    ax.add_patch(self.plt.Rectangle((a - 1 / 3, base - h), 1 / 3, h, fc=LOADING,
                                                    ec="#8f8f8f", lw=0.6, zorder=3))  # fmt: skip
                    label = f"{r['distance_km']:.0f} km"
                    if s == "S1":
                        ax.add_patch(
                            self.plt.Rectangle((a, base - h), b - a, h, fc=ICEV, ec="white", lw=0.8)
                        )
                        ax.text((a + b) / 2, base - h / 2, label, ha="center", va="center")
                    else:
                        p, q = (
                            h * r[f"battery_at_{k}_kwh"] / capacity for k in ("departure", "return")
                        )
                        ax.fill([a, a, b, b], [base, base - p, base - q, base], color=EV, lw=0)
                        inside = p > 0.32
                        ax.text(a + 0.1, base - (0.18 if inside else p + 0.17), label, va="center",
                                color="white" if inside else INK)  # fmt: skip
                y += 1
            y += 0.37
        ax.text(-0.2, -0.1, "Vehicle", ha="right", va="center")
        ax.set(xlim=(0, 12), ylim=(y - 0.37, 0.16), xlabel="Time of day")
        ax.set_xticks(range(13), [f"{9 + t}:00" for t in range(13)])
        ax.set_yticks([])
        ax.spines["left"].set_visible(False)
        patch = self.plt.matplotlib.patches.Patch
        fig.legend(
            handles=[
                patch(fc=ICEV, label="ICEV trip"),
                patch(fc=EV, label="EV trip, height shows battery level"),
                patch(fc=LOADING, ec="#8f8f8f", label="Loading"),
                patch(fc=DC, label="DC charging"),
            ],
            loc="lower center",
            ncol=4,
            columnspacing=2.5,
        )
        self.save(fig, 5)

    def figure6(self):
        """Figure 6. Break-even grid factor."""
        ev = [s for s in SCEN[1:] if s in self.day]
        s1 = self.day["S1"]["emissions_kg_co2e"]

        def factors(problems):
            """Break-even grid factors of all electric solutions of the problems."""
            return [
                self.best[p][s]["break_even_grid_factor"]
                for p in problems
                for s in SCEN[1:]
                if s in self.best[p]
            ]

        kwh = statistics.mean(s1 / self.day[s]["break_even_grid_factor"] for s in ev)
        cross = s1 / kwh
        grid = list(GRID.values())
        fig = self.plt.figure(figsize=(6.77, 3.1))
        a = fig.add_axes([0.087, 0.20, 0.332, 0.705])
        b = fig.add_axes([0.762, 0.20, 0.221, 0.705])
        for ax in (a, b):
            ax.axvspan(min(grid), max(grid), color=BAND, lw=0)
            ax.set(xlim=(0, 2), xlabel="Grid emission factor\n(kg CO$_2$e/kWh)")
            ax.set_xticks([0, 0.5, 1, 1.5, 2], ["0", "0.5", "1.0", "1.5", "2.0"])
        a.plot([0, 2], [s1, s1], color="#d55e00", lw=2)
        a.plot([0, 2], [0, 2 * kwh], color=EV, lw=2)
        a.plot(cross, s1, "D", ms=6.5, mfc="white", mec=INK, mew=1.4, zorder=5)
        a.set(ylim=(0, 60), ylabel="Fleet emissions (kg CO$_2$e/day)")
        a.text(0.03, s1 + 3, "Conventional fleet", color="#a34700", va="center")
        a.text(1.13, 27.5, "Electric fleets", color=EV, va="center")
        a.text(2, s1 - 4.3, "Break-even", ha="right", va="center")
        a.text(0.72, 62, "Sri Lankan grid", color="#444444", ha="center", va="center")
        energy = [c for c in self.cases if c.startswith("energy")]
        rows = [("Sri Lankan grid", None, None, None)]
        names = ("Average", "Combined margin", "Operating margin")
        rows += [(n, g, g, "#8a8a8a") for n, g in zip(names, grid)]
        rows += [
            ("Break-even, this study", None, None, None),
            ("Selected day", cross, cross, "day"),
        ]
        for label, group in (
            (f"Range over {len(self.tests)} test problems", list(self.tests)),
            ("Range for EV energy use \u00b120%", energy),
        ):
            v = factors(group)
            if v:
                rows.append((label, min(v), max(v), EV))
        rows.append(("Break-even, other studies", None, None, None))
        rows += [(n, lo, hi, "#333333") for n, lo, hi in OTHER_STUDIES]
        y = 0.0
        for label, lo, hi, color in rows:
            head = lo is None
            y += 1.33 if head and y else 1.0
            b.text(-2.71 if head else -2.58, y, label, weight="bold" if head else None, va="center")
            if head:
                continue
            if color == "day":
                b.plot(lo, y, "D", ms=6.5, mfc="white", mec=INK, mew=1.4)
            elif hi - lo < 0.001:
                b.plot(lo, y, "o", ms=5, color=color)
            else:
                b.barh(y, hi - lo, left=lo, height=0.36, color=color)
        b.set_ylim(y + 0.75, 0.38)
        b.set_yticks([])
        b.spines["left"].set_visible(False)
        fig.text(0.006, 0.95, "(a)", weight="bold", size=9)
        fig.text(0.459, 0.95, "(b)", weight="bold", size=9)
        self.save(fig, 6)

    def figure7(self):
        """Figure 7. Total cost of the electric options by order volume and delivery distance."""
        from matplotlib.colors import LinearSegmentedColormap, Normalize

        cells = defaultdict(list)
        for p, b in self.tests.items():
            cells[int(b["S1"]["delivery_points"]), int(b["S1"]["distance_level_km"])].append(p)
        sizes, levels = (sorted({k[i] for k in cells}) for i in (0, 1))
        colors = ["#1f6fb2", "#ffffff", "#d0691a"]
        scale, norm = LinearSegmentedColormap.from_list("cost", colors), Normalize(-20, 20)
        fig, axes = self.plt.subplots(1, 4, figsize=(6.77, 2.36))
        fig.subplots_adjust(left=0.082, right=0.993, top=0.88, bottom=0.34, wspace=0.095)

        def lowest(ps):
            """Scenario with the lowest median total cost. The simpler option wins a tie."""
            m = {
                s: statistics.median(
                    self.best[p][s]["total_cost_lkr"] if s in self.best[p] else float("inf")
                    for p in ps
                )
                for s in SCEN
            }
            least = min(m.values())
            return next(s for s in ("S1", "S2", "S3", "S5", "S4") if m[s] <= least + 0.01)

        for k, (ax, s) in enumerate(zip(axes, SCEN[1:])):
            for i, n in enumerate(sizes):
                for j, d in enumerate(levels):
                    v = [self.change(p, s) for p in cells[n, d] if s in self.best[p]]
                    if not v:
                        continue
                    x = statistics.median(v)
                    box = self.plt.Rectangle(
                        (j - 0.475, i - 0.475), 0.95, 0.95, fc=scale(norm(x)), lw=0
                    )
                    ax.add_patch(box)
                    ax.text(j, i, signed(x), ha="center", va="center")
                    if lowest(cells[n, d]) == s:
                        frame = dict(fill=False, ec=INK, lw=1.6, zorder=5)
                        ax.add_patch(self.plt.Rectangle((j - 0.46, i - 0.46), 0.92, 0.92, **frame))
            ax.set(xlim=(-0.5, len(levels) - 0.5), ylim=(len(sizes) - 0.5, -0.5))
            ax.set_xticks(range(len(levels)), levels)
            ax.set_yticks(range(len(sizes)), sizes if k == 0 else [])
            ax.tick_params(length=0)
            ax.spines[:].set_visible(False)
            ax.set_title("       " + SCEN_NAME[s], loc="left", size=9)
            ax.text(-0.5, -0.63, f"({'abcd'[k]})", weight="bold", size=9, va="bottom")
        axes[0].set_ylabel("Delivery points per day")
        fig.text(0.54, 0.225, "Mean distance from the depot (km)", ha="center", size=9)
        fig.text(
            0.088,
            0.06,
            "Difference in total cost from\nthe conventional fleet (%)",
            linespacing=1.1,
        )
        bar = fig.add_axes([0.32, 0.095, 0.305, 0.042])
        cb = fig.colorbar(
            self.plt.cm.ScalarMappable(norm, scale), cax=bar, orientation="horizontal", extend="max"
        )
        cb.set_ticks([-20, -10, 0, 10, 20], labels=["\u221220", "\u221210", "0", "+10", "+20"])
        cb.ax.tick_params(length=2, pad=1.5)
        key = self.plt.matplotlib.patches.Patch(
            fill=False, ec=INK, lw=1.6, label="Lowest total cost"
        )
        fig.legend(handles=[key], loc=(0.70, 0.055), handlelength=1.3, handleheight=1.3)
        self.save(fig, 7)
