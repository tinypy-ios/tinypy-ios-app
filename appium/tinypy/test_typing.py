import json
import os
import re
import signal
import subprocess
import time
from collections.abc import Callable, Generator
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4
from xml.etree import ElementTree

import pytest
from appium.options.ios import XCUITestOptions
from appium.webdriver.common.appiumby import AppiumBy
from appium.webdriver.webdriver import WebDriver
from selenium.common.exceptions import (
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.actions import interaction
from selenium.webdriver.common.actions.action_builder import ActionBuilder
from selenium.webdriver.common.actions.pointer_input import PointerInput
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support.ui import WebDriverWait

from appium import webdriver
from tinypy import (
    fast_typing,
    first_input,
    freeze_diagnostics,
    keyboard_preseed,
    retries,
    timing_guards,
    wda_recovery,
)
from tinypy.duo_screen import select_duo_display
from tinypy.latency import (
    LOG_PREDICATE,
    format_resets,
    format_summary,
    format_touches,
    parse_ndjson,
    summarize,
)
from tinypy.lifecycle_helpers import candidate_snapshot
from tinypy.ranking_record import RANKING_INPUTS, record_ranking
from tinypy.simulator import (
    DEVICE_NAME,
    Simulator,
    appium_server,
    boot_simulator,
    expect_one_process,
    expect_within_budget,
    mark_simctl_wedged,
    memory_sample,
    recover_simulator_device,
    simctl,
)

DELETE_WORD_ID = "TinyPYDeleteWord"
HOST_FIELD = "ClipboardEditText"
KEY_PREFIX = "TinyPYKey-"
BACKSPACE = f"{KEY_PREFIX}Backspace"
CANDIDATE_PREFIX = "TinyPYCandidate-"

# W10 simulator assertions:
# - TinyPYKey-Lang and TinyPYKey-Space show 英/EN after toggle; nihao commits literally.
# - In Chinese mode, type nihao and tap TinyPYKey-123; TinyPYCandidate-0 stays visible.
# - On that number layer, tap TinyPYKey-，; the host receives 你好，.
# - TinyPYKey-Pinyin returns to the letter keys without dropping active candidates.

EXPAND = "TinyPYExpandCandidates"
NEXT_PAGE = "TinyPYNextCandidates"
SETTINGS = "com.apple.Preferences"
NEXT_KEYBOARD = "Next keyboard"
TINY_GLOBE = "TinyPYNextKeyboard"
# Seconds the globe key is held to list the keyboards: first, second, third try.
GLOBE_HOLD_SECONDS = (1.2, 1.6, 2.0)
KEYBOARD_NAME = "TinyPY"
HOME_KEYBOARD_ENABLED_ID = "TinyPYHome-KeyboardEnabled"
HOME_KEYBOARD_STEP_ID = "TinyPYHome-KeyboardStep"
HOME_FULL_ACCESS_ID = "TinyPYHome-FullAccessStep"
HOME_CHECK_ACCESS_ID = "TinyPYHome-CheckFullAccess"
HOME_CANCEL_CHECK_ID = "TinyPYHome-CancelAccessCheck"
FULL_ACCESS_ON_TITLE = "\u5b8c\u5168\u8bbf\u95ee\u5df2\u5f00\u542f"
FULL_ACCESS_ON_VALUE = "\u5df2\u5b8c\u6210"
FULL_ACCESS_OFF_TITLE = "\u5b8c\u5168\u8bbf\u95ee\u672a\u5f00\u542f"
APPLE = "苹果"
APPLE_PINYIN = "pingguo"
HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
TYPING_FEATURE_EXPECTED = {
    "sheshipin": {"candidate": "奢侈品", "comment_contains": "奢侈(chǐ)品"},
    "hello": {"candidate": "hello", "comment_contains_han": True},
    "pingguo": {"candidate": APPLE, "comment_contains": "apple"},
}
WORKLOAD = ("nihao", "zhongguo", "shijian", "diannao", "wenti", "yanjiu", "fazhan")
# Ten words of 5 to 8 letters for the fast-typing measurement.
FAST_WORDS = (*WORKLOAD, APPLE_PINYIN, *WORKLOAD[:2])
MIN_HAN = 300
# How far back the keyboard trace is read. The typing scenario has taken 82 minutes on a
# slow runner; a 90-minute window began to cut off its first records.
LOG_WINDOW = "150m"
FOOTPRINT_BUDGET = 60 * 1024**2
RECOVERY_WINDOW_SEC = 8


def wait(driver: WebDriver, seconds: float = 15) -> WebDriverWait:
    return WebDriverWait(
        driver,
        seconds,
        poll_frequency=0.25,
        ignored_exceptions=(StaleElementReferenceException,),
    )


# On the iPhone Duo's cover screen WebDriverAgent's visibility query fails
# ("Fetching of XC_kAXXCAttributeIsVisible ... failed") and reports rows in plain view
# as hidden, so there an element counts as shown when its frame lies on the screen.
FRAME_VISIBILITY = os.environ.get("TINYPY_E2E_DEVICE", "").startswith("iPhone Duo")
DUO_COVER = FRAME_VISIBILITY and os.environ.get("TINYPY_E2E_SCREEN_ROLE") != "duo-inner"


def shown_by_frame(driver: WebDriver, item: WebElement) -> bool:
    rect = item.rect
    size = driver.get_window_size()
    return (
        rect["width"] > 0
        and rect["height"] > 0
        and rect["x"] >= 0
        and rect["y"] >= 0
        and rect["x"] + rect["width"] <= size["width"] + 1
        and rect["y"] + rect["height"] <= size["height"] + 1
    )


def click_frame(item: WebElement) -> None:
    # WebDriverAgent drops clicks on elements it believes hidden, so on the Duo
    # those are tapped at the centre of their frame instead.
    if item.is_displayed():
        WEBDRIVER_CLICK(item)
        return
    rect = item.rect
    item.parent.execute_script(
        "mobile: tap",
        {"x": rect["x"] + rect["width"] / 2, "y": rect["y"] + rect["height"] / 2},
    )


WEBDRIVER_CLICK = WebElement.click
if FRAME_VISIBILITY:
    WebElement.click = click_frame


def visible(driver: WebDriver, strategy: str, selector: str) -> list[WebElement]:
    return [
        item
        for item in driver.find_elements(strategy, selector)
        if item.is_displayed() or (FRAME_VISIBILITY and shown_by_frame(driver, item))
    ]


def by_id(driver: WebDriver, identifier: str) -> list[WebElement]:
    if identifier == NEXT_KEYBOARD:
        # On the iPhone Duo the system globe key is named "emoji" and only its
        # label reads "Next keyboard"; with TinyPY up there is no system globe
        # and TinyPY's own globe key (TinyPYNextKeyboard) is the one to use.
        globes = visible(
            driver,
            AppiumBy.IOS_PREDICATE,
            'type == "XCUIElementTypeButton" '
            f'AND (name == "{NEXT_KEYBOARD}" OR label == "{NEXT_KEYBOARD}" '
            f'OR name == "{TINY_GLOBE}")',
        )
        system = [item for item in globes if item.get_attribute("name") != TINY_GLOBE]
        return system or visible(driver, AppiumBy.ACCESSIBILITY_ID, TINY_GLOBE)
    return visible(driver, AppiumBy.ACCESSIBILITY_ID, identifier)


def reveal(driver: WebDriver, identifier: str) -> None:
    """On the Duo cover screen, scroll an element that is below the fold into view.

    Elsewhere XCUITest scrolls for us; on the 678 pt cover screen a row further down
    the app's home page (the voice switch) is off screen and not yet in the tree.
    """
    # Only the app's home page: SwiftUI leaves rows below the fold out of the
    # accessibility tree, and a drag elsewhere could land on the keyboard.
    if not FRAME_VISIBILITY or not identifier.startswith("TinyPYHome-"):
        return
    if by_id(driver, identifier):
        return
    screen = driver.get_window_size()
    # SwiftUI drops rows scrolled past either edge from the tree, so a missing row
    # may be above or below: scroll to the top first, then down the page.
    for start, end in [(0.35, 0.70)] * 4 + [(0.70, 0.35)] * 6:
        # Drag on the left quarter, where rows hold labels, not switches.
        driver.execute_script(
            "mobile: dragFromToForDuration",
            {
                "duration": 0.6,
                "fromX": screen["width"] / 4,
                "fromY": screen["height"] * start,
                "toX": screen["width"] / 4,
                "toY": screen["height"] * end,
            },
        )
        if by_id(driver, identifier):
            return


ACTIVE_SIMULATOR: list[Simulator] = []
_ELEMENT_FREEZE_CAPTURES = [0]
_MAX_ELEMENT_FREEZE_CAPTURES = 4


def _is_keyboard_accessibility_id(identifier: str) -> bool:
    return identifier.startswith("TinyPY") and not identifier.startswith(
        ("TinyPYHome-", "TinyPYUserGloss-")
    )


def run_step(
    driver: WebDriver,
    what: str,
    action: Callable[[], object],
    *,
    on_before_retry: Callable[[], None] | None = None,
):
    return wda_recovery.run_with_wda_recovery(
        driver, what, action, on_before_retry=on_before_retry
    )


def element(driver: WebDriver, identifier: str, seconds: float = 15) -> WebElement:
    with wda_recovery.suppress_non_wda(WebDriverException):
        reveal(driver, identifier)
    try:
        return wait(driver, seconds).until(
            lambda _: next(iter(by_id(driver, identifier)), False),
            message=f"Missing visible accessibility element {identifier!r}",
        )
    except TimeoutException as error:
        if (
            not wda_recovery.is_wda_death_error(error)
            and ACTIVE_SIMULATOR
            and _is_keyboard_accessibility_id(identifier)
            and _ELEMENT_FREEZE_CAPTURES[0] < _MAX_ELEMENT_FREEZE_CAPTURES
        ):
            _ELEMENT_FREEZE_CAPTURES[0] += 1
            folder = Path(os.environ.get("TINYPY_E2E_ARTIFACTS", "artifacts/tinypy"))
            freeze_diagnostics.capture_freeze_diagnostics(
                ACTIVE_SIMULATOR[0],
                folder,
                f"timeout-{_ELEMENT_FREEZE_CAPTURES[0]}-{identifier}",
                reason=f"TimeoutException waiting {seconds}s for {identifier!r}",
            )
        raise


def keyboard_setting(driver: WebDriver) -> WebElement:
    # In Add New Keyboard the third-party section is below about twenty suggested
    # languages, so the row has to be scrolled into view.
    predicate = (
        '(type == "XCUIElementTypeCell" OR type == "XCUIElementTypeStaticText") '
        f'AND label BEGINSWITH "{KEYBOARD_NAME}"'
    )
    if FRAME_VISIBILITY:
        # On the Duo cover screen a cell's text reports a frame relative to the
        # cell (TinyPY's label at y=82 while its cell was at y=1265), so only the
        # cell's own frame says where the row is.
        predicate = (
            f'type == "XCUIElementTypeCell" AND label BEGINSWITH "{KEYBOARD_NAME}"'
        )
    screen = driver.get_window_size()
    # On the Duo cover a swipe selected Chochenyo. Drag in the table's left
    # inset (table x=8, cells x=24), so a drag read as a tap selects nothing.
    drag_x = 16 if DUO_COVER else screen["width"] / 2
    for attempt in range(12):
        matches = visible(driver, AppiumBy.IOS_PREDICATE, predicate)
        if matches:
            return matches[0]
        if DUO_COVER or attempt % 2:
            # On the Duo's inner screen `mobile: swipe` left the sheet where it was
            # (e2e 48850148435); a drag scrolls it.
            driver.execute_script(
                "mobile: dragFromToForDuration",
                {
                    "duration": 0.5,
                    "fromX": drag_x,
                    "fromY": screen["height"] * 0.75,
                    "toX": drag_x,
                    "toY": screen["height"] * 0.30,
                },
            )
        else:
            driver.execute_script("mobile: swipe", {"direction": "up"})
    dump_step(driver, "missing-tinypy")
    pytest.fail("TinyPY is not listed in Settings > General > Keyboard > Keyboards")


def settings_row(driver: WebDriver, *labels: str) -> WebElement:
    for _ in range(6):
        for label in labels:
            matches = by_id(driver, label)
            if matches:
                return matches[0]
        driver.execute_script("mobile: swipe", {"direction": "up"})
    pytest.fail(f"Missing Settings row {labels!r}")


def dump_step(driver: WebDriver, name: str) -> None:
    folder = Path(os.environ.get("TINYPY_E2E_ARTIFACTS", "artifacts/tinypy"))
    with suppress(Exception):
        driver.get_screenshot_as_file(str(folder / f"step-{name}.png"))
    with suppress(Exception):
        (folder / f"settings-{name}.xml").write_text(
            driver.page_source, encoding="utf-8"
        )


def settings_cell(driver: WebDriver, *names: str, swipes: int = 6) -> WebElement:
    # Rows are matched as cells: on iOS 27 the Keyboard page is itself titled
    # "Keyboards", so a bare accessibility id finds the title, not the row.
    match = " OR ".join(
        f'name ==[c] "{name}" OR label ==[c] "{name}" OR label BEGINSWITH[c] "{name}"'
        for name in names
    )
    predicate = f'type == "XCUIElementTypeCell" AND ({match})'
    for _ in range(swipes):
        matches = visible(driver, AppiumBy.IOS_PREDICATE, predicate)
        if matches:
            return matches[0]
        driver.execute_script("mobile: swipe", {"direction": "up"})
    dump_step(driver, "missing-cell")
    pytest.fail(f"Missing Settings cell {names!r}")


def add_tinypy(driver: WebDriver) -> None:
    # The row can come to rest under the floating search bar at the bottom of the
    # sheet, where a tap does nothing. Bring it to mid-screen, tap, and confirm
    # that the sheet closed.
    screen = driver.get_window_size()
    # Preferred route: the sheet has a search field, which avoids scrolling a long
    # list (on a large phone a swipe once landed as a tap and added another language).
    fields = visible(
        driver, AppiumBy.IOS_PREDICATE, 'type == "XCUIElementTypeSearchField"'
    )
    if DUO_COVER:
        # The Duo cover screen's search (behind a Search button) finds languages
        # only, not third-party keyboards, so the list is scrolled instead.
        fields = []
    if fields:
        with wda_recovery.suppress_non_wda(Exception):
            fields[0].click()
            fields[0].send_keys(KEYBOARD_NAME)
            dump_step(driver, "3-add-searched")
            rows = wait(driver, 15).until(
                lambda _: visible(
                    driver,
                    AppiumBy.IOS_PREDICATE,
                    'type == "XCUIElementTypeCell" '
                    f'AND label BEGINSWITH "{KEYBOARD_NAME}"',
                )
            )
            rows[0].click()
            wait(driver, 10).until(lambda _: not by_id(driver, "Add New Keyboard"))
            return
        dump_step(driver, "3-add-search-failed")
        if not by_id(driver, "Add New Keyboard"):
            pytest.fail("The Add New Keyboard sheet closed without adding TinyPY")
    for attempt in range(5):
        row = keyboard_setting(driver)
        rect = row.rect
        middle = rect["y"] + rect["height"] / 2
        if middle > screen["height"] - 220:
            drag_x = 16 if DUO_COVER else screen["width"] / 2
            driver.execute_script(
                "mobile: dragFromToForDuration",
                {
                    "duration": 0.6,
                    "fromX": drag_x,
                    "fromY": screen["height"] * 0.60,
                    "toX": drag_x,
                    "toY": screen["height"] * 0.35,
                },
            )
            dump_step(driver, f"3-add-scrolled-{attempt}")
            continue
        row.click()
        with wda_recovery.suppress_non_wda(TimeoutException):
            wait(driver, 10).until(lambda _: not by_id(driver, "Add New Keyboard"))
            return
        dump_step(driver, f"3-add-still-open-{attempt}")
    pytest.fail("Tapping TinyPY in Add New Keyboard did not add the keyboard")


def press(find) -> None:
    # Settings redraws its lists while they load; an element found a moment ago can
    # be gone by the time it is tapped. Find it again and retry.
    for attempt in range(4):
        try:
            find().click()
            return
        except StaleElementReferenceException:
            if attempt == 3:
                raise
            time.sleep(1)


def bring_to_front(driver: WebDriver, bundle_id: str) -> None:
    """Activate an app, confirm it is in the foreground, and point XCUITest at it.

    iOS ends TinyPY when Full Access changes in Settings. The next activation once
    stalled for a minute and left the springboard in front, so the state is checked;
    an app that is not in the foreground is terminated and launched, three tries in
    all, each retry recorded.
    """
    query = {"bundleId": bundle_id}

    def state() -> object:
        seen: list[object] = []

        def foreground(_) -> bool:
            seen.append(driver.execute_script("mobile: queryAppState", query))
            return seen[-1] == retries.RUNNING_FOREGROUND

        with wda_recovery.suppress_non_wda(TimeoutException):
            wait(driver, 5).until(foreground)
        return seen[-1]

    def relaunch() -> None:
        with wda_recovery.suppress_non_wda(WebDriverException):
            driver.execute_script("mobile: terminateApp", query)
        time.sleep(2)
        driver.execute_script("mobile: launchApp", query)

    def _activate() -> None:
        retries.bring_to_front(
            lambda: driver.activate_app(bundle_id),
            relaunch,
            state,
            f"activate {bundle_id}",
            errors=(WebDriverException,),
            fatal=wda_recovery.is_wda_death_error,
            max_seconds=wda_recovery.SETTINGS_RECOVERY_BUDGET_SECONDS,
        )
        driver.update_settings({"defaultActiveApplication": bundle_id})

    wda_recovery.run_with_wda_recovery(driver, f"activate {bundle_id}", _activate)


def long_press(
    driver: WebDriver,
    locate: Callable[[], tuple[int, int]],
    appeared: Callable[[], object],
    restore: Callable[[], object],
    what: str,
    *,
    message: str,
    holds: tuple[float, ...] = retries.HOLD_SECONDS,
):
    """Hold the screen point `locate()` returns until `appeared()` is true.

    The simulator sometimes reads a long-press as a tap. Then `restore()` undoes what
    the tap did, the point is located again (it may have moved) and the press is
    repeated with a longer hold: three presses in all, each retry recorded. The last
    one raises the TimeoutException a single press used to raise.
    """

    def hold(duration: float) -> None:
        horizontal, vertical = locate()
        driver.execute_script(
            "mobile: touchAndHold",
            {"x": horizontal, "y": vertical, "duration": duration},
        )

    def shown(seconds: float):
        return wait(driver, seconds).until(lambda _: appeared(), message=message)

    return retries.hold_until(
        hold, shown, restore, what, errors=(TimeoutException,), holds=holds
    )


def enable_keyboard(driver: WebDriver) -> None:
    open_general_settings(driver)
    enable_keyboard_from_general(driver)


def open_general_settings(driver: WebDriver) -> None:
    bring_to_front(driver, SETTINGS)
    press(lambda: settings_row(driver, "General"))


def enable_keyboard_from_general(driver: WebDriver) -> None:
    press(lambda: settings_row(driver, "Keyboard"))
    dump_step(driver, "1-keyboard")
    press(lambda: settings_cell(driver, "KEYBOARDS", "Keyboards"))
    dump_step(driver, "2-keyboards")
    press(lambda: settings_cell(driver, "Add New Keyboard", "AddNewKeyboard"))
    dump_step(driver, "3-add")
    add_tinypy(driver)
    dump_step(driver, "4-added")
    press(lambda: keyboard_setting(driver))
    dump_step(driver, "5-tinypy")
    switch = wait(driver).until(
        lambda _: next(
            iter(
                visible(
                    driver,
                    AppiumBy.IOS_PREDICATE,
                    'type == "XCUIElementTypeSwitch" AND label == "Allow Full Access"',
                )
            ),
            False,
        ),
        message="Missing Allow Full Access switch for TinyPY",
    )

    def full_access_switch(on: bool = False):
        predicate = 'type == "XCUIElementTypeSwitch" AND label == "Allow Full Access"'
        if on:
            predicate += ' AND value == "1"'
        return next(iter(visible(driver, AppiumBy.IOS_PREDICATE, predicate)), False)

    def accept_confirmation() -> bool:
        try:
            element(driver, "Allow", seconds=8).click()
            return True
        except (TimeoutException, StaleElementReferenceException):
            pass
        try:
            # The confirmation may belong to another process than Settings.
            driver.execute_script(
                "mobile: alert", {"action": "accept", "buttonLabel": "Allow"}
            )
            return True
        except WebDriverException:
            return False

    if switch.get_attribute("value") != "1":
        # The row is SwiftUI: a tap in the middle of the element does not flip the
        # toggle, so tap the knob at its right edge. The tap is sometimes lost while
        # the page is still settling, so repeat it until the confirmation appears
        # or the switch reads on.
        for attempt in range(4):
            current = full_access_switch() or switch
            rect = current.rect
            tap_points(
                driver,
                [
                    (
                        round(rect["x"] + rect["width"] - 30),
                        round(rect["y"] + rect["height"] / 2),
                    )
                ],
            )
            dump_step(driver, f"6-switch-tapped-{attempt + 1}")
            accepted = accept_confirmation()
            dump_step(driver, f"7-allowed-{attempt + 1}")
            try:
                wait(driver, 30 if accepted else 5).until(
                    lambda _: full_access_switch(on=True),
                    message="Allow Full Access did not turn on",
                )
                break
            except TimeoutException:
                if attempt == 3:
                    raise
                time.sleep(2)


def select_tinypy(driver: WebDriver, done=lambda: False) -> bool:
    """Make TinyPY the active keyboard for the focused field.

    Returns True once TinyPY's keys are visible or `done()` reports that the
    keyboard already acted (the Full Access check sheet closes itself).
    """
    for attempt in range(4):
        if done():
            return True
        try:
            match = wait(driver, 15).until(
                lambda _: (
                    done()
                    or by_id(driver, f"{KEY_PREFIX}p")
                    or by_id(driver, NEXT_KEYBOARD)
                ),
            )
        except TimeoutException as error:
            if wda_recovery.is_wda_death_error(error):
                raise
            return False
        if match is True:
            return True
        match = match[0]
        if match.get_attribute("name") == f"{KEY_PREFIX}p":
            return True
        if attempt >= 2:
            if pick_tinypy_from_globe_menu(driver, match) or done():
                return True
            continue
        match.click()
        dump_step(driver, "10-switched")
        if done() or by_id(driver, f"{KEY_PREFIX}p"):
            return True
    return False


def enable_full_access_for_registered_keyboard(driver: WebDriver) -> None:
    """Turn on Allow Full Access when TinyPY is already listed in Keyboards."""
    open_general_settings(driver)
    press(lambda: settings_row(driver, "Keyboard"))
    dump_step(driver, "1-keyboard")
    press(lambda: settings_cell(driver, "KEYBOARDS", "Keyboards"))
    dump_step(driver, "2-keyboards")
    existing = visible(
        driver,
        AppiumBy.IOS_PREDICATE,
        f'type == "XCUIElementTypeCell" AND label BEGINSWITH "{KEYBOARD_NAME}"',
    )
    if not existing:
        press(lambda: settings_cell(driver, "Add New Keyboard", "AddNewKeyboard"))
        dump_step(driver, "3-add")
        add_tinypy(driver)
        dump_step(driver, "4-added")
    press(lambda: keyboard_setting(driver))
    dump_step(driver, "5-tinypy")
    switch = wait(driver).until(
        lambda _: next(
            iter(
                visible(
                    driver,
                    AppiumBy.IOS_PREDICATE,
                    'type == "XCUIElementTypeSwitch" AND label == "Allow Full Access"',
                )
            ),
            False,
        ),
        message="Missing Allow Full Access switch for TinyPY",
    )

    def full_access_switch(on: bool = False):
        predicate = 'type == "XCUIElementTypeSwitch" AND label == "Allow Full Access"'
        if on:
            predicate += ' AND value == "1"'
        return next(iter(visible(driver, AppiumBy.IOS_PREDICATE, predicate)), False)

    def accept_confirmation() -> bool:
        try:
            element(driver, "Allow", seconds=8).click()
            return True
        except (TimeoutException, StaleElementReferenceException):
            pass
        try:
            driver.execute_script(
                "mobile: alert", {"action": "accept", "buttonLabel": "Allow"}
            )
            return True
        except WebDriverException:
            return False

    if switch.get_attribute("value") != "1":
        for attempt in range(4):
            current = full_access_switch() or switch
            rect = current.rect
            tap_points(
                driver,
                [
                    (
                        round(rect["x"] + rect["width"] - 30),
                        round(rect["y"] + rect["height"] / 2),
                    )
                ],
            )
            dump_step(driver, f"6-switch-tapped-{attempt + 1}")
            accepted = accept_confirmation()
            dump_step(driver, f"7-allowed-{attempt + 1}")
            try:
                wait(driver, 30 if accepted else 5).until(
                    lambda _: full_access_switch(on=True),
                    message="Allow Full Access did not turn on",
                )
                break
            except TimeoutException:
                if attempt == 3:
                    raise
                time.sleep(2)


def verify_preseeded_keyboard(
    driver: WebDriver, simulator: Simulator
) -> tuple[bool, str]:
    """Confirm cheaply on TinyPY's home screen that the keyboard is active with Full Access."""
    bring_to_front(driver, simulator.bundle_id)
    try:
        wait(driver, 15).until(
            lambda _: (
                by_id(driver, HOME_KEYBOARD_ENABLED_ID)
                or by_id(driver, HOME_KEYBOARD_STEP_ID)
            )
        )
    except TimeoutException as error:
        if wda_recovery.is_wda_death_error(
            error
        ) or wda_recovery.is_coresimulator_wedge_error(error):
            raise
        return False, "TinyPY home screen keyboard status did not appear"
    if not by_id(driver, HOME_KEYBOARD_ENABLED_ID):
        return False, "TinyPY home screen reports keyboard is not enabled"

    def read_full_access() -> bool | None:
        matches = by_id(driver, HOME_FULL_ACCESS_ID)
        if not matches:
            return None
        item = matches[0]
        label = item.get_attribute("label") or ""
        value = item.get_attribute("value") or ""
        if FULL_ACCESS_ON_TITLE in label and value == FULL_ACCESS_ON_VALUE:
            return True
        if FULL_ACCESS_OFF_TITLE in label:
            return False
        return None

    initial = read_full_access()
    if initial is True:
        return True, "keyboard active and Full Access already confirmed"
    if initial is False:
        return False, "TinyPY home screen reports Full Access off"

    element(driver, HOME_CHECK_ACCESS_ID, seconds=15).click()
    try:
        opened = wait(driver, 15).until(
            lambda _: (
                "sheet"
                if by_id(driver, HOME_CANCEL_CHECK_ID)
                else ("answered" if read_full_access() is not None else False)
            )
        )
    except TimeoutException as error:
        if wda_recovery.is_wda_death_error(
            error
        ) or wda_recovery.is_coresimulator_wedge_error(error):
            raise
        return False, "Full Access check sheet did not open and state stayed unknown"

    if opened == "sheet":
        sheet_closed = lambda: not by_id(driver, HOME_CANCEL_CHECK_ID)
        select_tinypy(driver, done=sheet_closed)
        try:
            wait(driver, 20).until(lambda _: sheet_closed())
        except TimeoutException as error:
            if wda_recovery.is_wda_death_error(
                error
            ) or wda_recovery.is_coresimulator_wedge_error(error):
                raise
            with wda_recovery.suppress_non_wda(Exception):
                element(driver, HOME_CANCEL_CHECK_ID, seconds=5).click()
            return False, "Full Access check sheet did not close"

    try:
        state = wait(driver, 15).until(lambda _: read_full_access() is not None)
    except TimeoutException as error:
        if wda_recovery.is_wda_death_error(
            error
        ) or wda_recovery.is_coresimulator_wedge_error(error):
            raise
        return False, "Full Access state stayed unknown after check sheet"

    if state and read_full_access() is True:
        return True, "keyboard active and Full Access confirmed via check sheet"
    return False, "keyboard active but Full Access reported off"


def ensure_keyboard_enabled(
    driver: WebDriver, simulator: Simulator, artifacts: Path
) -> dict[str, object]:
    """Use verified preseeded keyboard when opted in, else fall back to Settings UI."""
    keyboard_registered = [False]

    def _verify() -> tuple[bool, str]:
        ok, detail = verify_preseeded_keyboard(driver, simulator)
        if not ok and ("keyboard active" in detail or "Full Access off" in detail):
            keyboard_registered[0] = True
        return ok, detail

    def _fallback() -> None:
        if keyboard_registered[0]:
            enable_full_access_for_registered_keyboard(driver)
        else:
            enable_keyboard(driver)

    return keyboard_preseed.ensure_keyboard_with_fallback(
        preseed_enabled=simulator.preseed_keyboard,
        verify_preseed=_verify,
        fallback_enable=_fallback,
        artifacts=artifacts,
    )


def open_editor(driver: WebDriver, simulator: Simulator) -> None:
    # On iOS 27 simulators the keyboard extension sometimes draws its keys while
    # XCUITest's accessibility snapshot still lacks them (TinyPY is checked in the
    # globe menu, yet no TinyPY key is listed). A fresh editor makes iOS load a new
    # keyboard view, so the scenario reopens it before giving up.
    def _open() -> None:
        for opening in range(3):
            bring_to_front(driver, simulator.bundle_id)
            query = urlencode({"id": str(uuid4()), "text": ""})
            driver.execute_script(
                "mobile: deepLink",
                {
                    "url": f"fcitx://clipboard/edit?{query}",
                    "bundleId": simulator.bundle_id,
                },
            )
            dump_step(
                driver, "8-editor" if opening == 0 else f"8-editor-reopen-{opening}"
            )
            element(driver, HOST_FIELD, seconds=60).click()
            dump_step(driver, "9-field-tapped")
            if select_tinypy(driver):
                return
            folder = Path(os.environ.get("TINYPY_E2E_ARTIFACTS", "artifacts/tinypy"))
            freeze_diagnostics.capture_freeze_diagnostics(
                simulator,
                folder,
                f"open-editor-no-tinypy-{opening + 1}",
                reason="select_tinypy returned False before Cancel recovery",
            )
            with wda_recovery.suppress_non_wda(WebDriverException):
                element(driver, "Cancel", seconds=5).click()
        pytest.fail("The system keyboard switcher never selected the TinyPY keyboard")

    wda_recovery.run_with_wda_recovery(driver, "open editor", _open)


def pick_tinypy_from_globe_menu(driver: WebDriver, globe: WebElement) -> bool:
    # A tap on the globe only toggles between the two most recent keyboards, so
    # once the screen test has used Apple's Pinyin, taps alternate between Apple's
    # keyboards and never reach TinyPY. Holding the globe lists every keyboard.
    globes = [globe]

    def locate() -> tuple[int, int]:
        return globe_center(globes[0])

    def tinypy_rows() -> list[WebElement]:
        return visible(
            driver,
            AppiumBy.IOS_PREDICATE,
            'type == "XCUIElementTypeCell" AND label CONTAINS "TinyPY"',
        )

    def find_globe_again() -> None:
        # A hold read as a tap moved on to the next keyboard, whose globe may sit
        # elsewhere. Nothing else changed, so there is nothing to undo.
        globes[:] = by_id(driver, NEXT_KEYBOARD)[:1] or globes

    with suppress(TimeoutException):
        long_press(
            driver,
            locate,
            lambda: tinypy_rows() or by_id(driver, f"{KEY_PREFIX}p"),
            find_globe_again,
            "keyboard list from the globe key",
            message="Holding the globe key did not list TinyPY",
            holds=GLOBE_HOLD_SECONDS,
        )
    time.sleep(1)
    dump_step(driver, "10-globe-menu")
    rows = tinypy_rows()
    if not rows:
        # Without the list, TinyPY is in front only if a tap toggled back to it.
        return bool(by_id(driver, f"{KEY_PREFIX}p"))
    box = rows[0].rect
    point = (round(box["x"] + box["width"] / 2), round(box["y"] + box["height"] / 2))
    tap_points(driver, [point], hold=0.09, gap=0.2, single=True)
    with suppress(TimeoutException):
        wait(driver, 8).until(lambda _: by_id(driver, f"{KEY_PREFIX}p"))
    dump_step(driver, "10-switched-menu")
    return bool(by_id(driver, f"{KEY_PREFIX}p"))


def kill_keyboard(simulator: Simulator) -> int:
    pid = simulator.keyboard_pid()
    os.kill(pid, signal.SIGKILL)
    time.sleep(0.5)
    return pid


def wait_for_keyboard_pid(
    driver: WebDriver, simulator: Simulator, *, previous: int | None = None
) -> int:
    def find(_) -> int | bool:
        with suppress(AssertionError):
            pid = simulator.keyboard_pid()
            if pid != previous:
                return pid
        return False

    return wait(driver, 30).until(
        find,
        message=f"TinyPY keyboard process did not appear (previous PID {previous})",
    )


def save_trace_if_missing(simulator: Simulator, artifacts: Path) -> None:
    """Save the keyboard's trace at the end of a session that has not saved one.

    A failed job used to leave no trace, so a lost letter could not be followed into the
    keyboard; the jobs that never call collect_latency left none either. Nothing here may
    fail: the test's own error must stay the one reported.
    """
    if (artifacts / "latency.ndjson").exists():
        return
    try:
        ndjson = simctl(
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
            LOG_WINDOW,
            timeout=120,
        )
        (artifacts / "latency.ndjson").write_text(ndjson + "\n", encoding="utf-8")
        summary = summarize(parse_ndjson(ndjson))
        (artifacts / "latency.json").write_text(
            json.dumps(
                {
                    "predicate": LOG_PREDICATE,
                    "window": LOG_WINDOW,
                    "saved": "at the end of the session; record counts are not checked",
                    **summary,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(format_touches(summary))
        print(format_resets(summary))
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        (artifacts / "latency-error.txt").write_text(
            f"{type(error).__name__}: {error}"[:2000], encoding="utf-8"
        )


def collect_latency(
    simulator: Simulator, artifacts: Path, profile: str = "single-80-200"
) -> None:
    try:
        ndjson = simctl(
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
            LOG_WINDOW,
            timeout=120,
        )
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        pytest.fail(f"Latency log collection failed: {error}")
    (artifacts / "latency.ndjson").write_text(ndjson + "\n", encoding="utf-8")
    summary = summarize(parse_ndjson(ndjson))
    (artifacts / "latency.json").write_text(
        json.dumps(
            {
                "predicate": LOG_PREDICATE,
                "window": LOG_WINDOW,
                "typing_profile": profile,
                **summary,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    if summary["key_to_candidates_ms"]["count"] < 60:
        pytest.fail("Latency logs missing key-to-candidates records")
    if summary["cold_presentation_ms"]["count"] < 5:
        pytest.fail("Latency logs missing cold-presentation records")
    print(f"{format_summary(summary)} profile={profile}")
    print(format_touches(summary))
    print(format_resets(summary))


def cold_presentation_samples(
    driver: WebDriver, simulator: Simulator, samples: int = 5
) -> None:
    for sample in range(1, samples + 1):

        def _sample() -> None:
            kill_keyboard(simulator)
            open_editor(driver, simulator)
            wait(driver, 30).until(
                lambda _: by_id(driver, f"{KEY_PREFIX}p"),
                message="TinyPY keyboard did not relaunch after process kill",
            )

        wda_recovery.run_with_wda_recovery(
            driver, f"cold presentation sample {sample}/{samples}", _sample
        )


def open_text_host(driver: WebDriver, name: str, bundle_id: str) -> WebElement:
    bring_to_front(driver, bundle_id)
    if name == "Messages":
        with suppress(Exception):
            driver.execute_script(
                "mobile: deepLink", {"url": "sms:", "bundleId": bundle_id}
            )
    for label in (
        "Compose",
        "New Message",
        "New Note",
        "Create",
        "New",
    ):
        with suppress(Exception):
            button = next(iter(by_id(driver, label)), None)
            if button:
                button.click()
                break
    # Messages' To: field only offers the system keyboard; type in the body field.
    predicate = (
        'name == "messageBodyField"'
        if name == "Messages"
        else '(type == "XCUIElementTypeTextView" OR '
        'type == "XCUIElementTypeTextField") AND name != "To:"'
    )
    field = wait(driver, 15).until(
        lambda _: next(
            iter(visible(driver, AppiumBy.IOS_PREDICATE, predicate)),
            False,
        ),
        message=f"{name} has no visible text field",
    )
    field.click()
    # 30 s was not enough once on a free runner right after the cold-start samples: the
    # final screenshot showed TinyPY in Messages (run 46996377928, typing 1).
    wait(driver, 75).until(
        lambda _: by_id(driver, f"{KEY_PREFIX}p"),
        message=f"TinyPY did not come up in {name}",
    )
    return field


def ordinary_text_host(driver: WebDriver) -> tuple[str, WebElement, str]:
    def _select() -> tuple[str, WebElement, str]:
        attempts = []
        for name, bundle_id in (
            ("Messages", "com.apple.MobileSMS"),
            ("Notes", "com.apple.mobilenotes"),
        ):
            # A stock app that fails to open usually opens once it has been ended, so
            # each host gets a second try from a fresh process before the next one.
            for opening in (1, 2):
                try:
                    field = open_text_host(driver, name, bundle_id)
                except (AssertionError, TimeoutError, WebDriverException) as error:
                    if isinstance(
                        error, wda_recovery.WDASessionLostError
                    ) or wda_recovery.is_wda_death_error(error):
                        raise
                    attempts.append(f"{name}: {type(error).__name__}: {error}")
                    if opening == 1:
                        retries.record_retry(
                            f"open {name} as the text host",
                            1,
                            2,
                            retries.describe(error),
                        )
                        with wda_recovery.suppress_non_wda(WebDriverException):
                            driver.execute_script(
                                "mobile: terminateApp", {"bundleId": bundle_id}
                            )
                        time.sleep(5)
                    continue
                reason = (
                    "Messages exposed a text view."
                    if not attempts
                    else f"{name} exposed a text view after failed attempts: "
                    + " | ".join(attempts)
                )
                return name, field, reason
        raise AssertionError("No ordinary stock text host: " + " | ".join(attempts))

    return wda_recovery.run_with_wda_recovery(
        driver, "open ordinary text host", _select
    )


# (name, seconds held, seconds between taps, one request per tap)
TAP_PROFILES = (
    # One request per word is far quicker than one per tap (a request costs 2 to 5 s
    # on the CI runner), so chained timings are tried first. At 60/90 ms the
    # synthesised taps typed some letters twice.
    ("chained-60-90", 0.06, 0.09, False),
    ("chained-120-300", 0.12, 0.30, False),
    ("chained-200-500", 0.20, 0.50, False),
    ("single-80-200", 0.08, 0.20, True),
)


def tap_points(
    driver: WebDriver,
    points: list[tuple[int, int]],
    hold: float = 0.06,
    gap: float = 0.09,
    single: bool = False,
) -> None:
    def builder() -> ActionBuilder:
        return ActionBuilder(
            driver,
            mouse=PointerInput(interaction.POINTER_TOUCH, "touch"),
            duration=0,
        )

    actions = builder()
    for horizontal, vertical in points:
        actions.pointer_action.move_to_location(horizontal, vertical)
        actions.pointer_action.pointer_down()
        actions.pointer_action.pause(hold)
        actions.pointer_action.release()
        if single:
            actions.perform()
            time.sleep(gap)
            actions = builder()
        else:
            actions.pointer_action.pause(gap)
    if not single:
        actions.perform()


# Several taps in one request that each arrive as one touch: fast_typing.tap_points_fingers
# gives every tap a touch source of its own. The chained profiles above put all taps on
# one source, and WebDriverAgent then sends the keyboard two touches per tap.
tap_points_fingers = fast_typing.tap_points_fingers


def measure_fast_typing(
    driver: WebDriver,
    simulator: Simulator,
    artifacts: Path,
    key_centers: dict[str, tuple[int, int]],
) -> None:
    """Record in fast-typing.json how TinyPY composes words typed at fast-typing speeds.

    A record, not a check: fast_typing.measure catches every error and stops after about
    four minutes. It types in a new, empty editor, where a backspace too many deletes
    nothing, and leaves that editor empty.
    """
    fast_typing.measure(
        driver,
        artifacts,
        FAST_WORDS,
        key_centers,
        backspace=lambda: center(element(driver, BACKSPACE)),
        read=lambda: editor_value(driver),
        prepare=lambda: open_editor(driver, simulator),
        composing=lambda: is_composing(driver),
        keyboard_pid=simulator.keyboard_pid,
    )


# Screen position of the keyboard extension's view. The simulator reports every
# element inside the extension relative to that view (its root sits at 0,0), so a
# tap needs this added. Set by calibrate_keyboard once the keyboard is on screen.
KEYBOARD_ORIGIN = [0, 0]


def calibrate_keyboard(driver: WebDriver, *, save_origin: bool = True) -> None:
    def _calibrate() -> None:
        root = ElementTree.fromstring(driver.page_source.encode("utf-8"))
        parents = {child: parent for parent in root.iter() for child in parent}
        node = next(
            (item for item in root.iter() if item.get("name") == f"{KEY_PREFIX}q"),
            None,
        )
        assert node is not None, "TinyPY keyboard is not in the page source"
        relative_root = False
        node = parents.get(node)
        while node is not None and not node.tag.endswith("Window"):
            position = (int(node.get("x", "0")), int(node.get("y", "0")))
            if position == (0, 0):
                relative_root = True
            else:
                KEYBOARD_ORIGIN[:] = position if relative_root else (0, 0)
                break
            node = parents.get(node)
        if save_origin:
            folder = Path(os.environ.get("TINYPY_E2E_ARTIFACTS", "artifacts/tinypy"))
            with suppress(OSError):
                (folder / "keyboard-origin.txt").write_text(
                    f"{KEYBOARD_ORIGIN[0]},{KEYBOARD_ORIGIN[1]}\n", encoding="utf-8"
                )

    wda_recovery.run_with_wda_recovery(driver, "calibrate keyboard", _calibrate)


def center(item: WebElement) -> tuple[int, int]:
    rect = item.rect
    return (
        round(KEYBOARD_ORIGIN[0] + rect["x"] + rect["width"] / 2),
        round(KEYBOARD_ORIGIN[1] + rect["y"] + rect["height"] / 2),
    )


def globe_center(item: WebElement) -> tuple[int, int]:
    if item.get_attribute("name") == TINY_GLOBE:
        # The extension's AX subtree reports relative frames.
        calibrate_keyboard(item.parent, save_origin=False)
        return center(item)
    rect = item.rect
    return (
        round(rect["x"] + rect["width"] / 2),
        round(rect["y"] + rect["height"] / 2),
    )


def tap(item: WebElement) -> None:
    tap_points(item.parent, [center(item)])


def candidates(driver: WebDriver) -> list[WebElement]:
    return visible(
        driver, AppiumBy.IOS_PREDICATE, f'name BEGINSWITH "{CANDIDATE_PREFIX}"'
    )


def candidate(driver: WebDriver, text: str) -> WebElement | None:
    return next(
        (item for item in candidates(driver) if item.get_attribute("label") == text),
        None,
    )


def labelled_candidate(driver: WebDriver, text: str) -> WebElement | None:
    # One predicate query instead of one label read per candidate: reading every
    # label took about 7 s on CI, which alone overran the 8 s recovery window.
    found = visible(
        driver,
        AppiumBy.IOS_PREDICATE,
        f'name BEGINSWITH "{CANDIDATE_PREFIX}" AND label == "{text}"',
    )
    return found[0] if found else None


def first_candidate(driver: WebDriver) -> WebElement:
    def _find(_: object) -> WebElement | bool:
        if not is_composing(driver):
            return False
        items = by_id(driver, f"{CANDIDATE_PREFIX}0")
        return items[0] if items else False

    return wait(driver, 60).until(
        _find,
        message="Missing composing first candidate",
    )


def advance_candidate_page(driver: WebDriver) -> bool:
    next_page = element(driver, NEXT_PAGE)
    availability = next_page.get_attribute("value")
    if availability == "end":
        return False
    assert availability == "more", f"Unknown candidate page state: {availability!r}"
    previous = [item.get_attribute("label") for item in candidates(driver)]
    tap(next_page)
    # Reading the labels once can take 20 s on a slow runner, so 5 s allowed a single look.
    wait(driver, 30).until(
        lambda _: (
            [item.get_attribute("label") for item in candidates(driver)] != previous
        ),
        message="Candidate page did not change",
    )
    return True


def advance_candidate_page_timed(
    driver: WebDriver,
) -> tuple[bool, dict[str, int | float]]:
    """Advance one candidate page while separating WDA call time from keyboard wait time."""
    wd_calls_sec = 0.0
    product_wait_sec = 0.0
    negative_polls = 0

    next_page, next_stats = timing_guards.poll_with_timing(
        lambda: (items := by_id(driver, NEXT_PAGE)) and items[0] or None,
        timeout=15.0,
        interval=0.25,
        ignored_exceptions=(StaleElementReferenceException,),
    )
    negative_polls += int(next_stats["negative_polls"])
    product_wait_sec += float(next_stats["negative_wait_sec"])
    if next_page is None:
        pytest.fail(f"Missing visible accessibility element {NEXT_PAGE!r}")
    wd_calls_sec += float(next_stats["winning_poll_sec"])

    t0 = time.monotonic()
    availability = next_page.get_attribute("value")
    wd_calls_sec += time.monotonic() - t0
    if availability == "end":
        return False, {
            "wd_calls_sec": wd_calls_sec,
            "product_wait_sec": product_wait_sec,
            "negative_polls": negative_polls,
        }
    assert availability == "more", f"Unknown candidate page state: {availability!r}"

    t0 = time.monotonic()
    previous = [item.get_attribute("label") for item in candidates(driver)]
    tap(next_page)
    wd_calls_sec += time.monotonic() - t0

    changed, page_stats = timing_guards.poll_with_timing(
        lambda: (
            [item.get_attribute("label") for item in candidates(driver)] != previous
        ),
        timeout=30.0,
        interval=0.25,
        ignored_exceptions=(StaleElementReferenceException,),
    )
    negative_polls += int(page_stats["negative_polls"])
    product_wait_sec += float(page_stats["negative_wait_sec"])
    if not changed:
        pytest.fail("Candidate page did not change")
    wd_calls_sec += float(page_stats["winning_poll_sec"])
    return True, {
        "wd_calls_sec": wd_calls_sec,
        "product_wait_sec": product_wait_sec,
        "negative_polls": negative_polls,
    }


def pick_from_pages_timed(driver: WebDriver, text: str) -> dict[str, int | float]:
    """Pick `text` from candidate pages, counting candidate waits as product time."""
    try:
        return timing_guards.pick_from_pages_with_timing(
            wait_first_candidate=lambda: (
                is_composing(driver)
                and (items := by_id(driver, f"{CANDIDATE_PREFIX}0"))
                and items[0]
                or None
            ),
            find_candidate=lambda: candidate(driver, text),
            tap_element=tap,
            find_expand=lambda: (items := by_id(driver, EXPAND)) and items[0] or None,
            advance_page=lambda: advance_candidate_page_timed(driver),
            ignored_exceptions=(StaleElementReferenceException,),
        )
    except (TimeoutError, LookupError) as error:
        pytest.fail(f"Failed to pick {text!r}: {error}")


def read_apple_blacklist_hits(simulator: Simulator) -> int | None:
    """Read RIME's persisted recovery hit count for `苹果` from `deleted_phrases.tsv`."""
    try:
        path = simulator.app_group() / "data/rime/deleted_phrases.tsv"
        text = path.read_text(encoding="utf-8")
    except (OSError, KeyError):
        return None
    return timing_guards.blacklist_hits(text, APPLE_PINYIN, APPLE)


def reset_apple_recovery_counter(
    driver: WebDriver,
    simulator: Simulator,
    committed: str,
    type_word: Callable[[str, str], None],
) -> str:
    """Restore `苹果` to a fresh recovery counter (`hits == 0`) before retrying pair 1."""
    if read_apple_blacklist_hits(simulator) == 0:
        return committed
    # Attempt 1 may have already incremented RIME's recovery counter (hits == 1)
    # before WDA returned late. Recover and re-delete `苹果` so pair 1 retries
    # from a fresh hits == 0 counter and `expect_hidden_apple` remains valid.
    for _ in range(2):
        type_word(APPLE_PINYIN, committed)
        first_candidate(driver)
        if candidate(driver, APPLE) is not None:
            break
        clear_composition(driver, committed)
        with timing_guards.wait_for_idle_zero(driver):
            for pinyin, character in (("ping", "苹"), ("guo", "果")):
                type_word(pinyin, committed)
                pick_from_pages(driver, character)
                committed += character
        expect_commit(driver, committed)
    else:
        type_word(APPLE_PINYIN, committed)
        first_candidate(driver)
    reset_delete = open_delete_menu(
        driver,
        lambda: wait(driver).until(lambda _: candidate(driver, APPLE)),
        lambda: retype_after_missed_hold(
            driver,
            committed,
            lambda: type_word(APPLE_PINYIN, committed),
        ),
        APPLE,
    )
    tap(reset_delete)
    expect_hidden_apple(driver)
    clear_composition(driver, committed)
    return committed


def pick_from_pages(driver: WebDriver, text: str) -> None:
    first_candidate(driver)
    match = candidate(driver, text)
    if match is not None:
        tap(match)
        return
    tap(element(driver, EXPAND))
    for page_index in range(12):
        match = candidate(driver, text)
        if match is not None:
            tap(match)
            return
        if page_index == 11 or not advance_candidate_page(driver):
            break
    pytest.fail(f"Missing {text!r} in first 12 candidate pages")


def editor_value(driver: WebDriver) -> str:
    return element(driver, HOST_FIELD).get_attribute("value") or ""


def is_composing(driver: WebDriver) -> bool:
    return any(
        item.get_attribute("value") == "composing" for item in by_id(driver, EXPAND)
    )


def expect_commit(driver: WebDriver, expected: str) -> None:
    wait(driver).until(
        lambda _: editor_value(driver) == expected and not is_composing(driver),
        message=f"TinyPY did not finish committing the expected text ({len(expected)} characters)",
    )


def expect_hidden_apple(driver: WebDriver, *, all_pages: bool = False) -> None:
    first_candidate(driver)
    tap(element(driver, EXPAND))
    element(driver, NEXT_PAGE)
    wait(driver).until(
        lambda _: (
            is_composing(driver)
            and bool(by_id(driver, f"{CANDIDATE_PREFIX}0"))
            and candidate(driver, APPLE) is None
        ),
        message=f"{APPLE!r} is still on the visible candidate page, or no candidates remain",
    )
    if all_pages:
        for _ in range(60):
            if not advance_candidate_page(driver):
                break
            assert candidate(driver, APPLE) is None, (
                f"{APPLE!r} resurfaced on a later page"
            )
        else:
            pytest.fail(
                "Candidate scan exceeded 60 page advances without reaching the end"
            )
    tap(element(driver, EXPAND))
    element(driver, f"{KEY_PREFIX}p")


def clear_composition(
    driver: WebDriver, committed: str, pinyin: str = APPLE_PINYIN
) -> None:
    def state(_):
        # A missing Expand button alone doesn't prove the preedit is gone.
        if is_composing(driver):
            return "composing"
        return "clear" if editor_value(driver) == committed else None

    for _ in pinyin:
        # During ranking, WDA returned an empty AX snapshot while the keyboard
        # stalled for 111 s. Wait for a positive signal before sending any more
        # keys. The delete budget and final expect_commit check stay unchanged.
        if (
            wait(driver, 120).until(state, message="Cannot confirm preedit state")
            == "clear"
        ):
            break
        tap(element(driver, BACKSPACE))
    expect_commit(driver, committed)


def retype_after_missed_hold(
    driver: WebDriver, committed: str, retype: Callable[[], object]
) -> dict:
    """Undo a candidate long-press that opened no menu, then type the pinyin again.

    Read as a tap, the press committed the candidate after `committed`. Dropped
    altogether, it left the composition open. Both are deleted, so the field holds
    `committed` with nothing being composed, as it did before the caller typed;
    `retype()` then types the pinyin again. Returns what was found, for the record.
    """
    found = {"composing": is_composing(driver), "field": editor_value(driver)}
    for _ in range(30):
        if not is_composing(driver):
            break
        tap(element(driver, BACKSPACE))
    # One backspace per character, reading the field each time: a tap the simulator
    # doubles must not eat into `committed`.
    for _ in range(30):
        if len(editor_value(driver)) <= len(committed):
            break
        tap(element(driver, BACKSPACE))
    expect_commit(driver, committed)
    retype()
    return found


def type_checked(
    driver: WebDriver,
    pinyin: str,
    committed: str,
    type_pinyin: Callable[[str], object],
) -> None:
    """Type `pinyin` in TinyPY's editor and type it once more if letters went missing.

    The field holds `committed` before the call and shows the preedit after it, so a tap
    that typed nothing (or a digit that left the preedit as it was) shows within seconds:
    the field does not end with the typed letters. That is recorded as a retry, the
    composition is deleted, and so are up to 16 plain letters, apostrophes or spaces
    left after `committed` by taps that arrived while nothing was composing. The field
    must then hold exactly `committed` again, and the pinyin is typed a second time.
    Committed text is never deleted. Only for the editor host: Messages has no such field.
    """

    def shown_instead() -> str | None:
        # RIME separates syllables in the preedit with a space or an apostrophe.
        try:
            wait(driver, 5).until(
                lambda _: (
                    editor_value(driver)
                    .replace("'", "")
                    .replace(" ", "")
                    .endswith(pinyin)
                )
            )
        except TimeoutException:
            return editor_value(driver)
        return None

    type_pinyin(pinyin)
    shown = shown_instead()
    if shown is None:
        return
    retries.record_retry(f"type {pinyin}", 1, 2, reason=f"field shows {shown!r}")
    for _ in range(30):
        if not is_composing(driver):
            break
        tap(element(driver, BACKSPACE))
    # Letters that arrived while nothing was composing are plain text after `committed`
    # (`nihao` once lost its n and left `ihao` there). They are deleted one backspace per
    # character, reading the field each time; anything else after `committed`, or a field
    # that does not start with it, is left alone and fails below.
    for _ in range(20):
        value = editor_value(driver)
        stray = value[len(committed) :]
        if not (
            value.startswith(committed)
            and 0 < len(stray) <= 16
            and all(
                letter.isascii() and (letter.isalpha() or letter in "' ")
                for letter in stray
            )
        ):
            break
        tap(element(driver, BACKSPACE))
    try:
        expect_commit(driver, committed)
    except TimeoutException as error:
        raise AssertionError(
            f"type {pinyin}: after deleting the composition the field shows "
            f"{editor_value(driver)!r}, not the {committed!r} it held before typing"
        ) from error
    type_pinyin(pinyin)
    shown = shown_instead()
    assert shown is None, (
        f"type {pinyin}: typed twice and the field still shows {shown!r}"
    )


def open_delete_menu(
    driver: WebDriver,
    locate: Callable[[], WebElement],
    restore: Callable[[], object],
    word: str,
) -> WebElement:
    """Long-press the candidate `locate()` finds; return the visible 删词 button.

    `restore` is called when no menu opened and must leave the pinyin typed again,
    normally through `retype_after_missed_hold`.
    """
    return long_press(
        driver,
        lambda: center(locate()),
        lambda: next(iter(by_id(driver, DELETE_WORD_ID)), False),
        restore,
        f"delete menu for {word}",
        message=f"Missing visible accessibility element {DELETE_WORD_ID!r}",
    )


# The WebDriver of the running session, for screenshots. `simctl io screenshot`
# hung for a minute on the CI runner once, which also let the session expire.
ACTIVE_DRIVER: list[WebDriver] = []


def screenshot(simulator: Simulator, artifacts: Path, name: str) -> None:
    target = artifacts / f"{name}.png"
    if ACTIVE_DRIVER and not getattr(ACTIVE_DRIVER[0], "wda_dead", False):
        with suppress(Exception):
            if ACTIVE_DRIVER[0].get_screenshot_as_file(str(target)):
                return
    try:
        simulator.capture_display(target)
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        (artifacts / f"{name}.missing.txt").write_text(f"{error}\n", encoding="utf-8")


@pytest.fixture
def artifacts() -> Path:
    folder = Path(os.environ.get("TINYPY_E2E_ARTIFACTS", "artifacts/tinypy")).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def uncaptured(config: pytest.Config) -> Callable[[str], None]:
    """A print that reaches the CI log even while pytest captures the test's output."""
    capture = config.pluginmanager.getplugin("capturemanager")

    def emit(line: str) -> None:
        # pytest -v has already written the test's name without ending its line, so
        # an empty line goes first and `RETRY` starts a line of its own.
        if capture is None:
            retries.say(f"\n{line}")
            return
        with capture.global_and_fixture_disabled():
            retries.say(f"\n{line}")

    return emit


@pytest.fixture
def session(
    artifacts: Path, request: pytest.FixtureRequest
) -> Generator[tuple[Simulator, WebDriver], None, None]:
    app = os.environ.get("TINYPY_SIMULATOR_APP")
    if not app:
        pytest.skip("TINYPY_SIMULATOR_APP is not set")
    retries.start(artifacts, uncaptured(request.config))
    with (
        boot_simulator(Path(app).resolve(), artifacts) as simulator,
        appium_server(artifacts) as server,
    ):
        options = XCUITestOptions()
        options.platform_name = "iOS"
        options.automation_name = "XCUITest"
        options.device_name = DEVICE_NAME
        options.set_capability("udid", simulator.udid)
        options.set_capability("bundleId", simulator.bundle_id)
        options.set_capability("autoLaunch", False)
        options.set_capability("noReset", True)
        options.set_capability("language", "en")
        options.set_capability("locale", "en_US")
        options.set_capability("forceSimulatorSoftwareKeyboardPresence", True)
        # No simulator window: with one, Appium shuts the booted simulator down and
        # restarts it under Xcode 27's DeviceHub. On the free 3-core Macs CoreSimulator
        # froze or lost the device right after that (runs 50824850974 and 50872154754).
        options.set_capability(
            "isHeadless", os.environ.get("TINYPY_E2E_HEADLESS", "1") != "0"
        )
        options.set_capability("waitForIdleTimeout", 1)
        options.set_capability("showXcodeLog", True)
        if os.environ.get("TINYPY_E2E_SCREEN_ROLE"):
            options.set_capability("screenshotQuality", 0)  # Lossless keycap pixels.
        options.set_capability("wdaLaunchTimeout", wda_recovery.WDA_LAUNCH_TIMEOUT_MS)
        # Memory measurements and screenshots run outside the driver; the default
        # 60 s without a command would end the session meanwhile.
        options.set_capability("newCommandTimeout", 900)
        # Detect a dead or hung WDA within ~2 minutes on any proxied command
        # (direct proxyReqRes via wdaConnectionTimeout; proxyCommand via commandTimeouts)
        # while keeping the 10-minute wdaLaunchTimeout for initial WDA startup.
        options.set_capability(
            "wdaConnectionTimeout", wda_recovery.WDA_CONNECTION_TIMEOUT_MS
        )
        options.set_capability("commandTimeouts", wda_recovery.WDA_COMMAND_TIMEOUTS_CAP)
        derived_data = os.environ.get("TINYPY_WDA_DERIVED_DATA")
        if derived_data:
            options.set_capability("usePrebuiltWDA", True)
            options.set_capability("derivedDataPath", derived_data)
        # A disconnected POST may still be launching WDA. In CI let run_ci
        # restart the service and use a new simulator instead of overlapping launches.
        attempts = 1 if derived_data else 3
        driver: wda_recovery.ManagedDriver | None = None

        def open_remote() -> WebDriver:
            options.set_capability("udid", simulator.udid)
            return webdriver.Remote(server, options=options)

        def on_restart(restarted: wda_recovery.ManagedDriver) -> None:
            ACTIVE_DRIVER[:] = [restarted]
            if (
                DEVICE_NAME.startswith("iPhone Duo")
                and ACTIVE_SIMULATOR
                and ACTIVE_SIMULATOR[0].display_id is not None
            ):
                restarted.update_settings(
                    {"currentDisplayId": ACTIVE_SIMULATOR[0].display_id}
                )
            retries.announce(
                f"Appium session restarted (restart #{restarted.restart_count})"
            )

        try:
            raw_driver = None
            for attempt in range(1, attempts + 1):
                started = time.monotonic()
                retries.announce(
                    f"Starting Appium session (prebuilt WDA={bool(derived_data)})"
                )
                try:
                    raw_driver = open_remote()
                    break
                except Exception as error:
                    (artifacts / f"session-attempt-{attempt}.txt").write_text(
                        f"{type(error).__name__}: {error}"[:2000], encoding="utf-8"
                    )
                    if wda_recovery.is_coresimulator_wedge_error(error):
                        mark_simctl_wedged(retries.describe(error))
                    if attempt == attempts:
                        raise
                    time.sleep(20)
            retries.announce(
                f"Appium session ready in {time.monotonic() - started:.1f}s"
            )
            driver = wda_recovery.ManagedDriver(
                raw_driver,
                create_driver=open_remote,
                on_restart=on_restart,
                recover_simulator=lambda budget: recover_simulator_device(
                    simulator, artifacts, max_seconds=budget
                ),
                on_wedge=mark_simctl_wedged,
            )
            ACTIVE_DRIVER[:] = [driver]
            ACTIVE_SIMULATOR[:] = [simulator]
            _ELEMENT_FREEZE_CAPTURES[0] = 0
            if DEVICE_NAME.startswith("iPhone Duo"):
                selected = select_duo_display(
                    simulator,
                    driver,
                    artifacts,
                    os.environ.get("TINYPY_E2E_DUO_SCREEN", "cover"),
                )
                simulator.display_id = selected.display_id
                ACTIVE_SIMULATOR[:] = [simulator]
            yield simulator, driver
        finally:
            with suppress(Exception):
                screenshot(simulator, artifacts, "last-screen")
            with suppress(Exception):
                save_trace_if_missing(simulator, artifacts)
            if driver is not None:
                if not driver.wda_dead:
                    with suppress(Exception):
                        (artifacts / "last-source.xml").write_text(
                            driver.page_source, encoding="utf-8"
                        )
                driver.quit()
            ACTIVE_DRIVER.clear()
            ACTIVE_SIMULATOR.clear()


FIRST_INPUT_READINESS = {
    first_input.TINYPY: (
        f'name == "{EXPAND}" AND value == "composing"',
        f'name == "{CANDIDATE_PREFIX}0"',
    ),
    first_input.APPLE: (
        f'name == "{HOST_FIELD}" AND value CONTAINS "{first_input.LETTER}"',
        'type == "XCUIElementTypeKey" AND name == "more" AND label == "numbers"',
    ),
}


def first_input_matches(driver: WebDriver, predicate: str) -> list[WebElement]:
    return visible(driver, AppiumBy.IOS_PREDICATE, predicate)


def first_input_key(driver: WebDriver, keyboard: str) -> list[WebElement]:
    letter = first_input.LETTER
    predicate = (
        f'name == "{KEY_PREFIX}{letter}"'
        if keyboard == first_input.TINYPY
        else f'type == "XCUIElementTypeKey" AND name == "{letter}"'
    )
    return first_input_matches(driver, predicate)


def first_input_ready(driver: WebDriver, keyboard: str) -> bool:
    return all(
        first_input_matches(driver, predicate)
        for predicate in FIRST_INPUT_READINESS[keyboard]
    )


def first_input_center(item: WebElement, keyboard: str) -> tuple[int, int]:
    if keyboard == first_input.TINYPY:
        return center(item)
    rect = item.rect
    return round(rect["x"] + rect["width"] / 2), round(rect["y"] + rect["height"] / 2)


def select_first_input_keyboard(
    driver: WebDriver, keyboard: str, *, use_menu: bool = False
) -> None:
    tiny = keyboard == first_input.TINYPY
    target = "TinyPY" if tiny else "English"

    def selected() -> bool:
        return bool(first_input_key(driver, keyboard)) and (
            tiny
            or bool(first_input_matches(driver, FIRST_INPUT_READINESS[keyboard][1]))
        )

    if selected():
        return
    globe = element(driver, NEXT_KEYBOARD, seconds=12)
    if (
        not use_menu
        and target.casefold() in (globe.get_attribute("value") or "").casefold()
    ):
        tap_points(driver, [first_input_center(globe, first_input.APPLE)], single=True)
        try:
            wait(driver, 4).until(lambda _: selected())
            return
        except TimeoutException as error:
            retries.record_retry(
                f"first input switch to {target}", 1, 2, retries.describe(error)
            )

    # r13-control holds the globe, picks the English row (US first) and verifies
    # English keys. Use the same menu for TinyPY if the previous-keyboard tap misses.
    def rows() -> list[WebElement]:
        return first_input_matches(
            driver, f'type == "XCUIElementTypeCell" AND label CONTAINS[c] "{target}"'
        )

    menu = long_press(
        driver,
        lambda: first_input_center(
            element(driver, NEXT_KEYBOARD, seconds=8), first_input.APPLE
        ),
        lambda: rows() or selected(),
        lambda: None,
        f"first input keyboard list for {target}",
        message=f"Globe menu did not list {target}",
        holds=GLOBE_HOLD_SECONDS,
    )
    if menu is not True:
        row = (
            menu[0]
            if tiny
            else next(
                (row for row in menu if row.get_attribute("label") == "English (US)"),
                menu[0],
            )
        )
        tap_points(driver, [first_input_center(row, first_input.APPLE)], single=True)
    if not tiny:
        # The native keyboard sometimes shows a first-use introduction.
        with suppress(TimeoutException):
            shown = wait(driver, 3).until(
                lambda _: by_id(driver, "Continue") or selected()
            )
            if shown is not True:
                shown[0].click()
    wait(driver, 12).until(
        lambda _: selected(), message=f"{target} keyboard did not appear"
    )


def dismiss_first_input_keyboard(driver: WebDriver, screen_height: int) -> None:
    def hide() -> None:
        rect = element(driver, HOST_FIELD, seconds=8).rect
        x = round(rect["x"] + rect["width"] / 2)
        driver.execute_script(
            "mobile: dragFromToWithVelocity",
            {
                "fromX": x,
                "fromY": round(rect["y"] + rect["height"] - 25),
                "toX": x,
                "toY": screen_height - 30,
                "pressDuration": 0.05,
                "holdDuration": 0,
                "velocity": 650,
            },
        )
        wait(driver, 4).until(
            lambda _: (
                not first_input_matches(
                    driver,
                    f'name == "{NEXT_KEYBOARD}" OR name == "{KEY_PREFIX}{first_input.LETTER}" '
                    'OR type == "XCUIElementTypeKeyboard"',
                )
            ),
            message="The keyboard stayed visible after dismissing it",
        )

    retries.retry_call(
        hide, "first input dismiss keyboard", errors=(TimeoutException,), attempts=2
    )


def measure_first_input(
    driver: WebDriver, simulator: Simulator, artifacts: Path
) -> None:
    run_number = int(os.environ.get("GITHUB_RUN_NUMBER", "1"))
    order = first_input.trial_order(run_number)
    trials: list[first_input.Trial] = []
    overhead = {keyboard: [] for keyboard in order}
    trace_events = []
    error_line = None
    trace_error = None
    cold_relaunch = None
    stage = "open the clipboard editor"
    clock = time.monotonic_ns

    try:
        bring_to_front(driver, simulator.bundle_id)
        # Scrollable seed text lets the TextEditor dismiss its software keyboard by dragging.
        query = urlencode({"id": str(uuid4()), "text": "1\n" * 48})
        driver.execute_script(
            "mobile: deepLink",
            {"url": f"fcitx://clipboard/edit?{query}", "bundleId": simulator.bundle_id},
        )
        element(driver, HOST_FIELD, seconds=15)
        select_first_input_keyboard(driver, first_input.TINYPY)
        calibrate_keyboard(driver, save_origin=False)
        select_first_input_keyboard(driver, first_input.APPLE, use_menu=True)
        screen_height = driver.get_window_size()["height"]

        for pair in range(1, first_input.PAIR_COUNT + 1):
            for keyboard in order:
                label = f"pair {pair}, {keyboard}"
                stage = f"{label}, prepare the unfocused editor"
                tiny = keyboard == first_input.TINYPY
                select_first_input_keyboard(driver, keyboard)
                dismiss_first_input_keyboard(driver, screen_height)
                field = element(driver, HOST_FIELD, seconds=8)
                # The extension is not killed here: after SIGKILL with the keyboard hidden
                # iOS showed its own keyboard for about 14 s before TinyPY came back (e2e
                # 47467996618), which is the system's handling of a dead extension, not
                # TinyPY's start. That case is recorded once, after the pairs.

                focus_start = clock()
                field.click()
                t_tap = clock()
                stage = f"{label}, find the first letter key"
                key = wait(driver, 15).until(
                    lambda _, keyboard=keyboard: first_input_key(driver, keyboard)
                )[0]
                t_key_found = clock()
                tap_points(
                    driver,
                    [first_input_center(key, keyboard)],
                    hold=0.08,
                    gap=0,
                    single=True,
                )
                t_key_sent = clock()

                stage = (
                    f"{label}, observe the composition and candidate"
                    if tiny
                    else f"{label}, observe the letter in the editor"
                )
                wait(driver, 15).until(
                    lambda _, keyboard=keyboard: first_input_ready(driver, keyboard)
                )
                t_result = clock()
                pid = None
                if tiny:
                    with suppress(AssertionError, OSError, subprocess.SubprocessError):
                        pid = simulator.keyboard_pid()
                trials.append(
                    first_input.Trial(
                        pair,
                        keyboard,
                        focus_start,
                        t_tap,
                        t_key_found,
                        t_key_sent,
                        t_result,
                        pid,
                    )
                )

                if pair == 1:
                    # One settled query calibration for each keyboard. Keep it outside the trial.
                    for _ in range(first_input.PAIR_COUNT):
                        start = clock()
                        with suppress(StaleElementReferenceException):
                            keys = first_input_key(driver, keyboard)
                            if not keys:
                                continue
                            first_input_center(keys[0], keyboard)
                            if first_input_ready(driver, keyboard):
                                overhead[keyboard].append(clock() - start)

                stage = f"{label}, remove the test letter"
                delete_predicate = (
                    f'name == "{BACKSPACE}"'
                    if tiny
                    else 'type == "XCUIElementTypeKey" AND name == "delete"'
                )
                if pair != first_input.PAIR_COUNT or keyboard != order[-1]:
                    delete = wait(driver, 8).until(
                        lambda _, predicate=delete_predicate: first_input_matches(
                            driver, predicate
                        )
                    )[0]
                    tap_points(
                        driver,
                        [first_input_center(delete, keyboard)],
                        hold=0.08,
                        gap=0,
                        single=True,
                    )
                    clean = (FIRST_INPUT_READINESS[first_input.APPLE][0],)
                    if tiny:
                        clean += (FIRST_INPUT_READINESS[first_input.TINYPY][0],)
                    wait(driver, 8).until(
                        lambda _, clean=clean: (
                            not any(
                                first_input_matches(driver, predicate)
                                for predicate in clean
                            )
                        ),
                        message="The editor kept a test letter or composition",
                    )

        stage = "relaunch after a kill, prepare the unfocused editor"
        select_first_input_keyboard(driver, first_input.TINYPY)
        dismiss_first_input_keyboard(driver, screen_height)
        field = element(driver, HOST_FIELD, seconds=8)
        with suppress(AssertionError, ProcessLookupError):
            kill_keyboard(simulator)
        stage = "relaunch after a kill, wait for TinyPY"
        system_keyboard_first = False
        started = clock()
        field.click()
        deadline = time.monotonic() + 60
        seconds = None
        while time.monotonic() < deadline:
            if first_input_key(driver, first_input.TINYPY):
                seconds = round((clock() - started) / 1e9, 2)
                break
            if first_input_key(driver, first_input.APPLE):
                system_keyboard_first = True
            time.sleep(0.25)
        cold_relaunch = {
            "condition": "extension killed (SIGKILL) with the keyboard hidden, then one tap on the field",
            "seconds_to_tinypy_key": seconds,
            "system_keyboard_shown_first": system_keyboard_first,
            "waited_seconds": 60,
        }
    except (
        AssertionError,
        RuntimeError,
        OSError,
        subprocess.SubprocessError,
        WebDriverException,
    ) as error:
        message = error.msg if isinstance(error, WebDriverException) else str(error)
        reason = (message or "").strip().splitlines()
        error_line = f"First input failed at {stage}" + (
            f" ({reason[0]})" if reason else ""
        )

    # Keep the existing latency artifact from the original scenarios intact.
    if trials or error_line:
        try:
            ndjson = simctl(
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
                "12m",
                timeout=45,
            )
            trace_folder = artifacts / "first-input-trace"
            trace_folder.mkdir(exist_ok=True)
            (trace_folder / "latency.ndjson").write_text(
                ndjson + "\n", encoding="utf-8"
            )
            trace_events = parse_ndjson(ndjson)
        except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError) as error:
            trace_error = str(error).split("\n", 1)[0]

    summary = first_input.summarize(trials, overhead)
    record = {
        "clock": "Mac time.monotonic_ns (all t_* and focus_start_ns in nanoseconds)",
        "host_field": HOST_FIELD,
        "letter": first_input.LETTER,
        "run_number": run_number,
        "order": order,
        "planned_pairs": first_input.PAIR_COUNT,
        "condition": {
            "tinypy": "hidden and refocused; extension process warm",
            "apple": "hidden and refocused; native process warm",
        },
        "relaunch_after_kill": cold_relaunch,
        "query_overhead_ns": overhead,
        "trials": [
            {
                **asdict(trial),
                "trace_ms_from_view_did_load": first_input.trace_offsets(
                    trace_events, trial
                )
                if trial.keyboard == first_input.TINYPY
                else None,
            }
            for trial in trials
        ],
        "summary": summary,
        "trace_error": trace_error,
        "error": error_line,
    }
    (artifacts / "first-input.json").write_text(
        json.dumps(record, indent=2) + "\n", encoding="utf-8"
    )
    retries.announce("FIRST INPUT " + json.dumps(summary, separators=(",", ":")))
    if error_line:
        pytest.fail(error_line, pytrace=False)


def test_typing(session: tuple[Simulator, WebDriver], artifacts: Path) -> None:
    simulator, driver = session
    run_step(
        driver,
        "enable keyboard",
        lambda: ensure_keyboard_enabled(driver, simulator, artifacts),
    )
    open_editor(driver, simulator)
    calibrate_keyboard(driver)
    run_step(driver, "initial empty editor", lambda: expect_commit(driver, ""))
    letters = set(
        "".join(
            (APPLE_PINYIN, *WORKLOAD, *TYPING_FEATURE_EXPECTED.keys(), *RANKING_INPUTS)
        )
    )
    key_centers = run_step(
        driver,
        "locate keyboard keys",
        lambda: {
            letter: center(element(driver, f"{KEY_PREFIX}{letter}"))
            for letter in sorted(letters)
        },
    )
    screenshot(simulator, artifacts, "00-tinypy-active")
    memory = {
        "simulator_udid": simulator.udid,
        "runtime": simulator.runtime,
        "keyboard_bundle_id": simulator.extension_id,
        "budget_bytes": FOOTPRINT_BUDGET,
    }

    def save_memory() -> None:
        (artifacts / "memory.json").write_text(
            json.dumps(memory, indent=2) + "\n", encoding="utf-8"
        )

    typing = {"hold": 0.06, "gap": 0.09, "single": False}

    def type_pinyin(pinyin: str) -> None:
        tap_points(driver, [key_centers[letter] for letter in pinyin], **typing)

    def type_in_editor(pinyin: str, committed: str) -> None:
        # TinyPY's own editor only: checks the field and retypes once (type_checked).
        type_checked(driver, pinyin, committed, type_pinyin)

    def raw_input() -> str:
        # RIME separates syllables in the preedit with a space or an apostrophe.
        return editor_value(driver).replace("'", "").replace(" ", "")

    def feature_candidate_snapshot() -> list[dict[str, str]]:
        return candidate_snapshot(
            (item.get_attribute("label"), item.get_attribute("value"))
            for item in candidates(driver)
        )

    def expect_214_feature(step: str, pinyin: str) -> None:
        expected = TYPING_FEATURE_EXPECTED[step]
        try:
            match = wait(driver, 60).until(
                lambda _: candidate(driver, expected["candidate"])
            )
        except TimeoutException as error:
            seen = feature_candidate_snapshot()
            screenshot(simulator, artifacts, f"06-{step}-failed")
            (artifacts / f"06-{step}-candidates.json").write_text(
                json.dumps(
                    {"typed_keys": pinyin, "candidates": seen},
                    indent=2,
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            raise AssertionError(
                f"{step}: typed keys {pinyin!r}; expected candidate "
                f"{expected['candidate']!r}; candidates seen: {seen}"
            ) from error

        seen = feature_candidate_snapshot()
        screenshot(simulator, artifacts, f"06-{step}")
        (artifacts / f"06-{step}-candidates.json").write_text(
            json.dumps(
                {"typed_keys": pinyin, "candidates": seen},
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        comment = match.get_attribute("value") or ""
        if "comment_contains" in expected:
            assert expected["comment_contains"] in comment, (
                f"{step}: typed keys {pinyin!r}; expected candidate "
                f"{expected['candidate']!r} comment to contain "
                f"{expected['comment_contains']!r}; candidates seen: {seen}"
            )
        if expected.get("comment_contains_han"):
            assert HAN.search(comment), (
                f"{step}: typed keys {pinyin!r}; expected candidate "
                f"{expected['candidate']!r} comment to contain Chinese characters; "
                f"candidates seen: {seen}"
            )

    def calibrate_typing() -> None:
        # Finds a tap timing under which each tap types its letter exactly once,
        # and records what every timing produced.
        def _run() -> None:
            backspace = center(element(driver, BACKSPACE))
            results = []
            chosen = None
            for name, hold, gap, single in TAP_PROFILES:
                typing.update(hold=hold, gap=gap, single=single)
                type_pinyin(APPLE_PINYIN)
                with wda_recovery.suppress_non_wda(TimeoutException):
                    wait(driver, 10).until(
                        lambda _: len(raw_input()) >= len(APPLE_PINYIN)
                    )
                time.sleep(1)
                typed = raw_input()
                results.append({"profile": name, "typed": typed})
                (artifacts / "typing-profiles.json").write_text(
                    json.dumps(results, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
                if typed == APPLE_PINYIN:
                    chosen = name
                screenshot(simulator, artifacts, f"00-typing-{name}")
                for _ in range(len(typed) + 2):
                    tap_points(driver, [backspace], hold=0.1, gap=0.3, single=True)
                    if not editor_value(driver):
                        break
                expect_commit(driver, "")
                if chosen:
                    break
            assert chosen, f"No tap timing typed {APPLE_PINYIN!r} cleanly: {results}"

        run_step(driver, "calibrate typing", _run)

    def measure(phase: str) -> None:
        memory[phase] = memory_sample(
            lambda: simulator.memory(artifacts, phase.replace("_", "-")), phase
        )
        save_memory()

    measure("cold")
    calibrate_typing()

    def _gloss_and_commit() -> None:
        type_in_editor(APPLE_PINYIN, "")
        apple = wait(driver, 60).until(
            lambda _: candidate(driver, APPLE), message="Missing 苹果 for pingguo"
        )
        first = first_candidate(driver)
        assert first.get_attribute("label") == APPLE, (
            f"Expected {APPLE!r} at candidate index 0, got {first.get_attribute('label')!r}"
        )
        apple = first
        gloss = apple.get_attribute("value") or ""
        assert gloss == "n. apple", (
            f"Expected {APPLE!r} gloss 'n. apple', got {gloss!r}"
        )
        screenshot(simulator, artifacts, "01-gloss")
        tap(apple)
        expect_commit(driver, APPLE)
        screenshot(simulator, artifacts, "02-commit")

    run_step(driver, "pingguo gloss and commit", _gloss_and_commit)

    run_step(
        driver,
        "record ranking",
        lambda: record_ranking(
            driver,
            simulator,
            artifacts,
            type_pinyin,
            lambda committed_text, pinyin: clear_composition(
                driver, committed_text, pinyin
            ),
            lambda: first_candidate(driver),
            lambda: candidates(driver),
            APPLE,
        ),
    )

    def _feature_sheshipin() -> None:
        type_in_editor("sheshipin", APPLE)
        expect_214_feature("sheshipin", "sheshipin")
        clear_composition(driver, APPLE, "sheshipin")

    run_step(driver, "214 feature sheshipin", _feature_sheshipin)

    def _feature_hello() -> None:
        type_in_editor("hello", APPLE)
        expect_214_feature("hello", "hello")
        clear_composition(driver, APPLE, "hello")

    run_step(driver, "214 feature hello", _feature_hello)

    def _feature_pingguo() -> None:
        type_in_editor(APPLE_PINYIN, APPLE)
        expect_214_feature("pingguo", APPLE_PINYIN)
        clear_composition(driver, APPLE)

    run_step(driver, "214 feature pingguo", _feature_pingguo)

    def _delete_apple() -> None:
        type_in_editor(APPLE_PINYIN, APPLE)
        # The field holds the 苹果 committed above; a press read as a tap adds a second.
        delete_word = open_delete_menu(
            driver,
            lambda: wait(driver).until(lambda _: candidate(driver, APPLE)),
            lambda: retype_after_missed_hold(
                driver, APPLE, lambda: type_in_editor(APPLE_PINYIN, APPLE)
            ),
            APPLE,
        )
        screenshot(simulator, artifacts, "03a-delete-menu")
        tap(delete_word)
        expect_hidden_apple(driver)
        screenshot(simulator, artifacts, "03b-deleted")
        clear_composition(driver, APPLE)
        type_in_editor(APPLE_PINYIN, APPLE)
        expect_hidden_apple(driver, all_pages=True)
        screenshot(simulator, artifacts, "03c-retyped-still-hidden")
        clear_composition(driver, APPLE)

    run_step(driver, "delete apple and verify hidden", _delete_apple)

    # RECENT_WINDOW_SEC starts a new single-character buffer when the previous
    # commit is too old. Warm both syllables up and note whether each character is
    # on the first candidate page, where one labelled query finds it fast enough.
    committed = APPLE
    first_page: dict[str, bool] = {}
    for pinyin, character in (("ping", "苹"), ("guo", "果")):
        type_in_editor(pinyin, committed)
        first_candidate(driver)
        first_page[character] = labelled_candidate(driver, character) is not None
        clear_composition(driver, committed)

    pairs = []
    for pair in (1, 2):

        def reset_pair_1_counter(_attempt: int, _result: dict[str, object]) -> None:
            nonlocal committed
            committed = reset_apple_recovery_counter(
                driver, simulator, committed, type_in_editor
            )

        def run_pair_attempt(
            _attempt: int, current_pair: int = pair
        ) -> dict[str, object]:
            nonlocal committed
            stamps: list[float] = []
            modes: list[str] = []
            wd_calls_sec = 0.0
            negative_polls = 0
            product_wait_sec = 0.0
            with timing_guards.wait_for_idle_zero(driver):
                for pinyin, character in (("ping", "苹"), ("guo", "果")):
                    if stamps:
                        # Inside RECOVERY_WINDOW_SEC: skip extra check calls.
                        t_type = time.monotonic()
                        type_pinyin(pinyin)
                        wd_calls_sec += time.monotonic() - t_type
                    else:
                        type_in_editor(pinyin, committed)
                    match = None
                    poll_stats: dict[str, int | float] | None = None
                    if first_page[character]:
                        match, poll_stats = timing_guards.poll_with_timing(
                            lambda wanted=character: (
                                labelled_candidate(driver, wanted)
                                if is_composing(driver)
                                else None
                            ),
                            timeout=4.0,
                            ignored_exceptions=(StaleElementReferenceException,),
                        )
                    if match is None:
                        search_stats = pick_from_pages_timed(driver, character)
                        modes.append("search")
                        if stamps:
                            if first_page[character] and poll_stats is not None:
                                negative_polls += int(poll_stats["negative_polls"])
                                product_wait_sec += float(
                                    poll_stats["negative_wait_sec"]
                                )
                            negative_polls += int(search_stats["negative_polls"])
                            product_wait_sec += float(search_stats["product_wait_sec"])
                            wd_calls_sec += float(search_stats["wd_calls_sec"])
                    else:
                        t_tap = time.monotonic()
                        tap_points(driver, [center(match)], **typing)
                        tap_sec = time.monotonic() - t_tap
                        modes.append("labelled-first-page")
                        if stamps and poll_stats is not None:
                            negative_polls = int(poll_stats["negative_polls"])
                            product_wait_sec = float(poll_stats["negative_wait_sec"])
                            wd_calls_sec += (
                                float(poll_stats["winning_poll_sec"]) + tap_sec
                            )
                    stamps.append(time.monotonic())
                    committed += character
            expect_commit(driver, committed)
            return timing_guards.evaluate_recovery_pair(
                pair=current_pair,
                gap_sec=stamps[1] - stamps[0],
                wd_calls_sec=wd_calls_sec,
                modes=modes,
                window_sec=RECOVERY_WINDOW_SEC,
                negative_polls=negative_polls,
                product_wait_sec=product_wait_sec,
            )

        def _run_pair(pair: int = pair) -> dict[str, object]:
            measured = timing_guards.retry_recovery_pair(
                run_pair_attempt,
                pair=pair,
                window_sec=RECOVERY_WINDOW_SEC,
                on_retry=(reset_pair_1_counter if pair == 1 else None),
            )
            return measured

        measured = run_step(driver, f"recovery pair {pair}", _run_pair)
        pairs.append(
            {
                "pair": pair,
                "gap_seconds": measured["gap_seconds"],
                "wd_calls_seconds": measured["wd_calls_seconds"],
                "product_wait_seconds": measured["product_wait_seconds"],
                "within_window": True,
                "recovered_after": pair == 2,
                "tap_mode": measured["tap_mode"],
                "attempts": measured["attempts"],
            }
        )
        (artifacts / "recovery.json").write_text(
            json.dumps(pairs, indent=2) + "\n", encoding="utf-8"
        )
        type_in_editor(APPLE_PINYIN, committed)
        if pair == 1:
            expect_hidden_apple(driver, all_pages=True)
        else:
            # The rule promises the word returns, not its rank: learned single
            # characters may reorder the list, so look on the first page.
            first_candidate(driver)
            apple = wait(driver, 8).until(
                lambda _: candidate(driver, APPLE),
                message=f"Expected {APPLE!r} after exactly two timely pairs: {pairs}",
            )
        if pair == 1:
            clear_composition(driver, committed)
    screenshot(simulator, artifacts, "04-recovered")
    tap(apple)
    committed += APPLE
    expect_commit(driver, committed)
    measure("start")

    typing.update(hold=0.08, gap=0.20, single=True)
    workload = ""
    han_count = pinyin_count = commits = 0
    while han_count < MIN_HAN:
        pinyin = WORKLOAD[commits % len(WORKLOAD)]

        def _commit_editor_word(
            word_pinyin: str = pinyin, current_workload: str = workload
        ) -> str:
            type_in_editor(word_pinyin, committed + current_workload)
            top = first_candidate(driver)
            text = top.get_attribute("label") or ""
            added = len(HAN.findall(text))
            assert added, (
                f"Expected a Chinese first candidate for {word_pinyin!r}; got {text!r}"
            )
            tap(top)
            expect_commit(driver, committed + current_workload + text)
            return text

        text = run_step(
            driver,
            f"editor workload word {commits + 1} ({pinyin})",
            _commit_editor_word,
        )
        workload += text
        commits += 1
        han_count += len(HAN.findall(text))
        pinyin_count += len(pinyin)
    run_step(
        driver,
        "verify TinyPY visible after 300 hanzi",
        lambda: element(driver, f"{KEY_PREFIX}p"),
    )
    screenshot(simulator, artifacts, "05-after-300-hanzi")
    memory.update(committed_han=han_count, pinyin_keys=pinyin_count, commits=commits)
    measure("end")
    # The 300-hanzi run must not have restarted the keyboard; the cold-start samples below kill it on purpose.
    try:
        expect_one_process(memory, ("cold", "start", "end"))
    finally:
        save_memory()

    # Fast typing is measured here. The editor's memory samples and the restart check are
    # done, and the 300 hanzi are counted. The next step ends this keyboard process and
    # opens new editors, so nothing checked later sees what the measurement typed, and
    # the last memory sample comes from a process that never ran it. The editor shows
    # what was composed (Messages does not), and the trace collected below covers it.
    # Only where the workflow asks for it (TINYPY_FAST_TYPING, see e2e.yml).
    fast_typing_wanted = os.environ.get("TINYPY_FAST_TYPING") == "1"
    if fast_typing_wanted:
        measure_fast_typing(driver, simulator, artifacts, key_centers)

    cold_presentation_samples(driver, simulator)
    try:
        ordinary_host, _, selection_reason = ordinary_text_host(driver)
    except AssertionError as error:
        pytest.fail(str(error))
    else:
        host_key = ordinary_host.lower()
        calibrate_keyboard(driver)
        ordinary_artifacts = {
            "host": ordinary_host,
            "selection_reason": selection_reason,
            "target_hanzi": MIN_HAN,
            "screenshots": [
                f"07-{host_key}-0",
                f"07-{host_key}-150",
                f"07-{host_key}-300",
            ],
        }
        (artifacts / "ordinary-host.json").write_text(
            json.dumps(ordinary_artifacts, indent=2) + "\n", encoding="utf-8"
        )
        screenshot(simulator, artifacts, ordinary_artifacts["screenshots"][0])
        ordinary_han_count = ordinary_commits = 0
        ordinary_150_saved = False
        while ordinary_han_count < MIN_HAN:
            pinyin = WORKLOAD[ordinary_commits % len(WORKLOAD)]

            def _commit_ordinary_word(pinyin: str = pinyin) -> int:
                type_pinyin(pinyin)
                top = first_candidate(driver)
                text = top.get_attribute("label") or ""
                added = len(HAN.findall(text))
                assert added, f"Expected Chinese text in {ordinary_host}: {text!r}"
                tap(top)
                return added

            added = run_step(
                driver,
                f"{ordinary_host} workload word {ordinary_commits + 1} ({pinyin})",
                _commit_ordinary_word,
            )
            ordinary_commits += 1
            ordinary_han_count += added
            if not ordinary_150_saved and ordinary_han_count >= 150:
                screenshot(simulator, artifacts, ordinary_artifacts["screenshots"][1])
                ordinary_150_saved = True
        screenshot(simulator, artifacts, ordinary_artifacts["screenshots"][2])
        memory["ordinary_host"] = {
            "host": ordinary_host,
            "committed_han": ordinary_han_count,
            "commits": ordinary_commits,
        }
        measure("ordinary_end")

    collect_latency(simulator, artifacts)
    # Touches the trace shows for each fast-typed word; recorded, never failing.
    if fast_typing_wanted:
        fast_typing.record_touches(artifacts)
    # A sample the runner could not take twice is noted in memory.json and tolerated; one
    # of the two taken after 300 hanzi must exist, and every sample taken must fit.
    try:
        expect_within_budget(
            memory,
            ("cold", "start", "end", "ordinary_end"),
            FOOTPRINT_BUDGET,
            required=("end", "ordinary_end"),
        )
    finally:
        save_memory()

    if os.environ.get("TINYPY_FIRST_INPUT") == "1":
        # A record, not a check (see e2e.yml): everything above has passed by now, and a trial
        # that cannot complete must not turn the typing scenario red.
        try:
            measure_first_input(driver, simulator, artifacts)
        except (Exception, pytest.fail.Exception) as error:  # noqa: BLE001
            reason = f"{type(error).__name__}: {error}"
            (artifacts / "first-input-failed.txt").write_text(
                reason + "\n", encoding="utf-8"
            )
            print(f"FIRST INPUT not measured: {reason}")

    if os.environ.get("TINYPY_POPULATED_GLOSS") == "1":
        from tinypy import personal_gloss

        trials = memory["populated_gloss"] = {}
        for rows in (5_000, 20_000):
            trial = trials[str(rows)] = {"requested_rows": rows}
            personal_gloss.measure_trial(
                driver, simulator, artifacts, trial, save_memory, typing
            )
