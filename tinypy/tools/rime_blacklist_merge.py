"""Pure host-side copy of the iOS blacklist baseline merge rule."""

from __future__ import annotations

from dataclasses import dataclass

HEADER = "# RimeInput-DeletedPhrases-v1"
DECISION_SCALE = 1_000_000
MAX_INTEGER = (1 << 63) - 1


@dataclass(frozen=True)
class Event:
    timestamp: int
    order: int
    operation: str
    code: str
    word: str
    hits: int = 0
    decision: int | None = None

    @property
    def key(self) -> str:
        return f"{normalize_code(self.code)}\t{self.word}"

    @property
    def clock(self) -> int:
        return (
            self.timestamp * DECISION_SCALE if self.decision is None else self.decision
        )

    def preferred(self, other: Event) -> bool:
        if self.clock != other.clock:
            return self.clock > other.clock
        if self.decision is None and other.decision is None:
            return self.order >= other.order
        return (
            self.operation == "R",
            self.hits,
            self.decision is not None,
            self.timestamp,
        ) >= (
            other.operation == "R",
            other.hits,
            other.decision is not None,
            other.timestamp,
        )


def normalize_code(code: str) -> str:
    return "".join(character for character in code.lower() if "a" <= character <= "z")


def parse_integer(field: str) -> int | None:
    digits = field[1:] if field.startswith(("+", "-")) else field
    if not digits.isascii() or not digits.isdecimal() or len(digits.lstrip("0")) > 19:
        return None
    magnitude = int(digits.lstrip("0") or "0")
    value = -magnitude if field.startswith("-") else magnitude
    return value if 0 <= value <= MAX_INTEGER else None


def parse_events(data: bytes | None) -> list[Event]:
    parsed = []
    for order, line in enumerate((data or b"").decode("utf-8").splitlines()):
        fields = line.split("\t")
        if len(fields) not in (5, 6):
            continue
        stamp, operation, code, word, hits = fields[:5]
        timestamp = parse_integer(stamp)
        count = parse_integer(hits)
        decision = parse_integer(fields[5]) if len(fields) == 6 else None
        code = normalize_code(code)
        if (
            timestamp is None
            or timestamp > MAX_INTEGER // DECISION_SCALE
            or count is None
            or operation not in ("D", "R")
            or not code
            or not word
            or (len(fields) == 6 and decision is None)
        ):
            continue
        parsed.append(Event(timestamp, order, operation, code, word, count, decision))
    return parsed


def parse_rows(data: bytes | None) -> dict[str, str]:
    if not data:
        return {}
    rows: dict[str, str] = {}
    for line in data.decode("utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) not in (2, 3) or not fields[0] or not fields[1]:
            continue
        code = normalize_code(fields[0])
        if not code:
            continue
        hits = (parse_integer(fields[2]) or 0) if len(fields) == 3 else 0
        key = f"{code}\t{fields[1]}"
        hits = max(hits, row_hits(rows.get(key)) or 0)
        rows[key] = f"{key}\t{hits}" if hits else key
    return rows


def rows_data(rows: dict[str, str]) -> bytes:
    return ("\n".join([HEADER, *sorted(rows.values())]) + "\n").encode("utf-8")


def row_hits(row: str | None) -> int | None:
    if row is None:
        return None
    fields = row.split("\t")
    return int(fields[2]) if len(fields) == 3 else 0


def latest_events(events: list[Event]) -> dict[str, Event]:
    latest: dict[str, Event] = {}
    for item in events:
        previous = latest.get(item.key)
        if previous is None or item.preferred(previous):
            latest[item.key] = item
    return latest


def events_data(events: dict[str, Event]) -> bytes:
    lines = []
    for key, item in sorted(events.items()):
        identity = "" if item.decision is None else f"\t{item.decision}"
        lines.append(
            f"{item.timestamp}\t{item.operation}\t{key}\t{item.hits}{identity}\n"
        )
    return "".join(lines).encode("utf-8")


def bound_events(events: list[Event], baseline: dict[str, str]) -> list[Event]:
    """Legacy compaction helper retained for the W19 fixtures."""
    latest = latest_events(events)
    retained: list[Event] = []
    for item in sorted(
        latest.values(), key=lambda event: (event.timestamp, event.order)
    ):
        if item.operation == "D":
            row = f"{item.key}\t{item.hits}" if item.hits else item.key
            reflected = baseline.get(item.key) == row
        else:
            reflected = item.key not in baseline
        if item.decision is not None or not reflected:
            retained.append(item)
    return retained


def merge_blacklists(
    group: bytes | None,
    private: bytes | None,
    baseline: bytes | None,
    events: list[Event],
) -> bytes:
    group_rows = parse_rows(group)
    private_rows = parse_rows(private)
    baseline_rows = parse_rows(baseline)
    latest = latest_events(events)
    keys = set(group_rows) | set(private_rows) | set(latest)
    merged: dict[str, str] = {}
    for key in keys:
        group_hits = row_hits(group_rows.get(key))
        private_hits = row_hits(private_rows.get(key))
        if key in latest:
            item = latest[key]
            if item.operation == "R":
                continue
            hits = item.hits
            if not item.decision:
                hits = max(hits, group_hits or 0, private_hits or 0)
        elif group_hits is not None and private_hits is not None:
            hits = max(group_hits, private_hits)
        elif baseline is not None and group_hits == row_hits(baseline_rows.get(key)):
            hits = private_hits
        elif baseline is not None and private_hits == row_hits(baseline_rows.get(key)):
            hits = group_hits
        else:
            hits = group_hits if group_hits is not None else private_hits
        if hits is not None:
            merged[key] = f"{key}\t{hits}" if hits else key
    return rows_data(merged)


def event(
    timestamp: int,
    operation: str,
    code: str,
    word: str,
    hits: int = 0,
    decision: int | None = None,
) -> Event:
    return Event(timestamp, 0, operation, code, word, hits, decision)
