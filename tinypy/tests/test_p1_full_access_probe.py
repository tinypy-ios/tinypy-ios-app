"""Compile and exercise the actual shared Swift Full Access probe code."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_gloss_formatter import swift_tool

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "common/TinyPYFullAccessProbe.swift"


def test_swift_full_access_probe(tmp_path: Path) -> None:
    swift = swift_tool()
    swiftc = Path(swift).with_name("swiftc") if swift else None
    if swiftc is None or not swiftc.is_file():
        swiftc = shutil.which("swiftc")
    if not swiftc:
        pytest.skip("Swift compiler unavailable")

    main = tmp_path / "main.swift"
    main.write_text(
        """\
let prefix = "TinyPY Full Access: "
let request = prefix + "ABCDEFGH4"
let otherRequest = prefix + "234567894"
let probe = TinyPYFullAccessProbe(text: request)!
let other = TinyPYFullAccessProbe(text: otherRequest)!

precondition(probe.token == "ABCDEFGH4" && probe.text == request)
precondition(TinyPYFullAccessProbe(text: "") == nil)
precondition(TinyPYFullAccessProbe(text: prefix) == nil)
precondition(TinyPYFullAccessProbe(text: prefix + "ABCDEFGH5") == nil)
precondition(TinyPYFullAccessProbe(text: prefix + "ABCDEFGI4") == nil)
precondition(TinyPYFullAccessProbe(text: request + " ") == nil)
precondition(probe.answer(fullAccess: true) == ":ABCDEFGH4:1")
precondition(probe.answer(fullAccess: false) == ":ABCDEFGH4:0")
precondition(probe.result(in: request + ":ABCDEFGH4:1") == true)
precondition(probe.result(in: request + ":ABCDEFGH4:0") == false)
precondition(probe.result(in: request) == nil)
precondition(probe.result(in: request + ":ABCDEFGH4:2") == nil)
precondition(probe.result(in: request + other.answer(fullAccess: true)) == nil)
precondition(probe.result(in: otherRequest + other.answer(fullAccess: true)) == nil)
precondition(TinyPYFullAccessProbe(text: request + probe.answer(fullAccess: true)) == nil)

for _ in 0..<64 {
  let generated = TinyPYFullAccessProbe()
  precondition(TinyPYFullAccessProbe(text: generated.text)?.token == generated.token)
}
""",
        encoding="utf-8",
    )
    exe = tmp_path / ("probe_test.exe" if os.name == "nt" else "probe_test")
    compiled = subprocess.run(
        [swiftc, "-swift-version", "6", str(SOURCE), str(main), "-o", str(exe)],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert compiled.returncode == 0, compiled.stderr
    result = subprocess.run(
        [exe], cwd=tmp_path, capture_output=True, encoding="utf-8", check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
