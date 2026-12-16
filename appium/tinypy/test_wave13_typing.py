import json
import os
import subprocess
import time
from contextlib import suppress
from pathlib import Path

import pytest
from appium.webdriver.common.appiumby import AppiumBy
from appium.webdriver.webdriver import WebDriver
from selenium.common.exceptions import WebDriverException

from tinypy import expand_stress, freeze_diagnostics, personal_gloss
from tinypy import test_full_access as access
from tinypy import test_typing as typing
from tinypy.latency import (
    LOG_PREDICATE,
    parse_ndjson,
    parse_queue_dispositions,
    summarize_probe_queue,
)
from tinypy.simulator import Simulator, set_appearance, simctl

session = typing.session

CANCEL = "TinyPYUserGloss-Cancel"
TOUCH_HOLD = 0.035
PROBE_ERRORS = (AssertionError, OSError, WebDriverException, pytest.fail.Exception)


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


def focus_and_type(
    driver: WebDriver,
    simulator: Simulator,
    artifacts: Path,
    probe: dict,
    key_point: tuple[int, int],
    source_field: str | None = None,
) -> None:
    target_id = probe["field"]
    target = typing.element(driver, target_id)
    initial = target.get_attribute("value") or ""
    assert initial != probe["letter"], "Probe would match the field before typing"
    assert target.get_attribute("focused") != "true", f"{target_id} already focused"
    if source_field:
        source_before = access.field_value(driver, source_field)
    rect = target.rect
    target_point = (
        round(rect["x"] + rect["width"] / 2),
        round(rect["y"] + rect["height"] / 2),
    )
    key_id = f"{typing.KEY_PREFIX}{probe['letter']}"
    probe.update(initial=initial, field_point=target_point, key_point=key_point)
    # A person can only press a key once it is drawn. Tap the field, then press the
    # key the moment TinyPY's key shows up in the accessibility tree, with no settle
    # time. (e2e 48952001724 pressed 80 ms after the field tap, about 0.6 s before
    # the keyboard process had a view, so the touch landed on an empty sheet.)
    probe["action_started_at"] = time.time()
    try:
        typing.tap_points(driver, [target_point], hold=TOUCH_HOLD, gap=0)
        probe["field_tapped_at"] = time.time()
        deadline = time.monotonic() + 10
        while not driver.find_elements(AppiumBy.ACCESSIBILITY_ID, key_id):
            assert time.monotonic() < deadline, f"{key_id} never appeared"
        probe["key_visible_at"] = time.time()
        typing.tap_points(driver, [key_point], hold=TOUCH_HOLD, gap=0)
    finally:
        probe["action_returned_at"] = time.time()
    if "key_visible_at" in probe:
        probe["focus_to_key_visible_ms"] = round(
            1000 * (probe["key_visible_at"] - probe["field_tapped_at"]), 1
        )
        probe["key_visible_to_tap_done_ms"] = round(
            1000 * (probe["action_returned_at"] - probe["key_visible_at"]), 1
        )

    def delivered(current: WebDriver) -> bool:
        items = typing.by_id(current, target_id)
        if items:
            probe["observed"] = items[0].get_attribute("value") or ""
        return probe.get("observed") == probe["letter"]

    typing.wait(driver, 8).until(
        delivered,
        message=f"{probe['letter']!r} did not appear in newly focused {target_id}",
    )
    assert typing.by_id(driver, f"{typing.KEY_PREFIX}{probe['letter']}"), (
        "The field received a letter without the TinyPY keyboard becoming active"
    )
    if source_field:
        probe["previous_field_before"] = source_before
        probe["previous_field_after"] = access.field_value(driver, source_field)
        assert probe["previous_field_after"] == source_before, probe
    name = f"early-key-{probe['trial']}-{probe['case']}"
    typing.screenshot(simulator, artifacts, name)
    assert (artifacts / f"{name}.png").is_file(), f"Missing {name}.png"
    probe["screenshot"] = f"{name}.png"


def attach_early_trace(raw: str, probes: list[dict]) -> None:
    events = parse_ndjson(raw)
    queue = parse_queue_dispositions(raw)
    for probe in probes:
        if "action_returned_at" not in probe:
            continue
        start = probe["action_started_at"]
        end = probe["action_returned_at"] + 0.25
        probe["keyboard_events"] = [
            {
                "event": event.kind,
                "pid": event.pid,
                "keyboard_uptime_ns": event.timestamp_ns,
                "since_request_ms": round((event.logged_at - start) * 1000, 2),
            }
            for event in events
            if event.logged_at is not None
            and start <= event.logged_at <= end
            and event.kind
            in {
                "view_will_appear",
                "view_will_appear_finished",
                "view_did_appear",
                "view_did_appear_gap_ms",
                "keyboard_view_first_frame",
                "key_touch_received",
                "key_touch_finished",
            }
        ]
        dispositions, queue_summary = summarize_probe_queue(queue, start=start, end=end)
        probe["queue_dispositions"] = dispositions
        probe.update(queue_summary)


def save_early_trace(simulator: Simulator, artifacts: Path, probes: list[dict]) -> None:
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
        typing.LOG_WINDOW,
        timeout=120,
    )
    (artifacts / "early-key-trace.ndjson").write_text(raw + "\n", encoding="utf-8")
    attach_early_trace(raw, probes)


def test_early_key(session: tuple[Simulator, WebDriver], artifacts: Path) -> None:
    simulator, driver = session
    typing.enable_keyboard(driver)
    access.home_screen(driver, simulator)
    # The gloss editor stays read-only until the keyboard has confirmed Full Access
    # (e2e 48850148435: 添加一个词 did nothing). Run the app's own check first.
    access.home_access_state(driver, simulator, True)
    access.open_user_gloss(driver)

    def new_modal() -> None:
        if typing.by_id(driver, CANCEL):
            typing.element(driver, CANCEL).click()
            typing.wait(driver).until(lambda _: not typing.by_id(driver, CANCEL))
        typing.element(driver, access.GLOSS_ADD_ID).click()
        typing.element(driver, access.GLOSS_WORD_ID)

    new_modal()
    typing.element(driver, access.GLOSS_WORD_ID).click()
    assert typing.select_tinypy(driver), "TinyPY did not appear in the two-field editor"
    access.set_ascii_mode(driver, False)
    typing.calibrate_keyboard(driver)
    centers = access.key_centers(driver, "ns")

    records = []
    failures = []
    trace_error = None
    try:
        for trial in range(1, 6):
            for case, identifier, letter, previous in (
                ("fresh", access.GLOSS_WORD_ID, "n", None),
                ("switch", access.GLOSS_TEXT_ID, "s", access.GLOSS_WORD_ID),
            ):
                probe = {
                    "trial": trial,
                    "case": case,
                    "field": identifier,
                    "letter": letter,
                }
                records.append(probe)
                try:
                    new_modal()
                    if previous:
                        typing.element(driver, previous).click()
                        assert typing.select_tinypy(driver), (
                            "TinyPY missing before field switch"
                        )
                    else:
                        assert not typing.by_id(driver, f"{typing.KEY_PREFIX}n"), (
                            "TinyPY keys were visible before the fresh field received focus"
                        )
                    focus_and_type(
                        driver, simulator, artifacts, probe, centers[letter], previous
                    )
                except PROBE_ERRORS as error:
                    probe["error"] = f"{type(error).__name__}: {error}"
                    failures.append(f"{trial} {case}: {probe['error']}")
                    freeze_diagnostics.capture_freeze_diagnostics(
                        simulator,
                        artifacts,
                        f"early-key-{trial}-{case}-failed",
                        reason=probe["error"],
                    )
                    typing.screenshot(
                        simulator, artifacts, f"early-key-{trial}-{case}-failed"
                    )
    finally:
        try:
            save_early_trace(simulator, artifacts, records)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            trace_error = str(error)
        (artifacts / "early-key.json").write_text(
            json.dumps(
                {"trials": records, "trace_error": trace_error},
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
    assert not failures, "\n".join(failures)


def test_populated_gloss(session: tuple[Simulator, WebDriver], artifacts: Path) -> None:
    simulator, driver = session
    typing.enable_keyboard(driver)
    typing.open_editor(driver, simulator)
    memory = {
        "simulator_udid": simulator.udid,
        "runtime": simulator.runtime,
        "budget_bytes": typing.FOOTPRINT_BUDGET,
        "populated_gloss": {},
    }

    def save_memory() -> None:
        (artifacts / "memory.json").write_text(
            json.dumps(memory, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    for rows in (5_000, personal_gloss.LARGE_TABLE_ROWS):
        record = memory["populated_gloss"][str(rows)] = {"requested_rows": rows}
        personal_gloss.measure_trial(
            driver,
            simulator,
            artifacts,
            record,
            save_memory,
            {"hold": 0.08, "gap": 0.20, "single": True},
        )


def test_expand_collapse_stress(
    session: tuple[Simulator, WebDriver], artifacts: Path
) -> None:
    """Expand and collapse candidates 40x in light and 40x in dark with a freeze bound."""
    simulator, driver = session
    typing.enable_keyboard(driver)
    expand_point: list[tuple[int, int]] = []

    def close_editor() -> None:
        with suppress(*PROBE_ERRORS):
            if typing.by_id(driver, typing.HOST_FIELD):
                typing.element(driver, "Cancel", seconds=5).click()
                typing.wait(driver, 10).until(
                    lambda _: not typing.by_id(driver, typing.HOST_FIELD)
                )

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
        )
    finally:
        with suppress(OSError, RuntimeError, subprocess.TimeoutExpired):
            set_appearance(simulator.udid, "light")
