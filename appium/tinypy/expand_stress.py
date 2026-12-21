"""Stress check for expanding and collapsing TinyPY candidates.

Types a word with glosses and many candidates (`pingguo`), then expands and
collapses the candidate grid 40 times in light appearance and 40 times in dark
appearance with a normal pause between toggles.

Unresponsive bound (`EXPAND_UNRESPONSIVE_BOUND_SECONDS = 8.0`):
- In passing simulator runs (largest dark, duo-inner, r13-largest), `TinyPYNextCandidates`
  appeared in 0.20 s - 2.35 s after tapping `TinyPYExpandCandidates` (median 0.52 s).
- In the frozen `screens (largest)` run (e2e 49180035601), XCTest's remote-extension AX
  snapshot hit its 5.0 s IPC timeout on every query (`5.13 s - 5.27 s`) and returned
  empty.
- With `waitForIdleTimeout=0`, 8.0 s gives >3.4x headroom over the slowest passing
  toggle (absorbing transient CI Mac jitter) while tripping within 1-2 XCTest 5.0 s
  remote-extension timeouts if the keyboard freezes.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from tinypy import freeze_diagnostics, timing_guards, wda_recovery

EXPAND_STRESS_CYCLES = 40
EXPAND_STRESS_MIN_CYCLES = 20
EXPAND_STRESS_BUDGET_SECONDS = 720.0
EXPAND_STRESS_PAUSE_SECONDS = 0.25
EXPAND_UNRESPONSIVE_BOUND_SECONDS = 8.0
EXPAND_STRESS_POLL_INTERVAL = 0.1
EXPAND_STRESS_APPEARANCES = ("light", "dark")


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return round(ordered[index], 1)


def _summarize_ms(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {
            "count": 0,
            "min_ms": None,
            "median_ms": None,
            "p95_ms": None,
            "max_ms": None,
        }
    return {
        "count": len(values),
        "min_ms": round(min(values), 1),
        "median_ms": _percentile(values, 0.5),
        "p95_ms": _percentile(values, 0.95),
        "max_ms": round(max(values), 1),
    }


def _is_stale_element_error(
    error: BaseException,
    ignored_exceptions: tuple[type[BaseException], ...] = (),
) -> bool:
    if ignored_exceptions and isinstance(error, ignored_exceptions):
        return True
    return any(
        cls.__name__ == "StaleElementReferenceException" for cls in type(error).__mro__
    )


def _wait_for_target(
    probe: Callable[[], bool],
    *,
    started: float,
    bound_seconds: float,
    poll_interval: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
    ignored_exceptions: tuple[type[BaseException], ...] = (),
) -> dict[str, Any]:
    """Poll `probe()` from `started` (including the tap call) up to `bound_seconds`.

    Always runs at least one poll even if the tap alone exceeded `bound_seconds`.
    Ignores `StaleElementReferenceException` during SwiftUI view rebuilds.
    """
    wait_started = clock()
    polls = 0
    negative_polls = 0
    stale_retries = 0
    last_error: str | None = None
    while True:
        polls += 1
        try:
            matched = bool(probe())
        except Exception as error:
            if isinstance(
                error, wda_recovery.WDASessionLostError
            ) or wda_recovery.is_wda_death_error(error):
                raise
            if _is_stale_element_error(error, ignored_exceptions):
                stale_retries += 1
                last_error = f"{type(error).__name__}: {error}"
                matched = False
            else:
                now = clock()
                return {
                    "matched": False,
                    "elapsed": max(0.0, now - started),
                    "wait_elapsed": max(0.0, now - wait_started),
                    "polls": polls,
                    "negative_polls": negative_polls,
                    "stale_retries": stale_retries,
                    "error": f"{type(error).__name__}: {error}",
                }
        else:
            if not matched:
                negative_polls += 1
        now = clock()
        elapsed = max(0.0, now - started)
        wait_elapsed = max(0.0, now - wait_started)
        if matched:
            return {
                "matched": True,
                "elapsed": elapsed,
                "wait_elapsed": wait_elapsed,
                "polls": polls,
                "negative_polls": negative_polls,
                "stale_retries": stale_retries,
                "error": None,
            }
        if elapsed >= bound_seconds:
            return {
                "matched": False,
                "elapsed": elapsed,
                "wait_elapsed": wait_elapsed,
                "polls": polls,
                "negative_polls": negative_polls,
                "stale_retries": stale_retries,
                "error": last_error,
            }
        remaining = bound_seconds - elapsed
        if poll_interval > 0 and remaining > 0:
            sleep(min(poll_interval, remaining))


def _match_toggle_log_event(
    events: list[dict[str, Any]],
    *,
    want_expanded: bool,
    wall_started: float,
    wall_ended: float,
    last_seen: tuple[float, int] | None,
) -> dict[str, Any] | None:
    """Return the first new `candidates_expand_toggled` record for this toggle."""
    matches: list[dict[str, Any]] = []
    for item in events:
        if item.get("expanded") is not want_expanded:
            continue
        logged_at = item.get("logged_at")
        t_ns = item.get("timestamp_ns", 0)
        if not isinstance(logged_at, (int, float)):
            continue
        if last_seen is not None and (float(logged_at), int(t_ns)) <= last_seen:
            continue
        if (wall_started - 0.5) <= float(logged_at) <= (wall_ended + 1.0):
            matches.append(item)
    return matches[0] if matches else None


def _probe_once(
    probe: Callable[[], bool],
    *,
    clock: Callable[[], float],
    ignored_exceptions: tuple[type[BaseException], ...] = (),
) -> tuple[bool, float, str | None]:
    started = clock()
    try:
        ok = bool(probe())
        return ok, max(0.0, clock() - started), None
    except Exception as error:  # noqa: BLE001
        if _is_stale_element_error(error, ignored_exceptions):
            try:
                ok = bool(probe())
                return ok, max(0.0, clock() - started), None
            except Exception as retry_error:  # noqa: BLE001
                return (
                    False,
                    max(0.0, clock() - started),
                    f"{type(retry_error).__name__}: {retry_error}",
                )
        return False, max(0.0, clock() - started), f"{type(error).__name__}: {error}"


def _diagnose_overrun(
    *,
    phase: str,
    tap_elapsed: float,
    wait_result: dict[str, Any],
    bound_seconds: float,
    wall_started: float,
    wall_ended: float,
    probe: Callable[[], bool],
    probe_host: Callable[[], bool] | None,
    read_toggle_events: Callable[[], list[dict[str, Any]]] | None,
    last_seen_toggle: tuple[float, int] | None,
    clock: Callable[[], float],
    ignored_exceptions: tuple[type[BaseException], ...] = (),
) -> tuple[bool, dict[str, Any], tuple[float, int] | None]:
    """Separate a single slow WebDriver call on a live keyboard from a frozen keyboard.

    Returns `(is_live_slow_call, evidence_dict, updated_last_seen_toggle)`.
    A frozen or slow keyboard always returns `is_live_slow_call = False`.
    """
    matched = bool(wait_result["matched"])
    negative_polls = int(wait_result["negative_polls"])
    wait_elapsed = float(wait_result["wait_elapsed"])
    evidence: dict[str, Any] = {
        "matched": matched,
        "tap_ms": round(tap_elapsed * 1000.0, 1),
        "wait_ms": round(wait_elapsed * 1000.0, 1),
        "elapsed_ms": round(float(wait_result["elapsed"]) * 1000.0, 1),
        "polls": int(wait_result["polls"]),
        "negative_polls": negative_polls,
        "stale_retries": int(wait_result["stale_retries"]),
        "verdict": "frozen_keyboard",
        "reason": "toggle exceeded unresponsive bound without live-keyboard proof",
    }

    host_responsive: bool | None = None
    host_probe_sec: float | None = None
    if probe_host is not None:
        host_ok, host_sec, host_err = _probe_once(
            probe_host, clock=clock, ignored_exceptions=ignored_exceptions
        )
        host_responsive = host_ok
        host_probe_sec = host_sec
        evidence["host_responsive"] = host_ok
        evidence["host_probe_ms"] = round(host_sec * 1000.0, 1)
        if host_err:
            evidence["host_error"] = host_err

    if not matched or wait_result.get("error"):
        if host_responsive and (host_probe_sec or 0.0) <= bound_seconds:
            evidence["reason"] = (
                "host app answered accessibility while keyboard gave no answer"
            )
        else:
            evidence["reason"] = "keyboard did not reach target state within bound"
        return False, evidence, last_seen_toggle

    if negative_polls > 0:
        evidence["reason"] = (
            f"keyboard returned {negative_polls} negative poll(s) before exceeding bound"
        )
        return False, evidence, last_seen_toggle

    # Target matched on poll #1 (0 negative polls) but total elapsed > bound_seconds.
    # Require positive evidence that the keyboard itself responded promptly and is live.
    updated_last_seen = last_seen_toggle
    if read_toggle_events is not None:
        try:
            events = read_toggle_events()
        except Exception as error:  # noqa: BLE001
            evidence["latency_log_error"] = f"{type(error).__name__}: {error}"
            evidence["reason"] = "latency log unavailable to confirm live keyboard"
            return False, evidence, updated_last_seen
        event = _match_toggle_log_event(
            events,
            want_expanded=(phase == "expand"),
            wall_started=wall_started,
            wall_ended=wall_ended,
            last_seen=last_seen_toggle,
        )
        if event is None:
            evidence["toggle_log_found"] = False
            evidence["reason"] = (
                "no matching candidates_expand_toggled record in keyboard latency log"
            )
            return False, evidence, updated_last_seen
        updated_last_seen = (
            float(event["logged_at"]),
            int(event.get("timestamp_ns", 0)),
        )
        toggle_delay_sec = max(0.0, float(event["logged_at"]) - wall_started)
        evidence["toggle_log_found"] = True
        evidence["toggle_log_delay_ms"] = round(toggle_delay_sec * 1000.0, 1)
        if toggle_delay_sec > bound_seconds:
            evidence["reason"] = (
                f"keyboard logged toggle after {toggle_delay_sec:.2f}s "
                f"(exceeds {bound_seconds:.1f}s bound)"
            )
            return False, evidence, updated_last_seen
        if wait_elapsed > bound_seconds:
            confirm_ok, confirm_sec, confirm_err = _probe_once(
                probe, clock=clock, ignored_exceptions=ignored_exceptions
            )
            evidence["live_confirm_ok"] = confirm_ok
            evidence["live_confirm_ms"] = round(confirm_sec * 1000.0, 1)
            if confirm_err:
                evidence["live_confirm_error"] = confirm_err
            if not confirm_ok or confirm_sec > bound_seconds:
                evidence["reason"] = (
                    "keyboard did not confirm responsiveness after slow poll"
                )
                return False, evidence, updated_last_seen
        evidence["verdict"] = "slow_webdriver_call"
        evidence["reason"] = (
            f"keyboard logged toggle in {toggle_delay_sec * 1000.0:.1f}ms and "
            "remained responsive; overrun was WebDriver call latency"
        )
        return True, evidence, updated_last_seen

    if probe_host is not None and (host_probe_sec or 0.0) > bound_seconds:
        confirm_ok = True
        if wait_elapsed > bound_seconds:
            confirm_ok, confirm_sec, confirm_err = _probe_once(
                probe, clock=clock, ignored_exceptions=ignored_exceptions
            )
            evidence["live_confirm_ok"] = confirm_ok
            evidence["live_confirm_ms"] = round(confirm_sec * 1000.0, 1)
            if confirm_err:
                evidence["live_confirm_error"] = confirm_err
            confirm_ok = confirm_ok and confirm_sec <= bound_seconds
        if confirm_ok:
            evidence["verdict"] = "slow_webdriver_call"
            evidence["reason"] = (
                "host app accessibility call also exceeded bound while keyboard "
                "matched on first poll"
            )
            return True, evidence, updated_last_seen

    return False, evidence, updated_last_seen


def run_expand_collapse_stress(
    *,
    simulator: Any,
    driver: Any,
    artifacts: Path,
    prepare_appearance: Callable[[str], None],
    tap_expand: Callable[[], None],
    is_expanded: Callable[[], bool],
    is_collapsed: Callable[[], bool],
    cleanup_appearance: Callable[[str], None] | None = None,
    appearances: tuple[str, ...] = EXPAND_STRESS_APPEARANCES,
    cycles: int = EXPAND_STRESS_CYCLES,
    min_cycles: int | None = None,
    budget_seconds: float = EXPAND_STRESS_BUDGET_SECONDS,
    pause_seconds: float = EXPAND_STRESS_PAUSE_SECONDS,
    bound_seconds: float = EXPAND_UNRESPONSIVE_BOUND_SECONDS,
    poll_interval: float = EXPAND_STRESS_POLL_INTERVAL,
    capture_freeze: Callable[..., dict[str, Any]] = (
        freeze_diagnostics.capture_freeze_diagnostics
    ),
    idle_guard: Callable[[Any], Any] | None = None,
    probe_host: Callable[[], bool] | None = None,
    read_toggle_events: Callable[[], list[dict[str, Any]]] | None = None,
    ignored_exceptions: tuple[type[BaseException], ...] = (),
    clock: Callable[[], float] = time.monotonic,
    wall_clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run expand/collapse stress cycles in each appearance within a total time budget.

    Includes `tap_expand()` in `bound_seconds`, ignores `StaleElementReferenceException`
    during polling, separates slow WebDriver calls on a live keyboard from a frozen
    keyboard by evidence, and fails if any appearance freezes or finishes fewer than
    `min_cycles` cycles within `budget_seconds`.
    """
    effective_min = (
        min(EXPAND_STRESS_MIN_CYCLES, cycles) if min_cycles is None else min_cycles
    )
    if effective_min < 0 or effective_min > cycles:
        raise ValueError(
            f"min_cycles ({effective_min}) must be between 0 and cycles ({cycles})"
        )
    wall = wall_clock if wall_clock is not None else clock
    total_started = clock()
    total_deadline = total_started + max(0.0, budget_seconds)
    last_seen_toggle: tuple[float, int] | None = None

    record: dict[str, Any] = {
        "cycles_per_appearance": cycles,
        "target_cycles_per_appearance": cycles,
        "min_cycles_per_appearance": effective_min,
        "time_budget_seconds": round(max(0.0, budget_seconds), 1),
        "elapsed_seconds": 0.0,
        "budget_exhausted": False,
        "pause_seconds": pause_seconds,
        "unresponsive_bound_seconds": bound_seconds,
        "appearances": {},
        "slow_calls": [],
        "frozen": False,
        "failure": None,
        "freeze_evidence": None,
        "freeze_diagnostics": None,
    }

    def save_record() -> None:
        record["elapsed_seconds"] = round(max(0.0, clock() - total_started), 2)
        artifacts.mkdir(parents=True, exist_ok=True)
        (artifacts / "expand-collapse-stress.json").write_text(
            json.dumps(record, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    guard_factory = (
        idle_guard
        if idle_guard is not None
        else (
            timing_guards.wait_for_idle_zero
            if driver is not None
            else lambda _: nullcontext()
        )
    )

    try:
        for idx, appearance in enumerate(appearances):
            remaining_appearances = len(appearances) - idx
            appearance_start = clock()
            expand_ms: list[float] = []
            collapse_ms: list[float] = []
            phase_record: dict[str, Any] = {
                "completed_cycles": 0,
                "target_cycles": cycles,
                "min_cycles": effective_min,
                "stopped_reason": "completed",
                "elapsed_seconds": 0.0,
                "stale_retries": 0,
                "slow_calls": 0,
                "expand": _summarize_ms([]),
                "collapse": _summarize_ms([]),
            }
            record["appearances"][appearance] = phase_record

            if appearance_start >= total_deadline:
                phase_record["stopped_reason"] = "time_budget"
                record["budget_exhausted"] = True
                continue

            remaining_at_start = max(0.0, total_deadline - appearance_start)
            fair_deadline = (
                total_deadline
                if remaining_appearances <= 1
                else appearance_start + (remaining_at_start / remaining_appearances)
            )

            def _run_appearance(
                current_appearance: str = appearance,
                current_fair_deadline: float = fair_deadline,
                current_start: float = appearance_start,
                current_expand_ms: list[float] = expand_ms,
                current_collapse_ms: list[float] = collapse_ms,
                current_phase_record: dict[str, Any] = phase_record,
            ) -> None:
                nonlocal last_seen_toggle
                current_expand_ms.clear()
                current_collapse_ms.clear()
                current_phase_record["completed_cycles"] = 0
                current_phase_record["stopped_reason"] = "completed"
                current_phase_record["stale_retries"] = 0
                current_phase_record["slow_calls"] = 0
                prepare_appearance(current_appearance)
                with guard_factory(driver):
                    for cycle in range(1, cycles + 1):
                        now = clock()
                        if now >= total_deadline or (
                            current_phase_record["completed_cycles"] >= effective_min
                            and now >= current_fair_deadline
                        ):
                            current_phase_record["stopped_reason"] = "time_budget"
                            record["budget_exhausted"] = True
                            break
                        for phase, probe, bucket in (
                            ("expand", is_expanded, current_expand_ms),
                            ("collapse", is_collapsed, current_collapse_ms),
                        ):
                            toggle_started = clock()
                            toggle_wall_started = wall()
                            try:
                                tap_expand()
                            except Exception as error:
                                if isinstance(
                                    error, wda_recovery.WDASessionLostError
                                ) or wda_recovery.is_wda_death_error(error):
                                    raise
                                elapsed = max(0.0, clock() - toggle_started)
                                host_detail = ""
                                if probe_host is not None:
                                    host_ok, host_sec, _ = _probe_once(
                                        probe_host,
                                        clock=clock,
                                        ignored_exceptions=ignored_exceptions,
                                    )
                                    record["freeze_evidence"] = {
                                        "appearance": current_appearance,
                                        "cycle": cycle,
                                        "phase": phase,
                                        "host_responsive": host_ok,
                                        "host_probe_ms": round(host_sec * 1000.0, 1),
                                    }
                                    if host_ok and host_sec <= bound_seconds:
                                        host_detail = " (host app answered accessibility while tap failed)"
                                reason = (
                                    f"{current_appearance} cycle {cycle}/{cycles} {phase} tap failed "
                                    f"after {elapsed:.2f}s: {type(error).__name__}: {error}"
                                    f"{host_detail}"
                                )
                                current_phase_record["stopped_reason"] = "frozen"
                                current_phase_record["elapsed_seconds"] = round(
                                    max(0.0, clock() - current_start), 2
                                )
                                record["frozen"] = True
                                record["failure"] = reason
                                record["freeze_diagnostics"] = capture_freeze(
                                    simulator,
                                    artifacts,
                                    f"stress-{current_appearance}-cycle-{cycle:02d}-{phase}",
                                    reason=reason,
                                )
                                current_phase_record["expand"] = _summarize_ms(
                                    current_expand_ms
                                )
                                current_phase_record["collapse"] = _summarize_ms(
                                    current_collapse_ms
                                )
                                save_record()
                                raise AssertionError(reason) from error

                            tap_elapsed = max(0.0, clock() - toggle_started)
                            wait_result = _wait_for_target(
                                probe,
                                started=toggle_started,
                                bound_seconds=bound_seconds,
                                poll_interval=poll_interval,
                                clock=clock,
                                sleep=sleep,
                                ignored_exceptions=ignored_exceptions,
                            )
                            toggle_wall_ended = wall()
                            elapsed = float(wait_result["elapsed"])
                            elapsed_ms = round(elapsed * 1000.0, 1)
                            current_phase_record["stale_retries"] += int(
                                wait_result["stale_retries"]
                            )

                            within_bound = (
                                bool(wait_result["matched"])
                                and elapsed <= bound_seconds
                            )
                            if not within_bound:
                                is_live_slow_call, evidence, last_seen_toggle = (
                                    _diagnose_overrun(
                                        phase=phase,
                                        tap_elapsed=tap_elapsed,
                                        wait_result=wait_result,
                                        bound_seconds=bound_seconds,
                                        wall_started=toggle_wall_started,
                                        wall_ended=toggle_wall_ended,
                                        probe=probe,
                                        probe_host=probe_host,
                                        read_toggle_events=read_toggle_events,
                                        last_seen_toggle=last_seen_toggle,
                                        clock=clock,
                                        ignored_exceptions=ignored_exceptions,
                                    )
                                )
                                if is_live_slow_call:
                                    slow_entry = {
                                        "appearance": current_appearance,
                                        "cycle": cycle,
                                        "phase": phase,
                                        **evidence,
                                    }
                                    record["slow_calls"].append(slow_entry)
                                    current_phase_record["slow_calls"] += 1
                                else:
                                    error_text = wait_result.get("error")
                                    detail_parts = []
                                    if error_text:
                                        detail_parts.append(str(error_text))
                                    if evidence.get("reason"):
                                        detail_parts.append(str(evidence["reason"]))
                                    detail = (
                                        f" ({'; '.join(detail_parts)})"
                                        if detail_parts
                                        else ""
                                    )
                                    reason = (
                                        f"Keyboard unresponsive during {current_appearance} cycle "
                                        f"{cycle}/{cycles} {phase}: took {elapsed:.2f}s "
                                        f"(tap {tap_elapsed:.2f}s, bound {bound_seconds:.1f}s)"
                                        f"{detail}"
                                    )
                                    current_phase_record["stopped_reason"] = "frozen"
                                    current_phase_record["elapsed_seconds"] = round(
                                        max(0.0, clock() - current_start), 2
                                    )
                                    record["frozen"] = True
                                    record["failure"] = reason
                                    record["freeze_evidence"] = {
                                        "appearance": current_appearance,
                                        "cycle": cycle,
                                        "phase": phase,
                                        **evidence,
                                    }
                                    record["freeze_diagnostics"] = capture_freeze(
                                        simulator,
                                        artifacts,
                                        f"stress-{current_appearance}-cycle-{cycle:02d}-{phase}",
                                        reason=reason,
                                    )
                                    current_phase_record["expand"] = _summarize_ms(
                                        current_expand_ms
                                    )
                                    current_phase_record["collapse"] = _summarize_ms(
                                        current_collapse_ms
                                    )
                                    save_record()
                                    raise AssertionError(reason)
                            bucket.append(elapsed_ms)
                            if pause_seconds > 0:
                                sleep(pause_seconds)
                        current_phase_record["completed_cycles"] = cycle

            wda_recovery.run_with_wda_recovery(
                driver,
                f"expand-collapse stress ({appearance})",
                _run_appearance,
            )
            phase_record["elapsed_seconds"] = round(
                max(0.0, clock() - appearance_start), 2
            )
            phase_record["expand"] = _summarize_ms(expand_ms)
            phase_record["collapse"] = _summarize_ms(collapse_ms)
            if cleanup_appearance is not None:
                cleanup_appearance(appearance)

        shortfalls = [
            f"{name}={record['appearances'][name]['completed_cycles']}/{effective_min}"
            for name in appearances
            if record["appearances"][name]["completed_cycles"] < effective_min
        ]
        if shortfalls:
            elapsed_total = max(0.0, clock() - total_started)
            reason = (
                f"Expand/collapse stress did not reach minimum {effective_min} cycles "
                f"per appearance within {budget_seconds:.0f}s budget "
                f"(elapsed {elapsed_total:.1f}s): {', '.join(shortfalls)}"
            )
            record["failure"] = reason
            save_record()
            raise AssertionError(reason)
    finally:
        save_record()
    return record
