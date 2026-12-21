"""Unit tests for WebDriverAgent death detection, session restart, and time caps.

Runnable locally without Appium or Selenium:
    python -m pytest -q appium/tinypy/test_wda_recovery.py
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from tinypy import expand_stress, retries, timing_guards, wda_recovery

E2E_DIR = Path(__file__).resolve().parent


class FakeWebDriverError(Exception):
    pass


class TimeoutException(FakeWebDriverError):
    pass


class StaleElementReferenceException(FakeWebDriverError):
    pass


class InvalidSessionIdException(FakeWebDriverError):
    pass


class RemoteDisconnected(Exception):
    pass


class ProtocolError(Exception):
    pass


class MaxRetryError(Exception):
    pass


class FakeDriver:
    """Minimal fake WebDriver whose calls can fail on demand and track session id."""

    def __init__(
        self,
        session_id: int,
        *,
        fail_with: list[BaseException | None] | None = None,
        quit_delay: float = 0.0,
        quit_error: BaseException | None = None,
    ) -> None:
        self.session_id = session_id
        self._fail_with = list(fail_with or [])
        self._quit_delay = quit_delay
        self._quit_error = quit_error
        self.calls: list[str] = []
        self.settings: dict[str, object] = {"waitForIdleTimeout": 1}
        self._orientation = "PORTRAIT"
        self.quit_called = False

    @property
    def orientation(self) -> str:
        return self._orientation

    @orientation.setter
    def orientation(self, value: str) -> None:
        self.calls.append(f"orientation={value}")
        self._orientation = value

    def execute_script(self, script: str, args: dict | None = None) -> object:
        self.calls.append(f"execute_script:{script}")
        if self._fail_with:
            err = self._fail_with.pop(0)
            if err is not None:
                raise err
        return {"session_id": self.session_id, "script": script, "args": args}

    def get_settings(self) -> dict[str, object]:
        self.calls.append("get_settings")
        return dict(self.settings)

    def update_settings(self, updates: dict[str, object]) -> None:
        self.calls.append(f"update_settings:{sorted(updates.items())}")
        self.settings.update(updates)

    def quit(self) -> None:
        self.quit_called = True
        if self._quit_delay > 0:
            time.sleep(self._quit_delay)
        if self._quit_error is not None:
            raise self._quit_error


@pytest.fixture
def retry_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, list[str]]:
    lines: list[str] = []
    monkeypatch.setattr(retries, "_state", {"folder": None, "emit": None})
    retries.start(tmp_path, lines.append)
    return tmp_path, lines


def read_retries(folder: Path) -> list[dict]:
    return json.loads((folder / retries.RETRIES_FILE).read_text(encoding="utf-8"))


# --- 1. Capability timeout values ---


def test_session_capabilities_keep_launch_allowance_and_cap_proxy_command_at_120s() -> (
    None
):
    assert wda_recovery.WDA_LAUNCH_TIMEOUT_MS == 600_000
    assert wda_recovery.WDA_CONNECTION_TIMEOUT_MS == 120_000
    assert wda_recovery.WDA_COMMAND_TIMEOUT_MS == 120_000
    parsed = json.loads(wda_recovery.WDA_COMMAND_TIMEOUTS_CAP)
    assert parsed == {"default": 120_000}

    typing_src = (E2E_DIR / "test_typing.py").read_text(encoding="utf-8")
    assert 'set_capability("wdaLaunchTimeout", wda_recovery.WDA_LAUNCH_TIMEOUT_MS)' in (
        typing_src
    )
    assert '"wdaConnectionTimeout", wda_recovery.WDA_CONNECTION_TIMEOUT_MS' in (
        typing_src
    )
    assert '"commandTimeouts", wda_recovery.WDA_COMMAND_TIMEOUTS_CAP' in typing_src


# --- 2. WDA-death error classification ---


@pytest.mark.parametrize(
    "error",
    [
        FakeWebDriverError(
            "Message: Could not proxy command to the remote server. "
            "Original error: timeout of 120000ms exceeded"
        ),
        TimeoutException(
            "Message: The driver did not receive any response from the "
            "'mobileActivateApp' command within 120000 ms"
        ),
        RemoteDisconnected("Remote end closed connection without response"),
        ProtocolError("('Connection aborted.', RemoteDisconnected('closed'))"),
        ConnectionRefusedError("Connection refused"),
        MaxRetryError("HTTPConnectionPool: Max retries exceeded"),
        InvalidSessionIdException("A session is either terminated or not started"),
        FakeWebDriverError("Message: Session does not exist"),
        FakeWebDriverError("Message: invalid session id"),
        FakeWebDriverError("Message: no such session"),
    ],
)
def test_is_wda_death_error_detects_all_transport_and_session_failures(
    error: BaseException,
) -> None:
    assert wda_recovery.is_wda_death_error(error) is True


def test_is_wda_death_error_follows_exception_cause_chain() -> None:
    root = RemoteDisconnected("Remote end closed connection without response")
    wrapped = RuntimeError("wrapper")
    wrapped.__cause__ = root
    assert wda_recovery.is_wda_death_error(wrapped) is True


@pytest.mark.parametrize(
    "error",
    [
        AssertionError("Expected '苹果'"),
        TimeoutException("Missing visible accessibility element 'TinyPYKey-p'"),
        StaleElementReferenceException("element is stale"),
        ValueError("bad argument"),
        FileNotFoundError("missing.png"),
        wda_recovery.WDASessionLostError("already exhausted"),
    ],
)
def test_is_wda_death_error_ignores_non_wda_errors(error: BaseException) -> None:
    assert wda_recovery.is_wda_death_error(error) is False


# --- 3. Core recovery: 0 deaths, 1 death -> restart -> success, 2 deaths -> fail ---


def test_zero_deaths_runs_once_without_restarting(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, lines = retry_log
    created: list[FakeDriver] = []
    first = FakeDriver(1)

    def make_driver() -> FakeDriver:
        drv = FakeDriver(len(created) + 2)
        created.append(drv)
        return drv

    driver = wda_recovery.ManagedDriver(first, create_driver=make_driver)
    result = wda_recovery.run_with_wda_recovery(
        driver,
        "tap key",
        lambda: driver.execute_script("mobile: tap", {"x": 1, "y": 2}),
    )
    assert result["session_id"] == 1
    assert driver.restart_count == 0
    assert created == []
    assert first.quit_called is False
    assert read_retries(folder) == []
    assert lines == []


def test_one_wda_death_restarts_session_once_and_repeats_step(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, lines = retry_log
    first = FakeDriver(
        1,
        fail_with=[
            FakeWebDriverError(
                "Could not proxy command to the remote server. "
                "Original error: timeout of 120000ms exceeded"
            )
        ],
    )
    second = FakeDriver(2)
    on_restart_seen: list[int] = []

    driver = wda_recovery.ManagedDriver(
        first,
        create_driver=lambda: second,
        on_restart=lambda d: on_restart_seen.append(d.raw.session_id),
    )

    result = wda_recovery.run_with_wda_recovery(
        driver,
        "activate com.apple.Preferences",
        lambda: driver.execute_script("mobile: activateApp"),
    )

    assert result["session_id"] == 2
    assert first.quit_called is True
    assert driver.raw is second
    assert driver.restart_count == 1
    assert driver.wda_dead is False
    assert on_restart_seen == [2]
    assert second.calls == ["execute_script:mobile: activateApp"]

    entries = read_retries(folder)
    assert len(entries) == 1
    assert entries[0]["what"] == "WDA session restart: activate com.apple.Preferences"
    assert entries[0]["attempt"] == 1
    assert entries[0]["max_attempts"] == 2
    assert entries[0]["action"] == "restart_appium_session"
    assert entries[0]["restart_count"] == 1
    assert "Could not proxy command" in entries[0]["reason"]
    assert len(lines) == 1 and lines[0].startswith("RETRY ")


def test_two_wda_deaths_in_same_step_fail_cleanly_without_second_restart(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, _ = retry_log
    first = FakeDriver(1, fail_with=[RemoteDisconnected("gone #1")])
    second = FakeDriver(2, fail_with=[ProtocolError("Connection aborted #2")])
    created = [second]

    def make_driver() -> FakeDriver:
        assert created, "must not restart a second time in the same step"
        return created.pop(0)

    driver = wda_recovery.ManagedDriver(first, create_driver=make_driver)

    with pytest.raises(
        wda_recovery.WDASessionLostError,
        match=r"steps/tinypy-enabled: WebDriverAgent died twice in the same step",
    ):
        wda_recovery.run_with_wda_recovery(
            driver,
            "steps/tinypy-enabled",
            lambda: driver.execute_script("mobile: activateApp"),
        )

    assert first.quit_called is True
    assert second.quit_called is False
    assert driver.restart_count == 1
    assert driver.wda_dead is True
    assert len(read_retries(folder)) == 1


@pytest.mark.parametrize(
    "error",
    [
        AssertionError("Expected 苹果"),
        TimeoutException("Missing visible accessibility element 'TinyPYKey-p'"),
        ValueError("unexpected value"),
    ],
)
def test_non_wda_errors_do_not_restart(
    retry_log: tuple[Path, list[str]], error: BaseException
) -> None:
    folder, _ = retry_log
    first = FakeDriver(1, fail_with=[error])
    restarts = 0

    def make_driver() -> FakeDriver:
        nonlocal restarts
        restarts += 1
        return FakeDriver(2)

    driver = wda_recovery.ManagedDriver(first, create_driver=make_driver)

    with pytest.raises(type(error)) as raised:
        wda_recovery.run_with_wda_recovery(
            driver, "check candidate", lambda: driver.execute_script("mobile: tap")
        )

    assert raised.value is error
    assert restarts == 0
    assert driver.restart_count == 0
    assert first.quit_called is False
    assert read_retries(folder) == []


def test_restart_failure_raises_clean_wda_session_lost_error(
    retry_log: tuple[Path, list[str]],
) -> None:
    first = FakeDriver(1, fail_with=[ConnectionRefusedError("refused")])

    def broken_factory() -> FakeDriver:
        raise MaxRetryError("Appium unreachable")

    driver = wda_recovery.ManagedDriver(first, create_driver=broken_factory)

    with pytest.raises(
        wda_recovery.WDASessionLostError,
        match="failed to restart Appium session",
    ):
        wda_recovery.run_with_wda_recovery(
            driver, "open editor", lambda: driver.execute_script("mobile: deepLink")
        )

    assert driver.wda_dead is True
    assert driver.restart_count == 0


def test_best_effort_quit_does_not_block_on_hung_old_driver(
    retry_log: tuple[Path, list[str]],
) -> None:
    unblock = threading.Event()

    class HungQuitDriver(FakeDriver):
        def quit(self) -> None:
            self.quit_called = True
            unblock.wait(timeout=5.0)

    first = HungQuitDriver(1, fail_with=[RemoteDisconnected("dead")])
    second = FakeDriver(2)
    driver = wda_recovery.ManagedDriver(
        first, create_driver=lambda: second, quit_timeout=0.05
    )

    started = time.monotonic()
    try:
        result = wda_recovery.run_with_wda_recovery(
            driver,
            "quick recovery",
            lambda: driver.execute_script("mobile: queryAppState"),
        )
        elapsed = time.monotonic() - started
    finally:
        unblock.set()

    assert result["session_id"] == 2
    assert first.quit_called is True
    assert elapsed < 1.0


# --- 4. Driver-holder propagation & nested steps ---


def test_all_driver_holders_and_orientation_property_use_new_driver_after_restart(
    retry_log: tuple[Path, list[str]],
) -> None:
    first = FakeDriver(1, fail_with=[InvalidSessionIdException("session gone")])
    second = FakeDriver(2)
    driver = wda_recovery.ManagedDriver(first, create_driver=lambda: second)

    # Simulate every holder pattern in the suite: ACTIVE_DRIVER, ScreenRun.driver,
    # and closures capturing `driver`.
    active_driver_slot = [driver]

    class FakeScreenRun:
        def __init__(self, drv) -> None:
            self.driver = drv

        def rotate(self, orientation: str) -> None:
            assert isinstance(getattr(type(self.driver), "orientation", None), property)
            self.driver.orientation = orientation

    run = FakeScreenRun(driver)

    def closure():
        return driver.execute_script("mobile: tap")

    assert isinstance(getattr(type(run.driver), "orientation", None), property)

    result = wda_recovery.run_with_wda_recovery(driver, "step-1", closure)
    assert result["session_id"] == 2
    assert active_driver_slot[0].raw is second
    assert run.driver.raw is second

    run.rotate("LANDSCAPE")
    assert second.orientation == "LANDSCAPE"
    assert first.orientation == "PORTRAIT"
    assert active_driver_slot[0].execute_script("mobile: screenshot")["session_id"] == 2


def test_nested_recovery_steps_do_not_double_restart(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, _ = retry_log
    first = FakeDriver(1, fail_with=[RemoteDisconnected("death 1")])
    second = FakeDriver(2, fail_with=[RemoteDisconnected("death 2")])
    third = FakeDriver(3)
    pool = [second, third]
    driver = wda_recovery.ManagedDriver(first, create_driver=lambda: pool.pop(0))

    def outer() -> object:
        return wda_recovery.run_with_wda_recovery(
            driver,
            "inner step",
            lambda: driver.execute_script("mobile: activateApp"),
        )

    with pytest.raises(wda_recovery.WDASessionLostError, match="outer step"):
        wda_recovery.run_with_wda_recovery(driver, "outer step", outer)

    assert driver.restart_count == 1
    assert pool == [third]
    assert len(read_retries(folder)) == 1


# --- 5. Settings recovery time caps & fast WDA-death propagation ---


def test_bring_to_front_propagates_wda_death_immediately_and_recovers_on_restart(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, _ = retry_log
    first = FakeDriver(
        1,
        fail_with=[
            FakeWebDriverError(
                "Could not proxy command to the remote server. "
                "Original error: timeout of 120000ms exceeded"
            )
        ],
    )
    second = FakeDriver(2)
    driver = wda_recovery.ManagedDriver(first, create_driver=lambda: second)
    relaunch_calls = 0

    def run_bring_to_front() -> int:
        def relaunch() -> None:
            nonlocal relaunch_calls
            relaunch_calls += 1

        return retries.bring_to_front(
            lambda: driver.execute_script("mobile: activateApp"),
            relaunch,
            lambda: retries.RUNNING_FOREGROUND,
            "activate com.apple.Preferences",
            errors=(FakeWebDriverError,),
            fatal=wda_recovery.is_wda_death_error,
            max_seconds=wda_recovery.SETTINGS_RECOVERY_BUDGET_SECONDS,
        )

    tries = wda_recovery.run_with_wda_recovery(
        driver, "activate com.apple.Preferences", run_bring_to_front
    )
    assert tries == 1
    # Must NOT have burned relaunch attempts on the dead first session.
    assert relaunch_calls == 0
    assert driver.restart_count == 1
    assert driver.raw is second
    assert len(read_retries(folder)) == 1


def test_bring_to_front_caps_total_recovery_time(
    retry_log: tuple[Path, list[str]],
) -> None:
    now = [0.0]

    def slow_activate() -> None:
        now[0] += 905.0
        raise FakeWebDriverError("Preferences did not launch")

    with pytest.raises(TimeoutError, match="exceeded 900s time limit"):
        retries.bring_to_front(
            slow_activate,
            lambda: None,
            lambda: 1,
            "activate com.apple.Preferences",
            errors=(FakeWebDriverError,),
            attempts=3,
            max_seconds=900.0,
            clock=lambda: now[0],
        )


def test_retry_settings_apps_list_caps_total_recovery_time(
    retry_log: tuple[Path, list[str]],
) -> None:
    now = [0.0]
    relaunch_calls = 0

    def scan(_attempt: int) -> tuple[bool, bool]:
        now[0] += 500.0
        return False, False

    def relaunch() -> None:
        nonlocal relaunch_calls
        relaunch_calls += 1
        now[0] += 450.0

    with pytest.raises(TimeoutError, match="exceeded 900s recovery time limit"):
        timing_guards.retry_settings_apps_list(
            scan,
            relaunch,
            max_attempts=3,
            max_seconds=900.0,
            clock=lambda: now[0],
        )
    assert relaunch_calls == 1


def test_wait_for_idle_zero_skips_restore_when_wda_dies() -> None:
    driver = FakeDriver(1)
    with pytest.raises(RemoteDisconnected), timing_guards.wait_for_idle_zero(driver):
        raise RemoteDisconnected("WDA gone")
    # Set waitForIdleTimeout=0 on enter, but did NOT issue a doomed restore call.
    assert driver.calls == [
        "get_settings",
        "update_settings:[('waitForIdleTimeout', 0)]",
    ]


# --- 6. Stress scenario recovery integration ---


def test_expand_stress_restarts_session_on_single_wda_death_and_passes(
    tmp_path: Path, retry_log: tuple[Path, list[str]]
) -> None:
    first = FakeDriver(1)
    second = FakeDriver(2)
    driver = wda_recovery.ManagedDriver(first, create_driver=lambda: second)

    now = [0.0]
    expanded = [False]
    died_once = [False]
    prepared_sessions: list[int] = []

    def prepare(_appearance: str) -> None:
        prepared_sessions.append(driver.raw.session_id)
        expanded[0] = False

    def tap_expand() -> None:
        now[0] += 0.1
        if not died_once[0]:
            died_once[0] = True
            raise FakeWebDriverError("Could not proxy command to the remote server")
        expanded[0] = not expanded[0]

    record = expand_stress.run_expand_collapse_stress(
        simulator=None,
        driver=driver,
        artifacts=tmp_path,
        prepare_appearance=prepare,
        tap_expand=tap_expand,
        is_expanded=lambda: expanded[0],
        is_collapsed=lambda: not expanded[0],
        cycles=2,
        min_cycles=2,
        appearances=("light",),
        pause_seconds=0.0,
        clock=lambda: now[0],
        sleep=lambda s: now.__setitem__(0, now[0] + s),
        wall_clock=lambda: now[0],
    )

    assert driver.restart_count == 1
    assert prepared_sessions == [1, 2]
    assert record["frozen"] is False
    assert record["appearances"]["light"]["completed_cycles"] == 2
    assert len(read_retries(retry_log[0])) == 1


def test_expand_stress_fails_cleanly_on_two_wda_deaths_without_marking_frozen(
    tmp_path: Path, retry_log: tuple[Path, list[str]]
) -> None:
    first = FakeDriver(1)
    second = FakeDriver(2)
    driver = wda_recovery.ManagedDriver(first, create_driver=lambda: second)
    now = [0.0]

    def always_dead_tap() -> None:
        now[0] += 0.1
        raise RemoteDisconnected("WDA died")

    with pytest.raises(
        wda_recovery.WDASessionLostError,
        match="WebDriverAgent died twice in the same step",
    ):
        expand_stress.run_expand_collapse_stress(
            simulator=None,
            driver=driver,
            artifacts=tmp_path,
            prepare_appearance=lambda _: None,
            tap_expand=always_dead_tap,
            is_expanded=lambda: True,
            is_collapsed=lambda: True,
            cycles=2,
            min_cycles=2,
            appearances=("light",),
            pause_seconds=0.0,
            clock=lambda: now[0],
            sleep=lambda s: now.__setitem__(0, now[0] + s),
            wall_clock=lambda: now[0],
        )

    assert driver.restart_count == 1
    assert driver.wda_dead is True
