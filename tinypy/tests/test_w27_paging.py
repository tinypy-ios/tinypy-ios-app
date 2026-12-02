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
