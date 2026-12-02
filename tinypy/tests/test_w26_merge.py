import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOL_DIR = ROOT / "tinypy" / "tools"
sys.path.insert(0, str(TOOL_DIR))

from rime_blacklist_merge import (
    HEADER,
    events_data,
    latest_events,
    merge_blacklists,
    parse_events,
)

KEY = "pingguo\t苹果"
ZERO = f"100\tD\t{KEY}\t0\t100000001\n"
HIT = f"100\tD\t{KEY}\t1\t100000001\n"
RESTORED = f"100\tR\t{KEY}\t2\t100000001\n"
REDELETE = f"100\tD\t{KEY}\t0\t100000002\n"
LEGACY = f"100\tD\t{KEY}\t0\n"


def tsv(*rows: str) -> bytes:
    return ("\n".join([HEADER, *rows]) + "\n").encode("utf-8")


EMPTY, HIDDEN, PROGRESS = tsv(), tsv(KEY), tsv(f"{KEY}\t1")
VECTORS = [
    ("same decision", PROGRESS, HIDDEN, None, HIT, ZERO, PROGRESS, HIT),
    ("same decision swapped", HIDDEN, PROGRESS, EMPTY, ZERO, HIT, PROGRESS, HIT),
    (
        "restore of same decision",
        PROGRESS,
        EMPTY,
        EMPTY,
        HIT,
        RESTORED,
        EMPTY,
        RESTORED,
    ),
    (
        "re-delete after one hit",
        PROGRESS,
        HIDDEN,
        EMPTY,
        HIT,
        REDELETE,
        HIDDEN,
        REDELETE,
    ),
    (
        "re-delete after recovery",
        EMPTY,
        HIDDEN,
        EMPTY,
        RESTORED,
        REDELETE,
        HIDDEN,
        REDELETE,
    ),
    ("old progress is stale", HIDDEN, PROGRESS, None, REDELETE, HIT, HIDDEN, REDELETE),
    ("upgrade legacy zero", HIDDEN, PROGRESS, HIDDEN, LEGACY, "", PROGRESS, LEGACY),
    (
        "upgrade same decision",
        HIDDEN,
        PROGRESS,
        HIDDEN,
        LEGACY,
        f"101\tD\t{KEY}\t1\t100000000\n",
        PROGRESS,
        f"101\tD\t{KEY}\t1\t100000000\n",
    ),
    ("unlogged legacy progress", HIDDEN, PROGRESS, PROGRESS, "", "", PROGRESS, ""),
    ("unlogged removal", EMPTY, HIDDEN, HIDDEN, "", "", EMPTY, ""),
    ("unlogged union", EMPTY, HIDDEN, None, "", "", HIDDEN, ""),
    (
        "compacts an older duplicate",
        PROGRESS,
        HIDDEN,
        None,
        HIT + ZERO,
        "",
        PROGRESS,
        HIT,
    ),
    (
        "bad event ignored",
        HIDDEN,
        PROGRESS,
        None,
        f"100\tD\t{KEY}\t0\tinvalid\n",
        "",
        PROGRESS,
        "",
    ),
]


def swiftc_tool() -> str | None:
    override = os.environ.get("TINYPY_SWIFTC")
    if override:
        return override
    if sys.platform == "darwin":
        xcrun = shutil.which("xcrun")
        if xcrun:
            result = subprocess.run(
                [xcrun, "--find", "swiftc"], capture_output=True, text=True, check=False
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
    return shutil.which("swiftc")


@pytest.mark.parametrize(
    (
        "name",
        "group",
        "private",
        "baseline",
        "group_log",
        "private_log",
        "expected",
        "expected_log",
    ),
    VECTORS,
    ids=[vector[0] for vector in VECTORS],
)
def test_python_vectors(
    name, group, private, baseline, group_log, private_log, expected, expected_log
):
    decisions = parse_events(group_log.encode()) + parse_events(private_log.encode())
    assert merge_blacklists(group, private, baseline, decisions) == expected, name
    assert events_data(latest_events(decisions)).decode() == expected_log, name


def swift_harness() -> str:
    source = (ROOT / "keyboard/RimeDataMigration.swift").read_text(encoding="utf-8")
    fields = source[
        source.index("  let privateRime:") : source.index("  func migrateToGroup()")
    ]
    flows = source[
        source.index("  func mirrorFromGroup(") : source.index(
            "  private func migrateUserDatabaseToGroup("
        )
    ]
    snapshots = source[
        source.index("  private func storePrivateSnapshot(") : source.index(
            "  private func digest("
        )
    ]
    merge = source[source.index("  private struct Event {") :]
    return (
        """import Foundation
private func FCITX_INFO(_ message: String) {}
struct RimeDataMigration {
"""
        + fields
        + flows
        + snapshots
        + """
  private func digest(_ data: Data) -> Data { data }
  func runVectors() throws {
    let fixtures = try JSONDecoder().decode([[String?]].self, from: FileHandle.standardInput.readDataToEndOfFile())
    let groupFile = groupRime.appendingPathComponent(blacklist)
    let privateFile = privateRime.appendingPathComponent(blacklist)
    let groupLog = groupRime.appendingPathComponent(events)
    let privateLog = privateRime.appendingPathComponent(events)
    try files.createDirectory(at: privateRime, withIntermediateDirectories: true)
    try files.createDirectory(at: groupRime, withIntermediateDirectories: true)
    func write(_ text: String?, to file: URL) throws {
      if let text {
        try Data(text.utf8).write(to: file)
      } else if files.fileExists(atPath: file.path) {
        try files.removeItem(at: file)
      }
    }
    for fixture in fixtures {
      for toGroup in [false, true] {
        try write(fixture[1], to: groupFile)
        try write(fixture[2], to: privateFile)
        try write(fixture[3], to: baseline)
        try write(fixture[4], to: groupLog)
        try write(fixture[5], to: privateLog)
        if toGroup {
          try migrateBlacklistToGroup()
        } else {
          try synchronizeBlacklistToPrivate()
          let unchangedGroup = try readIfPresent(groupFile)
          let unchangedLog = try readIfPresent(groupLog)
          guard unchangedGroup == fixture[1].map({ Data($0.utf8) }),
            unchangedLog == fixture[4].map({ Data($0.utf8) }) else {
            fatalError("on-off wrote group")
          }
        }
        let rows = try readIfPresent(privateFile)
        let log = try readIfPresent(privateLog) ?? Data()
        guard rows == fixture[6].map({ Data($0.utf8) }), log == fixture[7].map({ Data($0.utf8) }) else {
          fatalError("vector failed: \\(fixture[0] ?? "?") toGroup: \\(toGroup)")
        }
        if toGroup {
          try mirrorFromGroup(preservingPrivateEdits: false)
          guard try readIfPresent(privateLog) ?? Data() == log else { fatalError("mirror lost log") }
        }
      }
    }
    if let progress = fixtures.first {
      try write(progress[6], to: groupFile)
      try write(progress[7], to: groupLog)
      try write(nil, to: privateFile)
      try write(nil, to: privateLog)
      try mirrorFromGroup(preservingPrivateEdits: false)
      try write(nil, to: groupFile)
      try write(nil, to: groupLog)
      try synchronizeBlacklistToPrivate()
      let mirroredRows = try readIfPresent(privateFile)
      let mirroredLog = try readIfPresent(privateLog)
      guard mirroredRows == progress[6].map({ Data($0.utf8) }),
        mirroredLog == progress[7].map({ Data($0.utf8) }) else {
        fatalError("mirror lost progress when group was unavailable")
      }
    }
    print("\\(fixtures.count) Swift vectors passed in both directions")
  }
"""
        + merge
        + """
let scratch = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
try RimeDataMigration(
  privateRime: scratch.appendingPathComponent("private"),
  groupRime: scratch.appendingPathComponent("group"), sharedData: scratch
).runVectors()
"""
    )


def test_swift_vectors(tmp_path):
    swift = swiftc_tool()
    if not swift:
        pytest.skip("Swift host toolchain unavailable")
    script = tmp_path / "W26.swift"
    script.write_text(swift_harness(), encoding="utf-8")
    executable = tmp_path / ("W26.exe" if os.name == "nt" else "W26")
    build = subprocess.run(
        [swift, str(script), "-o", str(executable)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=120,
    )
    assert build.returncode == 0, build.stderr
    inputs = [
        [field.decode() if isinstance(field, bytes) else field for field in vector]
        for vector in VECTORS
    ]
    result = subprocess.run(
        [str(executable), str(tmp_path)],
        input=json.dumps(inputs),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert f"{len(VECTORS)} Swift vectors passed in both directions" in result.stdout
