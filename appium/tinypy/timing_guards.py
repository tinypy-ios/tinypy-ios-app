"""Timing guards that separate slow WebDriver calls from a slow keyboard.

Short on-screen windows (the 2.0 s delete confirmation, the 8.0 s single-character
recovery window, and Settings -> Apps loading) can fail on a heavily loaded CI Mac
when WebDriverAgent calls alone consume the window while the keyboard itself ran in
tens of milliseconds. Each guard here keeps the product deadline unchanged, repeats
only when the harness call itself outlasted the window (at most 3 attempts, recorded
in retries.json), and fails immediately on the first attempt when the product is slow.

Standard library only, so host tests can import this module without Appium.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from xml.etree import ElementTree

try:
    from . import retries
except ImportError:
    import retries

MAX_SLOW_CALL_ATTEMPTS = 3


@contextmanager
def wait_for_idle_zero(driver) -> Iterator[None]:
    """Temporarily set Appium's waitForIdleTimeout to 0 around a short-window step."""
    get_settings = getattr(driver, "get_settings", None)
    update_settings = getattr(driver, "update_settings", None)
    if get_settings is None or update_settings is None:
        yield
        return
    previous = get_settings().get("waitForIdleTimeout")
    update_settings({"waitForIdleTimeout": 0})
    try:
        yield
    finally:
        if previous is not None:
            update_settings({"waitForIdleTimeout": previous})


def poll_with_timing(
    probe: Callable[[], object],
    *,
    timeout: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
    interval: float = 0.1,
    ignored_exceptions: tuple[type[BaseException], ...] = (),
) -> tuple[object | None, dict[str, int | float]]:
    """Poll `probe()` up to `timeout` seconds and separate winning-call vs wait time.

    A candidate already on screen on poll #1 yields `negative_polls=0` and
    `negative_wait_sec=0.0`, with `winning_poll_sec` equal to that one RPC's duration.
    A slow keyboard that returns None across multiple polls accumulates the elapsed
    time before the winning poll in `negative_wait_sec` (not excused as WDA time).
    """
    started = clock()
    polls = 0
    first_poll_sec = 0.0
    max_poll_sec = 0.0
    while True:
        call_start = clock()
        try:
            result = probe()
        except ignored_exceptions:
            result = None
        call_end = clock()
        duration = max(0.0, call_end - call_start)
        polls += 1
        if polls == 1:
            first_poll_sec = duration
        max_poll_sec = max(max_poll_sec, duration)
        if result:
            return result, {
                "polls": polls,
                "negative_polls": polls - 1,
                "winning_poll_sec": duration,
                "negative_wait_sec": max(0.0, call_start - started),
                "first_poll_sec": first_poll_sec,
                "max_poll_sec": max_poll_sec,
                "elapsed_sec": max(0.0, call_end - started),
            }
        if call_end - started >= timeout:
            return None, {
                "polls": polls,
                "negative_polls": polls,
                "winning_poll_sec": 0.0,
                "negative_wait_sec": max(0.0, call_end - started),
                "first_poll_sec": first_poll_sec,
                "max_poll_sec": max_poll_sec,
                "elapsed_sec": max(0.0, call_end - started),
            }
        remaining = timeout - (clock() - started)
        if remaining > 0 and interval > 0:
            sleep(min(interval, remaining))


def observe_transient_notice(
    tap: Callable[[], object],
    query: Callable[[], object],
    *,
    expected_label: str,
    deadline_sec: float = 1.2,
    display_sec: float = 2.0,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, object]:
    """Tap an action and observe a short-lived notice without loosening `deadline_sec`.

    Always runs at least one `query()` after `tap()` returns (even if `tap()` took
    longer than `display_sec`), and keeps polling until `deadline_sec` after `tap()`
    returned. Marks `slow_call=True` only when the tap + first query (or a single
    query) outlasted `display_sec`, or a single slow query straddled `deadline_sec`.
    """
    started = clock()
    tap()
    tap_done = clock()

    polls = 0
    matched = False
    first_query_end = tap_done
    last_query_start = tap_done
    last_query_end = tap_done
    max_query_sec = 0.0

    while True:
        q_start = clock()
        if polls > 0 and (q_start - tap_done) >= deadline_sec:
            break
        polls += 1
        matched = bool(query())
        q_end = clock()
        q_dur = max(0.0, q_end - q_start)
        if polls == 1:
            first_query_end = q_end
        last_query_start = q_start
        last_query_end = q_end
        max_query_sec = max(max_query_sec, q_dur)
        if matched or (q_end - tap_done) >= deadline_sec:
            break

    tap_response_sec = max(0.0, tap_done - started)
    post_tap_sec = max(0.0, last_query_end - tap_done)
    first_query_sec = max(0.0, first_query_end - tap_done)
    last_query_sec = max(0.0, last_query_end - last_query_start)
    passed = matched and post_tap_sec <= deadline_sec

    slow_call = False
    slow_reason: str | None = None
    if not passed:
        if not matched:
            if (first_query_end - started) >= display_sec:
                slow_call = True
                slow_reason = (
                    f"tap + first query took {1000 * (first_query_end - started):.1f} ms "
                    f"(display window {1000 * display_sec:.0f} ms)"
                )
            elif max_query_sec >= display_sec:
                slow_call = True
                slow_reason = (
                    f"single AX query took {1000 * max_query_sec:.1f} ms "
                    f"(display window {1000 * display_sec:.0f} ms)"
                )
        elif polls == 1 or last_query_sec >= 0.5 * deadline_sec:
            slow_call = True
            slow_reason = (
                f"AX query took {1000 * last_query_sec:.1f} ms and straddled "
                f"the {1000 * deadline_sec:.0f} ms deadline"
            )

    return {
        "expected": expected_label,
        "deadline_ms": round(deadline_sec * 1000, 1),
        "display_ms": round(display_sec * 1000, 1),
        "tap_response_ms": round(tap_response_sec * 1000, 1),
        "observed": expected_label if matched else None,
        "label_query_ms": round(max(0.0, last_query_end - started) * 1000, 1),
        "post_tap_ms": round(post_tap_sec * 1000, 1),
        "first_query_ms": round(first_query_sec * 1000, 1),
        "max_query_ms": round(max_query_sec * 1000, 1),
        "polls": polls,
        "passed": passed,
        "slow_call": slow_call,
        "slow_reason": slow_reason,
    }


def retry_transient_notice(
    run_attempt: Callable[[int], dict[str, object]],
    *,
    what: str = "delete confirmation",
    max_attempts: int = MAX_SLOW_CALL_ATTEMPTS,
) -> dict[str, object]:
    """Repeat a transient-notice check only when a slow WebDriver call hid the notice.

    A slow or missing product fails immediately on attempt 1 with no retry recorded.
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts must be positive, got {max_attempts}")
    last: dict[str, object] = {}
    for attempt in range(1, max_attempts + 1):
        evidence = run_attempt(attempt)
        evidence["attempt"] = attempt
        last = evidence
        if evidence.get("passed"):
            return evidence
        if not evidence.get("slow_call"):
            raise AssertionError(
                f"Delete confirmation did not appear within "
                f"{float(evidence['deadline_ms']) / 1000:.1f} s of the tap: {evidence}"
            )
        if attempt == max_attempts:
            raise AssertionError(
                f"Delete confirmation did not appear within "
                f"{float(evidence['deadline_ms']) / 1000:.1f} s after "
                f"{max_attempts} attempts (slow WebDriver calls): {evidence}"
            )
        retries.record_retry(
            what,
            attempt,
            max_attempts,
            str(evidence.get("slow_reason") or "WebDriver call outlasted display time"),
            word=evidence.get("word"),
            tap_response_ms=evidence.get("tap_response_ms"),
            first_query_ms=evidence.get("first_query_ms"),
            post_tap_ms=evidence.get("post_tap_ms"),
            max_query_ms=evidence.get("max_query_ms"),
        )
    raise AssertionError(f"Delete confirmation failed: {last}")


def evaluate_recovery_pair(
    *,
    pair: int,
    gap_sec: float,
    wd_calls_sec: float,
    modes: list[str],
    window_sec: float = 8.0,
    negative_polls: int = 0,
    product_wait_sec: float | None = None,
) -> dict[str, object]:
    """Classify one single-character recovery pair against `window_sec`.

    `wd_calls_sec` must include only the single-pass WebDriver calls (typing the second
    syllable, the winning candidate lookup, and tapping the candidate), never negative
    polls spent waiting for a slow keyboard. Only when `wd_calls_sec > window_sec` did
    WebDriver calls alone consume the window.
    """
    wait_sec = (
        max(0.0, gap_sec - wd_calls_sec)
        if product_wait_sec is None
        else max(0.0, product_wait_sec)
    )
    passed = gap_sec <= window_sec
    slow_call = (not passed) and (wd_calls_sec > window_sec)
    slow_reason = (
        f"WebDriver calls alone took {wd_calls_sec:.1f}s "
        f"(gap {gap_sec:.1f}s > {window_sec:g}s window, product wait {wait_sec:.1f}s)"
        if slow_call
        else None
    )
    return {
        "pair": pair,
        "gap_seconds": round(gap_sec, 1),
        "wd_calls_seconds": round(wd_calls_sec, 1),
        "product_wait_seconds": round(wait_sec, 1),
        "within_window": passed,
        "tap_mode": list(modes),
        "negative_polls": negative_polls,
        "passed": passed,
        "slow_call": slow_call,
        "slow_reason": slow_reason,
    }


def retry_recovery_pair(
    run_attempt: Callable[[int], dict[str, object]],
    *,
    pair: int,
    window_sec: float = 8.0,
    max_attempts: int = MAX_SLOW_CALL_ATTEMPTS,
) -> dict[str, object]:
    """Repeat a recovery pair only when WebDriver calls alone exceeded `window_sec`.

    A slow keyboard fails immediately on attempt 1 with no retry recorded.
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts must be positive, got {max_attempts}")
    last: dict[str, object] = {}
    for attempt in range(1, max_attempts + 1):
        result = run_attempt(attempt)
        result["attempts"] = attempt
        last = result
        if result.get("passed"):
            return result
        if not result.get("slow_call"):
            raise AssertionError(
                f"Recovery pair {pair} exceeded the {window_sec:g}s window: "
                f"{result['gap_seconds']}s ({result['tap_mode']}; "
                f"wd={result['wd_calls_seconds']}s, "
                f"product_wait={result['product_wait_seconds']}s)"
            )
        if attempt == max_attempts:
            raise AssertionError(
                f"Recovery pair {pair} exceeded the {window_sec:g}s window after "
                f"{max_attempts} attempts: {result['gap_seconds']}s "
                f"({result['tap_mode']}; wd={result['wd_calls_seconds']}s)"
            )
        retries.record_retry(
            f"recovery pair {pair}",
            attempt,
            max_attempts,
            str(
                result.get("slow_reason") or "WebDriver calls exceeded recovery window"
            ),
            gap_seconds=result.get("gap_seconds"),
            wd_calls_seconds=result.get("wd_calls_seconds"),
            product_wait_seconds=result.get("product_wait_seconds"),
            tap_mode=result.get("tap_mode"),
        )
    raise AssertionError(f"Recovery pair {pair} failed: {last}")


def settings_apps_list_loaded(source: ElementTree.Element) -> bool:
    """Return True when Settings -> Apps has populated at least one app row.

    On iPhone there is one CollectionView; on iPad/Duo split-view the last
    CollectionView is the Apps detail pane while the first is the sidebar.
    """
    collections = list(source.iter("XCUIElementTypeCollectionView"))
    if not collections:
        return False
    apps_view = collections[-1]
    return any(True for _ in apps_view.iter("XCUIElementTypeCell")) or any(
        True for _ in apps_view.iter("XCUIElementTypeButton")
    )


def retry_settings_apps_list(
    open_and_scan: Callable[[int], tuple[bool, bool]],
    relaunch: Callable[[], object],
    *,
    what: str = "Settings Apps list",
    max_attempts: int = MAX_SLOW_CALL_ATTEMPTS,
) -> bool:
    """Retry opening Settings -> Apps only when Preferences showed an empty list.

    `open_and_scan(attempt)` returns `(found_tinypy, apps_list_loaded)`. If the list
    loaded with other apps and TinyPY was absent, return False immediately (no retry).
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts must be positive, got {max_attempts}")
    for attempt in range(1, max_attempts + 1):
        found, loaded = open_and_scan(attempt)
        if found:
            return True
        if loaded:
            return False
        if attempt == max_attempts:
            return False
        retries.record_retry(
            what,
            attempt,
            max_attempts,
            "Settings Apps list rendered empty (0 rows)",
        )
        relaunch()
    return False
