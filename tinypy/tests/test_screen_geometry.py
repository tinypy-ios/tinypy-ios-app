"""Host-side checks for the screen scenario's landscape geometry helpers."""

import sys
from pathlib import Path
from string import ascii_lowercase
from xml.etree import ElementTree

import pytest

from appium.tinypy.screen_geometry import (
    layout_problems,
    overlap,
    screen_orientation,
    screen_size,
    tiny_key_frames,
)

ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")


def landscape_source(*, extra: str = "", window: tuple[int, int] = (844, 390)) -> str:
    # iPhone 17e on its side: the 204 pt keyboard view sits 20 pt above the screen's lower
    # edge (y 166) in a 224 pt system container; letter rows are 40 pt apart.
    keys = []
    for row, letters in enumerate(ROWS):
        for column, letter in enumerate(letters):
            keys.append(
                f'<XCUIElementTypeStaticText name="TinyPYKey-{letter}" visible="true" '
                f'x="{30 + column * 84}" y="{53 + row * 40}" width="15" height="26"/>'
            )
    width, height = window
    return f"""<AppiumAUT>
  <XCUIElementTypeApplication name="TinyPY" visible="true" x="0" y="0"
      width="{width}" height="{height}">
    <XCUIElementTypeWindow visible="true" x="0" y="0" width="{width}" height="{height}">
      <XCUIElementTypeOther visible="true" x="0" y="166" width="{width}" height="224">
        <XCUIElementTypeOther visible="true" x="0" y="166" width="{width}" height="204">
          <XCUIElementTypeOther visible="true" x="0" y="0" width="{width}" height="204">
            {"".join(keys)}{extra}
          </XCUIElementTypeOther>
        </XCUIElementTypeOther>
      </XCUIElementTypeOther>
    </XCUIElementTypeWindow>
  </XCUIElementTypeApplication>
</AppiumAUT>"""


def test_window_size_and_orientation() -> None:
    landscape = ElementTree.fromstring(landscape_source())
    assert screen_size(landscape) == (844, 390)
    assert screen_orientation(landscape) == "LANDSCAPE"
    portrait = ElementTree.fromstring(landscape_source(window=(390, 844)))
    assert screen_orientation(portrait) == "PORTRAIT"
    assert screen_orientation(ElementTree.fromstring("<AppiumAUT/>")) is None


def test_tiny_key_frames_are_in_screen_points() -> None:
    frames = tiny_key_frames(ElementTree.fromstring(landscape_source()))
    assert set(frames) == {f"TinyPYKey-{letter}" for letter in ascii_lowercase}
    # Local extension frames plus the first positioned ancestor (0, 166).
    assert frames["TinyPYKey-q"] == (30, 219, 15, 26)
    assert frames["TinyPYKey-m"] == (30 + 6 * 84, 299, 15, 26)
    assert layout_problems(frames, 844, 390) == []


def test_layout_problems_name_off_screen_and_overlapping_keys() -> None:
    extra = (
        '<XCUIElementTypeImage name="TinyPYKey-Return" visible="true" '
        'x="835" y="165" width="30" height="20"/>'
        '<XCUIElementTypeStaticText name="TinyPYKey-Lang" visible="true" '
        'x="35" y="50" width="20" height="25"/>'
    )
    frames = tiny_key_frames(ElementTree.fromstring(landscape_source(extra=extra)))
    problems = layout_problems(frames, 844, 390)
    assert len(problems) == 2
    assert problems[0].startswith(
        "TinyPYKey-Return at 835,331 30x20 leaves the 844x390"
    )
    assert (
        problems[1].startswith("TinyPYKey-Lang")
        and "overlaps TinyPYKey-q" in problems[1]
    )


def test_touching_rounded_frames_do_not_count_as_overlap() -> None:
    assert not overlap((0, 0, 40, 30), (39, 0, 40, 30))
    assert not overlap((0, 0, 40, 30), (0, 29, 40, 30))
    assert overlap((0, 0, 40, 30), (35, 10, 40, 30))


def test_compose_sheets_reads_the_landscape_folder(tmp_path: Path) -> None:
    pytest.importorskip("PIL")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "appium" / "tinypy"))
    try:
        import compose_sheets
    finally:
        sys.path.pop(0)
    for appearance in ("landscape", "light", "dark", "sideways"):
        folder = tmp_path / "iPhone 17e" / appearance
        folder.mkdir(parents=True)
        (folder / "tinypy-idle.png").write_bytes(b"")
    folders = compose_sheets.capture_folders(tmp_path)
    assert [folder.name for folder in folders] == ["light", "dark", "landscape"]
    assert compose_sheets.PORTRAIT_STATES == ("idle", "composing", "123", "symbols")
    assert set(compose_sheets.LANDSCAPE_STATES) <= set(compose_sheets.STATES)
