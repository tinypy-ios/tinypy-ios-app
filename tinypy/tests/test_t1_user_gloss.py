"""Compile the app's Foundation-only personal gloss code on a Swift host."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_gloss_formatter import swift_tool

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "src/UserGlossImport.swift"


@pytest.fixture(scope="module")
def run_swift(tmp_path_factory):
    swift = swift_tool()
    swiftc = Path(swift).with_name("swiftc") if swift else None
    if swiftc is None or not swiftc.is_file():
        swiftc = shutil.which("swiftc")
    if not swiftc:
        pytest.skip("Swift compiler unavailable")
    folder = tmp_path_factory.mktemp("t1-swift")
    main = folder / "main.swift"
    exe = folder / ("gloss_test.exe" if os.name == "nt" else "gloss_test")

    def run(body):
        main.write_text(
            "import Foundation\n"
            "func check(_ ok: @autoclosure () -> Bool, _ message: String) {\n"
            "  guard ok() else { print(message); exit(1) }\n"
            "}\n"
            + body,
            encoding="utf-8",
        )
        compile_result = subprocess.run(
            [swiftc, "-swift-version", "6", str(SOURCE), str(main), "-o", str(exe)],
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        assert compile_result.returncode == 0, compile_result.stderr
        result = subprocess.run([exe], cwd=folder, capture_output=True, encoding="utf-8", check=False)
        assert result.returncode == 0, result.stdout + result.stderr

    return run


def test_swift_merge_and_tsv_bytes(run_swift):
    run_swift(r'''
var current = UserGlossTable(Data((
  "# local note\n保留\t*\tkeep\n行\t*\told wildcard\n行\tHANG\tline\n"
  + "en\tHello\t旧释义\n"
).utf8))
var input = Data((
  "\u{FEFF}行\t xing \tto go\r\n行\t*\told import\r\n"
  + "重庆\t CHONG   QING \tChongqing\r\n"
  + "EN\tHello\t新释义\r\nen\thello\t你好\r\n行\t*\tnew wildcard\r\n"
  + "隐\t*\t\r\n# ignored\r\n\r\nmissing tabs\r\nextra\t*\tfield\tbad\r\n"
).utf8)
input.append(contentsOf: [0xff, 0x0a])
let source = UserGlossTable(input, preservingOtherLines: false)
let result = current.merge(source)
check(result == UserGlossImportResult(imported: 6, replaced: 2, skipped: 5), "bad counts")
check(source.invalidUTF8, "invalid UTF-8 was not detected")
let expected = "# local note\n保留\t*\tkeep\n行\thang\tline\n行\txing\tto go\n"
  + "重庆\tchong_qing\tChongqing\nen\tHello\t新释义\nen\thello\t你好\n"
  + "行\t*\tnew wildcard\n隐\t*\t\n"
check(current.data == Data(expected.utf8), "wrong order, fields or UTF-8/LF bytes")
check(UserGlossTable(current.data).entries == current.entries, "round-trip changed entries")
check(UserGlossTable(Data("\n\n".utf8)).skipped == 2, "wrong physical line count")
check(UserGlossTable(Data("en\thi\t你好".utf8)).entries.count == 1, "lost final line")
''')


def test_swift_reading_normalisation(run_swift):
    run_swift(r'''
let samples = [("", "*"), (" \t ", "*"), ("*", "*"), (" XING ", "xing"),
  ("CHONG\t  QING", "chong_qing"), ("chong_qing", "chong_qing"), ("LV SE", "lv_se")]
for (input, wanted) in samples {
  let parsed = UserGlossTable(Data("词\t\(wanted)\tgloss\n".utf8))
  check(UserGlossTable.editorReading(input) == parsed.entries.first?.reading,
    "editor and parser disagree on \(input.debugDescription)")
}
for input in ["hello", "zhong1", "chóng qìng", "重庆", "xing!", "_xing", "xing__hang", "x*"] {
  check(UserGlossTable.editorReading(input) == nil, "accepted invalid reading \(input)")
}
''')


def test_swift_import_limits_apply_to_merged_table(run_swift):
    run_swift(r'''
check(UserGlossTable.maxEntries == 5_000, "unexpected entry limit")
check(UserGlossTable.maxBytes == 256 * 1024, "unexpected byte limit")
var existing = UserGlossTable(Data((0..<UserGlossTable.maxEntries).map {
  "词\($0)\t*\told\n"
}.joined().utf8))
let duplicates = String(repeating: "词0\t*\tnew\n", count: UserGlossTable.maxEntries + 1)
_ = existing.merge(UserGlossTable(Data(duplicates.utf8), preservingOtherLines: false))
check(existing.dataForImport != nil, "exact entry limit or duplicate input refused")
_ = existing.merge(UserGlossTable(Data("额外\t*\textra\n".utf8)))
check(existing.dataForImport == nil, "allowed more than the entry limit")

let overhead = "词\t*\t\n".utf8.count
let gloss = String(repeating: "x", count: UserGlossTable.maxBytes - overhead)
let exact = UserGlossTable(Data("词\t*\t\(gloss)\n".utf8))
check(exact.data.count == UserGlossTable.maxBytes, "bad byte-limit fixture")
check(exact.dataForImport?.count == UserGlossTable.maxBytes, "exact byte limit refused")
var tooBig = UserGlossTable(Data("# existing comment\n".utf8))
_ = tooBig.merge(exact)
check(tooBig.dataForImport == nil, "ignored stored comment bytes above the limit")
''')


def test_swift_read_failures_are_not_empty_tables(run_swift):
    run_swift(r'''
let folder = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
let missing = folder.appendingPathComponent("no-directory/no-table.tsv")
let empty = try UserGlossTable.readStored(at: missing)
check(empty.entries.isEmpty, "missing table did not start empty")

do {
  _ = try UserGlossTable.readStored(at: folder)
  check(false, "directory looked like an empty table")
} catch {}

let corrupt = folder.appendingPathComponent("corrupt.tsv")
try Data([0xff]).write(to: corrupt)
do {
  _ = try UserGlossTable.readStored(at: corrupt)
  check(false, "invalid UTF-8 looked like an empty table")
} catch let error as CocoaError {
  check(error.code == .fileReadInapplicableStringEncoding, "wrong invalid UTF-8 error")
}
''')
