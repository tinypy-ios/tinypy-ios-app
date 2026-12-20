"""Expanded candidate packing on the Duo cover and narrower phones."""

import math
import subprocess
from pathlib import Path

import pytest
from test_w27_paging import swift_tool

UI = Path(__file__).resolve().parents[2] / "uipanel"
BAR = (UI / "CandidateBar.swift").read_text(encoding="utf-8")
CELL = (UI / "Candidate.swift").read_text(encoding="utf-8")


def test_expanded_grid_uses_original_indices_and_fixed_row_pitch():
    assert "candidates.dropFirst(widths.count)" in BAR
    assert "for index in entries.indices" in BAR
    assert "ExpandedCell(index: index, span: span)" in BAR
    assert "let index = cell.index" in BAR
    assert "cellWidth: cellWidth * CGFloat(cell.span)" in BAR
    assert "let gridContentHeight = CGFloat(rows) * expandedRowHeight" in BAR
    assert "geometry.contentSize" not in BAR
    assert "let rows = slots.count / columns" in BAR
    assert "candidateRowID(row)" in BAR


def test_duo_gap_does_not_change_grid_width_or_row_pitch():
    height = (UI / "height.swift").read_text(encoding="utf-8")
    assert "let duoTopGapHeight: CGFloat = 18" in height
    assert 'deviceModel == "iPhone19,4" ? duoTopGapHeight : 0' in height
    assert "let gridWidth = width - actionWidth - tabWidth" in BAR
    assert "private let expandedRowHeight: CGFloat = 44" in BAR
    assert "keyboardTopGap" not in BAR


def test_expanded_overflow_preserves_both_lines():
    expanded = CELL.split("private var label: some View")[1].split("} else if comment")[
        0
    ]
    assert "ceil(max(text, gloss))" in CELL
    assert "Text(verbatim: candidate.text)" in expanded
    assert "Text(attributedGloss(candidate.comment))" in expanded
    assert "candidateGlossColor(colorScheme)" in expanded
    assert ".fixedSize(horizontal: true" in expanded
    assert "ScrollView(.horizontal," in expanded
    assert 'Image(systemName: "arrow.left.and.right")' in expanded
    assert "comment != candidate.comment" in expanded
    assert ".truncationMode" not in expanded


@pytest.mark.parametrize(
    "screen, tabs, expected",
    [
        (466, False, [1, 2, 2, 3, 4]),
        (466, True, [1, 1, 2, 2, 3]),
        (678, False, [1, 1, 1, 2, 4]),
        (375, False, [1, 1, 2, 2, 3]),
        (320, True, [2, 2, 2, 3, 3]),
    ],
)
def test_cover_landscape_and_tabs(screen, tabs, expected):
    action = min(screen / 5, screen - 384) if screen >= 430 else screen / 5
    width = (screen - action) * (5 / 6 if tabs else 1)
    cols = 4 if width >= 384 else 3
    unit = width / cols
    # 20 pt hanzi, a wide gloss, nine hanzi and a very long custom definition.
    widths = [60, 80, 110, 180, 600]
    spans = [min(cols, math.ceil((w + 20) / unit)) for w in widths]
    assert spans == expected
    assert all(w + 20 <= span * unit or span == cols for w, span in zip(widths, spans))


def test_swift_expanded_grid_slots(tmp_path):
    swift = swift_tool()
    if not swift:
        pytest.skip("Swift toolchain unavailable")
    budget = BAR.split("// ExpandedGlossTruncation start")[1].split(
        "func truncateExpandedGloss"
    )[0]
    logic = BAR.split("// ExpandedGridSlots start")[1].split(
        "// ExpandedGridSlots end"
    )[0]
    width = CELL.split("private let expandedTextSize")[1].split(
        "private func expandedGloss"
    )[0]
    script = tmp_path / "slots.swift"
    script.write_text(
        "import Foundation\n"
        + budget
        + """
struct CandidateEntry {
  let text: String
  let comment: String
  init(_ word: String, _ gloss: String = "") { text = word; comment = gloss }
}
let candidateCommentFontSize: CGFloat = 11
func getTextWidth(_ value: String, _ size: CGFloat) -> CGFloat {
  size == 20 ? CGFloat(value.count) * size : CGFloat(value.count) * 5
}
private let expandedTextSize"""
        + width
        + logic
        + """
let entries = [
  CandidateEntry("strip"), CandidateEntry("苹果手机"), CandidateEntry("苹果公司"),
  CandidateEntry("苹果"), CandidateEntry("苹果", String(repeating: "m", count: 35)),
  CandidateEntry(String(repeating: "果", count: 25)),
  CandidateEntry("果", String(repeating: "m", count: 130))
]
func verify(_ width: CGFloat, _ columns: Int, _ spans: [Int], _ positions: [Int]) {
  let slots = expandedGridSlots(
    entries.dropFirst(), width: width, columns: columns, measure: expandedCandidateWidth)
  let cells = slots.compactMap { $0 }
  precondition(cells.map { $0.index } == Array(1...6))
  precondition(cells.map { $0.span } == spans)
  precondition(slots.indices.filter { slots[$0] != nil } == positions)
  precondition(slots.count.isMultiple(of: columns))
}
verify(384, 4, [2, 2, 1, 3, 4, 4], [0, 2, 4, 5, 8, 12])
verify(300, 3, [1, 1, 1, 2, 3, 3], [0, 1, 2, 3, 6, 9])
verify(542.4, 4, [1, 1, 1, 2, 4, 4], [0, 1, 2, 4, 8, 12])
for (required, span) in [(76.0, 1), (76.1, 2), (172, 2), (172.1, 3), (999, 4)] {
  let slots = expandedGridSlots(entries.prefix(1), width: 384, columns: 4) { _ in
    CGFloat(required)
  }
  precondition(slots[0]?.span == span)
}
precondition(expandedGridSlots([], width: 384, columns: 4) { _ in 80 }.isEmpty)
""",
        encoding="utf-8",
    )
    subprocess.run([swift, str(script)], check=True, timeout=60)
