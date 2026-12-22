import json
import os
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from functools import partial
from pathlib import Path
from string import ascii_lowercase
from xml.etree import ElementTree

import pytest
from appium.webdriver.common.appiumby import AppiumBy
from selenium.common.exceptions import TimeoutException, WebDriverException

from tinypy import freeze_diagnostics, retries, timing_guards, wda_recovery
from tinypy import test_typing as typing
from tinypy.duo_screen import DUO_DISPLAYS
from tinypy.screen_checks import (
    check_grid_last_row,
    check_key_frames,
    check_settings_row_crop,
    crop_points,
    settings_row_problems,
    settings_row_safe_band,
    settings_scroll_column,
    settings_tinypy_row,
)
from tinypy.screen_geometry import (
    LETTERS,
    NUMBERS,
    SYMBOLS,
    apple_keyboard,
    apple_state_verified,
    extension_offset,
    frame,
    layout_problems,
    named,
    native_point,
    overlap,
    screen_orientation,
    screen_size,
    shown,
    tiny_key_frames,
)
from tinypy.simulator import DEVICE_NAME, Simulator, set_appearance, simctl

artifacts = typing.artifacts
session = typing.session

STEP_ERRORS = (
    AssertionError,
    OSError,
    RuntimeError,
    subprocess.TimeoutExpired,
    ElementTree.ParseError,
    WebDriverException,
    pytest.fail.Exception,
)
KEY = typing.KEY_PREFIX
PINYIN = typing.APPLE_PINYIN
CHINESE_MODE = "中文，切换到英文"
ENGLISH_MODE = "英文，切换到中文"
LANG, SPACE, NUM, SYM, ABC = (
    f"{KEY}{suffix}" for suffix in ("Lang", "Space", "123", "Symbols", "Pinyin")
)
# Light-appearance captures with the simulator turned sideways, next to light/ and dark/.
LANDSCAPE = "landscape"
SCREEN_ROLE = os.environ.get("TINYPY_E2E_SCREEN_ROLE")
SCREEN_NAME = f"{DEVICE_NAME} inner" if SCREEN_ROLE == "duo-inner" else DEVICE_NAME
DELETE_NOTICE = "TinyPYDeleteConfirmation"
DELETE_LABEL = "已删除「苹果」"
# The notice must appear within DELETE_APPEAR of the tap landing and stays up for 2 s.
DELETE_WINDOW = 2.0
DELETE_APPEAR = 1.2
SETTINGS_SEARCH_ATTEMPTS = 3
SETTINGS_SEARCH_POLL_SECONDS = 8.0
SETTINGS_SEARCH_NO_RESULTS_GRACE = 2.0
SETTINGS_SEARCH_RETRY_PAUSE = 5.0
SETTINGS_APPS_SCROLL_STEPS = 20
SETTINGS_TINYPY_SCROLL_STEPS = 24
SETTINGS_CLEAR_SCROLL_STEPS = 6


class ScreenRun:
    def __init__(self, simulator: Simulator, driver, folder: Path):
        self.simulator = simulator
        self.driver = driver
        self.folder = folder
        self.destination = folder / "setup"
        self.profile = typing.TAP_PROFILES[0][1:]
        self.first_overflow = None

    def save(self, relative: str, *, skip_source: bool = False) -> None:
        target = self.destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        errors = []
        if not skip_source:
            try:
                target.with_suffix(".xml").write_text(
                    self.driver.page_source, encoding="utf-8"
                )
            except (OSError, WebDriverException) as error:
                errors.append(f"page source: {error}")
        try:
            typing.screenshot(self.simulator, target.parent, target.name)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            errors.append(f"screenshot: {error}")
        if errors:
            raise AssertionError(f"{target}: {'; '.join(errors)}")

    def run_recovered(self, name: str, action: Callable[[], object]) -> object:
        return wda_recovery.run_with_wda_recovery(self.driver, name, action)

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        try:
            yield
            self.save(name)
        except STEP_ERRORS as error:
            failed_slug = f"{name.removeprefix('steps/')}-failed"
            # Sample the keyboard host process before page_source / recovery actions.
            freeze_diagnostics.capture_freeze_diagnostics(
                self.simulator,
                self.destination / "steps",
                failed_slug,
                reason=f"{type(error).__name__}: {error}",
            )
            wda_dead = isinstance(
                error, wda_recovery.WDASessionLostError
            ) or wda_recovery.is_wda_death_error(error)
            try:
                self.save(f"steps/{failed_slug}", skip_source=wda_dead)
            except (AssertionError, OSError) as evidence_error:
                error.add_note(str(evidence_error))
            if name == "tinypy-english":
                self.save_keyboard_lifecycle()
            error.add_note(f"{self.destination.name}: {name}")
            raise

    def save_keyboard_lifecycle(self) -> None:
        target = self.destination / "steps/tinypy-english-lifecycle.txt"
        with suppress(OSError):
            try:
                log = simctl(
                    "spawn",
                    self.simulator.udid,
                    "log",
                    "show",
                    "--last",
                    "3m",
                    "--info",
                    "--style",
                    "compact",
                    "--predicate",
                    f'subsystem == "{self.simulator.extension_id}" AND category == "FcitxLog"',
                    timeout=20,
                )
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                log = str(error)
            target.write_text(log + "\n", encoding="utf-8")

    def source(self) -> ElementTree.Element:
        return ElementTree.fromstring(self.driver.page_source)

    def until(self, condition, message: str, seconds: float = 20):
        return typing.wait(self.driver, seconds).until(condition, message=message)

    def tap(self, identifier: str) -> None:
        typing.tap(typing.element(self.driver, identifier))

    def keyboard_process(self) -> int | None:
        with suppress(AssertionError, OSError, subprocess.SubprocessError):
            return self.simulator.keyboard_pid()
        return None

    def tap_language(self) -> None:
        hold, gap, _ = self.profile
        point = typing.center(typing.element(self.driver, LANG))
        typing.tap_points(self.driver, [point], hold=hold, gap=gap, single=True)

    def type_pinyin(self, text: str, *, single: bool | None = None) -> None:
        hold, gap, profile_single = self.profile
        single = profile_single if single is None else single
        typing.tap_points(
            self.driver,
            [
                typing.center(typing.element(self.driver, f"{KEY}{letter}"))
                for letter in text
            ],
            hold=hold,
            gap=gap,
            single=single,
        )

    def close_editor(self) -> None:
        if typing.by_id(self.driver, typing.HOST_FIELD):
            typing.element(self.driver, "Cancel").click()
            self.until(
                lambda driver: not typing.by_id(driver, typing.HOST_FIELD),
                "Editor did not close",
            )

    def open_tiny(self) -> None:
        self.close_editor()
        typing.open_editor(self.driver, self.simulator)
        typing.calibrate_keyboard(self.driver)
        typing.expect_commit(self.driver, "")

    def set_switch(self, identifier: str, on: bool) -> None:
        # A SwiftUI Toggle reports its whole row as the switch, and a tap at the row's
        # centre lands on the label, which does not flip it (e2e 47731383621). Tap the
        # switch at the right end of the row and wait until the value changes.
        want = "1" if on else "0"
        for _ in range(3):
            toggle = typing.element(self.driver, identifier)
            if toggle.get_attribute("value") == want:
                return
            with suppress(Exception):
                self.driver.execute_script(
                    "mobile: scroll", {"elementId": toggle.id, "toVisible": True}
                )
            rect = typing.element(self.driver, identifier).rect
            # A row cut off by the bottom edge counts as visible, so nothing scrolled and
            # the tap landed below the screen (iPhone 17, e2e 50962366063). Drag it clear,
            # in the list's left margin so that no row takes the drag for a tap.
            height = self.driver.get_window_size()["height"]
            for _ in range(3):
                if rect["y"] + rect["height"] / 2 <= height - 50:
                    break
                self.driver.execute_script(
                    "mobile: dragFromToForDuration",
                    {
                        "duration": 0.5,
                        "fromX": 6,
                        "fromY": height * 0.75,
                        "toX": 6,
                        "toY": height * 0.45,
                    },
                )
                rect = typing.element(self.driver, identifier).rect
            point = (
                int(rect["x"] + rect["width"] - 40),
                int(rect["y"] + rect["height"] / 2),
            )
            typing.tap_points(self.driver, [point], hold=0.08, gap=0.4, single=True)
            with suppress(Exception):
                self.until(
                    lambda driver: (
                        typing.element(driver, identifier).get_attribute("value")
                        == want
                    ),
                    f"{identifier} did not change",
                    seconds=3,
                )
        value = typing.element(self.driver, identifier).get_attribute("value")
        assert value == want, f"{identifier} is {value!r}, wanted {want!r}"

    def voice_switch(self) -> None:
        self.home()
        toggle = typing.element(self.driver, "TinyPYHome-VoiceToggle")
        if toggle.get_attribute("enabled") != "true":
            self.open_tiny()
            assert not typing.by_id(self.driver, "TinyPYKey-Voice"), (
                "Voice key visible without relay configuration"
            )
            return
        self.open_tiny()
        assert not typing.by_id(self.driver, "TinyPYKey-Voice"), (
            "Voice key should be hidden by default"
        )
        self.home()
        self.set_switch("TinyPYHome-VoiceToggle", True)
        self.open_tiny()
        voice = typing.element(self.driver, "TinyPYKey-Voice")
        space = typing.element(self.driver, "TinyPYKey-Space")
        space_y = space.rect["y"]
        assert voice.rect["x"] + voice.rect["width"] <= space.rect["x"] + 1, (
            "Voice key is not immediately left of space"
        )
        assert voice, "Voice key missing when enabled"
        point = typing.center(voice)
        typing.tap_points(self.driver, [point], hold=1.0, gap=0.2, single=True)
        status = self.until(
            lambda driver: next(iter(typing.by_id(driver, "TinyPYVoiceStatus")), None),
            "Voice hold produced no candidate-bar status",
            seconds=8,
        )
        status_text = (
            status.get_attribute("label") or status.get_attribute("value") or ""
        )
        assert any(
            phrase in status_text
            for phrase in (
                "正在听",
                "正在准备",
                "识别中",
                "没有",
                "无法",
                "先在",
                "语音",
                "等出现",
            )
        ), f"Unexpected voice status: {status_text!r}"
        assert typing.by_id(self.driver, "TinyPYKey-Space"), (
            "Keyboard did not survive the voice hold"
        )
        held_y = typing.element(self.driver, "TinyPYKey-Space").rect["y"]
        assert abs(held_y - space_y) <= 2, (
            f"Voice status moved the keys: space y {space_y} -> {held_y}"
        )
        self.home()
        self.set_switch("TinyPYHome-VoiceToggle", False)
        self.open_tiny()
        assert not typing.by_id(self.driver, "TinyPYKey-Voice"), (
            "Voice key visible when disabled"
        )
        assert not typing.by_id(self.driver, "TinyPYVoiceStatus"), (
            "Voice status still shown after the key was switched off"
        )
        off_y = typing.element(self.driver, "TinyPYKey-Space").rect["y"]
        assert abs(off_y - space_y) <= 2, (
            f"Keys moved after the voice key was switched off: {space_y} -> {off_y}"
        )

    def add_apple(self) -> None:
        driver = self.driver
        with self.step("steps/apple-add-list"):
            typing.element(driver, "BackButton").click()
            typing.settings_cell(driver, "Add New Keyboard", "AddNewKeyboard").click()
        with self.step("steps/apple-simplified-chinese"):
            # Search instead of scrolling: a swipe through the long language list once
            # landed as a tap and added Basque, so no Apple reference shots were taken.
            row = None
            fields = typing.visible(
                driver,
                typing.AppiumBy.IOS_PREDICATE,
                'type == "XCUIElementTypeSearchField"',
            )
            if fields:
                with suppress(Exception):
                    fields[0].click()
                    fields[0].send_keys("Simplified")
                    row = typing.wait(driver, 15).until(
                        lambda _: next(
                            iter(
                                typing.visible(
                                    driver,
                                    typing.AppiumBy.IOS_PREDICATE,
                                    'type == "XCUIElementTypeCell" AND '
                                    '(label BEGINSWITH[c] "Chinese, Simplified" '
                                    'OR name ==[c] "zh_Hans")',
                                )
                            ),
                            None,
                        )
                    )
            if row is None:
                row = typing.settings_cell(driver, "Chinese, Simplified", "zh_Hans")
            row.click()
        with self.step("steps/apple-qwerty-selected"):
            typing.settings_cell(
                driver,
                "Pinyin - QWERTY",
                "Pinyin – QWERTY",
                "Pinyin (QWERTY)",
                "Pinyin QWERTY",
                "拼音 - QWERTY",
            ).click()
        with self.step("steps/apple-qwerty-enabled"):
            typing.element(driver, "Done").click()
            typing.settings_cell(
                driver,
                "Chinese, Simplified",
                "Simplified Chinese",
                "zh_Hans",
                "Pinyin",
                "简体拼音",
            )

    def close_voice_handoff(self) -> None:
        """Close what a voice hold leaves over the app: the microphone prompt and the
        app's recorder sheet (the keyboard hands recording to the app after 3 s)."""
        driver = self.driver
        # The microphone prompt belongs to the system, not the app: switch_to.alert
        # does not reach it on iOS 27, mobile: alert does.
        with wda_recovery.suppress_non_wda(WebDriverException):
            driver.execute_script(
                "mobile: alert", {"action": "accept", "buttonLabel": "Allow"}
            )
        with wda_recovery.suppress_non_wda(WebDriverException):
            if typing.by_id(driver, "Allow"):
                typing.element(driver, "Allow").click()
        if typing.by_id(driver, "完成并插入"):
            typing.element(driver, "取消").click()
            self.until(
                lambda d: not typing.by_id(d, "完成并插入"),
                "Voice recorder sheet did not close",
                seconds=8,
            )

    def scroll_home_to_top(self) -> None:
        """Bring the trial field back after set_switch scrolled the page down (iPhone 17,
        e2e 50994026879). typing.reveal already does this on the Duo cover screen."""
        if typing.FRAME_VISIBILITY:
            return
        driver = self.driver
        with suppress(TimeoutException):
            self.until(lambda _: self.main_visible(), "Home page not in front")
        height = driver.get_window_size()["height"]
        for _ in range(4):
            if not self.main_visible() or typing.by_id(driver, "TinyPYHome-TrialField"):
                return
            driver.execute_script(
                "mobile: dragFromToForDuration",
                {
                    "duration": 0.5,
                    "fromX": 6,
                    "fromY": height * 0.35,
                    "toX": 6,
                    "toY": height * 0.70,
                },
            )

    def home(self) -> None:
        driver = self.driver
        self.close_voice_handoff()
        if typing.by_id(driver, typing.HOST_FIELD):
            typing.element(driver, "Cancel").click()
        typing.bring_to_front(driver, self.simulator.bundle_id)
        self.scroll_home_to_top()
        typing.element(driver, "TinyPYHome-TrialField", seconds=60)
        self.until(
            lambda _: self.main_visible(),
            "Missing visible TinyPY navigation title, or editor is still visible",
        )

    def capture_home_icon(self) -> None:
        driver = self.driver
        springboard = "com.apple.springboard"
        driver.execute_script("mobile: pressButton", {"name": "home"})
        driver.update_settings({"defaultActiveApplication": springboard})
        wda_died = False
        try:
            self.until(
                lambda _: (
                    driver.execute_script("mobile: activeAppInfo").get("bundleId")
                    == springboard
                ),
                "Home button did not show SpringBoard",
            )
            icon = 'type == "XCUIElementTypeIcon"'
            self.until(
                lambda _: typing.visible(driver, AppiumBy.IOS_PREDICATE, icon),
                "No app icons appeared on SpringBoard",
            )
            predicate = f'{icon} AND (name == "TinyPY" OR label == "TinyPY")'
            for page in range(6):
                if typing.by_id(driver, "App Library"):
                    break
                if typing.visible(driver, AppiumBy.IOS_PREDICATE, predicate):
                    self.save_icon("home-screen-light")
                    return
                if page < 5:
                    driver.execute_script("mobile: swipe", {"direction": "left"})
            raise AssertionError("TinyPY icon was not visible on a Home Screen page")
        except BaseException as error:
            wda_died = isinstance(
                error, wda_recovery.WDASessionLostError
            ) or wda_recovery.is_wda_death_error(error)
            raise
        finally:
            if not wda_died:
                driver.update_settings({"defaultActiveApplication": "auto"})

    def capture_settings_icon(self) -> None:
        try:
            self.capture_settings_icon_once()
        except STEP_ERRORS as error:
            (self.destination / "icon-settings-error.txt").write_text(
                f"{type(error).__name__}: {error}"[:2000] + "\n", encoding="utf-8"
            )
            raise

    def capture_settings_icon_once(self) -> None:
        driver = self.driver
        settings_started = time.monotonic()

        def remaining_settings_budget(phase: str) -> float:
            return wda_recovery.check_time_budget(
                settings_started,
                wda_recovery.SETTINGS_RECOVERY_BUDGET_SECONDS,
                "Settings icon lookup",
                detail=phase,
            )

        typing.bring_to_front(driver, typing.SETTINGS)
        row_types = '(type == "XCUIElementTypeButton" OR type == "XCUIElementTypeCell")'
        apps_predicate = (
            f'{row_types} AND (name == "com.apple.settings.apps" OR label == "Apps")'
        )
        search_field_predicate = 'type == "XCUIElementTypeSearchField"'
        search_button_predicate = (
            'type == "XCUIElementTypeButton" AND name == "Search" AND label == "Search"'
        )
        clear_text_predicate = (
            'type == "XCUIElementTypeButton" '
            'AND (name == "Clear text" OR label == "Clear text")'
        )
        close_search_predicate = (
            'type == "XCUIElementTypeButton" AND '
            '(name == "close" OR label == "close" OR name == "Cancel" OR label == "Cancel")'
        )
        keyboard_search_predicate = (
            'type == "XCUIElementTypeButton" AND name == "Search" AND label == "search"'
        )

        def drag_list(
            direction: str,
            fraction: float = 0.45,
            row_frame: tuple[int, int, int, int] | None = None,
        ) -> None:
            source = self.source()
            safe_top, safe_bottom, _ = settings_row_safe_band(
                source, frame_visibility=typing.FRAME_VISIBILITY
            )
            col_x, col_w = settings_scroll_column(source, row_frame=row_frame)
            x = round(col_x + (col_w / 2 if row_frame is not None else col_w * 0.45))
            band_top = safe_top + 20
            band_bottom = max(band_top + 40, safe_bottom - 20)
            span = max(40, round((band_bottom - band_top) * fraction))
            if direction == "up":
                from_y, to_y = band_bottom, max(band_top, band_bottom - span)
            else:
                from_y, to_y = band_top, min(band_bottom, band_top + span)
            driver.execute_script(
                "mobile: dragFromToForDuration",
                {
                    "duration": 0.35,
                    "fromX": x,
                    "fromY": from_y,
                    "toX": x,
                    "toY": to_y,
                },
            )
            time.sleep(0.35)

        def dismiss_search() -> None:
            for _ in range(2):
                buttons = typing.visible(
                    driver, AppiumBy.IOS_PREDICATE, close_search_predicate
                )
                if not buttons:
                    break
                with wda_recovery.suppress_non_wda(WebDriverException):
                    buttons[0].click()
                time.sleep(0.4)

        def unwind_settings() -> None:
            dismiss_search()
            # Keyboard setup previously left Settings several pages deep.
            for _ in range(6):
                back = typing.by_id(driver, "BackButton")
                if not back:
                    break
                # The button is replaced while the previous page slides away (e2e
                # 48952001724, standard: stale BackButton); look it up again next pass.
                with wda_recovery.suppress_non_wda(WebDriverException):
                    back[0].click()
                time.sleep(0.3)

        def open_search_field():
            for step in range(7):
                fields = typing.visible(
                    driver, AppiumBy.IOS_PREDICATE, search_field_predicate
                )
                if fields:
                    return fields[0]
                buttons = typing.visible(
                    driver, AppiumBy.IOS_PREDICATE, search_button_predicate
                )
                if buttons:
                    with wda_recovery.suppress_non_wda(WebDriverException):
                        buttons[0].click()
                    time.sleep(0.4)
                    fields = typing.visible(
                        driver, AppiumBy.IOS_PREDICATE, search_field_predicate
                    )
                    if fields:
                        return fields[0]
                if step < 6:
                    drag_list("down", fraction=0.5)
            return None

        def scroll_row_clear() -> tuple[int, bool]:
            scrolled = 0
            for _ in range(SETTINGS_CLEAR_SCROLL_STEPS):
                source = self.source()
                details, problems = settings_row_problems(
                    source, frame_visibility=typing.FRAME_VISIBILITY
                )
                if not problems:
                    return scrolled, True
                row_pt = details["row_pt"]
                if row_pt is None:
                    return scrolled, False
                keyboards = details["obstruction_frames_pt"]["keyboards"]
                if any(overlap(row_pt, kb, tolerance=0) for kb in keyboards):
                    keys = typing.visible(
                        driver, AppiumBy.IOS_PREDICATE, keyboard_search_predicate
                    )
                    if keys:
                        with wda_recovery.suppress_non_wda(WebDriverException):
                            keys[0].click()
                        time.sleep(0.4)
                        scrolled += 1
                        continue
                safe_top, safe_bottom, _ = settings_row_safe_band(
                    source, frame_visibility=typing.FRAME_VISIBILITY
                )
                row_center = row_pt[1] + row_pt[3] / 2
                target_center = (safe_top + safe_bottom) / 2
                delta = row_center - target_center
                band = max(1, safe_bottom - safe_top)
                fraction = min(0.55, max(0.25, abs(delta) / band))
                drag_list(
                    "up" if delta >= 0 else "down",
                    fraction=fraction,
                    row_frame=row_pt,
                )
                scrolled += 1
            _, problems = settings_row_problems(
                self.source(), frame_visibility=typing.FRAME_VISIBILITY
            )
            return scrolled, not problems

        def has_no_results(source: ElementTree.Element) -> bool:
            return any(
                "No Results" in (node.get("label") or "")
                or "No Results" in (node.get("value") or "")
                for node in source.iter("XCUIElementTypeStaticText")
            )

        unwind_settings()
        route: str | None = None
        search_attempts = 0
        scrolled_clear = 0

        # Settings search can return nothing on a fresh simulator while its index fills;
        # wait and retype up to three times before falling back to the Apps list.
        try:
            has_search = open_search_field() is not None
        except WebDriverException as error:
            if wda_recovery.is_wda_death_error(error):
                raise
            has_search = False
        if has_search:
            for attempt in range(1, SETTINGS_SEARCH_ATTEMPTS + 1):
                remaining_settings_budget(f"search attempt {attempt}")
                search_attempts = attempt
                try:
                    field = open_search_field()
                    if field is None:
                        break
                    with wda_recovery.suppress_non_wda(WebDriverException):
                        field.click()
                    clear_buttons = typing.visible(
                        driver, AppiumBy.IOS_PREDICATE, clear_text_predicate
                    )
                    if clear_buttons:
                        with wda_recovery.suppress_non_wda(WebDriverException):
                            clear_buttons[0].click()
                        time.sleep(0.25)
                    elif attempt > 1:
                        dismiss_search()
                        field = open_search_field()
                        if field is None:
                            break
                        with wda_recovery.suppress_non_wda(WebDriverException):
                            field.click()
                    fields = typing.visible(
                        driver, AppiumBy.IOS_PREDICATE, search_field_predicate
                    )
                    if not fields:
                        break
                    fields[0].send_keys("TinyPY")
                    deadline = time.monotonic() + SETTINGS_SEARCH_POLL_SECONDS
                    no_results_since: float | None = None
                    while time.monotonic() < deadline:
                        source = self.source()
                        if (
                            settings_tinypy_row(
                                source, frame_visibility=typing.FRAME_VISIBILITY
                            )
                            is not None
                        ):
                            scrolled_clear, clear = scroll_row_clear()
                            if clear:
                                route = "settings-search"
                                break
                        if has_no_results(source):
                            if no_results_since is None:
                                no_results_since = time.monotonic()
                            elif (
                                time.monotonic() - no_results_since
                                >= SETTINGS_SEARCH_NO_RESULTS_GRACE
                            ):
                                break
                        time.sleep(0.5)
                    reason = "Settings search returned no TinyPY row"
                except WebDriverException as error:
                    if wda_recovery.is_wda_death_error(error):
                        raise
                    reason = retries.describe(error)
                if route is not None:
                    break
                if attempt < SETTINGS_SEARCH_ATTEMPTS:
                    remaining_settings_budget(f"before search retry {attempt + 1}")
                    retries.record_retry(
                        "settings search",
                        attempt,
                        SETTINGS_SEARCH_ATTEMPTS,
                        reason,
                    )
                    time.sleep(SETTINGS_SEARCH_RETRY_PAUSE)

        if route is None:

            def open_and_scan_apps(_attempt: int) -> tuple[bool, bool]:
                unwind_settings()
                entry = None
                for direction, limit in (
                    ("up", SETTINGS_APPS_SCROLL_STEPS),
                    ("down", 10),
                ):
                    for step in range(limit + 1):
                        matches = typing.visible(
                            driver, AppiumBy.IOS_PREDICATE, apps_predicate
                        )
                        if matches:
                            entry = matches[0]
                            break
                        if step < limit:
                            drag_list(direction, fraction=0.5)
                    if entry is not None:
                        break
                assert entry is not None, (
                    "Missing Apps row in Settings after search returned nothing"
                )
                source = self.source()
                safe_top, safe_bottom, _ = settings_row_safe_band(
                    source, frame_visibility=typing.FRAME_VISIBILITY
                )
                entry_rect = entry.rect
                if entry_rect["y"] + entry_rect["height"] > safe_bottom:
                    drag_list("up", fraction=0.35)
                    matches = typing.visible(
                        driver, AppiumBy.IOS_PREDICATE, apps_predicate
                    )
                    if matches:
                        entry = matches[0]
                elif entry_rect["y"] < safe_top:
                    drag_list("down", fraction=0.35)
                    matches = typing.visible(
                        driver, AppiumBy.IOS_PREDICATE, apps_predicate
                    )
                    if matches:
                        entry = matches[0]
                entry.click()

                def on_apps_screen(current: ElementTree.Element) -> bool:
                    return (
                        any(
                            node.get("name") == "Apps"
                            for node in current.iter("XCUIElementTypeNavigationBar")
                        )
                        or any(
                            node.get("name") == "Search Apps"
                            for node in current.iter("XCUIElementTypeSearchField")
                        )
                        or any(
                            node.get("name")
                            in (
                                "com.apple.Settings.Apps.DefaultApps",
                                "com.apple.Settings.Apps.Hidden",
                            )
                            for node in current.iter("XCUIElementTypeButton")
                        )
                        or settings_tinypy_row(
                            current, frame_visibility=typing.FRAME_VISIBILITY
                        )
                        is not None
                    )

                def apps_populated(_driver) -> bool:
                    current = self.source()
                    return on_apps_screen(current) and (
                        timing_guards.settings_apps_list_loaded(current)
                        or settings_tinypy_row(
                            current, frame_visibility=typing.FRAME_VISIBILITY
                        )
                        is not None
                    )

                try:
                    self.until(
                        apps_populated,
                        "Settings did not populate the Apps list",
                        seconds=15,
                    )
                except TimeoutException as error:
                    if wda_recovery.is_wda_death_error(error):
                        raise
                    current = self.source()
                    if on_apps_screen(
                        current
                    ) and not timing_guards.settings_apps_list_loaded(current):
                        # Preferences rendered an empty Apps CollectionView (0 rows, not
                        # even Apple's built-in apps); let the retry helper relaunch it.
                        return False, False
                    raise

                for direction, limit in (
                    ("up", SETTINGS_TINYPY_SCROLL_STEPS),
                    ("down", 10),
                ):
                    for step in range(limit + 1):
                        remaining_settings_budget(
                            f"Apps list scroll {direction} {step}"
                        )
                        if (
                            settings_tinypy_row(
                                self.source(), frame_visibility=typing.FRAME_VISIBILITY
                            )
                            is not None
                        ):
                            return True, True
                        if step < limit:
                            drag_list(direction, fraction=0.5)
                return False, True

            def relaunch_settings() -> None:
                with wda_recovery.suppress_non_wda(WebDriverException):
                    driver.terminate_app(typing.SETTINGS)
                time.sleep(1.0)
                typing.bring_to_front(driver, typing.SETTINGS)

            found = timing_guards.retry_settings_apps_list(
                open_and_scan_apps,
                relaunch_settings,
                max_seconds=remaining_settings_budget("Settings Apps list"),
            )
            assert found, "TinyPY row not found in Settings search or Apps list"
            scrolled_clear, _ = scroll_row_clear()
            route = "apps-list"

        self.save_icon("settings-light")
        check_settings_row_crop(
            self.destination,
            route=route,
            search_attempts=search_attempts,
            scrolled_clear=scrolled_clear,
            frame_visibility=typing.FRAME_VISIBILITY,
        )

    def save_icon(self, name: str) -> None:
        self.save(name)
        assert (self.destination / f"{name}.png").is_file(), f"Missing {name}.png"

    def main_visible(self) -> bool:
        return any(
            # The Duo cover screen reports every node hidden; its frame says more.
            (shown(node) or (typing.FRAME_VISIBILITY and frame(node) is not None))
            and named(node, "TinyPY")
            for node in self.source().iter("XCUIElementTypeNavigationBar")
        ) and not typing.by_id(self.driver, typing.HOST_FIELD)

    def calibrate_typing(self) -> None:
        results = []
        for name, *profile in typing.TAP_PROFILES:
            self.profile = profile
            with self.step(f"steps/typing-{name}"):
                self.type_pinyin(PINYIN)
                with suppress(TimeoutException):
                    self.until(
                        lambda driver: len(self.raw_input()) >= len(PINYIN),
                        f"{PINYIN} not typed",
                        seconds=10,
                    )
                time.sleep(1)
                typed = self.raw_input()
                results.append({"profile": name, "typed": typed})
                (self.folder / "screens-typing-profiles.json").write_text(
                    json.dumps(results, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
            for _ in range(len(typed) + 2):
                if not typing.editor_value(self.driver) and not typing.is_composing(
                    self.driver
                ):
                    break
                point = typing.center(typing.element(self.driver, typing.BACKSPACE))
                typing.tap_points(self.driver, [point], hold=0.1, gap=0.3, single=True)
            typing.expect_commit(self.driver, "")
            if typed == PINYIN:
                return
        pytest.fail(f"No TAP_PROFILES entry typed {PINYIN!r} exactly: {results!r}")

    def raw_input(self) -> str:
        value = typing.editor_value(self.driver)
        return value.replace("'", "").replace(" ", "")

    def apple_from_menu(self) -> bool:
        # A tap on the globe only toggles between the two most recent keyboards;
        # holding it opens the list of all of them.
        with self.step("steps/apple-globe-menu"):

            def globe() -> tuple[int, int]:
                return typing.globe_center(
                    typing.element(self.driver, typing.NEXT_KEYBOARD)
                )

            def keyboard_list() -> ElementTree.Element | None:
                return next(
                    (
                        node
                        for node in self.source().iter("XCUIElementTypeTable")
                        if shown(node) and named(node, "InputSwitcherTable")
                    ),
                    None,
                )

            # A hold read as a tap only moves on to the next keyboard, which has a
            # globe of its own: nothing to undo before holding again.
            with suppress(TimeoutException):
                typing.long_press(
                    self.driver,
                    globe,
                    lambda: keyboard_list() is not None,
                    lambda: None,
                    "keyboard list from the globe key",
                    message="Holding the globe key did not open the keyboard list",
                    holds=typing.GLOBE_HOLD_SECONDS,
                )
            time.sleep(1)
            self.save("steps/apple-globe-menu-open")
            menu = keyboard_list()
            if menu is None:
                return False
            rows = [
                node
                for node in menu.iter("XCUIElementTypeCell")
                if shown(node) and self.is_apple_pinyin(node.get("label", ""))
            ]
            if len(rows) != 1:
                return False
            bounds = frame(rows[0])
            assert bounds is not None
            x, y, width, height = bounds
            point = round(x + width / 2), round(y + height / 2)
            typing.tap_points(self.driver, [point], hold=0.09, gap=0.2, single=True)
            self.require_apple()
            return True

    @staticmethod
    def is_apple_pinyin(label: str) -> bool:
        label = label.casefold()
        return "tinypy" not in label and any(
            alias in label for alias in ("pinyin", "simplified", "拼音", "简体")
        )

    def apple_letters(self) -> None:
        with suppress(*STEP_ERRORS):
            if self.apple_from_menu():
                return
        if apple_state_verified(self.source(), "idle"):
            return
        targets = []
        for attempt in range(1, 6):
            with self.step(f"steps/apple-switch-{attempt}"):
                globe = typing.element(self.driver, typing.NEXT_KEYBOARD)
                target = globe.get_attribute("value") or ""
                targets.append(target)
                point = typing.globe_center(globe)
                typing.tap_points(self.driver, [point], hold=0.09, gap=0.2, single=True)
                if apple_state_verified(self.source(), "idle"):
                    return
                self.until(
                    lambda driver, previous=target: any(
                        (item.get_attribute("value") or "") != previous
                        for item in typing.by_id(driver, typing.NEXT_KEYBOARD)
                    ),
                    f"{typing.NEXT_KEYBOARD!r} did not advance from {target!r}",
                    seconds=8,
                )
                if self.is_apple_pinyin(target):
                    self.require_apple()
                    return
        pytest.fail(
            f"No native Simplified Pinyin destination on {typing.NEXT_KEYBOARD!r}; values: {targets!r}"
        )

    def require_apple(self) -> None:
        # ElementTree leaf nodes have false truth values. Wait on an explicit
        # presence check so the result cannot depend on how many children it has.
        self.until(
            lambda _: apple_keyboard(self.source()) is not None,
            "Apple keyboard did not become visible after selection",
            seconds=8,
        )

    def tap_native(self, *aliases: str) -> None:
        hold, gap, _ = self.profile
        typing.tap_points(
            self.driver,
            [native_point(self.source(), aliases)],
            hold=hold,
            gap=max(gap, 0.2),
            single=True,
        )

    def wait_apple_state(self, state: str) -> None:
        try:
            self.until(
                lambda _: apple_state_verified(self.source(), state),
                f"Apple {state} state was not exposed in the page source",
                seconds=5,
            )
        except TimeoutException:
            # Keep the image when the system keyboard is visible. The sheet
            # labels it unverified if the saved XML cannot identify the state.
            self.require_apple()

    def capture_apple(self) -> None:
        with self.step("apple-idle"):
            self.open_tiny()
            self.apple_letters()
            self.wait_apple_state("idle")
        with self.step("apple-123"):
            self.tap_native(*NUMBERS)
            self.wait_apple_state("123")
        with self.step("apple-symbols"):
            self.tap_native(*SYMBOLS)
            self.wait_apple_state("symbols")
        with self.step("apple-composing"):
            self.tap_native(*LETTERS)
            self.wait_apple_state("idle")
            for letter in PINYIN:
                self.tap_native(letter)
            self.wait_apple_state("composing")

    def check_compact_strip_end(self) -> int:
        source = self.source()
        expand = next(
            (node for node in source.iter() if node.get("name") == typing.EXPAND), None
        )
        expand_bounds = frame(expand) if expand is not None and shown(expand) else None
        assert expand_bounds is not None, "Missing compact-strip chevron frame"

        assert abs(expand_bounds[2] - 44) <= 1, expand_bounds
        for strip in source.iter("XCUIElementTypeScrollView"):
            bounds = frame(strip)
            if bounds is None or abs(bounds[0] + bounds[2] + 4 - expand_bounds[0]) > 1:
                continue
            cells = [
                node
                for node in strip.iter()
                if node.get("name", "").startswith(typing.CANDIDATE_PREFIX)
                and node.get("visible") == "true"
            ]
            if cells:
                break
        else:
            pytest.fail("Missing visible candidate cells in the compact strip")

        right_edge = bounds[0] + bounds[2]
        for cell in cells:
            cell_bounds = frame(cell)
            label = cell.get("label")
            assert cell_bounds is not None, (
                f"Missing compact candidate frame for {label}"
            )
            x, _, width, _ = cell_bounds
            assert bounds[0] - 1 <= x and x + width <= right_edge + 1, (
                f"Candidate {label} straddles the strip edge at x={right_edge}: "
                f"[{x}, {x + width}]"
            )

        indices = sorted(
            int(cell.get("name").removeprefix(typing.CANDIDATE_PREFIX))
            for cell in cells
        )
        assert indices == list(range(len(cells))), indices
        return len(cells)

    def capture_strip_example(
        self, name: str, pinyin: str, word: str, gloss: str
    ) -> None:
        with self.step(name):
            typing.type_checked(self.driver, pinyin, "", self.type_pinyin)

            def matches(driver) -> bool:
                cell = typing.labelled_candidate(driver, word)
                return cell is not None and gloss in (cell.get_attribute("value") or "")

            self.until(matches, f"Missing {word} with {gloss} in the compact strip")
            self.check_compact_strip_end()
        typing.clear_composition(self.driver, "", pinyin)

    def capture_tiny(self, *, delete: bool) -> None:
        driver = self.driver
        self.first_overflow = None
        with self.step("tinypy-idle"):
            self.open_tiny()
            if typing.element(driver, LANG).get_attribute("label") == ENGLISH_MODE:
                self.tap_language()
            self.legends(CHINESE_MODE, "空格 TinyPY 拼音")
            if self.destination.name == "light":
                typing.screenshot(
                    self.simulator, self.destination, "tinypy-space-label-full"
                )
                time.sleep(4)
                typing.screenshot(
                    self.simulator, self.destination, "tinypy-space-label-faded"
                )
        with self.step("tinypy-123"):
            self.tap(NUM)
            typing.element(driver, SYM)
            typing.element(driver, f"{KEY}，")
        with self.step("tinypy-symbols"):
            self.tap(SYM)
            typing.element(driver, NUM)
            typing.element(driver, f"{KEY}…")
        with self.step("steps/tinypy-letters-restored"):
            self.tap(ABC)
            typing.element(driver, f"{KEY}q")
            typing.calibrate_keyboard(driver)
        self.capture_strip_example(
            "tinypy-strip-corrective", "sheshipin", "奢侈品", "奢侈(chǐ)品"
        )
        self.capture_strip_example(
            "tinypy-strip-long-gloss", "shijian", "事件", "incident"
        )
        with self.step("tinypy-composing"):
            self.type_pinyin(PINYIN)
            self.until(
                lambda _: self.gloss_visible(),
                "Missing 苹果 with the apple gloss in the TinyPY candidate strip",
                seconds=60,
            )
        with self.step("tinypy-strip-pingguo"):
            first_overflow = self.check_compact_strip_end()
            self.first_overflow = first_overflow
        with self.step("tinypy-expanded"):
            self.tap(typing.EXPAND)
            typing.element(driver, typing.NEXT_PAGE)
            first = typing.first_candidate(driver)
            overflow = typing.element(
                driver, f"{typing.CANDIDATE_PREFIX}{first_overflow}"
            )
            assert overflow.rect["y"] >= first.rect["y"] + first.rect["height"] - 1
            assert abs(overflow.rect["height"] - 44) <= 1, overflow.rect
        with self.step("tinypy-delete-menu"):
            source = self.source()
            expand = next(
                (
                    node
                    for node in source.iter()
                    if node.get("name") == typing.EXPAND and shown(node)
                ),
                None,
            )
            assert expand is not None, (
                f"Missing {typing.EXPAND} in expanded candidate grid"
            )
            origin = extension_offset(source, expand)
            assert origin is not None, (
                "Missing extension origin in expanded candidate grid"
            )
            typing.KEYBOARD_ORIGIN[:] = origin
            self.tap(typing.EXPAND)
            typing.element(driver, f"{KEY}q")
            typing.calibrate_keyboard(driver)

            def retype() -> None:
                self.type_pinyin(PINYIN)
                self.until(
                    lambda _: self.gloss_visible(),
                    "Missing 苹果 with the apple gloss after retyping",
                    seconds=60,
                )

            # open_tiny left the editor empty. A press read as a tap commits 苹果,
            # which check_delete must not find in the field: it is deleted and the
            # pinyin retyped before the next press.
            typing.open_delete_menu(
                driver,
                lambda: self.until(
                    lambda current: typing.candidate(current, typing.APPLE),
                    "Missing 苹果 before long press",
                ),
                lambda: typing.retype_after_missed_hold(driver, "", retype),
                typing.APPLE,
            )
        if delete:
            self.check_delete()

    def gloss_visible(self) -> bool:
        match = typing.candidate(self.driver, typing.APPLE)
        return (
            match is not None
            and "apple" in (match.get_attribute("value") or "").casefold()
        )

    def set_gloss(self, enabled: bool) -> bool:
        driver = self.driver
        item = "打开英文释义" if enabled else "关闭英文释义"
        other = "关闭英文释义" if enabled else "打开英文释义"

        def locate() -> tuple[int, int]:
            return typing.center(typing.element(driver, LANG))

        def restore() -> None:
            if typing.element(driver, LANG).get_attribute("label") == ENGLISH_MODE:
                self.tap_language()

        typing.long_press(
            driver,
            locate,
            lambda: bool(typing.by_id(driver, item) or typing.by_id(driver, other)),
            restore,
            f"English gloss menu item {item}",
            message=f"Missing English gloss menu item {item!r}",
        )
        if typing.by_id(driver, item):
            self.tap(item)
            # Typing while the menu was still closing committed the first syllable
            # (品 for "pin") in 3801 and in this build's first run; a person reads the
            # strip before typing again, so wait for the menu to go and the strip to settle.
            with suppress(TimeoutException):
                self.until(
                    lambda current: (
                        not typing.by_id(current, item)
                        and not typing.by_id(current, other)
                    ),
                    "The English gloss menu stayed open",
                    seconds=5,
                )
            time.sleep(1.0)
            return True
        return False

    def check_gloss_switch(self) -> None:
        driver = self.driver
        restored = False

        def hidden_gloss(current) -> bool:
            match = typing.candidate(current, typing.APPLE)
            return (
                match is not None and not (match.get_attribute("value") or "").strip()
            )

        try:
            with self.step("tinypy-gloss-off"):
                assert self.set_gloss(False), "英文释义在重启测试前已经关闭"
                self.type_pinyin(PINYIN)
                self.until(hidden_gloss, "关闭英文释义后 苹果仍显示释义", seconds=60)
            typing.clear_composition(driver, "")
            with self.step("tinypy-gloss-off-after-restart"):
                self.close_editor()
                killed = typing.kill_keyboard(self.simulator)
                restart = self.destination / "tinypy-gloss-restart.json"
                restart.write_text(
                    json.dumps({"killed_pid": killed, "new_pid": None}, indent=2)
                    + "\n",
                    encoding="utf-8",
                )
                self.open_tiny()
                new = typing.wait_for_keyboard_pid(
                    driver, self.simulator, previous=killed
                )
                restart.write_text(
                    json.dumps({"killed_pid": killed, "new_pid": new}, indent=2) + "\n",
                    encoding="utf-8",
                )
                self.type_pinyin(PINYIN)
                self.until(hidden_gloss, "键盘重启后 苹果又显示释义", seconds=60)
            typing.clear_composition(driver, "")
            with self.step("tinypy-gloss-switch"):
                assert self.set_gloss(True), "重启测试后找不到打开英文释义的菜单项"
                self.type_pinyin(PINYIN)
                self.until(
                    lambda current: self.gloss_visible(),
                    "打开英文释义后 苹果没有恢复英文释义",
                    seconds=60,
                )
                restored = True
        finally:
            with suppress(*STEP_ERRORS):
                typing.clear_composition(driver, "")
            if not restored:
                with suppress(*STEP_ERRORS):
                    self.open_tiny()
                    self.set_gloss(True)

    def capture_delete_notice(self, word: str = typing.APPLE) -> dict:
        driver = self.driver
        expected_label = f"已删除「{word}」"
        button = typing.element(driver, typing.DELETE_WORD_ID)
        point = typing.center(button)
        source = self.source()
        anchor = next(
            (node for node in source.iter() if node.get("name") == typing.EXPAND), None
        )
        screen = screen_size(source)
        bar = frame(anchor) if anchor is not None else None
        assert bar is not None and screen is not None, (
            "Missing candidate strip viewport"
        )
        raw = self.destination / "steps/tinypy-delete-confirmation.png"
        predicate = f'name == "{DELETE_NOTICE}" AND label == "{expected_label}"' + (
            "" if typing.FRAME_VISIBILITY else " AND visible == true"
        )
        evidence: dict[str, object] = {
            "word": word,
            "expected": expected_label,
            "deadline_ms": DELETE_APPEAR * 1000,
            "display_ms": DELETE_WINDOW * 1000,
            "predicate": predicate,
        }
        try:
            with timing_guards.wait_for_idle_zero(driver):
                # Always poll after the tap returns up to DELETE_APPEAR (1.2 s) so a
                # slow tap request cannot skip checking an already-visible notice.
                started = time.monotonic()
                observed = timing_guards.observe_transient_notice(
                    lambda: typing.tap_points_fingers(
                        driver, [point], hold=0.04, interval=0.04
                    ),
                    lambda: driver.find_elements(AppiumBy.IOS_PREDICATE, predicate),
                    expected_label=expected_label,
                    deadline_sec=DELETE_APPEAR,
                    display_sec=DELETE_WINDOW,
                )
                evidence.update(observed)
                # XCUITest's own screenshot takes well under a second; `simctl io` took
                # 7-8 s on a loaded runner (e2e 48850148435), after the notice had gone.
                # The Duo needs simctl to pick its display.
                try:
                    if self.simulator.display_id is not None:
                        raise WebDriverException("Duo display needs simctl")
                    driver.get_screenshot_as_file(str(raw))
                except WebDriverException:
                    # On a loaded Duo runner simctl took over 8 s (e2e 48952001724). The
                    # claim is the AX match above; a missing picture is recorded, not fatal.
                    try:
                        self.simulator.capture_display(raw, timeout=30)
                    except subprocess.TimeoutExpired as error:
                        evidence["capture_error"] = str(error)
                        return evidence
                evidence["capture_ms"] = round(1000 * (time.monotonic() - started), 1)
                origin = (
                    extension_offset(source, anchor) if anchor is not None else None
                )
                assert origin is not None, (
                    "Missing keyboard origin for delete strip crop"
                )
                strip = (origin[0], origin[1] + bar[1], screen[0] - origin[0], bar[3])
                crop_points(
                    raw,
                    raw.with_name("tinypy-delete-confirmation-strip.png"),
                    strip,
                    screen,
                )
                return evidence
        finally:
            raw.with_suffix(".json").write_text(
                json.dumps(evidence, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

    def check_delete(self) -> None:
        driver = self.driver
        first = ""

        def verify_deleted(word: str) -> str:
            self.until(
                lambda _: (
                    not typing.by_id(driver, typing.DELETE_WORD_ID)
                    and typing.is_composing(driver)
                    and typing.candidate(driver, word) is None
                ),
                f"After 删词 the menu remained open, composing ended, or {word} stayed in the strip",
            )
            top = typing.first_candidate(driver).get_attribute("label")
            assert top and top != word, f"Invalid first candidate after 删词: {top!r}"
            return top

        def next_deletable_word() -> str:
            # TinyPY's blacklist only deletes multi-character words (2+ Han chars).
            for cell in typing.candidates(driver):
                label = cell.get_attribute("label") or ""
                if len(label) >= 2:
                    return label
            return typing.first_candidate(driver).get_attribute("label") or ""

        def retype() -> None:
            self.type_pinyin(PINYIN)
            self.until(
                lambda current: bool(typing.candidates(current)),
                "Missing candidates after retyping for delete confirmation retry",
                seconds=60,
            )

        def run_attempt(attempt: int) -> dict[str, object]:
            nonlocal first
            if attempt == 1:
                word = typing.APPLE
            else:
                word = next_deletable_word()
                assert len(word) >= 2, (
                    f"No multi-character candidate available for delete confirmation retry {attempt}: {word!r}"
                )
                typing.open_delete_menu(
                    driver,
                    lambda target=word: self.until(
                        lambda current: typing.candidate(current, target),
                        f"Missing {target} before long press",
                    ),
                    lambda: typing.retype_after_missed_hold(driver, "", retype),
                    word,
                )
            evidence = self.capture_delete_notice(word)
            first = verify_deleted(word)
            return evidence

        with self.step("steps/tinypy-after-delete"):
            evidence = timing_guards.retry_transient_notice(
                run_attempt,
                what="delete confirmation",
                max_attempts=timing_guards.MAX_SLOW_CALL_ATTEMPTS,
            )
        with self.step("steps/tinypy-space-after-delete"):
            self.tap(SPACE)
            typing.expect_commit(driver, first)
        assert evidence["observed"] == evidence["expected"] and float(
            evidence["post_tap_ms"]
        ) <= float(evidence["deadline_ms"]), (
            f"Delete confirmation did not appear within 1.2 s of the tap: {evidence}"
        )

    def legends(self, language: str, space: str) -> None:
        self.until(
            lambda driver: any(
                key.get_attribute("label") == language
                for key in typing.by_id(driver, LANG)
            ),
            f"{LANG} did not show label {language!r}",
        )
        self.until(
            lambda driver: any(
                f"{key.get_attribute('label')} {key.get_attribute('value')}" == space
                for key in typing.by_id(driver, SPACE)
            ),
            f"{SPACE} did not expose {space!r} as label and value",
        )

    def english_and_punctuation(self) -> None:
        driver = self.driver
        with self.step("tinypy-english"):
            self.open_tiny()
            if self.destination.name == "light":
                self.check_gloss_switch()
            self.legends(CHINESE_MODE, "空格 TinyPY 拼音")
            self.tap_language()
            self.legends(ENGLISH_MODE, "空格 TinyPY English")
            before = self.keyboard_process()
            self.open_tiny()
            after = self.keyboard_process()
            if after != before:
                # English mode lives in the keyboard process. When the editor was
                # reopened, iOS once showed its own keyboard first and TinyPY came back
                # as a new process, in Chinese (run 46996377928, smallest). That is a
                # fresh start, not a lost mode: record it and switch again. A crash
                # would show in crashes.json, which fails the job.
                retries.record_retry(
                    "keep English mode over a reopened editor",
                    1,
                    2,
                    "the keyboard process was replaced",
                    before=before,
                    after=after,
                )
                self.legends(CHINESE_MODE, "空格 TinyPY 拼音")
                self.tap_language()
            self.legends(ENGLISH_MODE, "空格 TinyPY English")
            self.type_pinyin("ping")
            typing.expect_commit(driver, "ping")
            assert not typing.candidates(driver), (
                "English mode still shows Chinese candidates"
            )
        with self.step("steps/tinypy-chinese-restored"):
            self.tap_language()
            self.legends(CHINESE_MODE, "空格 TinyPY 拼音")
            self.open_tiny()
            self.type_pinyin("nihao")
            self.until(
                lambda current: typing.candidate(current, "你好"),
                "Missing 你好 after restoring Chinese mode",
                seconds=60,
            )
        with self.step("steps/tinypy-123-composing"):
            self.tap(NUM)
            typing.element(driver, f"{KEY}，")
            self.until(
                # The number layer shows a back arrow where the letters layer has
                # the expand control, so only the candidate itself is checked.
                lambda current: typing.candidate(current, "你好"),
                "你好 / composing candidate bar disappeared on the 123 layer",
            )
        with self.step("steps/tinypy-punctuation-commit"):
            self.tap(f"{KEY}，")
            typing.expect_commit(driver, "你好，")

    def rotate(self, orientation: str) -> None:
        # Assigning to a missing property would only add an attribute to the driver.
        assert isinstance(getattr(type(self.driver), "orientation", None), property), (
            "This Appium client has no orientation property to rotate the simulator"
        )
        self.driver.orientation = orientation
        self.until(
            lambda _: screen_orientation(self.source()) == orientation,
            f"The host window did not turn {orientation.lower()}",
            seconds=30,
        )

    def landscape_problems(self) -> list[str]:
        source = self.source()
        size = screen_size(source)
        if size is None:
            return ["No full-screen host window in the page source"]
        width, height = size
        problems = [] if width > height else [f"Host window is {width}x{height}"]
        frames = tiny_key_frames(source)
        missing = [
            letter for letter in ascii_lowercase if f"{KEY}{letter}" not in frames
        ]
        if missing:
            problems.append(f"Missing TinyPY letter keys {''.join(missing)!r}")
        return problems + layout_problems(frames, width, height)

    def settle_landscape(self) -> None:
        typing.element(self.driver, f"{KEY}q")
        # The extension lays its keys out again after the turn; wait for a sound layout,
        # then fail only if a key is still off-screen, missing or on top of another.
        with suppress(TimeoutException):
            self.until(
                lambda _: not self.landscape_problems(),
                "TinyPY keys did not settle in landscape",
                seconds=15,
            )
        problems = self.landscape_problems()
        assert not problems, "TinyPY landscape layout: " + "; ".join(problems)
        typing.calibrate_keyboard(self.driver)

    def capture_landscape(self, *, apple: bool) -> None:
        portrait = self.destination
        self.destination = portrait.parent / LANDSCAPE
        try:
            if apple:
                # As in portrait, Apple's captures are evidence; their failures are kept
                # as *-failed images and do not fail the scenario.
                try:
                    self.capture_apple_landscape()
                except wda_recovery.WDASessionLostError:
                    raise
                except STEP_ERRORS as error:
                    if wda_recovery.is_wda_death_error(error):
                        raise
            self.capture_tiny_landscape()
        finally:
            self.destination = portrait

    def capture_apple_landscape(self) -> None:
        # Switch keyboards in portrait, where the globe is known to work, then turn.
        with self.step("apple-idle"):
            self.rotate("PORTRAIT")
            self.open_tiny()
            self.apple_letters()
            self.wait_apple_state("idle")
            self.rotate("LANDSCAPE")
            self.wait_apple_state("idle")
        with self.step("apple-composing"):
            for letter in PINYIN:
                self.tap_native(letter)
            self.wait_apple_state("composing")

    def capture_tiny_landscape(self) -> None:
        driver = self.driver
        with self.step("steps/tinypy-portrait-selected"):
            self.rotate("PORTRAIT")
            self.open_tiny()
        with self.step("tinypy-idle"):
            self.rotate("LANDSCAPE")
            self.settle_landscape()
            self.legends(CHINESE_MODE, "空格 TinyPY 拼音")
        with self.step("tinypy-composing"):
            # The first tap after the turn was lost once (the field held "ingguo", e2e
            # 46965059468). Whether the simulator or the keyboard dropped it is not known,
            # so the second try is recorded with what the field held.
            for attempt in (1, 2):
                self.type_pinyin(PINYIN, single=True)
                try:
                    self.until(
                        lambda _: self.gloss_visible(),
                        "Missing 苹果 with the apple gloss in the landscape candidate strip",
                        seconds=60,
                    )
                    break
                except TimeoutException as error:
                    if attempt == 2:
                        raise
                    retries.record_retry(
                        f"type {PINYIN} in landscape",
                        attempt,
                        2,
                        retries.describe(error),
                        field=typing.editor_value(driver),
                        composing=typing.is_composing(driver),
                    )
                    typing.retype_after_missed_hold(driver, "", lambda: None)
        with self.step("tinypy-expanded"):
            self.tap(typing.EXPAND)
            typing.element(driver, typing.NEXT_PAGE)
            typing.first_candidate(driver)

    def restore_portrait(self) -> None:
        with self.step("steps/portrait-restored"):
            self.rotate("PORTRAIT")


def test_screens(session: tuple[Simulator, typing.WebDriver], artifacts: Path) -> None:
    simulator, driver = session
    run = ScreenRun(simulator, driver, artifacts)
    expected_pixels = (
        DUO_DISPLAYS["inner" if SCREEN_ROLE == "duo-inner" else "cover"][1]
        if simulator.display_id is not None
        else None
    )
    set_appearance(simulator.udid, "light")
    run.destination = artifacts / SCREEN_NAME / "light"
    if SCREEN_ROLE == "duo-inner":
        run.run_recovered(
            "duo-inner portrait",
            lambda: (
                typing.bring_to_front(run.driver, simulator.bundle_id),
                run.rotate("PORTRAIT"),
            ),
        )

    def _enable_keyboard_step() -> None:
        with run.step("steps/tinypy-enabled"):
            typing.enable_keyboard(run.driver)

    run.run_recovered("steps/tinypy-enabled", _enable_keyboard_step)
    failures = []

    def step_label(action) -> str:
        target = action.func if isinstance(action, partial) else action
        return getattr(target, "__name__", "screen step")

    def attempt(action) -> bool:
        try:
            run.run_recovered(step_label(action), action)
        except wda_recovery.WDASessionLostError:
            raise
        except STEP_ERRORS as error:
            failures.append("; ".join([str(error), *getattr(error, "__notes__", [])]))
            return False
        return True

    def capture_icon(name: str, capture: Callable[[], None]) -> None:
        try:
            run.run_recovered(f"icon {name}", capture)
        except wda_recovery.WDASessionLostError:
            raise
        except STEP_ERRORS as error:
            wda_dead = wda_recovery.is_wda_death_error(error)
            with suppress(*STEP_ERRORS):
                run.save(f"{name}-failed", skip_source=wda_dead)
            raise

    def voice_switch() -> None:
        with run.step("steps/tinypy-voice-switch"):
            run.voice_switch()

    def restore_voice() -> None:
        run.home()
        if (
            typing.element(run.driver, "TinyPYHome-VoiceToggle").get_attribute(
                "enabled"
            )
            == "true"
        ):
            run.set_switch("TinyPYHome-VoiceToggle", False)

    apple_enabled = False
    try:
        run.run_recovered("add apple keyboard", run.add_apple)
        apple_enabled = True
    except wda_recovery.WDASessionLostError:
        raise
    except STEP_ERRORS:
        pass

    run.destination = artifacts / SCREEN_NAME / "icon"
    icons = [
        ("home-screen-light", run.capture_home_icon),
        ("settings-light", run.capture_settings_icon),
    ]
    if typing.FRAME_VISIBILITY:
        # The Duo's SpringBoard and Settings search do not answer WebDriverAgent
        # reliably (e2e 48952001724); the icons are proven on the three iPhone sizes,
        # so here a miss is kept as evidence instead of failing the screen run.
        for name, capture in icons:
            try:
                capture_icon(name, capture)
            except wda_recovery.WDASessionLostError:
                raise
            except STEP_ERRORS as error:
                run.destination.mkdir(parents=True, exist_ok=True)
                (run.destination / f"{name}-skipped.txt").write_text(
                    f"{type(error).__name__}: {error}"[:2000] + "\n", encoding="utf-8"
                )
    else:
        for name, capture in icons:
            attempt(partial(capture_icon, name, capture))

    ready = False
    for appearance in ("light", "dark"):
        run.destination = artifacts / SCREEN_NAME / appearance

        def _tinypy_app(appearance: str = appearance) -> None:
            with run.step("tinypy-app"):
                set_appearance(simulator.udid, appearance)
                run.home()

        run.run_recovered(f"tinypy-app ({appearance})", _tinypy_app)
        if not ready:

            def _open_calibration_editor() -> None:
                with run.step("steps/typing-calibration-editor"):
                    run.open_tiny()

            run.run_recovered(
                "steps/typing-calibration-editor", _open_calibration_editor
            )
            ready = attempt(run.calibrate_typing)
        if apple_enabled:
            try:
                run.run_recovered(f"capture apple ({appearance})", run.capture_apple)
            except wda_recovery.WDASessionLostError:
                raise
            except STEP_ERRORS:
                pass
        attempt(partial(run.capture_tiny, delete=appearance == "dark"))
        for state in ("idle", "composing"):
            attempt(
                partial(
                    check_key_frames,
                    run.destination,
                    state,
                    frame_visibility=typing.FRAME_VISIBILITY,
                    expected_pixels=expected_pixels,
                )
            )
        if SCREEN_ROLE in ("smallest", "standard"):
            attempt(partial(check_grid_last_row, run.destination, run.first_overflow))
        attempt(run.english_and_punctuation)
        if appearance == "light":
            attempt(partial(run.capture_landscape, apple=apple_enabled))
            # Separate so the dark pass starts in portrait even after a landscape failure.
            attempt(run.restore_portrait)
        else:
            attempt(voice_switch)
            attempt(restore_voice)
    assert not failures, "Screen scenario failures:\n" + "\n".join(failures)
