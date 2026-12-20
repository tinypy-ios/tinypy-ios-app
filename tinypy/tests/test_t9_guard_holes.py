"""Host tests for T9: close false-pass and false-fail holes in T7/T8 guards."""

from __future__ import annotations

import json
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "appium" / "tinypy"
CANDIDATE_BAR = ROOT / "uipanel" / "CandidateBar.swift"
WORKFLOW = ROOT / ".github" / "workflows" / "e2e.yml"

if str(ROOT / "appium") not in sys.path:
    sys.path.insert(0, str(ROOT / "appium"))

from test_d1_candidate_action import body

from tinypy import expand_stress, freeze_diagnostics, latency, retries, timing_guards


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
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


# --- 1. expand_stress.py: tap bound, evidence, stale exceptions, 12-min budget ---


def test_expand_stress_tap_hang_exceeding_bound_fails_as_frozen(tmp_path: Path) -> None:
    """FC14 Check 1: a 15 s freeze inside tap_expand() must fail, never pass green."""
    clock = FakeClock()
    captured: list[str] = []

    def tap_expand() -> None:
        clock.advance(15.0)

    def probe() -> bool:
        clock.advance(0.2)
        return True

    with pytest.raises(AssertionError, match="Keyboard unresponsive"):
        expand_stress.run_expand_collapse_stress(
            simulator=SimpleNamespace(extension_path=Path("/fake/Rime")),
            driver=None,
            artifacts=tmp_path,
            prepare_appearance=lambda _: None,
            tap_expand=tap_expand,
            is_expanded=probe,
            is_collapsed=probe,
            appearances=("light",),
            cycles=2,
            pause_seconds=0.0,
            bound_seconds=8.0,
            capture_freeze=lambda *a, **kw: captured.append(a[2]) or {"pids": [1]},
            clock=clock,
            sleep=clock.advance,
        )

    assert captured == ["stress-light-cycle-01-expand"]
    saved = json.loads(
        (tmp_path / "expand-collapse-stress.json").read_text(encoding="utf-8")
    )
    assert saved["frozen"] is True
    assert saved["freeze_evidence"]["tap_ms"] == 15000.0
    assert saved["freeze_evidence"]["elapsed_ms"] == 15200.0


def test_expand_stress_late_latency_log_during_tap_still_fails(tmp_path: Path) -> None:
    """If the keyboard itself logged candidates_expand_toggled 14.9 s late, it fails."""
    clock = FakeClock(start=500.0)
    events: list[dict] = []

    def tap_expand() -> None:
        clock.advance(14.9)
        events.append(
            {
                "logged_at": clock(),
                "timestamp_ns": int(clock() * 1e9),
                "pid": 42,
                "expanded": True,
                "count": 20,
            }
        )
        clock.advance(0.1)

    with pytest.raises(AssertionError, match="keyboard logged toggle after 14.90s"):
        expand_stress.run_expand_collapse_stress(
            simulator=SimpleNamespace(extension_path=Path("/fake/Rime")),
            driver=None,
            artifacts=tmp_path,
            prepare_appearance=lambda _: None,
            tap_expand=tap_expand,
            is_expanded=lambda: (clock.advance(0.1), True)[1],
            is_collapsed=lambda: (clock.advance(0.1), True)[1],
            appearances=("light",),
            cycles=1,
            pause_seconds=0.0,
            bound_seconds=8.0,
            read_toggle_events=lambda: list(events),
            capture_freeze=lambda *a, **kw: {"captured": True},
            clock=clock,
            sleep=clock.advance,
        )


def test_expand_stress_single_slow_wda_poll_on_live_keyboard_recorded_not_fatal(
    tmp_path: Path,
) -> None:
    """FC14 Check 3: one 8.1 s WDA poll on a live keyboard (latency log + confirm) passes."""
    clock = FakeClock(start=1000.0)
    expanded = [False]
    events: list[dict] = []
    expand_probes = [0]

    def tap_expand() -> None:
        clock.advance(0.15)
        expanded[0] = not expanded[0]
        events.append(
            {
                "logged_at": clock(),
                "timestamp_ns": int(clock() * 1e9),
                "pid": 42,
                "expanded": expanded[0],
                "count": 20,
            }
        )
        clock.advance(0.05)

    def is_expanded() -> bool:
        expand_probes[0] += 1
        # Poll #1 of cycle 1 takes 8.1 s in WDA; confirmation & later polls take 0.2 s.
        clock.advance(8.1 if expand_probes[0] == 1 else 0.2)
        return expanded[0]

    def is_collapsed() -> bool:
        clock.advance(0.2)
        return not expanded[0]

    rec = expand_stress.run_expand_collapse_stress(
        simulator=SimpleNamespace(extension_path=Path("/fake/Rime")),
        driver=None,
        artifacts=tmp_path,
        prepare_appearance=lambda _: expanded.__setitem__(0, False),
        tap_expand=tap_expand,
        is_expanded=is_expanded,
        is_collapsed=is_collapsed,
        appearances=("light",),
        cycles=2,
        pause_seconds=0.0,
        bound_seconds=8.0,
        probe_host=lambda: (clock.advance(0.1), True)[1],
        read_toggle_events=lambda: list(events),
        capture_freeze=lambda *a, **kw: pytest.fail("must not capture freeze"),
        clock=clock,
        sleep=clock.advance,
    )

    assert rec["frozen"] is False
    assert rec["appearances"]["light"]["completed_cycles"] == 2
    assert rec["appearances"]["light"]["slow_calls"] == 1
    assert len(rec["slow_calls"]) == 1
    assert rec["slow_calls"][0]["verdict"] == "slow_webdriver_call"
    assert rec["slow_calls"][0]["toggle_log_delay_ms"] == 150.0
    assert rec["slow_calls"][0]["live_confirm_ok"] is True


def test_expand_stress_frozen_keyboard_while_host_app_answers_always_fails(
    tmp_path: Path,
) -> None:
    """Frozen keyboard gives no answer while host app answers AX promptly -> always fails."""
    clock = FakeClock()

    def frozen_probe() -> bool:
        clock.advance(5.15)
        return False

    with pytest.raises(
        AssertionError, match="host app answered accessibility while keyboard gave no"
    ):
        expand_stress.run_expand_collapse_stress(
            simulator=SimpleNamespace(extension_path=Path("/fake/Rime")),
            driver=None,
            artifacts=tmp_path,
            prepare_appearance=lambda _: None,
            tap_expand=lambda: clock.advance(0.1),
            is_expanded=frozen_probe,
            is_collapsed=lambda: True,
            appearances=("light",),
            cycles=2,
            pause_seconds=0.0,
            bound_seconds=8.0,
            probe_host=lambda: (clock.advance(0.08), True)[1],
            capture_freeze=lambda *a, **kw: {"pids": [99]},
            clock=clock,
            sleep=clock.advance,
        )

    saved = json.loads(
        (tmp_path / "expand-collapse-stress.json").read_text(encoding="utf-8")
    )
    assert saved["frozen"] is True
    assert saved["freeze_evidence"]["host_responsive"] is True
    assert saved["freeze_evidence"]["host_probe_ms"] == 80.0


def test_expand_stress_negative_poll_before_overrun_always_fails(
    tmp_path: Path,
) -> None:
    """Negative poll(s) before exceeding bound cannot be excused as a slow WDA call."""
    clock = FakeClock(start=2000.0)
    events: list[dict] = []
    polls = [0]

    def tap_expand() -> None:
        clock.advance(0.1)
        events.append(
            {
                "logged_at": clock(),
                "timestamp_ns": int(clock() * 1e9),
                "pid": 42,
                "expanded": True,
                "count": 20,
            }
        )

    def slow_keyboard_probe() -> bool:
        polls[0] += 1
        clock.advance(4.5)
        return polls[0] >= 2

    with pytest.raises(AssertionError, match="negative poll"):
        expand_stress.run_expand_collapse_stress(
            simulator=SimpleNamespace(extension_path=Path("/fake/Rime")),
            driver=None,
            artifacts=tmp_path,
            prepare_appearance=lambda _: None,
            tap_expand=tap_expand,
            is_expanded=slow_keyboard_probe,
            is_collapsed=lambda: True,
            appearances=("light",),
            cycles=1,
            pause_seconds=0.0,
            bound_seconds=8.0,
            read_toggle_events=lambda: list(events),
            capture_freeze=lambda *a, **kw: {"captured": True},
            clock=clock,
            sleep=clock.advance,
        )


def test_expand_stress_ignores_transient_stale_element_but_fails_if_persistent(
    tmp_path: Path,
) -> None:
    """FC14 Check 2: transient StaleElementReferenceException is ignored; persistent fails."""

    class StaleElementReferenceException(Exception):
        pass

    # Direction 1: transient stale on poll #1, succeeds on poll #2 within bound -> passes.
    clock = FakeClock()
    calls = [0]

    def transient_stale_probe() -> bool:
        calls[0] += 1
        clock.advance(0.1)
        if calls[0] == 1:
            raise StaleElementReferenceException("SwiftUI rebuilt cell")
        return True

    rec = expand_stress.run_expand_collapse_stress(
        simulator=SimpleNamespace(extension_path=Path("/fake/Rime")),
        driver=None,
        artifacts=tmp_path,
        prepare_appearance=lambda _: None,
        tap_expand=lambda: clock.advance(0.1),
        is_expanded=transient_stale_probe,
        is_collapsed=lambda: (clock.advance(0.1), True)[1],
        appearances=("light",),
        cycles=1,
        pause_seconds=0.0,
        bound_seconds=8.0,
        capture_freeze=lambda *a, **kw: pytest.fail("must not capture freeze"),
        clock=clock,
        sleep=clock.advance,
    )
    assert rec["frozen"] is False
    assert rec["appearances"]["light"]["stale_retries"] == 1

    # Direction 2: persistent stale past bound -> fails as unresponsive.
    clock2 = FakeClock()

    def persistent_stale_probe() -> bool:
        clock2.advance(2.5)
        raise StaleElementReferenceException("stuck stale")

    with pytest.raises(AssertionError, match="StaleElementReferenceException"):
        expand_stress.run_expand_collapse_stress(
            simulator=SimpleNamespace(extension_path=Path("/fake/Rime")),
            driver=None,
            artifacts=tmp_path,
            prepare_appearance=lambda _: None,
            tap_expand=lambda: clock2.advance(0.1),
            is_expanded=persistent_stale_probe,
            is_collapsed=lambda: True,
            appearances=("light",),
            cycles=1,
            pause_seconds=0.0,
            bound_seconds=8.0,
            capture_freeze=lambda *a, **kw: {"captured": True},
            clock=clock2,
            sleep=clock2.advance,
        )


def test_expand_stress_12_minute_budget_passes_at_min_20_and_fails_below_20(
    tmp_path: Path,
) -> None:
    """12-minute budget: >=20 light & >=20 dark passes with counts; <20 fails."""
    # Direction 1: 14.0 s/cycle -> 26 cycles light (364 s fair cap) + 25 dark -> both >= 20 -> PASS.
    clock = FakeClock()

    def prepare_moderate(_: str) -> None:
        clock.advance(10.0)

    def tap_moderate() -> None:
        clock.advance(3.5)

    def probe_moderate() -> bool:
        clock.advance(3.5)
        return True

    rec = expand_stress.run_expand_collapse_stress(
        simulator=SimpleNamespace(extension_path=Path("/fake/Rime")),
        driver=None,
        artifacts=tmp_path,
        prepare_appearance=prepare_moderate,
        tap_expand=tap_moderate,
        is_expanded=probe_moderate,
        is_collapsed=probe_moderate,
        appearances=("light", "dark"),
        cycles=40,
        min_cycles=20,
        budget_seconds=720.0,
        pause_seconds=0.0,
        bound_seconds=8.0,
        idle_guard=lambda _: nullcontext(),
        clock=clock,
        sleep=clock.advance,
    )
    light_count = rec["appearances"]["light"]["completed_cycles"]
    dark_count = rec["appearances"]["dark"]["completed_cycles"]
    assert 20 <= light_count < 40
    assert 20 <= dark_count < 40
    assert rec["budget_exhausted"] is True
    assert rec["elapsed_seconds"] <= 740.0

    # Direction 2: 24.0 s/cycle -> cannot reach 20 cycles each in 720 s -> FAIL.
    clock2 = FakeClock()

    def tap_too_slow() -> None:
        clock2.advance(4.0)

    def probe_too_slow() -> bool:
        clock2.advance(3.8)
        return True

    def prepare_too_slow(_: str) -> None:
        clock2.advance(100.0)

    with pytest.raises(AssertionError, match="did not reach minimum 20 cycles"):
        expand_stress.run_expand_collapse_stress(
            simulator=SimpleNamespace(extension_path=Path("/fake/Rime")),
            driver=None,
            artifacts=tmp_path,
            prepare_appearance=prepare_too_slow,
            tap_expand=tap_too_slow,
            is_expanded=probe_too_slow,
            is_collapsed=probe_too_slow,
            appearances=("light", "dark"),
            cycles=40,
            min_cycles=20,
            budget_seconds=720.0,
            pause_seconds=0.0,
            bound_seconds=8.0,
            idle_guard=lambda _: nullcontext(),
            clock=clock2,
            sleep=clock2.advance,
        )
    saved = json.loads(
        (tmp_path / "expand-collapse-stress.json").read_text(encoding="utf-8")
    )
    assert saved["appearances"]["dark"]["completed_cycles"] < 20


def test_parse_expand_toggles_extracts_candidates_expand_toggled() -> None:
    ndjson = "\n".join(
        [
            json.dumps(
                {
                    "timestamp": "2026-12-16 10:00:01.200000+0000",
                    "processID": 77,
                    "eventMessage": "event=candidates_expand_toggled t_ns=100 expanded=1 count=30",
                }
            ),
            json.dumps(
                {
                    "timestamp": "2026-12-16 10:00:02.400000+0000",
                    "processID": 77,
                    "eventMessage": "event=candidates_published t_ns=200",
                }
            ),
            json.dumps(
                {
                    "timestamp": "2026-12-16 10:00:03.500000+0000",
                    "processID": 77,
                    "eventMessage": "event=candidates_expand_toggled t_ns=300 expanded=0 count=30",
                }
            ),
        ]
    )
    parsed = latency.parse_expand_toggles(ndjson)
    assert len(parsed) == 2
    assert [p["expanded"] for p in parsed] == [True, False]
    assert [p["count"] for p in parsed] == [30, 30]


# --- 2. timing_guards.py: pick_from_pages, pair-1 reset, negative polls, DefaultApps, idle ---


def test_pick_from_pages_wait_is_product_time_not_webdriver_time(
    retry_log: list[str], tmp_path: Path
) -> None:
    """Waiting for candidates in pick_from_pages() is product time -> fails on attempt 1."""
    clock = FakeClock()
    first_polls = [0]

    def slow_first_candidate():
        first_polls[0] += 1
        clock.advance(0.25)
        # Keyboard takes 20 polls (~9.75 s with 0.25 s sleep) before candidates appear.
        return "cand0" if first_polls[0] == 20 else None

    stats = timing_guards.pick_from_pages_with_timing(
        wait_first_candidate=slow_first_candidate,
        find_candidate=lambda: (clock.advance(0.2), "果")[1],
        tap_element=lambda _: clock.advance(0.2),
        find_expand=lambda: "expand",
        advance_page=lambda: (False, {}),
        poll_interval=0.25,
        clock=clock,
        sleep=clock.advance,
    )
    assert stats["negative_polls"] == 19
    assert stats["product_wait_sec"] > 9.0
    assert stats["wd_calls_sec"] == pytest.approx(0.65)

    ev = timing_guards.evaluate_recovery_pair(
        pair=2,
        gap_sec=stats["product_wait_sec"] + stats["wd_calls_sec"],
        wd_calls_sec=float(stats["wd_calls_sec"]),
        modes=["search"],
        window_sec=8.0,
        negative_polls=int(stats["negative_polls"]),
        product_wait_sec=float(stats["product_wait_sec"]),
    )
    assert ev["passed"] is False
    assert ev["slow_call"] is False
    calls: list[int] = []
    with pytest.raises(AssertionError, match="exceeded the 8s window"):
        timing_guards.retry_recovery_pair(
            lambda a: (calls.append(a), ev)[1], pair=2, window_sec=8.0
        )
    assert calls == [1]
    assert saved_retries(tmp_path) == []

    # Opposite direction: fast keyboard (0 negative polls), slow single-pass WDA calls (9.2 s) -> slow_call=True.
    clock2 = FakeClock()
    stats2 = timing_guards.pick_from_pages_with_timing(
        wait_first_candidate=lambda: (clock2.advance(3.0), "cand0")[1],
        find_candidate=lambda: (clock2.advance(3.1), "果")[1],
        tap_element=lambda _: clock2.advance(3.1),
        find_expand=lambda: "expand",
        advance_page=lambda: (False, {}),
        clock=clock2,
        sleep=clock2.advance,
    )
    assert stats2["negative_polls"] == 0
    assert stats2["product_wait_sec"] == 0.0
    assert stats2["wd_calls_sec"] == pytest.approx(9.2)
    ev2 = timing_guards.evaluate_recovery_pair(
        pair=2,
        gap_sec=9.2,
        wd_calls_sec=float(stats2["wd_calls_sec"]),
        modes=["search"],
        window_sec=8.0,
        negative_polls=0,
        product_wait_sec=0.0,
    )
    assert ev2["slow_call"] is True


def test_recovery_pair_1_retry_resets_counter_so_expect_hidden_apple_passes(
    retry_log: list[str], tmp_path: Path
) -> None:
    """Repeating pair 1 resets a dirty counter (hits==1 -> 0) so expect_hidden_apple passes."""
    # Stateful model of TinyPY's phrase_blacklist_processor.lua (threshold = 2).
    state = {"deleted": True, "hits": 0, "resets": 0}

    def commit_pair(rime_gap_sec: float) -> None:
        if state["deleted"] and rime_gap_sec <= 8.0:
            state["hits"] += 1
            if state["hits"] >= 2:
                state["deleted"] = False
                state["hits"] = 0

    def reset_pair_1(_attempt: int, _result: dict[str, object]) -> None:
        tsv = (
            f"# RimeInput-DeletedPhrases-v1\npingguo\t苹果\t{state['hits']}\n"
            if state["deleted"]
            else "# RimeInput-DeletedPhrases-v1\n"
        )
        hits = timing_guards.blacklist_hits(tsv, "pingguo", "苹果")
        if hits == 0:
            return
        # Recover and re-delete so RIME's counter returns to fresh hits == 0.
        state["resets"] += 1
        state["deleted"] = True
        state["hits"] = 0

    def run_pair_1(attempt: int) -> dict[str, object]:
        if attempt == 1:
            # RIME committed within 5.0 s (hits: 0 -> 1), but WDA returned 4.5 s late!
            commit_pair(rime_gap_sec=5.0)
            return timing_guards.evaluate_recovery_pair(
                pair=1, gap_sec=9.5, wd_calls_sec=9.5, modes=["labelled-first-page"]
            )
        commit_pair(rime_gap_sec=4.0)
        return timing_guards.evaluate_recovery_pair(
            pair=1, gap_sec=4.0, wd_calls_sec=4.0, modes=["labelled-first-page"]
        )

    res1 = timing_guards.retry_recovery_pair(
        run_pair_1, pair=1, window_sec=8.0, on_retry=reset_pair_1
    )
    assert res1["passed"] is True
    assert res1["attempts"] == 2
    assert state["resets"] == 1
    # After pair 1, `苹果` MUST still be hidden (`deleted == True`, `hits == 1`)!
    assert state["deleted"] is True
    assert state["hits"] == 1

    # Pair 2 completes recovery (`hits: 1 -> 2` -> `deleted == False`).
    commit_pair(rime_gap_sec=4.0)
    assert state["deleted"] is False

    # Direction 2: refusing to retry pair 1 without on_retry prevents silent counter pollution.
    with pytest.raises(AssertionError, match="Refusing to retry recovery pair 1"):
        timing_guards.retry_recovery_pair(
            lambda _: timing_guards.evaluate_recovery_pair(
                pair=1, gap_sec=9.5, wd_calls_sec=9.5, modes=["labelled-first-page"]
            ),
            pair=1,
            window_sec=8.0,
        )


def test_recovery_pair_commit_gap_from_latency_log_judges_both_directions() -> None:
    """When commit_gap_sec is provided, it judges pass/fail directly."""
    timely = timing_guards.evaluate_recovery_pair(
        pair=1,
        gap_sec=9.5,
        wd_calls_sec=9.5,
        modes=["labelled-first-page"],
        window_sec=8.0,
        commit_gap_sec=5.0,
    )
    assert timely["passed"] is True
    assert timely["slow_call"] is False

    slow_product = timing_guards.evaluate_recovery_pair(
        pair=1,
        gap_sec=9.5,
        wd_calls_sec=1.5,
        modes=["labelled-first-page"],
        window_sec=8.0,
        commit_gap_sec=9.0,
    )
    assert slow_product["passed"] is False
    assert slow_product["slow_call"] is False


def test_blacklist_hits_parses_tsv_formats() -> None:
    tsv = (
        "# RimeInput-DeletedPhrases-v1\n"
        "pingguo\t苹果\n"
        "nihao\t你好\t1\n"
        "ping guo\t苹果\t1\n"
    )
    assert timing_guards.blacklist_hits(tsv, "pingguo", "苹果") == 1
    assert timing_guards.blacklist_hits("pingguo\t苹果\n", "pingguo", "苹果") == 0
    assert timing_guards.blacklist_hits("# empty\n", "pingguo", "苹果") is None


def test_several_negative_polls_are_never_a_slow_call() -> None:
    """FC14 Check 4: multiple negative polls are never classified as slow_call=True."""
    # Case A (FC14 Check 4): 2 misses (0.4 s each) + 0.6 s winning poll at 1.4 s -> NOT slow_call.
    clock = FakeClock()
    poll_num = [0]

    def query_late() -> bool:
        poll_num[0] += 1
        if poll_num[0] <= 2:
            clock.advance(0.4)
            return False
        clock.advance(0.6)
        return True

    ev = timing_guards.observe_transient_notice(
        tap=lambda: clock.advance(0.05),
        query=query_late,
        expected_label="已删除「苹果」",
        deadline_sec=1.2,
        display_sec=2.0,
        clock=clock,
    )
    assert ev["passed"] is False
    assert ev["polls"] == 3
    assert ev["negative_polls"] == 2
    assert ev["slow_call"] is False

    # Case B: 2 fast negative polls inside 2.0 s window + 2.5 s miss -> NOT slow_call.
    clock2 = FakeClock()
    miss_num = [0]

    def query_never_with_late_spike() -> bool:
        miss_num[0] += 1
        clock2.advance(0.3 if miss_num[0] <= 2 else 2.5)
        return False

    ev2 = timing_guards.observe_transient_notice(
        tap=lambda: clock2.advance(0.2),
        query=query_never_with_late_spike,
        expected_label="已删除「苹果」",
        deadline_sec=1.2,
        display_sec=2.0,
        clock=clock2,
    )
    assert ev2["passed"] is False
    assert ev2["slow_call"] is False

    # Case C: evaluate_recovery_pair with >=2 negative polls is NEVER slow_call.
    rec_ev = timing_guards.evaluate_recovery_pair(
        pair=2,
        gap_sec=10.5,
        wd_calls_sec=9.1,
        modes=["labelled-first-page"],
        window_sec=8.0,
        negative_polls=2,
        product_wait_sec=1.4,
    )
    assert rec_ev["slow_call"] is False


def test_default_apps_alone_does_not_mark_settings_apps_list_loaded(
    retry_log: list[str], tmp_path: Path
) -> None:
    """FC14 Check 5: DefaultApps/Hidden alone (button or cell) is NOT a loaded Apps list."""
    default_apps_button_only = ElementTree.fromstring(
        """<XCUIElementTypeApplication>
          <XCUIElementTypeCollectionView>
            <XCUIElementTypeButton name="com.apple.Settings.Apps.DefaultApps" label="Default Apps" />
          </XCUIElementTypeCollectionView>
        </XCUIElementTypeApplication>"""
    )
    assert timing_guards.settings_apps_list_loaded(default_apps_button_only) is False

    default_and_hidden_cells_only = ElementTree.fromstring(
        """<XCUIElementTypeApplication>
          <XCUIElementTypeCollectionView>
            <XCUIElementTypeCell>
              <XCUIElementTypeButton name="com.apple.Settings.Apps.DefaultApps" label="Default Apps, Manage default apps on iPhone" />
            </XCUIElementTypeCell>
            <XCUIElementTypeCell>
              <XCUIElementTypeStaticText name="S" label="S" />
            </XCUIElementTypeCell>
            <XCUIElementTypeCell>
              <XCUIElementTypeButton name="com.apple.Settings.Apps.Hidden" label="Hidden Apps" />
            </XCUIElementTypeCell>
          </XCUIElementTypeCollectionView>
        </XCUIElementTypeApplication>"""
    )
    assert (
        timing_guards.settings_apps_list_loaded(default_and_hidden_cells_only) is False
    )

    # Retries when only DefaultApps rendered, succeeds on attempt 2.
    attempts: list[int] = []
    relaunches = [0]

    def open_and_scan(attempt: int) -> tuple[bool, bool]:
        attempts.append(attempt)
        if attempt == 1:
            return False, timing_guards.settings_apps_list_loaded(
                default_apps_button_only
            )
        return True, True

    assert timing_guards.retry_settings_apps_list(
        open_and_scan, lambda: relaunches.__setitem__(0, relaunches[0] + 1)
    )
    assert attempts == [1, 2]
    assert relaunches[0] == 1

    # Direction 2: real app row present -> loaded=True -> missing TinyPY fails at once.
    with_real_app = ElementTree.fromstring(
        """<XCUIElementTypeApplication>
          <XCUIElementTypeCollectionView>
            <XCUIElementTypeCell>
              <XCUIElementTypeButton name="com.apple.Settings.Apps.DefaultApps" label="Default Apps" />
            </XCUIElementTypeCell>
            <XCUIElementTypeCell>
              <XCUIElementTypeButton name="com.apple.mobilesafari" label="Safari" />
            </XCUIElementTypeCell>
          </XCUIElementTypeCollectionView>
        </XCUIElementTypeApplication>"""
    )
    assert timing_guards.settings_apps_list_loaded(with_real_app) is True


def test_wait_for_idle_zero_always_restores_and_never_hides_original_error() -> None:
    """FC14 Check 6: restores even when previous is None; restore failure never hides error."""

    class MissingSettingDriver:
        def __init__(self, capabilities: dict | None = None) -> None:
            self.settings: dict[str, object] = {}
            self.capabilities = capabilities or {}
            self.updates: list[dict[str, object]] = []

        def get_settings(self) -> dict[str, object]:
            return dict(self.settings)

        def update_settings(self, patch: dict[str, object]) -> None:
            self.updates.append(dict(patch))
            self.settings.update(patch)

    # Case 1: get_settings omits waitForIdleTimeout -> restores default (1), never leaves 0.
    drv = MissingSettingDriver()
    with timing_guards.wait_for_idle_zero(drv):
        assert drv.settings["waitForIdleTimeout"] == 0
    assert (
        drv.settings["waitForIdleTimeout"]
        == timing_guards.DEFAULT_WAIT_FOR_IDLE_TIMEOUT
    )
    assert drv.updates == [
        {"waitForIdleTimeout": 0},
        {"waitForIdleTimeout": timing_guards.DEFAULT_WAIT_FOR_IDLE_TIMEOUT},
    ]

    # Case 2: falls back to driver.capabilities before default.
    drv_cap = MissingSettingDriver(capabilities={"waitForIdleTimeout": 3})
    with timing_guards.wait_for_idle_zero(drv_cap):
        assert drv_cap.settings["waitForIdleTimeout"] == 0
    assert drv_cap.settings["waitForIdleTimeout"] == 3

    # Case 3: restore failure NEVER hides an original exception from inside the block.
    class BrokenRestoreDriver(MissingSettingDriver):
        def update_settings(self, patch: dict[str, object]) -> None:
            self.updates.append(dict(patch))
            if patch.get("waitForIdleTimeout") != 0:
                raise RuntimeError("WDA session died during restore")
            self.settings.update(patch)

    drv_err = BrokenRestoreDriver()
    with (
        pytest.raises(AssertionError, match="original freeze failure"),
        timing_guards.wait_for_idle_zero(drv_err),
    ):
        raise AssertionError("original freeze failure")
    assert len(drv_err.updates) == 2

    # Case 4: when the block succeeds, a restore error still surfaces.
    drv_err2 = BrokenRestoreDriver()
    with (
        pytest.raises(RuntimeError, match="WDA session died"),
        timing_guards.wait_for_idle_zero(drv_err2),
    ):
        pass


# --- 3. freeze_diagnostics.py: always writes record, caps total time at 60 s ---


def test_freeze_diagnostics_writes_json_without_extension_path(tmp_path: Path) -> None:
    """FC14 Check 7: {slug}-freeze.json is always written even when extension_path is None."""
    res = freeze_diagnostics.capture_freeze_diagnostics(
        object(), tmp_path, "no-ext-path", reason="test no ext path"
    )
    assert res["errors"] == ["simulator has no extension_path"]
    record_file = tmp_path / "no-ext-path-freeze.json"
    assert record_file.is_file()
    saved = json.loads(record_file.read_text(encoding="utf-8"))
    assert saved["errors"] == ["simulator has no extension_path"]
    assert saved["extension_path"] is None


def test_freeze_diagnostics_caps_total_time_at_60_seconds(tmp_path: Path) -> None:
    """Multiple PIDs cannot push freeze diagnostics past the 60 s total cap."""
    ext_path = Path("/fake/Fcitx5.app/PlugIns/Rime.appex/Rime")
    sim = SimpleNamespace(extension_path=ext_path)
    clock = FakeClock(start=0.0)
    seen_timeouts: list[tuple[str, float]] = []

    def slow_run(cmd, **kwargs):
        timeout = float(kwargs.get("timeout", 0.0))
        seen_timeouts.append((cmd[0], timeout))
        if cmd[:2] == ["ps", "axww"]:
            clock.advance(1.0)
            stdout = f"101 {ext_path}\n102 {ext_path}\n103 {ext_path}\n"
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
        if cmd[:2] == ["ps", "-p"]:
            clock.advance(min(10.0, timeout))
            return subprocess.CompletedProcess(cmd, 0, stdout="ps ok\n", stderr="")
        # sample
        clock.advance(min(30.0, timeout))
        return subprocess.CompletedProcess(cmd, 0, stdout="sample ok\n", stderr="")

    res = freeze_diagnostics.capture_freeze_diagnostics(
        sim,
        tmp_path,
        "multi-pid-cap",
        run=slow_run,
        which=lambda _: "/usr/bin/sample",
        clock=clock,
    )
    assert freeze_diagnostics.TOTAL_TIMEOUT_SECONDS == 60.0
    assert res["truncated"] is True
    assert res["elapsed_seconds"] <= 60.0
    # PID 103 must never be started once 60 s is exhausted.
    assert [entry["pid"] for entry in res["ps"]] == [101, 102]
    assert [entry["pid"] for entry in res["sample"]] == [101, 102]
    # Every subprocess call received a timeout <= remaining budget.
    assert all(0.0 < t <= 60.0 for _, t in seen_timeouts)
    assert seen_timeouts[-1][1] == pytest.approx(9.0)
    assert (tmp_path / "multi-pid-cap-freeze.json").is_file()


# --- 4. CandidateBar.swift: reset gridMetrics when batch changes while expanded ---


def test_candidate_bar_resets_grid_metrics_on_batch_change_while_expanded() -> None:
    source = CANDIDATE_BAR.read_text(encoding="utf-8")
    grid = body(source, "private func expandedGrid(")
    on_change = grid[grid.index(".onChange(of: batch)") :]
    assert "if gridMetrics != .zero {" in on_change
    assert "gridMetrics = .zero" in on_change
    assert on_change.index("gridMetrics = .zero") < on_change.index(
        "proxy.scrollTo(candidateRowID(0), anchor: .top)"
    )


# --- 5. e2e.yml: stress check moved off wave13 to dedicated simulator (stress) job ---


def test_e2e_workflow_moves_stress_check_out_of_wave13() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    wave13 = (E2E / "test_wave13_typing.py").read_text(encoding="utf-8")
    stress = (E2E / "test_expand_stress.py").read_text(encoding="utf-8")

    # Release runs type once plus the stress check; wave13 runs when asked for.
    assert "'[1, \"stress\"]'" in workflow
    assert "matrix.attempt == 'stress' && 'test_expand_stress.py'" in workflow
    assert "test_expand_collapse_stress" not in wave13
    assert "def test_expand_collapse_stress(" in stress
    assert "probe_host=probe_host" in stress
    assert "read_toggle_events=lambda: read_toggle_events(simulator)" in stress
    assert "wall_clock=time.time" in stress
