"""Pair host-observed first input and the keyboard's startup trace."""

from dataclasses import dataclass
from math import ceil
from statistics import median

from tinypy.latency import Event

PAIR_COUNT = 8
LETTER = "n"
APPLE = "apple"
TINYPY = "tinypy"
TRACE_MARKERS = (
    "view_did_load",
    "view_will_appear",
    "keyboard_view_first_frame",
    "view_did_appear",
    "key_touch_received",
    "candidates_published",
)


@dataclass(frozen=True)
class Trial:
    pair: int
    keyboard: str
    focus_start_ns: int
    t_tap: int
    t_key_found: int
    t_key_sent: int
    t_result: int
    pid: int | None = None

    @property
    def elapsed_ns(self) -> int:
        return self.t_result - self.t_tap


def trial_order(run_number: int) -> tuple[str, str]:
    return (APPLE, TINYPY) if run_number % 2 else (TINYPY, APPLE)


def trace_offsets(events: list[Event], trial: Trial) -> dict[str, float | None]:
    """Use the controller shown by this process and the first publication after the key.

    Python and DispatchTime each use the host's Mach uptime on the simulator. A
    load before this focus or a missed log is left blank. SwiftUI's presentation
    completion can arrive after the accessibility result, so allow that marker
    until the next appearance of this process.
    """
    offsets: dict[str, float | None] = dict.fromkeys(TRACE_MARKERS)
    if trial.pid is None:
        return offsets

    load = None
    will = None
    marks = {}
    for event in events:
        timestamp = event.timestamp_ns
        if event.pid != trial.pid or timestamp < trial.focus_start_ns:
            continue
        if event.kind == "view_will_appear":
            if will is not None or timestamp > trial.t_result:
                break
            will = timestamp
            marks[event.kind] = timestamp
        elif event.kind == "view_did_load" and will is None:
            if timestamp <= trial.t_result:
                load = timestamp
        elif will is not None and event.kind in TRACE_MARKERS:
            if (
                event.kind == "candidates_published"
                and "key_touch_received" not in marks
            ):
                continue
            if timestamp <= trial.t_result or event.kind == "view_did_appear":
                marks.setdefault(event.kind, timestamp)
    if load is not None and will is not None:
        offsets["view_did_load"] = 0.0
        offsets.update(
            {name: round((stamp - load) / 1e6, 3) for name, stamp in marks.items()}
        )
    return offsets


def distribution(samples_ns: list[int]) -> dict[str, int | float | None]:
    ordered = sorted(samples_ns)
    count = len(ordered)
    return {
        "count": count,
        "p50_ms": round(median(ordered) / 1e6, 3) if count else None,
        "p95_ms": round(ordered[ceil(count * 0.95) - 1] / 1e6, 3) if count else None,
        "max_ms": round(ordered[-1] / 1e6, 3) if count else None,
    }


def summarize(trials: list[Trial], overhead_ns: dict[str, list[int]]) -> dict:
    pairs: dict[int, dict[str, int]] = {}
    for trial in trials:
        pairs.setdefault(trial.pair, {})[trial.keyboard] = trial.elapsed_ns
    differences = {
        index: pair[TINYPY] - pair[APPLE]
        for index, pair in pairs.items()
        if TINYPY in pair and APPLE in pair
    }
    return {
        "first_usable_ms": {
            keyboard: distribution(
                [t.elapsed_ns for t in trials if t.keyboard == keyboard]
            )
            for keyboard in (APPLE, TINYPY)
        },
        "first_usable_from_focus_start_ms": {
            keyboard: distribution(
                [
                    t.t_result - t.focus_start_ns
                    for t in trials
                    if t.keyboard == keyboard
                ]
            )
            for keyboard in (APPLE, TINYPY)
        },
        "paired_tinypy_minus_apple_ms": {
            **distribution(list(differences.values())),
            "by_pair": {
                index: round(value / 1e6, 3) for index, value in differences.items()
            },
        },
        "harness_queries_ms": {
            "combined": distribution(
                [ns for values in overhead_ns.values() for ns in values]
            ),
            **{
                keyboard: distribution(samples)
                for keyboard, samples in overhead_ns.items()
            },
        },
    }
