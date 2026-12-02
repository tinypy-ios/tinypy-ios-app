import json

from tinypy.latency import format_summary, parse_ndjson, summarize


def test_parse_and_summarize_recorded_ndjson() -> None:
    records = "\n".join(
        json.dumps(
            {
                "eventMessage": message,
                "subsystem": "app.tinypy.ios.Rime",
                "category": "latency",
            }
        )
        for message in (
            "event=view_will_appear t_ns=1000000000",
            "event=keyboard_view_first_frame t_ns=1010000000",
            "event=view_did_appear t_ns=1020000000",
            "event=key_touch_received t_ns=2000000000",
            "event=candidates_published t_ns=2010000000",
            "event=key_touch_received t_ns=3000000000",
            "event=candidates_published t_ns=3030000000",
            "event=view_will_appear t_ns=4000000000",
            "event=keyboard_view_first_frame t_ns=4030000000",
            "event=view_did_appear t_ns=4050000000",
        )
    )

    summary = summarize(parse_ndjson(records))

    assert summary["key_to_candidates_ms"] == {
        "count": 2,
        "p50_ms": 10.0,
        "p95_ms": 30.0,
        "max_ms": 30.0,
    }
    assert summary["cold_presentation_ms"] == {
        "count": 2,
        "p50_ms": 20.0,
        "p95_ms": 50.0,
    }
    assert summary["first_frame_ms"] == {
        "count": 2,
        "p50_ms": 10.0,
        "p95_ms": 30.0,
    }
    assert format_summary(summary).startswith("LATENCY keys=2")
