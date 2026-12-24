"""Tests of the template, reading, cleaning, missing data and wrong values."""

import copy
import datetime
import math
import shutil
import time
from pathlib import Path

import openpyxl
import pytest
from make_example import fill_workbook

import depot_fleet_tool as tool

PLACES = ["DEPOT"] + [f"C00{k}" for k in range(1, 8)]
SPOTS = {
    "DEPOT": [52.1000, 5.1000],
    "C001": [52.1124, 5.0871],
    "C002": [52.0935, 5.1342],
    "C003": [52.1210, 5.1267],
    "C004": [52.0802, 5.0755],
    "C005": [52.1333, 5.0402],
    "C006": [52.0611, 5.1588],
    "C007": [52.1475, 5.1101],
}


def small_case():
    """Complete inputs of an invented depot with seven customers."""
    km = [
        [round(1.3 * tool.straight_km(SPOTS[a], SPOTS[b]) + 0.2 * (a != b), 2) for b in PLACES]
        for a in PLACES
    ]
    minutes = [[round(x / 27 * 60, 1) for x in row] for row in km]
    orders = [[str(1000 + k), f"C00{1 + k % 7}", 5.5 + k] for k in range(10)]
    return {
        "name": "Busy Friday",
        "currency": "EUR",
        "usd_rate": 0.9,
        "open_h": 8.5,
        "close_h": 18.0,
        "load_min": 25.0,
        "stop_min": 5.0,
        "extra_order_min": 2.0,
        "wage": 21.5,
        "min_paid_h": 4.0,
        "days": 300.0,
        "interest": 0.065,
        "fuel_price": 1.62,
        "fuel_factor": 3.1,
        "day_price": 0.24,
        "night_price": 0.17,
        "demand_month": 9.5,
        "grid": 0.31,
        "grid_other": [0.45, 0.6],
        "carbon_tonne": 80.0,
        "traffic": 1.1,
        "speed": None,
        "ice": {
            "name": "Van",
            "price": 24000.0,
            "life": 9.0,
            "payload": 800.0,
            "economy": 11.0,
            "maint": 0.06,
            "extra_full": 22.0,
            "idle_min": 2.0,
            "idle_lph": 1.2,
        },
        "ev": {
            "name": "Electric van",
            "price": 33000.0,
            "life": 10.0,
            "payload": 700.0,
            "range": 150.0,
            "maint": 0.04,
            "extra_full": 30.0,
            "aux_kw": 0.3,
        },
        "battery": {
            "kwh": 40.0,
            "price_kwh": 210.0,
            "life": 11.0,
            "cycles": 2500.0,
            "reserve": 12.0,
            "margin": 15.0,
            "kg_per_kwh": 7.0,
            "step": 4.0,
            "largest": 90.0,
            "eta": 90.0,
            "dc_wear": 8.0,
        },
        "ac": {"kw": 7.4, "price": 900.0, "life": 12.0},
        "dc": {"kw": 50.0, "price": 21000.0, "life": 12.0, "slow_at": 75.0, "tail_min": 20.0},
        "plug_min": 2.0,
        "orders": orders,
        "places": list(PLACES),
        "coordinates": copy.deepcopy(SPOTS),
        "km": km,
        "min": minutes,
        "source": "own",
        "times_from_speed": False,
        "sources": {},
        "tests": {
            "level": 2,
            "options": ["S1", "S2", "S3", "S4", "S5"],
            "service_min": [4.0, 7.0],
            "energy_pct": [-15.0, 15.0],
            "prices": {"ice_price": 22000.0, "ev_price": 29000.0, "battery_kwh": 180.0},
            "sizes": [3, 5, 7],
            "distances": [2.0, 4.0, 6.5],
            "groups": 4,
        },
    }


def nobody(question, answers):
    """Stands for a run without a person at the keyboard."""
    return None


class Answers:
    """Answers questions in a fixed order and remembers them."""

    def __init__(self, *replies):
        self.replies, self.questions = list(replies), []

    def __call__(self, question, answers=None):
        self.questions.append(question)
        reply = self.replies.pop(0) if self.replies else None
        assert answers is None or reply is None or reply in answers
        return reply


@pytest.fixture(scope="session")
def complete(tmp_path_factory):
    """A complete workbook that is copied for every test."""
    path = tmp_path_factory.mktemp("complete") / tool.WORKBOOK
    fill_workbook(path, small_case())
    return path


@pytest.fixture
def book(tmp_path, complete):
    """Path of a complete workbook in its own folder."""
    return Path(shutil.copy(complete, tmp_path / tool.WORKBOOK))


def change(path, *changes):
    """Write cells of a workbook, given as sheet, cell and content. A format can follow."""
    wb = openpyxl.load_workbook(path)
    for sheet, cell, content, *look in changes:
        wb[sheet][cell].value = content
        if look:
            wb[sheet][cell].number_format = look[0]
    wb.save(path)


def cell_of(path_in_inputs):
    """Sheet and cell of an input, for example battery.kwh."""
    for sheet, row, column, _, entry in tool.input_places():
        if entry["path"] == path_in_inputs:
            return sheet, tool.cell_name(row - 1, column - 1)
    raise KeyError(path_in_inputs)


def problems_after(path, *changes, ask=nobody):
    """Change a workbook, read it and return its problems."""
    change(path, *changes)
    inputs, _, problems = tool.read_and_check(path, ask)
    assert (inputs is None) == bool(problems)
    return problems


def only(problems):
    """The only problem of a list. Messages contain plain characters only."""
    assert len(problems) == 1, problems
    for text in problems[0].values():
        assert text.isascii() and ";" not in text and "None" not in text, text
    return problems[0]


def texts(notes, kind):
    """Texts of all notes of one kind."""
    return [n["text"] for n in notes if n["kind"] == kind]


def set_input(path, name, content, *look):
    """Change one input of the first three sheets or the sheet Tests."""
    change(path, (*cell_of(name), content, *look))


# The template


def test_number_of_inputs():
    """Number of needed, conditional and optional values in the first three sheets."""
    count = {}
    for sheet, _, _, _, entry in tool.input_places():
        if sheet != "Tests":
            count[entry["need"]] = count.get(entry["need"], 0) + 1
    assert count == {"always": 28, "dc": 3, "times": 1, "": 28}


def test_suggested_values_have_a_source():
    """Without a published source, the word Assumption is in the source cell."""
    published = ("IPCC", "ICCT", "Shirk")
    for _, _, _, row, entry in tool.input_places():
        if entry["suggested"] is not None and entry["kind"] not in ("text", "yes or no"):
            assert "Assumption" in row["source"] or any(x in row["source"] for x in published)
        if entry["need"]:
            assert entry["suggested"] is None and row["source"] == ""
            assert entry["fix"].endswith(".")


def test_template_has_all_sheets(tmp_path):
    """Eight sheets and a first page, and an existing workbook is never replaced."""
    path = tmp_path / tool.WORKBOOK
    tool.create_workbook(path)
    wb = openpyxl.load_workbook(path)
    assert wb.sheetnames == ["Start"] + tool.SHEET_NAMES and len(tool.SHEET_NAMES) == 8
    for sheet in wb:
        assert sheet.page_setup.orientation == "landscape" and sheet.page_setup.fitToWidth == 1
    before = path.read_bytes()
    with pytest.raises(tool.ToolError):
        tool.create_workbook(path)
    assert path.read_bytes() == before


def test_empty_template_lists_everything(tmp_path):
    """A new workbook gives one problem for each sheet and not one for each cell."""
    path = tmp_path / tool.WORKBOOK
    tool.create_workbook(path)
    inputs, _, problems = tool.read_and_check(path, nobody)
    assert inputs is None
    assert [p["place"] for p in problems] == [
        "Sheet General", "Sheet Vehicles", "Sheet Battery and chargers", "Sheet Orders",
    ]  # fmt: skip
    assert problems[0]["problem"].startswith("11 needed cells are empty, namely C5 (currency code)")


def test_round_trip(book):
    """What was written is read back with equal values in every field."""
    inputs, notes, problems = tool.read_and_check(book, nobody)
    assert problems == []
    assert inputs == small_case()
    assert texts(notes, "warning") == [] and texts(notes, "corrected") == []


def test_sources_of_the_user_are_kept(book):
    """Text in a source cell reaches the report, the sources of the tool do not count as typed."""
    case = small_case()
    case["sources"] = {"ice.price": "Quotation of March", "battery.kg_per_kwh": "Data sheet"}
    fill_workbook(book, case)
    inputs, notes, problems = tool.read_and_check(book, nobody)
    assert not problems
    assert inputs["sources"]["ice.price"] == "Quotation of March"
    assert inputs["sources"]["battery.kg_per_kwh"] == "Data sheet"
    assert "fuel_price" not in inputs["sources"]


def test_round_trip_with_empty_parts(book):
    """The same for a case without the optional parts."""
    case = small_case()
    case.update(dc=None, grid_other=[], km=None, min=None, close_h=24.0)
    case["tests"].update(level=None, prices=None, sizes=None, distances=None)
    case["tests"]["options"] = ["S1", "S2", "S5"]
    fill_workbook(book, case)
    inputs, _, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs == case


def test_round_trip_with_speed(book):
    """Travel times from the average speed are calculated again and not written."""
    case = small_case()
    case.update(speed=30.0, times_from_speed=True)
    case["min"] = [[x / 30.0 * 60.0 for x in row] for row in case["km"]]
    fill_workbook(book, case)
    inputs, notes, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs == case
    assert any("average speed of 30 km/h" in x for x in texts(notes, "found"))


def test_google_distances_are_never_written(tmp_path):
    """A workbook made from Google Maps distances holds no distance."""
    case = small_case()
    case["source"] = "Google Maps"
    path = tmp_path / "google.xlsx"
    fill_workbook(path, case)
    inputs, _, problems = tool.read_and_check(path, nobody)
    assert problems == [] and inputs["km"] is None and inputs["min"] is None


def test_reading_changes_no_file(book):
    """The workbook is the same after reading, and no file is added."""
    before = book.read_bytes()
    tool.read_and_check(book, nobody)
    assert book.read_bytes() == before
    assert [x.name for x in book.parent.iterdir()] == [book.name]


# Rows and columns that were moved, renamed or damaged


def test_moved_rows_and_new_labels(book):
    """Each input is found by its hidden key when rows are moved and labels changed."""
    wb = openpyxl.load_workbook(book)
    sheet = wb["General"]
    rows = [[c.value for c in row] for row in sheet.iter_rows(min_row=5, max_row=15)]
    for r, row in enumerate(reversed(rows), 5):
        for c, content in enumerate(row, 1):
            sheet.cell(r, c).value = content
            sheet.cell(r, 3).number_format = "General"
    for r in range(5, 16):
        sheet.cell(r, 2).value = f"My own text {r}"
        if sheet.cell(r, 1).value in ("general.open", "general.close"):
            sheet.cell(r, 3).number_format = "[hh]:mm"
    wb.save(book)
    inputs, _, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs == small_case()


@pytest.mark.parametrize("sheet", ["General", "Vehicles", "Battery and chargers", "Tests"])
def test_damaged_key_column(book, sheet):
    """Without the hidden keys, the labels are used."""
    wb = openpyxl.load_workbook(book)
    for r in range(1, 40):
        wb[sheet].cell(r, 1).value = None
    wb.save(book)
    inputs, _, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs == small_case()


def test_deleted_key_column(book):
    """The columns may move when the hidden column is deleted."""
    wb = openpyxl.load_workbook(book)
    wb["Vehicles"].delete_cols(1)
    wb.save(book)
    inputs, _, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs == small_case()


def test_keys_of_other_rows(book):
    """If only the visible columns were sorted, the labels count."""
    wb = openpyxl.load_workbook(book)
    sheet = wb["General"]
    sheet["A8"].value, sheet["A9"].value = sheet["A9"].value, sheet["A8"].value
    wb.save(book)
    inputs, _, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs == small_case()


def test_repeated_row(book):
    """An input that is there twice is a question for the user."""
    wb = openpyxl.load_workbook(book)
    for c in range(1, 8):
        wb["General"].cell(40, c).value = wb["General"].cell(10, c).value
    wb.save(book)
    problem = only(tool.read_and_check(book, nobody)[2])
    assert problem["place"] == "Sheet General, rows 10 and 40"


@pytest.mark.parametrize("name", tool.SHEET_NAMES)
def test_renamed_sheet(book, name):
    """A sheet with another name is named, and an empty workbook is offered."""
    wb = openpyxl.load_workbook(book)
    wb[name].title = "Mine"
    wb.save(book)
    ask = Answers("y")
    inputs, _, problems = tool.read_and_check(book, ask)
    if name == "Locations":  # not needed with own distances
        assert problems == [] and inputs["coordinates"] == {}
        return
    problem = next(p for p in problems if p["place"] == f"Sheet {name}")
    assert problem["problem"] == "The sheet is missing or has another name."
    assert "depot_inputs_empty.xlsx" in problem["fix"]
    assert (book.parent / "depot_inputs_empty.xlsx").exists()


def test_sheets_for_distances_are_missing(book):
    """Without the sheets for coordinates and distances, all three are named."""
    wb = openpyxl.load_workbook(book)
    for name in ("Locations", "Distances", "Travel times"):
        del wb[name]
    wb.save(book)
    problems = tool.read_and_check(book, nobody)[2]
    places = ["Sheet Locations", "Sheet Distances", "Sheet Travel times", "Distances"]
    assert [p["place"] for p in problems] == places


def test_missing_sheet_with_nobody(book):
    """Without an answer, no file is created."""
    wb = openpyxl.load_workbook(book)
    del wb["Vehicles"]
    wb.save(book)
    problems = tool.read_and_check(book, nobody)[2]
    assert problems[0]["place"] == "Sheet Vehicles"
    assert [x.name for x in book.parent.iterdir()] == [book.name]


def test_missing_row(book):
    """A needed row that was deleted is named."""
    wb = openpyxl.load_workbook(book)
    wb["General"].delete_rows(14)
    wb.save(book)
    problem = only(tool.read_and_check(book, nobody)[2])
    assert problem["problem"] == 'The row "Interest rate" is missing.'


@pytest.mark.parametrize("column, title", [("B", "Location number"), ("C", "Weight (kg)")])
def test_renamed_column(book, column, title):
    """A column without a known heading is named."""
    problem = only(problems_after(book, ("Orders", f"{column}3", "Misc")))
    assert f'The column "{title}" is missing.' in problem["problem"]


# Open, damaged and other files


@pytest.mark.parametrize("lock", ["~${}", ".~lock.{}#"])
def test_open_workbook(book, lock):
    """An open workbook is noticed by the lock file of Excel or LibreOffice."""
    (book.parent / lock.format(book.name)).write_text("x")
    problem = only(tool.read_and_check(book, nobody)[2])
    assert "open in another program" in problem["problem"] and "close it" in problem["fix"]
    ask = Answers("y")
    inputs, notes, problems = tool.read_and_check(book, ask)
    assert problems == [] and "last saved version" in texts(notes, "warning")[0]
    tool.read_and_check(book, ask)
    assert len(ask.questions) == 1


def test_locked_by_windows(book, monkeypatch):
    """On Windows a file can refuse to be read."""
    def refuse(self):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(type(book), "read_bytes", refuse)
    assert "still be open" in only(tool.read_and_check(book, nobody)[2])["problem"]


@pytest.mark.parametrize("data, word", [
    (b"not a workbook", "damaged"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 600, "password"),
    (b"", "damaged"),
])  # fmt: skip
def test_unreadable_file(book, data, word):
    """Damaged and protected files give a message."""
    book.write_bytes(data)
    assert word in only(tool.read_and_check(book, nobody)[2])["problem"]


def test_missing_or_other_file(tmp_path):
    """A missing file and another type of file give a message."""
    assert "not found" in only(tool.read_and_check(tmp_path / "x.xlsx", nobody)[2])["problem"]
    (tmp_path / "x.ods").write_bytes(b"0")
    assert "saved" not in only(tool.read_and_check(tmp_path / "x.ods", nobody)[2])["problem"]


def test_formula_without_result(book):
    """Formulas without a saved result are named together."""
    changes = [("Vehicles", "D9", "=100+20"), ("Orders", "C5", "=2*4"), ("Orders", "C6", "=2*5")]
    first, second = problems_after(book, *changes)
    assert first["place"] == "Sheet Vehicles, cell D9" and "save it once" in first["fix"]
    assert second["place"] == "Sheet Orders, rows 5 and 6"
    problem = only(problems_after(book, ("Vehicles", "D9", 150), ("Orders", "C5", 6),
                                  ("Orders", "C6", 7), ("Distances", "D6", "=1+1")))  # fmt: skip
    assert problem["place"] == "Sheet Distances, cell D6"


# Values of the first three sheets


NEEDED = [x[4]["path"] for x in tool.input_places() if x[4]["need"] == "always"]


@pytest.mark.parametrize("name", NEEDED)
def test_needed_value_is_empty(book, name):
    """Every needed cell is named with its place and where to find the value."""
    sheet, cell = cell_of(name)
    problem = only(problems_after(book, (sheet, cell, None)))
    assert problem["place"] == f"Sheet {sheet}, cell {cell}"
    assert problem["problem"].endswith("is empty.") and len(problem["fix"]) > 20


SUGGESTED = [
    x[4]["path"] for x in tool.input_places()
    if x[4]["suggested"] is not None and x[0] != "Tests" and x[4]["kind"] != "text"
]  # fmt: skip


@pytest.mark.parametrize("name", SUGGESTED)
def test_suggested_value_was_deleted(book, name):
    """The suggested value is used and noted."""
    set_input(book, name, None)
    inputs, notes, problems = tool.read_and_check(book, nobody)
    entry = next(x[4] for x in tool.input_places() if x[4]["path"] == name)
    assert problems == [] and tool.value_at(inputs, name) == entry["suggested"]
    note = next(n for n in notes if n["kind"] == "suggested")
    assert note["label"] and note["value"]


def test_labels_of_suggested_values(book):
    """Labels and values as they are shown in the terminal."""
    for name in ("battery.reserve", "battery.eta", "plug_min", "battery.kg_per_kwh"):
        set_input(book, name, None)
    notes = tool.read_and_check(book, nobody)[1]
    found = {n["label"]: n["value"] for n in notes if n["kind"] == "suggested"}
    assert found == {
        "Reserve kept in the battery": "10 %",
        "Charging efficiency": "92 %",
        "Time to plug in and unplug": "3 min",
        "Extra mass of a larger battery": "8.7 kg per kWh",
    }


def test_unchanged_suggestions_are_noted(tmp_path):
    """A blue cell that was left as it is counts as suggested, a value with a source does not."""
    path = tmp_path / tool.WORKBOOK
    case = small_case()
    case["battery"]["reserve"] = 10.0
    fill_workbook(path, case)
    labels = [n["label"] for n in tool.read_and_check(path, nobody)[1]]
    assert "Reserve kept in the battery" in labels
    sheet, cell = cell_of("battery.reserve")
    letter = openpyxl.utils.get_column_letter(tool.columns_of(sheet)["source"])
    change(path, (sheet, f"{letter}{cell[1:]}", "Manual of the vehicle"))
    labels = [n["label"] for n in tool.read_and_check(path, nobody)[1]]
    assert "Reserve kept in the battery" not in labels


def test_empty_values_from_other_values(book):
    """Night price, step and largest size come from other inputs."""
    for name in ("night_price", "battery.step", "battery.largest", "name", "ev.name"):
        set_input(book, name, None)
    inputs, notes, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs["night_price"] == inputs["day_price"]
    assert inputs["battery"]["step"] == 3.2 and inputs["battery"]["largest"] == 120.0
    assert inputs["name"] == "Run 1" and inputs["ev"]["name"] == "Electric"
    assert len(texts(notes, "suggested")) == 3


def test_no_dc_charger(book):
    """Option S4 is left out if all three cells are empty."""
    for name in ("dc.kw", "dc.price", "dc.life"):
        set_input(book, name, None)
    inputs, notes, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs["dc"] is None
    assert texts(notes, "left out") == ["S4 Fast charging, because no DC charger is entered"]


@pytest.mark.parametrize("name, word", [("dc.kw", "power"), ("dc.price", "price"),
                                        ("dc.life", "life")])  # fmt: skip
def test_part_of_dc_charger(book, name, word):
    """A part of the DC charger is a question for the user."""
    set_input(book, name, None)
    problem = only(tool.read_and_check(book, nobody)[2])
    assert word in problem["problem"] and "clear all three" in problem["fix"]
    assert problem["place"].endswith(cell_of(name)[1])


def test_left_out_parts(book):
    """Other grid factors and other prices can be left out."""
    for name in ("grid_other.0", "grid_other.1", "tests.prices.ice_price", "tests.prices.ev_price",
                 "tests.prices.battery_kwh"):  # fmt: skip
        set_input(book, name, None)
    inputs, notes, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs["grid_other"] == [] and inputs["tests"]["prices"] is None
    assert len(texts(notes, "left out")) == 2


@pytest.mark.parametrize("content, look, share", [
    (8, "General", 0.08),
    (0.08, "0%", 0.08),
    (0.085, "0.0 %", 0.085),
    ("8%", "General", 0.08),
    ("8,5 %", "General", 0.085),
    ("8", "@", 0.08),
    (0, "General", 0.0),
])  # fmt: skip
def test_interest_is_clear(book, content, look, share):
    """The interest rate can be typed in several ways."""
    set_input(book, "interest", content, look)
    inputs, _, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs["interest"] == pytest.approx(share, abs=1e-12)


def test_interest_is_unclear(book):
    """0.08 without a per cent sign has two meanings."""
    set_input(book, "interest", 0.08)
    problem = only(tool.read_and_check(book, nobody)[2])
    assert problem["problem"] == "0.08 can mean 8% or 0.08%."


@pytest.mark.parametrize("content, look, hours", [
    (datetime.time(9, 0), "hh:mm", 9.0),
    ("09:00", "@", 9.0),
    ("9.00", "@", 9.0),
    ("9.30", "@", 9.5),
    ("9", "@", 9.0),
    (9, "General", 9.0),
    (9, "[hh]:mm", 9.0),
    ("9 am", "@", 9.0),
    ("7:45 AM", "@", 7.75),
    (0.375, "[hh]:mm", 9.0),
    (datetime.datetime(2026, 12, 24, 9, 15), "yyyy-mm-dd hh:mm", 9.25),
])  # fmt: skip
def test_opening_time(book, content, look, hours):
    """Times can be typed in several ways."""
    set_input(book, "open_h", content, look)
    inputs, _, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs["open_h"] == hours


@pytest.mark.parametrize("content", ["9.5", 9.3, "morning", "25:00", "9:75", -1])
def test_unclear_time(book, content):
    """Other texts are a question for the user."""
    set_input(book, "open_h", content, "General")
    assert "09:00" in only(tool.read_and_check(book, nobody)[2])["fix"]


def test_closing_time(book):
    """Closing at midnight is possible, closing before opening is not."""
    set_input(book, "close_h", 1, "[hh]:mm")
    assert tool.read_and_check(book, nobody)[0]["close_h"] == 24.0
    set_input(book, "close_h", datetime.time(7, 0), "hh:mm")
    problem = only(tool.read_and_check(book, nobody)[2])
    assert problem["place"] == "Sheet General, cell C9"
    assert problem["problem"] == "The depot closes before it opens."


@pytest.mark.parametrize("name, content, value", [
    ("fuel_price", "1.62", 1.62),
    ("fuel_price", " 1,62 ", 1.62),
    ("fuel_price", "EUR 1,62", None),
    ("load_min", "20 min", 20.0),
    ("ev.range", "120 km", 120.0),
    ("ice.price", "24 000", 24000.0),
    ("ice.price", "24,000.00", 24000.0),
    ("ice.price", "24.000,50", 24000.5),
    ("ice.price", "1,240,000", 1240000.0),
    ("battery.kwh", "40\u00a0kWh", 40.0),
])  # fmt: skip
def test_numbers_as_text(book, name, content, value):
    """Numbers stored as text are read if they have one meaning."""
    set_input(book, name, content, "@")
    inputs, notes, problems = tool.read_and_check(book, nobody)
    if value is None:
        assert "not a number" in only(problems)["problem"]
        return
    assert problems == [] and tool.value_at(inputs, name) == value
    assert "stored as text" in texts(notes, "corrected")[0]


@pytest.mark.parametrize("name, content, word", [
    ("ice.price", "24,000", "can mean 24000 or 24.000"),
    ("ice.payload", "1,234", "can mean 1234 or 1.234"),
    ("load_min", "n/a", "not a number"),
    ("load_min", True, "not a number"),
    ("load_min", datetime.datetime(2026, 5, 1), "as a date"),
    ("load_min", "#DIV/0!", "gives the error"),
    ("load_min", 400, "at most 240"),
    ("stop_min", 0, "at least 0.1"),
    ("wage", 0, "above 0"),
    ("days", 367, "at most 366"),
    ("grid", 500, "at most 2"),
    ("interest", 70, "at most 60"),
    ("fuel_price", -1, "above 0"),
    ("battery.eta", 101, "at most 100"),
    ("currency", "EURO", "not a currency code"),
    ("currency", "$", "not a currency code"),
    ("tests.level", 4, "at most 3"),
    ("tests.level", 1.5, "level of analysis is 1.5"),
    ("option.S3", "maybe", "not yes or no"),
])  # fmt: skip
def test_wrong_value(book, name, content, word):
    """Texts, dates, errors and values outside the limits are named with their cell."""
    set_input(book, name, content)
    problem = only(tool.read_and_check(book, nobody)[2])
    sheet, cell = cell_of(name)
    assert word in problem["problem"] and problem["place"] == f"Sheet {sheet}, cell {cell}"


def test_factor_as_percentage(book):
    """A factor of 110% is 1.1."""
    set_input(book, "traffic", 1.1, "0%")
    assert tool.read_and_check(book, nobody)[0]["traffic"] == 1.1


def test_unusual_values_are_warnings(book):
    """Values inside the hard limits can still be unusual."""
    set_input(book, "load_min", 200)
    inputs, notes, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs["load_min"] == 200
    assert "the loading time is 200 min. This is unusual" in texts(notes, "warning")[0]


def test_currency_in_small_letters(book):
    """The code is written in capital letters."""
    set_input(book, "currency", " sek ")
    assert tool.read_and_check(book, nobody)[0]["currency"] == "SEK"


def test_dollars_need_no_exchange_rate(book):
    set_input(book, "currency", "USD")
    assert "the value of 1 USD is 0.9" in only(tool.read_and_check(book, nobody)[2])["problem"]
    set_input(book, "usd_rate", None)
    assert tool.read_and_check(book, nobody)[0]["usd_rate"] == 1.0


def test_battery_costs_more_than_vehicle(book):
    """The vehicle price seems to be without its battery."""
    set_input(book, "ev.price", 8000)
    problem = only(tool.read_and_check(book, nobody)[2])
    assert problem["problem"] == "The battery costs more than the electric vehicle."
    assert problem["place"] == "Sheet Vehicles, cell D5"


def test_largest_battery_is_too_small(book):
    """The largest size cannot be below the standard battery."""
    set_input(book, "battery.largest", 30)
    assert "largest battery size" in only(tool.read_and_check(book, nobody)[2])["problem"]


def test_range_is_too_long_for_battery(book):
    """Lights and electronics alone would empty the battery."""
    set_input(book, "ev.aux_kw", 9)
    problem = only(tool.read_and_check(book, nobody)[2])
    assert problem["problem"].startswith("Lights and electronics alone would empty the battery")


# The sheet Tests


def test_empty_tests(book):
    """An empty sheet gives the suggested tests."""
    wb = openpyxl.load_workbook(book)
    for r in range(4, 30):
        for c in range(3, 7):
            wb["Tests"].cell(r, c).value = None
    wb.save(book)
    inputs, notes, problems = tool.read_and_check(book, nobody)
    assert problems == []
    assert inputs["tests"] == {
        "level": None, "options": ["S1", "S2", "S3", "S4", "S5"], "service_min": [4.0, 6.0, 7.0],
        "energy_pct": [-20.0, -10.0, 10.0, 20.0], "prices": None, "sizes": None,
        "distances": None, "groups": 5,
    }  # fmt: skip
    assert "Other service times per stop, 4, 6 and 7 min" in texts(notes, "suggested")


def test_part_of_other_prices(book):
    """Prices that are not changed stay as they are."""
    set_input(book, "tests.prices.ice_price", None)
    set_input(book, "tests.prices.battery_kwh", None)
    prices = tool.read_and_check(book, nobody)[0]["tests"]["prices"]
    assert prices == {"ice_price": 24000.0, "ev_price": 29000.0, "battery_kwh": 210.0}


def test_order_volume_is_too_large(book):
    """The map cannot have more delivery points than there are locations."""
    set_input(book, "tests.sizes.0", 30)
    assert "larger than the number of locations (7)" in only(
        tool.read_and_check(book, nobody)[2])["problem"]  # fmt: skip


def test_no_electric_option(book):
    """At least one electric option is needed."""
    for key in ("S2", "S3", "S4", "S5"):
        set_input(book, f"option.{key}", "no")
    assert "No electric option" in only(tool.read_and_check(book, nobody)[2])["problem"]


# Orders


def order_rows(path):
    """Orders as they are read."""
    inputs, notes, problems = tool.read_and_check(path, nobody)
    assert problems == []
    return inputs["orders"], notes


def test_all_orders_are_missing(book):
    """The sheet and orders.csv are named."""
    case = small_case()
    case["orders"] = []
    fill_workbook(book, case)
    problem = only(tool.read_and_check(book, nobody)[2])
    assert problem["problem"] == "There are no orders." and "orders.csv" in problem["fix"]


@pytest.mark.parametrize("cell, content, place, word", [
    ("B7", None, "Sheet Orders, row 7", "The location number is empty."),
    ("C7", None, "Sheet Orders, row 7", "The weight is empty."),
    ("C7", 0, "Sheet Orders, row 7", "The weight is 0 or negative."),
    ("C7", -2, "Sheet Orders, row 7", "The weight is 0 or negative."),
    ("C7", "n/a", "Sheet Orders, row 7", '"n/a" is not a number.'),
    ("C7", "1,234", "Sheet Orders, row 7", '"1,234" can mean 1234 or 1.234.'),
    ("C7", datetime.datetime(2026, 5, 1), "Sheet Orders, row 7", "Excel reads this cell as a date"),
    ("B7", datetime.datetime(2026, 5, 1), "Sheet Orders, row 7", "changed into a date"),
    ("B7", "depot", "Sheet Orders, row 7", "The location is the depot itself."),
    ("A7", "1000", "Sheet Orders", "more than once, namely 1000 (rows 4 and 7)"),
    ("B7", "C099", "Sheets Distances and Travel times", "C099 has an order but no row or column."),
])  # fmt: skip
def test_wrong_order(book, cell, content, place, word):
    """Wrong and missing cells of an order are listed with their row."""
    problem = only(problems_after(book, ("Orders", cell, content)))
    assert problem["place"] == place and word in problem["problem"]


def test_many_empty_weights_are_joined(tmp_path):
    """Similar problems are one problem with the first ten places."""
    case = small_case()
    case["orders"] = [[str(k), "C001", 1.0] for k in range(1, 41)]
    path = tmp_path / tool.WORKBOOK
    fill_workbook(path, case)
    changes = [("Orders", f"C{r}", None) for r in range(4, 29)]
    problem = only(problems_after(path, *changes))
    assert problem["place"] == "Sheet Orders, rows 4, 5, 6, 7, 8, 9, 10, 11, 12, 13 and 15 others"


def test_cleaning_of_orders(book):
    """Spaces, text numbers, decimals in location numbers, small letters and empty rows."""
    wb = openpyxl.load_workbook(book)
    sheet = wb["Orders"]
    sheet["B4"].value = " c001 "
    sheet["C5"].value = "6.5"
    sheet["C6"].value = "7,5"
    sheet["A7"].value = 1003
    sheet["A8"].value = 1004.0
    sheet["A9"].value = "1005.0"
    sheet.insert_rows(10, 3)
    wb.save(book)
    orders, notes = order_rows(book)
    assert orders == small_case()["orders"]
    found = texts(notes, "corrected")
    assert "Orders, 3 empty rows skipped" in found
    assert "Orders, 2 weights stored as text read as numbers" in found
    assert any('for example "c001" as C001' in x for x in found)


@pytest.mark.parametrize("content", [101, "101", "101.0", 101.0, " 101 "])
def test_location_numbers_have_one_form(content):
    """A number, a text and a decimal give the same location number."""
    assert tool.clean_code(content)[0] == "101"


def test_other_forms_of_location_numbers():
    """Letters, inner spaces and leading zeros."""
    assert tool.clean_code(" c001 ") == ("C001", True)
    assert tool.clean_code("C001") == ("C001", False)
    assert tool.clean_code("a  12") == ("A 12", True)
    assert tool.clean_code(7, "000") == ("007", False)
    assert tool.clean_code("007") == ("007", False)


def test_columns_in_another_order(book):
    """Columns are found by their headings, others are not used."""
    wb = openpyxl.load_workbook(book)
    sheet = wb["Orders"]
    rows = [[c.value for c in row[:3]] for row in sheet.iter_rows(min_row=3, max_row=13)]
    for r, (number, place, kg) in enumerate(rows, 3):
        for c, content in enumerate((kg, "north" if r > 3 else "Region", number, place), 1):
            sheet.cell(r, c).value = content
    wb.save(book)
    orders, notes = order_rows(book)
    assert orders == small_case()["orders"]
    assert any('"Region"' in x for x in texts(notes, "corrected"))


@pytest.mark.parametrize("title, content", [
    ("Customer name", "x"),
    ("Column1", "Ann Example"),
    ("Column1", "+31 20 555 01 23"),
    ("Info", "ann@example.org"),
])  # fmt: skip
def test_personal_data(book, title, content):
    """Names, addresses and phone numbers are not used, and the user is warned."""
    changes = [("Orders", "D3", title)] + [("Orders", f"D{r}", content) for r in range(4, 14)]
    change(book, *changes)
    _, notes = order_rows(book)
    warning = texts(notes, "warning")[0]
    assert "personal data" in warning and content not in warning


def test_empty_order_number(book):
    """The row number is used instead."""
    change(book, ("Orders", "A7", None))
    orders, notes = order_rows(book)
    assert orders[3][0] == "ROW 7" and "order number is empty" in texts(notes, "warning")[0]


def test_weights_in_grams(tmp_path):
    """Half of the orders heavier than the vehicle point to a wrong unit."""
    case = small_case()
    case["orders"] = [[a, b, kg * 1000] for a, b, kg in case["orders"]]
    path = tmp_path / tool.WORKBOOK
    fill_workbook(path, case)
    problem = only(tool.read_and_check(path, nobody)[2])
    assert "The weights look like grams." in problem["problem"]


def test_weight_heading_in_grams(book):
    """A heading with another unit is a question for the user."""
    problem = only(problems_after(book, ("Orders", "C3", "Weight (g)")))
    assert 'The heading of the weights is "Weight (g)"' in problem["problem"]


ORDER_TEXT = "order_id,location_id,weight_kg\n1001,C001,12.5\n1002,c002,8.0\n1003,C002,4.2\n"
ORDER_LIST = [["1001", "C001", 12.5], ["1002", "C002", 8.0], ["1003", "C002", 4.2]]


@pytest.fixture
def no_orders(tmp_path):
    """Path of a workbook without orders."""
    case = small_case()
    case["orders"] = []
    path = tmp_path / tool.WORKBOOK
    fill_workbook(path, case)
    set_input(path, "tests.sizes.0", None)
    set_input(path, "tests.sizes.1", None)
    set_input(path, "tests.sizes.2", None)
    return path


@pytest.mark.parametrize("data", [
    ORDER_TEXT.encode(),
    ("\ufeff" + ORDER_TEXT).encode(),
    ORDER_TEXT.replace("\n", "\r\n").encode(),
    ORDER_TEXT.replace(",", ";").replace(".", ",").encode(),
    ("sep=;\n" + ORDER_TEXT.replace(",", ";")).encode(),
    ORDER_TEXT.replace(",", "\t").encode("utf-16"),
    ("weight_kg;order_id;location_id;Straße\n12,5;1001;C001;x\n8,0;1002;c002;x\n"
     "4,200;1003;C002;x\n").encode("cp1252"),
])  # fmt: skip
def test_orders_csv(no_orders, data):
    """Commas, semicolons, decimal commas and the encodings of Excel."""
    (no_orders.parent / "orders.csv").write_bytes(data)
    assert order_rows(no_orders)[0] == ORDER_LIST


def test_orders_csv_with_problems(no_orders):
    """Lines are named as in a text editor."""
    text = "order_id;location_id;weight_kg\n1;C001;1,234\n2;C002;12.5\n3;C002;\n4;C003;8,5\n"
    (no_orders.parent / "orders.csv").write_text(text)
    first, second = tool.read_and_check(no_orders, nobody)[2]
    assert first["place"] == "orders.csv, line 4" and first["problem"] == "The weight is empty."
    assert second["place"] == "orders.csv, line 2" and "1234 or 1.234" in second["problem"]


def test_orders_csv_without_headings(no_orders):
    """The first line of the file is explained."""
    (no_orders.parent / "orders.csv").write_text("1001,C001,12.5\n1002,C002,8\n")
    problem = only(tool.read_and_check(no_orders, nobody)[2])
    assert problem["place"] == "orders.csv" and "order_id,location_id" in problem["fix"]


def test_orders_in_sheet_and_csv(book):
    """The program asks which orders to use and does not repeat the question."""
    (book.parent / "orders.csv").write_text(ORDER_TEXT)
    problem = only(tool.read_and_check(book, nobody)[2])
    assert "in the workbook and in orders.csv" in problem["problem"]
    set_input(book, "tests.sizes.0", 2)
    set_input(book, "tests.sizes.1", None)
    set_input(book, "tests.sizes.2", None)
    ask = Answers("csv")
    for _ in range(2):
        inputs, notes, problems = tool.read_and_check(book, ask)
        assert problems == [] and inputs["orders"] == ORDER_LIST
        assert inputs["places"] == ["DEPOT", "C001", "C002"]
    assert len(ask.questions) == 1
    (book.parent / "orders.csv").write_text(ORDER_TEXT + "1004,C003,3\n")
    assert len(tool.read_and_check(book, Answers("workbook"))[0]["orders"]) == 10


# Locations


def test_exchanged_coordinates(book):
    """Latitude and longitude in the wrong columns."""
    problem = only(problems_after(book, ("Locations", "B6", 5.1342), ("Locations", "C6", 52.0935)))
    assert problem["place"] == "Sheet Locations, row 6"
    assert "seem to be exchanged for C002" in problem["problem"]


def test_impossible_latitude(book):
    """A latitude above 90 can only be a longitude."""
    changes = [("Locations", f"{a}{r}", x) for r, x in ((4, 101.5), (5, 101.6)) for a in "B"]
    problem = only(problems_after(book, *changes))
    assert "exchanged" in problem["problem"]


def test_missing_decimal_point(book):
    """A coordinate without its decimal point."""
    problem = only(problems_after(book, ("Locations", "B6", 520935)))
    assert "between -90 and 90" in problem["problem"]


def test_location_far_away(book):
    """One location in another part of the world, or a wrong depot."""
    problem = only(problems_after(book, ("Locations", "B6", -12.0), ("Locations", "C6", 15.1)))
    assert problem["problem"].startswith("C002 is 7,") and "from the depot" in problem["problem"]
    change(book, ("Locations", "B6", 52.0935), ("Locations", "C6", 5.1342))
    problem = only(problems_after(book, ("Locations", "B4", 12.1)))
    assert "coordinates of the depot may be wrong" in problem["problem"]


def test_other_problems_of_locations(book):
    """Texts, two different rows and rows without a number."""
    problem = only(problems_after(book, ("Locations", "B6", "52 N 5")))
    assert problem["place"] == "Sheet Locations, row 6" and "decimal degrees" in problem["fix"]
    change(book, ("Locations", "B6", "52,0935"), ("Locations", "A20", "c002"),
           ("Locations", "B20", 52.09), ("Locations", "C20", 5.13))  # fmt: skip
    problem = only(tool.read_and_check(book, nobody)[2])
    assert "two different coordinates, namely C002 (rows 6 and 20)" in problem["problem"]
    problem = only(problems_after(book, ("Locations", "A20", None)))
    assert problem["problem"] == "The location number is empty."


def test_extra_locations_are_ignored(book):
    """Locations without an order may stay in the list."""
    change(book, ("Locations", "A30", "C500"), ("Locations", "B30", "?"))
    inputs, _, problems = tool.read_and_check(book, nobody)
    assert problems == [] and "C500" not in inputs["coordinates"]


# Size and speed


def test_large_workbook(tmp_path):
    """A workbook with 300 locations is read in less than 15 seconds."""
    case = small_case()
    names = [f"C{k:03d}" for k in range(1, 301)]
    case["places"] = ["DEPOT"] + names
    case["coordinates"] = {
        p: [52 + 0.1 * math.sin(k), 5 + 0.1 * math.cos(1.7 * k)]
        for k, p in enumerate(case["places"])
    }
    spots = [case["coordinates"][p] for p in case["places"]]
    case["km"] = [[0.0 if a == b else round(1.3 * tool.straight_km(a, b) + 0.5, 3) for b in spots]
                  for a in spots]  # fmt: skip
    case["min"] = [[round(2 * x, 2) for x in row] for row in case["km"]]
    case["orders"] = [[str(k), p, 2.0] for k, p in enumerate(names)]
    path = tmp_path / tool.WORKBOOK
    fill_workbook(path, case)
    begin = time.time()
    inputs, _, problems = tool.read_and_check(path, nobody)
    assert time.time() - begin < 15
    assert problems == [] and inputs["km"] == case["km"] and inputs["places"] == case["places"]


# Values that are readable but cannot be right


WRONG_UNITS = [
    ("day_price", 24.0, "26.7 USD", "One litre of fuel costs 1.62 EUR and one kWh by day 24 EUR"),
    ("fuel_price", 162.0, "180 USD", "one hour of a driver 21.5 EUR"),
    ("wage", 21000.0, "23,333 USD", "not per month"),
    ("ice.price", 24.0, "26.7 USD", "The conventional vehicle costs 24 EUR"),
    ("ice.maint", 7.0, "7.78 USD", "The maintenance costs of both vehicles are very different"),
    ("battery.price_kwh", 0.26, "0.289 USD", "Check the battery price per kWh"),
    ("ev.range", 900.0, "Check the battery capacity", "Check the battery capacity, the range"),
    ("carbon_tonne", 0.08, "0.0889 USD", "per tonne, not per kg"),
]


@pytest.mark.parametrize("name, content, with_rate, without", WRONG_UNITS)
def test_wrong_unit_gives_a_warning(book, name, content, with_rate, without):
    """Prices are compared with usual prices in USD, or with each other without a rate."""
    for rate, words in ((0.9, with_rate), (None, without)):
        set_input(book, "usd_rate", rate)
        set_input(book, name, content)
        _, notes, problems = tool.read_and_check(book, nobody)
        assert problems == []
        assert any(words in x for x in texts(notes, "warning")), texts(notes, "warning")


def test_wrong_exchange_rate_gives_one_warning(book):
    set_input(book, "usd_rate", 0.0033)
    found = texts(tool.read_and_check(book, nobody)[1], "warning")
    assert len([x for x in found if "USD" in x]) == 1 and "Check the exchange rate" in str(found)


@pytest.mark.parametrize("rates", [(300.0, 1.0), (None, None)])
def test_usual_values_of_different_countries_give_no_warning(rates):
    """Prices in Sri Lankan rupees and in US dollars."""
    lkr = {"currency": "LKR", "fuel_price": 121.0, "day_price": 21.8, "night_price": 18.7,
           "wage": 333.0, "carbon_tonne": 37500.0, "demand_month": 1100.0, "ice": (3.1e6, 1.66),
           "ev": (1.2e6, 1.14), "battery": 28000.0, "ac": 80000.0, "dc": 2.5e6}  # fmt: skip
    usd = {"currency": "USD", "fuel_price": 0.95, "day_price": 0.13, "night_price": 0.1,
           "wage": 28.0, "carbon_tonne": 5.0, "demand_month": 14.0, "ice": (42000.0, 0.12),
           "ev": (55000.0, 0.08), "battery": 150.0, "ac": 1500.0, "dc": 30000.0}  # fmt: skip
    for prices, rate in zip((lkr, usd), rates):
        inputs, findings = small_case(), tool.Findings()
        inputs["usd_rate"] = rate
        inputs["tests"]["prices"] = {}
        for key, value in prices.items():
            if key in ("ice", "ev"):
                inputs[key]["price"], inputs[key]["maint"] = value
            elif key in ("battery", "ac", "dc"):
                inputs[key]["price_kwh" if key == "battery" else "price"] = value
            else:
                inputs[key] = value
        tool.check_sense(inputs, {}, findings)
        assert texts(findings.notes, "warning") == []


def test_units_and_dollars_in_the_workbook(book):
    """The advice names the right cell, and every price has a value in USD and a usual range."""
    sheet = openpyxl.load_workbook(book)["General"]
    assert cell_of("usd_rate") == ("General", "C6")
    assert "=115*General!$C$6" in str([c.value for c in sheet["G"]])
    book_in = openpyxl.load_workbook(book)
    for name, number, column, row, entry in tool.input_places():
        at, sheet = tool.columns_of(name), book_in[name]
        unit = sheet.cell(number, at["unit"]).value
        assert unit.startswith("=IF(General!$C$5") == row["unit"].startswith("currency")
        price = row["unit"].startswith("currency") and entry["path"] != "usd_rate"
        assert bool(entry["usd"]) == price, entry["path"]
        if price:
            cell = sheet.cell(number, at["usd"] + column - 3)
            assert "/General!$I$6" in cell.value and sheet.cell(number, at["usual"]).value


def test_changed_unit_stops_the_run(book):
    sheet, cell = cell_of("day_price")
    unit = f"D{cell[1:]}"
    change(book, (sheet, unit, "cent per kWh"))
    problem = only(tool.read_and_check(book, nobody)[2])
    assert "was changed to \"cent per kWh\"" in problem["problem"]
    assert "EUR per kWh" in problem["fix"]
    for allowed in ("EUR per kWh", "eur/kWh", "currency per kWh", None):
        change(book, (sheet, unit, allowed))
        assert tool.read_and_check(book, nobody)[2] == []


def test_text_with_three_decimals_can_be_a_thousand(book):
    set_input(book, "ice.price", "25.000")
    assert "can mean 25000 or 25.000" in only(tool.read_and_check(book, nobody)[2])["problem"]


def test_hidden_rows_are_named(book):
    wb = openpyxl.load_workbook(book)
    wb["Orders"].row_dimensions[6].hidden = True
    wb.save(book)
    _, notes, problems = tool.read_and_check(book, nobody)
    assert problems == []
    assert any("1 hidden row is included" in x for x in texts(notes, "warning"))


def test_one_order_in_grams(book):
    wb = openpyxl.load_workbook(book)
    sheet = wb["Orders"]
    row = next(r for r in range(1, 20) if sheet.cell(r, 3).value == 5.5)
    sheet.cell(row, 3).value = 26200
    wb.save(book)
    assert "26,200 kg" in only(tool.read_and_check(book, nobody)[2])["problem"]
    assert "26,200 kg" in only(tool.read_and_check(book, lambda *x: "n")[2])["problem"]
    _, notes, problems = tool.read_and_check(book, lambda *x: "y")
    assert problems == [] and "Very heavy orders are used, as confirmed" in texts(notes, "found")


def test_decimal_commas_between_commas(book):
    wb = openpyxl.load_workbook(book)
    wb["Orders"].delete_rows(5, 40)
    wb.save(book)
    lines = ["order_id,location_id,weight_kg"] + [f"{k},C00{k},12,5" for k in range(1, 8)]
    (book.parent / "orders.csv").write_text("\n".join(lines))
    assert "decimal commas" in only(tool.read_and_check(book, nobody)[2])["problem"]


def test_file_with_a_hidden_ending(book):
    (book.parent / "orders.csv.txt").write_text("order_id,location_id,weight_kg\n1,C001,5\n")
    problem = only(tool.read_and_check(book, nobody)[2])
    assert problem["place"] == "orders.csv.txt" and "Rename it to orders.csv" in problem["fix"]
