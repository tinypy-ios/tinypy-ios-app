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
# One record per finished touch (logKeyTouchFinished in uipanel/Key.swift): event_ms is the
# time between the touch-down and release events, processing_ms the time between handling
# them. It carries no text. The diagnostic build of round 14 appends event_ns, kx, ky and
# handled_ns to the line; they are not read here.
TOUCH_EVENT = "key_touch_finished"
TOUCH_RE = re.compile(
    r"\bevent_ms=(-?\d+) processing_ms=(-?\d+) timer=([01]) outcome=([a-z-]+)"
)
TOUCH_OUTCOMES = ("tap", "hold", "slide", "swipe", "late-tap", "none")
# Diagnostic build of round 14 only: one record per touch that begins, ends or is cancelled
# at the extension's UIKit boundary (keyboard/TouchTrace.swift). batch is the number of
# touches UIKit delivered in the same callback. The build's other new records
# (key_touch_started, key_touch_restart_while_pressed, key_touch_end_orphan) are parsed as
# events and counted nowhere; they are read from latency.ndjson.
UIKIT_TOUCH_EVENT = "uikit_touch"
UIKIT_TOUCH_RE = re.compile(r"\bphase=([a-z]+) serial=\d+ .*\bbatch=(\d+)\b")
UIKIT_TOUCH_PHASES = ("began", "ended", "cancelled")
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
class UikitTouch:
    phase: str
    batch: int


@dataclass(frozen=True)
class Event:
    kind: str
    timestamp_ns: int
    pid: int = 0
    touch: Touch | None = None
    # When the record was logged, in seconds since the epoch; None if the log gave no time.
    logged_at: float | None = None
    uikit_touch: UikitTouch | None = None


def _logged_at(record: dict) -> float | None:
    # `log show --style ndjson` writes "2026-12-03 11:56:38.151744+0000".
    try:
        stamp = datetime.strptime(
            str(record.get("timestamp")), "%Y-%m-%d %H:%M:%S.%f%z"
        )
    except ValueError:
        return None
    return stamp.timestamp()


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


def _uikit_touch(message: str) -> UikitTouch | None:
    fields = UIKIT_TOUCH_RE.search(message)
    if fields is None:
        return None
    return UikitTouch(fields.group(1), int(fields.group(2)))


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
            uikit = _uikit_touch(message) if kind == UIKIT_TOUCH_EVENT else None
            events.append(
                Event(
                    kind,
                    int(timestamp.group(1)),
                    int(pid),
                    touch,
                    _logged_at(record),
                    uikit,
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


def summarize_uikit_touches(events: list[Event]) -> dict:
    """Count the touch records of the UIKit boundary trace by phase.

    `max_batch` is the largest number of touches UIKit delivered in one callback; more than
    one means touches arrived together. A log from a build without the trace gives zero
    counts.
    """
    records = [event for event in events if event.kind == UIKIT_TOUCH_EVENT]
    touches = [event.uikit_touch for event in records if event.uikit_touch is not None]
    phases = dict.fromkeys(UIKIT_TOUCH_PHASES, 0)
    for touch in touches:
        phases[touch.phase] = phases.get(touch.phase, 0) + 1
    return {
        "count": len(touches),
        "unreadable": len(records) - len(touches),
        "phases": phases,
        "max_batch": max((touch.batch for touch in touches), default=None),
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
        "uikit_touches": summarize_uikit_touches(events),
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
