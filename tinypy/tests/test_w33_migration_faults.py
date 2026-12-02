import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from appium.tinypy.migration_faults import (
    FAULT_MARKER_PREFIX,
    FAULT_POINTS,
    FAULT_STATE,
    backoff_delay_seconds,
    blacklisted_words,
    check_fault_hit,
    expire_failure,
    failure_marker,
    fault_hit,
    fault_marker,
    from_swift_date,
    migration_state,
    parse_fault_hit,
    read_failure,
    swift_date,
)

ROOT = Path(__file__).resolve().parents[2]
MIGRATION_SOURCE = ROOT / "keyboard" / "RimeDataMigration.swift"
E2E_TEST = ROOT / "appium" / "tinypy" / "test_migration_faults.py"


def function_body(source: str, signature: str) -> str:
    start = source.index(signature)
    return source[start : source.index("\n  }\n", start)]


def test_fault_points_have_private_marker_names_and_swift_seam() -> None:
    source = MIGRATION_SOURCE.read_text(encoding="utf-8")
    for point in FAULT_POINTS:
        assert f'"{point}"' in source
    assert f"{FAULT_MARKER_PREFIX}" in source
    assert "privateRime.appendingPathComponent(point.markerName)" in source
    assert "_exit(EXIT_SUCCESS)" in source
    assert "private func writeMarker" in source
    assert "MigrationFault.forcedWriteFailure" in source


def test_fault_seam_compiles_only_for_simulator_and_records_each_hit() -> None:
    source = MIGRATION_SOURCE.read_text(encoding="utf-8")
    seam = function_body(source, "  private func injectFaultIfArmed(")
    lines = seam.splitlines()
    assert lines[1].strip() == "#if targetEnvironment(simulator)", seam
    assert lines[-1].strip() == "#endif", seam
    assert "#else" not in seam
    # Everything that touches files or exits sits inside the simulator-only block.
    assert all(line.startswith("      ") for line in lines[2:-1] if line), seam
    # A hit records its process, store and transaction state, then disarms the marker.
    for needle in (
        '"pid=\\(getpid())"',
        '"store=\\(store)"',
        '"state=\\(',
        '"\\(point.markerName).hit"',
        "files.removeItem(at: marker)",
    ):
        assert needle in seam, needle
    assert seam.index(".hit") < seam.index("files.removeItem(at: marker)")
    assert seam.index("files.removeItem(at: marker)") < seam.index("_exit(")
    # Every call site names the transaction directory it is part of.
    calls = re.findall(r"injectFaultIfArmed\(\.(\w+), in: ([^)]+\)?)\)", source)
    assert {name for name, _ in calls} == {
        "afterStaging",
        "afterReadyMarker",
        "betweenSwapAndBackupMove",
        "beforeMarkerRemoval",
        "forcedWriteFailure",
    }


def test_fault_marker_and_state_paths_stay_in_private_container(tmp_path: Path) -> None:
    private_rime = tmp_path / "Documents" / "data" / "rime"
    assert fault_marker(private_rime, "after-staging") == private_rime / (
        ".tinypy-migration-fault-after-staging"
    )
    assert fault_hit(private_rime, "after-staging") == private_rime / (
        ".tinypy-migration-fault-after-staging.hit"
    )
    assert (
        migration_state(private_rime)
        == tmp_path / "Documents" / ".tinypy-rime-migration"
    )
    assert (
        failure_marker(private_rime, "group").name
        == ".tinypy-migration-failure.json-group"
    )
    with pytest.raises(ValueError, match="unknown migration fault point"):
        fault_marker(private_rime, "not-a-point")
    with pytest.raises(ValueError, match="unknown migration fault point"):
        fault_hit(private_rime, "not-a-point")


def test_backoff_schedule_matches_migration_policy() -> None:
    assert [backoff_delay_seconds(attempts) for attempts in range(1, 8)] == [
        60,
        120,
        240,
        480,
        960,
        1920,
        3600,
    ]
    with pytest.raises(ValueError, match="positive"):
        backoff_delay_seconds(0)


def test_swift_date_uses_default_jsonencoder_reference_date() -> None:
    # Foundation: Date(timeIntervalSince1970: 978_307_200) is the 2001 reference date.
    assert swift_date(datetime(2001, 1, 1, tzinfo=UTC)) == 0.0
    assert swift_date(datetime(1970, 1, 1, tzinfo=UTC)) == -978_307_200.0
    assert swift_date(datetime(2001, 1, 2, 0, 0, 1, 500_000, tzinfo=UTC)) == 86_401.5
    moment = datetime(2026, 12, 2, 8, 30, tzinfo=UTC)
    assert swift_date(moment) == moment.timestamp() - 978_307_200
    assert from_swift_date(swift_date(moment)) == moment
    assert from_swift_date(86_400) == datetime(2001, 1, 2, tzinfo=UTC)
    with pytest.raises(ValueError, match="aware"):
        swift_date(datetime(2026, 12, 2))
    for wrong in ("2026-12-02T08:30:00+00:00", None, True, [1.0]):
        with pytest.raises(TypeError, match="JSON number"):
            from_swift_date(wrong)


def test_production_failure_marker_uses_default_date_strategy() -> None:
    source = MIGRATION_SOURCE.read_text(encoding="utf-8")
    struct = function_body(source, "  private struct MigrationFailure: Codable {")
    assert struct.splitlines()[1:] == [
        "    let attempts: Int",
        "    let retryAt: Date",
    ]
    assert "dateEncodingStrategy" not in source
    assert "dateDecodingStrategy" not in source
    assert "JSONEncoder().encode(failure)" in source
    assert "JSONDecoder().decode(MigrationFailure.self" in source
    # The e2e test may rewrite retryAt only through the Swift-date helper.
    e2e = E2E_TEST.read_text(encoding="utf-8")
    assert "isoformat" not in e2e
    assert '["retryAt"] =' not in e2e


def test_expire_failure_writes_a_number_and_keeps_attempts(tmp_path: Path) -> None:
    marker = tmp_path / "failure.json"
    now = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
    retry_at = swift_date(now + timedelta(seconds=120))
    marker.write_text(json.dumps({"attempts": 2, "retryAt": retry_at}))
    assert read_failure(marker) == {"attempts": 2, "retryAt": retry_at}
    details = expire_failure(marker, now)
    written = json.loads(marker.read_text(encoding="utf-8"))
    assert written == details == {"attempts": 2, "retryAt": swift_date(now) - 1}
    assert isinstance(written["retryAt"], float)
    assert from_swift_date(written["retryAt"]) == now - timedelta(seconds=1)


@pytest.mark.parametrize(
    "payload",
    [
        {"attempts": 1, "retryAt": "2026-12-02T09:00:00+00:00"},
        {"attempts": "1", "retryAt": 1.0},
        {"attempts": 1},
        {"attempts": 1, "retryAt": 1.0, "extra": 0},
    ],
)
def test_failure_marker_rejects_non_swift_shapes(tmp_path: Path, payload) -> None:
    marker = tmp_path / "failure.json"
    marker.write_text(json.dumps(payload))
    with pytest.raises(ValueError):
        read_failure(marker)
    with pytest.raises(ValueError):
        expire_failure(marker, datetime(2026, 12, 2, tzinfo=UTC))


def test_fault_hit_record_parses_and_matches_each_point() -> None:
    hit = parse_fault_hit("pid=4321\nstore=group\nstate=incoming,previous,ready\n")
    assert hit == {
        "pid": 4321,
        "store": "group",
        "state": ["incoming", "previous", "ready"],
    }
    assert parse_fault_hit("pid=1\nstore=private\nstate=\n")["state"] == []
    for text in ("", "pid=x\nstore=group\nstate=", "pid=1\nstore=other\nstate="):
        with pytest.raises(ValueError):
            parse_fault_hit(text)
    assert set(FAULT_STATE) == set(FAULT_POINTS)
    good = {
        "after-staging": ["incoming", "previous"],
        "after-ready-marker": ["incoming", "ready"],
        "between-swap-and-backup-move": ["incoming", "ready"],
        "before-marker-removal": ["previous", "ready"],
        "forced-write-failure": ["incoming"],
    }
    for point, state in good.items():
        check_fault_hit(point, {"pid": 1, "store": "group", "state": state})
        with pytest.raises(AssertionError):
            check_fault_hit(point, {"pid": 1, "store": "private", "state": state})
    bad = {
        "after-staging": ["incoming", "ready"],
        "after-ready-marker": ["incoming"],
        "between-swap-and-backup-move": ["incoming", "previous", "ready"],
        "before-marker-removal": ["incoming", "previous", "ready"],
        "forced-write-failure": ["incoming", "ready"],
    }
    for point, state in bad.items():
        with pytest.raises(AssertionError):
            check_fault_hit(point, {"pid": 1, "store": "group", "state": state})


def test_blacklisted_words_reads_deleted_phrases_rows() -> None:
    text = (
        "# RimeInput-DeletedPhrases-v1\n"
        "hanyu\t汉语\n"
        "dian nao\t电脑\t1\n"
        "123\t问题\n"
        "wenti\t\n"
        "bad row\n"
        "# yanjiu\t研究\n"
    )
    assert blacklisted_words(text) == {"汉语", "电脑"}


def test_private_data_notice_never_stays_over_the_candidates() -> None:
    """With Full Access off the notice lay over the candidate bar until 知道了 was tapped
    (migration job of e2e 46933015543: three long-presses reached the notice, not 汉语)."""
    root = Path(__file__).resolve().parents[2]
    panel = (root / "uipanel" / "VirtualKeyboard.swift").read_text(encoding="utf-8")
    keyboard = (root / "keyboard" / "KeyboardViewController.swift").read_text(encoding="utf-8")

    typed = panel[panel.index("func setCandidates(") : panel.index("public func clearInputPanel")]
    assert "showPrivateRimeDataNotice = false" in typed, "typing must dismiss the notice"
    shown = keyboard[keyboard.index(".tinypy-private-notice-shown") :]
    shown = shown[: shown.index("startClipboardMonitoring()")]
    assert "Task.sleep" in shown, "the notice must go away by itself"
    assert "createFile(atPath: noticeMarker.path" in shown, "shown once per switch to off"
    assert "removeItem(at: noticeMarker)" in shown, "Full Access on re-arms the notice"
