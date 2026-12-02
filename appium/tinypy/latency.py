"""Parse TinyPY keyboard latency records emitted through unified logging."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

SUBSYSTEM = "app.tinypy.ios.Rime"
CATEGORY = "latency"
LOG_PREDICATE = f'subsystem == "{SUBSYSTEM}" AND category == "{CATEGORY}"'
EVENT_RE = re.compile(r"\bevent=([a-z_]+)\b")
TIMESTAMP_RE = re.compile(r"\bt_ns=(\d+)\b")


@dataclass(frozen=True)
class Event:
    kind: str
    timestamp_ns: int


def parse_ndjson(lines: str) -> list[Event]:
    events = []
    for line in lines.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = record.get("eventMessage") or record.get("message") or ""
        event = EVENT_RE.search(message)
        timestamp = TIMESTAMP_RE.search(message)
        if event and timestamp:
            events.append(Event(event.group(1), int(timestamp.group(1))))
    return sorted(events, key=lambda item: item.timestamp_ns)


def _percentile(values: list[float], percentile: float) -> float:
    if not values:
        raise ValueError("cannot calculate a percentile without values")
    ordered = sorted(values)
    index = min(len(ordered) - 1, round((len(ordered) - 1) * percentile))
    return round(ordered[index], 3)


def _summary(values: list[float], include_max: bool = True) -> dict:
    result = {
        "count": len(values),
        "p50_ms": _percentile(values, 0.50) if values else None,
        "p95_ms": _percentile(values, 0.95) if values else None,
    }
    if include_max:
        result["max_ms"] = round(max(values), 3) if values else None
    return result


def summarize(events: list[Event]) -> dict:
    pending_keys: list[int] = []
    key_latencies = []
    cold_latencies = []
    first_frame_latencies = []
    for event in events:
        if event.kind == "key_touch_received":
            pending_keys.append(event.timestamp_ns)
        elif event.kind == "candidates_published" and pending_keys:
            key_timestamp = pending_keys.pop(0)
            key_latencies.append((event.timestamp_ns - key_timestamp) / 1_000_000)

    will_appear: list[int] = []
    for event in events:
        if event.kind == "view_will_appear":
            will_appear.append(event.timestamp_ns)
        elif event.kind == "keyboard_view_first_frame" and will_appear:
            start = will_appear[0]
            first_frame_latencies.append((event.timestamp_ns - start) / 1_000_000)
        elif event.kind == "view_did_appear" and will_appear:
            start = will_appear.pop(0)
            cold_latencies.append((event.timestamp_ns - start) / 1_000_000)

    return {
        "events": len(events),
        "key_to_candidates_ms": _summary(key_latencies),
        "cold_presentation_ms": _summary(cold_latencies, include_max=False),
        "first_frame_ms": _summary(first_frame_latencies, include_max=False),
    }


def format_summary(summary: dict) -> str:
    key = summary["key_to_candidates_ms"]
    cold = summary["cold_presentation_ms"]
    return (
        "LATENCY "
        f"keys={key['count']} p50={key['p50_ms']}ms p95={key['p95_ms']}ms max={key['max_ms']}ms "
        f"cold={cold['count']} p50={cold['p50_ms']}ms p95={cold['p95_ms']}ms"
    )
