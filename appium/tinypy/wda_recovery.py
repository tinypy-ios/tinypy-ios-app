"""WebDriverAgent death detection, single-restart step recovery, and timeout bounds.

Standard library only, so host unit tests can import this module without Appium or
Selenium installed.
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from typing import Any, TypeVar

try:
    from . import retries
except ImportError:
    import retries

T = TypeVar("T")

# Keep a generous allowance for the initial WDA launch (even prebuilt WDA can take
# 3-4 minutes to attach on a cold CI Mac), but detect a hung or dead WDA on an
# individual proxied command within 2 minutes instead of 10.
WDA_LAUNCH_TIMEOUT_MS = 600_000
WDA_CONNECTION_TIMEOUT_MS = 120_000
WDA_COMMAND_TIMEOUT_MS = 120_000
WDA_COMMAND_TIMEOUTS_CAP = json.dumps({"default": WDA_COMMAND_TIMEOUT_MS})

# Cap total time spent inside Settings recovery loops (activate Preferences,
# Settings search / Apps list retries) so a hang fails within ~15 minutes.
SETTINGS_RECOVERY_BUDGET_SECONDS = 900.0
CORESIMULATOR_RECOVERY_BUDGET_SECONDS = 600.0
WDA_RESTART_QUIT_TIMEOUT_SECONDS = 15.0

# Exception class names (matched by MRO name so Selenium/urllib3 need not be imported).
_WDA_DEATH_CLASS_NAMES = frozenset(
    {
        "InvalidSessionIdException",
        "RemoteDisconnected",
        "ProtocolError",
        "MaxRetryError",
        "NewConnectionError",
        "ReadTimeoutError",
        "ConnectionRefusedError",
        "ConnectionResetError",
        "BrokenPipeError",
        "ConnectionAbortedError",
    }
)

# Lower-cased substrings in error messages that indicate WDA/Appium transport death
# or a dead/terminated WDA session rather than a product/UI failure.
_WDA_DEATH_SUBSTRINGS = (
    "could not proxy command",
    "did not receive any response from the",
    "remotedisconnected",
    "remote end closed connection",
    "protocolerror",
    "connectionrefused",
    "connection refused",
    "econnrefused",
    "econnreset",
    "socket hang up",
    "maxretryerror",
    "max retries exceeded",
    "session does not exist",
    "invalid session id",
    "no such session",
    "session is either terminated",
    "a session is either terminated",
    "session not found",
    "connection to wda timed out",
    "webdriveragent is not running",
)


_CORESIMULATOR_WEDGE_CLASS_NAMES = frozenset({"CoreSimulatorWedgedError"})

_CORESIMULATOR_WEDGE_SUBSTRINGS = (
    "unknown device or simulator udid",
    "coresimulatorservice",
    "coresimulator already wedged",
    "coresimulator is wedged",
    "unable to locate device set",
    "unable to lookup in current state",
)


class WDASessionLostError(RuntimeError):
    """Raised when WDA dies twice in the same step or fails to restart."""


class CoreSimulatorRecoveryError(WDASessionLostError):
    """Raised when CoreSimulator wedges twice or fails to recover."""


def _cmd_mentions_simctl(cmd: Any) -> bool:
    if isinstance(cmd, str):
        return "simctl" in cmd.casefold()
    if isinstance(cmd, (list, tuple)):
        return any("simctl" in str(part).casefold() for part in cmd)
    return False


def is_coresimulator_wedge_error(error: BaseException | None) -> bool:
    """Return True when `error` (or its cause chain) indicates a wedged CoreSimulator."""
    if error is None or isinstance(error, WDASessionLostError):
        return False
    seen: set[int] = set()
    queue: list[BaseException] = [error]
    while queue:
        current = queue.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, WDASessionLostError):
            return False
        for cls in type(current).__mro__:
            if cls.__name__ in _CORESIMULATOR_WEDGE_CLASS_NAMES:
                return True
        if isinstance(current, subprocess.TimeoutExpired) and _cmd_mentions_simctl(
            getattr(current, "cmd", None)
        ):
            return True
        text = str(current).casefold()
        if any(marker in text for marker in _CORESIMULATOR_WEDGE_SUBSTRINGS):
            return True
        for linked in (current.__cause__, current.__context__):
            if linked is not None and id(linked) not in seen:
                queue.append(linked)
    return False


def is_wda_death_error(error: BaseException | None) -> bool:
    """Return True when `error` (or its cause chain) reflects a dead or hung WDA."""
    if error is None or isinstance(error, WDASessionLostError):
        return False
    seen: set[int] = set()
    queue: list[BaseException] = [error]
    while queue:
        current = queue.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, WDASessionLostError):
            return False
        for cls in type(current).__mro__:
            if cls.__name__ in _WDA_DEATH_CLASS_NAMES:
                return True
        text = str(current).casefold()
        if any(marker in text for marker in _WDA_DEATH_SUBSTRINGS):
            return True
        for linked in (current.__cause__, current.__context__):
            if linked is not None and id(linked) not in seen:
                queue.append(linked)
    return False


@contextmanager
def suppress_non_wda(*exceptions: type[BaseException]) -> Iterator[None]:
    """Suppress `exceptions` unless they indicate WDA death or a CoreSimulator wedge."""
    try:
        yield
    except exceptions as error:
        if (
            isinstance(error, WDASessionLostError)
            or is_wda_death_error(error)
            or is_coresimulator_wedge_error(error)
        ):
            raise


def _quit_best_effort(raw_driver: Any, timeout: float) -> None:
    """Best-effort quit of a dead driver without blocking past `timeout` seconds."""
    quit_fn = getattr(raw_driver, "quit", None)
    if quit_fn is None:
        return
    if timeout <= 0:
        with suppress(Exception):
            quit_fn()
        return

    def _run() -> None:
        with suppress(Exception):
            quit_fn()

    worker = threading.Thread(target=_run, daemon=True, name="wda-quit-best-effort")
    worker.start()
    worker.join(timeout)


_MANAGED_ATTRS = frozenset(
    {
        "_driver",
        "_create_driver",
        "_on_restart",
        "_recover_simulator",
        "_on_wedge",
        "_quit_timeout",
        "_max_wedge_recoveries",
        "_wedge_recovery_budget_seconds",
        "_clock",
        "_restart_count",
        "_wedge_recovery_count",
        "_wda_dead",
        "_recovery_depth",
    }
)


class ManagedDriver:
    """Mutable proxy around an Appium WebDriver that swaps sessions in place.

    Because every scenario helper, closure, `ACTIVE_DRIVER`, and `ScreenRun.driver`
    holds this same object, restarting the Appium session immediately updates every
    caller to use the fresh WebDriver instance.
    """

    def __init__(
        self,
        driver: Any,
        *,
        create_driver: Callable[[], Any],
        on_restart: Callable[[ManagedDriver], None] | None = None,
        recover_simulator: Callable[[float], Any] | None = None,
        on_wedge: Callable[[str], None] | None = None,
        quit_timeout: float = WDA_RESTART_QUIT_TIMEOUT_SECONDS,
        max_wedge_recoveries: int = 1,
        wedge_recovery_budget_seconds: float = CORESIMULATOR_RECOVERY_BUDGET_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        object.__setattr__(self, "_driver", driver)
        object.__setattr__(self, "_create_driver", create_driver)
        object.__setattr__(self, "_on_restart", on_restart)
        object.__setattr__(self, "_recover_simulator", recover_simulator)
        object.__setattr__(self, "_on_wedge", on_wedge)
        object.__setattr__(self, "_quit_timeout", quit_timeout)
        object.__setattr__(self, "_max_wedge_recoveries", max_wedge_recoveries)
        object.__setattr__(
            self, "_wedge_recovery_budget_seconds", wedge_recovery_budget_seconds
        )
        object.__setattr__(self, "_clock", clock)
        object.__setattr__(self, "_restart_count", 0)
        object.__setattr__(self, "_wedge_recovery_count", 0)
        object.__setattr__(self, "_wda_dead", False)
        object.__setattr__(self, "_recovery_depth", 0)

    @property
    def raw(self) -> Any:
        return self._driver

    @property
    def restart_count(self) -> int:
        return self._restart_count

    @property
    def wedge_recovery_count(self) -> int:
        return self._wedge_recovery_count

    @property
    def wda_dead(self) -> bool:
        return self._wda_dead

    @property
    def in_recovery_step(self) -> bool:
        return self._recovery_depth > 0

    @property
    def orientation(self) -> Any:
        return self._driver.orientation

    @orientation.setter
    def orientation(self, value: Any) -> None:
        # Preserve test_screens.ScreenRun.rotate's guard against drivers without
        # a real orientation property.
        assert isinstance(getattr(type(self._driver), "orientation", None), property), (
            "This Appium client has no orientation property to rotate the simulator"
        )
        self._driver.orientation = value

    def mark_wda_dead(self) -> None:
        self._wda_dead = True

    def quit(self) -> None:
        if self._wda_dead:
            _quit_best_effort(self._driver, self._quit_timeout)
            return
        self._driver.quit()

    def quit_best_effort(self) -> None:
        _quit_best_effort(self._driver, self._quit_timeout)

    def _note_wedge(self, reason: str) -> None:
        if self._on_wedge is not None:
            with suppress(Exception):
                self._on_wedge(reason)

    def _create_driver_bounded(self, remaining_seconds: float) -> Any:
        if remaining_seconds <= 0:
            raise TimeoutError(
                "CoreSimulator recovery exhausted its time budget before "
                "starting a new Appium session"
            )
        if remaining_seconds == float("inf"):
            return self._create_driver()
        outcome: dict[str, Any] = {}

        def _worker() -> None:
            try:
                outcome["driver"] = self._create_driver()
            except BaseException as exc:  # noqa: BLE001
                outcome["error"] = exc

        thread = threading.Thread(
            target=_worker, daemon=True, name="wda-create-driver-bounded"
        )
        thread.start()
        thread.join(remaining_seconds)
        if thread.is_alive():
            raise TimeoutError(
                f"Appium session creation timed out after {remaining_seconds:.1f}s "
                "during CoreSimulator recovery"
            )
        if "error" in outcome:
            raise outcome["error"]
        return outcome["driver"]

    def recover_wedged_simulator(
        self,
        what: str,
        error: BaseException,
    ) -> ManagedDriver:
        """Restart a wedged CoreSimulator once, rebuild the session, and record retry."""
        reason = retries.describe(error)
        if self._recover_simulator is None:
            self._wda_dead = True
            self._note_wedge(reason)
            raise CoreSimulatorRecoveryError(
                f"{what}: CoreSimulator wedged ({reason}) and no simulator "
                "recovery handler is configured"
            ) from error
        if self._wedge_recovery_count >= self._max_wedge_recoveries:
            self._wda_dead = True
            self._note_wedge(f"second CoreSimulator wedge at {what}: {reason}")
            raise CoreSimulatorRecoveryError(
                f"{what}: CoreSimulator wedged a second time "
                f"(after {self._wedge_recovery_count} simulator recovery); "
                f"failing fast: {reason}"
            ) from error

        started = self._clock()
        next_wedge = self._wedge_recovery_count + 1
        self._wedge_recovery_count = next_wedge
        retries.record_retry(
            f"CoreSimulator wedge recovery: {what}",
            next_wedge,
            self._max_wedge_recoveries + 1,
            reason,
            action="restart_coresimulator",
            wedge_count=next_wedge,
        )
        self._note_wedge(reason)
        try:
            remaining = check_time_budget(
                started,
                self._wedge_recovery_budget_seconds,
                f"CoreSimulator recovery ({what})",
                clock=self._clock,
                detail="before quitting dead driver",
            )
            _quit_best_effort(self._driver, min(self._quit_timeout, remaining))
            remaining = check_time_budget(
                started,
                self._wedge_recovery_budget_seconds,
                f"CoreSimulator recovery ({what})",
                clock=self._clock,
                detail="before restarting CoreSimulator",
            )
            self._recover_simulator(remaining)
            remaining = check_time_budget(
                started,
                self._wedge_recovery_budget_seconds,
                f"CoreSimulator recovery ({what})",
                clock=self._clock,
                detail="before restarting Appium session",
            )
            new_driver = self._create_driver_bounded(remaining)
        except BaseException as recovery_error:
            self._wda_dead = True
            self._note_wedge(
                f"CoreSimulator recovery failed at {what}: "
                f"{retries.describe(recovery_error)}"
            )
            raise CoreSimulatorRecoveryError(
                f"{what}: failed to recover wedged CoreSimulator ({reason}): "
                f"{retries.describe(recovery_error)}"
            ) from recovery_error

        self._driver = new_driver
        self._wda_dead = False
        self._restart_count += 1
        if self._on_restart is not None:
            self._on_restart(self)
        return self

    def restart_session(
        self,
        what: str,
        error: BaseException,
        *,
        attempt: int = 1,
        max_attempts: int = 2,
    ) -> ManagedDriver:
        """Quit the dead session best-effort, start a new one, and record the retry."""
        next_count = self._restart_count + 1
        retries.record_retry(
            f"WDA session restart: {what}",
            attempt,
            max_attempts,
            retries.describe(error),
            action="restart_appium_session",
            restart_count=next_count,
        )
        _quit_best_effort(self._driver, self._quit_timeout)
        try:
            new_driver = self._create_driver()
        except BaseException as restart_error:
            if is_coresimulator_wedge_error(restart_error):
                self._note_wedge(retries.describe(restart_error))
                if self._recover_simulator is not None:
                    return self.recover_wedged_simulator(what, restart_error)
            self._wda_dead = True
            raise WDASessionLostError(
                f"{what}: failed to restart Appium session after WDA death "
                f"({retries.describe(error)}): {retries.describe(restart_error)}"
            ) from restart_error
        self._driver = new_driver
        self._wda_dead = False
        self._restart_count = next_count
        if self._on_restart is not None:
            self._on_restart(self)
        return self

    def __getattr__(self, name: str) -> Any:
        return getattr(self._driver, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in _MANAGED_ATTRS:
            object.__setattr__(self, name, value)
            return
        if name == "orientation":
            ManagedDriver.orientation.fset(self, value)
            return
        setattr(self._driver, name, value)

    def __repr__(self) -> str:
        return (
            f"ManagedDriver(driver={self._driver!r}, "
            f"restart_count={self._restart_count})"
        )


def run_with_wda_recovery(
    driver: Any,
    what: str,
    action: Callable[[], T],
    *,
    max_restarts: int = 1,
    on_before_retry: Callable[[], None] | None = None,
) -> T:
    """Run `action`; on a WDA-death error, restart the Appium session once and repeat.

    - Non-WDA errors propagate unchanged without restarting.
    - A second WDA death in the same step fails cleanly with `WDASessionLostError`.
    - Nested calls inside an already-recovering step delegate to the outer step so a
      single step never restarts more than `max_restarts` times.
    - A driver without `restart_session` (e.g. a plain fake in legacy tests) runs
      `action` directly.
    """
    if max_restarts < 0:
        raise ValueError(f"max_restarts must be non-negative, got {max_restarts}")
    restart_fn = getattr(driver, "restart_session", None)
    if restart_fn is None or getattr(driver, "in_recovery_step", False):
        return action()

    has_depth = isinstance(driver, ManagedDriver)
    if has_depth:
        driver._recovery_depth += 1
    restarts_used = 0
    try:
        while True:
            try:
                return action()
            except BaseException as error:
                wedge = is_coresimulator_wedge_error(error)
                wda_dead = is_wda_death_error(error)
                if not wedge and not wda_dead:
                    raise
                if wedge:
                    recover_fn = getattr(driver, "recover_wedged_simulator", None)
                    if recover_fn is None:
                        raise
                    if restarts_used >= max_restarts:
                        mark_dead = getattr(driver, "mark_wda_dead", None)
                        if mark_dead is not None:
                            mark_dead()
                        note_wedge = getattr(driver, "_note_wedge", None)
                        if note_wedge is not None:
                            note_wedge(retries.describe(error))
                        raise CoreSimulatorRecoveryError(
                            f"{what}: CoreSimulator wedged again in the same step "
                            f"(after {restarts_used} recovery): "
                            f"{retries.describe(error)}"
                        ) from error
                    recover_fn(what, error)
                    restarts_used += 1
                    if on_before_retry is not None:
                        on_before_retry()
                    continue
                if restarts_used >= max_restarts:
                    mark_dead = getattr(driver, "mark_wda_dead", None)
                    if mark_dead is not None:
                        mark_dead()
                    raise WDASessionLostError(
                        f"{what}: WebDriverAgent died twice in the same step "
                        f"(after {restarts_used} session restart): "
                        f"{retries.describe(error)}"
                    ) from error
                restart_fn(
                    what,
                    error,
                    attempt=restarts_used + 1,
                    max_attempts=max_restarts + 1,
                )
                restarts_used += 1
                if on_before_retry is not None:
                    on_before_retry()
    finally:
        if has_depth:
            driver._recovery_depth -= 1


def check_time_budget(
    started: float,
    max_seconds: float | None,
    what: str,
    *,
    clock: Callable[[], float] = time.monotonic,
    detail: str = "",
) -> float:
    """Return remaining seconds in a time-capped recovery loop, or raise TimeoutError."""
    if max_seconds is None:
        return float("inf")
    elapsed = max(0.0, clock() - started)
    if elapsed >= max_seconds:
        suffix = f": {detail}" if detail else ""
        raise TimeoutError(
            f"{what}: exceeded {max_seconds:.0f}s recovery time limit "
            f"(elapsed {elapsed:.1f}s){suffix}"
        )
    return max(0.0, max_seconds - elapsed)
