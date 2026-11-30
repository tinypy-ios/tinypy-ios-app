import json
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from functools import partial
from pathlib import Path
from xml.etree import ElementTree

import pytest
from selenium.common.exceptions import TimeoutException, WebDriverException

from tinypy import test_typing as typing
from tinypy.screen_geometry import (
    LETTERS,
    NUMBERS,
    SYMBOLS,
    extension_offset,
    frame,
    keyboard_viewport,
    named,
    native_key,
    shown,
)
from tinypy.simulator import DEVICE_NAME, Simulator, simctl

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
LANG, SPACE, NUM, SYM, ABC = (
    f"{KEY}{suffix}" for suffix in ("Lang", "Space", "123", "Symbols", "Pinyin")
)


class ScreenRun:
    def __init__(self, simulator: Simulator, driver, folder: Path):
        self.simulator = simulator
        self.driver = driver
        self.folder = folder
        self.destination = folder / "setup"
        self.profile = typing.TAP_PROFILES[0][1:]

    def save(self, relative: str) -> None:
        target = self.destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        errors = []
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

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        try:
            yield
            self.save(name)
        except STEP_ERRORS as error:
            try:
                self.save(f"steps/{name.removeprefix('steps/')}-failed")
            except (AssertionError, OSError) as evidence_error:
                error.add_note(str(evidence_error))
            error.add_note(f"{self.destination.name}: {name}")
            raise

    def source(self) -> ElementTree.Element:
        return ElementTree.fromstring(self.driver.page_source)

    def until(self, condition, message: str, seconds: float = 20):
        return typing.wait(self.driver, seconds).until(condition, message=message)

    def tap(self, identifier: str) -> None:
        typing.tap(typing.element(self.driver, identifier))

    def type_pinyin(self, text: str) -> None:
        hold, gap, single = self.profile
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

    def open_tiny(self) -> None:
        if typing.by_id(self.driver, typing.HOST_FIELD):
            typing.element(self.driver, "Cancel").click()
            self.until(
                lambda driver: not typing.by_id(driver, typing.HOST_FIELD),
                "Editor did not close",
            )
        typing.open_editor(self.driver, self.simulator)
        typing.calibrate_keyboard(self.driver)
        typing.expect_commit(self.driver, "")

    def add_apple(self) -> None:
        driver = self.driver
        with self.step("steps/apple-add-list"):
            typing.element(driver, "BackButton").click()
            typing.settings_cell(driver, "Add New Keyboard", "AddNewKeyboard").click()
        with self.step("steps/apple-simplified-chinese"):
            typing.settings_cell(driver, "Chinese, Simplified", "zh_Hans").click()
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

    def home(self) -> None:
        driver = self.driver
        if typing.by_id(driver, typing.HOST_FIELD):
            typing.element(driver, "Cancel").click()
        driver.activate_app(self.simulator.bundle_id)
        driver.update_settings({"defaultActiveApplication": self.simulator.bundle_id})
        typing.element(driver, "Global Config", seconds=60)
        typing.element(driver, "About")
        self.until(
            lambda _: self.main_visible(),
            "Missing visible TinyPY navigation title, or editor is still visible",
        )

    def main_visible(self) -> bool:
        return any(
            shown(node) and named(node, "TinyPY")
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
            globe = typing.element(self.driver, typing.NEXT_KEYBOARD)
            rect = globe.rect
            self.driver.execute_script(
                "mobile: touchAndHold",
                {
                    "x": round(rect["x"] + rect["width"] / 2),
                    "y": round(rect["y"] + rect["height"] / 2),
                    "duration": 1.2,
                },
            )
            time.sleep(1)
            self.save("steps/apple-globe-menu-open")
            wanted = None
            for node in self.source().iter():
                label = (node.get("label") or node.get("name") or "").casefold()
                if node.get("visible") != "true" or "tinypy" in label:
                    continue
                if any(alias in label for alias in ("pinyin", "拼音", "简体")):
                    wanted = node
                    break
            if wanted is None:
                return False
            point = (
                round(int(wanted.get("x")) + int(wanted.get("width")) / 2),
                round(int(wanted.get("y")) + int(wanted.get("height")) / 2),
            )
            typing.tap_points(self.driver, [point], hold=0.09, gap=0.2, single=True)
            self.require_native("q")
            self.require_native("p")
            return True

    def apple_letters(self) -> None:
        with suppress(Exception):
            if self.apple_from_menu():
                return
        targets = []
        for attempt in range(1, 6):
            with self.step(f"steps/apple-switch-{attempt}"):
                globe = typing.element(self.driver, typing.NEXT_KEYBOARD)
                target = globe.get_attribute("value") or ""
                targets.append(target)
                rect = globe.rect
                point = (
                    round(rect["x"] + rect["width"] / 2),
                    round(rect["y"] + rect["height"] / 2),
                )
                typing.tap_points(self.driver, [point], hold=0.09, gap=0.2, single=True)
                self.until(
                    lambda driver, previous=target: any(
                        (item.get_attribute("value") or "") != previous
                        for item in typing.by_id(driver, typing.NEXT_KEYBOARD)
                    ),
                    f"{typing.NEXT_KEYBOARD!r} did not advance from {target!r}",
                    seconds=8,
                )
                name = target.casefold()
                if "tinypy" not in name and any(
                    alias in name for alias in ("pinyin", "simplified", "拼音", "简体")
                ):
                    self.require_native("q")
                    self.require_native("p")
                    return
        pytest.fail(
            f"No native Simplified Pinyin destination on {typing.NEXT_KEYBOARD!r}; values: {targets!r}"
        )

    def require_native(self, *aliases: str) -> ElementTree.Element:
        return self.until(
            lambda _: native_key(self.source(), *aliases),
            f"Missing unique visible native keyboard key {aliases!r}",
            seconds=75,
        )

    def tap_native(self, *aliases: str) -> None:
        bounds = frame(self.require_native(*aliases))
        assert bounds is not None
        horizontal, vertical, width, height = bounds
        hold, gap, _ = self.profile
        typing.tap_points(
            self.driver,
            [(round(horizontal + width / 2), round(vertical + height / 2))],
            hold=hold,
            gap=max(gap, 0.2),
            single=True,
        )

    def native_has_apple(self) -> bool:
        source = self.source()
        _, _, top = keyboard_viewport(source, "apple")
        return any(
            shown(node) and named(node, typing.APPLE) and int(node.get("y", "0")) >= top
            for node in source.iter()
        )

    def capture_apple(self) -> None:
        with self.step("apple-idle"):
            self.open_tiny()
            self.apple_letters()
            assert typing.editor_value(self.driver) == "", (
                "Apple idle editor is not empty"
            )
        with self.step("apple-123"):
            self.tap_native(*NUMBERS)
            self.require_native("1")
            self.require_native("0")
        with self.step("apple-symbols"):
            self.tap_native(*SYMBOLS)
            self.until(
                lambda _: native_key(self.source(), "1", "q") is None,
                "Apple keyboard still exposes letters or numeric keys after tapping the symbols toggle",
            )
            self.require_native("[", "［", "【", "{", "｛", "#", "%")
        with self.step("apple-composing"):
            self.tap_native(*LETTERS)
            for letter in PINYIN:
                self.tap_native(letter)
            self.until(
                lambda _: self.native_has_apple(),
                "Missing visible 苹果 in the native Pinyin candidate strip for pingguo",
            )

    def capture_tiny(self, *, delete: bool) -> None:
        driver = self.driver
        with self.step("tinypy-idle"):
            self.open_tiny()
            if typing.element(driver, LANG).get_attribute("label") == "英":
                self.tap(LANG)
            self.legends("中", "拼")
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
        with self.step("tinypy-composing"):
            self.type_pinyin(PINYIN)
            self.until(
                lambda _: self.gloss_visible(),
                "Missing 苹果 with the apple gloss in the TinyPY candidate strip",
                seconds=60,
            )
        with self.step("tinypy-expanded"):
            self.tap(typing.EXPAND)
            typing.element(driver, typing.NEXT_PAGE)
            typing.first_candidate(driver)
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
            apple = self.until(
                lambda current: typing.candidate(current, typing.APPLE),
                "Missing 苹果 before long press",
            )
            horizontal, vertical = typing.center(apple)
            driver.execute_script(
                "mobile: touchAndHold",
                {"x": horizontal, "y": vertical, "duration": 0.9},
            )
            typing.element(driver, typing.DELETE_WORD_LABEL)
        if delete:
            self.check_delete()

    def gloss_visible(self) -> bool:
        match = typing.candidate(self.driver, typing.APPLE)
        return (
            match is not None
            and "apple" in (match.get_attribute("value") or "").casefold()
        )

    def check_delete(self) -> None:
        driver = self.driver
        with self.step("steps/tinypy-after-delete"):
            self.tap(typing.DELETE_WORD_LABEL)
            self.until(
                lambda _: (
                    not typing.by_id(driver, typing.DELETE_WORD_LABEL)
                    and typing.is_composing(driver)
                    and typing.candidate(driver, typing.APPLE) is None
                ),
                "After 删词 the menu remained open, composing ended, or 苹果 stayed in the strip",
            )
            first = typing.first_candidate(driver).get_attribute("label")
            assert first and first != typing.APPLE, (
                f"Invalid first candidate after 删词: {first!r}"
            )
        with self.step("steps/tinypy-space-after-delete"):
            self.tap(SPACE)
            typing.expect_commit(driver, first)

    def legends(self, language: str, space: str) -> None:
        for identifier, expected in ((LANG, language), (SPACE, space)):
            self.until(
                lambda driver, key_id=identifier, label=expected: any(
                    key.get_attribute("label") == label
                    for key in typing.by_id(driver, key_id)
                ),
                f"{identifier} did not show label {expected!r}",
            )

    def english_and_punctuation(self) -> None:
        driver = self.driver
        with self.step("tinypy-english"):
            self.open_tiny()
            self.legends("中", "拼")
            self.tap(LANG)
            self.legends("英", "EN")
            self.type_pinyin("ping")
            typing.expect_commit(driver, "ping")
            assert not typing.candidates(driver), (
                "English mode still shows Chinese candidates"
            )
        with self.step("steps/tinypy-chinese-restored"):
            self.tap(LANG)
            self.legends("中", "拼")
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


def test_screens(session: tuple[Simulator, typing.WebDriver], artifacts: Path) -> None:
    simulator, driver = session
    run = ScreenRun(simulator, driver, artifacts)
    with run.step("steps/tinypy-enabled"):
        typing.enable_keyboard(driver)
    failures = []

    def attempt(action) -> bool:
        try:
            action()
        except STEP_ERRORS as error:
            failures.append("; ".join([str(error), *getattr(error, "__notes__", [])]))
            return False
        return True

    apple_enabled = attempt(run.add_apple)
    ready = False
    for appearance in ("light", "dark"):
        run.destination = artifacts / DEVICE_NAME / appearance
        with run.step("tinypy-app"):
            actual = ""
            for _ in range(4):
                # simctl hangs now and then on the CI runner.
                with suppress(RuntimeError, subprocess.TimeoutExpired):
                    simctl("ui", simulator.udid, "appearance", appearance, timeout=30)
                    actual = simctl("ui", simulator.udid, "appearance", timeout=30)
                    break
                time.sleep(5)
            assert actual.casefold().rstrip(".").split()[-1:] == [appearance], (
                f"Simulator did not enter {appearance} appearance: {actual!r}"
            )
            run.home()
        if not ready:
            with run.step("steps/typing-calibration-editor"):
                run.open_tiny()
            ready = attempt(run.calibrate_typing)
        if apple_enabled:
            attempt(run.capture_apple)
        attempt(partial(run.capture_tiny, delete=appearance == "dark"))
        attempt(run.english_and_punctuation)
    assert not failures, "Screen scenario failures:\n" + "\n".join(failures)
