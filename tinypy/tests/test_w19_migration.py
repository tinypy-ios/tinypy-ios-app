"""W19 fixtures for Full Access blacklist transitions and userdb policy."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tinypy" / "tools"))

from rime_blacklist_merge import HEADER, bound_events, event, merge_blacklists, parse_rows


def tsv(*rows: str) -> bytes:
    return ("\n".join([HEADER, *rows]) + "\n").encode("utf-8")


def test_off_to_on_uses_latest_restore_over_group_delete() -> None:
    baseline = tsv("pingguo\t苹果")
    group = tsv()
    private = tsv("pingguo\t苹果")
    merged = merge_blacklists(
        group,
        private,
        baseline,
        [event(100, "D", "pingguo", "苹果"), event(101, "R", "pingguo", "苹果")],
    )
    assert parse_rows(merged) == {}


def test_on_to_off_mirrors_group_state_to_private_fixture() -> None:
    group = tsv("pingguo\t苹果\t2", "nihao\t你好")
    private = tsv("hanyu\t汉语")
    assert parse_rows(merge_blacklists(group, group, None, [])) == parse_rows(group)
    assert parse_rows(merge_blacklists(group, private, None, [])) == (
        parse_rows(group) | parse_rows(private)
    )


def test_on_off_on_recovery_survives_both_launch_orders() -> None:
    baseline = tsv("pingguo\t苹果")
    deleted = tsv()
    restored = tsv("pingguo\t苹果")
    events = [event(200, "D", "pingguo", "苹果"), event(201, "R", "pingguo", "苹果")]
    assert parse_rows(merge_blacklists(deleted, restored, baseline, events)) == {}
    assert parse_rows(merge_blacklists(restored, deleted, baseline, list(reversed(events)))) == {}


def test_off_mode_sync_is_read_only_and_reconciles_when_access_returns() -> None:
    # On: last sync agreed on an empty list; then 苹果 is deleted in the group (event t=100).
    baseline = tsv()
    group = tsv("pingguo\t苹果")
    group_events = [event(100, "D", "pingguo", "苹果")]
    # Off: the keyboard folds the group into its private copy and writes nothing to the group.
    private = merge_blacklists(group, tsv(), baseline, group_events)
    assert parse_rows(private) == parse_rows(group)
    # Still off: 苹果 is recovered by retyping (t=200) and 汉语 is deleted (t=210), privately.
    private = tsv("hanyu\t汉语")
    private_events = [event(200, "R", "pingguo", "苹果"), event(210, "D", "hanyu", "汉语")]
    # On again: the group copy and its log are unchanged; the merge keeps both private decisions.
    merged = merge_blacklists(group, private, baseline, group_events + private_events)
    assert parse_rows(merged) == parse_rows(tsv("hanyu\t汉语"))


def test_latest_decision_wins_and_legacy_rows_keep_two_or_three_columns() -> None:
    baseline = tsv("pingguo\t苹果\t1")
    merged = merge_blacklists(
        tsv(),
        tsv(),
        baseline,
        [event(10, "D", "pingguo", "苹果", 0), event(11, "R", "pingguo", "苹果")],
    )
    assert merged == tsv()
    assert all(
        len(row.split("\t")) in (1, 2, 3)
        for row in merged.decode().splitlines()
        if row and not row.startswith("#")
    )


def test_event_log_keeps_only_unapplied_latest_decisions() -> None:
    baseline = parse_rows(tsv("pingguo\t苹果", "nihao\t你好\t2"))
    events = [
        event(10, "D", "pingguo", "苹果"),
        event(11, "R", "pingguo", "苹果"),
        event(12, "D", "nihao", "你好", 2),
        event(13, "R", "hanyu", "汉语"),
    ]
    bounded = bound_events(events, baseline)
    assert bounded == [event(11, "R", "pingguo", "苹果")]


if __name__ == "__main__":
    for test in (
        test_off_to_on_uses_latest_restore_over_group_delete,
        test_on_to_off_mirrors_group_state_to_private_fixture,
        test_on_off_on_recovery_survives_both_launch_orders,
        test_off_mode_sync_is_read_only_and_reconciles_when_access_returns,
        test_latest_decision_wins_and_legacy_rows_keep_two_or_three_columns,
        test_event_log_keeps_only_unapplied_latest_decisions,
    ):
        test()
    print("6/6 W19 migration checks passed")
