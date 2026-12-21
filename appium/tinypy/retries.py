"""Bounded retries for single steps a slow simulator loses.

A long-press read as a tap, an app that does not come to the front, a simctl call
that crashes: each is repeated a fixed number of times, never the whole test. Every
retry is appended to retries.json in the scenario's artifacts folder and printed as a
line starting `RETRY `; a scenario that needed none keeps the empty list `start` wrote.

Standard library only, so the host tests can import this module without Appium.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

RETRIES_FILE = "retries.json"
# Seconds a long-press is held on the first, second and third try.
HOLD_SECONDS = (0.9, 1.3, 1.8)
# `mobile: queryAppState`: 1 not running, 2 and 3 in the background, 4 in the foreground.
RUNNING_FOREGROUND = 4

Errors = tuple[type[BaseException], ...]
_state: dict = {"folder": None, "emit": None}


def folder() -> Path:
    return _state["folder"] or Path(
        os.environ.get("TINYPY_E2E_ARTIFACTS", "artifacts/tinypy")
    )


def start(artifacts: Path, emit: Callable[[str], None] | None = None) -> None:
    """Begin a scenario with an empty retries.json in `artifacts`.

    `emit` prints one line where the CI log shows it; pytest would otherwise keep the
    output of a passing test to itself.
    """
    _state.update(folder=artifacts, emit=emit)
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / RETRIES_FILE).write_text("[]\n", encoding="utf-8")


def recorded() -> list[dict]:
    try:
        entries = json.loads((folder() / RETRIES_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return entries if isinstance(entries, list) else []


def say(line: str) -> None:
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        # A log that cannot show Chinese still gets the line.
        print(line.encode("ascii", "backslashreplace").decode("ascii"), flush=True)


def announce(line: str) -> None:
    """Print one line where the CI log shows it, as `record_retry` does."""
    (_state["emit"] or say)(line)


def describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {' '.join(str(error).split())}"[:600]


def record_retry(
    what: str, attempt: int, attempts: int, reason: str, **detail: object
) -> dict:
    """Note that attempt `attempt` of `attempts` at `what` failed and is repeated."""
    entry = {
        "what": what,
        "attempt": attempt,
        "max_attempts": attempts,
        "reason": reason,
        **{name: value for name, value in detail.items() if value is not None},
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    emit = _state["emit"] or say
    emit("RETRY " + json.dumps(entry, ensure_ascii=False, default=str))
    try:
        target = folder() / RETRIES_FILE
        entries = [*recorded(), entry]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(entries, indent=2, ensure_ascii=False, default=str) + "\n",
            encoding="utf-8",
        )
    except OSError as error:
        emit(f"RETRY not saved to {RETRIES_FILE}: {describe(error)}")
    return entry


def retry_call(
    action: Callable[[], object],
    what: str,
    *,
    errors: Errors,
    attempts: int = 3,
    between: Callable[[], object] | None = None,
) -> object:
    """Call `action`; after one of `errors`, run `between` and call it again.

    The error of the last attempt is raised unchanged.
    """
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except errors as error:
            if attempt == attempts:
                raise
            record_retry(what, attempt, attempts, describe(error))
        if between is not None:
            between()
    raise ValueError(f"attempts must be positive, got {attempts}")


def hold_until(
    hold: Callable[[float], object],
    appeared: Callable[[float], object],
    restore: Callable[[], object],
    what: str,
    *,
    errors: Errors,
    holds: tuple[float, ...] = HOLD_SECONDS,
    seconds: float = 6,
    last_seconds: float = 15,
) -> object:
    """Long-press until its effect shows, pressing longer after each miss.

    `hold(duration)` finds the target and presses it; `appeared(seconds)` returns the
    effect or raises one of `errors` after `seconds`. After a miss `restore()` puts
    back what the press changed (the simulator may have read it as a tap) and the
    next, longer press follows. The last press raises whatever `appeared` raises.
    """
    for attempt, duration in enumerate(holds, start=1):
        hold(duration)
        last = attempt == len(holds)
        try:
            return appeared(last_seconds if last else seconds)
        except errors as error:
            if last:
                error.add_note(f"{what}: nothing after {len(holds)} presses, {holds} s")
                raise
            reason = describe(error)
        # The wait can end just before a slow menu is reported. Look once more
        # before undoing anything: `restore` assumes the menu is not open.
        try:
            return appeared(0)
        except errors:
            pass
        try:
            restored = restore()
        except BaseException as error:
            record_retry(
                what,
                attempt,
                len(holds),
                reason,
                hold_seconds=duration,
                restore_error=describe(error),
            )
            raise
        record_retry(
            what, attempt, len(holds), reason, hold_seconds=duration, restored=restored
        )
    raise ValueError("holds must not be empty")


def bring_to_front(
    activate: Callable[[], object],
    relaunch: Callable[[], object],
    state: Callable[[], object],
    what: str,
    *,
    errors: Errors,
    attempts: int = 3,
    fatal: Callable[[BaseException], bool] | None = None,
    max_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Activate an app and confirm it runs in the foreground; return the tries used.

    The first try calls `activate`. If that raises one of `errors`, or `state()` is
    then not RUNNING_FOREGROUND, the next tries call `relaunch` (terminate, launch).
    When `fatal(error)` is true (e.g. WebDriverAgent died), `error` is re-raised
    immediately instead of burning attempts against a dead server. When `max_seconds`
    is set and elapsed before the next retry, raises `TimeoutError`.
    After the last try the activation error is raised, or an AssertionError naming
    the state when no call failed.
    """
    started = clock()
    for attempt in range(1, attempts + 1):
        failure = None
        try:
            (activate if attempt == 1 else relaunch)()
            current = state()
        except errors as error:
            if fatal is not None and fatal(error):
                raise
            failure = error
            reason = describe(error)
        else:
            if current == RUNNING_FOREGROUND:
                return attempt
            reason = f"app state {current!r}, not {RUNNING_FOREGROUND} (foreground)"
        if attempt == attempts:
            if failure is not None:
                failure.add_note(f"{what}: failed {attempts} times")
                raise failure
            raise AssertionError(f"{what}: {reason} after {attempts} attempts")
        if max_seconds is not None:
            elapsed = max(0.0, clock() - started)
            if elapsed >= max_seconds:
                message = (
                    f"{what}: exceeded {max_seconds:.0f}s time limit after "
                    f"{elapsed:.1f}s ({attempt} attempt(s)): {reason}"
                )
                if failure is not None:
                    raise TimeoutError(message) from failure
                raise TimeoutError(message)
        record_retry(what, attempt, attempts, reason)
    raise ValueError(f"attempts must be positive, got {attempts}")
