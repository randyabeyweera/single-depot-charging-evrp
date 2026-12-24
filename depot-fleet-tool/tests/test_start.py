"""Tests of the terminal dialogue with simple stand-ins for reading, solving and reporting."""

import builtins

import pytest

import depot_fleet_tool as tool

PROBLEM = {"place": "Sheet Vehicles, cell C6", "problem": "The range is empty.", "fix": "Enter km."}


class FakeStudy:
    """Behaves like the solver but returns at once."""

    stages = {"day": 5.0}

    def __init__(self, inputs, base, day, level, folder, workers=None, log=print):
        self.done = []

    def prepare(self, show):
        show(1.0, 0, "ready")

    def expected_seconds(self):
        return self.stages

    def run(self, stage, show):
        self.done.append(stage)
        show(1.0, 0, stage)

    def results(self):
        return {"checks": [], "stages": list(self.done)}

    def close(self):
        pass


def small_inputs():
    """The few values that the main program reads itself."""
    return {
        "name": "Busy day / north",
        "orders": [["1", "C1", 5.0], ["2", "C2", 7.5]],
        "places": ["DEPOT", "C1", "C2"],
        "coordinates": {"DEPOT": [1.0, 1.0], "C1": [1.1, 1.0], "C2": [1.0, 1.1]},
        "km": [[0, 1, 2], [1, 0, 1], [2, 1, 0]],
        "min": [[0, 3, 5], [3, 0, 3], [5, 3, 0]],
        "source": "own",
        "traffic": 1.0,
        "currency": "LKR",
        "usd_rate": 300.0,
        "ice": {"economy": 12.0},
        "ev": {"range": 100.0},
        "battery": {"kwh": 20.0},
        "tests": {"level": 1},
    }


@pytest.fixture
def desk(monkeypatch, tmp_path):
    """A user at the keyboard whose answers come from a list."""
    answers = []
    book = tmp_path / tool.WORKBOOK
    monkeypatch.setattr(builtins, "input", lambda *_: answers.pop(0))
    monkeypatch.setattr(tool, "open_for_user", lambda path: None)
    monkeypatch.setattr(tool, "create_workbook", lambda path: path.write_text("new"))
    monkeypatch.setattr(tool, "read_and_check", lambda path, ask: (small_inputs(), [], []))
    monkeypatch.setattr(tool, "check_tables", lambda inputs: ([], []))
    monkeypatch.setattr(tool, "model_values", lambda inputs: {})
    monkeypatch.setattr(tool, "values_table", lambda inputs, base: [])
    monkeypatch.setattr(tool, "build_day", lambda inputs, base: ({}, [], []))
    monkeypatch.setattr(tool, "Study", FakeStudy)

    def report(inputs, base, values, notes, results, folder, log):
        (folder / "report.pdf").write_text("report")
        return {"file": folder / "report.pdf", "pages": 1, "titles": {}}

    monkeypatch.setattr(tool, "write_report", report)
    talk = tool.Dialogue()
    talk.someone = True
    return talk, book, answers


def test_first_start_creates_the_workbook_and_continues(desk):
    talk, book, answers = desk
    answers += ["", "y"]
    assert tool.run_study(talk, book, None, None) == 0
    folder = next((book.parent / "results").iterdir())
    assert folder.name.endswith("_busy_day_north")
    assert {x.name for x in folder.iterdir()} == {"report.pdf", "inputs_used.xlsx", "log.txt"}
    assert "The inputs are complete with 2 orders, 2 locations, 12.5 kg." in (folder / "log.txt").read_text()


def test_problems_are_listed_until_they_are_corrected(desk, monkeypatch, capsys):
    talk, book, answers = desk
    book.write_text("x")
    replies = [(None, [], [PROBLEM]), (small_inputs(), [], [])]
    monkeypatch.setattr(tool, "read_and_check", lambda path, ask: replies.pop(0))
    seen = []
    monkeypatch.setattr(
        tool.Dialogue,
        "wait",
        lambda self, text: seen.append((book.parent / "input_problems.txt").read_text()) or True,
    )
    answers += ["y"]
    assert tool.run_study(talk, book, None, None) == 0
    assert "Sheet Vehicles, cell C6. The range is empty." in seen[0]
    assert "1 problem found." in capsys.readouterr().out
    assert not (book.parent / "input_problems.txt").exists()


def test_user_stops_at_the_list_of_problems(desk, monkeypatch):
    talk, book, answers = desk
    book.write_text("x")
    monkeypatch.setattr(tool, "read_and_check", lambda path, ask: (None, [], [PROBLEM]))
    answers += ["q"]
    assert tool.run_study(talk, book, None, None) == 1
    assert not (book.parent / "results").exists()


def test_wrong_inputs_are_read_again(desk, capsys):
    talk, book, answers = desk
    book.write_text("x")
    answers += ["maybe", "n", "", "n", "q"]
    assert tool.run_study(talk, book, None, None) == 1
    assert not (book.parent / "results").exists()
    out = capsys.readouterr().out
    assert out.count("The inputs are complete") == 2
    assert "20.0 kWh per 100 km" in out and "8.3 litres per 100 km" in out


def test_files_are_copied_as_they_were_read(desk, monkeypatch):
    talk, book, answers = desk
    book.write_text("first")
    (book.parent / "orders.csv").write_text("orders")
    (book.parent / "distances.csv").write_text("distances")
    monkeypatch.setattr(FakeStudy, "prepare", lambda self, show: book.write_text("changed"))
    answers += ["y"]
    assert tool.run_study(talk, book, None, None) == 0
    folder = next((book.parent / "results").iterdir())
    assert (folder / "inputs_used.xlsx").read_text() == "first"
    assert (folder / "orders.csv").read_text() == "orders"
    assert (folder / "distances.csv").read_text() == "distances"


def test_problem_of_the_map_service_is_not_blamed_on_the_workbook(desk, monkeypatch, capsys):
    talk, book, answers = desk
    book.write_text("x")
    without = dict(small_inputs(), km=None, min=None)
    monkeypatch.setattr(tool, "read_and_check", lambda path, ask: (dict(without), [], []))
    refused = {"place": "Distances", "problem": "No key.", "fix": "Copy it.", "service": True}
    monkeypatch.setattr(tool, "get_distances", lambda *x: [refused])
    answers += ["q"]
    assert tool.run_study(talk, book, None, None) == 1
    out = capsys.readouterr().out
    assert "The workbook is fine" in out and "Press Enter to try again" in out
    assert "Correct the workbook" not in out


def test_short_file_lock_is_no_problem(tmp_path, monkeypatch):
    real, calls = tool.os.replace, []

    def held(part, path):
        calls.append(1)
        if len(calls) < 4:
            raise PermissionError
        real(part, path)

    monkeypatch.setattr(tool.os, "replace", held)
    monkeypatch.setattr(tool.time, "sleep", lambda s: None)
    tool.write_text(tmp_path / "a.txt", "text")
    assert (tmp_path / "a.txt").read_text() == "text" and len(calls) == 4


def test_versions_agree():
    root = tool.Path(tool.__file__).parent
    head = (root / "depot_fleet_tool.py").read_text(encoding="utf-8").split("# ///")[1]
    pins = {x.strip() for x in (root / "tests" / "requirements.txt").read_text().splitlines()}
    for pin in tool.re.findall(r'"([\w-]+==[\d.]+)"', head):
        assert pin in pins, pin


def test_nobody_at_the_keyboard_never_waits(desk, monkeypatch):
    talk, book, _ = desk
    book.write_text("x")
    talk.someone = False
    assert tool.run_study(talk, book, None, None) == 1
    talk.yes = True
    assert tool.run_study(talk, book, None, None) == 0
    monkeypatch.setattr(tool, "read_and_check", lambda path, ask: (None, [], [PROBLEM]))
    assert tool.run_study(talk, book, None, None) == 1


def test_google_distances_are_requested_once(desk, monkeypatch):
    talk, book, answers = desk
    book.write_text("x")
    calls = []

    def without_distances(path, ask):
        inputs = small_inputs()
        inputs["km"] = inputs["min"] = None
        return inputs, [], []

    def google(inputs, folder, ask, ask_key, say):
        calls.append(1)
        inputs.update(km=small_inputs()["km"], min=small_inputs()["min"], source="Google Maps")
        return []

    replies = [({}, [], [PROBLEM]), ({}, [], [])]
    monkeypatch.setattr(tool, "read_and_check", without_distances)
    monkeypatch.setattr(tool, "get_distances", google)
    monkeypatch.setattr(tool, "build_day", lambda inputs, base: replies.pop(0))
    answers += ["", "y"]
    assert tool.run_study(talk, book, None, None) == 0
    assert len(calls) == 1


def test_a_report_with_a_problem_does_not_stop_the_other_stages(desk, monkeypatch, capsys):
    talk, book, answers = desk
    book.write_text("x")
    monkeypatch.setattr(FakeStudy, "stages", {"day": 5.0, "tests": 5.0})
    written = []

    def report(inputs, base, values, notes, results, folder, log):
        written.append(results["stages"])
        if len(written) == 1:
            raise tool.ToolError("The report could not be checked.")
        return {"file": folder / "report.pdf", "pages": 1, "titles": {}}

    monkeypatch.setattr(tool, "write_report", report)
    answers += ["y"]
    assert tool.run_study(talk, book, None, None) == 0
    assert written == [["day"], ["day", "tests"]]
    assert "The report could not be checked." in capsys.readouterr().out


def test_keys_are_not_logged(desk, monkeypatch):
    talk, _, _ = desk
    monkeypatch.setattr(tool.getpass, "getpass", lambda question: "secret-key")
    assert talk.ask_key("Key:") == "secret-key"
    assert "secret-key" not in "\n".join(talk.lines)


def test_unknown_workbook_gives_a_plain_message(tmp_path, capsys):
    assert tool.start([str(tmp_path / "other.xlsx")]) == 1
    assert "was not found" in capsys.readouterr().out


def test_unexpected_problem_is_kept_in_a_file(desk, monkeypatch, tmp_path, capsys):
    _, book, _ = desk
    book.write_text("x")

    def broken(path, ask):
        raise ZeroDivisionError("numbers")

    monkeypatch.setattr(tool, "read_and_check", broken)
    assert tool.start([str(book)]) == 3
    assert "ZeroDivisionError" in (tmp_path / "error_details.txt").read_text()
    assert "Traceback" not in capsys.readouterr().out
