from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

FAULT_POINTS = (
    "after-staging",
    "after-ready-marker",
    "between-swap-and-backup-move",
    "before-marker-removal",
    "forced-write-failure",
)
FAULT_MARKER_PREFIX = ".tinypy-migration-fault-"
FAULT_HIT_SUFFIX = ".hit"
MIGRATION_STATE_DIRECTORY = ".tinypy-rime-migration"
FAILURE_MARKER_PREFIX = ".tinypy-migration-failure.json-"
BLACKLIST_FILE = "deleted_phrases.tsv"
# Swift's default JSONEncoder/JSONDecoder date strategy (.deferredToDate) stores a Date
# as a JSON number: seconds since 2001-01-01T00:00:00Z (timeIntervalSinceReferenceDate).
SWIFT_REFERENCE_DATE = datetime(2001, 1, 1, tzinfo=UTC)
# Entries of the App Group transaction directory each fault point must leave behind
# (present, absent), as listed by the keyboard in the .hit record when the fault fires.
FAULT_STATE = {
    "after-staging": ({"incoming"}, {"ready"}),
    "after-ready-marker": ({"incoming", "ready"}, set()),
    "between-swap-and-backup-move": ({"incoming", "ready"}, {"previous"}),
    "before-marker-removal": ({"ready", "previous"}, {"incoming"}),
    "forced-write-failure": ({"incoming"}, {"ready"}),
}
# One job cannot run the whole scenario on a free runner (e2e 46965059468: the seed took
# 35 minutes, each fault point 25, the job was cut off at 90), so it is split into parts
# that each seed a fresh simulator and run as their own job.
PART_VARIABLE = "TINYPY_MIGRATION_PART"
ALL_PARTS = "all"
SEED_STEP = "seeded-both-stores"
RECOVERED_SUFFIX = "-recovered"
PART_COMPLETE = "part-complete"
# The steps after the fault points: three write failures in a row, the back-off that
# holds, the later success. Each needs the failure marker the one before it left, so
# they always run together and in this order.
FORCED_FAILURE_ATTEMPTS = 3
TAIL_STEPS = (
    *(f"forced-failure-{attempt}" for attempt in range(1, FORCED_FAILURE_ATTEMPTS + 1)),
    "forced-failure-backoff",
    "forced-failure-later-success",
)
# part: (fault points, whether the forced-failure tail follows them)
PARTS = {
    "a": (("after-staging", "after-ready-marker"), False),
    "b": (("between-swap-and-backup-move", "before-marker-removal"), False),
    "c": (("forced-write-failure",), True),
}


@dataclass(frozen=True)
class MigrationPart:
    name: str
    fault_points: tuple[str, ...]
    tail_steps: tuple[str, ...]

    @property
    def steps(self) -> tuple[str, ...]:
        """The records this part writes before `part-complete`, in order."""
        return (
            SEED_STEP,
            *(f"{point}{RECOVERED_SUFFIX}" for point in self.fault_points),
            *self.tail_steps,
        )


def migration_part(value: str | None) -> MigrationPart:
    """The part named by TINYPY_MIGRATION_PART; unset or `all` is the whole scenario."""
    if value is None or value == ALL_PARTS:
        return MigrationPart(ALL_PARTS, FAULT_POINTS, TAIL_STEPS)
    if value not in PARTS:
        raise ValueError(
            f"unknown migration part {value!r}: {PART_VARIABLE} must be one of "
            f"{', '.join([*PARTS, ALL_PARTS])}"
        )
    fault_points, tail = PARTS[value]
    return MigrationPart(value, fault_points, TAIL_STEPS if tail else ())


def fault_marker(root: Path, point: str) -> Path:
    if point not in FAULT_POINTS:
        raise ValueError(f"unknown migration fault point: {point}")
    return root / f"{FAULT_MARKER_PREFIX}{point}"


def fault_hit(root: Path, point: str) -> Path:
    marker = fault_marker(root, point)
    return marker.with_name(marker.name + FAULT_HIT_SUFFIX)


def parse_fault_hit(text: str) -> dict:
    """Parse the keyboard's `pid=`, `store=`, `state=` record of a fired fault."""
    fields = dict(line.split("=", 1) for line in text.splitlines() if line)
    if set(fields) != {"pid", "store", "state"} or not fields["pid"].isdigit():
        raise ValueError(f"malformed fault hit record: {text!r}")
    if fields["store"] not in ("group", "private"):
        raise ValueError(f"unknown store in fault hit record: {fields['store']!r}")
    return {
        "pid": int(fields["pid"]),
        "store": fields["store"],
        "state": sorted(filter(None, fields["state"].split(","))),
    }


def check_fault_hit(point: str, hit: dict) -> None:
    present, absent = FAULT_STATE[point]
    state = set(hit["state"])
    if hit["store"] != "group" or not present <= state or absent & state:
        raise AssertionError(
            {"point": point, "hit": hit, "present": present, "absent": absent}
        )


def migration_state(root: Path) -> Path:
    return root.parent.parent / MIGRATION_STATE_DIRECTORY


def failure_marker(root: Path, mode: str) -> Path:
    return migration_state(root) / f"{FAILURE_MARKER_PREFIX}{mode}"


def backoff_delay_seconds(attempts: int) -> int:
    if attempts < 1:
        raise ValueError("attempts must be positive")
    return min(3600, 60 * 2 ** (attempts - 1))


def swift_date(moment: datetime) -> float:
    """Encode `moment` the way Swift's default JSONEncoder encodes a Date."""
    if moment.tzinfo is None:
        raise ValueError("swift_date needs an aware datetime")
    return (moment - SWIFT_REFERENCE_DATE).total_seconds()


def is_swift_number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int | float)


def from_swift_date(value: object) -> datetime:
    """Decode a Date written by Swift's default JSONEncoder; rejects other formats."""
    if not is_swift_number(value):
        raise TypeError(f"Swift Date must be a JSON number, not {value!r}")
    return datetime.fromtimestamp(
        SWIFT_REFERENCE_DATE.timestamp() + float(value), tz=UTC
    )


def read_failure(path: Path) -> dict:
    """Read a MigrationFailure marker, checking both fields' Swift types."""
    details = json.loads(path.read_text(encoding="utf-8"))
    if (
        set(details) != {"attempts", "retryAt"}
        or type(details["attempts"]) is not int
        or not is_swift_number(details["retryAt"])
    ):
        raise ValueError(f"unexpected MigrationFailure fields: {details!r}")
    return details


def expire_failure(path: Path, now: datetime) -> dict:
    """Move retryAt one second before `now`, keeping the attempt count."""
    details = read_failure(path)
    details["retryAt"] = swift_date(now) - 1
    path.write_text(json.dumps(details) + "\n", encoding="utf-8")
    return details


def blacklisted_words(text: str) -> set[str]:
    """Words listed in deleted_phrases.tsv (`code<TAB>word[<TAB>hits]` rows)."""
    words = set()
    for line in text.splitlines():
        fields = line.split("\t")
        if line.startswith("#") or len(fields) not in (2, 3):
            continue
        code = "".join(c for c in fields[0].lower() if "a" <= c <= "z")
        if code and fields[1]:
            words.add(fields[1])
    return words
