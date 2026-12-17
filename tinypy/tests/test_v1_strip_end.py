"""Source contracts for the compact candidate strip's trailing edge."""

from pathlib import Path

from test_d1_candidate_action import body

UI = Path(__file__).resolve().parents[2] / "uipanel"


def test_trailing_cell_visibility_uses_measured_bounds():
    bar = (UI / "CandidateBar.swift").read_text(encoding="utf-8")
    strip = body(bar, "private func compactStrip(")
    assert ".init(cells: [index: rect])" in strip
    assert "cell.minX < -0.001 || cell.maxX > width + 0.001" in strip
    assert "partialCells.contains(index) || cellWidth > width" in strip
    assert ".opacity(hidden ? 0 : 1)" in strip
    assert ".allowsHitTesting(!hidden)" in strip
    assert ".accessibilityHidden(hidden)" in strip
    assert "LinearGradient" not in strip and ".mask(" not in strip


def test_first_overflow_starts_the_grid_at_its_original_index():
    bar = (UI / "CandidateBar.swift").read_text(encoding="utf-8")
    fit = body(bar, "private func firstStripWidths(")
    assert fit.index("guard cell.minimum <= remaining else { break }") < fit.index("widths.append")
    assert "remaining -= width + candidateGap" in fit
    assert "expanded ? widths.count : candidates.count" in bar
    assert "first: widths.count, columns: columns" in bar
    grid = body(bar, "private func expandedGrid(")
    assert "let index = first + row * columns + column" in grid
    assert "candidate: candidates[index], inputContext: inputContext, revision: revision" in grid
    assert "index: index, highlighted: highlighted, height: expandedRowHeight" in grid
    assert "private let expandedRowHeight: CGFloat = 44" in bar
    candidate = (UI / "Candidate.swift").read_text(encoding="utf-8")
    assert "ceil(gloss * candidateGlossMinimumScale)" in candidate
    assert "truncateExpandedGloss(raw, width: width)" in candidate
    assert "options: .byWords" in bar and 'return trimmed + "…"' in bar


def test_compact_strip_keeps_its_scroll_anchor_and_native_scrolling():
    bar = (UI / "CandidateBar.swift").read_text(encoding="utf-8")
    strip = body(bar, "private func compactStrip(")
    assert "ScrollView(.horizontal)" in strip and "LazyHStack(spacing: candidateGap)" in strip
    assert ".id(batch)" in strip
    change = body(strip, ".onChange(of: [batch, highlighted])")
    assert "guard !expanded else { return }" in change
    assert "proxy.scrollTo(" in change
    assert "anchor: newHighlighted == candidates.count - 1 ? .leading : .trailing" in change
