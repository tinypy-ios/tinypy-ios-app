import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_a_key_without_a_long_press_keeps_its_tap() -> None:
    """Lifecycle job of e2e 47019766083, attempts 1 and 3: a tap on the next-candidate-page
    arrow did nothing. The 0.3 s long-press timer marked the press as a long press, the arrow
    has no long-press action, and the release was then dropped."""
    modifier = (ROOT / "uipanel" / "KeyModifier.swift").read_text(encoding="utf-8")
    timer = modifier[modifier.index("private func onTimer") :]
    timer = timer[: timer.index("private func onTouchStart")]

    guard = timer.index(
        "if longPressItems.isEmpty && action.onLongPress == nil && action.onSlide == nil {"
    )
    assert guard < timer.index("didTriggerLongPress = true")
    assert guard < timer.index("cancelOrderedKeyPress()")


def test_candidate_rows_do_not_share_scroll_ids_with_candidates() -> None:
    """Every candidate in the grid has the revision number as its id; a row id of the same
    number would give the page arrows two scroll targets."""
    bar = (ROOT / "uipanel" / "CandidateBar.swift").read_text(encoding="utf-8")

    assert ".id(revision)" in bar
    assert ".id(row)" not in bar
    targets = re.findall(r"proxy\.scrollTo\(\s*([^,\n]+),\s*anchor: \.top\)", bar)
    assert len(targets) == 3
    assert all(target.startswith("candidateRowID(") for target in targets)
