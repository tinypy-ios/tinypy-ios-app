import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "uipanel/CandidateBar.swift"
CASES = (
    ("6 rows fit", 6, 0, "0,-,-"),
    ("7 rows at top", 7, 0, "0,-,5"),
    ("7 rows at bottom", 7, 40, "1,0,-"),
    ("12 rows at top", 12, 0, "0,-,5"),
    ("12 rows after first Down", 12, 200, "5,0,10"),
    ("12 rows at bottom, Up goes to page 2", 12, 240, "6,5,-"),
    ("partial drag just after the first row", 12, 8, "1,0,5"),
    ("partial drag on row 4, row 5 is first whole", 12, 168, "5,0,10"),
    ("7 loaded rows before append", 7, 40, "1,0,-"),
    ("12 loaded rows after append, same offset", 12, 40, "1,0,5"),
    ("overscroll at bottom is clamped", 12, 275, "6,5,-"),
)
GRID_HEIGHTS = (
    ("375–402 pt portrait", 211, 176),
    ("440 pt and Duo cover portrait", 220, 220),
    ("modern phone landscape", 158, 132),
    ("Duo cover portrait, Gate 11 viewport", 222, 220),
    ("Duo cover landscape, Gate 11 viewport", 176, 176),
    ("legacy phone portrait", 208, 176),
    ("legacy phone landscape", 158.4, 132),
    ("just below five rows", 219.99, 176),
    ("just below one row", 43.99, 0),
    ("view measuring", 0, 0),
)


def swift_tool() -> str | None:
    if sys.platform == "darwin":
        xcrun = shutil.which("xcrun")
        if xcrun:
            result = subprocess.run(
                [xcrun, "--find", "swift"], capture_output=True, text=True, check=False
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
    return shutil.which("swift")


def test_paging_swift(tmp_path):
    swift = swift_tool()
    if swift is None:
        pytest.skip("Swift toolchain unavailable")
    source = SOURCE.read_text(encoding="utf-8")
    pure_function = re.search(r"(?ms)^private func candidatePageRows\(.*?^}", source)
    assert pure_function, "extract the production Swift viewport arithmetic"
    program = tmp_path / "paging.swift"
    cases = "\n".join(f"  ({rows}, {offset}, {rows * 40})," for _, rows, offset, _ in CASES)
    program.write_text(
        "import Foundation\n"
        + pure_function[0]
        + "\nlet cases: [(Int, CGFloat, CGFloat)] = [\n"
        + cases
        + """
]
for (count, offset, height) in cases {
  let page = candidatePageRows(
    offset: offset, contentHeight: height, viewportHeight: 240, rowPitch: 40, rowCount: count)
  print([String(page.first), page.up.map(String.init) ?? "-",
         page.down.map(String.init) ?? "-"].joined(separator: ","))
}
""",
        encoding="utf-8",
    )
    output = subprocess.run([swift, str(program)], capture_output=True, text=True, check=True)
    actual = output.stdout.splitlines()
    assert len(actual) == len(CASES), output.stdout
    for (label, _, _, expected), result in zip(CASES, actual, strict=True):
        assert result == expected, label
        print(f"{label}: {result}")


def test_whole_grid_uses_one_height_for_viewport_and_paging():
    source = SOURCE.read_text(encoding="utf-8")
    row_height = re.search(r"private let expandedRowHeight: CGFloat = (\d+)", source)
    assert row_height
    pitch = int(row_height[1])
    assert pitch == 44
    assert (
        "max(0, (keyboardHeight / expandedRowHeight).rounded(.down)) * expandedRowHeight"
        in source
    )
    assert "let gridHeight = expandedCandidateViewportHeight(keyboardHeight)" in source
    assert "viewportHeight: gridHeight," in source
    assert "width: gridWidth, height: gridHeight," in source
    assert (
        ".frame(width: width, height: expandedRowHeight, alignment: .leading)" in source
    )
    assert "rowPitch: expandedRowHeight, rowCount: rows)" in source
    for label, available, expected in GRID_HEIGHTS:
        visible_rows, leftover = divmod(available, pitch)
        assert visible_rows * pitch == expected, label
        assert 0 <= leftover < pitch, label


def test_whole_grid_swift(tmp_path):
    swift = swift_tool()
    if swift is None:
        pytest.skip("Swift toolchain unavailable")
    source = SOURCE.read_text(encoding="utf-8")
    parts = (
        r"(?m)^private let expandedRowHeight:.*$",
        r"(?ms)^private func expandedCandidateViewportHeight\(.*?^}",
        r"(?ms)^private func candidatePageRows\(.*?^}",
    )
    extracted = [re.search(pattern, source) for pattern in parts]
    assert all(extracted), "extract production Swift height and paging arithmetic"
    heights = ", ".join(str(available) for _, available, _ in GRID_HEIGHTS)
    program = tmp_path / "whole-grid.swift"
    program.write_text(
        "import Foundation\n"
        + "\n".join(match[0] for match in extracted if match)
        + f"\nlet budgets: [CGFloat] = [{heights}]\n"
        + """
for budget in budgets {
  let viewport = expandedCandidateViewportHeight(budget)
  let end = 12 * expandedRowHeight - viewport
  let topPage = candidatePageRows(
    offset: 0, contentHeight: 12 * expandedRowHeight, viewportHeight: viewport,
    rowPitch: expandedRowHeight, rowCount: 12)
  let finalPage = candidatePageRows(
    offset: end, contentHeight: 12 * expandedRowHeight, viewportHeight: viewport,
    rowPitch: expandedRowHeight, rowCount: 12)
  print(Int(viewport), topPage.down ?? -1, finalPage.first, finalPage.down ?? -1)
}
""",
        encoding="utf-8",
    )
    output = subprocess.run(
        [swift, str(program)], capture_output=True, text=True, check=True
    )
    lines = output.stdout.splitlines()
    assert len(lines) == len(GRID_HEIGHTS), output.stdout
    for (label, _, expected), line in zip(GRID_HEIGHTS, lines, strict=True):
        rows = expected // 44
        assert list(map(int, line.split())) == [
            expected,
            rows if rows else -1,
            12 - rows if rows else 0,
            -1,
        ], label
