"""Source contracts for the compact candidate strip's trailing edge."""

from pathlib import Path

from test_d1_candidate_action import body

UI = Path(__file__).resolve().parents[2] / "uipanel"


def test_trailing_cell_visibility_uses_measured_bounds():
    bar = (UI / "CandidateBar.swift").read_text(encoding="utf-8")
    geometry = body(bar, "private func stripClipping(")
    strip = body(bar, "private func compactStrip(")
    assert "frames.viewport?.width" in geometry
    assert "cell.maxX > 0 && cell.minX < width" in geometry
    assert "else if cell.maxX > width + epsilon" in geometry
    assert "clipping[index] = .hidden" in geometry
    assert ".init(cells: [index: rect])" in strip
    assert "let clipping = stripClipping(frames)" in body(
        strip, ".onPreferenceChange(CandidateViewport.self)"
    )
    assert ".opacity(clipping == nil ? 1 : 0)" in strip
    assert ".allowsHitTesting(clipping == nil)" in strip
    assert ".accessibilityHidden(clipping != nil)" in strip
    assert "LinearGradient" not in strip
    assert ".mask(" not in strip


def test_overwide_candidate_truncates_within_its_original_scroll_slot():
    bar = (UI / "CandidateBar.swift").read_text(encoding="utf-8")
    geometry = body(bar, "private func stripClipping(")
    strip = body(bar, "private func compactStrip(")
    assert ".frame(maxWidth: index == 0 ? width : nil)" in strip
    assert "cell.width > width + epsilon" in geometry
    assert "let start = max(0, cell.minX)" in geometry
    assert "let visibleWidth = min(width, cell.maxX) - start" in geometry
    overlay = body(strip, ".overlay(alignment: .leading)")
    assert ".truncated(let offset, let width)? = clipping" in overlay
    assert ".truncationMode(.tail)" in overlay
    assert ".frame(width: width)" in overlay
    assert ".padding(.leading, offset)" in overlay
    candidate = (UI / "Candidate.swift").read_text(encoding="utf-8")
    assert ".truncationMode(.tail)" in body(candidate, "private var label:")


def test_compact_strip_keeps_the_scroll_anchor_and_gates_motion_api():
    bar = (UI / "CandidateBar.swift").read_text(encoding="utf-8")
    phase = body(bar, "private struct CandidateStripScrollPhase:")
    strip = body(bar, "private func compactStrip(")
    assert "#available(iOS 18.0, *)" in phase
    assert ".onScrollPhaseChange" in phase
    assert "phase == .interacting || phase == .decelerating" in phase
    assert "stripIsMoving ? nil : clippedStripCells[index]" in strip
    assert "LazyHStack(spacing: candidateGap)" in strip
    assert ".id(batch)" in strip
    change = body(strip, ".onChange(of: [batch, highlighted])")
    assert "proxy.scrollTo(" in change
    assert "anchor: newHighlighted == candidates.count - 1 ? .leading : .trailing" in change
