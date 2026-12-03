"""Host run of `type_checked` (appium/tinypy/test_typing.py): one recorded retype in the
editor host when typed letters are missing from the field.

test_typing.py needs Appium and a Mac, so the function alone is taken from its source and
run against a small model of the editor field and the keyboard.
"""

import ast
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from appium.tinypy import retries

ROOT = Path(__file__).resolve().parents[2]
TYPING = ROOT / "appium" / "tinypy" / "test_typing.py"
APPLE = "苹果"


class Missing(Exception):
    """Stands in for selenium's TimeoutException."""


class Editor:
    """The editor's field and a keyboard that mistypes on the attempts listed in `typed_as`."""

    def __init__(
        self,
        committed: str,
        typed_as: tuple[str | None, ...] = (),
        separator: str = " ",
    ) -> None:
        self.committed = committed
        self.separator = separator
        self.preedit = ""
        self.typed_as = typed_as
        self.attempts: list[str] = []
        self.backspaces = 0

    def type(self, pinyin: str) -> None:
        mistyped = dict(enumerate(self.typed_as)).get(len(self.attempts))
        self.attempts.append(pinyin)
        letters = pinyin if mistyped is None else mistyped
        if letters.startswith("commit:"):
            # A key that committed the first candidate instead of extending the pinyin.
            self.committed += letters.removeprefix("commit:")
        else:
            self.preedit += letters

    def value(self) -> str:
        # RIME shows syllables apart: `ping guo`, or `ping'guo`.
        shown = self.preedit
        if len(shown) > 4:
            shown = f"{shown[:4]}{self.separator}{shown[4:]}"
        return self.committed + shown

    def backspace(self) -> None:
        self.backspaces += 1
        if self.preedit:
            self.preedit = self.preedit[:-1]
        else:
            self.committed = self.committed[:-1]


def type_checked_for(editor: Editor) -> Callable[[str, str], None]:
    tree = ast.parse(TYPING.read_text(encoding="utf-8"))
    function = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "type_checked"
    )

    def until(condition: Callable[[object], object], message: str = "") -> object:
        found = condition(None)
        if not found:
            raise Missing(message)
        return found

    def expect_commit(driver: object, expected: str) -> None:
        if editor.value() != expected or editor.preedit:
            raise Missing("TinyPY did not finish committing the expected text")

    def tap(item: str) -> None:
        assert item == "TinyPYKey-Backspace"
        editor.backspace()

    seconds: list[float] = []

    def wait(driver: object, limit: float = 15) -> SimpleNamespace:
        seconds.append(limit)
        return SimpleNamespace(until=until)

    names = {
        "WebDriver": object,
        "Callable": Callable,
        "TimeoutException": Missing,
        "BACKSPACE": "TinyPYKey-Backspace",
        "retries": retries,
        "wait": wait,
        "editor_value": lambda driver: editor.value(),
        "is_composing": lambda driver: bool(editor.preedit),
        "element": lambda driver, name: name,
        "tap": tap,
        "expect_commit": expect_commit,
    }
    exec(compile(ast.Module([function], []), str(TYPING), "exec"), names)

    def type_checked(pinyin: str, committed: str) -> None:
        names["type_checked"](None, pinyin, committed, editor.type)
        assert set(seconds) == {5}, seconds

    return type_checked


@pytest.fixture(autouse=True)
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    lines: list[str] = []
    monkeypatch.setattr(retries, "_state", {"folder": None, "emit": None})
    retries.start(tmp_path, lines.append)
    return lines


def saved(folder: Path) -> list[dict]:
    return json.loads((folder / retries.RETRIES_FILE).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("pinyin", "separator"), [("pingguo", " "), ("sheshipin", "'"), ("guo", " ")]
)
def test_clean_typing_is_typed_once_and_records_nothing(
    pinyin: str, separator: str, log: list[str], tmp_path: Path
) -> None:
    editor = Editor(APPLE, separator=separator)

    type_checked_for(editor)(pinyin, APPLE)

    assert editor.attempts == [pinyin]
    assert editor.backspaces == 0
    assert editor.value().replace(" ", "").replace("'", "") == APPLE + pinyin
    assert saved(tmp_path) == []
    assert log == []


def test_a_lost_letter_is_recorded_deleted_and_typed_once_more(
    log: list[str], tmp_path: Path
) -> None:
    """Typing job 1 of 55dda31: the last o of pingguo never reached the preedit."""
    editor = Editor(APPLE, typed_as=("pinggu",))

    type_checked_for(editor)("pingguo", APPLE)

    assert editor.attempts == ["pingguo", "pingguo"]
    # One backspace per composed letter and none into the committed text.
    assert editor.backspaces == len("pinggu")
    assert editor.value() == f"{APPLE}ping guo"
    (entry,) = saved(tmp_path)
    assert {name: entry[name] for name in entry if name != "at"} == {
        "what": "type pingguo",
        "attempt": 1,
        "max_attempts": 2,
        "reason": f"field shows '{APPLE}ping gu'",
    }
    assert len(log) == 1 and log[0].startswith("RETRY ")


def test_a_doubled_letter_inside_the_word_is_retyped_too(tmp_path: Path) -> None:
    editor = Editor("", typed_as=("pinggguo",))

    type_checked_for(editor)("pingguo", "")

    assert editor.attempts == ["pingguo", "pingguo"]
    assert editor.value() == "ping guo"
    assert [entry["reason"] for entry in saved(tmp_path)] == ["field shows 'ping gguo'"]


def test_letters_missing_twice_fail_with_what_the_field_shows(tmp_path: Path) -> None:
    editor = Editor(APPLE, typed_as=("pinggu", "pingguo9"))

    with pytest.raises(AssertionError, match="typed twice and the field still shows"):
        type_checked_for(editor)("pingguo", APPLE)

    assert editor.attempts == ["pingguo", "pingguo"]
    assert len(saved(tmp_path)) == 1
    assert editor.committed == APPLE


def test_committed_text_is_never_deleted(tmp_path: Path) -> None:
    """A mistyped key that committed a candidate leaves nothing composing. Backspace would
    now eat committed text, so the helper stops instead."""
    editor = Editor(APPLE, typed_as=("commit:评估",))

    with pytest.raises(AssertionError) as failure:
        type_checked_for(editor)("pingguo", APPLE)

    assert "after deleting the composition the field shows '苹果评估'" in str(
        failure.value
    )
    assert f"not the {APPLE!r} it held before typing" in str(failure.value)
    assert editor.backspaces == 0
    assert editor.committed == f"{APPLE}评估"
    assert editor.attempts == ["pingguo"]
    assert len(saved(tmp_path)) == 1


def test_a_field_that_did_not_hold_the_expected_text_fails(tmp_path: Path) -> None:
    editor = Editor(f"{APPLE}果", typed_as=("pinggu",))

    with pytest.raises(AssertionError, match="it held before typing"):
        type_checked_for(editor)("pingguo", APPLE)

    assert editor.committed == f"{APPLE}果"
    assert editor.attempts == ["pingguo"]


def test_only_the_editor_host_types_through_the_check() -> None:
    source = TYPING.read_text(encoding="utf-8")
    scenario = source[source.index("\ndef test_typing(") :]
    calibrate = scenario[
        scenario.index("    def calibrate_typing() -> None:") : scenario.index(
            "    def measure(phase: str) -> None:"
        )
    ]
    editor_host = scenario[
        scenario.index("\n    calibrate_typing()\n") : scenario.index(
            "    cold_presentation_samples(driver, simulator)"
        )
    ]
    messages = scenario[
        scenario.index("    cold_presentation_samples(driver, simulator)") :
    ]

    # Calibration measures what each timing types; a retype would hide that.
    assert calibrate.count("type_pinyin(APPLE_PINYIN)") == 1
    assert "type_in_editor(" not in calibrate and "type_checked(" not in calibrate
    # Messages has no field to read.
    assert messages.count("type_pinyin(pinyin)") == 1
    assert "type_in_editor(" not in messages and "type_checked(" not in messages
    # In the editor every word goes through the check, except the syllable typed inside
    # the 8 s recovery window.
    assert editor_host.count("type_in_editor(") == 11
    assert editor_host.count("type_pinyin(") == 1
    unchecked = editor_host.index("type_pinyin(")
    assert "if stamps:" in editor_host[unchecked - 250 : unchecked]
    assert "RECOVERY_WINDOW_SEC" in editor_host[unchecked - 250 : unchecked]
    assert (
        "type_checked(driver, pinyin, committed, type_pinyin)"
        in scenario[: scenario.index("    def raw_input() -> str:")]
    )
