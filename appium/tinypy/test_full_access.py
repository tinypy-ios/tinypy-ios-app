import json
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote, urlencode
from uuid import uuid4

import pytest
from appium.webdriver.common.appiumby import AppiumBy
from appium.webdriver.webdriver import WebDriver
from selenium.common.exceptions import (
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.remote.webelement import WebElement

from tinypy import test_typing as typing
from tinypy import timing_guards, wda_recovery
from tinypy.lifecycle_helpers import (
    candidate_gloss,
    candidate_index,
    candidate_snapshot,
    parse_gloss_import_result,
)
from tinypy.simulator import Simulator, simctl

artifacts = typing.artifacts
session = typing.session

FULL_ACCESS_ID = "TinyPYHome-FullAccessStep"
CHECK_ACCESS_ID = "TinyPYHome-CheckFullAccess"
CANCEL_CHECK_ID = "TinyPYHome-CancelAccessCheck"
FULL_ACCESS_SWITCH = 'type == "XCUIElementTypeSwitch" AND label == "Allow Full Access"'
HAN_WORD = chr(0x6C49) + chr(0x8BED)
HAN_PINYIN = "hanyu"
LEARNED_WORD = chr(0x5E73) + chr(0x679C)
LEARNED_PINYIN = "pingguo"
LEARNED_WORD_ON = chr(0x4E16) + chr(0x95F4)
LEARNED_PINYIN_ON = "shijian"
APPLE_RECOVERY = chr(0x82F9) + chr(0x679C)
APPLE_SINGLE = (chr(0x82F9), chr(0x679C))
# The typing jobs calibrate tap timing per run. On the iOS 27 simulators every
# chained profile typed some letters twice ("piinngguuoo" in e2e 46571154172), and
# one request per tap typed cleanly in all three jobs while still picking each
# recovery pair in about 5 s, so this scenario uses that profile directly.
CLEAN_TAP = next(
    {"hold": hold, "gap": gap, "single": single}
    for _, hold, gap, single in typing.TAP_PROFILES
    if single
)
# Personal gloss table (TinyPY 2.1.4's user_english_gloss.tsv), edited on the home screen.
USER_GLOSS_ID = "TinyPYHome-UserGloss"
GLOSS_ADD_ID = "TinyPYUserGloss-Add"
GLOSS_WORD_ID = "TinyPYUserGloss-Word"
GLOSS_TEXT_ID = "TinyPYUserGloss-Gloss"
GLOSS_SAVE_ID = "TinyPYUserGloss-Save"
GLOSS_DELETE_ID = "TinyPYUserGloss-Delete"
GLOSS_ROW_PREFIX = "TinyPYUserGloss-Row-"
GLOSS_IMPORT_INBOX_ID = "TinyPYGlossImportInbox"
GLOSS_IMPORT_FILE_ID = "TinyPYGlossImportFile"
GLOSS_IMPORT_RESULT_ID = "TinyPYGlossImportResult"
GLOSS_READING_ID = "TinyPYGlossReading"
LANG_KEY = f"{typing.KEY_PREFIX}Lang"
SPACE_KEY = f"{typing.KEY_PREFIX}Space"
ASCII_MODE_LABEL = "英文，切换到中文"
CHINESE_MODE_LABEL = "中文，切换到英文"
MY_APPLE = "my apple"
BUILTIN_APPLE_GLOSS = "n. apple"
IMPORT_GLOSSES = (
    (typing.APPLE, "*", "farm apple"),
    ("重庆", "CHONG QING", "river city"),
    ("hello", None, "问候"),
)


def save_lifecycle(folder: Path, records: list[dict]) -> None:
    (folder / "lifecycle.json").write_text(
        json.dumps({"assertions": records}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def assertion(folder: Path, records: list[dict], name: str, action) -> object:
    active_driver = typing.ACTIVE_DRIVER[0] if typing.ACTIVE_DRIVER else None
    try:
        if active_driver is not None:
            detail = wda_recovery.run_with_wda_recovery(active_driver, name, action)
        else:
            detail = action()
    except Exception as error:
        records.append(
            {
                "name": name,
                "passed": False,
                "error": f"{type(error).__name__}: {error}",
            }
        )
        save_lifecycle(folder, records)
        raise
    records.append({"name": name, "passed": True, "detail": detail})
    save_lifecycle(folder, records)
    return detail


def active_switch(driver: WebDriver, on: bool | None = None):
    predicate = FULL_ACCESS_SWITCH
    if on is True:
        predicate += ' AND value == "1"'
    if on is False:
        predicate += ' AND value != "1"'
    return next(
        iter(typing.visible(driver, AppiumBy.IOS_PREDICATE, predicate)),
        None,
    )


def accept_access_confirmation(driver: WebDriver) -> bool:
    try:
        typing.element(driver, "Allow", seconds=8).click()
        return True
    except (TimeoutException, StaleElementReferenceException) as error:
        if wda_recovery.is_wda_death_error(error):
            raise
    try:
        driver.execute_script(
            "mobile: alert", {"action": "accept", "buttonLabel": "Allow"}
        )
        return True
    except WebDriverException as error:
        if wda_recovery.is_wda_death_error(error):
            raise
        return False


def open_tinypy_settings(driver: WebDriver):
    typing.bring_to_front(driver, typing.SETTINGS)
    switch = active_switch(driver)
    if switch is not None:
        return switch
    with wda_recovery.suppress_non_wda(WebDriverException):
        driver.back()
        time.sleep(1)
    switch = active_switch(driver)
    if switch is not None:
        return switch
    typing.press(lambda: typing.settings_row(driver, "General"))
    typing.press(lambda: typing.settings_row(driver, "Keyboard"))
    typing.press(lambda: typing.settings_cell(driver, "KEYBOARDS", "Keyboards"))
    typing.press(lambda: typing.keyboard_setting(driver))
    return typing.wait(driver, 15).until(
        lambda _: active_switch(driver),
        message="Missing Allow Full Access switch for TinyPY",
    )


def set_full_access(driver: WebDriver, on: bool) -> dict:
    started = time.monotonic()

    def _toggle() -> dict:
        wda_recovery.check_time_budget(
            started,
            wda_recovery.SETTINGS_RECOVERY_BUDGET_SECONDS,
            f"set Allow Full Access {on}",
        )
        switch = open_tinypy_settings(driver)
        was_on = switch.get_attribute("value") == "1"
        if was_on == on:
            return {"changed": False, "on": was_on}
        for attempt in range(4):
            wda_recovery.check_time_budget(
                started,
                wda_recovery.SETTINGS_RECOVERY_BUDGET_SECONDS,
                f"set Allow Full Access {on}",
                detail=f"attempt {attempt + 1}/4",
            )
            current = active_switch(driver) or switch
            rect = current.rect
            typing.tap_points(
                driver,
                [
                    (
                        round(rect["x"] + rect["width"] - 30),
                        round(rect["y"] + rect["height"] / 2),
                    )
                ],
            )
            typing.dump_step(driver, f"lifecycle-switch-{on}-{attempt + 1}")
            accepted = accept_access_confirmation(driver) if on else False
            try:
                typing.wait(driver, 30 if accepted else 10).until(
                    lambda _: active_switch(driver, on),
                    message=f"Allow Full Access did not turn {'on' if on else 'off'}",
                )
                return {"changed": True, "on": on, "confirmation": accepted}
            except TimeoutException as error:
                if wda_recovery.is_wda_death_error(error):
                    raise
                if attempt == 3:
                    raise
                time.sleep(2)
        raise AssertionError(f"Could not switch Allow Full Access to {on}")

    return wda_recovery.run_with_wda_recovery(
        driver, f"set Allow Full Access {on}", _toggle
    )


def home_access_state(
    driver: WebDriver,
    simulator: Simulator,
    expected: bool,
) -> dict:
    typing.bring_to_front(driver, simulator.bundle_id)
    title = (
        "".join(map(chr, (0x5B8C, 0x5168, 0x8BBF, 0x95EE, 0x5DF2, 0x5F00, 0x542F)))
        if expected
        else "".join(map(chr, (0x5B8C, 0x5168, 0x8BBF, 0x95EE, 0x672A, 0x5F00, 0x542F)))
    )
    value = (
        "".join(map(chr, (0x5DF2, 0x5B8C, 0x6210)))
        if expected
        else "".join(map(chr, (0x672A, 0x542F, 0x7528)))
    )

    def read_state(_):
        matches = typing.by_id(driver, FULL_ACCESS_ID)
        if not matches:
            return False
        item = matches[0]
        label = item.get_attribute("label") or ""
        current_value = item.get_attribute("value") or ""
        if title in label and current_value == value:
            return {"label": label, "value": current_value}
        return False

    # The app cannot read Full Access itself: after every return to the foreground
    # the home screen shows "pending" until the keyboard has run. Use the same path
    # a person would, the "Check Full Access" sheet, where TinyPY answers the probe.
    with suppress(TimeoutException):
        return {"path": "already-known", **typing.wait(driver, 4).until(read_state)}
    typing.element(driver, CHECK_ACCESS_ID, seconds=15).click()
    # On a slow runner the click itself took 16 s to return (run 46996377928): the sheet
    # had opened, TinyPY had answered and the sheet had closed again, with the home
    # screen already showing the right state. That is the result this check is after.
    opened = typing.wait(driver, 15).until(
        lambda _: (
            "sheet"
            if typing.by_id(driver, CANCEL_CHECK_ID)
            else ("answered" if read_state(None) else False)
        ),
        message="The Full Access check sheet did not open and the state stayed unknown",
    )
    if opened == "answered":
        return {"path": "check-sheet-closed-during-click", **read_state(None)}
    typing.dump_step(driver, f"lifecycle-check-{expected}")
    sheet_closed = lambda: not typing.by_id(driver, CANCEL_CHECK_ID)
    if not typing.select_tinypy(driver, done=sheet_closed):
        typing.dump_step(driver, f"lifecycle-check-{expected}-no-tinypy")
    typing.wait(driver, 30).until(
        lambda _: sheet_closed(),
        message="The Full Access check sheet stayed open",
    )
    return {
        "path": "check-sheet",
        **typing.wait(driver, 30).until(
            read_state,
            message=f"Home screen did not report Full Access {expected}",
        ),
    }


def expect_bare_probe_untouched(driver: WebDriver, simulator: Simulator) -> dict:
    phrase = "TinyPY Full Access: "
    # quote, not the default quote_plus: the app reads '+' in the link as a plus sign.
    query = urlencode({"id": str(uuid4()), "text": phrase}, quote_via=quote)
    driver.execute_script(
        "mobile: deepLink",
        {"url": f"fcitx://clipboard/edit?{query}", "bundleId": simulator.bundle_id},
    )
    rect = typing.element(driver, typing.HOST_FIELD, seconds=60).rect
    # Tap past the end of the short first line to put the caret after the trailing space.
    typing.tap_points(
        driver,
        [(round(rect["x"] + rect["width"] - 12), round(rect["y"] + 17))],
    )
    assert typing.select_tinypy(driver), "TinyPY did not open in the editor"
    time.sleep(1.25)  # Let the keyboard's document polling and retry interval elapse.
    value = typing.editor_value(driver)
    assert value == phrase, f"TinyPY changed the old probe phrase to {value!r}"
    typing.element(driver, "Cancel").click()
    return {"value": value}


def keyboard_pid(driver: WebDriver, simulator: Simulator) -> int:
    def find(_):
        with suppress(AssertionError):
            return simulator.keyboard_pid()
        return False

    return typing.wait(driver, 30).until(
        find,
        message="TinyPY keyboard process was not visible",
    )


def type_pinyin(
    driver: WebDriver,
    centers: dict[str, tuple[int, int]],
    text: str,
) -> None:
    # Centres are collected for one word and often reused for another; look up any key the
    # map lacks instead of failing with KeyError (gate round 5 M4: "apple" after "pingguomy").
    missing = set(text) - centers.keys()
    if missing:
        centers.update(key_centers(driver, "".join(sorted(missing))))
    typing.tap_points(driver, [centers[letter] for letter in text], **CLEAN_TAP)


def open_delete_menu(
    driver: WebDriver,
    centers: dict[str, tuple[int, int]],
    pinyin: str,
    word: str,
) -> WebElement:
    """Type `pinyin` into the empty editor and long-press `word` until 删词 shows.

    A press the simulator reads as a tap commits `word`; it is deleted again and the
    pinyin retyped before the next press, so the editor ends as one press leaves it:
    empty but for the open composition.
    """
    type_pinyin(driver, centers, pinyin)
    return typing.open_delete_menu(
        driver,
        lambda: typing.wait(driver, 60).until(
            lambda _: typing.candidate(driver, word),
            message=f"Missing {word!r} for {pinyin}",
        ),
        lambda: typing.retype_after_missed_hold(
            driver, "", lambda: type_pinyin(driver, centers, pinyin)
        ),
        word,
    )


def visible_candidate_labels(driver: WebDriver) -> list[str]:
    return [item.get_attribute("label") or "" for item in typing.candidates(driver)]


def teach_candidate(
    driver: WebDriver,
    centers: dict[str, tuple[int, int]],
    pinyin: str,
    target: str,
    repetitions: int = 3,
) -> dict:
    before: list[int] = []
    after: list[int] = []
    committed = typing.editor_value(driver)
    for _ in range(repetitions):
        type_pinyin(driver, centers, pinyin)
        typing.first_candidate(driver)
        labels = visible_candidate_labels(driver)
        before.append(candidate_index(labels, target))
        typing.pick_from_pages(driver, target)
        committed += target
        typing.expect_commit(driver, committed)
        type_pinyin(driver, centers, pinyin)
        typing.first_candidate(driver)
        after.append(candidate_index(visible_candidate_labels(driver), target))
        typing.pick_from_pages(driver, target)
        committed += target
        typing.expect_commit(driver, committed)
    return {
        "pinyin": pinyin,
        "target": target,
        "before_indices": before,
        "after_indices": after,
        "final_index": after[-1],
        "committed": committed,
    }


def candidate_rank(
    driver: WebDriver,
    centers: dict[str, tuple[int, int]],
    pinyin: str,
    target: str,
) -> dict:
    type_pinyin(driver, centers, pinyin)
    typing.first_candidate(driver)
    labels = typing.wait(driver, 30).until(
        lambda _: (
            visible_candidate_labels(driver)
            if candidate_index(visible_candidate_labels(driver), target) >= 0
            else False
        )
    )
    return {
        "pinyin": pinyin,
        "target": target,
        "index": candidate_index(labels, target),
        "labels": labels,
    }


def require_candidate_rank(
    driver: WebDriver,
    centers: dict[str, tuple[int, int]],
    pinyin: str,
    target: str,
) -> dict:
    detail = candidate_rank(driver, centers, pinyin, target)
    assert detail["index"] == 0, detail
    return detail


def require_first_candidate(driver: WebDriver, target: str) -> dict:
    first = typing.first_candidate(driver)
    label = first.get_attribute("label") or ""
    assert label == target, {"target": target, "first_candidate": label}
    return {"target": target, "first_candidate": label}


def teach_and_require_rank(
    driver: WebDriver,
    centers: dict[str, tuple[int, int]],
    pinyin: str,
    target: str,
) -> dict:
    detail = teach_candidate(driver, centers, pinyin, target)
    assert any(index < 0 or index >= 2 for index in detail["before_indices"]), detail
    assert detail["final_index"] == 0, detail
    return detail


def clear_editor(driver: WebDriver) -> None:
    value = typing.editor_value(driver)
    for _ in value:
        typing.tap(typing.element(driver, typing.BACKSPACE))
    typing.expect_commit(driver, "")


def expect_hidden(driver: WebDriver, text: str) -> None:
    typing.first_candidate(driver)
    typing.tap(typing.element(driver, typing.EXPAND))
    typing.element(driver, typing.NEXT_PAGE)
    typing.wait(driver).until(
        lambda _: (
            typing.is_composing(driver)
            and bool(typing.by_id(driver, f"{typing.CANDIDATE_PREFIX}0"))
            and typing.candidate(driver, text) is None
        ),
        message=f"{text!r} is still on the visible candidate page",
    )
    for _ in range(60):
        if not typing.advance_candidate_page(driver):
            break
        assert typing.candidate(driver, text) is None, (
            f"{text!r} resurfaced on a later page"
        )
    else:
        pytest.fail("Candidate scan exceeded 60 page advances without reaching the end")
    typing.tap(typing.element(driver, typing.EXPAND))
    typing.element(driver, f"{typing.KEY_PREFIX}p")


def _reset_apple_pair_1_counter(
    driver: WebDriver,
    centers: dict[str, tuple[int, int]],
    committed: str,
    simulator: Simulator | None,
) -> str:
    """Restore `苹果` to a fresh recovery counter (`hits == 0`) before retrying pair 1."""
    hits = (
        typing.read_apple_blacklist_hits(simulator) if simulator is not None else None
    )
    if hits == 0:
        return committed
    for _ in range(2):
        type_pinyin(driver, centers, typing.APPLE_PINYIN)
        typing.first_candidate(driver)
        if typing.candidate(driver, typing.APPLE) is not None:
            typing.clear_composition(driver, committed)
            break
        typing.clear_composition(driver, committed)
        with timing_guards.wait_for_idle_zero(driver):
            for pinyin, character in zip(("ping", "guo"), APPLE_SINGLE):
                type_pinyin(driver, centers, pinyin)
                typing.pick_from_pages(driver, character)
                committed += character
        typing.expect_commit(driver, committed)
    typing.tap(open_delete_menu(driver, centers, typing.APPLE_PINYIN, typing.APPLE))
    typing.expect_hidden_apple(driver)
    typing.clear_composition(driver, committed)
    return committed


def recover_apple(
    driver: WebDriver,
    centers: dict[str, tuple[int, int]],
    folder: Path,
    simulator: Simulator | None = None,
) -> dict:
    committed = ""
    first_page: dict[str, bool] = {}
    for pinyin, character in zip(("ping", "guo"), APPLE_SINGLE):
        type_pinyin(driver, centers, pinyin)
        typing.first_candidate(driver)
        first_page[character] = typing.labelled_candidate(driver, character) is not None
        typing.clear_composition(driver, committed)

    pairs = []
    for pair in (1, 2):

        def reset_pair_1(_attempt: int, _result: dict[str, object]) -> None:
            nonlocal committed
            committed = _reset_apple_pair_1_counter(
                driver, centers, committed, simulator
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
                for pinyin, character in zip(("ping", "guo"), APPLE_SINGLE):
                    t_type = time.monotonic()
                    type_pinyin(driver, centers, pinyin)
                    if stamps:
                        wd_calls_sec += time.monotonic() - t_type
                    match = None
                    poll_stats: dict[str, int | float] | None = None
                    if first_page[character]:
                        match, poll_stats = timing_guards.poll_with_timing(
                            lambda wanted=character: (
                                typing.labelled_candidate(driver, wanted)
                                if typing.is_composing(driver)
                                else None
                            ),
                            timeout=4.0,
                            ignored_exceptions=(StaleElementReferenceException,),
                        )
                    if match is None:
                        search_stats = typing.pick_from_pages_timed(driver, character)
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
                        typing.tap_points(driver, [typing.center(match)], **CLEAN_TAP)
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
            typing.expect_commit(driver, committed)
            return timing_guards.evaluate_recovery_pair(
                pair=current_pair,
                gap_sec=stamps[1] - stamps[0],
                wd_calls_sec=wd_calls_sec,
                modes=modes,
                window_sec=typing.RECOVERY_WINDOW_SEC,
                negative_polls=negative_polls,
                product_wait_sec=product_wait_sec,
            )

        measured = timing_guards.retry_recovery_pair(
            run_pair_attempt,
            pair=pair,
            window_sec=typing.RECOVERY_WINDOW_SEC,
            on_retry=(reset_pair_1 if pair == 1 else None),
        )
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
        (folder / "recovery-lifecycle.json").write_text(
            json.dumps(pairs, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        type_pinyin(driver, centers, typing.APPLE_PINYIN)
        if pair == 1:
            typing.expect_hidden_apple(driver, all_pages=True)
            typing.clear_composition(driver, committed)
        else:
            typing.first_candidate(driver)
            apple = typing.wait(driver, 8).until(
                lambda _: typing.candidate(driver, typing.APPLE),
                message=f"Expected {typing.APPLE!r} after two recovery pairs",
            )
    return {"pairs": pairs, "candidate": apple.get_attribute("label")}


def recover_apple_pair(
    driver: WebDriver,
    centers: dict[str, tuple[int, int]],
    committed: str,
    pair: int,
    simulator: Simulator | None = None,
) -> dict:
    current_committed = committed

    def reset_pair_1(_attempt: int, _result: dict[str, object]) -> None:
        nonlocal current_committed
        current_committed = _reset_apple_pair_1_counter(
            driver, centers, current_committed, simulator
        )

    def run_pair_attempt(_attempt: int) -> dict[str, object]:
        nonlocal current_committed
        stamps: list[float] = []
        modes: list[str] = []
        wd_calls_sec = 0.0
        negative_polls = 0
        product_wait_sec = 0.0
        with timing_guards.wait_for_idle_zero(driver):
            for pinyin, character in zip(("ping", "guo"), APPLE_SINGLE):
                t_type = time.monotonic()
                type_pinyin(driver, centers, pinyin)
                if stamps:
                    wd_calls_sec += time.monotonic() - t_type
                match, poll_stats = timing_guards.poll_with_timing(
                    lambda wanted=character: (
                        typing.labelled_candidate(driver, wanted)
                        if typing.is_composing(driver)
                        else None
                    ),
                    timeout=4.0,
                    ignored_exceptions=(StaleElementReferenceException,),
                )
                if match is None:
                    search_stats = typing.pick_from_pages_timed(driver, character)
                    modes.append("search")
                    if stamps:
                        negative_polls += int(poll_stats["negative_polls"])
                        product_wait_sec += float(poll_stats["negative_wait_sec"])
                        negative_polls += int(search_stats["negative_polls"])
                        product_wait_sec += float(search_stats["product_wait_sec"])
                        wd_calls_sec += float(search_stats["wd_calls_sec"])
                else:
                    t_tap = time.monotonic()
                    typing.tap_points(driver, [typing.center(match)], **CLEAN_TAP)
                    tap_sec = time.monotonic() - t_tap
                    modes.append("labelled-first-page")
                    if stamps:
                        negative_polls = int(poll_stats["negative_polls"])
                        product_wait_sec = float(poll_stats["negative_wait_sec"])
                        wd_calls_sec += float(poll_stats["winning_poll_sec"]) + tap_sec
                stamps.append(time.monotonic())
        current_committed += APPLE_RECOVERY
        typing.expect_commit(driver, current_committed)
        return timing_guards.evaluate_recovery_pair(
            pair=pair,
            gap_sec=stamps[1] - stamps[0],
            wd_calls_sec=wd_calls_sec,
            modes=modes,
            window_sec=typing.RECOVERY_WINDOW_SEC,
            negative_polls=negative_polls,
            product_wait_sec=product_wait_sec,
        )

    measured = timing_guards.retry_recovery_pair(
        run_pair_attempt,
        pair=pair,
        window_sec=typing.RECOVERY_WINDOW_SEC,
        on_retry=(reset_pair_1 if pair == 1 else None),
    )
    return {
        "pair": pair,
        "gap_seconds": measured["gap_seconds"],
        "wd_calls_seconds": measured["wd_calls_seconds"],
        "product_wait_seconds": measured["product_wait_seconds"],
        "within_window": True,
        "tap_mode": measured["tap_mode"],
        "attempts": measured["attempts"],
        "committed": current_committed,
    }


def key_centers(driver: WebDriver, letters: str) -> dict[str, tuple[int, int]]:
    return {
        letter: typing.center(typing.element(driver, f"{typing.KEY_PREFIX}{letter}"))
        for letter in set(letters)
    }


def field_value(driver: WebDriver, identifier: str) -> str:
    return typing.element(driver, identifier).get_attribute("value") or ""


def home_screen(driver: WebDriver, simulator: Simulator) -> None:
    """Bring back the home screen from the text editor or the gloss list."""

    def _go() -> None:
        typing.bring_to_front(driver, simulator.bundle_id)
        if typing.by_id(driver, typing.HOST_FIELD):
            typing.element(driver, "Cancel").click()
        for _ in range(4):
            if typing.by_id(driver, FULL_ACCESS_ID):
                return
            if typing.by_id(driver, GLOSS_ADD_ID):
                with wda_recovery.suppress_non_wda(WebDriverException):
                    driver.back()
            else:
                driver.execute_script("mobile: swipe", {"direction": "down"})
            time.sleep(1)
        typing.element(driver, FULL_ACCESS_ID)

    wda_recovery.run_with_wda_recovery(driver, "open home screen", _go)


def open_user_gloss(driver: WebDriver) -> None:
    if typing.FRAME_VISIBILITY:
        typing.element(driver, USER_GLOSS_ID).click()
        typing.element(driver, GLOSS_ADD_ID)
        return
    for _ in range(5):
        links = typing.by_id(driver, USER_GLOSS_ID)
        if links:
            links[0].click()
            break
        driver.execute_script("mobile: swipe", {"direction": "up"})
    typing.element(driver, GLOSS_ADD_ID)


def set_ascii_mode(driver: WebDriver, on: bool) -> None:
    wanted = ASCII_MODE_LABEL if on else CHINESE_MODE_LABEL
    key = typing.element(driver, LANG_KEY)
    if (key.get_attribute("label") or "") != wanted:
        typing.tap_points(driver, [typing.center(key)], **CLEAN_TAP)
    typing.wait(driver).until(
        lambda _: any(
            (item.get_attribute("label") or "") == wanted
            for item in typing.by_id(driver, LANG_KEY)
        ),
        message=f"TinyPY language key did not show {'English' if on else 'Chinese'}",
    )


def add_user_gloss(driver: WebDriver, simulator: Simulator, folder: Path) -> dict:
    """Add 苹果 -> "my apple" in the app, typing both fields with TinyPY itself."""
    open_user_gloss(driver)
    typing.element(driver, GLOSS_ADD_ID).click()
    typing.element(driver, GLOSS_WORD_ID).click()
    if not typing.select_tinypy(driver):
        typing.dump_step(driver, "gloss-editor-no-tinypy")
        pytest.fail("TinyPY did not come up in the gloss editor")
    typing.calibrate_keyboard(driver)
    centers = key_centers(driver, typing.APPLE_PINYIN + "my" + "apple")
    type_pinyin(driver, centers, typing.APPLE_PINYIN)
    typing.pick_from_pages(driver, typing.APPLE)
    typing.wait(driver).until(
        lambda _: field_value(driver, GLOSS_WORD_ID) == typing.APPLE,
        message="The word field did not receive the picked candidate",
    )
    typing.element(driver, GLOSS_TEXT_ID).click()
    set_ascii_mode(driver, True)
    type_pinyin(driver, centers, "my")
    space = typing.element(driver, SPACE_KEY)
    typing.tap_points(driver, [typing.center(space)], **CLEAN_TAP)
    type_pinyin(driver, centers, "apple")
    typing.wait(driver).until(
        lambda _: field_value(driver, GLOSS_TEXT_ID) == MY_APPLE,
        message=f"The gloss field did not read {MY_APPLE!r}",
    )
    set_ascii_mode(driver, False)
    typing.screenshot(simulator, folder, "09a-user-gloss-editor")
    typing.element(driver, GLOSS_SAVE_ID).click()
    row = typing.element(driver, f"{GLOSS_ROW_PREFIX}{typing.APPLE}")
    typing.screenshot(simulator, folder, "09b-user-gloss-list")
    return {"word": typing.APPLE, "gloss": MY_APPLE, "row": row.get_attribute("label")}


def delete_user_gloss(driver: WebDriver, simulator: Simulator, folder: Path) -> dict:
    open_user_gloss(driver)
    row_id = f"{GLOSS_ROW_PREFIX}{typing.APPLE}"
    typing.element(driver, row_id).click()
    typing.element(driver, GLOSS_DELETE_ID).click()
    typing.wait(driver).until(
        lambda _: (
            not typing.by_id(driver, row_id)
            and bool(typing.by_id(driver, GLOSS_ADD_ID))
        ),
        message=f"{typing.APPLE!r} is still in the gloss list",
    )
    typing.screenshot(simulator, folder, "10a-user-gloss-deleted")
    return {"word": typing.APPLE, "deleted": True}


def gloss_inbox(simulator: Simulator) -> Path:
    # simctl resolves the app's data container directly. The migration helper has to
    # scan metadata for the App Group and extension, which simctl cannot resolve.
    app_data = Path(
        simctl("get_app_container", simulator.udid, simulator.bundle_id, "data")
    )
    documents = app_data / "Documents"
    documents.mkdir(exist_ok=True)
    return documents / "user_english_gloss.tsv"


def import_inbox_glosses(driver: WebDriver, simulator: Simulator, folder: Path) -> dict:
    inbox = gloss_inbox(simulator)
    archive = inbox.with_suffix(".imported.tsv")
    lines = [
        f"{word}\t{reading}\t{gloss}" if reading else f"en\t{word}\t{gloss}"
        for word, reading, gloss in IMPORT_GLOSSES
    ]
    data = ("\n".join(lines) + "\n").encode("utf-8")
    inbox.write_bytes(data)

    open_user_gloss(driver)
    assert typing.element(driver, GLOSS_IMPORT_FILE_ID).is_enabled(), (
        "File import is disabled"
    )
    inbox_row = typing.element(driver, GLOSS_IMPORT_INBOX_ID)
    assert "发现 user_english_gloss.tsv（3 条）" in (
        inbox_row.get_attribute("label") or ""
    ), "The inbox row did not show 3 glosses"
    inbox_row.click()
    result = typing.element(driver, GLOSS_IMPORT_RESULT_ID).get_attribute("label") or ""
    counts = parse_gloss_import_result(result)
    assert counts is not None and (
        counts["imported"],
        counts["replaced"],
        counts["skipped"],
        counts["over_limit"],
        counts["limited"],
    ) == (3, 0, 0, 0, False), f"The import result counts were wrong: {result!r}"
    assert not inbox.exists() and archive.is_file(), (
        "The imported inbox file was not renamed"
    )
    assert archive.read_bytes() == data, "The archived TSV differs from the inbox file"
    typing.wait(driver).until(
        lambda _: not typing.by_id(driver, GLOSS_IMPORT_INBOX_ID),
        message="The imported file was offered again",
    )
    archive.unlink()
    for word, _, gloss in IMPORT_GLOSSES:
        row = typing.element(driver, f"{GLOSS_ROW_PREFIX}{word}")
        assert gloss in (row.get_attribute("label") or ""), (
            f"Missing imported gloss for {word}"
        )
    typing.screenshot(simulator, folder, "11a-user-gloss-import")
    return {
        "result": result,
        "result_counts": counts,
        "words": [word for word, _, _ in IMPORT_GLOSSES],
    }


def delete_imported_glosses(driver: WebDriver, simulator: Simulator) -> dict:
    home_screen(driver, simulator)
    open_user_gloss(driver)
    for word, reading, _ in IMPORT_GLOSSES:
        row_id = f"{GLOSS_ROW_PREFIX}{word}"
        typing.element(driver, row_id).click()
        if reading and reading != "*":
            assert field_value(driver, GLOSS_READING_ID) == reading.lower(), (
                f"The editor did not show the imported reading for {word}"
            )
        typing.element(driver, GLOSS_DELETE_ID).click()
        typing.wait(driver).until(
            lambda _, row_id=row_id: (
                bool(typing.by_id(driver, GLOSS_ADD_ID))
                and not typing.by_id(driver, row_id)
            ),
            message=f"{word} is still in the gloss list",
        )
    return {"deleted": [word for word, _, _ in IMPORT_GLOSSES]}


def restart_keyboard(driver: WebDriver, simulator: Simulator) -> dict:
    """Kill the keyboard process, then let iOS start it again for a fresh editor."""
    killed = None
    with suppress(AssertionError, ProcessLookupError):
        killed = simulator.keyboard_pid()
        typing.kill_keyboard(simulator)
    typing.open_editor(driver, simulator)
    typing.calibrate_keyboard(driver)
    return {"killed_pid": killed, "new_pid": keyboard_pid(driver, simulator)}


def expect_apple_gloss(
    driver: WebDriver,
    simulator: Simulator,
    folder: Path,
    expected: str,
    name: str,
) -> dict:
    centers = key_centers(driver, typing.APPLE_PINYIN)
    type_pinyin(driver, centers, typing.APPLE_PINYIN)

    def shown(_) -> bool:
        item = typing.candidate(driver, typing.APPLE)
        return item is not None and (item.get_attribute("value") or "") == expected

    with suppress(TimeoutException):
        typing.wait(driver, 30).until(shown)
    seen = candidate_snapshot(
        (item.get_attribute("label"), item.get_attribute("value"))
        for item in typing.candidates(driver)
    )
    (folder / f"{name}-candidates.json").write_text(
        json.dumps(
            {
                "typed_keys": typing.APPLE_PINYIN,
                "expected_gloss": expected,
                "candidates": seen,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    typing.screenshot(simulator, folder, name)
    gloss = candidate_gloss(seen, typing.APPLE)
    assert gloss == expected, {"expected_gloss": expected, "candidates": seen}
    return {"typed_keys": typing.APPLE_PINYIN, "gloss": gloss, "file": f"{name}.png"}


def test_full_access_lifecycle(
    session: tuple[Simulator, WebDriver], artifacts: Path
) -> None:
    simulator, driver = session
    folder = artifacts
    records: list[dict] = [
        {
            "name": "environment",
            "simulator_udid": simulator.udid,
            "runtime": simulator.runtime,
            "keyboard_bundle_id": simulator.extension_id,
        }
    ]
    save_lifecycle(folder, records)

    wda_recovery.run_with_wda_recovery(
        driver, "enable keyboard", lambda: typing.enable_keyboard(driver)
    )
    state = assertion(
        folder,
        records,
        "1-home-full-access-on",
        lambda: home_access_state(driver, simulator, True),
    )
    typing.screenshot(simulator, folder, "01-home-full-access-on")
    records.append(
        {
            "name": "01-home-full-access-on-screenshot",
            "file": "01-home-full-access-on.png",
            "state": state,
        }
    )
    save_lifecycle(folder, records)

    assertion(
        folder,
        records,
        "1-old-probe-phrase-left-untouched",
        lambda: expect_bare_probe_untouched(driver, simulator),
    )
    typing.open_editor(driver, simulator)
    typing.calibrate_keyboard(driver)
    centers = {
        letter: typing.center(typing.element(driver, f"{typing.KEY_PREFIX}{letter}"))
        for letter in set(
            typing.APPLE_PINYIN + HAN_PINYIN + LEARNED_PINYIN + LEARNED_PINYIN_ON
        )
    }
    typing.tap(open_delete_menu(driver, centers, typing.APPLE_PINYIN, typing.APPLE))
    assertion(
        folder,
        records,
        "2-apple-hidden-with-full-access-on",
        lambda: typing.expect_hidden_apple(driver, all_pages=True),
    )
    typing.clear_composition(driver, "")

    on_recovery = assertion(
        folder,
        records,
        "2-apple-first-recovery-pair-with-full-access-on",
        lambda: recover_apple_pair(driver, centers, "", 1, simulator=simulator),
    )
    type_pinyin(driver, centers, typing.APPLE_PINYIN)
    assertion(
        folder,
        records,
        "2-apple-still-hidden-after-first-recovery-pair",
        lambda: typing.expect_hidden_apple(driver, all_pages=True),
    )
    typing.clear_composition(driver, on_recovery["committed"])
    records.append({"name": "2-apple-first-recovery-pair", "detail": on_recovery})
    typing.screenshot(simulator, folder, "02a-on-first-recovery-pair")
    records.append(
        {
            "name": "02a-on-first-recovery-pair-screenshot",
            "file": "02a-on-first-recovery-pair.png",
        }
    )
    save_lifecycle(folder, records)
    pid_on = keyboard_pid(driver, simulator)
    records.append({"name": "2-keyboard-pid-full-access-on", "pid": pid_on})
    save_lifecycle(folder, records)
    typing.screenshot(simulator, folder, "02-apple-hidden-full-access-on")

    switch_result = set_full_access(driver, False)
    records.append({"name": "3-settings-full-access-off", "result": switch_result})
    save_lifecycle(folder, records)
    state = assertion(
        folder,
        records,
        "3-home-full-access-off",
        lambda: home_access_state(driver, simulator, False),
    )
    typing.screenshot(simulator, folder, "03-home-full-access-off")
    records.append(
        {
            "name": "03-home-full-access-off-screenshot",
            "file": "03-home-full-access-off.png",
            "state": state,
        }
    )
    save_lifecycle(folder, records)

    typing.open_editor(driver, simulator)
    typing.calibrate_keyboard(driver)
    centers = {
        letter: typing.center(typing.element(driver, f"{typing.KEY_PREFIX}{letter}"))
        for letter in set(typing.APPLE_PINYIN + HAN_PINYIN)
    }
    pid_off = keyboard_pid(driver, simulator)
    records.append(
        {
            "name": "3-keyboard-pid-full-access-off",
            "pid": pid_off,
            "changed_from_on": pid_off != pid_on,
        }
    )
    save_lifecycle(folder, records)

    type_pinyin(driver, centers, typing.APPLE_PINYIN)
    assertion(
        folder,
        records,
        "4-apple-still-hidden-with-full-access-off",
        lambda: typing.expect_hidden_apple(driver, all_pages=True),
    )
    typing.clear_composition(driver, "")
    off_recovery = assertion(
        folder,
        records,
        "4-apple-second-recovery-pair-with-full-access-off",
        lambda: recover_apple_pair(driver, centers, "", 2, simulator=simulator),
    )
    type_pinyin(driver, centers, typing.APPLE_PINYIN)
    apple = typing.wait(driver, 8).until(
        lambda _: typing.candidate(driver, typing.APPLE),
        message=f"Expected {typing.APPLE!r} after split recovery pair",
    )
    first_page = assertion(
        folder,
        records,
        "4-apple-first-page-after-split-recovery",
        lambda: require_first_candidate(driver, typing.APPLE),
    )
    typing.tap(apple)
    typing.expect_commit(driver, APPLE_RECOVERY + typing.APPLE)
    records.append(
        {
            "name": "4-apple-recovered",
            "detail": off_recovery,
            "first_page": first_page,
        }
    )
    save_lifecycle(folder, records)

    learned_off = assertion(
        folder,
        records,
        "4-learned-pingguo-ranked-up-with-full-access-off",
        lambda: teach_and_require_rank(driver, centers, LEARNED_PINYIN, LEARNED_WORD),
    )
    typing.screenshot(simulator, folder, "04a-learned-off")
    records.append(
        {"name": "04a-learned-off-screenshot", "file": "04a-learned-off.png"}
    )
    clear_editor(driver)
    records.append({"name": "4-learned-pingguo", "detail": learned_off})
    save_lifecycle(folder, records)

    typing.tap(open_delete_menu(driver, centers, HAN_PINYIN, HAN_WORD))
    assertion(
        folder,
        records,
        "4-hanyu-hidden-with-full-access-off",
        lambda: expect_hidden(driver, HAN_WORD),
    )
    typing.screenshot(simulator, folder, "04-off-recovered-apple-hidden-hanyu")

    switch_result = set_full_access(driver, True)
    records.append({"name": "5-settings-full-access-on", "result": switch_result})
    save_lifecycle(folder, records)
    state = assertion(
        folder,
        records,
        "5-home-full-access-on-again",
        lambda: home_access_state(driver, simulator, True),
    )
    typing.screenshot(simulator, folder, "05-home-full-access-on-again")
    records.append(
        {
            "name": "05-home-full-access-on-again-screenshot",
            "file": "05-home-full-access-on-again.png",
            "state": state,
        }
    )
    save_lifecycle(folder, records)

    typing.open_editor(driver, simulator)
    typing.calibrate_keyboard(driver)
    centers = {
        letter: typing.center(typing.element(driver, f"{typing.KEY_PREFIX}{letter}"))
        for letter in set(
            typing.APPLE_PINYIN + HAN_PINYIN + LEARNED_PINYIN + LEARNED_PINYIN_ON
        )
    }
    assertion(
        folder,
        records,
        "6-learned-pingguo-survives-full-access-on",
        lambda: require_candidate_rank(driver, centers, LEARNED_PINYIN, LEARNED_WORD),
    )
    typing.screenshot(simulator, folder, "06a-learned-on")
    records.append({"name": "06a-learned-on-screenshot", "file": "06a-learned-on.png"})
    typing.clear_composition(driver, "")
    learned_on_teach = assertion(
        folder,
        records,
        "6-learned-shijian-ranked-up-with-full-access-on",
        lambda: teach_and_require_rank(
            driver, centers, LEARNED_PINYIN_ON, LEARNED_WORD_ON
        ),
    )
    typing.screenshot(simulator, folder, "06b-learned-on-teach")
    records.append(
        {
            "name": "06b-learned-on-teach-screenshot",
            "file": "06b-learned-on-teach.png",
        }
    )
    clear_editor(driver)
    records.append({"name": "6-learned-shijian", "detail": learned_on_teach})
    save_lifecycle(folder, records)

    switch_result = set_full_access(driver, False)
    records.append({"name": "7-settings-full-access-off", "result": switch_result})
    save_lifecycle(folder, records)
    state = assertion(
        folder,
        records,
        "7-home-full-access-off",
        lambda: home_access_state(driver, simulator, False),
    )
    typing.screenshot(simulator, folder, "07-home-full-access-off")
    records.append(
        {
            "name": "07-home-full-access-off-screenshot",
            "file": "07-home-full-access-off.png",
            "state": state,
        }
    )
    save_lifecycle(folder, records)

    typing.open_editor(driver, simulator)
    typing.calibrate_keyboard(driver)
    centers = {
        letter: typing.center(typing.element(driver, f"{typing.KEY_PREFIX}{letter}"))
        for letter in set(
            typing.APPLE_PINYIN + HAN_PINYIN + LEARNED_PINYIN + LEARNED_PINYIN_ON
        )
    }
    assertion(
        folder,
        records,
        "7-learned-shijian-survives-full-access-off",
        lambda: require_candidate_rank(
            driver, centers, LEARNED_PINYIN_ON, LEARNED_WORD_ON
        ),
    )
    typing.screenshot(simulator, folder, "07-learned-off")
    records.append({"name": "07-learned-off-screenshot", "file": "07-learned-off.png"})
    typing.clear_composition(driver, "")
    save_lifecycle(folder, records)

    switch_result = set_full_access(driver, True)
    records.append({"name": "8-settings-full-access-on", "result": switch_result})
    save_lifecycle(folder, records)
    state = assertion(
        folder,
        records,
        "8-home-full-access-on",
        lambda: home_access_state(driver, simulator, True),
    )
    typing.screenshot(simulator, folder, "08-home-full-access-on")
    records.append(
        {
            "name": "08-home-full-access-on-screenshot",
            "file": "08-home-full-access-on.png",
            "state": state,
        }
    )
    save_lifecycle(folder, records)

    typing.open_editor(driver, simulator)
    typing.calibrate_keyboard(driver)
    centers = {
        letter: typing.center(typing.element(driver, f"{typing.KEY_PREFIX}{letter}"))
        for letter in set(
            typing.APPLE_PINYIN + HAN_PINYIN + LEARNED_PINYIN + LEARNED_PINYIN_ON
        )
    }
    type_pinyin(driver, centers, typing.APPLE_PINYIN)
    assertion(
        folder,
        records,
        "6-apple-present-after-full-access-returns",
        lambda: (
            typing.wait(driver, 30)
            .until(lambda _: typing.candidate(driver, typing.APPLE))
            .get_attribute("label")
        ),
    )
    typing.clear_composition(driver, "")
    type_pinyin(driver, centers, HAN_PINYIN)
    assertion(
        folder,
        records,
        "6-hanyu-still-hidden-after-full-access-returns",
        lambda: expect_hidden(driver, HAN_WORD),
    )
    typing.screenshot(simulator, folder, "06-final-editor-state")
    records.append(
        {
            "name": "06-final-editor-state-screenshot",
            "file": "06-final-editor-state.png",
        }
    )
    save_lifecycle(folder, records)

    # Personal gloss override with Full Access on: added in the app, read by a
    # restarted keyboard, and gone again once deleted.
    home_screen(driver, simulator)
    assertion(
        folder,
        records,
        "9-home-full-access-on-before-gloss-edit",
        lambda: home_access_state(driver, simulator, True),
    )
    assertion(
        folder,
        records,
        "9-user-gloss-added-in-app",
        lambda: add_user_gloss(driver, simulator, folder),
    )
    records.append(
        {
            "name": "9-keyboard-restarted-after-add",
            **restart_keyboard(driver, simulator),
        }
    )
    save_lifecycle(folder, records)
    assertion(
        folder,
        records,
        "9-pingguo-shows-user-gloss",
        lambda: expect_apple_gloss(
            driver, simulator, folder, MY_APPLE, "09c-user-gloss-candidates"
        ),
    )
    typing.clear_composition(driver, "")

    home_screen(driver, simulator)
    assertion(
        folder,
        records,
        "10-home-full-access-on-before-gloss-delete",
        lambda: home_access_state(driver, simulator, True),
    )
    assertion(
        folder,
        records,
        "10-user-gloss-deleted-in-app",
        lambda: delete_user_gloss(driver, simulator, folder),
    )
    records.append(
        {
            "name": "10-keyboard-restarted-after-delete",
            **restart_keyboard(driver, simulator),
        }
    )
    save_lifecycle(folder, records)
    assertion(
        folder,
        records,
        "10-pingguo-shows-builtin-gloss-again",
        lambda: expect_apple_gloss(
            driver,
            simulator,
            folder,
            BUILTIN_APPLE_GLOSS,
            "10b-builtin-gloss-candidates",
        ),
    )
    typing.clear_composition(driver, "")

    home_screen(driver, simulator)
    assertion(
        folder,
        records,
        "11-gloss-inbox-imported-in-app",
        lambda: import_inbox_glosses(driver, simulator, folder),
    )
    assertion(
        folder,
        records,
        "11-keyboard-restarted-after-import",
        lambda: restart_keyboard(driver, simulator),
    )

    def expect_imported_gloss() -> dict:
        try:
            return expect_apple_gloss(
                driver,
                simulator,
                folder,
                IMPORT_GLOSSES[0][2],
                "11b-imported-gloss-candidates",
            )
        except AssertionError:
            raise AssertionError("苹果 did not show the imported gloss") from None

    assertion(folder, records, "11-pingguo-shows-imported-gloss", expect_imported_gloss)
    typing.clear_composition(driver, "")
    assertion(
        folder,
        records,
        "11-imported-glosses-deleted",
        lambda: delete_imported_glosses(driver, simulator),
    )
