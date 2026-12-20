"""r19 simulator regressions. Replay the harness without Appium on the host."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from test_r9_late_tap import swift_function, view
from test_r12_fast_typing import from_typing

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "appium/tinypy"


def test_backspace_released_before_first_repeat():
    # r19 latency.ndjson: two 67 ms presses ended as holds, with no repeat
    # between onTimer and finishTouch. Neither reached Rime.
    modifier = (ROOT / "uipanel/KeyModifier.swift").read_text(encoding="utf-8")
    key = view(
        (ROOT / "uipanel/Key.swift").read_text(encoding="utf-8"), "BackspaceView"
    )
    finish = swift_function(modifier, "  private func finishTouch(")
    start = swift_function(key, "  func startDelete(")
    assert "action.onLongPress?(0)" in swift_function(
        modifier, "  private func onTimer("
    )
    assert finish.index('return "slide"') < finish.index("action.onHoldEnd?()")
    assert "onHoldEnd" not in swift_function(modifier, "  private func resetTouch(")
    assert "onHoldEnd" not in swift_function(modifier, "  private func onTouchCancel(")
    assert start.index("didRepeatDelete = false") < start.index("Timer.scheduledTimer")
    assert (
        start.index("guard deleteSession == session")
        < start.index("didRepeatDelete = true")
        < start.index('client.keyPressed("", "Backspace")')
    )
    assert "if deleteSession != nil && !didRepeatDelete {" in key.split("onHoldEnd:")[1]
    assert "activate()" in key.split("onHoldEnd:")[1].split("onSlideStart:")[0]
    assert "deleteSession = nil" in swift_function(key, "  func stopDelete(")


def test_ranking_backspace_waits_for_missing_expand_without_extra_deletes():
    # /elements returned [] during the second press even though preedit remained.
    preedit = list("pingguo")
    visibility = iter([True, True, False, True, True, True, True, True])

    def until(check, **kwargs):
        for _ in range(3):
            if result := check(None):
                return result
        pytest.fail("no progress")

    def expect_commit(driver, committed):
        assert not preedit and committed == "苹果"

    api = from_typing(
        "clear_composition",
        APPLE_PINYIN="pingguo",
        WebDriver=object,
        BACKSPACE="Backspace",
        element=lambda driver, key: key,
        is_composing=lambda driver: next(visibility, False),
        editor_value=lambda driver: "苹果" + "".join(preedit),
        tap=lambda key: preedit.pop(),
        wait=lambda driver, seconds: SimpleNamespace(until=until),
        expect_commit=expect_commit,
    )
    api["clear_composition"](None, "苹果")


def test_ranking_stops_at_dirty_preedit(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "appium"))
    from tinypy import ranking_record

    monkeypatch.setattr(ranking_record, "sleep", lambda _: None)
    typed = []

    def stuck(committed, pinyin):
        raise TimeoutError("still composing pinggu")

    with pytest.raises(TimeoutError, match="still composing"):
        ranking_record.record_ranking(
            None, None, tmp_path, typed.append, stuck, lambda: None, list, "苹果"
        )
    assert typed == ["pingguo"]
    record = json.loads((tmp_path / "ranking.json").read_text(encoding="utf-8"))
    assert "still composing" in record["errors"][0]["clear_error"]


def test_duo_cover_scroll_cannot_tap_chochenyo():
    row = SimpleNamespace(rect={"x": 24, "y": 1265, "width": 358, "height": 53})

    def scroll(command, args):
        # The Add sheet table begins at x=8, language cells at x=24. A swipe
        # through the list landed as a tap in the Chochenyo row and closed it.
        assert command == "mobile: dragFromToForDuration"
        assert 8 < args["fromX"] == args["toX"] < row.rect["x"]
        row.rect["y"] -= args["fromY"] - args["toY"]

    driver = SimpleNamespace(
        get_window_size=lambda: {"width": 466, "height": 678}, execute_script=scroll
    )
    api = from_typing(
        "keyboard_setting",
        DUO_COVER=True,
        WebDriver=object,
        WebElement=object,
        FRAME_VISIBILITY=True,
        KEYBOARD_NAME="TinyPY",
        AppiumBy=SimpleNamespace(IOS_PREDICATE="predicate"),
        visible=lambda *_: [row] if 82 < row.rect["y"] < 625 else [],
    )
    assert api["keyboard_setting"](driver) is row
    assert 82 < row.rect["y"] < 625


def test_stress_only_apple_general_navigation_is_setup(tmp_path):
    # Exercise the real pytest boundary used by run_ci. Only setup errors get
    # a fresh simulator. A missing TinyPY row must still be a body failure.
    typing = (E2E / "test_typing.py").read_text(encoding="utf-8")
    stress = (E2E / "test_expand_stress.py").read_text(encoding="utf-8")
    probe = tmp_path / "test_probe.py"
    probe.write_text(
        """from __future__ import annotations
import sys
import pytest

typing = sys.modules[__name__]
SETTINGS = "com.apple.Preferences"
artifacts = pytest.fixture(lambda: None, name="artifacts")

@pytest.fixture(params=["timeout", "missing"])
def session(request):
    return None, request.param

def bring_to_front(driver, bundle): assert bundle == SETTINGS
def press(find): find()
def settings_row(driver, label):
    if label == "General" and driver == "timeout":
        raise TimeoutError("WDA timed out tapping General")

def settings_cell(*args): pass
def dump_step(*args): pass
def add_tinypy(driver): pytest.fail("TinyPY missing")

"""
        + typing[
            typing.index("def enable_keyboard(") : typing.index("def select_tinypy(")
        ]
        + stress.split("return parse_expand_toggles(raw)")[1],
        encoding="utf-8",
    )
    report = tmp_path / "probe.xml"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", probe.name, f"--junitxml={report}"],
        cwd=tmp_path,
        env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTEST_ADDOPTS": ""},
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    assert result.returncode == 1, result.stdout + result.stderr
    cases = list(ElementTree.parse(report).iter("testcase"))
    assert len(cases) == 2
    timeout, missing = cases
    assert "WDA timed out tapping General" in timeout.findtext("error", "")
    assert "TinyPY missing" in missing.findtext("failure", "")
