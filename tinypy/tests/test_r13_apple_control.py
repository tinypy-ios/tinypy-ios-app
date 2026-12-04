"""Host tests for the Apple-keyboard control of the fast-typing record
(appium/tinypy/apple_control.py) and for the workflow input that runs one typing job.

The control sends the requests of fast_typing.measure to Apple's English keyboard in the
same editor field. Here it runs against a model of the phone: the field, TinyPY's
keyboard, Apple's English keyboard and Emoji, the globe key and the list it opens, and
an injection that can lose or swap taps of a request before any keyboard sees them.
"""

import json
import re
from collections.abc import Callable, Generator, Sequence
from contextlib import suppress
from pathlib import Path
from xml.sax.saxutils import quoteattr

import pytest
from test_r12_fast_typing import (
    BACKSPACE,
    BACKSPACE_POINT,
    CENTERS,
    WORDS,
    Clock,
    from_typing,
    touches,
)

from appium.tinypy import apple_control, fast_typing, retries

ROOT = Path(__file__).resolve().parents[2]
TYPING = ROOT / "appium" / "tinypy" / "test_typing.py"
WORKFLOW = ROOT / ".github" / "workflows" / "e2e.yml"
PROFILES = fast_typing.FAST_PROFILES
NAMES = {"tinypy": "TinyPY", "english": "English (US)", "emoji": "Emoji"}
Rect = tuple[int, int, int, int]


def centre(rect: Rect) -> tuple[int, int]:
    return round(rect[0] + rect[2] / 2), round(rect[1] + rect[3] / 2)


# Apple's keys in screen coordinates. None of them is where TinyPY's key is.
APPLE_RECTS: dict[str, Rect] = {
    letter: (7 + 19 * row + 39 * column, 590 + 55 * row, 34, 44)
    for row, letters in enumerate(("qwertyuiop", "asdfghjkl", "zxcvbnm"))
    for column, letter in enumerate(letters)
}
APPLE_RECTS |= {
    "delete": (350, 700, 46, 44),
    "more": (4, 756, 44, 44),
    "space": (100, 756, 200, 44),
    "Return": (300, 756, 98, 44),
}
APPLE_AT = {centre(rect): name for name, rect in APPLE_RECTS.items()}
# The labels of Apple's English keyboard, and of the keyboard iOS draws in TinyPY's
# place while TinyPY's process is not up (page sources of a typing job, 2026-12-03).
ENGLISH = {"delete": "delete", "more": "numbers", "Return": "return"}
CHINESE = {"delete": "删除", "more": "数字", "Return": "换行"}
TINY_AT = {point: letter for letter, point in CENTERS.items()} | {
    BACKSPACE_POINT: BACKSPACE
}
# The globe key sits elsewhere under every keyboard.
GLOBES: dict[str, Rect] = {
    "tinypy": (8, 820, 44, 44),
    "english": (10, 826, 44, 44),
    "emoji": (14, 830, 44, 44),
}
LIST: dict[str, Rect] = {
    "English (US)": (20, 640, 240, 44),
    "Emoji": (20, 684, 240, 44),
    "TinyPY": (20, 728, 240, 44),
}
CONTINUE: Rect = (150, 700, 100, 40)


def injection(keys: list[str]) -> list[str]:
    """What the simulator delivers of one request's taps, as the first runs showed it:
    the second tap on a key is lost, and two words arrive with their first taps swapped."""
    kept = [
        key for index, key in enumerate(keys) if not index or key != keys[index - 1]
    ]
    if "".join(keys) in ("shijian", "wenti"):
        kept[:2] = kept[1::-1]
    return kept


WRONG = {
    "zhongguo": "zhonguo",
    "shijian": "hsijian",
    "diannao": "dianao",
    "wenti": "ewnti",
    "pingguo": "pinguo",
}


class Phone:
    """The driver, the editor field, three keyboards and the globe key between them."""

    def __init__(
        self,
        clock: Clock,
        *,
        inject: Callable[[list[str]], list[str]] | None = None,
        on: Sequence[str] = ("tinypy", "english"),
        previous: str = "english",
        taps_for_holds: int = 0,
        rows: Sequence[str] = tuple(LIST),
        keys: bool = True,
        labels: dict[str, str] = ENGLISH,
        globe: bool = True,
        introduction: bool = False,
        stuck: bool = False,
        request_seconds: float = 0.2,
    ) -> None:
        self.clock = clock
        self.inject = inject
        self.on = on
        self.keyboard = "tinypy"
        self.previous = previous
        self.taps_for_holds = taps_for_holds
        self.rows = rows
        self.keys = keys
        self.labels = labels
        self.globe = globe
        self.introduction = introduction
        self.stuck = stuck
        self.request_seconds = request_seconds
        self.gone = False
        self.listing = False
        self.text = ""
        self.pid = 4242
        self.requests: list[dict] = []
        self.words: list[tuple[str, tuple]] = []
        self.holds: list[tuple[str, float]] = []
        self.singles = 0
        self.missed = 0
        self.restores = 0

    # What is under a screen point, and what a touch on it does.

    def key_at(self, point: tuple[int, int]) -> str | None:
        if self.listing:
            return next(
                (label for label in self.rows if centre(LIST[label]) == point), None
            )
        if self.globe and point == centre(GLOBES[self.keyboard]):
            return "globe"
        if self.keyboard == "tinypy":
            return TINY_AT.get(point)
        if self.keyboard == "english" and self.introduction:
            return "Continue" if point == centre(CONTINUE) else None
        if self.keyboard == "english" and self.keys:
            return APPLE_AT.get(point)
        return None

    def toggle(self) -> None:
        self.keyboard, self.previous = self.previous, self.keyboard

    def press(self, key: str | None, held_ms: int) -> None:
        if self.listing:
            self.listing = False
            chosen = next((name for name in NAMES if NAMES[name] == key), None)
            if chosen not in (None, self.keyboard):
                self.previous, self.keyboard = self.keyboard, chosen
        elif key is None or key in ("space", "more", "Return"):
            self.missed += 1
        elif key == "globe":
            self.toggle()
        elif key == "Continue":
            self.introduction = False
        elif key in (BACKSPACE, "delete"):
            # A tap deletes one letter; a hold repeats every 80 ms after 300 ms.
            count = 1 if held_ms < 300 else (held_ms - 300) // 80
            self.text = self.text[: max(0, len(self.text) - count)]
        else:
            # Apple's keyboard begins an empty field with a capital.
            capital = self.keyboard == "english" and not self.text
            self.text += key.upper() if capital else key

    # The driver.

    def execute(self, command: str, payload: dict) -> None:
        assert command == "actions"
        self.requests.append(payload)
        self.clock.sleep(self.request_seconds)
        if self.gone:
            raise ConnectionError("WebDriverAgent does not answer")
        taps = sorted(touches(payload))
        self.clock.sleep(max(up for _, up, _, _ in taps) / 1000)
        keys = [self.key_at(point) for _, _, point, _ in taps]
        if len(taps) > 1:
            timing = tuple((down, up, key) for (down, up, _, _), key in zip(taps, keys))
            self.words.append((self.keyboard, timing))
            if self.inject is not None and self.keyboard in self.on:
                keys = self.inject(keys)
        for key in keys:
            self.press(key, taps[0][1] - taps[0][0])

    @property
    def page_source(self) -> str:
        return self.look()

    # What apple_control.measure is given.

    def hold_globe(
        self,
        locate: Callable[[], tuple[int, int]],
        appeared: Callable[[], object],
        holds: Sequence[float] = (1.2, 1.6, 2.0),
    ) -> object:
        """As test_typing.long_press: a longer hold after every miss, then an error."""
        for seconds in holds:
            self.hold(locate(), seconds)
            limit = self.clock() + (15 if seconds == holds[-1] else 6)
            while True:
                found = appeared()
                if found:
                    return found
                if self.clock() >= limit:
                    break
                self.clock.sleep(0.25)
        raise TimeoutError("Holding the globe key did not open the keyboard list")

    def hold(self, point: tuple[int, int], seconds: float) -> None:
        self.holds.append((self.keyboard, seconds))
        self.clock.sleep(self.request_seconds + seconds)
        if self.key_at(point) != "globe":
            self.missed += 1
        elif self.taps_for_holds:
            # The simulator read the hold as a tap.
            self.taps_for_holds -= 1
            self.toggle()
        else:
            self.listing = True

    def single(self, points: Sequence[tuple[int, int]]) -> None:
        for point in points:
            self.clock.sleep(self.request_seconds + 0.28)
            if self.gone:
                raise ConnectionError("WebDriverAgent does not answer")
            self.singles += 1
            self.press(self.key_at(point), 80)

    def read(self) -> str:
        self.clock.sleep(0.1)
        return self.text

    def restore(self) -> bool:
        self.restores += 1
        if self.stuck:
            return False
        self.listing = False
        if self.keyboard != "tinypy":
            self.previous, self.keyboard = self.keyboard, "tinypy"
        return True

    def look(self) -> str:
        self.clock.sleep(self.request_seconds)

        def node(kind: str, rect: Rect, close: str = "/", **fields: str) -> str:
            fields = {"label": fields.get("name", ""), **fields, "visible": "true"}
            fields |= dict(zip(("x", "y", "width", "height"), map(str, rect)))
            written = " ".join(
                f"{name}={quoteattr(value)}" for name, value in fields.items()
            )
            return f"<XCUIElementType{kind} {written}{close}>"

        parts = [
            '<?xml version="1.0" encoding="UTF-8"?>',
            "<AppiumAUT>",
            node("Application", (0, 0, 402, 874), "", name="Fcitx5"),
            node(
                "TextView",
                (0, 100, 402, 300),
                name="ClipboardEditText",
                value=self.text,
            ),
        ]
        if self.keyboard == "tinypy":
            parts += [
                node("Other", (4 + 3 * index, 60, 36, 42), name=f"TinyPYKey-{letter}")
                for index, letter in enumerate("qwertyuiopasdfghjklzxcvbnm")
            ]
            # Under TinyPY the tree keeps a keyboard of Apple's that is not visible.
            parts.append(
                node("Keyboard", (0, 542, 402, 230), "", name="keyboard").replace(
                    'visible="true"', 'visible="false"'
                )
            )
            parts += [
                node("Key", rect, name=name, label=CHINESE.get(name, name)).replace(
                    'visible="true"', 'visible="false"'
                )
                for name, rect in APPLE_RECTS.items()
            ]
            parts.append("</XCUIElementTypeKeyboard>")
        else:
            parts.append(node("Keyboard", (0, 580, 402, 230), "", name="keyboard"))
            if self.keyboard == "emoji":
                parts.append(node("Key", (10, 600, 40, 40), name="grinning face"))
            elif self.introduction:
                parts.append(node("Button", CONTINUE, name="Continue"))
            elif self.keys:
                for name, rect in APPLE_RECTS.items():
                    # Shift is on in an empty field, and the keys are named in capitals.
                    shifted = len(name) == 1 and not self.text
                    parts.append(
                        node(
                            "Key",
                            rect,
                            name=name.upper() if shifted else name,
                            label=self.labels.get(name, name),
                        )
                    )
            parts.append("</XCUIElementTypeKeyboard>")
        if self.globe:
            parts.append(
                node(
                    "Button",
                    GLOBES[self.keyboard],
                    name="Next keyboard",
                    value=NAMES[self.previous],
                )
            )
        if self.listing:
            parts.append(
                node("Table", (10, 630, 260, 150), "", name="InputSwitcherTable")
            )
            parts += [node("Cell", LIST[label], label=label) for label in self.rows]
            parts.append("</XCUIElementTypeTable>")
        return "\n".join((*parts, "</XCUIElementTypeApplication>", "</AppiumAUT>"))


@pytest.fixture(autouse=True)
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    lines: list[str] = []
    monkeypatch.setattr(retries, "_state", {"folder": None, "emit": None})
    retries.start(tmp_path, lines.append)
    return lines


def tinypy_record(phone: Phone, clock: Clock, folder: Path) -> dict:
    """fast-typing.json as measure_fast_typing leaves it, typed on the model's TinyPY."""
    assert phone.keyboard == "tinypy"
    return fast_typing.measure(
        phone,
        folder,
        WORDS,
        CENTERS,
        backspace=lambda: BACKSPACE_POINT,
        read=phone.read,
        clock=clock,
        sleep=clock.sleep,
        now=clock.wall,
        emit=lambda line: None,
    )


def control(phone: Phone, clock: Clock, folder: Path, **options: object) -> dict:
    for name in ("look", "single", "read", "restore"):
        options.setdefault(name, getattr(phone, name))
    options.setdefault("press", phone.hold_globe)
    # Long enough for every word; the tests of the time bound set their own.
    options.setdefault("budget", 1200)
    return apple_control.measure(
        phone,
        folder,
        WORDS,
        keyboard_pid=lambda: phone.pid,
        clock=clock,
        sleep=clock.sleep,
        now=clock.wall,
        **options,
    )


def saved(folder: Path, name: str = fast_typing.RESULT_FILE) -> dict:
    return json.loads((folder / name).read_text(encoding="utf-8"))


# 1. The record


def test_the_control_types_the_same_requests_on_apple_s_keyboard(
    tmp_path: Path, log: list[str]
) -> None:
    clock = Clock()
    phone = Phone(clock, inject=injection)
    tinypy = tinypy_record(phone, clock, tmp_path)
    assert [entry["clean"] for entry in tinypy["profiles"]] == [4, 4, 4]
    log.clear()

    record = control(phone, clock, tmp_path)

    whole = saved(tmp_path)
    assert whole.pop("apple_control") == record
    # TinyPY's record is kept as it was.
    assert whole == tinypy
    assert "error" not in record and "skipped" not in record
    assert record["keyboard"] == "English (US)"
    assert record["switch"] == {
        "by": "keyboard list",
        # What the globe key named before the one hold it took.
        "globe_values": ["English (US)"],
        "rows": ["English (US)", "Emoji", "TinyPY"],
    }
    assert phone.holds == [("tinypy", 1.2)]
    # Apple's key centres, from Apple's key elements: never TinyPY's.
    letters = set("".join(WORDS))
    assert set(record["keys"]) == letters | {"delete"}
    assert all(
        tuple(record["keys"][letter]) == centre(APPLE_RECTS[letter])
        and tuple(record["keys"][letter]) != CENTERS[letter]
        for letter in letters
    )
    # The keyboard is Apple's English one by its labels, too.
    assert record["key_labels"] == ENGLISH
    assert record["delay"] == "pause"
    assert [entry["profile"] for entry in record["profiles"]] == [
        "steady-60-150",
        "very-fast-50-100",
        "rollover-120-80",
    ]
    for entry, theirs in zip(record["profiles"], tinypy["profiles"], strict=True):
        assert (entry["hold_ms"], entry["interval_ms"]) == (
            theirs["hold_ms"],
            theirs["interval_ms"],
        )
        assert [word["expected"] for word in entry["words"]] == list(WORDS)
        for word, other in zip(entry["words"], theirs["words"], strict=True):
            wanted = WRONG.get(word["expected"], word["expected"])
            assert set(word) == {
                "expected",
                "typed",
                "equal",
                "fingers",
                "sent_at",
                "returned_at",
                "delay",
                "shown",
                "capitalised",
                "tinypy_typed",
                "same_as_tinypy",
            }
            assert word["typed"] == wanted == other["typed"] == word["tinypy_typed"]
            assert word["equal"] is (wanted == word["expected"])
            assert word["fingers"] == len(word["expected"])
            assert word["sent_at"] < word["returned_at"]
            assert word["same_as_tinypy"] is True
            # The field showed a capital first; the comparison is in lower case.
            assert word["shown"] == wanted.capitalize()
            assert word["capitalised"] is True
        assert entry["clean"] == 4
        assert "stopped" not in entry
        assert entry["comparison"] == {
            "compared": 10,
            "same_as_tinypy": 10,
            "apple_wrong": 6,
            "tinypy_wrong": 6,
            "same_wrong": 6,
        }
    assert record["comparison"] == {
        "compared": 30,
        "same_as_tinypy": 30,
        "apple_wrong": 18,
        "tinypy_wrong": 18,
        "same_wrong": 18,
    }
    # One request per tap types every word: the field and the key centres are right.
    single = record["single"]
    assert (single["profile"], single["hold_ms"], single["interval_ms"]) == (
        "single-80-200",
        80,
        200,
    )
    assert [word["typed"] for word in single["words"]] == list(WORDS)
    assert single["clean"] == 10 and "stopped" not in single
    assert single["words"][0] == {
        "expected": "nihao",
        "typed": "nihao",
        "equal": True,
        "taps": 5,
        "shown": "Nihao",
        "capitalised": True,
    }
    assert record["auto_capitalised"] is True
    assert record["field_emptied"] is True and phone.text == ""
    assert record["restored"] is True and phone.keyboard == "tinypy"
    assert (record["keyboard_pid"], record["keyboard_restarted"]) == (4242, False)
    assert record["summary"] == (
        "Apple's keyboard typed the same wrong letters as TinyPY in 18 of the 18 words "
        "TinyPY got wrong (30 compared, 18 wrong on Apple's keyboard, 30 the same on "
        "both); one request per tap typed 10 of 10 words cleanly"
    )
    assert record["seconds"] <= 1200
    mistyped = (
        "clean=4/10 errors=0 "
        "mistyped=zhongguo>zhonguo,shijian>hsijian,diannao>dianao,wenti>ewnti"
    )
    assert log == [
        f"APPLE_CONTROL profile=steady-60-150 hold_ms=60 interval_ms=150 {mistyped}",
        f"APPLE_CONTROL profile=very-fast-50-100 hold_ms=50 interval_ms=100 {mistyped}",
        f"APPLE_CONTROL profile=rollover-120-80 hold_ms=120 interval_ms=80 {mistyped}",
        f"APPLE_CONTROL keyboard=English (US) {record['summary']}",
    ]


def test_both_keyboards_get_the_same_gestures(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)
    tinypy_record(phone, clock, tmp_path)

    control(phone, clock, tmp_path)

    # Per word: when every finger goes down and up, and the letter under it.
    ours = [timing for keyboard, timing in phone.words if keyboard == "tinypy"]
    apples = [timing for keyboard, timing in phone.words if keyboard == "english"]
    assert len(ours) == 30
    assert apples == ours
    # No tap of the control went to TinyPY's keys or beside Apple's.
    assert phone.missed == 0
    assert phone.singles == 1 + sum(len(word) for word in WORDS)


def test_apple_typing_cleanly_where_tinypy_did_not_is_told_apart(
    tmp_path: Path,
) -> None:
    clock = Clock()
    # The taps are lost on the way to TinyPY only: then TinyPY loses them, not the simulator.
    phone = Phone(clock, inject=injection, on=("tinypy",))
    tinypy_record(phone, clock, tmp_path)

    record = control(phone, clock, tmp_path, profiles=PROFILES[:1])

    (entry,) = record["profiles"]
    assert entry["clean"] == 10
    assert [word["same_as_tinypy"] for word in entry["words"]] == [
        word["expected"] not in WRONG for word in entry["words"]
    ]
    assert entry["words"][1]["tinypy_typed"] == "zhonguo"
    assert record["comparison"] == {
        "compared": 10,
        "same_as_tinypy": 4,
        "apple_wrong": 0,
        "tinypy_wrong": 6,
        "same_wrong": 0,
    }
    assert record["summary"].startswith(
        "Apple's keyboard typed the same wrong letters as TinyPY in 0 of the 6 words "
        "TinyPY got wrong (10 compared, 0 wrong on Apple's keyboard, 4 the same on both)"
    )


# 2. The comparison


def word(expected: str, typed: str | None) -> dict:
    return {"expected": expected, "typed": typed, "equal": typed == expected}


def test_words_are_compared_by_profile_name_and_place() -> None:
    apple = [
        {
            "profile": "very-fast-50-100",
            "words": [
                word("nihao", "nihao"),
                word("zhongguo", "zhonguo"),
                word("shijian", "hsijian"),
                word("diannao", "diannao"),
                word("wenti", None),
                word("yanjiu", "yanjiu"),
                word("fazhan", "fazhan"),
            ],
        },
        {"profile": "rollover-120-80", "words": [word("nihao", "nniihhaaoo")]},
        {"profile": "steady-60-150", "words": [word("nihao", "nihao")]},
    ]
    tinypy = {
        "profiles": [
            {"profile": "steady-60-150", "words": [word("nihao", "nihao")]},
            {
                "profile": "very-fast-50-100",
                "words": [
                    word("nihao", "nihao"),
                    word("zhongguo", "zhonguo"),
                    word("shijian", "sihjian"),
                    word("diannao", "dianao"),
                    word("wenti", "ewnti"),
                    word("yanjiu", None),
                    # Another word in this place: nothing to compare with.
                    word("pingguo", "pinguo"),
                ],
            },
            # TinyPY's rollover profile was stopped before its first word.
            {"profile": "rollover-120-80", "words": []},
        ]
    }

    totals = apple_control.compare(apple, tinypy)

    fast = apple[0]
    assert [item["same_as_tinypy"] for item in fast["words"]] == [
        True,
        True,
        False,
        False,
        None,
        None,
        None,
    ]
    assert [item["tinypy_typed"] for item in fast["words"]] == [
        "nihao",
        "zhonguo",
        "sihjian",
        "dianao",
        "ewnti",
        None,
        None,
    ]
    assert fast["comparison"] == {
        "compared": 4,
        # nihao right on both, zhongguo wrong the same way.
        "same_as_tinypy": 2,
        "apple_wrong": 2,
        "tinypy_wrong": 3,
        "same_wrong": 1,
    }
    assert apple[1]["words"][0]["same_as_tinypy"] is None
    assert apple[1]["comparison"]["compared"] == 0
    assert totals == {
        "compared": 5,
        "same_as_tinypy": 3,
        "apple_wrong": 2,
        "tinypy_wrong": 3,
        "same_wrong": 1,
    }
    json.dumps(apple)


@pytest.mark.parametrize(
    "tinypy", [None, {}, [], {"profiles": "no"}, {"profiles": [3]}]
)
def test_a_tinypy_record_that_is_not_there_compares_nothing(tinypy: object) -> None:
    apple = [{"profile": "steady-60-150", "words": [word("nihao", "nihao")]}]

    totals = apple_control.compare(apple, tinypy)

    assert totals == dict.fromkeys(apple_control.COUNTS, 0)
    assert apple[0]["words"][0]["same_as_tinypy"] is None


def test_the_field_s_text_is_compared_in_lower_case() -> None:
    plain = {"expected": "nihao"}
    apple_control.note_text(plain, "nihao")
    assert plain == {"expected": "nihao", "typed": "nihao", "equal": True}

    capital = {"expected": "zhongguo"}
    apple_control.note_text(capital, "Zhonguo")
    assert capital == {
        "expected": "zhongguo",
        "typed": "zhonguo",
        "equal": False,
        "shown": "Zhonguo",
        "capitalised": True,
    }

    # Anything the keyboard did to the letters stays visible in `shown`.
    spaced = {"expected": "wenti"}
    apple_control.note_text(spaced, "went i")
    assert (spaced["typed"], spaced["equal"], spaced["shown"]) == (
        "wenti",
        True,
        "went i",
    )
    assert "capitalised" not in spaced


# 3. The switch to Apple's keyboard


def test_apple_s_keys_are_read_from_the_tree_whatever_their_case() -> None:
    clock = Clock()
    phone = Phone(clock)
    phone.keyboard = "english"

    capitals = phone.look()
    shifted = apple_control.apple_keys(apple_control.parse(capitals), "nihao")
    phone.text = "N"
    small = phone.look()
    plain = apple_control.apple_keys(apple_control.parse(small), "nihao")

    assert 'name="N"' in capitals and 'name="n"' not in capitals
    assert 'name="n"' in small and 'name="N"' not in small
    assert (
        shifted
        == plain
        == {name: centre(APPLE_RECTS[name]) for name in (*"nihao", "delete")}
    )


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda phone: None, "TinyPY's keys are still in the accessibility tree"),
        (
            lambda phone: setattr(phone, "keyboard", "emoji"),
            (
                "Apple's keyboard lists no single visible key for: a, h, i, n, o, "
                "delete; it lists: grinning face, keyboard"
            ),
        ),
        (
            lambda phone: (
                setattr(phone, "keyboard", "english"),
                setattr(phone, "listing", True),
            ),
            "the keyboard list is still open",
        ),
    ],
)
def test_the_switch_is_not_verified_without_apple_s_keys(
    change: Callable[[Phone], object], reason: str
) -> None:
    phone = Phone(Clock())
    change(phone)

    with pytest.raises(apple_control.Skipped) as raised:
        apple_control.apple_keys(apple_control.parse(phone.look()), "nihao")

    assert str(raised.value) == reason


def test_the_english_row_is_chosen_from_the_list() -> None:
    rows = [("Emoji", (1, 1)), ("English (UK)", (2, 2)), ("English (US)", (3, 3))]

    assert apple_control.english_row(rows) == ("English (US)", (3, 3))
    assert apple_control.english_row(rows[:2]) == ("English (UK)", (2, 2))
    assert apple_control.english_row([("TinyPY English", (4, 4)), rows[0]]) is None


def test_a_hold_read_as_a_tap_that_reaches_english_is_taken(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock, taps_for_holds=1)
    tinypy_record(phone, clock, tmp_path)

    record = control(phone, clock, tmp_path, profiles=PROFILES[:1])

    assert record["keyboard"] == "English (US)"
    assert record["switch"] == {
        "by": "globe tap",
        "globe_values": ["English (US)"],
        "rows": [],
    }
    assert phone.holds == [("tinypy", 1.2)]
    assert record["profiles"][0]["clean"] == 10
    assert record["restored"] is True and phone.keyboard == "tinypy"


def test_a_hold_read_as_a_tap_elsewhere_is_followed_by_a_longer_hold(
    tmp_path: Path,
) -> None:
    clock = Clock()
    phone = Phone(clock, taps_for_holds=1, previous="emoji")
    tinypy_record(phone, clock, tmp_path)

    record = control(phone, clock, tmp_path, profiles=PROFILES[:1])

    # The second hold is on the globe of the keyboard the tap brought.
    assert phone.holds == [("tinypy", 1.2), ("emoji", 1.6)]
    assert phone.missed == 0
    assert record["keyboard"] == "English (US)"
    assert record["switch"] == {
        "by": "keyboard list",
        "globe_values": ["Emoji", "TinyPY"],
        "rows": ["English (US)", "Emoji", "TinyPY"],
    }
    assert record["profiles"][0]["clean"] == 10
    assert record["restored"] is True and phone.keyboard == "tinypy"


def test_the_introduction_of_apple_s_keyboard_is_dismissed_once(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock, introduction=True)

    record = control(phone, clock, tmp_path, profiles=PROFILES[:1])

    assert record["switch"]["introduction_dismissed"] is True
    assert record["profiles"][0]["clean"] == 10


@pytest.mark.parametrize(
    ("options", "reason", "holds"),
    [
        (
            {"rows": ("Emoji", "TinyPY")},
            "the keyboard list has no English row: Emoji, TinyPY",
            1,
        ),
        (
            {"globe": False},
            "no visible 'Next keyboard' key in the accessibility tree",
            0,
        ),
        (
            {"keys": False},
            "Apple's keyboard lists no single visible key for: a, d, ",
            1,
        ),
        (
            # The keyboard iOS draws while TinyPY's process is not up has Apple's
            # letter keys too, with these labels.
            {"labels": CHINESE},
            (
                "the keyboard in front is a Chinese one of Apple's, not its English "
                "one: it has keys labelled 删除, 数字, 换行"
            ),
            1,
        ),
        (
            # Three holds read as taps: TinyPY, Emoji, TinyPY, Emoji.
            {"taps_for_holds": 3, "previous": "emoji"},
            "Apple's keyboard lists no single visible key for: a, d, ",
            3,
        ),
        (
            # Nothing happens when the globe is held.
            {"taps_for_holds": 3, "previous": "tinypy"},
            "TinyPY's keys are still in the accessibility tree",
            3,
        ),
    ],
)
def test_a_switch_that_cannot_be_verified_is_skipped_and_tinypy_restored(
    options: dict, reason: str, holds: int, tmp_path: Path, log: list[str]
) -> None:
    clock = Clock()
    phone = Phone(clock, **options)
    tinypy = tinypy_record(phone, clock, tmp_path)
    log.clear()
    requests = len(phone.requests)

    record = control(phone, clock, tmp_path)

    assert record["skipped"].startswith(reason)
    assert "error" not in record
    assert "profiles" not in record and "single" not in record
    # Nothing was typed on any keyboard.
    assert len(phone.requests) == requests and phone.text == ""
    assert len(phone.holds) == holds
    assert phone.restores == 1
    assert record["restored"] is True and phone.keyboard == "tinypy"
    assert record["summary"] == f"skipped: {record['skipped']}"
    whole = saved(tmp_path)
    assert whole.pop("apple_control") == record
    assert whole == tinypy
    assert log == [f"APPLE_CONTROL keyboard={record['keyboard']} {record['summary']}"]


# 4. The time bound


def test_no_word_starts_once_the_time_is_used_up(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)
    tinypy_record(phone, clock, tmp_path)
    phone.request_seconds = 3
    began = clock()

    record = control(phone, clock, tmp_path, budget=apple_control.BUDGET_SECONDS)

    assert record["budget_seconds"] == 240
    single = record["single"]
    assert 0 < len(single["words"]) < 10 and single["stopped"] == "time"
    typed = [len(entry["words"]) for entry in record["profiles"]]
    # Every profile gets a share of what is left; none gets all ten words.
    assert all(0 < count < 10 for count in typed), typed
    assert all(entry["stopped"] == "time" for entry in record["profiles"])
    last = max(
        item["sent_at"] for entry in record["profiles"] for item in entry["words"]
    )
    # 25 s are kept for the way back to TinyPY.
    assert apple_control.RESTORE_SECONDS == 25
    assert last - (1_796_000_000 + began) < 215
    assert record["seconds"] < 240
    # The baseline gets a sixth of the typing time, the fast profiles the rest.
    assert len(single["words"]) < min(typed)
    assert record["comparison"]["compared"] == sum(typed)
    assert record["field_emptied"] is True and phone.text == ""
    assert record["restored"] is True and phone.keyboard == "tinypy"


def test_a_bound_already_passed_switches_nothing(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)

    record = control(phone, clock, tmp_path, budget=apple_control.RESTORE_SECONDS)

    assert record["skipped"] == "no time was left to switch keyboards"
    assert phone.holds == [] and phone.requests == [] and phone.singles == 0
    assert record["restored"] is True


# 5. Nothing fails the job


class Failed(BaseException):
    """Stands in for what pytest.fail raises."""


@pytest.mark.parametrize(
    "failure", [Failed("no TinyPY keyboard"), RuntimeError("deep link refused")]
)
def test_an_editor_that_does_not_open_is_recorded_and_nothing_is_switched(
    failure: BaseException, tmp_path: Path, log: list[str]
) -> None:
    clock = Clock()
    phone = Phone(clock)
    tinypy = tinypy_record(phone, clock, tmp_path)
    log.clear()

    def prepare() -> None:
        raise failure

    record = control(phone, clock, tmp_path, prepare=prepare)

    assert record["error"] == f"{type(failure).__name__}: {failure}"
    assert phone.holds == [] and phone.restores == 0
    assert "restored" not in record
    assert saved(tmp_path) == {**tinypy, "apple_control": record}
    assert log[-1] == f"APPLE_CONTROL error={record['error']}"


def test_a_field_with_text_is_left_alone(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)
    phone.text = "ni"

    record = control(phone, clock, tmp_path)

    assert record["error"] == "RuntimeError: the field is not empty: it shows 'ni'"
    assert phone.holds == [] and phone.text == "ni"
    assert "restored" not in record


def test_a_page_source_that_cannot_be_read_is_recorded(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)

    def look() -> str:
        raise ConnectionError("WebDriverAgent does not answer")

    record = control(phone, clock, tmp_path, look=look)

    assert record["error"] == "ConnectionError: WebDriverAgent does not answer"
    assert "skipped" not in record
    # The globe may have been touched for all the control knows: TinyPY is restored.
    assert phone.restores == 1 and record["restored"] is True
    assert saved(tmp_path)["apple_control"] == record


def test_a_page_source_that_is_not_xml_is_recorded(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)

    record = control(phone, clock, tmp_path, look=lambda: "<html")

    assert record["error"].startswith("ParseError: ")
    assert record["restored"] is True


def test_a_driver_that_stops_answering_is_recorded_word_by_word(
    tmp_path: Path,
) -> None:
    clock = Clock()
    phone = Phone(clock)
    tinypy_record(phone, clock, tmp_path)
    calls = []

    def single(points: Sequence[tuple[int, int]]) -> None:
        calls.append(points)
        # The row of the list and the first word arrive; then nothing does.
        phone.gone = len(calls) > 2
        phone.single(points)

    record = control(phone, clock, tmp_path, single=single)

    first, second, *rest = record["single"]["words"]
    assert (first["typed"], first["equal"]) == ("nihao", True)
    assert second == {
        "expected": "zhongguo",
        "typed": None,
        "equal": False,
        "taps": 8,
        "error": "ConnectionError: WebDriverAgent does not answer",
    }
    assert len(rest) == 8 and all(item["typed"] is None for item in rest)
    words = [item for entry in record["profiles"] for item in entry["words"]]
    assert len(words) == 30
    assert all(
        item["error"] == "ConnectionError: WebDriverAgent does not answer"
        and item["typed"] is None
        and item["same_as_tinypy"] is None
        for item in words
    )
    assert record["comparison"]["compared"] == 0
    assert record["pause_error"].startswith("nihao: ConnectionError")
    assert record["restored"] is True
    assert saved(tmp_path)["apple_control"] == record


def test_a_delete_key_that_deletes_nothing_ends_the_control(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)
    tinypy_record(phone, clock, tmp_path)
    press = phone.press
    phone.press = lambda key, held: None if key == "delete" else press(key, held)

    record = control(phone, clock, tmp_path)

    assert record["error"].startswith("RuntimeError: the field still shows 'Nihao'")
    assert len(record["single"]["words"]) == 1
    assert "profiles" not in record
    assert record["summary"].startswith("nothing typed fast: RuntimeError")
    assert record["restored"] is True and phone.keyboard == "tinypy"


@pytest.mark.parametrize("raises", [False, True])
def test_a_keyboard_that_does_not_come_back_is_recorded(
    raises: bool, tmp_path: Path, log: list[str]
) -> None:
    clock = Clock()
    phone = Phone(clock, stuck=True)
    tinypy_record(phone, clock, tmp_path)
    pids = iter([4242, 5151])

    def restore() -> bool:
        if raises:
            raise Failed("The system keyboard switcher never selected TinyPY")
        return phone.restore()

    record = apple_control.measure(
        phone,
        tmp_path,
        WORDS,
        look=phone.look,
        press=phone.hold_globe,
        single=phone.single,
        read=phone.read,
        restore=restore,
        keyboard_pid=lambda: next(pids),
        profiles=PROFILES[:1],
        budget=1200,
        clock=clock,
        sleep=clock.sleep,
        now=clock.wall,
    )

    assert record["profiles"][0]["clean"] == 10
    assert record["restored"] is False
    assert record["restore_error"] == (
        "Failed: The system keyboard switcher never selected TinyPY"
        if raises
        else "RuntimeError: TinyPY's keys are not visible after the switch back"
    )
    assert phone.keyboard == "english"
    assert (record["keyboard_pid"], record["keyboard_restarted"]) == (4242, True)
    assert saved(tmp_path)["apple_control"] == record
    assert log[-1] == f"APPLE_CONTROL TinyPY not restored: {record['restore_error']}"


def test_tinypy_is_restored_when_the_control_breaks_on_apple_s_keyboard(
    tmp_path: Path,
) -> None:
    clock = Clock()
    phone = Phone(clock)
    reads = []

    def read() -> str:
        reads.append(phone.keyboard)
        if phone.keyboard == "english":
            raise TimeoutError("Missing visible accessibility element")
        return phone.read()

    record = control(phone, clock, tmp_path, read=read)

    # Apple's keyboard was in front when the field could no longer be read.
    assert reads[-1] == "english"
    assert record["error"].startswith("TimeoutError: Missing visible")
    assert phone.restores == 1
    assert record["restored"] is True and phone.keyboard == "tinypy"


def test_keyboard_interrupt_is_not_swallowed(tmp_path: Path) -> None:
    clock = Clock()

    def prepare() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        control(Phone(clock), clock, tmp_path, prepare=prepare)


def test_evidence_is_saved_and_may_fail(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)
    names: list[tuple[str, bool]] = []

    def evidence(name: str, source: str | None) -> None:
        names.append((name, source is not None))
        raise OSError("disk full")

    record = control(phone, clock, tmp_path, evidence=evidence, profiles=PROFILES[:1])

    assert names == [
        ("apple-control-list", True),
        ("apple-control-keyboard", True),
        ("apple-control-after", False),
    ]
    assert "error" not in record and record["profiles"][0]["clean"] == 10


# 6. The file


def test_without_tinypy_s_record_the_control_is_still_written(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock, inject=injection)

    record = control(phone, clock, tmp_path, profiles=PROFILES[:1])

    assert record["tinypy_record"] == "no fast-typing.json"
    assert saved(tmp_path) == {"apple_control": record}
    (entry,) = record["profiles"]
    assert entry["clean"] == 4
    assert all(item["same_as_tinypy"] is None for item in entry["words"])
    assert record["comparison"]["compared"] == 0


@pytest.mark.parametrize("content", ["{", "[1, 2]"])
def test_a_record_that_cannot_be_read_is_never_written_over(
    content: str, tmp_path: Path
) -> None:
    clock = Clock()
    phone = Phone(clock)
    (tmp_path / fast_typing.RESULT_FILE).write_text(content, encoding="utf-8")

    record = control(phone, clock, tmp_path, profiles=PROFILES[:1])

    assert (tmp_path / fast_typing.RESULT_FILE).read_text(encoding="utf-8") == content
    assert record["tinypy_record"].startswith("not readable: ")
    assert saved(tmp_path, apple_control.SEPARATE_FILE) == {"apple_control": record}


def test_the_touches_recorded_later_keep_the_control(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)
    tinypy_record(phone, clock, tmp_path)
    record = control(phone, clock, tmp_path, profiles=PROFILES[:1])
    (tmp_path / "latency.ndjson").write_text("", encoding="utf-8")

    updated = fast_typing.record_touches(tmp_path)

    assert updated is not None and updated["apple_control"] == record
    assert updated["profiles"][0]["one_touch_per_tap"] == 0


def test_a_measurement_with_a_store_writes_no_file(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)
    stored: list[int] = []

    result = fast_typing.measure(
        phone,
        tmp_path,
        WORDS,
        CENTERS,
        backspace=lambda: BACKSPACE_POINT,
        read=phone.read,
        profiles=PROFILES[:1],
        clock=clock,
        sleep=clock.sleep,
        now=clock.wall,
        store=lambda kept: stored.append(len(kept["profiles"][0]["words"])),
    )

    assert not (tmp_path / fast_typing.RESULT_FILE).exists()
    # After every word, at the end of the profile and at the end.
    assert stored == [*range(1, 11), 10, 10]
    assert result["profiles"][0]["clean"] == 10


# 7. The scenario


class Appium:
    """What test_typing.py takes from pytest and selenium, for running its source here."""

    class WebDriverException(Exception):
        pass

    @staticmethod
    def fixture(function: Callable) -> Callable:
        return function


def scenario_names(phone: Phone, clock: Clock, **names: object) -> dict:
    def measure(*arguments: object, **options: object) -> dict:
        return apple_control.measure(
            *arguments,
            **options,
            budget=1200,
            clock=clock,
            sleep=clock.sleep,
            now=clock.wall,
        )

    def tap_points(
        driver: Phone, points: list, hold: float, gap: float, single: bool
    ) -> None:
        assert (hold, gap, single) == (0.08, 0.20, True)
        driver.single(points)

    def long_press(
        driver: Phone,
        locate: Callable[[], tuple[int, int]],
        appeared: Callable[[], object],
        restore: Callable[[], object],
        what: str,
        *,
        message: str,
        holds: tuple[float, ...],
    ) -> object:
        # The scenario's one long-press helper, as its other globe holds call it.
        assert what == "keyboard list from the globe key"
        assert message == "Holding the globe key did not open the keyboard list"
        assert restore() is None
        return driver.hold_globe(locate, appeared, holds)

    module = type(
        "Module",
        (),
        {
            "SINGLE_PROFILE": apple_control.SINGLE_PROFILE,
            "measure": staticmethod(measure),
        },
    )
    defaults = {
        "WebDriver": object,
        "Simulator": object,
        "Path": Path,
        "suppress": suppress,
        "WebDriverException": Appium.WebDriverException,
        "FAST_WORDS": WORDS,
        "KEY_PREFIX": "TinyPYKey-",
        "apple_control": module,
        "long_press": long_press,
        "GLOBE_HOLD_SECONDS": (1.2, 1.6, 2.0),
        "tap_points": tap_points,
        "editor_value": lambda driver: driver.read(),
        "by_id": lambda driver, name: [name] if driver.keyboard == "tinypy" else [],
        "select_tinypy": lambda driver: driver.restore(),
        "screenshot": lambda simulator, folder, name: (folder / f"{name}.png").touch(),
        "open_editor": lambda driver, simulator: None,
    }
    return from_typing("measure_apple_control", **(defaults | names))


def test_the_scenario_step_switches_types_and_returns_to_tinypy(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock, inject=injection)
    tinypy_record(phone, clock, tmp_path)
    opened: list[object] = []
    simulator = type("Simulator", (), {"keyboard_pid": lambda self: 4242})()
    names = scenario_names(
        phone, clock, open_editor=lambda driver, target: opened.append(target)
    )

    assert names["measure_apple_control"](phone, simulator, tmp_path) is None

    record = saved(tmp_path)["apple_control"]
    assert record["keyboard"] == "English (US)"
    assert [entry["clean"] for entry in record["profiles"]] == [4, 4, 4]
    assert record["comparison"]["same_wrong"] == 18
    assert record["single"]["clean"] == 10
    assert record["restored"] is True and phone.keyboard == "tinypy"
    assert record["keyboard_restarted"] is False
    # One editor of its own; the tap on the globe brought TinyPY back without another.
    assert opened == [simulator]
    for name in ("before", "list", "keyboard", "after"):
        assert (tmp_path / f"apple-control-{name}.png").exists(), name
    for name in ("before", "list", "keyboard"):
        source = (tmp_path / f"apple-control-{name}.xml").read_text(encoding="utf-8")
        assert source.startswith("<?xml"), name
    assert "TinyPYKey-q" in (tmp_path / "apple-control-before.xml").read_text(
        encoding="utf-8"
    )


@pytest.mark.parametrize("broken", [False, True])
def test_the_scenario_step_opens_a_new_editor_if_the_globe_does_not_return(
    broken: bool, tmp_path: Path
) -> None:
    clock = Clock()
    phone = Phone(clock)
    opened: list[object] = []
    simulator = type("Simulator", (), {"keyboard_pid": lambda self: 4242})()

    def select_tinypy(driver: Phone) -> bool:
        if broken:
            raise Appium.WebDriverException("stale element")
        return False

    def open_editor(driver: Phone, target: object) -> None:
        opened.append(target)
        # The first editor is the control's own; the second selects TinyPY again.
        if len(opened) == 2:
            driver.restore()

    names = scenario_names(
        phone, clock, select_tinypy=select_tinypy, open_editor=open_editor
    )

    names["measure_apple_control"](phone, simulator, tmp_path)

    record = saved(tmp_path)["apple_control"]
    assert opened == [simulator, simulator]
    assert record["restored"] is True and phone.keyboard == "tinypy"


def test_the_scenario_step_never_raises(tmp_path: Path) -> None:
    clock = Clock()
    phone = Phone(clock)
    simulator = type("Simulator", (), {"keyboard_pid": lambda self: 4242})()

    def open_editor(driver: Phone, target: object) -> None:
        raise Failed("The system keyboard switcher never selected the TinyPY keyboard")

    def screenshot(*arguments: object) -> None:
        raise OSError("no screenshot")

    names = scenario_names(phone, clock, open_editor=open_editor, screenshot=screenshot)

    assert names["measure_apple_control"](phone, simulator, tmp_path) is None

    record = saved(tmp_path)["apple_control"]
    assert record["error"].startswith("Failed: The system keyboard switcher")
    assert "restored" not in record


def after_scenario(folder: Path) -> Generator:
    names = from_typing(
        "after_scenario",
        pytest=Appium,
        fast_typing=fast_typing,
        suppress=suppress,
        Generator=Generator,
        Callable=Callable,
        Simulator=object,
        WebDriver=object,
        Path=Path,
    )
    return names["after_scenario"](("simulator", "driver"), folder)


def test_steps_left_for_after_the_scenario_run_when_it_has_ended(
    tmp_path: Path,
) -> None:
    ran: list[str] = []
    fixture = after_scenario(tmp_path)
    steps = next(fixture)
    assert steps == []
    steps.append(lambda: ran.append("control"))
    assert ran == []

    # The test body has ended, passed or failed: pytest resumes the fixture.
    with pytest.raises(StopIteration):
        next(fixture)

    assert ran == ["control"]
    assert not (tmp_path / "after-scenario-error.txt").exists()


def test_a_step_after_the_scenario_cannot_change_its_outcome(tmp_path: Path) -> None:
    ran: list[str] = []

    def fails() -> None:
        raise Failed("the control broke")

    fixture = after_scenario(tmp_path)
    steps = next(fixture)
    steps += [fails, lambda: ran.append("next")]

    with pytest.raises(StopIteration):
        next(fixture)

    assert ran == ["next"]
    assert (tmp_path / "after-scenario-error.txt").read_text(encoding="utf-8") == (
        "Failed: the control broke\n"
    )


def test_the_control_is_left_for_after_the_scenario() -> None:
    source = TYPING.read_text(encoding="utf-8").replace("\r\n", "\n")
    scenario = source[source.index("\ndef test_typing(") :]
    header = scenario[: scenario.index(") -> None:")]
    assert "    after_scenario: list[Callable[[], object]],\n" in header
    # The fixture ends before the session it asks for is closed.
    fixture = source[source.index("\ndef after_scenario(") : source.index(scenario)]
    assert "    session: tuple[Simulator, WebDriver], artifacts: Path\n" in fixture
    assert source.index("\ndef session(") < source.index("\ndef after_scenario(")

    # Called nowhere in the scenario itself: only the step left for later calls it.
    assert source.count("measure_apple_control(") == 2
    step = (
        "    if fast_typing_wanted:\n"
        "        # Apple's own keyboard gets the same requests as a control, but only once this\n"
        "        # scenario has ended (after_scenario): the control changes the keyboard, and\n"
        "        # nothing checked below may meet Apple's.\n"
        "        after_scenario.append(\n"
        "            lambda: measure_apple_control(driver, simulator, artifacts)\n"
        "        )\n"
        "        measure_fast_typing(driver, simulator, artifacts, key_centers)\n"
    )
    assert scenario.count(step) == 1
    assert scenario.count("after_scenario") == 3
    assert (
        'fast_typing_wanted = os.environ.get("TINYPY_FAST_TYPING") == "1"\n'
        in (scenario[: scenario.index(step)])
    )
    assert "apple_control" not in scenario.replace("measure_apple_control", "")


# 8. The workflow


def workflow() -> str:
    return WORKFLOW.read_text(encoding="utf-8").replace("\r\n", "\n")


def jobs() -> dict[str, str]:
    text = workflow()
    body = text[text.index("\njobs:\n") + len("\njobs:\n") :]
    parts = re.split(r"^  ([\w-]+):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def condition(job: str) -> str:
    """The job's `if`, on one line."""
    lines = job.split("    if: >-\n", 1)[1].splitlines()
    kept = []
    for line in lines:
        if not line.startswith("      "):
            break
        kept.append(line.strip())
    return " ".join(kept)


def expression(text: str, name: str) -> str:
    """The `${{ }}` expression of the line that sets `name`."""
    (line,) = [
        line for line in text.splitlines() if line.strip().startswith(f"{name}: ")
    ]
    value = line.split(f"{name}: ", 1)[1]
    assert value.startswith("${{ ") and value.endswith(" }}")
    return value[4:-3]


def evaluate(text: str, **context: object) -> object:
    """A GitHub Actions expression, with the few functions and operators used here."""

    def lookup(path: str) -> object:
        value: object = context
        for part in path.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value

    def contains(search: object, item: object) -> bool:
        return item in search if isinstance(search, list) else str(item) in str(search)

    def written(template: str, *values: object) -> str:
        for index, value in enumerate(values):
            template = template.replace(f"{{{index}}}", str(value))
        return template

    python = re.sub(
        r"\b(?:github|vars|matrix)(?:\.\w+)+",
        lambda found: f"lookup({found[0]!r})",
        text,
    )
    python = python.replace("&&", " and ").replace("||", " or ").replace("!", " not ")
    return eval(
        python,
        {
            "lookup": lookup,
            "contains": contains,
            "format": written,
            "fromJSON": json.loads,
        },
    )


def event(name: str, **inputs: str) -> dict:
    if name == "workflow_dispatch":
        return {"event_name": name, "event": {"inputs": inputs}}
    return {
        "event_name": "workflow_run",
        "repository": "owner/tinypy",
        "event": {
            "workflow_run": {
                "conclusion": name,
                "head_repository": {"full_name": "owner/tinypy"},
                "event": "push",
            }
        },
    }


SCENARIO_JOBS = ("simulator", "lifecycle", "migration", "screens")
OLD_CONDITION = (
    "github.event_name == 'workflow_dispatch' || "
    "(github.event.workflow_run.conclusion == 'success' && "
    "github.event.workflow_run.head_repository.full_name == github.repository && "
    "(github.event.workflow_run.event == 'push' || "
    "github.event.workflow_run.event == 'workflow_dispatch'))"
)
ONE_TYPING_JOB = (
    'contains(fromJSON(\'["1","2","3"]\'), github.event.inputs.only_typing || \'\')'
)


def test_the_workflow_takes_the_number_of_one_typing_attempt() -> None:
    text = workflow()
    triggers = text[text.index("\non:\n") : text.index("\npermissions:\n")]

    assert (
        "      only_typing:\n"
        "        description: 1, 2 or 3 = run only that typing attempt, with the "
        "fast-typing record and its Apple-keyboard control (empty = every job)\n"
        "        required: false\n"
        "        default: ''\n"
    ) in triggers
    # The other input and the trigger after a CI run are as they were.
    assert "      ci_run_id:\n" in triggers
    assert triggers.endswith(
        "  workflow_run:\n"
        "    workflows: [ci]\n"
        "    branches: [tinypy]\n"
        "    types: [completed]\n"
    )


def test_the_jobs_conditions_are_the_old_one_and_the_new_input() -> None:
    found = jobs()

    assert list(found) == [*SCENARIO_JOBS, "screens-overview"]
    # The typing job keeps its condition; the others add the input to theirs.
    assert condition(found["simulator"]) == OLD_CONDITION
    for name in SCENARIO_JOBS[1:]:
        assert condition(found[name]) == f"({OLD_CONDITION}) && !{ONE_TYPING_JOB}", name
    assert (
        "    needs: screens\n"
        "    if: ${{ !cancelled() && needs.screens.result != 'skipped' }}\n"
    ) in found["screens-overview"]


@pytest.mark.parametrize(
    "github",
    [
        event("success"),
        event("workflow_dispatch"),
        event("workflow_dispatch", ci_run_id="", only_typing=""),
        event("workflow_dispatch", ci_run_id="47001234567", only_typing=""),
        # Anything but 1, 2 or 3 is no choice of one attempt.
        event("workflow_dispatch", only_typing="4"),
        event("workflow_dispatch", only_typing="12"),
        event("workflow_dispatch", only_typing="all"),
    ],
)
def test_a_run_without_the_input_is_what_it_was(github: dict) -> None:
    found = jobs()

    for name in SCENARIO_JOBS:
        assert evaluate(condition(found[name]), github=github) is True, name
        # The condition every job had before.
        assert evaluate(OLD_CONDITION, github=github) is True
    matrix = expression(found["simulator"], "attempt")
    assert evaluate(matrix, github=github) == [1, 2, 3]
    record = expression(found["simulator"], "TINYPY_FAST_TYPING")
    for wanted, attempts in (("", ""), ("3", "3"), ("123", "123"), ("13", "13")):
        for attempt in (1, 2, 3):
            value = evaluate(
                record,
                github=github,
                vars={"TINYPY_FAST_TYPING": wanted} if wanted else {},
                matrix={"attempt": attempt},
            )
            assert value == ("1" if str(attempt) in attempts else "0"), (
                wanted,
                attempt,
            )


@pytest.mark.parametrize("conclusion", ["failure", "cancelled"])
def test_a_ci_run_that_did_not_pass_still_starts_nothing(conclusion: str) -> None:
    found = jobs()

    for name in SCENARIO_JOBS:
        assert not evaluate(condition(found[name]), github=event(conclusion)), name


@pytest.mark.parametrize("attempt", ["1", "2", "3"])
@pytest.mark.parametrize("variable", [{}, {"TINYPY_FAST_TYPING": "1"}])
def test_the_input_runs_that_typing_attempt_alone_with_the_record(
    attempt: str, variable: dict
) -> None:
    found = jobs()
    github = event("workflow_dispatch", ci_run_id="", only_typing=attempt)

    assert evaluate(condition(found["simulator"]), github=github) is True
    for name in SCENARIO_JOBS[1:]:
        assert evaluate(condition(found[name]), github=github) is False, name
    matrix = evaluate(expression(found["simulator"], "attempt"), github=github)
    assert matrix == [int(attempt)]
    # Whatever the repository variable says, that job takes the record.
    record = evaluate(
        expression(found["simulator"], "TINYPY_FAST_TYPING"),
        github=github,
        vars=variable,
        matrix={"attempt": matrix[0]},
    )
    assert record == "1"


def test_the_artifacts_keep_their_names() -> None:
    found = jobs()

    for job, name in (
        ("simulator", "tinypy-e2e-${{ matrix.attempt }}"),
        ("lifecycle", "tinypy-lifecycle"),
        ("migration", "tinypy-migration-${{ matrix.part }}"),
        ("screens", "tinypy-screens-${{ matrix.role }}"),
        ("screens-overview", "tinypy-screen-overview"),
    ):
        assert found[job].count(f"          name: {name}\n") == 1, job
        assert found[job].count("actions/upload-artifact@") == 1, job
