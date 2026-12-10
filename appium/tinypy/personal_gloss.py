"""Measure the keyboard with a populated personal gloss table imported by TinyPY."""

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import pytest
from appium.webdriver.common.appiumby import AppiumBy
from appium.webdriver.webdriver import WebDriver
from selenium.common.exceptions import WebDriverException

from tinypy import test_full_access as access
from tinypy import test_typing as typing
from tinypy.simulator import Simulator, memory_sample


def generated_table(rows: int, marker: str) -> bytes:
    # The larger file replaces the first file's entries and adds new ones. Both
    # import directions are exercised and the resulting rows remain below 1 MiB.
    lines = [f"{typing.APPLE}\t*\t{marker}"]
    for index in range(1, rows):
        if index % 2:
            lines.append(f"en\tTinyPY{index:05d}\t样本{index:05d}")
        else:
            word = f"词{chr(0x4E00 + index // 100)}{chr(0x4E00 + index % 100)}"
            lines.append(f"{word}\t*\tsample {index:05d}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def read_table(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""


def import_table(
    driver: WebDriver, simulator: Simulator, data: bytes, record: dict
) -> None:
    inbox = access.gloss_inbox(simulator)
    table = simulator.app_group() / "data/rime" / inbox.name
    before = read_table(table)
    record["input_bytes"] = len(data)

    def message() -> str:
        items = typing.by_id(driver, access.GLOSS_IMPORT_RESULT_ID) or typing.visible(
            driver,
            AppiumBy.IOS_PREDICATE,
            'type == "XCUIElementTypeStaticText" AND '
            '(label CONTAINS "不能超过" OR label BEGINSWITH "读不到" '
            'OR label BEGINSWITH "没存好")',
        )
        return (items[0].get_attribute("label") or "") if items else ""

    shown = ""
    offered = False
    try:
        access.home_screen(driver, simulator)
        access.home_access_state(driver, simulator, expected=True)
        inbox.write_bytes(data)
        access.open_user_gloss(driver)
        ready = typing.wait(driver, 30).until(
            lambda _: typing.by_id(driver, access.GLOSS_IMPORT_INBOX_ID) or message(),
            message="TinyPY did not offer the generated TSV or show an import error",
        )
        if isinstance(ready, str):
            shown = ready
        else:
            row = ready[0]
            offered = True
            record["inbox_label"] = row.get_attribute("label")
            assert row.is_enabled(), "TinyPY inbox import was disabled"
            row.click()
            shown = typing.wait(driver, 30).until(
                lambda _: message(), message="TinyPY did not show the import outcome"
            )
    except (
        AssertionError,
        OSError,
        WebDriverException,
        pytest.fail.Exception,
    ) as error:
        record["error"] = f"{type(error).__name__}: {error}"

    after = read_table(table)
    archived = (
        not inbox.exists() and read_table(inbox.with_suffix(".imported.tsv")) == data
    )
    requested = set(data.splitlines())
    stored = after.splitlines()
    matched = len(requested.intersection(stored))
    if matched == len(requested):
        result = "accepted"
    elif before != after or archived:
        result = "truncated"
    elif shown:
        result = "refused"
    else:
        result = "unverified"
    record.update(
        status=result,
        app_message=shown or None,
        inbox_offered=offered,
        inbox_archived=archived,
        previous_table_rows=len(before.splitlines()),
        stored_rows=len(stored),
        stored_bytes=len(after),
        matching_requested_rows=matched,
    )

    if typing.by_id(driver, access.GLOSS_ADD_ID):
        typing.element(driver, "BackButton").click()


def measure_trial(
    driver: WebDriver,
    simulator: Simulator,
    artifacts: Path,
    record: dict,
    save_memory: Callable[[], None],
    profile: dict,
) -> None:
    rows = record["requested_rows"]
    marker = f"t3 apple {rows // 1_000}k"
    import_record = record["import"] = {"status": "unverified"}
    record.update(cold=None, start=None, end=None, completed_inputs=[])
    save_memory()
    try:
        import_table(driver, simulator, generated_table(rows, marker), import_record)
    except (Exception, pytest.fail.Exception) as error:  # noqa: BLE001
        import_record["error"] = f"{type(error).__name__}: {error}"
    save_memory()

    def measure(phase: str) -> None:
        name = f"populated-gloss-{rows}-{phase}"
        record[phase] = memory_sample(lambda: simulator.memory(artifacts, name), name)
        save_memory()

    committed = ""
    try:
        killed = None
        with suppress(AssertionError, ProcessLookupError):
            killed = typing.kill_keyboard(simulator)
        record["killed_pid"] = killed
        typing.open_editor(driver, simulator)
        record["new_pid"] = typing.wait_for_keyboard_pid(
            driver, simulator, previous=killed
        )
        measure("cold")
        typing.calibrate_keyboard(driver, save_origin=False)
        letters = set("".join((typing.APPLE_PINYIN, *typing.WORKLOAD)))
        centers = {
            letter: typing.center(
                typing.element(driver, f"{typing.KEY_PREFIX}{letter}")
            )
            for letter in sorted(letters)
        }

        def enter(pinyin: str) -> None:
            typing.tap_points(driver, [centers[letter] for letter in pinyin], **profile)

        typing.type_checked(driver, typing.APPLE_PINYIN, "", enter)
        apple = typing.wait(driver).until(
            lambda _: typing.candidate(driver, typing.APPLE)
        )
        gloss = apple.get_attribute("value") or ""
        record.update(
            apple_gloss=gloss, expected_apple_gloss=marker, marker_seen=gloss == marker
        )
        typing.clear_composition(driver, "")
        measure("start")

        # Use every input from the baseline sequence once per table. Two more
        # 300-Han loops would exceed the typing job's time budget on free runners.
        for pinyin in typing.WORKLOAD:
            typing.type_checked(driver, pinyin, committed, enter)
            top = typing.first_candidate(driver)
            text = top.get_attribute("label") or ""
            assert typing.HAN.search(text), (
                f"Expected a Chinese candidate for {pinyin!r}: {text!r}"
            )
            typing.tap(top)
            committed += text
            typing.expect_commit(driver, committed)
            record["completed_inputs"].append(pinyin)
        measure("end")
    except (Exception, pytest.fail.Exception) as error:  # noqa: BLE001
        record["measurement_error"] = f"{type(error).__name__}: {error}"
    finally:
        record["committed_han"] = len(typing.HAN.findall(committed))
        pids = {
            sample["pid"]
            for phase in ("cold", "start", "end")
            if (sample := record[phase]) and "pid" in sample
        }
        if record.get("new_pid") is not None:
            pids.add(record["new_pid"])
        record["process_restarted"] = len(pids) > 1 if pids else None
        save_memory()
