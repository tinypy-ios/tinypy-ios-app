import json

from tinypy.latency import (
    format_summary,
    parse_expand_toggles,
    parse_log_fields,
    parse_ndjson,
    parse_queue_dispositions,
    summarize,
    summarize_probe_queue,
)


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


def test_parse_and_summarize_probe_queue_dispositions() -> None:
    ndjson = "\n".join(
        json.dumps(
            {
                "timestamp": stamp,
                "processID": pid,
                "eventMessage": message,
            }
        )
        for stamp, pid, message in (
            (
                "2026-12-12 10:00:01.100000+0000",
                42,
                (
                    "event=view_did_appear_gap_ms t_ns=1000 delay_ms=151.5 "
                    "queue_replayed=0 queue_dropped=0"
                ),
            ),
            (
                "2026-12-12 10:00:05.200000+0000",
                42,
                "event=appearance_input_replayed queue_replayed=2",
            ),
            (
                "2026-12-12 10:00:10.100000+0000",
                42,
                (
                    "event=appearance_cancelled reason=document_context_changed "
                    "queue_dropped=1"
                ),
            ),
            (
                "2026-12-12 10:00:10.102000+0000",
                42,
                (
                    "event=view_did_appear_gap_ms t_ns=2000 delay_ms=80.0 "
                    "queue_replayed=0 queue_dropped=1"
                ),
            ),
            (
                "2026-12-12 10:00:10.200000+0000",
                42,
                (
                    "event=appearance_cancelled reason=host_text_did_change "
                    "queue_dropped=2 queue_deferred=1"
                ),
            ),
        )
    )
    assert parse_log_fields(
        "event=appearance_cancelled reason=document_changed queue_dropped=3"
    ) == {
        "event": "appearance_cancelled",
        "reason": "document_changed",
        "queue_dropped": 3,
    }
    records = parse_queue_dispositions(ndjson)
    assert len(records) == 5

    # Probe 1: clean appearance, zero replayed, zero dropped.
    t1 = records[0]["logged_at"]
    matched1, summary1 = summarize_probe_queue(records, start=t1 - 0.5, end=t1 + 0.5)
    assert len(matched1) == 1
    assert summary1["queue_replayed"] == 0
    assert summary1["queue_dropped"] == 0
    assert summary1["queue_reasons"] == []
    assert summary1["queue_events"] == ["view_did_appear_gap_ms"]

    # Probe 2: deferred replay in updateInputDocument.
    t2 = records[1]["logged_at"]
    matched2, summary2 = summarize_probe_queue(records, start=t2 - 0.5, end=t2 + 0.5)
    assert len(matched2) == 1
    assert summary2["queue_replayed"] == 2
    assert summary2["queue_dropped"] == 0

    # Probe 3: viewDidAppear drop (echoed on gap line, not double-counted) + host drop.
    t3 = records[2]["logged_at"]
    matched3, summary3 = summarize_probe_queue(records, start=t3 - 0.5, end=t3 + 0.5)
    assert len(matched3) == 3
    assert summary3["queue_replayed"] == 0
    assert summary3["queue_dropped"] == 3
    assert summary3["queue_reasons"] == [
        "document_context_changed",
        "host_text_did_change",
    ]
    assert summary3["queue_fields"]["queue_deferred"] == 1


def test_parse_expand_toggles_reads_state_and_count() -> None:
    ndjson = "\n".join(
        json.dumps(
            {
                "timestamp": stamp,
                "processID": 99,
                "eventMessage": message,
            }
        )
        for stamp, message in (
            (
                "2026-12-16 12:00:01.100000+0000",
                "event=candidates_expand_toggled t_ns=1000 expanded=1 count=24",
            ),
            (
                "2026-12-16 12:00:01.900000+0000",
                "event=candidates_expand_toggled t_ns=2000 expanded=0 count=24",
            ),
        )
    )
    parsed = parse_expand_toggles(ndjson)
    assert [(item["expanded"], item["count"]) for item in parsed] == [
        (True, 24),
        (False, 24),
    ]
