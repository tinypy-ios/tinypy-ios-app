"""Dedicated simulator job for the candidate-grid expand/collapse stress check.

Runs in its own `simulator (stress)` matrix leg instead of `simulator (wave13)` so
`wave13` (69 min baseline, 120 min limit) never breaches 110 min under CI runner load.
"""

from __future__ import annotations

import os
import subprocess
import time
from contextlib import suppress
from pathlib import Path

import pytest
from appium.webdriver.webdriver import WebDriver
from selenium.common.exceptions import (
    StaleElementReferenceException,
    WebDriverException,
)

from tinypy import expand_stress
from tinypy import test_full_access as access
from tinypy import test_typing as typing
from tinypy.latency import LOG_PREDICATE, parse_expand_toggles
from tinypy.simulator import Simulator, set_appearance, simctl

session = typing.session

CLEANUP_ERRORS = (AssertionError, OSError, WebDriverException, pytest.fail.Exception)


@pytest.fixture
def artifacts(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Path:
    name = os.environ.get("TINYPY_E2E_ARTIFACTS")
    if name is None:
        pytest.skip("TINYPY_E2E_ARTIFACTS is not set")
    root = Path(name)
    folder = root / request.node.name.removeprefix("test_").replace("_", "-")
    folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TINYPY_E2E_ARTIFACTS", str(folder))
    return folder


def read_toggle_events(simulator: Simulator) -> list[dict]:
    """Read recent `candidates_expand_toggled` records from the keyboard latency log."""
    raw = simctl(
        "spawn",
        simulator.udid,
        "log",
        "show",
        "--info",
        "--style",
        "ndjson",
        "--predicate",
        LOG_PREDICATE,
        "--last",
        "120s",
        timeout=30,
    )
    return parse_expand_toggles(raw)


@pytest.fixture
def general_settings(
    session: tuple[Simulator, WebDriver],
) -> tuple[Simulator, WebDriver]:
    if getattr(session[0], "preseed_keyboard", False):
        return session
    # A WDA stall opening Apple's General page is a simulator setup error.
    # Keep registration and every keyboard interaction in the non-retried body.
    run_step = getattr(typing, "run_step", lambda _d, _w, fn: fn())
    run_step(
        session[1],
        "open General settings",
        lambda: typing.open_general_settings(session[1]),
    )
    return session


def test_expand_collapse_stress(
    general_settings: tuple[Simulator, WebDriver], artifacts: Path
) -> None:
    """Aim for 40x light + 40x dark within 12 minutes, requiring at least 20x each."""
    simulator, driver = general_settings
    run_step = getattr(typing, "run_step", lambda _d, _w, fn: fn())
    if getattr(simulator, "preseed_keyboard", False):
        run_step(
            driver,
            "enable keyboard",
            lambda: typing.ensure_keyboard_enabled(driver, simulator, artifacts),
        )
    else:
        run_step(
            driver,
            "enable keyboard from General",
            lambda: typing.enable_keyboard_from_general(driver),
        )
    expand_point: list[tuple[int, int]] = []

    def close_editor() -> None:
        try:
            if typing.by_id(driver, typing.HOST_FIELD):
                typing.element(driver, "Cancel", seconds=5).click()
                typing.wait(driver, 10).until(
                    lambda _: not typing.by_id(driver, typing.HOST_FIELD)
                )
        except CLEANUP_ERRORS as error:
            wda_mod = getattr(typing, "wda_recovery", None)
            if wda_mod is not None and (
                isinstance(error, wda_mod.WDASessionLostError)
                or wda_mod.is_wda_death_error(error)
            ):
                raise

    def prepare(appearance: str) -> None:
        close_editor()
        set_appearance(simulator.udid, appearance)
        typing.open_editor(driver, simulator)
        access.set_ascii_mode(driver, False)
        typing.calibrate_keyboard(driver)
        points = [
            typing.center(typing.element(driver, f"{typing.KEY_PREFIX}{letter}"))
            for letter in typing.APPLE_PINYIN
        ]
        typing.tap_points(driver, points, hold=0.08, gap=0.20, single=True)
        typing.wait(driver, 30).until(
            lambda current: (
                bool(typing.by_id(current, typing.EXPAND))
                and bool(typing.by_id(current, f"{typing.CANDIDATE_PREFIX}0"))
            ),
            message=(
                f"Candidates did not appear for {typing.APPLE_PINYIN!r} in {appearance}"
            ),
        )
        expand_point[:] = [typing.center(typing.element(driver, typing.EXPAND))]

    def tap_expand() -> None:
        typing.tap_points(driver, [expand_point[0]], hold=0.06, gap=0.09, single=True)

    def is_expanded() -> bool:
        return bool(typing.by_id(driver, typing.NEXT_PAGE))

    def is_collapsed() -> bool:
        return bool(typing.by_id(driver, f"{typing.KEY_PREFIX}q"))

    def probe_host() -> bool:
        return bool(typing.by_id(driver, typing.HOST_FIELD))

    try:
        expand_stress.run_expand_collapse_stress(
            simulator=simulator,
            driver=driver,
            artifacts=artifacts,
            prepare_appearance=prepare,
            tap_expand=tap_expand,
            is_expanded=is_expanded,
            is_collapsed=is_collapsed,
            cleanup_appearance=lambda _: close_editor(),
            probe_host=probe_host,
            read_toggle_events=lambda: read_toggle_events(simulator),
            ignored_exceptions=(StaleElementReferenceException,),
            wall_clock=time.time,
        )
    finally:
        with suppress(OSError, RuntimeError, subprocess.TimeoutExpired):
            set_appearance(simulator.udid, "light")
