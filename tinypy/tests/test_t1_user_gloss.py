"""Compile the app's Foundation-only personal gloss code on a Swift host."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_gloss_formatter import swift_tool
from test_o1_user_gloss import USER_FILE, assert_indexed_parity, large_gloss_table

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

    def run(body, *args):
        main.write_text(
            "import Foundation\n"
            "func check(_ ok: @autoclosure () -> Bool, _ message: String) {\n"
            "  guard ok() else { print(message); exit(1) }\n"
            "}\n" + body,
            encoding="utf-8",
        )
        compile_result = subprocess.run(
            [swiftc, "-swift-version", "6", str(SOURCE), str(main), "-o", str(exe)],
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        assert compile_result.returncode == 0, compile_result.stderr
        result = subprocess.run(
            [exe, *args], cwd=folder, capture_output=True, encoding="utf-8", check=False
        )
        assert result.returncode == 0, result.stdout + result.stderr

    return run


def test_swift_merge_and_tsv_bytes(run_swift):
    run_swift(r"""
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
check(!result.limited && result.overLimit == 0 && !result.inputTruncated, "unexpected limit flag")
check(result.message == "导入 6 条，其中替换 2 条，跳过 5 行（空行、注释或格式不对）", "unexpected message: \(result.message)")
check(source.invalidUTF8, "invalid UTF-8 was not detected")
let expected = "# local note\n保留\t*\tkeep\n行\thang\tline\n行\txing\tto go\n"
  + "重庆\tchong_qing\tChongqing\nen\tHello\t新释义\nen\thello\t你好\n"
  + "行\t*\tnew wildcard\n隐\t*\t\n"
check(current.data == Data(expected.utf8), "wrong order, fields or UTF-8/LF bytes")
check(UserGlossTable(current.data).entries == current.entries, "round-trip changed entries")
check(UserGlossTable(Data("\n\n".utf8)).skipped == 2, "wrong physical line count")
check(UserGlossTable(Data("en\thi\t你好".utf8)).entries.count == 1, "lost final line")
""")


def test_swift_reading_normalisation(run_swift):
    run_swift(r"""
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
""")


def test_swift_import_limits_apply_to_merged_table(run_swift):
    run_swift(r"""
check(UserGlossTable.maxEntries == 20_000, "unexpected entry limit")
check(UserGlossTable.maxBytes == 1024 * 1024, "unexpected byte limit")
var existing = UserGlossTable(Data((0..<UserGlossTable.maxEntries).map {
  "词\($0)\t*\told\n"
}.joined().utf8))
let duplicates = String(repeating: "词0\t*\tnew\n", count: UserGlossTable.maxEntries + 1)
_ = existing.merge(UserGlossTable(Data(duplicates.utf8), preservingOtherLines: false))
check(existing.dataForImport != nil, "exact entry limit or duplicate input refused")
let overflow = existing.merge(UserGlossTable(Data("额外\t*\textra\n".utf8)))
check(
  overflow == UserGlossImportResult(imported: 0, replaced: 0, skipped: 0, overLimit: 1)
    && overflow.limited,
  "allowed more than the entry limit"
)
check(
  overflow.message == "导入 0 条；超出上限没导入 1 条",
  "wrong overflow message: \(overflow.message)"
)
check(existing.entries.count == UserGlossTable.maxEntries, "lost existing glosses")

let mixedExisting = existing.merge(
  UserGlossTable(
    Data("词0\t*\trep0\n词1\t*\trep1\n额外2\t*\textra2\n".utf8),
    preservingOtherLines: false
  )
)
check(
  mixedExisting == UserGlossImportResult(imported: 2, replaced: 2, skipped: 0, overLimit: 1)
    && mixedExisting.limited,
  "wrong counts when replacing inside a full table"
)
check(
  mixedExisting.message == "导入 2 条，其中替换 2 条；超出上限没导入 1 条",
  "wrong mixed-full message: \(mixedExisting.message)"
)

var nearFull = UserGlossTable(Data((0..<(UserGlossTable.maxEntries - 2)).map {
  "旧\($0)\t*\told\n"
}.joined().utf8))
let nearFullSource = UserGlossTable(
  Data("旧0\t*\tupdated\n新0\t*\ta\n新1\t*\tb\n新2\t*\tc\n新3\t*\td\nbad row\n".utf8),
  preservingOtherLines: false
)
let nearFullResult = nearFull.merge(nearFullSource)
check(
  nearFullResult == UserGlossImportResult(imported: 3, replaced: 1, skipped: 1, overLimit: 2)
    && nearFullResult.limited,
  "wrong counts merging into near-full table"
)
check(
  nearFullResult.message == "导入 3 条，其中替换 1 条，跳过 1 行（空行、注释或格式不对）；超出上限没导入 2 条",
  "wrong near-full message: \(nearFullResult.message)"
)

let overhead = "词\t*\t\n".utf8.count
let gloss = String(repeating: "x", count: UserGlossTable.maxBytes - overhead)
let exact = UserGlossTable(Data("词\t*\t\(gloss)\n".utf8))
check(exact.data.count == UserGlossTable.maxBytes, "bad byte-limit fixture")
check(exact.dataForImport?.count == UserGlossTable.maxBytes, "exact byte limit refused")
var tooBig = UserGlossTable(Data("# existing comment\n".utf8))
let tooBigResult = tooBig.merge(exact)
check(
  tooBigResult == UserGlossImportResult(imported: 0, replaced: 0, skipped: 0, overLimit: 1)
    && tooBigResult.limited,
  "ignored stored comment bytes above the limit"
)
check(tooBig.entries.isEmpty, "saved a row that did not fit")

let source = UserGlossTable(Data((0...UserGlossTable.maxEntries).map {
  "词\($0)\t*\tfirst\n"
}.joined().utf8), preservingOtherLines: false)
check(source.overLimit == 1 && !source.inputTruncated && source.skipped == 0,
  "20,001-row source did not record one over-limit entry")
var imported = UserGlossTable()
let receipt = imported.merge(source)
check(
  receipt == UserGlossImportResult(imported: 20_000, replaced: 0, skipped: 0, overLimit: 1)
    && receipt.limited,
  "lost the accepted prefix or over-limit count"
)
check(
  receipt.message == "导入 20,000 条；超出上限没导入 1 条",
  "wrong 20,001-row message: \(receipt.message)"
)
check(imported.entries.first?.word == "词0" && imported.entries.last?.word == "词19999",
  "kept the wrong rows")

var existingHundred = UserGlossTable(Data((0..<100).map {
  "原\($0)\t*\told\n"
}.joined().utf8))
let mergedLarge = existingHundred.merge(source)
check(
  mergedLarge == UserGlossImportResult(imported: 19_900, replaced: 0, skipped: 0, overLimit: 101)
    && mergedLarge.limited,
  "wrong combined parse + merge over-limit count"
)
check(
  mergedLarge.message == "导入 19,900 条；超出上限没导入 101 条",
  "wrong combined over-limit message: \(mergedLarge.message)"
)

let dupOverflow = UserGlossTable(Data(((0..<UserGlossTable.maxEntries).map {
  "词\($0)\t*\tv\n"
} + ["溢出\t*\ta\n", "溢出\t*\tb\n"]).joined().utf8), preservingOtherLines: false)
check(dupOverflow.overLimit == 1 && dupOverflow.skipped == 0,
  "duplicate overflow entry should count once")

var byteBound = UserGlossTable()
let oversized = UserGlossTable(Data(("首\t*\tfirst\n词\t*\t" + gloss + "\n尾\t*\tlast\n").utf8),
  preservingOtherLines: false)
let byteReceipt = byteBound.merge(oversized)
check(
  byteReceipt == UserGlossImportResult(imported: 2, replaced: 0, skipped: 0, overLimit: 1)
    && byteReceipt.limited && byteBound.entries.map(\.word) == ["首", "尾"],
  "the byte limit should skip only the oversized row and still import the later row that fits"
)
check(
  byteReceipt.message == "导入 2 条；超出上限没导入 1 条",
  "wrong byte-limit message: \(byteReceipt.message)"
)

var truncatedText = "首\t*\tfirst\n次\t*\tsecond\n"
let commentRow = "# " + String(repeating: "c", count: 100) + "\n"
while truncatedText.utf8.count <= UserGlossTable.maxInputBytes + 512 {
  truncatedText += commentRow
}
let truncatedSource = UserGlossTable(Data(truncatedText.utf8), preservingOtherLines: false)
check(
  truncatedSource.entries.count == 2 && truncatedSource.overLimit == 0
    && truncatedSource.inputTruncated && truncatedSource.limited,
  "truncated 2 MiB scan did not report unread tail"
)
var truncatedDest = UserGlossTable()
let truncatedResult = truncatedDest.merge(truncatedSource)
check(
  truncatedResult.imported == 2 && truncatedResult.overLimit == 0
    && truncatedResult.inputTruncated && truncatedResult.limited,
  "merge lost inputTruncated flag"
)
check(
  truncatedResult.message.hasSuffix("；文件太长，后面没读完")
    && !truncatedResult.message.contains("超出上限没导入"),
  "wrong truncated-only message: \(truncatedResult.message)"
)

var bothText = (0..<(UserGlossTable.maxEntries + 5)).map { "词\($0)\t*\tv\n" }.joined()
while bothText.utf8.count <= UserGlossTable.maxInputBytes + 512 {
  bothText += commentRow
}
let bothSource = UserGlossTable(Data(bothText.utf8), preservingOtherLines: false)
var bothDest = UserGlossTable()
let bothResult = bothDest.merge(bothSource)
check(
  bothResult.imported == 20_000 && bothResult.overLimit == 5
    && bothResult.inputTruncated && bothResult.limited,
  "failed to report both overLimit and inputTruncated"
)
check(
  bothResult.message.contains("超出上限没导入 5 条；文件太长，后面没读完"),
  "wrong combined overLimit + truncated message: \(bothResult.message)"
)

let noNewlineHuge = UserGlossTable(
  Data(repeating: UInt8(ascii: "a"), count: UserGlossTable.maxInputBytes + 10),
  preservingOtherLines: false
)
check(
  noNewlineHuge.entries.isEmpty && noNewlineHuge.overLimit == 0
    && noNewlineHuge.inputTruncated && noNewlineHuge.limited,
  "huge single line without newline was not marked truncated"
)
""")


def test_swift_read_failures_are_not_empty_tables(run_swift):
    run_swift(r"""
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
""")


def test_swift_migrates_and_rebuilds_a_bounded_index(run_swift):
    run_swift(r"""
let folder = URL(fileURLWithPath: FileManager.default.currentDirectoryPath, isDirectory: true)
let tsv = folder.appendingPathComponent(userGlossFile)
let index = folder.appendingPathComponent(userGlossIndexFile)
let before = Data("苹果\t*\tn. picked\nen\tHello\t旧\nen\thello\t新\n".utf8)
try before.write(to: tsv)
let migrated = try UserGlossIndex.prepare(at: tsv)
check(migrated, "legacy file was not migrated")
let saved = try Data(contentsOf: tsv)
let indexed = try Data(contentsOf: index)
check(saved.dropFirst(UserGlossIndex.headerSize) == before, "migration changed stored rows")
check(indexed.prefix(UserGlossIndex.headerSize) == saved.prefix(UserGlossIndex.headerSize),
  "TSV and index generations disagree")
let unchanged = try UserGlossIndex.prepare(at: tsv)
check(!unchanged, "rewrote an unchanged index")
try FileManager.default.removeItem(at: index)
let rebuilt = try UserGlossIndex.prepare(at: tsv)
check(rebuilt, "a missing index was not rebuilt")

let handle = try FileHandle(forWritingTo: tsv)
try handle.truncate(atOffset: 0)
try handle.write(contentsOf: before)
try handle.seek(toOffset: 128 * 1024 * 1024)
try handle.write(contentsOf: Data([0x61]))
try handle.close()
let importPrefix = try UserGlossTable.readImport(at: tsv)
check(importPrefix.limited && importPrefix.inputTruncated && importPrefix.overLimit == 0
  && !importPrefix.invalidUTF8 && importPrefix.entries.count == 3,
  "large import did not preserve the complete prefix and truncated flag")
let oversized = try UserGlossIndex.prepare(at: tsv)
check(oversized, "oversized legacy table was not migrated")
let trimmed = try UserGlossTable.readStored(at: tsv)
check(trimmed.limited && trimmed.entries == importPrefix.entries, "migration lost the prefix")
let backups = try FileManager.default.contentsOfDirectory(atPath: folder.path)
check(backups.contains(where: { $0.hasPrefix(".user_english_gloss.untrimmed-") }),
  "an oversized original was not preserved")
""")


def test_swift_written_index_matches_lua_memory_lookup(run_swift, tmp_path):
    raw, _, zh, en = large_gloss_table()
    source = tmp_path / USER_FILE
    source.write_bytes(raw)
    run_swift(
        r"""
let source = URL(fileURLWithPath: CommandLine.arguments[1])
let indexed = try UserGlossIndex.prepare(at: source)
check(indexed, "index was not written")
let table = try UserGlossTable.readStored(at: source)
check(table.entries.count == 20_000 && !table.limited, "lost a supported gloss")
""",
        str(source),
    )
    assert_indexed_parity(tmp_path, raw, zh, en)
