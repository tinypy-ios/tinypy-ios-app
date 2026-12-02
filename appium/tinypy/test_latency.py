import json

from tinypy.latency import format_summary, parse_ndjson, summarize


def records(*rows: tuple[int, str]) -> str:
    return "\n".join(
        json.dumps(
            {
                "eventMessage": message,
                "subsystem": "app.tinypy.ios.Rime",
                "category": "latency",
                "processID": pid,
            }
        )
        for pid, message in rows
    )


def test_parse_and_summarize_recorded_ndjson() -> None:
    summary = summarize(
        parse_ndjson(
            records(
                # Process 1: iOS creates a controller it never shows, then the real one.
                (1, "event=view_did_load t_ns=500000000"),
                (1, "event=view_did_load t_ns=990000000"),
                (1, "event=view_will_appear t_ns=1000000000"),
                (1, "event=keyboard_view_first_frame t_ns=1010000000"),
                (1, "event=view_did_appear t_ns=1020000000"),
                (1, "event=key_touch_received t_ns=2000000000"),
                (1, "event=candidates_published t_ns=2010000000"),
                # A key with no candidate update (space) must not take the next key's update.
                (1, "event=key_touch_received t_ns=2500000000"),
                (1, "event=key_touch_received t_ns=3000000000"),
                (1, "event=candidates_published t_ns=3030000000"),
                # Warm reopening in the same process.
                (1, "event=view_will_appear t_ns=3500000000"),
                (1, "event=view_did_appear t_ns=3540000000"),
                # An update in another process does not answer process 1's key.
                (1, "event=key_touch_received t_ns=3600000000"),
                (2, "event=candidates_published t_ns=3601000000"),
                # Process 2: a cold start after a kill.
                (2, "event=view_did_load t_ns=4000000000"),
                (2, "event=view_will_appear t_ns=4010000000"),
                (2, "event=keyboard_view_first_frame t_ns=4030000000"),
                (2, "event=view_did_appear t_ns=4050000000"),
                # An update long after the key is not its answer.
                (2, "event=key_touch_received t_ns=5000000000"),
                (2, "event=candidates_published t_ns=6500000000"),
            )
        )
    )

    assert summary["processes"] == 2
    assert summary["key_to_candidates_ms"] == {
        "count": 2,
        "p50_ms": 10.0,
        "p95_ms": 30.0,
        "max_ms": 30.0,
    }
    assert summary["keys_without_candidates"] == 2
    assert summary["cold_presentation_ms"] == {
        "count": 2,
        "p50_ms": 30.0,
        "p95_ms": 50.0,
    }
    assert summary["first_frame_ms"] == {"count": 2, "p50_ms": 20.0, "p95_ms": 30.0}
    assert summary["warm_presentation_ms"] == {
        "count": 1,
        "p50_ms": 40.0,
        "p95_ms": 40.0,
    }
    assert format_summary(summary).startswith("LATENCY keys=2")
