"""Tests of the report with 14 invented sets of results, one for each outcome."""

import csv
import io
import json
import re
import warnings

import pypdf
import pytest
from invented_results import CASES, empty_cell, invented_case, set_option
from openpyxl import load_workbook

import depot_fleet_tool as tool


@pytest.fixture(scope="module", autouse=True)
def small_pictures():
    """Pictures with few dots, so the tests are fast. The PDF files stay the same."""
    size, tool.FIGURE_DPI = tool.FIGURE_DPI, 50
    yield
    tool.FIGURE_DPI = size


@pytest.fixture(scope="module")
def reports(tmp_path_factory):
    """Write a report only once and keep it for all tests."""
    done = {}

    def write(name):
        """Report of one invented case with its log."""
        if name not in done:
            case, log = invented_case(name), []
            folder = tmp_path_factory.mktemp(name)
            done[name] = case, write_case(case, folder, log), folder, log
        return done[name]

    return write


def write_case(case, folder, log):
    """Write the report of a case."""
    keys = ("inputs", "base", "values", "notes", "results")
    return tool.write_report(*(case[k] for k in keys), folder, log.append)


def page_text(path):
    """Text of all pages without line breaks."""
    return " ".join(" ".join(p.extract_text().split()) for p in pypdf.PdfReader(path).pages)


def facts_of(case):
    """View and facts of a case, as the report collects them."""
    view = tool.compare_fleets(case["inputs"], case["results"])
    parts = (case[k] for k in ("inputs", "values", "notes", "results"))
    return view, tool.collect_facts(*parts, view, "2026-01-01")


def said(case):
    """Main results and small lines of a case as one text for each page, without a report."""
    view, facts = facts_of(case)
    titles, lines, _ = tool.choose_titles(case["inputs"], case["results"], case["notes"], view)
    fill = lambda text: facts.fill(text).replace("\u00a0", " ").replace(tool.MINUS, "-")
    return {n: "\n".join(map(fill, [titles[n]] + lines[n])) for n in titles}


@pytest.mark.parametrize("name", CASES)
def test_report_says_what_the_results_show(name, reports):
    case, done, folder, log = reports(name)
    assert done["file"] == folder / "report.pdf"
    for page, words in case["titles"].items():
        assert words in done["titles"][page]
    text = page_text(done["file"])
    for words in case["lines"]:
        assert words in text
    view, _ = facts_of(case)
    assert ("The lower bound proves" in text.split("Total cost per day")[0]) == (
        view["verdict"] in ("electric", "conventional") and not view["unproven"]
    )
    for gap in ("{", "}", " nan", "None"):
        assert gap not in text
    assert not [line for line in log if line.startswith("layout")]
    assert all(line.isascii() for line in log)


@pytest.mark.parametrize("name", CASES)
def test_files(name, reports):
    case, done, folder, _ = reports(name)
    assert sorted(p.name for p in folder.iterdir()) == [
        "data",
        "figures",
        "report.pdf",
        "results.xlsx",
    ]
    figures = {p.name for p in (folder / "figures").iterdir()}
    assert {"daily_cost.pdf", "daily_cost.png", "one_day.pdf", "one_day.png"} <= figures
    with open(folder / "data" / "comparison.csv", encoding="utf-8-sig", newline="") as fh:
        rows = {row[0]: row[1:] for row in csv.reader(fh)}
    total = next(v for k, v in rows.items() if k.startswith("Total cost ("))
    exact = case["results"]["day"]["S1"]["total"]
    if case["inputs"]["source"] == "Google Maps":
        exact = round(exact)
    assert float(total[0]) == pytest.approx(exact, rel=1e-9)
    sheets = load_workbook(folder / "results.xlsx").sheetnames
    assert sheets[:2] == ["Comparison", "Routes"]
    assert ("Map" in sheets) == bool(case["results"]["map"])


@pytest.mark.parametrize("name", CASES)
def test_invented_results_are_consistent(name):
    case = invented_case(name)
    json.dumps(case["results"])
    tool.check_results(case["results"])
    for option in case["results"]["day"].values():
        if option["status"] == "solved":
            stops = [s for v in option["plan"] for t in v["trips"] for s in t["stops"]]
            assert sorted(stops) == case["inputs"]["places"][1:]
    day = case["results"]["day"]
    if {day["S2"]["status"], day["S3"]["status"]} == {"solved"}:  # else S2 could use the plan
        assert day["S3"]["vehicles"] >= day["S2"]["vehicles"] or day["S3"]["charged_day_kwh"] > 0


def test_pages_without_results_are_left_out(reports):
    _, done, _, log = reports("no_electric_option")
    assert 5 not in done["titles"] and 6 not in done["titles"]
    text = page_text(done["file"])
    assert tool.MAIN_TITLES[5] not in text and tool.MAIN_TITLES[6] not in text
    assert any("page 5 left out" in line for line in log)


def test_a_stopped_run_names_the_finished_stage(reports):
    _, done, _, _ = reports("stopped_early")
    text = page_text(done["file"])
    assert "This report covers the day. It does not include the tests and the map." in text


def test_without_a_carbon_price_the_carbon_cost_is_not_shown(reports):
    _, done, folder, _ = reports("conventional_cheaper")
    text = page_text(done["file"])
    assert "Operating cost per day" not in text and "Carbon cost" not in text
    assert "No carbon price was specified" in text


def test_all_vehicles_are_shown(reports):
    _, _, folder, _ = reports("forty_vehicles")
    figures = {p.name for p in (folder / "figures").iterdir()}
    assert {"one_day.pdf", "one_day_part_2.pdf", "one_day_part_4.pdf"} <= figures


def test_equal_plans_are_shown_once(reports):
    _, _, _, log = reports("equal_plans")
    assert "equal plans: S3 = S2, shown once" in log


def test_distances_from_google_maps_are_not_written(reports):
    _, done, folder, _ = reports("carbon_decides")
    assert not (folder / "data" / "distances_used.csv").exists()
    assert "Distances and travel times from Google Maps" in page_text(done["file"])
    _, done, folder, _ = reports("electric_not_proven")
    assert (folder / "data" / "distances_used.csv").exists()
    assert "\u00a9 openrouteservice.org by HeiGIT" in page_text(done["file"])


@pytest.mark.parametrize(
    "change, bound, verdict, unproven, maybe",
    [
        (-1.06, 1e9, "electric", [], []),
        (-1.04, 1e9, "same", [], []),
        (1.04, 1e9, "same", [], []),
        (1.06, 1e9, "conventional", [], []),
        (-5.0, None, "electric", ["S1"], ["S2", "S3", "S4"]),
        (5.0, None, "conventional", ["S2", "S3", "S4", "S5"], []),
    ],
)
def test_rules_of_the_first_title(change, bound, verdict, unproven, maybe):
    case = invented_case("electric_proven")
    day = case["results"]["day"]
    for s, option in day.items():
        option["total"] = 1000.0 if s == "S1" else 1000.0 + 10 * change + (s != "S5") * 50
        option["bound"] = bound
    view = tool.compare_fleets(case["inputs"], case["results"])
    found = view["best"], view["verdict"], view["unproven"], view["maybe"]
    assert found == ("S5", verdict, unproven, maybe)


def test_a_bound_equal_to_the_cost_proves_nothing():
    case = invented_case("electric_proven")
    day = case["results"]["day"]
    day["S1"]["bound"] = day["S5"]["total"]
    assert tool.compare_fleets(case["inputs"], case["results"])["unproven"] == ["S1"]


def test_carbon_can_decide_for_the_conventional_fleet():
    case = invented_case("conventional_cheaper")
    case["inputs"]["carbon_tonne"] = 1.0
    day = case["results"]["day"]
    day["S5"]["operating"] = day["S1"]["operating"] - 100
    view = tool.compare_fleets(case["inputs"], case["results"])
    assert view["carbon_decides"]
    title = tool.title_cost(day, view)
    assert "only because of the carbon price" in title and title.endswith("lower.")


def checker(case, folder):
    """A function that checks a finished PDF against the results of a case."""
    view, facts = facts_of(case)
    titles, lines, alerts = tool.choose_titles(case["inputs"], case["results"], case["notes"], view)
    tables = tool.report_tables(case["values"], case["results"], view, facts)
    with tool.chart_style():
        drawn = tool.draw_charts(facts, view, case["inputs"], case["results"], print)
        charts = tool.save_charts(drawn, folder)
    pages = tool.write_pages(
        io.BytesIO(), case["inputs"], case["notes"], case["results"], view, facts, titles, lines,
        alerts, tables, charts,
    )  # fmt: skip
    return lambda path: tool.check_report(path, pages, charts, facts, [tool.MAIN_TITLES[1]])[1]


def test_a_wrong_number_in_the_pdf_is_found(reports, tmp_path):
    case, done, _, _ = reports("no_larger_battery")
    good, check = tmp_path / "good.pdf", checker(case, tmp_path / "again")
    _, facts = facts_of(case)
    writer = pypdf.PdfWriter(clone_from=done["file"])
    wrong = facts["S2.total"].text.encode(), b"46.99"
    dates = pypdf.PdfReader(done["file"]).pages[0].extract_text()
    today = next(word for word in dates.split() if word.count("-") == 2).encode()

    def replace(old, new, pages):
        """Replace a text in the page contents."""
        count = 0
        for page in pages:
            content = page.get_contents()
            data = content.get_data()
            count += data.count(old)
            content.set_data(
                data.replace(old, new, 1) if len(pages) == 1 else data.replace(old, new)
            )
            page.replace_contents(content)
        return count

    assert replace(today, b"2026-01-01", writer.pages) == len(writer.pages)
    writer.write(good)
    assert check(good) == []
    assert replace(b"Comparison of total cost", b"Comparison of total mass", [writer.pages[0]]) > 0
    writer.write(good)  # another word is a remark, and the report is kept
    assert "Comparisonoftotalcost" in str(check(good))
    assert replace(*wrong, [writer.pages[0]]) > 0
    bad = tmp_path / "bad.pdf"
    writer.write(bad)
    with pytest.raises(tool.ToolError, match="S2.total"):
        check(bad)
    writer = pypdf.PdfWriter(clone_from=good)
    writer.remove_page(len(writer.pages) - 1)
    writer.write(bad)
    with pytest.raises(tool.ToolError, match="pages"):
        check(bad)


@pytest.mark.parametrize("name", ["electric_proven", "carbon_decides"])
def test_the_workbook_shows_the_facts(name, reports):
    case, _, folder, _ = reports(name)
    view, facts = facts_of(case)
    tables = tool.report_tables(case["values"], case["results"], view, facts)
    book, count = load_workbook(folder / "results.xlsx"), 0
    for title, names, _ in tool.SHEETS:
        row = 4
        for number, table in enumerate(n for n in names if n in tables and tables[n][1]):
            row += 3 if number else 0
            for cells in [tables[table][0]] + tables[table][1]:
                found = [book[title].cell(row, i).value for i in range(1, len(cells) + 1)]
                values = [tool.cell_value(facts, text) for text in cells]
                empty = (None, "", "-")
                assert [x for x in found if x not in empty] == [
                    x for x, _ in values if x not in empty
                ]
                count += sum(form is not None for _, form in values)
                row += 1
            row -= 1
    assert count > 500


def test_a_failed_check_keeps_the_last_report(tmp_path, monkeypatch):
    case, log = invented_case("stopped_early"), []
    done = write_case(case, tmp_path, log)
    before = done["file"].read_bytes()

    def fail(*_):
        raise tool.report_failed("Test.")

    monkeypatch.setattr(tool, "check_report", fail)
    with pytest.raises(tool.ToolError, match="not kept"):
        write_case(case, tmp_path, log)
    assert done["file"].read_bytes() == before
    assert not (tmp_path / "report_unfinished").exists()


def test_costs_that_do_not_add_up_stop_the_report(tmp_path):
    case = invented_case("stopped_early")
    case["results"]["day"]["S2"]["parts"]["energy"] += 5
    with pytest.raises(tool.ToolError, match="not the sum"):
        write_case(case, tmp_path, [])
    case = invented_case("stopped_early")
    del case["results"]["day"]["S2"]["co2"]
    with pytest.raises(tool.ToolError, match="no value for co2"):
        write_case(case, tmp_path, [])


def test_an_open_report_gets_a_new_name(tmp_path, monkeypatch):
    case, log, move = invented_case("stopped_early"), [], tool.os.replace

    def locked(source, target):
        """Behave like Windows when report.pdf is open."""
        if str(target).endswith("report.pdf"):
            raise PermissionError(13, "in use")
        return move(source, target)

    monkeypatch.setattr(tool.os, "replace", locked)
    done = write_case(case, tmp_path, log)
    assert done["file"] == tmp_path / "report_2.pdf" and done["file"].exists()
    assert "report.pdf is open in another program, saved as report_2.pdf" in log
    monkeypatch.undo()
    done = write_case(case, tmp_path, log)
    assert done["file"] == tmp_path / "report.pdf" and not (tmp_path / "report_2.pdf").exists()


def test_page_one_uses_names_and_not_codes(tmp_path):
    case = invented_case("battery_not_reached")
    case["results"]["day"]["S5"]["reason"] = "It needs more vehicles than S1"
    done = write_case(case, tmp_path, [])
    text = " ".join(pypdf.PdfReader(done["file"]).pages[0].extract_text().split())
    assert "It needs more vehicles than the conventional fleet." in text
    assert not any(code in text for code in ("S1", "S2", "S3", "S4", "S5"))


def test_numbers_are_rounded_once():
    assert tool.number_text(-0.04, 1) == "0.0"
    assert tool.number_text(-1234.5, 0) == "\u22121,234"
    assert tool.signed_text(0.04, 1) == "0.0"
    assert tool.signed_text(2.25, 1) == "+2.2"
    assert tool.change_words(106.24, 100) == "6.2% more"
    assert tool.change_words(100.02, 100) == "the same"
    assert tool.count_text(1, "vehicle") == "1\u00a0vehicle"
    assert tool.count_text(0, "charger") == "no chargers"
    assert tool.money_digits("JPY", 850) == 0
    assert tool.money_digits("EUR", 0.84) == 2


SINHALA = "\u0d9a\u0ddc\u0dc5\u0db9 \u0dc1\u0dca\u200d\u0dbb\u0dd3"
ARABIC = "\u0645\u0633\u062a\u0648\u062f\u0639"


@pytest.mark.parametrize("name, currency", [(SINHALA, "\u0dbb\u0dd4."), (ARABIC, "AED")])
def test_letters_that_the_report_cannot_show(name, currency, tmp_path):
    case, log = invented_case("stopped_early"), []
    case["inputs"].update(name=name, currency=currency)
    case["inputs"]["ev"]["name"] = name
    case["values"][0][2] = f"{currency}/day"
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        done = write_case(case, tmp_path, log)
    text = page_text(done["file"])
    assert "Run 1, 95 orders" in text and "??" not in text and "? ?" not in text
    assert "This report cannot show" not in text and "that this report cannot show" in text
    shown = "AED" if currency == "AED" else "currency units"
    assert f"{shown}/day" in text and shown in done["titles"][1]
    assert sum("cannot be shown in the PDF" in line for line in log) == 1
    assert not [line for line in log if line.startswith("layout")]
    sheet = load_workbook(tmp_path / "results.xlsx")["Comparison"]
    assert name in sheet["A1"].value and "currency units" not in sheet["A6"].value


def test_names_with_unusual_letters(tmp_path):
    case, log = invented_case("stopped_early"), []
    case["inputs"]["name"] = "=1+1 {x} $a_b$ % \u0141\u00f3d\u017a"
    case["inputs"]["ev"]["name"] = "Very long name of an electric vehicle with many words in it"
    for option in case["results"]["day"].values():
        for vehicle in option.get("plan", []):
            for trip in vehicle["trips"]:
                trip["stops"] = [s.replace("C00", "\U0001f69a") for s in trip["stops"]]
    done = write_case(case, tmp_path, log)
    text = page_text(done["file"])
    assert "=1+1 {x} $a_b$ % \u0141\u00f3d\u017a, 95 orders" in text
    assert "with many... Electric" not in text and "...." not in text
    title = load_workbook(tmp_path / "results.xlsx")["Comparison"]["A1"].value
    assert "=1+1" in title


def test_no_double_full_stop():
    case = invented_case("carbon_decides")
    case["inputs"]["currency"] = "Rs."
    text = said(case)[1]
    assert "compared with 5,417 Rs.), but only" in text and "is 250 Rs. higher." in text and ".." not in text


def test_conventional_wins_and_not_every_option_has_a_plan(tmp_path):
    case = invented_case("conventional_cheaper")
    set_option(case, "S3", "no plan found", "No plan was found in any run.")
    set_option(case, "S4", "no charger entered", "No DC charger is entered in the workbook.")
    set_option(case, "S5", "not reached", "No battery up to 63 kWh is large enough.")
    view, _ = facts_of(case)
    assert (view["verdict"], view["unproven"], view["open"]) == (
        "conventional", [], ["S3", "S4", "S5"],
    )  # fmt: skip
    text = page_text(write_case(case, tmp_path, [])["file"])
    assert "The lower bound proves that every plan of the evaluated electric options has a higher" in text
    assert (
        "This proof does not cover daytime charging (no feasible plan found), fast charging (not "
        "evaluated, no DC charger specified) and larger battery (no tested battery size is sufficient)." in text
    )
    assert "possible electric plan" not in text


@pytest.mark.parametrize(
    "status, open_options",
    [("not possible", []), ("no plan found", ["S3"]), ("not asked", ["S3"])],
)
def test_an_option_without_a_plan_is_not_covered_by_the_proof(status, open_options):
    case = invented_case("conventional_cheaper")
    set_option(case, "S3", status)
    assert facts_of(case)[0]["open"] == open_options
    assert ("This proof does not cover daytime charging" in said(case)[1]) == bool(open_options)


@pytest.mark.parametrize(
    "status, title",
    [
        ("not possible", "No electric option is feasible for this day"),
        ("no plan found", "No feasible plan with electric vehicles was found for this day"),
        ("not asked", "None of the evaluated electric options is feasible for this day"),
        ("no charger entered", "None of the evaluated electric options is feasible for this day"),
    ],
)
def test_title_without_an_electric_plan(status, title, tmp_path):
    case = invented_case("no_electric_option")
    set_option(case, "S4", status, "This option was not selected." * (status == "not asked"))
    text = said(case)[1]
    assert text.startswith(title + "\n") and "not selected" not in text
    assert ("The report does not evaluate fast charging." in text) == (status == "not asked")
    if status == "no plan found":
        report = page_text(write_case(case, tmp_path, [])["file"])
        assert "no feasible plan found" in report


def test_page_six_shows_what_works_if_the_day_does_not(tmp_path):
    case = invented_case("no_electric_option")
    results = case["results"]
    one = results["tests"][3]["options"]["S1"]
    results["tests"][3]["options"]["S5"] = dict(one, total=0.9 * one["total"], battery_kwh=30.0)
    results["map"] = invented_case("electric_proven")["results"]["map"]
    results.update(level=3, stages=["day", "tests", "map"])
    for cell in results["map"]["cells"]:
        if cell["distance"] > 6:
            empty_cell(cell)
    texts, log = said(case), []
    assert texts[6].startswith("An electric option is feasible in 1 of 7 tests (energy use -20%)\n")
    assert "An electric option has the lowest cost in 8 of 16 combinations" in texts[6]
    assert 'under other conditions, see "Sensitivity analysis".' in texts[1]
    done = write_case(case, tmp_path, log)
    assert 6 in done["titles"] and 5 not in done["titles"]
    assert "In grey cells, fewer than half of the groups" in page_text(done["file"])
    assert {"tests.pdf", "map.pdf"} <= {p.name for p in (tmp_path / "figures").iterdir()}
    assert not [line for line in log if line.startswith("layout")]


def test_about_the_same_names_the_money_paid():
    case = invented_case("about_the_same")
    text = said(case)[1]
    assert "The costs are similar only if the carbon cost is included." in text
    assert "electric fleet is 4 GBP higher per day." in text
    assert "The difference is too small to identify" in text and "proves" not in text
    assert "Without it, the cost of the electric fleet is higher in all 7 tests." in said(case)[6]
    for option in case["results"]["day"].values():
        option["operating"] = option["total"] - 10
    assert "only if the carbon cost" not in said(case)[1]


def test_map_counts_every_combination():
    case = invented_case("electric_proven")
    for cell in case["results"]["map"]["cells"]:
        if cell["distance"] >= 9:
            empty_cell(cell)
        elif cell["size"] == 10:
            cell["median"] = -0.4
        elif cell["size"] == 20:
            cell["median"] = 3.0
    assert (
        "An electric option has the lowest cost in 4 of 16 combinations of order volume and distance, "
        "conventional in 2, similar in 2. In 8, no electric option is feasible for at least half of "
        "the groups."
        in said(case)[6]
    )
    for cell in case["results"]["map"]["cells"]:
        cell["median"] = -1.0
    assert "Both fleets have a similar total cost in every combination" in said(case)[6]


def test_failed_check_and_map_with_one_distance(tmp_path):
    case, log = invented_case("electric_proven"), []
    case["results"]["checks"][0]["result"] = "failed"
    chart = case["results"]["map"]
    chart["cells"] = [c for c in chart["cells"] if c["distance"] == 9.0]
    chart["distances"] = [9.0]
    lines = said(case)[1].split("\n")
    assert lines[1].startswith("A quality check of the calculation failed.") and "proves" not in str(lines)
    text = page_text(write_case(case, tmp_path, log)["file"])
    assert text.index("A quality check of the calculation") < text.index("The operating cost per day")
    assert "check failed" in text
    assert not [line for line in log if line.startswith("layout")]


def test_tests_in_which_a_fleet_has_no_plan(tmp_path):
    case, log = invented_case("electric_proven"), []
    tests, empty = case["results"]["tests"], {"status": "not possible", "reason": ""}
    for s in tool.OPTIONS[1:]:
        tests[0]["options"][s] = dict(empty, status="no plan found")
    tests[1]["options"]["S5"] = dict(empty)
    tests[2]["options"]["S1"] = dict(empty)
    tests[3]["options"] = {s: dict(empty) for s in tool.OPTIONS}
    text = said(case)[6]
    assert text.startswith("The electric fleet has the lower total cost in 5 of 8 tests, ")
    assert "only the electric fleet is feasible in 1 (7.5 min per stop)" in text
    assert "only the conventional fleet is feasible in 1 (4.5 min per stop)" in text
    assert "no fleet is feasible in 1 (energy use -20%)" in text
    text = page_text(write_case(case, tmp_path, log)["file"])
    assert "conventional infeasible" in text and "no plan found" in text
    assert not [line for line in log if line.startswith("layout")]


def test_files_with_google_maps_have_rounded_numbers(reports):
    case, _, folder, _ = reports("carbon_decides")
    assert "trips" not in case["results"]["tables"]
    names = {p.name for p in (folder / "data").iterdir()}
    assert "all_runs.csv" in names and not names & {"all_trips.csv", "all_charging.csv"}
    for path in (folder / "data").iterdir():
        with open(path, encoding="utf-8-sig", newline="") as fh:
            for row in csv.reader(fh):
                for text in row:
                    long = re.fullmatch(r"-?\d+\.\d{3,}", text)
                    assert not long or path.name == "calculated_values.csv", (path.name, text)
    view, facts = facts_of(case)
    plan = tool.rounded_results(case["results"], facts)["day"]["S3"]["plan"][0]
    assert plan["trips"][0]["km"] == round(plan["trips"][0]["km"], 1)
    assert 60 * plan["trips"][0]["back"] == pytest.approx(round(60 * plan["trips"][0]["back"]))
    assert plan["charging"][0]["kwh"] == round(plan["charging"][0]["kwh"], 1)


def test_a_trip_with_one_stop_is_hidden_with_google_maps(tmp_path):
    case = invented_case("carbon_decides")
    for s in ("S1", "S3"):
        first, second = case["results"]["day"][s]["plan"][0]["trips"]
        second["stops"], first["stops"] = first["stops"][1:] + second["stops"], first["stops"][:1]
    alone = case["results"]["day"]["S2"]["plan"][0]
    alone["trips"][0]["stops"] = alone["trips"][0]["stops"][:1]
    done, tables = write_case(case, tmp_path, []), {}
    assert "Trips with one stop have no distance" in page_text(done["file"])
    for name in ("routes", "charging_plan"):
        with open(tmp_path / "data" / f"{name}.csv", encoding="utf-8-sig", newline="") as fh:
            tables[name] = [r for r in csv.reader(fh)][1:]
        sheet = load_workbook(tmp_path / "results.xlsx")
        sheet = sheet["Routes" if name == "routes" else "Charging"]
        cells = [["" if x is None else str(x) for x in r] for r in sheet.values][4:]
        assert [[bool(x) for x in r] for r in cells] == [[bool(x) for x in r] for r in tables[name]]
    trips = {(r[0][:2], r[1], r[2]): r[3:12] for r in tables["routes"]}
    for s in ("S1", "S3"):  # loading from, leaves, back, stops, kg, km, use and battery levels
        assert [bool(x) for x in trips[s, "1", "1"]] == [1, 1, 0, 1, 1, 0, 0, 0, 0]
        assert [bool(x) for x in trips[s, "1", "2"]] == [0, 1, 1, 1, 1, 1, 1, 0, 0]
    assert all(trips["S3", "2", "1"])
    events = {(r[0][:2], r[1], r[2]): r[3:] for r in tables["charging_plan"]}
    assert [bool(x) for x in events["S3", "1", "between trips"]] == [0, 1, 0, 1, 0, 0]
    assert not any(events["S2", "1", "overnight"]) and events["S3", "1", "overnight"][3]
    view, facts = facts_of(case)
    first, second = tool.rounded_results(case["results"], facts)["day"]["S3"]["plan"][0]["trips"]
    assert (4 * first["back"]).is_integer() and second["load_from"] == first["back"]


def test_texts_in_csv_files_are_no_formulas(tmp_path):
    path, row = tmp_path / "a.csv", ["=1+1", "+a", "-b", "@c", "-5.2", "-1,200", "x=1", -3.5]
    tool.write_table(path, ["option"], [row])
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    assert next(csv.reader(lines[1:])) == [
        "'=1+1", "'+a", "'-b", "'@c", "-5.2", "-1,200", "x=1", "-3.5",
    ]  # fmt: skip
    tool.write_table(path, ["from"], [row], safe=False)
    assert "'" not in path.read_text(encoding="utf-8-sig")


def test_midnight_at_the_end_of_the_day():
    assert tool.clock_end(24.0) == tool.clock_end(23.9998) == "24:00"
    assert tool.clock_end(0.0) == "00:00" and tool.clock_end(23.98) == "23:59"
