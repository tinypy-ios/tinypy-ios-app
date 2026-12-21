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

import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from xml.etree import ElementTree

try:
    from . import retries, wda_recovery
except ImportError:
    import retries
    import wda_recovery

MAX_SLOW_CALL_ATTEMPTS = 3
DEFAULT_WAIT_FOR_IDLE_TIMEOUT = 1
SETTINGS_APPS_NON_APP_IDS = frozenset(
    {
        "com.apple.Settings.Apps.DefaultApps",
        "com.apple.Settings.Apps.Hidden",
    }
)
SETTINGS_APPS_NON_APP_PREFIX = "com.apple.Settings.Apps."
SETTINGS_APPS_NON_APP_LABELS = ("Default Apps", "Hidden Apps")


@contextmanager
def wait_for_idle_zero(
    driver,
    *,
    default: float = DEFAULT_WAIT_FOR_IDLE_TIMEOUT,
) -> Iterator[None]:
    """Temporarily set Appium's waitForIdleTimeout to 0 around a short-window step.

    Always restores waitForIdleTimeout on exit (falling back to driver capabilities or
    `default` when `get_settings()` omits the key), and never lets a restore failure
    hide an exception raised inside the block.
    """
    get_settings = getattr(driver, "get_settings", None)
    update_settings = getattr(driver, "update_settings", None)
    if get_settings is None or update_settings is None:
        yield
        return
    previous = None
    settings = get_settings()
    if isinstance(settings, dict):
        previous = settings.get("waitForIdleTimeout")
    if previous is None:
        capabilities = getattr(driver, "capabilities", None)
        if isinstance(capabilities, dict):
            previous = capabilities.get("waitForIdleTimeout")
    restore_value = default if previous is None else previous
    update_settings({"waitForIdleTimeout": 0})
    body_raised = False
    wda_died = False
    try:
        yield
    except BaseException as error:
        body_raised = True
        wda_died = isinstance(
            error, wda_recovery.WDASessionLostError
        ) or wda_recovery.is_wda_death_error(error)
        raise
    finally:
        if not wda_died:
            try:
                update_settings({"waitForIdleTimeout": restore_value})
            except Exception:
                if not body_raised:
                    raise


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
    negative_polls = max(0, polls - (1 if matched else 0))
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
        elif polls == 1:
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
        "negative_polls": negative_polls,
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


def blacklist_hits(text: str, code: str, word: str) -> int | None:
    """Return the recovery hit count for `(code, word)` in `deleted_phrases.tsv`, or None."""
    normalized_target = re.sub(r"[^a-z]", "", code.lower())
    if not normalized_target or not word:
        return None
    found: int | None = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        entry_code = re.sub(r"[^a-z]", "", parts[0].lower())
        entry_word = parts[1]
        if entry_code != normalized_target or entry_word != word:
            continue
        hits_text = parts[2].strip() if len(parts) >= 3 else ""
        hits = int(hits_text) if hits_text.isdigit() else 0
        if found is None or hits > found:
            found = hits
    return found


def pick_from_pages_with_timing(
    *,
    wait_first_candidate: Callable[[], object],
    find_candidate: Callable[[], object | None],
    tap_element: Callable[[object], object],
    find_expand: Callable[[], object],
    advance_page: Callable[[], tuple[bool, dict[str, int | float]]],
    max_pages: int = 12,
    first_candidate_timeout: float = 60.0,
    expand_timeout: float = 15.0,
    poll_interval: float = 0.25,
    ignored_exceptions: tuple[type[BaseException], ...] = (),
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
) -> dict[str, int | float]:
    """Run candidate-page search while counting wait polls as product time, not WDA time."""
    wd_calls_sec = 0.0
    product_wait_sec = 0.0
    negative_polls = 0

    first_hit, first_stats = poll_with_timing(
        wait_first_candidate,
        timeout=first_candidate_timeout,
        interval=poll_interval,
        ignored_exceptions=ignored_exceptions,
        clock=clock,
        sleep=sleep,
    )
    negative_polls += int(first_stats["negative_polls"])
    product_wait_sec += float(first_stats["negative_wait_sec"])
    if not first_hit:
        raise TimeoutError(
            f"First candidate did not appear within {first_candidate_timeout:g}s"
        )
    wd_calls_sec += float(first_stats["winning_poll_sec"])

    t0 = clock()
    match = find_candidate()
    wd_calls_sec += max(0.0, clock() - t0)
    if match is not None:
        t0 = clock()
        tap_element(match)
        wd_calls_sec += max(0.0, clock() - t0)
        return {
            "wd_calls_sec": wd_calls_sec,
            "product_wait_sec": product_wait_sec,
            "negative_polls": negative_polls,
            "pages_checked": 1,
        }

    expand_el, expand_stats = poll_with_timing(
        find_expand,
        timeout=expand_timeout,
        interval=poll_interval,
        ignored_exceptions=ignored_exceptions,
        clock=clock,
        sleep=sleep,
    )
    negative_polls += int(expand_stats["negative_polls"])
    product_wait_sec += float(expand_stats["negative_wait_sec"])
    if not expand_el:
        raise TimeoutError(
            f"Expand candidates button did not appear within {expand_timeout:g}s"
        )
    wd_calls_sec += float(expand_stats["winning_poll_sec"])

    t0 = clock()
    tap_element(expand_el)
    wd_calls_sec += max(0.0, clock() - t0)

    for page_index in range(max_pages):
        t0 = clock()
        match = find_candidate()
        wd_calls_sec += max(0.0, clock() - t0)
        if match is not None:
            t0 = clock()
            tap_element(match)
            wd_calls_sec += max(0.0, clock() - t0)
            return {
                "wd_calls_sec": wd_calls_sec,
                "product_wait_sec": product_wait_sec,
                "negative_polls": negative_polls,
                "pages_checked": page_index + 1,
            }
        if page_index == max_pages - 1:
            break
        advanced, page_stats = advance_page()
        wd_calls_sec += float(page_stats.get("wd_calls_sec", 0.0))
        product_wait_sec += float(page_stats.get("product_wait_sec", 0.0))
        negative_polls += int(page_stats.get("negative_polls", 0))
        if not advanced:
            break
    raise LookupError(f"Missing candidate in first {max_pages} candidate pages")


def evaluate_recovery_pair(
    *,
    pair: int,
    gap_sec: float,
    wd_calls_sec: float,
    modes: list[str],
    window_sec: float = 8.0,
    negative_polls: int = 0,
    product_wait_sec: float | None = None,
    commit_gap_sec: float | None = None,
) -> dict[str, object]:
    """Classify one single-character recovery pair against `window_sec`.

    `wd_calls_sec` must include only the single-pass WebDriver calls (typing the second
    syllable, the winning candidate lookup, and tapping the candidate), never negative
    polls spent waiting for a slow keyboard. Only when `wd_calls_sec > window_sec` and
    fewer than two negative polls occurred did WebDriver calls alone consume the window.
    When `commit_gap_sec` (measured from the keyboard's latency log) is provided, it
    judges whether the pair fell within `window_sec`.
    """
    effective_gap = gap_sec if commit_gap_sec is None else commit_gap_sec
    wait_sec = (
        max(0.0, gap_sec - wd_calls_sec)
        if product_wait_sec is None
        else max(0.0, product_wait_sec)
    )
    passed = effective_gap <= window_sec
    slow_call = (not passed) and (wd_calls_sec > window_sec) and (negative_polls < 2)
    slow_reason = (
        f"WebDriver calls alone took {wd_calls_sec:.1f}s "
        f"(gap {effective_gap:.1f}s > {window_sec:g}s window, product wait {wait_sec:.1f}s)"
        if slow_call
        else None
    )
    return {
        "pair": pair,
        "gap_seconds": round(gap_sec, 1),
        "commit_gap_seconds": (
            round(commit_gap_sec, 1) if commit_gap_sec is not None else None
        ),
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
    on_retry: Callable[[int, dict[str, object]], object] | None = None,
) -> dict[str, object]:
    """Repeat a recovery pair only when WebDriver calls alone exceeded `window_sec`.

    A slow keyboard fails immediately on attempt 1 with no retry recorded. Repeating
    pair 1 requires `on_retry` to restore a fresh recovery counter so a late WebDriver
    return after a timely commit cannot trigger early recovery and break
    `expect_hidden_apple`.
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
                f"product_wait={result['product_wait_seconds']}s, "
                f"negative_polls={result.get('negative_polls', 0)})"
            )
        if attempt == max_attempts:
            raise AssertionError(
                f"Recovery pair {pair} exceeded the {window_sec:g}s window after "
                f"{max_attempts} attempts: {result['gap_seconds']}s "
                f"({result['tap_mode']}; wd={result['wd_calls_seconds']}s)"
            )
        if pair == 1 and on_retry is None:
            raise AssertionError(
                "Refusing to retry recovery pair 1 without resetting the product's "
                f"recovery counter (attempt {attempt} may have already counted hit #1): "
                f"{result}"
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
        if on_retry is not None:
            on_retry(attempt, result)
    raise AssertionError(f"Recovery pair {pair} failed: {last}")


def _is_settings_apps_chrome(name: str, label: str) -> bool:
    if name in SETTINGS_APPS_NON_APP_IDS or name.startswith(
        SETTINGS_APPS_NON_APP_PREFIX
    ):
        return True
    return any(
        label == chrome or label.startswith(f"{chrome},")
        for chrome in SETTINGS_APPS_NON_APP_LABELS
    )


def settings_apps_list_loaded(source: ElementTree.Element) -> bool:
    """Return True when Settings -> Apps has populated at least one actual app row.

    On iPhone there is one CollectionView; on iPad/Duo split-view the last
    CollectionView is the Apps detail pane while the first is the sidebar.
    Header/footer controls such as `DefaultApps` and `Hidden` (even inside a Cell)
    do not count as loaded app rows.
    """
    collections = list(source.iter("XCUIElementTypeCollectionView"))
    if not collections:
        return False
    apps_view = collections[-1]
    for button in apps_view.iter("XCUIElementTypeButton"):
        name = (button.get("name") or "").strip()
        label = (button.get("label") or "").strip()
        if (name or label) and not _is_settings_apps_chrome(name, label):
            return True
    for cell in apps_view.iter("XCUIElementTypeCell"):
        name = (cell.get("name") or "").strip()
        label = (cell.get("label") or "").strip()
        token = name or label
        if len(token) > 1 and not _is_settings_apps_chrome(name, label):
            return True
    return False


def retry_settings_apps_list(
    open_and_scan: Callable[[int], tuple[bool, bool]],
    relaunch: Callable[[], object],
    *,
    what: str = "Settings Apps list",
    max_attempts: int = MAX_SLOW_CALL_ATTEMPTS,
    max_seconds: float | None = wda_recovery.SETTINGS_RECOVERY_BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Retry opening Settings -> Apps only when Preferences showed an empty list.

    `open_and_scan(attempt)` returns `(found_tinypy, apps_list_loaded)`. If the list
    loaded with other apps and TinyPY was absent, return False immediately (no retry).
    Caps total elapsed recovery time at `max_seconds` (default 15 minutes) so a hang
    fails cleanly instead of looping for hours.
    """
    if max_attempts < 1:
        raise ValueError(f"max_attempts must be positive, got {max_attempts}")
    started = clock()
    for attempt in range(1, max_attempts + 1):
        if attempt > 1:
            wda_recovery.check_time_budget(
                started,
                max_seconds,
                what,
                clock=clock,
                detail=f"before attempt {attempt}/{max_attempts}",
            )
        found, loaded = open_and_scan(attempt)
        if found:
            return True
        if loaded:
            return False
        if attempt == max_attempts:
            return False
        wda_recovery.check_time_budget(
            started,
            max_seconds,
            what,
            clock=clock,
            detail=f"after empty Apps list on attempt {attempt}/{max_attempts}",
        )
        retries.record_retry(
            what,
            attempt,
            max_attempts,
            "Settings Apps list rendered empty (0 rows)",
        )
        relaunch()
    return False
