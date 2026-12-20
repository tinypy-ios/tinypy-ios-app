"""The iPhone Duo's keyboard starts its content below the band that takes no touches."""

from pathlib import Path

UI = Path(__file__).resolve().parents[2] / "uipanel"


def test_the_duo_gets_a_top_gap_and_other_phones_do_not() -> None:
    height = (UI / "height.swift").read_text(encoding="utf-8")
    assert "let duoTopGapHeight: CGFloat = 18\n" in height
    assert 'deviceModel == "iPhone19,4" ? duoTopGapHeight : 0' in height
    assert '"SIMULATOR_MODEL_IDENTIFIER"' in height


def test_the_gap_sits_above_the_keyboard_and_menus_follow_it() -> None:
    keyboard = (UI / "VirtualKeyboard.swift").read_text(encoding="utf-8")
    assert "}.frame(height: viewModel.totalHeight)\n      .padding(.top, keyboardTopGap)\n" in (
        keyboard.replace("\r\n", "\n")
    )
    menu = (UI / "ContextMenu.swift").read_text(encoding="utf-8")
    assert "CGPoint(x: 0, y: keyboardTopGap)" in menu
