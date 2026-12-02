"""Host tests for the simulator scenarios' bounded retries (appium/tinypy/retries.py)."""

import json
import re
import subprocess
from pathlib import Path

import pytest

from appium.tinypy import retries, simulator

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "appium" / "tinypy"


class Missing(Exception):
    """Stands in for selenium's TimeoutException."""


class Refused(Exception):
    """Stands in for selenium's WebDriverException."""


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    lines: list[str] = []
    monkeypatch.setattr(retries, "_state", {"folder": None, "emit": None})
    retries.start(tmp_path, lines.append)
    return lines


def saved(folder: Path) -> list[dict]:
    return json.loads((folder / retries.RETRIES_FILE).read_text(encoding="utf-8"))


class Press:
    """A long-press target whose menu opens on press number `opens_on` (0: never)."""

    def __init__(self, opens_on: int, late: bool = False):
        self.opens_on = opens_on
        self.late = late
        self.holds: list[float] = []
        self.waits: list[float] = []
        self.restores = 0

    def hold(self, duration: float) -> None:
        self.holds.append(duration)

    def appeared(self, seconds: float) -> str:
        self.waits.append(seconds)
        # A late menu is missed by the wait and seen by the look that follows it.
        if len(self.holds) == self.opens_on and not (self.late and seconds):
            return "menu"
        raise Missing("Missing visible accessibility element 'TinyPYDeleteWord'")

    def restore(self) -> dict:
        self.restores += 1
        return {"composing": False, "field": "苹果"}

    def run(self) -> object:
        return retries.hold_until(
            self.hold, self.appeared, self.restore, "delete menu", errors=(Missing,)
        )


def test_long_press_that_works_first_time_restores_and_records_nothing(
    log: list[str], tmp_path: Path
) -> None:
    press = Press(opens_on=1)
    assert press.run() == "menu"
    assert press.holds == [0.9]
    assert press.waits == [6]
    assert press.restores == 0
    assert log == []
    assert saved(tmp_path) == []


def test_long_press_read_as_a_tap_is_restored_and_repeated_longer(
    log: list[str], tmp_path: Path
) -> None:
    press = Press(opens_on=2)
    assert press.run() == "menu"
    assert press.holds == [0.9, 1.3]
    assert press.restores == 1
    (entry,) = saved(tmp_path)
    assert entry["what"] == "delete menu"
    assert (entry["attempt"], entry["max_attempts"]) == (1, 3)
    assert entry["hold_seconds"] == 0.9
    assert entry["reason"].startswith("Missing: Missing visible accessibility element")
    assert entry["restored"] == {"composing": False, "field": "苹果"}
    (line,) = log
    assert line.startswith("RETRY ")
    assert json.loads(line.removeprefix("RETRY ")) == entry


def test_long_press_that_never_works_raises_after_three_presses(
    log: list[str], tmp_path: Path
) -> None:
    press = Press(opens_on=0)
    with pytest.raises(Missing, match="TinyPYDeleteWord") as raised:
        press.run()
    assert raised.value.__notes__ == [
        "delete menu: nothing after 3 presses, (0.9, 1.3, 1.8) s"
    ]
    assert press.holds == list(retries.HOLD_SECONDS) == [0.9, 1.3, 1.8]
    # Each early press: a short wait and one last look; the final press: the old 15 s.
    assert press.waits == [6, 0, 6, 0, 15]
    assert press.restores == 2
    assert [entry["attempt"] for entry in saved(tmp_path)] == [1, 2]
    assert [entry["hold_seconds"] for entry in saved(tmp_path)] == [0.9, 1.3]
    assert len(log) == 2 and all(line.startswith("RETRY ") for line in log)


def test_menu_seen_on_the_last_look_is_not_undone(
    log: list[str], tmp_path: Path
) -> None:
    press = Press(opens_on=1, late=True)
    assert press.run() == "menu"
    assert press.waits == [6, 0]
    assert press.holds == [0.9]
    assert press.restores == 0
    assert saved(tmp_path) == [] and log == []


def test_failed_restore_is_recorded_and_raised(log: list[str], tmp_path: Path) -> None:
    press = Press(opens_on=2)

    def restore() -> None:
        raise Refused("field kept 苹果苹果")

    with pytest.raises(Refused):
        retries.hold_until(
            press.hold, press.appeared, restore, "delete menu", errors=(Missing,)
        )
    (entry,) = saved(tmp_path)
    assert entry["restore_error"] == "Refused: field kept 苹果苹果"
    assert "restored" not in entry
    assert press.holds == [0.9]


class App:
    """An app whose activation fails `refusals` times, then reports `states` in turn."""

    def __init__(self, states: list[object], refusals: int = 0):
        self.states = states
        self.refusals = refusals
        self.calls: list[str] = []

    def start(self, call: str) -> None:
        self.calls.append(call)
        if self.refusals:
            self.refusals -= 1
            raise Refused(
                "Failed to activate application 'app.tinypy.ios' "
                "(current state: Not Running)"
            )

    def state(self) -> object:
        self.calls.append("state")
        return self.states.pop(0)

    def run(self) -> int:
        return retries.bring_to_front(
            lambda: self.start("activate"),
            lambda: self.start("relaunch"),
            self.state,
            "activate app.tinypy.ios",
            errors=(Refused,),
        )


def test_activation_that_works_is_checked_once_and_not_relaunched(
    log: list[str], tmp_path: Path
) -> None:
    app = App([retries.RUNNING_FOREGROUND])
    assert app.run() == 1
    assert app.calls == ["activate", "state"]
    assert saved(tmp_path) == [] and log == []


def test_failed_activation_is_followed_by_a_relaunch(
    log: list[str], tmp_path: Path
) -> None:
    app = App([retries.RUNNING_FOREGROUND], refusals=1)
    assert app.run() == 2
    assert app.calls == ["activate", "relaunch", "state"]
    (entry,) = saved(tmp_path)
    assert entry["what"] == "activate app.tinypy.ios"
    assert (entry["attempt"], entry["max_attempts"]) == (1, 3)
    assert "current state: Not Running" in entry["reason"]
    assert log[0].startswith("RETRY ")


def test_app_left_in_the_background_is_relaunched(
    log: list[str], tmp_path: Path
) -> None:
    app = App([1, retries.RUNNING_FOREGROUND])
    assert app.run() == 2
    assert app.calls == ["activate", "state", "relaunch", "state"]
    (entry,) = saved(tmp_path)
    assert entry["reason"] == "app state 1, not 4 (foreground)"


def test_app_that_never_reaches_the_foreground_fails_after_three_tries(
    log: list[str], tmp_path: Path
) -> None:
    app = App([1, 3, 2])
    with pytest.raises(AssertionError, match=r"app state 2.*after 3 attempts"):
        app.run()
    assert app.calls == ["activate", "state", "relaunch", "state", "relaunch", "state"]
    assert [entry["attempt"] for entry in saved(tmp_path)] == [1, 2]

    refused = App([], refusals=3)
    with pytest.raises(Refused, match="Failed to activate"):
        refused.run()
    assert refused.calls == ["activate", "relaunch", "relaunch"]
    assert len(saved(tmp_path)) == 4


def test_bootstatus_crash_is_repeated_but_a_timeout_is_not(
    log: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple] = []
    pauses: list[float] = []
    crash = RuntimeError(
        "simctl bootstatus: NSInternalInconsistencyException: "
        "Invalid parameter not satisfying: devicePair"
    )
    outcomes: list[BaseException | str] = [crash, crash, ""]

    def simctl(*arguments: str, timeout: int = 60) -> str:
        calls.append((arguments, timeout))
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(simulator, "simctl", simctl)
    monkeypatch.setattr(simulator.time, "sleep", pauses.append)
    simulator.wait_for_boot("UDID")
    assert calls == [(("bootstatus", "UDID", "-b"), 600)] * 3
    assert pauses == [10, 10]
    entries = saved(tmp_path)
    assert [entry["attempt"] for entry in entries] == [1, 2]
    assert all(entry["what"] == "simctl bootstatus" for entry in entries)
    assert all("devicePair" in entry["reason"] for entry in entries)

    outcomes[:] = [crash, crash, crash]
    with pytest.raises(RuntimeError, match="devicePair"):
        simulator.wait_for_boot("UDID")
    assert len(saved(tmp_path)) == 4

    outcomes[:] = [subprocess.TimeoutExpired("simctl", 600), ""]
    with pytest.raises(subprocess.TimeoutExpired):
        simulator.wait_for_boot("UDID")
    assert len(outcomes) == 1 and len(saved(tmp_path)) == 4


def test_retries_file_starts_empty_and_follows_the_artifacts_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(retries, "_state", {"folder": None, "emit": None})
    monkeypatch.setenv("TINYPY_E2E_ARTIFACTS", str(tmp_path / "run-1"))
    # Without `start` (no session fixture) the first retry still creates the file.
    retries.record_retry("simctl bootstatus", 1, 3, "crash", skipped=None)
    (entry,) = saved(tmp_path / "run-1")
    assert "skipped" not in entry and entry["reason"] == "crash"
    assert capsys.readouterr().out.startswith('RETRY {"what": "simctl bootstatus"')

    retries.start(tmp_path / "run-2")
    assert saved(tmp_path / "run-2") == []
    retries.record_retry("activate app", 2, 3, "state 1")
    retries.record_retry("activate app", 1, 3, "state 1")
    assert [entry["attempt"] for entry in saved(tmp_path / "run-2")] == [2, 1]
    assert len(saved(tmp_path / "run-1")) == 1


def test_scenarios_reach_the_simulator_only_through_the_retrying_helpers() -> None:
    sources = {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(E2E.glob("*.py"))
        if path.name != "retries.py"
    }

    def uses(pattern: str) -> dict[str, int]:
        counts = {
            name: len(re.findall(pattern, text)) for name, text in sources.items()
        }
        return {name: count for name, count in counts.items() if count}

    # One long-press, one activation and one bootstatus call exist: inside the helpers.
    assert uses(r"mobile: touchAndHold") == {"test_typing.py": 1}
    assert uses(r"\.activate_app\(") == {"test_typing.py": 1}
    assert uses(r'"bootstatus"') == {"simulator.py": 1}
    typing = sources["test_typing.py"]
    for helper, call in (
        ("long_press", "mobile: touchAndHold"),
        ("bring_to_front", ".activate_app("),
    ):
        start = typing.index(f"\ndef {helper}(")
        assert call in typing[start : typing.index("\ndef ", start + 1)], helper
    boot = sources["simulator.py"]
    start = boot.index("\ndef wait_for_boot(")
    assert '"bootstatus"' in boot[start : boot.index("\ndef ", start + 1)]
    # Every scenario that deletes a word opens the menu through the shared helper.
    for name in ("test_full_access.py", "test_migration_faults.py", "test_screens.py"):
        assert "typing.open_delete_menu(" in sources[name], name
        assert "retype_after_missed_hold(" in sources[name], name
    assert typing.count("retries.start(artifacts") == 1
