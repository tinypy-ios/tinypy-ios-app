from pathlib import Path

import pytest

from appium.tinypy.migration_faults import (
    FAULT_MARKER_PREFIX,
    FAULT_POINTS,
    backoff_delay_seconds,
    failure_marker,
    fault_marker,
    migration_state,
)

ROOT = Path(__file__).resolve().parents[2]
MIGRATION_SOURCE = ROOT / "keyboard" / "RimeDataMigration.swift"


def test_fault_points_have_private_marker_names_and_swift_seam() -> None:
    source = MIGRATION_SOURCE.read_text(encoding="utf-8")
    for point in FAULT_POINTS:
        assert f'"{point}"' in source
    assert f"{FAULT_MARKER_PREFIX}" in source
    assert "privateRime.appendingPathComponent(point.markerName)" in source
    assert "_exit(EXIT_SUCCESS)" in source
    assert "private func writeMarker" in source
    assert "MigrationFault.forcedWriteFailure" in source


def test_fault_marker_and_state_paths_stay_in_private_container(tmp_path: Path) -> None:
    private_rime = tmp_path / "Documents" / "data" / "rime"
    assert fault_marker(private_rime, "after-staging") == private_rime / (
        ".tinypy-migration-fault-after-staging"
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
