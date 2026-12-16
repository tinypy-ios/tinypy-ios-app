"""Host tests for T7 timing guards: slow WebDriver calls repeat, slow keyboards fail at once."""

from __future__ import annotations

import json
from pathlib import Path
from xml.etree import ElementTree

import pytest

from appium.tinypy import retries, timing_guards

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "appium" / "tinypy"


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def retry_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    lines: list[str] = []
    monkeypatch.setattr(retries, "_state", {"folder": None, "emit": None})
    retries.start(tmp_path, lines.append)
    return lines


def saved_retries(folder: Path) -> list[dict]:
    return json.loads((folder / retries.RETRIES_FILE).read_text(encoding="utf-8"))


# --- 1. Delete confirmation (2.0 s display, 1.2 s product deadline) ---


def test_delete_notice_fast_call_and_fast_product_passes_once(
    retry_log: list[str], tmp_path: Path
) -> None:
    clock = FakeClock()

    def tap() -> None:
        clock.advance(0.45)

    def query() -> bool:
        clock.advance(0.20)
        return True

    evidence = timing_guards.observe_transient_notice(
        tap,
        query,
        expected_label="已删除「苹果」",
        deadline_sec=1.2,
        display_sec=2.0,
        clock=clock,
    )
    assert evidence["passed"] is True
    assert evidence["observed"] == "已删除「苹果」"
    assert evidence["tap_response_ms"] == 450.0
    assert evidence["post_tap_ms"] == 200.0
    assert evidence["polls"] == 1
    assert evidence["slow_call"] is False
    assert saved_retries(tmp_path) == []
    assert retry_log == []


def test_delete_notice_duo_inner_slow_tap_still_polls_and_passes_when_visible(
    retry_log: list[str], tmp_path: Path
) -> None:
    """Exact duo-inner replay: tap took 2208.2 ms before returning, notice is still up."""
    clock = FakeClock()
    queried = 0

    def tap() -> None:
        clock.advance(2.2082)

    def query() -> bool:
        nonlocal queried
        queried += 1
        clock.advance(0.18)
        return True

    evidence = timing_guards.observe_transient_notice(
        tap,
        query,
        expected_label="已删除「苹果」",
        deadline_sec=1.2,
        display_sec=2.0,
        clock=clock,
    )
    assert queried == 1
    assert evidence["passed"] is True
    assert evidence["observed"] == "已删除「苹果」"
    assert evidence["tap_response_ms"] == 2208.2
    assert evidence["post_tap_ms"] == 180.0
    assert saved_retries(tmp_path) == []
    assert retry_log == []


def test_delete_notice_slow_tap_outlasting_display_repeats_and_records(
    retry_log: list[str], tmp_path: Path
) -> None:
    """Slow WDA tap (>2.0 s) misses the vanished notice -> repeats, records, passes on retry."""
    calls: list[int] = []

    def run_attempt(attempt: int) -> dict[str, object]:
        calls.append(attempt)
        clock = FakeClock()
        if attempt == 1:
            # Tap alone took 2.3 s; 2.0 s notice already faded before AX polled.
            ev = timing_guards.observe_transient_notice(
                lambda: clock.advance(2.3),
                lambda: (clock.advance(0.25), False)[1],
                expected_label="已删除「苹果」",
                clock=clock,
            )
            ev["word"] = "苹果"
            return ev
        ev = timing_guards.observe_transient_notice(
            lambda: clock.advance(0.5),
            lambda: (clock.advance(0.2), True)[1],
            expected_label="已删除「评过」",
            clock=clock,
        )
        ev["word"] = "评过"
        return ev

    result = timing_guards.retry_transient_notice(run_attempt)
    assert result["passed"] is True
    assert result["attempt"] == 2
    assert calls == [1, 2]
    entries = saved_retries(tmp_path)
    assert len(entries) == 1
    assert entries[0]["what"] == "delete confirmation"
    assert (entries[0]["attempt"], entries[0]["max_attempts"]) == (1, 3)
    assert entries[0]["word"] == "苹果"
    assert entries[0]["tap_response_ms"] == 2300.0
    assert len(retry_log) == 1 and retry_log[0].startswith("RETRY ")


def test_delete_notice_single_slow_query_straddling_deadline_repeats(
    retry_log: list[str], tmp_path: Path
) -> None:
    """First query alone took 1.4 s and returned True -> WDA obscured 1.2 s -> retry."""
    calls: list[int] = []

    def run_attempt(attempt: int) -> dict[str, object]:
        calls.append(attempt)
        clock = FakeClock()
        if attempt == 1:
            return timing_guards.observe_transient_notice(
                lambda: clock.advance(0.3),
                lambda: (clock.advance(1.4), True)[1],
                expected_label="已删除「苹果」",
                clock=clock,
            )
        return timing_guards.observe_transient_notice(
            lambda: clock.advance(0.3),
            lambda: (clock.advance(0.2), True)[1],
            expected_label="已删除「评过」",
            clock=clock,
        )

    result = timing_guards.retry_transient_notice(run_attempt)
    assert result["passed"] is True
    assert calls == [1, 2]
    assert len(saved_retries(tmp_path)) == 1


def test_delete_notice_slow_calls_exhausted_after_three_attempts_fails(
    retry_log: list[str], tmp_path: Path
) -> None:
    calls: list[int] = []

    def run_attempt(attempt: int) -> dict[str, object]:
        calls.append(attempt)
        clock = FakeClock()
        return timing_guards.observe_transient_notice(
            lambda: clock.advance(2.4),
            lambda: (clock.advance(0.2), False)[1],
            expected_label="已删除「苹果」",
            clock=clock,
        )

    with pytest.raises(AssertionError, match="after 3 attempts"):
        timing_guards.retry_transient_notice(run_attempt)
    assert calls == [1, 2, 3]
    entries = saved_retries(tmp_path)
    assert [e["attempt"] for e in entries] == [1, 2]
    assert all(e["max_attempts"] == 3 for e in entries)
    assert len(retry_log) == 2


def test_delete_notice_slow_or_missing_product_fails_at_once_without_retry(
    retry_log: list[str], tmp_path: Path
) -> None:
    """Fast WDA calls + missing/late notice -> product defect -> fails on attempt 1."""
    calls: list[int] = []

    def run_attempt(attempt: int) -> dict[str, object]:
        calls.append(attempt)
        clock = FakeClock()
        return timing_guards.observe_transient_notice(
            lambda: clock.advance(0.35),
            lambda: (clock.advance(0.20), False)[1],
            expected_label="已删除「苹果」",
            clock=clock,
        )

    with pytest.raises(AssertionError, match=r"within 1\.2 s"):
        timing_guards.retry_transient_notice(run_attempt)
    assert calls == [1]
    assert saved_retries(tmp_path) == []
    assert retry_log == []


def test_delete_notice_late_product_with_fast_polls_fails_at_once(
    retry_log: list[str], tmp_path: Path
) -> None:
    """Notice appears at 1.35 s (>1.2 s deadline) while WDA polls take 0.2 s each."""
    calls: list[int] = []

    def run_attempt(attempt: int) -> dict[str, object]:
        calls.append(attempt)
        clock = FakeClock()
        polls = 0

        def query() -> bool:
            nonlocal polls
            polls += 1
            clock.advance(0.20)
            # Appears only after 1.35 s (poll 7 starts at 1.20 s -> loop stops at 1.20 s)
            return polls >= 7

        return timing_guards.observe_transient_notice(
            lambda: clock.advance(0.25),
            query,
            expected_label="已删除「苹果」",
            clock=clock,
        )

    with pytest.raises(AssertionError, match=r"within 1\.2 s"):
        timing_guards.retry_transient_notice(run_attempt)
    assert calls == [1]
    assert saved_retries(tmp_path) == []
    assert retry_log == []


def test_delete_notice_barely_late_product_at_1250ms_with_fast_polls_fails_at_once(
    retry_log: list[str], tmp_path: Path
) -> None:
    """Notice appears on poll 7 (0.18 s/poll -> finishes at 1.26 s > 1.2 s) -> fails at once."""
    calls: list[int] = []

    def run_attempt(attempt: int) -> dict[str, object]:
        calls.append(attempt)
        clock = FakeClock()
        polls = 0

        def query() -> bool:
            nonlocal polls
            polls += 1
            clock.advance(0.18)
            # 6 polls = 1.08 s (< 1.2 s), poll 7 starts at 1.08 s, ends at 1.26 s -> True
            return polls == 7

        return timing_guards.observe_transient_notice(
            lambda: clock.advance(0.25),
            query,
            expected_label="已删除「苹果」",
            clock=clock,
        )

    with pytest.raises(AssertionError, match=r"within 1\.2 s"):
        timing_guards.retry_transient_notice(run_attempt)
    assert calls == [1]
    assert saved_retries(tmp_path) == []
    assert retry_log == []


# --- 2. Recovery pair (8.0 s product window) ---


def test_recovery_pair_fast_passes_once(retry_log: list[str], tmp_path: Path) -> None:
    calls: list[int] = []

    def run_attempt(attempt: int) -> dict[str, object]:
        calls.append(attempt)
        return timing_guards.evaluate_recovery_pair(
            pair=2,
            gap_sec=4.3,
            wd_calls_sec=4.3,
            modes=["search", "labelled-first-page"],
            window_sec=8.0,
        )

    result = timing_guards.retry_recovery_pair(run_attempt, pair=2, window_sec=8.0)
    assert result["passed"] is True
    assert result["attempts"] == 1
    assert calls == [1]
    assert saved_retries(tmp_path) == []
    assert retry_log == []


def test_recovery_pair_simulator1_slow_wda_repeats_and_passes(
    retry_log: list[str], tmp_path: Path
) -> None:
    """Exact simulator (1) replay: 9.1 s gap spent entirely inside WDA calls -> retries."""
    calls: list[int] = []

    def run_attempt(attempt: int) -> dict[str, object]:
        calls.append(attempt)
        if attempt == 1:
            return timing_guards.evaluate_recovery_pair(
                pair=2,
                gap_sec=9.1,
                wd_calls_sec=9.1,
                modes=["search", "labelled-first-page"],
                window_sec=8.0,
                negative_polls=0,
                product_wait_sec=0.0,
            )
        return timing_guards.evaluate_recovery_pair(
            pair=2,
            gap_sec=4.1,
            wd_calls_sec=4.1,
            modes=["search", "labelled-first-page"],
            window_sec=8.0,
            negative_polls=0,
            product_wait_sec=0.0,
        )

    result = timing_guards.retry_recovery_pair(run_attempt, pair=2, window_sec=8.0)
    assert result["passed"] is True
    assert result["attempts"] == 2
    assert result["gap_seconds"] == 4.1
    assert calls == [1, 2]
    entries = saved_retries(tmp_path)
    assert len(entries) == 1
    assert entries[0]["what"] == "recovery pair 2"
    assert (entries[0]["attempt"], entries[0]["max_attempts"]) == (1, 3)
    assert entries[0]["gap_seconds"] == 9.1
    assert entries[0]["wd_calls_seconds"] == 9.1
    assert entries[0]["product_wait_seconds"] == 0.0
    assert len(retry_log) == 1 and retry_log[0].startswith("RETRY ")


def test_recovery_pair_slow_wda_exhausted_after_three_attempts_fails(
    retry_log: list[str], tmp_path: Path
) -> None:
    calls: list[int] = []

    def run_attempt(attempt: int) -> dict[str, object]:
        calls.append(attempt)
        return timing_guards.evaluate_recovery_pair(
            pair=2,
            gap_sec=9.2,
            wd_calls_sec=9.1,
            modes=["search", "labelled-first-page"],
            window_sec=8.0,
        )

    with pytest.raises(AssertionError, match="after 3 attempts"):
        timing_guards.retry_recovery_pair(run_attempt, pair=2, window_sec=8.0)
    assert calls == [1, 2, 3]
    entries = saved_retries(tmp_path)
    assert [e["attempt"] for e in entries] == [1, 2]
    assert len(retry_log) == 2


def test_recovery_pair_slow_keyboard_fails_at_once_without_retry(
    retry_log: list[str], tmp_path: Path
) -> None:
    """Fast WDA calls (1.7 s) + slow keyboard (6.8 s of negative polls) -> fails at once."""
    calls: list[int] = []

    def run_attempt(attempt: int) -> dict[str, object]:
        calls.append(attempt)
        return timing_guards.evaluate_recovery_pair(
            pair=2,
            gap_sec=8.5,
            wd_calls_sec=1.7,
            modes=["search", "labelled-first-page"],
            window_sec=8.0,
            negative_polls=18,
            product_wait_sec=6.8,
        )

    with pytest.raises(AssertionError, match="exceeded the 8s window"):
        timing_guards.retry_recovery_pair(run_attempt, pair=2, window_sec=8.0)
    assert calls == [1]
    assert saved_retries(tmp_path) == []
    assert retry_log == []


def test_recovery_pair_mixed_wda_under_window_and_slow_keyboard_fails_at_once(
    retry_log: list[str], tmp_path: Path
) -> None:
    """WDA took 5.3 s (<=8 s), keyboard added 3.5 s -> gap 8.8 s -> fails at once."""
    calls: list[int] = []

    def run_attempt(attempt: int) -> dict[str, object]:
        calls.append(attempt)
        return timing_guards.evaluate_recovery_pair(
            pair=1,
            gap_sec=8.8,
            wd_calls_sec=5.3,
            modes=["search", "labelled-first-page"],
            window_sec=8.0,
            negative_polls=10,
            product_wait_sec=3.5,
        )

    with pytest.raises(AssertionError, match="exceeded the 8s window"):
        timing_guards.retry_recovery_pair(run_attempt, pair=1, window_sec=8.0)
    assert calls == [1]
    assert saved_retries(tmp_path) == []
    assert retry_log == []


def test_poll_with_timing_separates_immediate_hit_from_product_wait() -> None:
    # Immediate hit on poll #1: negative_wait_sec == 0, winning_poll_sec == 1.8 s
    clock = FakeClock()
    hit, stats = timing_guards.poll_with_timing(
        lambda: (clock.advance(1.8), "果")[1],
        timeout=4.0,
        clock=clock,
        sleep=clock.advance,
    )
    assert hit == "果"
    assert stats["polls"] == 1
    assert stats["negative_polls"] == 0
    assert stats["negative_wait_sec"] == 0.0
    assert stats["winning_poll_sec"] == pytest.approx(1.8)

    # Slow keyboard: 4 negative polls (0.2 s each + 0.1 s sleep) before hit on poll #5
    clock2 = FakeClock()
    count = 0

    def slow_probe() -> str | None:
        nonlocal count
        count += 1
        clock2.advance(0.2)
        return "果" if count == 5 else None

    hit2, stats2 = timing_guards.poll_with_timing(
        slow_probe,
        timeout=4.0,
        clock=clock2,
        sleep=clock2.advance,
        interval=0.1,
    )
    assert hit2 == "果"
    assert stats2["polls"] == 5
    assert stats2["negative_polls"] == 4
    assert stats2["winning_poll_sec"] == pytest.approx(0.2)
    assert stats2["negative_wait_sec"] == pytest.approx(1.2)

    # Ignored exception is treated as a negative poll and retried
    class StaleError(Exception):
        pass

    clock3 = FakeClock()
    seen = 0

    def flaky_probe() -> str:
        nonlocal seen
        seen += 1
        clock3.advance(0.1)
        if seen == 1:
            raise StaleError("stale")
        return "果"

    hit3, stats3 = timing_guards.poll_with_timing(
        flaky_probe,
        timeout=4.0,
        clock=clock3,
        sleep=clock3.advance,
        interval=0.05,
        ignored_exceptions=(StaleError,),
    )
    assert hit3 == "果"
    assert stats3["polls"] == 2


# --- 3. Settings -> Apps empty CollectionView vs populated list ---


def test_settings_apps_list_loaded_distinguishes_empty_and_populated_xml() -> None:
    empty_iphone = ElementTree.fromstring(
        """<AppiumAUT><XCUIElementTypeApplication name="Settings">
        <XCUIElementTypeNavigationBar name="Apps"/>
        <XCUIElementTypeCollectionView><XCUIElementTypeOther/></XCUIElementTypeCollectionView>
        </XCUIElementTypeApplication></AppiumAUT>"""
    )
    assert timing_guards.settings_apps_list_loaded(empty_iphone) is False

    populated_iphone = ElementTree.fromstring(
        """<AppiumAUT><XCUIElementTypeApplication name="Settings">
        <XCUIElementTypeNavigationBar name="Apps"/>
        <XCUIElementTypeCollectionView>
            <XCUIElementTypeCell><XCUIElementTypeButton name="com.apple.mobilesafari"/></XCUIElementTypeCell>
        </XCUIElementTypeCollectionView>
        </XCUIElementTypeApplication></AppiumAUT>"""
    )
    assert timing_guards.settings_apps_list_loaded(populated_iphone) is True

    # Duo split-view: sidebar CV[0] has cells, detail Apps CV[1] is empty vs populated.
    duo_empty_detail = ElementTree.fromstring(
        """<AppiumAUT><XCUIElementTypeApplication name="Settings">
        <XCUIElementTypeCollectionView><XCUIElementTypeCell/></XCUIElementTypeCollectionView>
        <XCUIElementTypeCollectionView><XCUIElementTypeOther/></XCUIElementTypeCollectionView>
        </XCUIElementTypeApplication></AppiumAUT>"""
    )
    assert timing_guards.settings_apps_list_loaded(duo_empty_detail) is False

    duo_loaded_detail = ElementTree.fromstring(
        """<AppiumAUT><XCUIElementTypeApplication name="Settings">
        <XCUIElementTypeCollectionView><XCUIElementTypeCell/></XCUIElementTypeCollectionView>
        <XCUIElementTypeCollectionView>
            <XCUIElementTypeCell><XCUIElementTypeButton name="app.tinypy.ios"/></XCUIElementTypeCell>
        </XCUIElementTypeCollectionView>
        </XCUIElementTypeApplication></AppiumAUT>"""
    )
    assert timing_guards.settings_apps_list_loaded(duo_loaded_detail) is True


def test_settings_apps_empty_list_retries_but_populated_missing_tinypy_fails_at_once(
    retry_log: list[str], tmp_path: Path
) -> None:
    # Empty Preferences Apps list -> relaunches and succeeds on attempt 2.
    relaunch_count = 0
    attempts: list[int] = []

    def relaunch() -> None:
        nonlocal relaunch_count
        relaunch_count += 1

    def open_and_scan_empty_once(attempt: int) -> tuple[bool, bool]:
        attempts.append(attempt)
        return (False, False) if attempt == 1 else (True, True)

    assert timing_guards.retry_settings_apps_list(open_and_scan_empty_once, relaunch)
    assert attempts == [1, 2]
    assert relaunch_count == 1
    entries = saved_retries(tmp_path)
    assert len(entries) == 1
    assert entries[0]["what"] == "Settings Apps list"

    # Populated Apps list without TinyPY -> fails immediately with NO retry!
    attempts2: list[int] = []
    relaunch2 = 0

    def open_and_scan_populated_missing(attempt: int) -> tuple[bool, bool]:
        attempts2.append(attempt)
        return (False, True)

    def count_relaunch2() -> None:
        nonlocal relaunch2
        relaunch2 += 1

    assert not timing_guards.retry_settings_apps_list(
        open_and_scan_populated_missing, count_relaunch2
    )
    assert attempts2 == [1]
    assert relaunch2 == 0
    assert len(saved_retries(tmp_path)) == 1

    # Always empty -> stops after 3 attempts (2 retries recorded) and returns False.
    attempts3: list[int] = []
    relaunch3 = 0

    def count_relaunch3() -> None:
        nonlocal relaunch3
        relaunch3 += 1

    assert not timing_guards.retry_settings_apps_list(
        lambda a: (attempts3.append(a), (False, False))[1], count_relaunch3
    )
    assert attempts3 == [1, 2, 3]
    assert relaunch3 == 2
    assert len(saved_retries(tmp_path)) == 3


# --- 4. wait_for_idle_zero restores setting even on error ---


def test_wait_for_idle_zero_sets_and_restores_on_error() -> None:
    class FakeDriver:
        def __init__(self) -> None:
            self.updates: list[dict] = []
            self.current = {"waitForIdleTimeout": 1}

        def get_settings(self) -> dict:
            return dict(self.current)

        def update_settings(self, values: dict) -> None:
            self.updates.append(dict(values))
            self.current.update(values)

    driver = FakeDriver()
    with (
        pytest.raises(RuntimeError, match="boom"),
        timing_guards.wait_for_idle_zero(driver),
    ):
        assert driver.current["waitForIdleTimeout"] == 0
        raise RuntimeError("boom")
    assert driver.updates == [{"waitForIdleTimeout": 0}, {"waitForIdleTimeout": 1}]
    assert driver.current["waitForIdleTimeout"] == 1


# --- 5. Scenario wiring and unchanged product deadlines ---


def test_product_deadlines_unchanged_and_scenarios_wired_through_timing_guards() -> (
    None
):
    screens = (E2E / "test_screens.py").read_text(encoding="utf-8")
    typing_src = (E2E / "test_typing.py").read_text(encoding="utf-8")
    full_access = (E2E / "test_full_access.py").read_text(encoding="utf-8")

    # Product deadlines remain untouched.
    assert "DELETE_WINDOW = 2.0" in screens
    assert "DELETE_APPEAR = 1.2" in screens
    assert "RECOVERY_WINDOW_SEC = 8" in typing_src

    # Delete confirmation and Settings Apps list use timing_guards.
    assert "timing_guards.observe_transient_notice(" in screens
    assert "timing_guards.retry_transient_notice(" in screens
    assert "timing_guards.retry_settings_apps_list(" in screens
    assert "timing_guards.settings_apps_list_loaded(" in screens

    # All three recovery pair loops use timing_guards (and wait_for_idle_zero).
    assert "timing_guards.retry_recovery_pair(" in typing_src
    assert "timing_guards.wait_for_idle_zero(driver)" in typing_src
    assert "pick_from_pages_timed(" in typing_src
    assert full_access.count("timing_guards.retry_recovery_pair(") == 2
    assert full_access.count("timing_guards.wait_for_idle_zero(driver)") >= 2
    assert full_access.count("typing.pick_from_pages_timed(") == 2

    # The genuine keyboard freeze in screens (largest) (tinypy-expanded) is NOT retried.
    expanded_block = screens[
        screens.index('with self.step("tinypy-expanded"):') : screens.index(
            'with self.step("tinypy-delete-menu"):'
        )
    ]
    assert "retry" not in expanded_block.lower()
    assert "typing.element(driver, typing.NEXT_PAGE)" in expanded_block
