import json

from tinypy.first_input import (
    APPLE,
    TINYPY,
    TRACE_MARKERS,
    Trial,
    distribution,
    summarize,
    trace_offsets,
    trial_order,
)
from tinypy.latency import parse_ndjson


def trial(pair: int, keyboard: str, elapsed_ms: int, pid: int | None = None) -> Trial:
    return Trial(
        pair,
        keyboard,
        1_000_000_000,
        1_100_000_000,
        1_110_000_000,
        1_120_000_000,
        1_100_000_000 + elapsed_ms * 1_000_000,
        pid,
    )


def test_trace_selects_the_shown_controller_and_first_publication_after_dispatch() -> (
    None
):
    rows = (
        (7, 950, "view_did_load"),  # from before this trial
        (7, 1010, "view_did_load"),  # an abandoned controller
        (7, 1020, "view_did_load"),
        (7, 1040, "view_will_appear"),
        (7, 1045, "candidates_published"),  # idle panel at appearance
        (7, 1090, "keyboard_view_first_frame"),
        (7, 1115, "key_touch_received"),
        (8, 1116, "candidates_published"),  # another process
        (7, 1125, "candidates_published"),
        (7, 1155, "candidates_published"),
        (
            7,
            1180,
            "view_did_appear",
        ),  # presentation animation can finish after usable input
        (7, 1300, "view_will_appear"),
    )
    ndjson = "\n".join(
        json.dumps(
            {"processID": pid, "eventMessage": f"event={event} t_ns={ms * 1_000_000}"}
        )
        for pid, ms, event in reversed(rows)
    )
    events = parse_ndjson(ndjson)
    assert trace_offsets(events, trial(1, TINYPY, 50, pid=7)) == {
        "view_did_load": 0,
        "view_will_appear": 20,
        "keyboard_view_first_frame": 70,
        "view_did_appear": 160,
        "key_touch_received": 95,
        "candidates_published": 105,
    }
    assert trace_offsets(events, trial(1, TINYPY, 50, pid=8)) == dict.fromkeys(
        TRACE_MARKERS
    )
    assert (
        trace_offsets(events, trial(1, TINYPY, 23, pid=7))["candidates_published"]
        is None
    )


def test_summary_compares_complete_pairs_and_keeps_negative_differences() -> None:
    trials = [
        trial(1, APPLE, 150),
        trial(1, TINYPY, 300),
        trial(2, APPLE, 200),
        trial(2, TINYPY, 100),
        trial(3, APPLE, 900),  # incomplete third pair
    ]
    summary = summarize(trials, {APPLE: [30_000_000], TINYPY: [40_000_000, 50_000_000]})
    assert summary["first_usable_ms"][APPLE] == {
        "count": 3,
        "p50_ms": 200,
        "p95_ms": 900,
        "max_ms": 900,
    }
    assert summary["paired_tinypy_minus_apple_ms"] == {
        "count": 2,
        "p50_ms": 25,
        "p95_ms": 150,
        "max_ms": 150,
        "by_pair": {1: 150, 2: -100},
    }
    assert summary["first_usable_from_focus_start_ms"][APPLE]["p50_ms"] == 300
    assert summary["harness_queries_ms"]["combined"] == {
        "count": 3,
        "p50_ms": 40,
        "p95_ms": 50,
        "max_ms": 50,
    }
    assert summary["harness_queries_ms"][TINYPY]["p50_ms"] == 45


def test_empty_overhead_and_run_parity() -> None:
    summary = summarize([], {APPLE: [], TINYPY: []})
    assert summary["harness_queries_ms"]["combined"] == {
        "count": 0,
        "p50_ms": None,
        "p95_ms": None,
        "max_ms": None,
    }
    assert distribution([index * 1_000_000 for index in range(1, 9)]) == {
        "count": 8,
        "p50_ms": 4.5,
        "p95_ms": 8,
        "max_ms": 8,
    }
    assert trial_order(17) == (APPLE, TINYPY)
    assert trial_order(18) == (TINYPY, APPLE)
