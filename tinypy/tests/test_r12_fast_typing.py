"""Host tests for the fast-typing measurement (appium/tinypy/fast_typing.py).

The measurement types whole words in one W3C request, every tap on a touch source of its
own. Here the payload is read the way WebDriverAgent reads it (each source timed by its own
durations) and the measurement runs against a model of the editor field and the keyboard.
test_typing.py needs Appium and a Mac, so its two helpers are taken from the source.
"""

import ast
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from appium.tinypy import fast_typing, latency, retries

ROOT = Path(__file__).resolve().parents[2]
TYPING = ROOT / "appium" / "tinypy" / "test_typing.py"
BACKSPACE = "TinyPYKey-Backspace"
# Position of the keyboard view on an iPhone 17 (keyboard-origin.txt of a simulator run).
ORIGIN = (0, 552)
ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")
# Rectangles as XCUITest reports them inside the extension: relative to the keyboard view.
RECTS = {
    letter: {
        "x": 4 + 20 * row + 39 * column,
        "y": 60 + 54 * row,
        "width": 36,
        "height": 42,
    }
    for row, letters in enumerate(ROWS)
    for column, letter in enumerate(letters)
}
RECTS[BACKSPACE] = {"x": 340, "y": 168, "width": 46, "height": 42}


class Key:
    def __init__(self, name: str) -> None:
        self.name = name
        self.rect = RECTS[name]


def from_typing(*wanted: str, **names: object) -> dict:
    """Run the named top-level definitions of test_typing.py with `names` as globals."""
    tree = ast.parse(TYPING.read_text(encoding="utf-8"))
    chosen = [
        node
        for node in tree.body
        if (isinstance(node, ast.FunctionDef) and node.name in wanted)
        or (
            isinstance(node, ast.Assign)
            and any(getattr(target, "id", None) in wanted for target in node.targets)
        )
    ]
    assert len(chosen) == len(wanted), [getattr(node, "name", None) for node in chosen]
    exec(compile(ast.Module(chosen, []), str(TYPING), "exec"), names)  # noqa: S102
    return names


SOURCE = from_typing(
    "APPLE_PINYIN",
    "WORKLOAD",
    "FAST_WORDS",
    "center",
    KEYBOARD_ORIGIN=list(ORIGIN),
    WebElement=object,
)
WORDS = SOURCE["FAST_WORDS"]
center = SOURCE["center"]
# As test_typing builds them: screen points, the keyboard's origin added.
CENTERS = {letter: center(Key(letter)) for letter in "".join(ROWS)}
BACKSPACE_POINT = center(Key(BACKSPACE))
KEY_AT = {point: letter for letter, point in CENTERS.items()} | {
    BACKSPACE_POINT: BACKSPACE
}
PROFILES = fast_typing.FAST_PROFILES


def touches(payload: dict) -> list[tuple[int, int, tuple[int, int], str]]:
    """(down ms, up ms, point, source) per source, as WebDriverAgent places a touch: by the
    durations of that source alone. Fails on anything but one clean tap per source."""
    found = []
    for source in payload["actions"]:
        assert source["type"] == "pointer"
        assert source["parameters"] == {"pointerType": "touch"}
        offset = 0
        point = down = up = None
        for action in source["actions"]:
            kind = action["type"]
            if kind == "pointerMove":
                assert point is None, "one move per source, before the touch"
                assert action["origin"] == "viewport"
                offset += action["duration"]
                point = (action["x"], action["y"])
            elif kind == "pointerDown":
                assert point is not None and down is None
                assert (action["duration"], action["button"]) == (0, 0)
                down = offset
            elif kind == "pointerUp":
                assert down is not None and up is None
                assert (action["duration"], action["button"]) == (0, 0)
                up = offset
            else:
                # The XCUITest driver drops a pause of 0 ms before WebDriverAgent sees it.
                assert kind == "pause" and action["duration"] > 0
                assert up is None, "nothing follows the release"
                offset += action["duration"]
        assert None not in (point, down, up), source
        found.append((down, up, point, source["id"]))
    return found


class Clock:
    def __init__(self) -> None:
        self.seconds = 1000.0

    def __call__(self) -> float:
        return self.seconds

    def sleep(self, seconds: float) -> None:
        self.seconds += seconds

    def wall(self) -> float:
        return 1_796_000_000 + self.seconds


class Phone:
    """The driver, an empty editor field and a keyboard that types every touch it gets."""

    def __init__(
        self,
        clock: Clock,
        *,
        doubles: bool = False,
        old_agent: bool = False,
        gone: bool = False,
        hold_is_tap: bool = False,
        stuck: bool = False,
        request_seconds: float = 0.6,
    ) -> None:
        self.clock = clock
        self.doubles = doubles
        self.old_agent = old_agent
        self.gone = gone
        self.hold_is_tap = hold_is_tap
        self.stuck = stuck
        self.request_seconds = request_seconds
        self.text = ""
        self.requests: list[dict] = []
        self.backspaces = 0

    def execute(self, command: str, payload: dict) -> None:
        assert command == "actions"
        self.requests.append(payload)
        self.clock.sleep(self.request_seconds)
        if self.gone:
            raise ConnectionError("WebDriverAgent does not answer")
        if self.old_agent and any(
            source["actions"][0]["type"] == "pause" for source in payload["actions"]
        ):
            raise ValueError("The 'pause' action item must be preceded by pointerMove")
        taps = sorted(touches(payload))
        self.clock.sleep(max(up for _, up, _, _ in taps) / 1000)
        for down, up, point, _ in taps:
            # A point without the keyboard's origin is on no key.
            key = KEY_AT[point]
            if key != BACKSPACE:
                self.text += key * (2 if self.doubles else 1)
                continue
            self.backspaces += 1
            if self.stuck:
                continue
            # A tap deletes one letter; a hold repeats every 80 ms after 300 ms.
            held = up - down
            count = 1 if held < 300 or self.hold_is_tap else (held - 300) // 80
            self.text = self.text[: max(0, len(self.text) - count)]

    def read(self) -> str:
        self.clock.sleep(0.5)
        # RIME shows syllables apart.
        return self.text if len(self.text) <= 4 else f"{self.text[:4]} {self.text[4:]}"

    def typing_requests(self) -> list[dict]:
        return [
            request
            for request in self.requests
            if any(KEY_AT[point] != BACKSPACE for _, _, point, _ in touches(request))
        ]


@pytest.fixture(autouse=True)
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    lines: list[str] = []
    monkeypatch.setattr(retries, "_state", {"folder": None, "emit": None})
    retries.start(tmp_path, lines.append)
    return lines


def run(phone: Phone, clock: Clock, folder: Path, **options: object) -> dict:
    options.setdefault("read", phone.read)
    return fast_typing.measure(
        phone,
        folder,
        WORDS,
        CENTERS,
        backspace=lambda: BACKSPACE_POINT,
        clock=clock,
        sleep=clock.sleep,
        now=clock.wall,
        **options,
    )


def saved(folder: Path) -> dict:
    return json.loads((folder / fast_typing.RESULT_FILE).read_text(encoding="utf-8"))


# 1. The payload


def test_a_three_letter_word_is_three_sources_with_one_tap_each() -> None:
    points = [CENTERS[letter] for letter in "guo"]

    payload = fast_typing.finger_actions(points, 0.06, 0.15)

    def source(name: str, wait: int, point: tuple[int, int]) -> dict:
        tap = [
            {
                "type": "pointerMove",
                "duration": 0,
                "x": point[0],
                "y": point[1],
                "origin": "viewport",
            },
            {"type": "pointerDown", "duration": 0, "button": 0},
            {"type": "pause", "duration": 60},
            {"type": "pointerUp", "duration": 0, "button": 0},
        ]
        return {
            "type": "pointer",
            "parameters": {"pointerType": "touch"},
            "id": name,
            "actions": [{"type": "pause", "duration": wait}, *tap] if wait else tap,
        }

    assert payload == {
        "actions": [
            source("finger1", 0, points[0]),
            source("finger2", 150, points[1]),
            source("finger3", 300, points[2]),
        ]
    }
    json.dumps(payload)


@pytest.mark.parametrize("delay", ["pause", "move"])
@pytest.mark.parametrize(("name", "hold", "interval"), PROFILES)
def test_every_source_has_one_down_and_one_up(
    name: str, hold: float, interval: float, delay: str
) -> None:
    for word in set(WORDS):
        points = [CENTERS[letter] for letter in word]
        payload = fast_typing.finger_actions(points, hold, interval, delay)

        sources = payload["actions"]
        assert [source["id"] for source in sources] == [
            f"finger{number}" for number in range(1, len(word) + 1)
        ]
        for source in sources:
            kinds = [action["type"] for action in source["actions"]]
            assert kinds.count("pointerDown") == 1, (name, word)
            assert kinds.count("pointerUp") == 1, (name, word)
            assert kinds.count("pointerMove") == 1, (name, word)
            assert kinds[-3:] == ["pointerDown", "pause", "pointerUp"]
        # touches() fails on a pause of 0 ms and on anything after the release.
        taps = touches(payload)
        assert [point for _, _, point, _ in taps] == points
        assert {up - down for down, up, _, _ in taps} == {round(hold * 1000)}


@pytest.mark.parametrize(("name", "hold", "interval"), PROFILES)
def test_source_i_starts_at_i_times_the_interval(
    name: str, hold: float, interval: float
) -> None:
    for word in ("nihao", "shijian", "wenti", "yanjiu", "fazhan"):
        points = [CENTERS[letter] for letter in word]

        taps = touches(fast_typing.finger_actions(points, hold, interval))

        assert [down for down, _, _, _ in taps] == [
            round(index * interval * 1000) for index in range(len(word))
        ], (name, word)


def test_the_first_move_can_carry_the_wait_instead_of_a_pause() -> None:
    points = [CENTERS[letter] for letter in "nihao"]

    paused = fast_typing.finger_actions(points, 0.05, 0.1)
    moved = fast_typing.finger_actions(points, 0.05, 0.1, "move")

    assert touches(moved) == touches(paused)
    for index, source in enumerate(moved["actions"]):
        first = source["actions"][0]
        assert (first["type"], first["duration"]) == ("pointerMove", index * 100)
        assert len(source["actions"]) == 4


def test_a_key_tapped_twice_is_pressed_again_after_it_lifted() -> None:
    points = [CENTERS[letter] for letter in "pingguo"]

    taps = touches(fast_typing.finger_actions(points, 0.12, 0.08))

    downs = [down for down, _, _, _ in taps]
    # p i n g at 80 ms steps; the second g 40 ms after the first lifted; then 80 ms steps.
    assert downs == [0, 80, 160, 240, 400, 480, 560]
    # The slower profiles leave the key in time anyway.
    for _, hold, interval in PROFILES[:2]:
        slow = touches(fast_typing.finger_actions(points, hold, interval))
        assert [down for down, _, _, _ in slow] == [
            round(index * interval * 1000) for index in range(len(points))
        ]


@pytest.mark.parametrize(("name", "hold", "interval"), PROFILES)
def test_at_most_two_touches_are_down_and_never_two_on_one_key(
    name: str, hold: float, interval: float
) -> None:
    most = 0
    for word in set(WORDS):
        points = [CENTERS[letter] for letter in word]
        taps = touches(fast_typing.finger_actions(points, hold, interval))
        for down, _, point, _ in taps:
            together = [other for other in taps if other[0] <= down < other[1]]
            most = max(most, len(together))
            assert [other[2] for other in together].count(point) == 1, (name, word)

    assert most == (2 if name.startswith("rollover") else 1)


def test_points_carry_the_origin_of_the_keyboard_view() -> None:
    # g is the fifth key of the second row, u the seventh of the first (RECTS).
    assert (RECTS["g"]["x"], RECTS["g"]["y"]) == (180, 114)
    assert (RECTS["u"]["x"], RECTS["u"]["y"]) == (238, 60)
    sent: list[tuple[str, dict]] = []
    driver = type("Driver", (), {"execute": lambda self, *call: sent.append(call)})()

    fast_typing.tap_points_fingers(driver, [CENTERS["g"], CENTERS["u"]], 0.06, 0.15)

    ((command, payload),) = sent
    assert command == "actions"
    # Key centre inside the keyboard view, plus the view's position on the screen.
    assert ORIGIN == (0, 552)
    assert [point for _, _, point, _ in touches(payload)] == [
        (180 + 18, 552 + 114 + 21),
        (238 + 18, 552 + 60 + 21),
    ]


# 2. The measurement


def test_clean_typing_is_recorded_word_by_word(tmp_path: Path, log: list[str]) -> None:
    clock = Clock()
    phone = Phone(clock)

    result = run(phone, clock, tmp_path)

    assert result == saved(tmp_path)
    assert "error" not in result
    assert result["restored"] is True
    assert result["delay"] == "pause"
    assert [entry["profile"] for entry in result["profiles"]] == [
        "steady-60-150",
        "very-fast-50-100",
        "rollover-120-80",
    ]
    for entry in result["profiles"]:
        assert [word["expected"] for word in entry["words"]] == list(WORDS)
        assert all(word["typed"] == word["expected"] for word in entry["words"])
        assert all(word["equal"] is True for word in entry["words"])
        assert entry["clean"] == len(WORDS) == 10
        assert "stopped" not in entry
    # One request types a word, one held backspace empties the field.
    assert len(phone.typing_requests()) == 30
    assert len(phone.requests) == 60
    assert phone.text == ""
    assert log == [
        "FAST_TYPING profile=steady-60-150 hold_ms=60 interval_ms=150 clean=10/10 errors=0",
        "FAST_TYPING profile=very-fast-50-100 hold_ms=50 interval_ms=100 clean=10/10 errors=0",
        "FAST_TYPING profile=rollover-120-80 hold_ms=120 interval_ms=80 clean=10/10 errors=0",
    ]
    assert result["seconds"] <= fast_typing.BUDGET_SECONDS


def test_doubled_letters_are_recorded_and_the_field_is_emptied(
    tmp_path: Path, log: list[str]
) -> None:
    clock = Clock()
    phone = Phone(clock, doubles=True)

    result = run(phone, clock, tmp_path, profiles=PROFILES[:1])

    (entry,) = result["profiles"]
    first = entry["words"][0]
    assert (first["expected"], first["typed"], first["equal"]) == (
        "nihao",
        "nniihhaaoo",
        False,
    )
    assert entry["clean"] == 0
    assert result["restored"] is True and phone.text == ""
    assert log[0].startswith(
        "FAST_TYPING profile=steady-60-150 hold_ms=60 interval_ms=150 clean=0/10 "
        "errors=0 mistyped=nihao>nniihhaaoo,zhongguo>"
    )


def test_a_driver_that_throws_is_recorded_not_raised(
    tmp_path: Path, log: list[str]
) -> None:
    clock = Clock()
    phone = Phone(clock, gone=True)

    result = run(phone, clock, tmp_path)

    words = [word for entry in result["profiles"] for word in entry["words"]]
    assert len(words) == 30
    assert all(
        word["error"] == "ConnectionError: WebDriverAgent does not answer"
        and word["typed"] is None
        and word["equal"] is False
        for word in words
    )
    assert [entry["clean"] for entry in result["profiles"]] == [0, 0, 0]
    assert result["pause_error"].startswith("nihao: ConnectionError")
    assert saved(tmp_path) == result
    assert log[0].endswith("clean=0/10 errors=10")


class Failed(BaseException):
    """Stands in for what pytest.fail raises."""


@pytest.mark.parametrize(
    "failure", [Failed("no TinyPY keyboard"), RuntimeError("deep link refused")]
)
def test_an_editor_that_does_not_open_is_recorded_and_nothing_is_typed(
    failure: BaseException, tmp_path: Path, log: list[str]
) -> None:
    clock = Clock()
    phone = Phone(clock)

    def prepare() -> None:
        raise failure

    result = run(phone, clock, tmp_path, prepare=prepare)

    assert result["error"] == f"{type(failure).__name__}: {failure}"
    assert result["profiles"] == []
    assert "restored" not in result
    assert phone.requests == []
    assert saved(tmp_path) == result
    assert log == [f"FAST_TYPING error={result['error']}"]


def test_a_field_that_cannot_be_read_is_recorded(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)

    def read() -> str:
        raise TimeoutError("Missing visible accessibility element")

    result = run(phone, clock, tmp_path, read=read)

    assert result["error"].startswith("TimeoutError: Missing visible")
    assert phone.requests == []


@pytest.mark.parametrize("composing", [False, True])
def test_a_field_with_text_or_an_open_composition_is_left_alone(
    composing: bool, tmp_path: Path
) -> None:
    clock = Clock()
    phone = Phone(clock)
    phone.text = "" if composing else "ni"

    result = run(phone, clock, tmp_path, composing=lambda: composing)

    assert result["error"].startswith("RuntimeError: the field is not empty and idle")
    assert phone.requests == []
    assert phone.text == ("" if composing else "ni")
    assert "restored" not in result


def test_keyboard_interrupt_is_not_swallowed(tmp_path: Path) -> None:
    clock = Clock()

    def prepare() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(Phone(clock), clock, tmp_path, prepare=prepare)


def test_no_word_starts_after_the_time_bound(tmp_path: Path, log: list[str]) -> None:
    clock = Clock()
    phone = Phone(clock, request_seconds=20)
    began = clock()

    result = run(phone, clock, tmp_path)

    typed = [len(entry["words"]) for entry in result["profiles"]]
    # A word costs about 45 s here: every profile gets a share, none gets all ten words.
    assert all(1 <= count < 10 for count in typed), typed
    assert all(entry["stopped"] == "time" for entry in result["profiles"])
    last = max(
        word["sent_at"] for entry in result["profiles"] for word in entry["words"]
    )
    assert last - (1_796_000_000 + began) < fast_typing.BUDGET_SECONDS
    # It ends within one word of the bound, with the field empty.
    assert result["seconds"] < fast_typing.BUDGET_SECONDS + 60
    assert result["restored"] is True and phone.text == ""
    assert all(line.endswith("stopped=time") for line in log)


def test_a_bound_already_passed_types_nothing(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)

    result = run(phone, clock, tmp_path, budget=0)

    assert [entry["words"] for entry in result["profiles"]] == [[], [], []]
    assert phone.requests == []
    assert result["restored"] is True


def test_a_hold_read_as_a_tap_is_finished_with_single_taps(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock, hold_is_tap=True)

    result = run(phone, clock, tmp_path, profiles=PROFILES[:1])

    (entry,) = result["profiles"]
    assert entry["clean"] == 10
    assert phone.backspaces == sum(len(word) for word in WORDS)
    assert result["restored"] is True and phone.text == ""
    holds = {
        up - down
        for request in phone.requests
        for down, up, point, _ in touches(request)
        if KEY_AT[point] == BACKSPACE
    }
    # The held backspace lasts at least a second; the taps after it 0.1 s.
    assert min(holds) == 100 and sorted(holds)[1] >= 1000


def test_a_backspace_that_deletes_nothing_ends_the_measurement(
    tmp_path: Path, log: list[str]
) -> None:
    clock = Clock()
    phone = Phone(clock, stuck=True)

    result = run(phone, clock, tmp_path)

    assert result["error"].startswith("RuntimeError: the field still shows 'niha o'")
    assert result["restored"] is False
    assert result["restore_error"] == result["error"]
    # One word typed; 25 backspaces after it and 25 more at the end, then it stops.
    assert len(phone.typing_requests()) == 1
    assert phone.backspaces == 2 * (1 + fast_typing.CLEAR_TAPS)
    assert log[-1].startswith("FAST_TYPING field not restored: RuntimeError")


def test_an_agent_that_takes_no_leading_pause_gets_the_wait_on_the_move(
    tmp_path: Path,
) -> None:
    clock = Clock()
    phone = Phone(clock, old_agent=True)

    result = run(phone, clock, tmp_path, profiles=PROFILES[:1])

    (entry,) = result["profiles"]
    assert entry["clean"] == 10
    assert result["delay"] == "move"
    assert result["pause_error"].startswith(
        "nihao: ValueError: The 'pause' action item"
    )
    assert {word["delay"] for word in entry["words"]} == {"move"}
    # Only the first word was sent twice.
    assert len(phone.typing_requests()) == 11
    assert len(phone.requests) == 21


def test_a_restarted_keyboard_is_noted(tmp_path: Path) -> None:
    clock = Clock()
    pids = iter([4242, 5151])

    result = run(
        Phone(clock), clock, tmp_path, keyboard_pid=lambda: next(pids), budget=0
    )

    assert (result["keyboard_pid"], result["keyboard_restarted"]) == (4242, True)


# 3. The trace


def log_record(message: str, at: float | None) -> str:
    record: dict = {"eventMessage": message, "processID": 7}
    if at is not None:
        record["timestamp"] = datetime.fromtimestamp(at, UTC).strftime(
            "%Y-%m-%d %H:%M:%S.%f+0000"
        )
    return json.dumps(record)


def touch_record(at: float | None, event_ms: int = 67, outcome: str = "tap") -> str:
    message = (
        f"event=key_touch_finished t_ns={int((at or 0) * 1e9)} event_ms={event_ms} "
        f"processing_ms=5 timer=0 outcome={outcome}"
    )
    return log_record(message, at)


def test_the_log_time_of_a_record_is_read() -> None:
    line = json.dumps(
        {
            "timestamp": "2026-12-03 11:56:38.151744+0000",
            "eventMessage": "event=view_did_load t_ns=1725459289833",
            "processID": 29046,
        }
    )
    bare = json.dumps({"eventMessage": "event=view_did_load t_ns=5", "processID": 1})
    odd = json.dumps(
        {"timestamp": "yesterday", "eventMessage": "event=view_did_load t_ns=6"}
    )

    first, second, late = latency.parse_ndjson(f"{line}\n{bare}\n{odd}")

    assert late.logged_at == pytest.approx(
        datetime(2026, 12, 3, 11, 56, 38, 151744, UTC).timestamp()
    )
    assert first.logged_at is None and second.logged_at is None
    assert first == latency.Event("view_did_load", 5, 1)


def test_touches_are_counted_inside_a_time_window() -> None:
    events = latency.parse_ndjson(
        "\n".join(
            (
                touch_record(99.9),
                touch_record(100.0, 0),
                touch_record(100.2, 167),
                touch_record(101.0, 717, "hold"),
                touch_record(101.1),
                touch_record(None),
                log_record("event=key_touch_received t_ns=100500000000", 100.5),
            )
        )
    )

    assert latency.touches_between(events, 100.0, 101.0) == {
        "count": 3,
        "event_ms": [0, 167, 717],
        "outcomes": {"tap": 2, "hold": 1},
    }
    assert latency.touches_between(events, 200, 300) == {
        "count": 0,
        "event_ms": [],
        "outcomes": {},
    }


def test_the_trace_is_matched_to_every_word(tmp_path: Path, log: list[str]) -> None:
    clock = Clock()
    phone = Phone(clock)
    result = run(phone, clock, tmp_path, profiles=PROFILES[:2])
    log.clear()
    lines = []
    for position, entry in enumerate(result["profiles"]):
        for word in entry["words"]:
            # Clean under the first profile; two touches per tap under the second.
            for tap in range(word["fingers"]):
                at = word["sent_at"] + 0.7 + 0.1 * tap
                lines.append(touch_record(at, 67))
                if position:
                    lines.append(touch_record(at + 0.004, 0))
            # The held backspace that follows is not this word's.
            lines.append(touch_record(word["returned_at"] + 1.5, 2017, "hold"))
    (tmp_path / "latency.ndjson").write_text("\n".join(lines), encoding="utf-8")

    updated = fast_typing.record_touches(tmp_path)

    assert updated == saved(tmp_path)
    clean, doubled = updated["profiles"]
    assert clean["one_touch_per_tap"] == 10
    assert clean["touch_event_ms"] == {"min": 67, "median": 67, "max": 67}
    assert clean["words"][0]["touches"] == {
        "count": 5,
        "event_ms": [67] * 5,
        "outcomes": {"tap": 5},
    }
    assert doubled["one_touch_per_tap"] == 0
    assert doubled["words"][0]["touches"]["count"] == 10
    letters = sum(len(word) for word in WORDS)
    start = "FAST_TYPING_TOUCHES profile="
    assert log == [
        (
            f"{start}steady-60-150 one_touch_per_tap=10/10 touches={letters} "
            f"taps={letters} event_ms min=67 median=67 max=67"
        ),
        (
            f"{start}very-fast-50-100 one_touch_per_tap=0/10 touches={2 * letters} "
            f"taps={letters} event_ms min=0 median=0 max=67"
        ),
    ]


def test_a_missing_trace_or_result_is_noted_not_raised(
    tmp_path: Path, log: list[str]
) -> None:
    assert fast_typing.record_touches(tmp_path) is None
    assert len(log) == 1
    assert log[0].startswith("FAST_TYPING_TOUCHES not recorded: FileNotFoundError")

    clock = Clock()
    run(Phone(clock), clock, tmp_path, budget=0)
    before = saved(tmp_path)

    assert fast_typing.record_touches(tmp_path) is None
    assert saved(tmp_path) == before
    assert log[-1].startswith("FAST_TYPING_TOUCHES not recorded: FileNotFoundError")


# 4. The scenario


def test_the_scenario_step_runs_the_measurement_in_an_editor_of_its_own(
    tmp_path: Path,
) -> None:
    clock = Clock()
    phone = Phone(clock)
    opened: list[object] = []
    simulator = type("Simulator", (), {"keyboard_pid": lambda self: 4242})()
    measured: list[dict] = []

    def measure(*arguments: object, **options: object) -> None:
        measured.append(
            fast_typing.measure(
                *arguments, **options, clock=clock, sleep=clock.sleep, now=clock.wall
            )
        )

    names = from_typing(
        "measure_fast_typing",
        WebDriver=object,
        Simulator=object,
        Path=Path,
        FAST_WORDS=WORDS,
        BACKSPACE=BACKSPACE,
        fast_typing=type("Module", (), {"measure": staticmethod(measure)}),
        center=center,
        element=lambda driver, name: Key(name),
        editor_value=lambda driver: driver.read(),
        is_composing=lambda driver: False,
        open_editor=lambda driver, target: opened.append(target),
    )

    assert names["measure_fast_typing"](phone, simulator, tmp_path, CENTERS) is None

    assert opened == [simulator]
    (result,) = measured
    assert [entry["clean"] for entry in result["profiles"]] == [10, 10, 10]
    assert result["restored"] is True
    assert result["keyboard_restarted"] is False
    assert saved(tmp_path) == result


def test_the_scenario_measures_after_the_editor_checks_and_before_the_trace() -> None:
    source = TYPING.read_text(encoding="utf-8")
    scenario = source[source.index("\ndef test_typing(") :]
    call = "    measure_fast_typing(driver, simulator, artifacts, key_centers)\n"

    assert scenario.count(call) == 1
    assert source.count("measure_fast_typing(") == 2
    at = scenario.index(call)
    for earlier in (
        'measure("cold")',
        "    calibrate_typing()\n",
        'measure("start")',
        "memory.update(committed_han=han_count",
        'measure("end")',
        'expect_one_process(memory, ("cold", "start", "end"))',
    ):
        assert scenario.index(earlier) < at, earlier
    # The next step ends the keyboard process, so the last sample is not from this one.
    following = scenario[at + len(call) :].lstrip()
    assert following.startswith("cold_presentation_samples(driver, simulator)")
    trace = scenario.index("    collect_latency(simulator, artifacts)\n")
    matched = scenario.index("    fast_typing.record_touches(artifacts)\n")
    assert at < scenario.index('measure("ordinary_end")') < trace < matched
    assert matched < scenario.index("expect_within_budget(")


def test_the_old_tap_profiles_are_as_they_were() -> None:
    source = TYPING.read_text(encoding="utf-8")

    assert '("chained-60-90", 0.06, 0.09, False),' in source
    assert '("chained-120-300", 0.12, 0.30, False),' in source
    assert '("chained-200-500", 0.20, 0.50, False),' in source
    assert '("single-80-200", 0.08, 0.20, True),' in source
    assert "tap_points_fingers = fast_typing.tap_points_fingers" in source
