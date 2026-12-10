"""Landscape phone geometry (gate review round 6, M3).

Measured on the iOS 27 simulators in audits/round-6/evidence/simulator-55dda31: Apple's
Simplified Pinyin keyboard on its side is the same on iPhone 17e, 17 and 18 Pro Max, while
TinyPY drew its portrait bar and rows there (247 / 247 / 256 pt tall) because the extension's
screen bounds stayed portrait. These tests pin the rule that replaces it.
"""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PANEL = ROOT / "uipanel"

# Screen points, from the paired idle PNGs (3 px per point). Background top and the four
# keycap tops are screen y; the system keeps 20 pt below a keyboard view in landscape, and the
# grey background starts a third of a point (one pixel of edge) below the view's top.
SYSTEM_BOTTOM = 20
EDGE = 1 / 3
APPLE_CAP_HEIGHT = 32
APPLE = {
    # device: (screen height, background top, keycap tops, portrait width, landscape view width)
    "iPhone 17e": (390, 166.33, (216, 256, 296, 336), 390, 694),
    "iPhone 17": (402, 178.33, (228, 268, 308, 348), 402, 724),
    "iPhone 18 Pro Max": (440, 216.33, (266, 306, 346, 386), 440, 722),
}
# What TinyPY drew before, same captures: background top per device.
BEFORE_TOP = {"iPhone 17e": 123.33, "iPhone 17": 135.33, "iPhone 18 Pro Max": 164.33}


def source(name: str) -> str:
    return (PANEL / name).read_text(encoding="utf-8")


def constant(text: str, name: str) -> float:
    match = re.search(rf"\blet {name}: CGFloat = ([0-9.]+)\n", text)
    assert match, f"{name} is not a CGFloat constant"
    return float(match[1])


def function(text: str, start: str) -> str:
    body = text[text.index(start) :]
    return body[: body.index("\n}\n") + 3]


@pytest.fixture(scope="module")
def metrics() -> dict[str, float]:
    height = source("height.swift")
    ui = source("ui.swift")
    return {
        "bar": constant(height, "phoneLandscapeBarHeight"),
        "row": constant(height, "phoneLandscapeRowHeight"),
        "trim": constant(height, "phoneLandscapeBottomTrim"),
        "row_gap": constant(ui, "rowGap"),
        "column_gap": constant(ui, "columnGap"),
        "side_inset": constant(ui, "phoneLandscapeKeySideInset"),
    }


def test_landscape_rows_land_on_apples_rows(metrics: dict[str, float]) -> None:
    total = metrics["bar"] + 4 * metrics["row"] - metrics["trim"]
    assert total == 204
    cap_height = metrics["row"] - metrics["row_gap"]
    assert cap_height == APPLE_CAP_HEIGHT
    for device, (screen, apple_top, apple_caps, _, _) in APPLE.items():
        view_top = screen - SYSTEM_BOTTOM - total
        assert abs(view_top + EDGE - apple_top) <= 0.1, device
        # The old drawing sat 43 pt (17e, 17) and 52 pt (18 Pro Max) higher.
        assert round(apple_top - BEFORE_TOP[device]) in (43, 52), device
        caps = [
            view_top + metrics["bar"] + index * metrics["row"] + metrics["row_gap"] / 2
            for index in range(4)
        ]
        assert caps == list(apple_caps), device
        # The last cap ends inside the view; only its lower margin is trimmed.
        assert caps[-1] + cap_height <= view_top + total


def test_height_swift_uses_the_landscape_rule() -> None:
    height = source("height.swift")
    total = function(height, "func getDefaultTotalHeight()")
    landscape = total[total.index("case .landscape:") : total.index("case .floating:")]
    assert (
        "if usesModernPhoneKeycapStyle {\n"
        "      return phoneLandscapeBarHeight + 4 * phoneLandscapeRowHeight"
        " - phoneLandscapeBottomTrim\n"
    ) in landscape
    # Phones before iOS 26 and iPads keep their heights.
    assert "return 198" in landscape and "return 420" in landscape

    bar = function(height, "func getBarHeight(")
    assert bar.index("usesModernPhoneLayout") < bar.index("usesModernPhoneLandscapeLayout")
    assert "return phoneLandscapeBarHeight" in bar and "return totalHeight * 0.2" in bar

    row = function(height, "func getKeyRowHeight(")
    assert "if usesModernPhoneLandscapeLayout && rowCount == 4 {" in row
    assert "return phoneLandscapeRowHeight" in row

    flag = function(height, "var usesModernPhoneLandscapeLayout: Bool")
    assert "usesModernPhoneKeycapStyle && getKeyboardState() == .landscape" in flag


def test_portrait_numbers_are_untouched() -> None:
    height = source("height.swift")
    assert constant(height, "modernPhoneBarHeight") == 36
    assert "private var modernPhoneRowHeight: CGFloat { usesWidePhoneLayout ? 56 : 54 }" in height
    portrait = function(height, "func getDefaultTotalHeight()")
    portrait = portrait[portrait.index("case .portrait:") : portrait.index("case .landscape:")]
    assert "let bottomTrim: CGFloat = usesWidePhoneLayout ? 4 : 5" in portrait
    assert "return modernPhoneBarHeight + 4 * modernPhoneRowHeight - bottomTrim" in portrait
    layout = function(height, "var usesModernPhoneLayout: Bool")
    assert "getKeyboardState() == .portrait" in layout
    ui = source("ui.swift")
    assert constant(ui, "modernPhoneKeySideInset") == 3.5
    assert constant(ui, "modernPhoneKeyRowGap") == 11


def test_orientation_comes_from_the_keyboard_width() -> None:
    height = source("height.swift")
    assert "private var keyboardWidth: CGFloat = 0" in height
    assert "keyboardWidth = width" in function(height, "func setFloating(")
    state = function(height, "func getKeyboardState()")
    rule = (
        "if UIDevice.current.userInterfaceIdiom == .phone && keyboardWidth > 0 {\n"
        "    return keyboardWidth > min(screen.width, screen.height) + 1"
        " ? .landscape : .portrait\n"
    )
    assert rule in state
    # Floating first, then the phone rule, then the screen bounds for iPads and the first
    # layout.
    assert state.index("isFloating") < state.index(rule) < state.index("screen.width <")
    # The view model stores the width before it asks for the height.
    panel = source("VirtualKeyboard.swift")
    update = function(panel, "private func updateSize(")
    assert update.index("setFloating(width)") < update.index("getDefaultTotalHeight()")

    def landscape(keyboard_width: float, short_side: float) -> bool:
        return keyboard_width > short_side + 1

    for device, (_, _, _, portrait_width, landscape_width) in APPLE.items():
        assert landscape(landscape_width, portrait_width), device
        assert not landscape(portrait_width, portrait_width), device


def test_what_sits_in_the_landscape_height_fits(metrics: dict[str, float]) -> None:
    total = metrics["bar"] + 4 * metrics["row"] - metrics["trim"]
    keyboard = total - metrics["bar"]
    cap = metrics["row"] - metrics["row_gap"]

    # A candidate with its gloss line is designed for a 36 pt cell; Apple's strip is taller,
    # so the gloss line adds nothing to the keyboard's height. With a preedit line above
    # (11 pt in the compact strip) the cell is within a point of that design.
    candidate = source("Candidate.swift")
    design = constant(candidate, "candidateGlossDesignHeight")
    assert design <= metrics["bar"]
    assert metrics["bar"] - 11 >= design - 1
    assert "let scale = min(1, height / candidateGlossDesignHeight)" in candidate

    # The strip remains above the scrollable grid. Preedit uses part of the same bar;
    # the four controls beside the grid still fill the measured key area.
    bar = source("CandidateBar.swift")
    assert "let stripHeight = hasAuxPreedit ? barHeight - preeditHeight : barHeight" in bar
    assert "height: keyboardHeight, first: widths.count" in bar
    assert "keyHeight: keyboardHeight / 4" in bar
    assert "rowPitch: expandedRowHeight, rowCount: rows" in bar
    for preedit in (0, 11, metrics["bar"] * 0.32):
        assert preedit + (metrics["bar"] - preedit) + keyboard == pytest.approx(total)
    assert metrics["bar"] + 4 * (keyboard / 4) == total

    # 123 and #+= have four rows like the letters, so they use the same 40 pt rows.
    layout = (ROOT / "tinypy" / "layout" / "qwerty.json").read_text(encoding="utf-8")
    layers = {layer["id"]: layer["rows"] for layer in json.loads(layout)["layers"]}
    assert {name: len(rows) for name, rows in layers.items()} == {
        "default": 4,
        "shift": 4,
        "numpad": 4,
        "symbol": 4,
    }

    # The key preview above the top row stays inside the keyboard view (Bubble.swift:
    # h = 2 * height + 1.5 * rowGap - shadowRadius, drawn up from the cap's lower edge).
    bubble = source("Bubble.swift")
    assert "let h = 2 * height + 1.5 * rowGap - shadowRadius" in bubble
    shadow = constant(bubble, "shadowRadius")
    first_cap_bottom = metrics["bar"] + metrics["row_gap"] / 2 + cap
    assert first_cap_bottom - (2 * cap + 1.5 * metrics["row_gap"] - shadow) >= 0

    # The Full Access notice is a 48 pt toast at the top of the keyboard view.
    assert ".frame(minHeight: 48)" in source("Toast.swift")
    assert total >= 48 + metrics["row"]


def test_landscape_keys_keep_apples_widths(metrics: dict[str, float]) -> None:
    keyboard = source("Keyboard.swift")
    assert "let landscapePhone = usesModernPhoneLandscapeLayout" in keyboard
    assert "let landscapeInset = landscapePhone ? phoneLandscapeKeySideInset : 0" in keyboard
    assert (
        "let sideInset = usesModernPhoneLayout ? modernPhoneKeySideInset : landscapeInset"
        in keyboard
    )
    assert (
        "let hasNarrowEndKeys = (usesModernPhoneLayout || landscapePhone) && letterLayer"
        in keyboard
    )
    # Apple's outer keycaps start 4.33 pt inside the view on all three phones.
    assert metrics["side_inset"] + metrics["column_gap"] / 2 == pytest.approx(4.33)

    bar = source("CandidateBar.swift")
    assert "let compactPreedit = usesModernPhoneKeycapStyle" in bar
    assert constant(bar, "expandWidth") == 44
    assert constant(bar, "stripTrailingGap") == 4
    assert "HStack(spacing: stripTrailingGap)" in bar
    assert ".font(.system(size: 17, weight: .medium))" in bar
    assert "let stripInset = usesModernPhoneLayout ? modernPhoneKeySideInset + 3 : columnGap / 2" in bar


def test_space_legend_fits_with_the_voice_key_at_narrow_phone_widths() -> None:
    layout = (ROOT / "tinypy/layout/qwerty.json").read_text(encoding="utf-8")
    default = next(layer for layer in json.loads(layout)["layers"] if layer["id"] == "default")
    keys = default["rows"][-1]["keys"]
    space = next(key for key in keys if key["type"] == "space")
    fraction = float(space["flex"]) / sum(float(key.get("flex", 1)) for key in keys)
    keyboard = source("Keyboard.swift")
    assert "min(keyWidth * 0.25, 44)" in keyboard and "width: keyWidth - voiceWidth" in keyboard
    assert ".minimumScaleFactor(0.5)" in source("Key.swift")
    ui = source("ui.swift")
    for width in (320, 375, 390, 402, 430):
        slot = (width - 2 * constant(ui, "modernPhoneKeySideInset")) * fraction
        face = slot - min(slot * 0.25, 44) - constant(ui, "modernPhoneKeyColumnGap")
        # Even budgeting a full em per character at the minimum scale fits both legends.
        assert face >= max(map(len, ("TinyPY English", "TinyPY 拼音"))) * 15 * 0.5
