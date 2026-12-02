from __future__ import annotations

from pathlib import Path

FAULT_POINTS = (
    "after-staging",
    "after-ready-marker",
    "between-swap-and-backup-move",
    "before-marker-removal",
    "forced-write-failure",
)
FAULT_MARKER_PREFIX = ".tinypy-migration-fault-"
MIGRATION_STATE_DIRECTORY = ".tinypy-rime-migration"
FAILURE_MARKER_PREFIX = ".tinypy-migration-failure.json-"


def fault_marker(root: Path, point: str) -> Path:
    if point not in FAULT_POINTS:
        raise ValueError(f"unknown migration fault point: {point}")
    return root / f"{FAULT_MARKER_PREFIX}{point}"


def migration_state(root: Path) -> Path:
    return root.parent.parent / MIGRATION_STATE_DIRECTORY


def failure_marker(root: Path, mode: str) -> Path:
    return migration_state(root) / f"{FAILURE_MARKER_PREFIX}{mode}"


def backoff_delay_seconds(attempts: int) -> int:
    if attempts < 1:
        raise ValueError("attempts must be positive")
    return min(3600, 60 * 2 ** (attempts - 1))
