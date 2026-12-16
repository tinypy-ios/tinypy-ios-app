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

from tinypy import freeze_diagnostics, timing_guards

EXPAND_STRESS_CYCLES = 40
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


def _wait_for_target(
    probe: Callable[[], bool],
    *,
    bound_seconds: float,
    poll_interval: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> tuple[bool, float, str | None]:
    started = clock()
    error_text: str | None = None
    while True:
        try:
            matched = bool(probe())
        except Exception as error:  # noqa: BLE001
            elapsed = clock() - started
            return False, elapsed, f"{type(error).__name__}: {error}"
        elapsed = clock() - started
        if matched:
            return elapsed <= bound_seconds, elapsed, None
        if elapsed >= bound_seconds:
            return False, elapsed, error_text
        remaining = bound_seconds - elapsed
        if poll_interval > 0 and remaining > 0:
            sleep(min(poll_interval, remaining))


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
    pause_seconds: float = EXPAND_STRESS_PAUSE_SECONDS,
    bound_seconds: float = EXPAND_UNRESPONSIVE_BOUND_SECONDS,
    poll_interval: float = EXPAND_STRESS_POLL_INTERVAL,
    capture_freeze: Callable[..., dict[str, Any]] = (
        freeze_diagnostics.capture_freeze_diagnostics
    ),
    idle_guard: Callable[[Any], Any] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Run expand/collapse stress cycles in each appearance; fail and sample on freeze."""
    record: dict[str, Any] = {
        "cycles_per_appearance": cycles,
        "pause_seconds": pause_seconds,
        "unresponsive_bound_seconds": bound_seconds,
        "appearances": {},
        "frozen": False,
        "failure": None,
        "freeze_diagnostics": None,
    }

    def save_record() -> None:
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
        for appearance in appearances:
            prepare_appearance(appearance)
            expand_ms: list[float] = []
            collapse_ms: list[float] = []
            phase_record: dict[str, Any] = {
                "completed_cycles": 0,
                "expand": {},
                "collapse": {},
            }
            record["appearances"][appearance] = phase_record
            with guard_factory(driver):
                for cycle in range(1, cycles + 1):
                    for phase, probe, bucket in (
                        ("expand", is_expanded, expand_ms),
                        ("collapse", is_collapsed, collapse_ms),
                    ):
                        tap_started = clock()
                        try:
                            tap_expand()
                        except Exception as error:
                            elapsed = clock() - tap_started
                            reason = (
                                f"{appearance} cycle {cycle}/{cycles} {phase} tap failed "
                                f"after {elapsed:.2f}s: {type(error).__name__}: {error}"
                            )
                            record["frozen"] = True
                            record["failure"] = reason
                            record["freeze_diagnostics"] = capture_freeze(
                                simulator,
                                artifacts,
                                f"stress-{appearance}-cycle-{cycle:02d}-{phase}",
                                reason=reason,
                            )
                            phase_record["expand"] = _summarize_ms(expand_ms)
                            phase_record["collapse"] = _summarize_ms(collapse_ms)
                            save_record()
                            raise AssertionError(reason) from error

                        ok, elapsed, error_text = _wait_for_target(
                            probe,
                            bound_seconds=bound_seconds,
                            poll_interval=poll_interval,
                            clock=clock,
                            sleep=sleep,
                        )
                        elapsed_ms = round(elapsed * 1000.0, 1)
                        if not ok:
                            detail = f" ({error_text})" if error_text else ""
                            reason = (
                                f"Keyboard unresponsive during {appearance} cycle "
                                f"{cycle}/{cycles} {phase}: took {elapsed:.2f}s "
                                f"(bound {bound_seconds:.1f}s){detail}"
                            )
                            record["frozen"] = True
                            record["failure"] = reason
                            record["freeze_diagnostics"] = capture_freeze(
                                simulator,
                                artifacts,
                                f"stress-{appearance}-cycle-{cycle:02d}-{phase}",
                                reason=reason,
                            )
                            phase_record["expand"] = _summarize_ms(expand_ms)
                            phase_record["collapse"] = _summarize_ms(collapse_ms)
                            save_record()
                            raise AssertionError(reason)
                        bucket.append(elapsed_ms)
                        if pause_seconds > 0:
                            sleep(pause_seconds)
                    phase_record["completed_cycles"] = cycle
            phase_record["expand"] = _summarize_ms(expand_ms)
            phase_record["collapse"] = _summarize_ms(collapse_ms)
            if cleanup_appearance is not None:
                cleanup_appearance(appearance)
    finally:
        save_record()
    return record
