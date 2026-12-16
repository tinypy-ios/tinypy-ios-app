"""Parse TinyPY keyboard latency records emitted through unified logging."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime

SUBSYSTEM = "app.tinypy.ios.Rime"
CATEGORY = "latency"
LOG_PREDICATE = f'subsystem == "{SUBSYSTEM}" AND category == "{CATEGORY}"'
EVENT_RE = re.compile(r"\bevent=([a-z_]+)\b")
TIMESTAMP_RE = re.compile(r"\bt_ns=(\d+)\b")
LOG_FIELD_RE = re.compile(r"\b([a-z_][a-z0-9_]*)=([^\s]+)")
QUEUE_EVENT_PREFIXES = ("appearance_", "queue_")
# One record per finished touch (logKeyTouchFinished in uipanel/Key.swift): event_ms is the
# time between the touch-down and release events, processing_ms the time between handling
# them. It names no key and carries no text.
TOUCH_EVENT = "key_touch_finished"
TOUCH_RE = re.compile(
    r"\bevent_ms=(-?\d+) processing_ms=(-?\d+) timer=([01]) outcome=([a-z-]+)"
)
TOUCH_OUTCOMES = ("tap", "hold", "slide", "swipe", "late-tap", "none")
# How the keyboard answered a document state that differed from the one it remembered
# (resetForChangedDocument and the polling timer in keyboard/KeyboardViewController.swift).
# The *_skipped and *_deferred events are resets that would have emptied the engine while a
# word was being typed; each record is a name and a time, no text.
RESET_EVENTS = (
    "key_reset",
    "key_reset_skipped",
    "composition_reset",
    "composition_reset_skipped",
    "poll_reset",
    "poll_reset_deferred",
)


# A candidate update more than this long after a key press is not that key's answer.
MAX_KEY_TO_CANDIDATES_NS = 1_000_000_000


@dataclass(frozen=True)
class Touch:
    event_ms: int
    processing_ms: int
    timer_fired: bool
    outcome: str


@dataclass(frozen=True)
class Event:
    kind: str
    timestamp_ns: int
    pid: int = 0
    touch: Touch | None = None
    # When the record was logged, in seconds since the epoch; None if the log gave no time.
    logged_at: float | None = None


def _logged_at(record: dict) -> float | None:
    # `log show --style ndjson` writes "2026-12-03 11:56:38.151744+0000".
    raw = str(record.get("timestamp", ""))
    try:
        stamp = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S.%f%z")
    except ValueError:
        try:
            stamp = datetime.fromisoformat(raw)
        except ValueError:
            return None
    return stamp.timestamp()


def _parse_field_value(raw: str) -> int | float | str:
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    if re.fullmatch(r"-?\d+\.\d+", raw):
        return float(raw)
    return raw


def parse_log_fields(message: str) -> dict[str, int | float | str]:
    """Parse `key=value` tokens from one unified-log eventMessage."""
    return {
        key: _parse_field_value(value) for key, value in LOG_FIELD_RE.findall(message)
    }


def parse_expand_toggles(lines: str) -> list[dict]:
    """Extract `candidates_expand_toggled` records from unified-log ndjson."""
    records: list[dict] = []
    for line in lines.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = record.get("eventMessage") or record.get("message") or ""
        fields = parse_log_fields(message)
        if fields.get("event") != "candidates_expand_toggled":
            continue
        logged_at = _logged_at(record)
        t_ns = fields.get("t_ns")
        if logged_at is None or not isinstance(t_ns, int):
            continue
        expanded = fields.get("expanded")
        count = fields.get("count")
        records.append(
            {
                "logged_at": logged_at,
                "timestamp_ns": t_ns,
                "pid": int(record.get("processID") or 0),
                "expanded": bool(expanded) if isinstance(expanded, int) else None,
                "count": int(count) if isinstance(count, int) else 0,
            }
        )
    return sorted(records, key=lambda item: (item["logged_at"], item["timestamp_ns"]))


def parse_queue_dispositions(lines: str) -> list[dict]:
    """Extract keyboard queue log records (replayed, dropped, cancelled, etc.) from ndjson."""
    records: list[dict] = []
    for line in lines.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = record.get("eventMessage") or record.get("message") or ""
        fields = parse_log_fields(message)
        event = str(fields.get("event", ""))
        if not (
            any(key.startswith("queue_") for key in fields)
            or event.startswith(QUEUE_EVENT_PREFIXES)
        ):
            continue
        logged_at = _logged_at(record)
        if logged_at is None:
            continue
        records.append(
            {
                "logged_at": logged_at,
                "pid": int(record.get("processID") or 0),
                "message": message,
                "fields": fields,
            }
        )
    return records


def summarize_probe_queue(
    records: list[dict], *, start: float, end: float
) -> tuple[list[dict], dict]:
    """Filter queue log records to [start, end] and aggregate per-probe queue fields."""
    matched: list[dict] = []
    queue_replayed = 0
    dropped_cancelled = 0
    dropped_gap = 0
    dropped_other = 0
    queue_reasons: list[str] = []
    queue_events: list[str] = []
    queue_fields: dict[str, int | float | list[str]] = {
        "queue_replayed": 0,
        "queue_dropped": 0,
    }
    for item in records:
        when = item["logged_at"]
        if not (start <= when <= end):
            continue
        fields = item["fields"]
        matched.append(
            {
                "pid": item["pid"],
                "message": item["message"],
                "since_request_ms": round((when - start) * 1000, 2),
                "fields": fields,
            }
        )
        event = fields.get("event")
        if isinstance(event, str):
            queue_events.append(event)
        reason = fields.get("reason")
        if isinstance(reason, str):
            queue_reasons.append(reason)
        replayed = fields.get("queue_replayed")
        if isinstance(replayed, int):
            queue_replayed += replayed
        dropped = fields.get("queue_dropped")
        if isinstance(dropped, int):
            # viewDidAppear logs appearance_cancelled inside replayQueuedInputEvents and
            # echoes the same count on view_did_appear_gap_ms; avoid double-counting it.
            if event == "appearance_cancelled":
                dropped_cancelled += dropped
            elif event == "view_did_appear_gap_ms":
                dropped_gap += dropped
            else:
                dropped_other += dropped
        for key, value in fields.items():
            if not key.startswith("queue_") or key in (
                "queue_replayed",
                "queue_dropped",
            ):
                continue
            if isinstance(value, (int, float)):
                previous = queue_fields.get(key, 0)
                if isinstance(previous, (int, float)):
                    queue_fields[key] = previous + value
            else:
                bucket = queue_fields.setdefault(key, [])
                if isinstance(bucket, list):
                    bucket.append(str(value))
    queue_dropped = max(dropped_cancelled, dropped_gap) + dropped_other
    queue_fields["queue_replayed"] = queue_replayed
    queue_fields["queue_dropped"] = queue_dropped
    summary = {
        "queue_replayed": queue_replayed,
        "queue_dropped": queue_dropped,
        "queue_reasons": queue_reasons,
        "queue_events": queue_events,
        "queue_fields": queue_fields,
    }
    return matched, summary


def _touch(message: str) -> Touch | None:
    fields = TOUCH_RE.search(message)
    if fields is None:
        return None
    return Touch(
        int(fields.group(1)),
        int(fields.group(2)),
        fields.group(3) == "1",
        fields.group(4),
    )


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
            pid = record.get("processID") or 0
            kind = event.group(1)
            touch = _touch(message) if kind == TOUCH_EVENT else None
            events.append(
                Event(
                    kind, int(timestamp.group(1)), int(pid), touch, _logged_at(record)
                )
            )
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


def summarize_touches(events: list[Event]) -> dict:
    """Count finished touches by outcome and measure how late they were handled.

    `late-tap` is a short tap the long-press timer overtook, which the keyboard typed as a
    tap all the same. `handling_delay_ms` is processing time minus event time per touch: how
    much longer the keyboard took to handle the release than the finger took to lift.
    A log from a build without these records gives zero counts.
    """
    records = [event for event in events if event.kind == TOUCH_EVENT]
    touches = [event.touch for event in records if event.touch is not None]
    outcomes = dict.fromkeys(TOUCH_OUTCOMES, 0)
    for touch in touches:
        outcomes[touch.outcome] = outcomes.get(touch.outcome, 0) + 1
    delays = [float(touch.processing_ms - touch.event_ms) for touch in touches]
    return {
        "count": len(touches),
        "unreadable": len(records) - len(touches),
        "outcomes": outcomes,
        "late_taps": outcomes["late-tap"],
        "timer_fired": sum(touch.timer_fired for touch in touches),
        "handling_delay_ms": {
            "count": len(delays),
            "p95_ms": _percentile(delays, 0.95) if delays else None,
            "max_ms": round(max(delays), 3) if delays else None,
        },
    }


def touches_between(events: list[Event], start: float, end: float) -> dict:
    """The finished touches logged from `start` to `end` (seconds since the epoch).

    For one typing request: how many touches the keyboard saw for the taps asked for, and
    how long each lasted. Records without a log time are left out.
    """
    touches = [
        event.touch
        for event in events
        if event.kind == TOUCH_EVENT
        and event.touch is not None
        and event.logged_at is not None
        and start <= event.logged_at <= end
    ]
    outcomes: dict[str, int] = {}
    for touch in touches:
        outcomes[touch.outcome] = outcomes.get(touch.outcome, 0) + 1
    return {
        "count": len(touches),
        "event_ms": [touch.event_ms for touch in touches],
        "outcomes": outcomes,
    }


def summarize_resets(events: list[Event]) -> dict:
    """Count the keyboard's answers to a changed document state, by event name.

    A log from a build without these records gives zero counts.
    """
    counts = dict.fromkeys(RESET_EVENTS, 0)
    for event in events:
        if event.kind in counts:
            counts[event.kind] += 1
    return counts


def summarize(events: list[Event]) -> dict:
    """Pair events within one keyboard process only.

    Keys: each candidate update answers the latest key press in the same process, if it
    came within MAX_KEY_TO_CANDIDATES_NS; a key with no update (space, return, a commit) is
    dropped instead of being paired with a later key's update.
    Cold: from the last viewDidLoad before a process first appears (it runs the first-load migration and
    starts the engine) to that process's first viewDidAppear. Warm: later reopenings in the
    same process, viewWillAppear to viewDidAppear.
    """
    pending_key: dict[int, int] = {}
    key_latencies = []
    unanswered_keys = 0
    for event in events:
        if event.kind == "key_touch_received":
            if event.pid in pending_key:
                unanswered_keys += 1
            pending_key[event.pid] = event.timestamp_ns
        elif event.kind == "candidates_published" and event.pid in pending_key:
            elapsed = event.timestamp_ns - pending_key.pop(event.pid)
            if elapsed <= MAX_KEY_TO_CANDIDATES_NS:
                key_latencies.append(elapsed / 1_000_000)
            else:
                unanswered_keys += 1

    loaded: dict[int, int] = {}
    appeared: set[int] = set()
    will_appear: dict[int, int] = {}
    cold_latencies = []
    first_frame_latencies = []
    warm_latencies = []
    for event in events:
        pid = event.pid
        if event.kind == "view_did_load":
            # iOS can create a controller it never shows; time from the last load before
            # the process first appears.
            if pid not in appeared:
                loaded[pid] = event.timestamp_ns
        elif event.kind == "view_will_appear":
            will_appear[pid] = event.timestamp_ns
        elif (
            event.kind == "keyboard_view_first_frame"
            and pid in loaded
            and pid not in appeared
        ):
            first_frame_latencies.append((event.timestamp_ns - loaded[pid]) / 1_000_000)
        elif event.kind == "view_did_appear":
            if pid in loaded and pid not in appeared:
                cold_latencies.append((event.timestamp_ns - loaded[pid]) / 1_000_000)
                appeared.add(pid)
            elif pid in will_appear:
                warm_latencies.append(
                    (event.timestamp_ns - will_appear[pid]) / 1_000_000
                )
            will_appear.pop(pid, None)

    return {
        "events": len(events),
        "processes": len({event.pid for event in events}),
        "key_to_candidates_ms": _summary(key_latencies),
        "keys_without_candidates": unanswered_keys,
        "cold_presentation_ms": _summary(cold_latencies, include_max=False),
        "first_frame_ms": _summary(first_frame_latencies, include_max=False),
        "warm_presentation_ms": _summary(warm_latencies, include_max=False),
        "touches": summarize_touches(events),
        "document_resets": summarize_resets(events),
        "method": (
            "per keyboard process; key = latest key press to the next candidate update within "
            "1 s; cold = last viewDidLoad to first viewDidAppear of a new process; warm = "
            "later viewWillAppear to viewDidAppear"
        ),
    }


def format_touches(summary: dict) -> str:
    touches = summary["touches"]
    delay = touches["handling_delay_ms"]
    counts = " ".join(
        f"{outcome}={count}" for outcome, count in touches["outcomes"].items()
    )
    return (
        f"TOUCHES count={touches['count']} {counts} timer_fired={touches['timer_fired']} "
        f"handling_delay p95={delay['p95_ms']}ms max={delay['max_ms']}ms"
    )


def format_resets(summary: dict) -> str:
    counts = " ".join(
        f"{name}={count}" for name, count in summary["document_resets"].items()
    )
    return f"RESETS {counts}"


def format_summary(summary: dict) -> str:
    key = summary["key_to_candidates_ms"]
    cold = summary["cold_presentation_ms"]
    return (
        "LATENCY "
        f"keys={key['count']} p50={key['p50_ms']}ms p95={key['p95_ms']}ms max={key['max_ms']}ms "
        f"cold={cold['count']} p50={cold['p50_ms']}ms p95={cold['p95_ms']}ms"
    )
