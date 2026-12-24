"""Tests of the distance tables and lists, and of both map services with a simulated server."""

import http.server
import json
import threading
import time

import openpyxl
import pytest
from make_example import fill_workbook
from test_inputs import (
    PLACES,
    SPOTS,
    Answers,
    book,  # noqa: F401
    change,
    complete,  # noqa: F401
    nobody,
    only,
    problems_after,
    set_input,
    small_case,
    texts,
)

import depot_fleet_tool as tool

KEY = "test-key-0123456789"


def write_tables(path, km=None, minutes=None, names=None, **changes):
    """Write a workbook with other tables. A table of False leaves the sheet empty."""
    case = small_case()
    case.update(changes)
    if km is not None:
        case["km"] = km or None
    if minutes is not None:
        case["min"] = minutes or None
    if names:
        case["places"] = names
    fill_workbook(path, case)
    return case


@pytest.fixture
def bare(tmp_path):
    """Path of a workbook with coordinates and without distances."""
    path = tmp_path / tool.WORKBOOK
    write_tables(path, False, False)
    return path


def distance_text(mark=",", point=".", head="from,to,km,min", leave=()):
    """A list of all journeys as text."""
    case = small_case()
    lines = [head.replace(",", mark)]
    for i, a in enumerate(PLACES):
        for j, b in enumerate(PLACES):
            if i != j and (a, b) not in leave:
                numbers = [str(case[k][i][j]).replace(".", point) for k in ("km", "min")]
                lines.append(mark.join([a, b, *numbers][: head.count(",") + 1]))
    return "\n".join(lines) + "\n"


# Tables in the sheets


def test_tables_in_another_order(tmp_path):
    """Rows and columns are matched by their labels, others are ignored."""
    path = tmp_path / tool.WORKBOOK
    case = write_tables(path)
    names = ["C900"] + PLACES[::-1]
    index = [PLACES.index(x) if x in PLACES else None for x in names]
    turned = [
        [77.0 if i is None or j is None else case["min"][i][j] for j in index] for i in index
    ]
    wb = openpyxl.load_workbook(path)
    look = tool.cell_styles()
    tool.write_square(wb["Travel times"], [" depot" if x == "DEPOT" else x for x in names], turned,
                     look)  # fmt: skip
    wb["Travel times"].cell(5, 1).value = "c900"
    wb.save(path)
    inputs, _, problems = tool.read_and_check(path, nobody)
    assert problems == [] and inputs["min"] == case["min"] and inputs["km"] == case["km"]


def test_table_at_the_top_of_the_sheet(book):
    """A table may be pasted into cell A1, over the title."""
    case = small_case()
    wb = openpyxl.load_workbook(book)
    del wb["Distances"]
    sheet = wb.create_sheet("Distances")
    sheet.append(["from_location"] + PLACES)
    for name, row in zip(PLACES, case["km"]):
        sheet.append([name, *row])
    wb.save(book)
    inputs, _, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs["km"] == case["km"]


@pytest.mark.parametrize("cell", ["A5", "B4"])
def test_depot_without_its_name(book, cell):
    """The depot needs its name in the first row and the first column."""
    problem = only(problems_after(book, ("Distances", cell, "Warehouse")))
    assert problem["problem"].startswith("The depot is missing. Its name has to be DEPOT.")


def test_table_without_depot(book):
    """No row and no column has the name DEPOT."""
    problem = only(problems_after(book, ("Distances", "A5", "X"), ("Distances", "B4", "X")))
    assert "no row and no column with the name DEPOT" in problem["problem"]


def test_missing_row_or_column(book):
    """Locations with an order are named if they are not in a table."""
    problem = only(problems_after(book, ("Distances", "A7", None), ("Distances", "A8", None)))
    assert problem["place"] == "Sheet Distances"
    assert problem["problem"] == "The locations C002 and C003 have orders but no row."
    change(book, ("Distances", "A7", "C002"), ("Distances", "A8", "C003"))
    assert "but no column" in only(problems_after(book, ("Travel times", "D4", None)))["problem"]


def test_similar_location_number(tmp_path):
    """Leading zeros that were lost are pointed out."""
    path = tmp_path / tool.WORKBOOK
    write_tables(path, orders=[["1", "007", 5.0]], names=["DEPOT", "7"] + PLACES[2:],
                 coordinates={})  # fmt: skip
    set_input(path, "tests.sizes.0", 1)
    set_input(path, "tests.sizes.1", None)
    set_input(path, "tests.sizes.2", None)
    assert "There is a location 7." in only(tool.read_and_check(path, nobody)[2])["problem"]


def test_location_twice(book):
    """A location number may be there only once."""
    problem = only(problems_after(book, ("Distances", "A7", "C001")))
    assert "there twice" in problem["problem"] and "A7" in problem["place"]


def test_missing_cells_from_other_direction(book):
    """The program asks once for all missing cells of both tables."""
    cells = [("Distances", "D6", None), ("Travel times", "E5", None)]
    first, second = problems_after(book, *cells)
    assert first["place"] == "Sheet Distances, cell D6"
    assert second["place"] == "Sheet Travel times, cell E5"
    ask = Answers("n", "y")
    assert len(tool.read_and_check(book, ask)[2]) == 2
    inputs, notes, problems = tool.read_and_check(book, ask)
    case = small_case()
    assert problems == [] and len(ask.questions) == 2
    assert "2 distances or travel times are missing" in ask.questions[0]
    assert inputs["km"][1][2] == case["km"][2][1] and inputs["min"][0][3] == case["min"][3][0]
    assert "2 distances or travel times taken from the other direction" in texts(notes, "found")


def test_both_directions_are_missing(book):
    """Without any value there is nothing to offer."""
    ask = Answers("y")
    problem = only(problems_after(book, ("Distances", "D6", None), ("Distances", "C7", None),
                                  ask=ask))  # fmt: skip
    assert ask.questions == [] and problem["place"] == "Sheet Distances, cells D6 and C7"


def test_no_travel_times(tmp_path):
    """Times are calculated from the average speed, if it is entered."""
    path = tmp_path / tool.WORKBOOK
    write_tables(path, minutes=False)
    problem = only(tool.read_and_check(path, nobody)[2])
    assert problem["place"] == "Sheet General, cell C29"
    assert problem["problem"] == "There are distances but no travel times."
    set_input(path, "speed", 24)
    inputs, notes, problems = tool.read_and_check(path, nobody)
    assert problems == [] and inputs["times_from_speed"] and inputs["speed"] == 24.0
    assert inputs["min"][0][1] == pytest.approx(inputs["km"][0][1] / 24 * 60)
    assert "average speed of 24 km/h" in texts(notes, "found")[0]


@pytest.mark.parametrize("cell, content, word", [
    ("D6", -3, "negative for C001 to C002"),
    ("D6", 0, "The distance is 0 for C001 to C002."),
    ("D6", "n/a", '"n/a" is not a number.'),
    ("D6", "1,234", '"1,234" can mean 1234 or 1.234.'),
    ("D6", "#N/A", "gives the error"),
    ("D6", 510, "above 150 km/h for C001 to C002"),
    ("D6", 0.6, "0.6 km by road but 3.8 km in a straight line."),
])  # fmt: skip
def test_wrong_distance(book, cell, content, word):
    """Wrong cells of a table are named by their journey or cell."""
    assert word in only(problems_after(book, ("Distances", cell, content)))["problem"]


def test_numbers_as_text_in_tables(book):
    """Text numbers are read, values from a location to itself are not used."""
    change(book, ("Distances", "D6", "4,9"), ("Distances", "D7", 3), ("Distances", "B5", "0"))
    inputs, notes, problems = tool.read_and_check(book, nobody)
    assert problems == [] and inputs["km"][1][2] == 4.9 and inputs["km"][2][2] == 0.0
    assert len(texts(notes, "corrected")) == 2


@pytest.mark.parametrize("km, minutes, word", [
    (1000, 1, "The average speed is 23,994 km/h."),
    (1000, 1, "The distances look like metres."),
    (1, 1 / 60, "The travel times look like hours."),
    (1, 60, "The travel times look like seconds."),
    (1000, 60, "like metres and the travel times like seconds."),
    (0, 1, "All distances are 0."),
    (1, 0, "All travel times are 0."),
])  # fmt: skip
def test_wrong_units(km, minutes, word):
    """The average speed shows a wrong unit."""
    case = small_case()
    case["km"] = [[x * km for x in row] for row in case["km"]]
    case["min"] = [[x / 24 * 27 * minutes for x in row] for row in case["min"]]
    assert word in only(tool.check_tables(case)[1])["problem"]


def test_customer_beyond_the_electric_range():
    """The user is told that some options will not be possible."""
    case = small_case()
    case["km"] = [[x * 12 for x in row] for row in case["km"]]
    case["min"] = [[x * 12 for x in row] for row in case["min"]]
    notes, problems = tool.check_tables(case)
    warning = only([dict(text=x) for x in texts(notes, "warning")])["text"]
    assert problems == [] and "beyond the range" in warning and "will probably not be possible" in warning


# distances.csv


@pytest.mark.parametrize("text", [
    distance_text(),
    distance_text(";"),
    distance_text(";", ","),
    distance_text("\t", ","),
    distance_text(head="from_location,to_location,distance_km,duration_min"),
    distance_text().replace("DEPOT", "depot").replace("C001", " c001 "),
])  # fmt: skip
def test_distances_csv(bare, text):
    """Commas, semicolons, tabs and decimal commas."""
    (bare.parent / "distances.csv").write_text(text, encoding="utf-8")
    inputs, _, problems = tool.read_and_check(bare, nobody)
    case = small_case()
    assert problems == [] and inputs["km"] == case["km"] and inputs["min"] == case["min"]
    assert inputs["source"] == "own"


def test_distances_csv_without_times(bare):
    """The last column can be missing if the average speed is entered."""
    (bare.parent / "distances.csv").write_text(distance_text(head="from,to,km"))
    assert "no travel times" in only(tool.read_and_check(bare, nobody)[2])["problem"]
    set_input(bare, "speed", 30)
    assert tool.read_and_check(bare, nobody)[0]["times_from_speed"]


@pytest.mark.parametrize("text, word", [
    ("from_location,DEPOT,C001\nDEPOT,0,3.2\nC001,3.4,0\n", "This is a square table"),
    ("DEPOT,C001,3.2,9\nC001,DEPOT,3.4,10\n", "This is a square table"),
    ("a,b,c\n1,2,3\n", "The first line has to be from,to,km,min."),
    (distance_text() + "DEPOT,C001,99,99\n", "twice with different values"),
    (distance_text() + ",C001,99,99\n", "The location number is empty."),
    (distance_text() + "C001,C009,x,99\n", '"x" is not a number.'),
])  # fmt: skip
def test_problems_of_distances_csv(bare, text, word):
    """Each problem of the file has a message with its line."""
    (bare.parent / "distances.csv").write_text(text)
    problem = only(tool.read_and_check(bare, nobody)[2])
    assert problem["place"].startswith("distances.csv") and word in problem["problem"]


def test_missing_lines_of_distances_csv(bare):
    """Missing journeys and missing locations."""
    path = bare.parent / "distances.csv"
    path.write_text(distance_text(leave=[("C001", "C002")]))
    first, second = tool.read_and_check(bare, nobody)[2]
    assert first["problem"] == "The distance is missing for C001 to C002."
    assert second["problem"] == "The travel time is missing for C001 to C002."
    assert tool.read_and_check(bare, Answers("y"))[2] == []
    path.write_text("".join(x + "\n" for x in distance_text().split() if "C003" not in x))
    problem = only(tool.read_and_check(bare, nobody)[2])
    assert problem["problem"] == "Location C003 has an order but no line in this file."


def test_distances_in_sheet_and_csv(book):
    """The program asks which distances to use."""
    (book.parent / "distances.csv").write_text(distance_text().replace(",C001,", ",C001,1"))
    problem = only(tool.read_and_check(book, nobody)[2])
    assert "in the workbook and in distances.csv" in problem["problem"]
    inputs, notes, problems = tool.read_and_check(book, Answers("workbook"))
    assert problems == [] and inputs["km"] == small_case()["km"]
    assert "as chosen" in texts(notes, "found")[0]


# Coordinates


def test_coordinates_are_enough(bare):
    """Without distances but with all coordinates there is no problem."""
    inputs, _, problems = tool.read_and_check(bare, nobody)
    assert problems == [] and inputs["km"] is None and inputs["min"] is None


def test_missing_coordinates(bare):
    """The locations and the three ways are listed."""
    empty = [("Locations", cell, None) for cell in ("C6", "A7", "B7", "C7")]
    problem = only(problems_after(bare, *empty))
    assert "C002 and C003 have no coordinates" in problem["problem"]
    for word in ("openrouteservice", "Google Maps", "distances.csv"):
        assert word in problem["fix"]
    case = small_case()
    case["coordinates"] = {k: v for k, v in SPOTS.items() if k != "C002"}
    problem = only(tool.get_distances(dict(case, km=None), bare.parent, nobody, nobody, print))
    assert problem["problem"] == "C002 has no coordinates."


# A simulated map service


class Service:
    """Answers like openrouteservice or Google Maps. The script lists faults for each request."""

    def __init__(self):
        self.script, self.requests, self.lost, self.fragile = [], [], [], False
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            """Answers one request."""

            def do_POST(self):
                """Read the request and answer with a fault or with distances."""
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                service.requests.append(({k.lower(): v for k, v in self.headers.items()}, body))
                fault = service.script.pop(0) if service.script else None
                try:
                    service.answer(self, body, fault)
                except OSError:
                    pass

            def log_message(self, *args):
                """Write nothing."""

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/matrix"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def answer(self, handler, body, fault):
        """Send one answer. A fault is a status with a text and headers, or a word."""
        status, data, extra = 200, None, {}
        if fault == "break":
            handler.connection.close()
            return
        if fault == "slow":
            time.sleep(1.2)
        if fault == "page":
            data = b"<html>Please log in</html>"
        elif isinstance(fault, tuple):
            status, data, extra = (*fault, {})[:3]
            data = data if isinstance(data, bytes) else json.dumps(data).encode()
        elif "origins" in body:
            data = json.dumps(self.google(body)).encode()
        else:
            data = json.dumps(self.ors(body)).encode()
        handler.send_response(status)
        for name, content in extra.items():
            handler.send_header(name, content)
        size = len(data) + (500 if fault == "cut" else 0)
        handler.send_header("Content-Length", str(size))
        handler.end_headers()
        if fault == "drip":
            for piece in range(0, len(data), 40):
                handler.wfile.write(data[piece : piece + 40])
                time.sleep(0.1)
        else:
            handler.wfile.write(data)

    def road(self, a, b):
        """Distance in km between two coordinates given as latitude and longitude."""
        if any(max(abs(p[0] - x[0]), abs(p[1] - x[1])) < 1e-6 for p in (a, b) for x in self.lost):
            return None
        return 1.3 * tool.straight_km(a, b)

    def ors(self, body):
        """Answer of the matrix service."""
        assert body["metrics"] == ["distance", "duration"] and body["units"] == "km"
        spots = [x[::-1] for x in body["locations"]]
        rows, columns = ([spots[int(k)] for k in body[x]] for x in ("sources", "destinations"))
        assert len(rows) * len(columns) <= 3500
        km = [[self.road(a, b) for b in columns] for a in rows]
        if self.fragile and any(x is None for row in km for x in row):
            km = [[None] * len(columns) for _ in rows]
        seconds = [[None if x is None else x / 30 * 3600 for x in row] for row in km]
        return {"distances": km, "durations": seconds}

    def google(self, body):
        """Answer of the Routes API, in another order and without zeros."""
        rows, columns = (
            [tuple(x["waypoint"]["location"]["latLng"].values()) for x in body[k]]
            for k in ("origins", "destinations")
        )
        assert len(rows) * len(columns) <= 625
        out = []
        for i, a in enumerate(rows):
            for j, b in enumerate(columns):
                km = self.road(a, b)
                entry = {"originIndex": i, "destinationIndex": j, "status": {}}
                entry["condition"] = "ROUTE_NOT_FOUND" if km is None else "ROUTE_EXISTS"
                if km:
                    entry.update(distanceMeters=round(km * 1000), duration=f"{km * 120:.0f}s")
                elif km == 0:
                    entry["duration"] = "0s"
                out.append(entry)
        return out[::-1]


@pytest.fixture
def service(monkeypatch):
    """A simulated service, with short waiting times in the tool."""
    simulated = Service()
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setattr(tool, "ORS_URL", simulated.url)
    monkeypatch.setattr(tool, "GOOGLE_URL", simulated.url)
    monkeypatch.setattr(tool, "RETRY_WAITS", [0, 0])
    monkeypatch.setattr(tool, "MINUTE", 0.01)
    monkeypatch.setattr(tool, "ANSWER_LIMIT", 0.6)
    tool.GOOGLE_RECEIVED.clear()
    yield simulated
    simulated.server.shutdown()
    simulated.server.server_close()


class Session:
    """Reads a workbook and gets the distances as the main program does."""

    def __init__(self, path, *replies, key=KEY):
        self.path, self.ask, self.key, self.said = path, Answers(*replies), key, []

    def fetch(self):
        """Read the inputs and get the distances. Returns the inputs and the problems."""
        inputs, _, problems = tool.read_and_check(self.path, self.ask)
        assert problems == [] and inputs["km"] is None
        problems = tool.get_distances(
            inputs, self.path.parent, self.ask, lambda question: self.key, self.said.append
        )
        for text in self.said + [x for p in problems for x in p.values()]:
            assert KEY not in text and text.isascii() and ";" not in text
        return inputs, problems


def names_in(folder):
    """Names of all files in a folder."""
    return sorted(x.name for x in folder.iterdir())


def large_case(path, count):
    """A workbook with coordinates of many locations and without distances."""
    names = [f"C{k:03d}" for k in range(1, count)]
    spots = {p: [round(52 + 0.001 * k, 5), round(5 + 0.0007 * (k * 37 % 101), 5)]
             for k, p in enumerate(["DEPOT"] + names)}  # fmt: skip
    write_tables(path, False, False, coordinates=spots,
                 orders=[[str(k), p, 2.0] for k, p in enumerate(names)])  # fmt: skip
    return spots


def test_openrouteservice(bare, service):
    """The distances are saved with their source and read again without a question."""
    session = Session(bare, "1", "y")
    inputs, problems = session.fetch()
    assert problems == [] and inputs["source"] == "openrouteservice"
    headers, body = service.requests[0]
    assert headers["authorization"] == KEY and body["locations"][0] == [5.1, 52.1]
    assert len(service.requests) == 1
    folder = bare.parent
    assert names_in(folder) == ["depot_inputs.xlsx", "distances.csv", "distances_info.json"]
    assert all(KEY not in x.read_text(errors="replace") for x in folder.iterdir())
    again, notes, problems = tool.read_and_check(bare, nobody)
    assert problems == [] and again["source"] == "openrouteservice" and notes == []
    assert again["km"] == inputs["km"] and again["min"] == inputs["min"]
    road = 1.3 * tool.straight_km(SPOTS["DEPOT"], SPOTS["C001"])
    assert again["km"][0][1] == pytest.approx(road, abs=6e-4)
    assert again["min"][0][1] == pytest.approx(2 * again["km"][0][1], abs=0.01)


def test_choices_without_a_request(bare, service):
    """Own distances, no consent, no key, a wrong key and nobody at the keyboard."""
    assert "distances.csv" in only(Session(bare, "3").fetch()[1])["fix"]
    assert "nobody answered" in only(Session(bare).fetch()[1])["problem"]
    assert "nobody answered" in only(Session(bare, "1").fetch()[1])["problem"]
    session = Session(bare, "1", "n", "2", "n", "n", "3")
    session.fetch()
    assert len(session.ask.questions) == 6
    for key, word in ((None, "No key"), ("  ", "No key"), ("two words", "character"),
                      ("a\nb", "character"), ("\u00e9", "character")):  # fmt: skip
        assert word in only(Session(bare, "1", "y", key=key).fetch()[1])["problem"]
    assert service.requests == []


@pytest.mark.parametrize("fault, word", [
    ((401, {"error": "Authorization field missing"}), "did not accept the key"),
    ((403, {"error": "Access to this API has been disallowed"}), "did not accept the key"),
    ((403, {"error": "Quota exceeded"}), "for today are used up"),
    ((403, {}, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 7200)}),
     "for today are used up"),
    ((302, b"", {"Location": "http://127.0.0.1:9/"}), "sent to another address"),
    ((400, {"error": {"code": 6004, "message": "too many"}}), "refused the request (code 400)"),
    ((404, {"error": {"code": 6010, "message": "Could not find routable point within a radius of "
                      "350.0 meters of specified coordinate 3: 5.1 52.1."}}), "no road near location C003"),
])  # fmt: skip
def test_refused_by_openrouteservice(bare, service, fault, word):
    """A refusal has a clear message and leaves no file."""
    service.script = [fault]
    assert word in only(Session(bare, "1", "y").fetch()[1])["problem"]
    assert len(service.requests) == 1 and names_in(bare.parent) == ["depot_inputs.xlsx"]


@pytest.mark.parametrize("fault, word", [
    ((500, {}), "has a problem (code 500)"),
    ((503, b"busy"), "has a problem (code 503)"),
    ("break", "no answer"),
    ("cut", "no answer"),
    ("page", "no answer"),
    ("slow", "no answer"),
    ("drip", "no answer"),
])  # fmt: skip
def test_unstable_connection(bare, service, fault, word, monkeypatch):
    """The program tries again, and gives a message if it does not help."""
    if fault in ("slow", "drip"):
        monkeypatch.setattr(tool, "ANSWER_LIMIT", 0.25)
    service.script = [fault] * 2
    assert Session(bare, "1", "y").fetch()[1] == []
    assert len(service.requests) == 3
    (bare.parent / "distances.csv").unlink()
    service.script = [fault] * 3
    assert word in only(Session(bare, "1", "y").fetch()[1])["problem"]


def test_no_internet(bare, service):
    """Nothing listens at the address."""
    service.server.shutdown()
    service.server.server_close()
    problem = only(Session(bare, "1", "y").fetch()[1])
    assert problem["problem"] == "There is no answer from openrouteservice."


def test_limit_per_minute(bare, service):
    """The program waits at the limit per minute and says so."""
    service.script = [(429, {})]
    session = Session(bare, "1", "y")
    assert session.fetch()[1] == []
    assert any("asks for a pause" in x for x in session.said)
    (bare.parent / "distances.csv").unlink()
    service.script = [(429, {})] * 3
    assert "limit" in only(Session(bare, "1", "y").fetch()[1])["problem"]


def test_pace():
    """No more than the limit is sent in one minute."""
    tool_minute, tool.MINUTE = tool.MINUTE, 0.2
    try:
        pace, begin = tool.Pace(3), time.monotonic()
        for _ in range(7):
            pace.wait(1)
        assert time.monotonic() - begin >= 0.4
    finally:
        tool.MINUTE = tool_minute


def test_answer_that_cannot_be_read(bare, service):
    """An answer without distances."""
    service.script = [(200, {"durations": [[0]]})]
    assert "could not be read" in only(Session(bare, "1", "y").fetch()[1])["problem"]


def test_continues_after_the_daily_limit(tmp_path, service):
    """Blocks that were received are kept, and only the others are requested."""
    path = tmp_path / tool.WORKBOOK
    large_case(path, 130)  # 3 x 3 blocks
    service.script = [None] * 4 + [(403, {"error": "Quota exceeded"})]
    session = Session(path, "1", "y")
    problem = only(session.fetch()[1])
    assert "4 of 9 requests are finished and kept." in problem["problem"]
    assert "distances_part.json" in names_in(tmp_path)
    assert any("9 requests" in x for x in session.said)
    session = Session(path, "1", "y")
    inputs, problems = session.fetch()
    assert problems == [] and len(service.requests) == 10
    assert any("5 requests" in x for x in session.said)
    assert "distances_part.json" not in names_in(tmp_path)
    assert tool.read_and_check(path, nobody)[0]["km"] == inputs["km"]


def test_number_of_requests():
    """Number of requests for 171 and 300 delivery points."""
    for count, requests in ((172, 9), (301, 36)):
        names = [str(k) for k in range(count)]
        blocks, first = tool.blocks_to_get(names, {}, tool.ORS_SIDE)
        assert len(blocks) == requests and first**2 == requests
        assert max(len(a) * len(b) for a, b in blocks) <= 3500
    blocks, _ = tool.blocks_to_get([str(k) for k in range(172)], {}, tool.GOOGLE_SIDE)
    assert sum(len(a) * len(b) for a, b in blocks) == 29584
    assert max(len(a) * len(b) for a, b in blocks) <= 625


@pytest.mark.parametrize("fragile", [False, True])
def test_location_without_a_road(tmp_path, service, fragile):
    """The locations are named, also if the service then returns nothing for a whole block."""
    path = tmp_path / tool.WORKBOOK
    spots = large_case(path, 80)
    service.lost, service.fragile = [spots["C007"], spots["C070"]], fragile
    problem = only(Session(path, "1", "y").fetch()[1])
    assert problem["place"] == "Sheet Locations"
    assert problem["problem"] == "openrouteservice finds no road near the locations C007 and C070."
    before = len(service.requests)
    assert before <= (2 if not fragile else 40)
    service.lost = []
    assert Session(path, "1", "y").fetch()[1] == []
    assert len(service.requests) - before == 4


def test_depot_and_one_customer(tmp_path, service):
    """The smallest possible day."""
    path = tmp_path / tool.WORKBOOK
    large_case(path, 2)
    for k in range(3):
        set_input(path, f"tests.sizes.{k}", None)
    assert Session(path, "1", "y").fetch()[1] == []
    (tmp_path / "distances.csv").unlink()
    service.lost = [[52.001, 5.0259]]
    assert "no road near" in only(Session(path, "1", "y").fetch()[1])["problem"]


def test_coordinates_changed(bare, service):
    """The distances of a corrected coordinate are requested again, if the user agrees."""
    assert Session(bare, "1", "y").fetch()[1] == []
    old = tool.read_and_check(bare, nobody)[0]
    change(bare, ("Locations", "B6", 52.0900))
    problem = only(tool.read_and_check(bare, nobody)[2])
    assert "The coordinates of C002 changed" in problem["problem"]
    inputs, notes, problems = tool.read_and_check(bare, Answers("n"))
    assert problems == [] and "earlier coordinates" in texts(notes, "warning")[0]
    assert inputs["km"] == old["km"]
    session = Session(bare, "y", "y")
    inputs, problems = session.fetch()
    assert problems == [] and len(session.ask.questions) == 2
    new = tool.read_and_check(bare, nobody)[0]
    assert new["km"][0][2] != old["km"][0][2] and new["km"][0][1] == old["km"][0][1]


def test_new_location_and_corrected_list(bare, service):
    """A new location is added to the list. A correction by the user is kept and noted."""
    set_input(bare, "tests.sizes.2", None)
    change(bare, ("Orders", "B10", "C001"), ("Locations", "A11", None),
           ("Locations", "B11", None), ("Locations", "C11", None))  # fmt: skip
    assert Session(bare, "1", "y").fetch()[1] == []
    path = bare.parent / "distances.csv"
    lines = path.read_text().splitlines()
    lines[1] = "DEPOT,C001,2.9,7"
    path.write_text("\n".join(lines))
    notes = tool.read_and_check(bare, nobody)[1]
    assert "was changed after it came from openrouteservice" in texts(notes, "warning")[0]
    change(bare, ("Orders", "B10", "C007"))
    assert "C007 has an order but no line" in only(tool.read_and_check(bare, nobody)[2])["problem"]
    change(bare, ("Locations", "A11", "C007"), ("Locations", "B11", 52.1475),
           ("Locations", "C11", 5.1101))  # fmt: skip
    session = Session(bare, "y", "y")
    assert session.fetch()[1] == [] and "C007 is not in distances.csv" in session.ask.questions[0]
    inputs, _, problems = tool.read_and_check(bare, nobody)
    assert problems == [] and inputs["km"][0][1] == 2.9 and inputs["km"][0][7] > 5


def test_file_is_open_while_saving(bare, service, monkeypatch):
    """The distances are not requested again if the file could not be written."""
    real = tool.write_text

    def refuse(path, text):
        if path.name == "distances.csv":
            raise PermissionError(13, "Permission denied")
        real(path, text)

    monkeypatch.setattr(tool, "write_text", refuse)
    assert "open in another program" in only(Session(bare, "1", "y").fetch()[1])["problem"]
    monkeypatch.setattr(tool, "write_text", real)
    assert Session(bare, "1").fetch()[1] == [] and len(service.requests) == 1


def test_google_maps(bare, service):
    """The distances stay in memory. No file is written and no single distance is shown."""
    session = Session(bare, "2", "n", "y")
    inputs, problems = session.fetch()
    assert problems == [] and inputs["source"] == "Google Maps"
    headers, body = service.requests[0]
    assert headers["x-goog-api-key"] == KEY and body["routingPreference"] == "TRAFFIC_UNAWARE"
    assert "originIndex,destinationIndex" in headers["x-goog-fieldmask"]
    assert names_in(bare.parent) == ["depot_inputs.xlsx"]
    road = 1.3 * tool.straight_km(SPOTS["DEPOT"], SPOTS["C001"])
    assert inputs["km"][0][1] == pytest.approx(road, abs=6e-4)
    assert inputs["min"][2][1] == pytest.approx(2 * inputs["km"][2][1], abs=0.01)
    assert tool.check_tables(inputs)[1] == []
    inputs["km"][1][2] = 0.4321
    problem = only(tool.check_tables(inputs)[1])
    assert "shorter by road than in a straight line" in problem["problem"]
    assert "0.4" not in problem["problem"]


def test_google_price(bare, service):
    """Expected prices for 171 delivery points, shown before the key is asked."""
    assert tool.google_price(29584, "n") == pytest.approx(97.92)
    assert tool.google_price(29584, "y") == pytest.approx(245.84)
    assert tool.google_price(9000, "n") == 0
    assert tool.google_price(200000, "n") == pytest.approx(90 * 5 + 100 * 4)
    session = Session(bare, "2", "y", "y")
    session.fetch()
    said = " ".join(session.said)
    for word in ("64 distances", "USD", "list prices of December 2026", "not saved", "charged"):
        assert word in said
    assert service.requests[0][1]["routingPreference"] == "TRAFFIC_AWARE"


@pytest.mark.parametrize("fault, word", [
    ((400, {"error": {"code": 400, "message": "API key not valid.", "status": "INVALID_ARGUMENT"}}),
     "did not accept the key"),
    ((403, [{"error": {"code": 403, "message": "Routes API has not been used in project 1"}}]),
     "not switched on"),
    ((403, {"error": {"code": 403, "message": "This API method requires billing to be enabled"}}),
     "billing account"),
    ((400, {"error": {"code": 400, "message": "wrong"}}), "refused the request (code 400)"),
    ((200, [{"error": {"code": 403, "message": "x"}}]), "did not accept the key"),
    ((200, {"x": 1}), "could not be read"),
])  # fmt: skip
def test_refused_by_google_maps(bare, service, fault, word):
    """A refusal has a clear message."""
    service.script = [fault]
    assert word in only(Session(bare, "2", "n", "y").fetch()[1])["problem"]


def test_google_maps_continues_in_memory(tmp_path, service):
    """Distances that were paid are not requested twice in one session."""
    path = tmp_path / tool.WORKBOOK
    large_case(path, 40)  # 2 x 2 blocks
    service.script = [None, None, (500, {}), (500, {}), (500, {})]
    problem = only(Session(path, "2", "n", "y").fetch()[1])
    assert "2 of 4 requests are finished and kept." in problem["problem"]
    session = Session(path, "2", "n", "y")
    assert session.fetch()[1] == [] and len(service.requests) == 7
    assert "Request 800 distances" in session.ask.questions[2]
    assert names_in(tmp_path) == ["depot_inputs.xlsx"]


def test_google_finds_no_road(bare, service):
    """A location without a road is named."""
    service.lost = [SPOTS["C004"]]
    problem = only(Session(bare, "2", "n", "y").fetch()[1])
    assert problem["problem"] == "Google Maps finds no road near location C004."


def test_unusual_times_give_a_warning():
    inputs = small_case()
    assert not [n for n in tool.check_tables(inputs)[0] if "travel time" in n["text"]]
    inputs["min"][1][2] = 900.0
    text = " ".join(n["text"] for n in tool.check_tables(inputs)[0])
    assert "The travel time is very long for" in text
    inputs = small_case()
    inputs["km"][1][2] = 4 * inputs["km"][2][1] + 5
    inputs["min"][1][2] = 4 * inputs["min"][2][1] + 10
    text = " ".join(n["text"] for n in tool.check_tables(inputs)[0])
    assert "The way back is more than three times" in text
