"""Pure host-side copy of the iOS blacklist baseline merge rule."""
from __future__ import annotations

from dataclasses import dataclass

HEADER = "# RimeInput-DeletedPhrases-v1"


@dataclass(frozen=True)
class Event:
    timestamp: int
    order: int
    operation: str
    code: str
    word: str
    hits: int = 0

    @property
    def key(self) -> str:
        return f"{normalize_code(self.code)}\t{self.word}"


def normalize_code(code: str) -> str:
    return "".join(character.lower() for character in code if "a" <= character.lower() <= "z")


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
        hits = int(fields[2]) if len(fields) == 3 and fields[2].isdigit() else 0
        key = f"{code}\t{fields[1]}"
        rows[key] = f"{key}\t{hits}" if hits else key
    return rows


def rows_data(rows: dict[str, str]) -> bytes:
    return ("\n".join([HEADER, *sorted(rows.values())]) + "\n").encode("utf-8")


def bound_events(events: list[Event], baseline: dict[str, str]) -> list[Event]:
    latest: dict[str, Event] = {}
    for item in sorted(events, key=lambda event: (event.timestamp, event.order)):
        latest[item.key] = item
    retained: list[Event] = []
    for item in sorted(latest.values(), key=lambda event: (event.timestamp, event.order)):
        if item.operation == "D":
            row = f"{item.key}\t{item.hits}" if item.hits else item.key
            reflected = baseline.get(item.key) == row
        else:
            reflected = item.key not in baseline
        if not reflected:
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
    latest: dict[str, Event] = {}
    for item in sorted(events, key=lambda event: (event.timestamp, event.order)):
        latest[item.key] = item

    if baseline is None:
        merged = dict(group_rows)
        for key, row in private_rows.items():
            merged.setdefault(key, row)
        for key, event in latest.items():
            if event.operation == "D":
                merged[key] = f"{key}\t{event.hits}" if event.hits else key
            else:
                merged.pop(key, None)
        return rows_data(merged)

    keys = set(baseline_rows) | set(group_rows) | set(private_rows) | set(latest)
    merged: dict[str, str] = {}
    for key in sorted(keys):
        if key in latest:
            event = latest[key]
            if event.operation == "D":
                merged[key] = f"{key}\t{event.hits}" if event.hits else key
            continue
        base = baseline_rows.get(key)
        group_row = group_rows.get(key)
        private_row = private_rows.get(key)
        chosen = (
            group_row
            if group_row == private_row or private_row == base
            else private_row
            if group_row == base
            else group_row or private_row
        )
        if chosen:
            merged[key] = chosen
    return rows_data(merged)


def event(timestamp: int, operation: str, code: str, word: str, hits: int = 0) -> Event:
    return Event(timestamp, 0, operation, code, word, hits)
