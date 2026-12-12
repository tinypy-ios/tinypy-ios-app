"""Measure the keyboard with a populated personal gloss table imported by TinyPY."""

from collections.abc import Callable
from contextlib import suppress
from itertools import cycle
from pathlib import Path

import pytest
from appium.webdriver.common.appiumby import AppiumBy
from appium.webdriver.webdriver import WebDriver
from selenium.common.exceptions import WebDriverException

from tinypy import test_full_access as access
from tinypy import test_typing as typing
from tinypy.lifecycle_helpers import parse_gloss_import_result
from tinypy.simulator import Simulator, expect_within_budget, has_sample, memory_sample

LARGE_TABLE_ROWS = 20_000
INDEX_NAME = "user_english_gloss.idx"
INDEX_HEADER = b"# TinyPY-Gloss-v1 "
LARGE_TABLE_MARKERS = {
    1: ("苹果", "pingguo", "t4 row one"),
    10_000: ("中国", "zhongguo", "t4 row ten"),
    20_000: ("你好", "nihao", "t4 row last"),
}


def generated_table(rows: int, marker: str) -> bytes:
    # The larger file replaces the first file's entries and adds new ones. Both
    # import directions are exercised and the resulting rows remain below 1 MiB.
    large = rows == LARGE_TABLE_ROWS
    lines = []
    for row in range(1, rows + 1):
        index = row - 1
        if large and row in LARGE_TABLE_MARKERS:
            word, _, gloss = LARGE_TABLE_MARKERS[row]
            line = f"{word}\t*\t{gloss}"
        elif row == 1:
            line = f"{typing.APPLE}\t*\t{marker}"
        elif index % 2:
            line = f"en\tTinyPY{index:05d}\t样本{index:05d}"
        else:
            word = f"词{chr(0x4E00 + index // 100)}{chr(0x4E00 + index % 100)}"
            line = f"{word}\t*\tsample {index:05d}"
        if large and row not in LARGE_TABLE_MARKERS:
            line += "x" * (51 - len(line.encode("utf-8")))
        lines.append(line)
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
            '(label CONTAINS "不能超过" OR label CONTAINS "超出上限" '
            'OR label BEGINSWITH "读不到" OR label BEGINSWITH "没存好")',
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
    stored = [line for line in after.splitlines() if not line.startswith(b"#")]
    matched = len(requested.intersection(stored))
    if matched == len(requested):
        result = "accepted"
    elif before != after or archived:
        result = "truncated"
    elif shown:
        result = "refused"
    else:
        result = "unverified"
    parsed_message = parse_gloss_import_result(shown)
    record.update(
        status=result,
        app_message=shown or None,
        app_message_counts=parsed_message,
        inbox_offered=offered,
        inbox_archived=archived,
        previous_table_rows=sum(
            not line.startswith(b"#") for line in before.splitlines()
        ),
        stored_rows=len(stored),
        stored_bytes=len(after),
        matching_requested_rows=matched,
    )
    with suppress(FileNotFoundError):
        index = table.with_name(INDEX_NAME)
        with index.open("rb") as file:
            generation = file.readline(128).rstrip(b"\r\n")
        header = after.partition(b"\n")[0]
        record.update(
            index_bytes=index.stat().st_size,
            index_matches_source=header.startswith(INDEX_HEADER)
            and header == generation,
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
    large = rows == LARGE_TABLE_ROWS
    marker = f"t3 apple {rows // 1_000}k"
    lookups = (
        LARGE_TABLE_MARKERS
        if large
        else {1: (typing.APPLE, typing.APPLE_PINYIN, marker)}
    )
    record["lookups"] = []
    import_record = record["import"] = {"status": "unverified"}
    record.update(cold=None, start=None, end=None, completed_inputs=[])
    save_memory()
    try:
        data = generated_table(rows, marker)
        if large:
            assert 0.95 * 1024**2 <= len(data) <= 1024**2, len(data)
        import_table(driver, simulator, data, import_record)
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
        if large:
            assert import_record["status"] == "accepted", import_record
            assert import_record["stored_rows"] == rows, import_record
            assert import_record["inbox_archived"], import_record
            assert import_record.get("index_matches_source"), import_record
            counts = import_record.get("app_message_counts")
            assert counts is not None and counts["imported"] == rows, import_record
            assert not counts["limited"] and counts["over_limit"] == 0, import_record
            assert killed is not None, "The populated-gloss run must replace a live PID"
        typing.open_editor(driver, simulator)
        record["new_pid"] = typing.wait_for_keyboard_pid(
            driver, simulator, previous=killed
        )
        measure("cold")
        typing.calibrate_keyboard(driver, save_origin=False)
        letters = set(
            "".join((*typing.WORKLOAD, *(pinyin for _, pinyin, _ in lookups.values())))
        )
        centers = {
            letter: typing.center(
                typing.element(driver, f"{typing.KEY_PREFIX}{letter}")
            )
            for letter in sorted(letters)
        }

        def enter(pinyin: str) -> None:
            typing.tap_points(driver, [centers[letter] for letter in pinyin], **profile)

        for row, (word, pinyin, expected) in lookups.items():
            lookup = {
                "source_row": row,
                "word": word,
                "pinyin": pinyin,
                "expected": expected,
            }
            record["lookups"].append(lookup)
            save_memory()
            typing.type_checked(driver, pinyin, "", enter)
            item = typing.wait(driver).until(
                lambda _, target=word: typing.labelled_candidate(driver, target)
            )
            gloss = item.get_attribute("value") or ""
            lookup["observed"] = gloss
            if row == 1:
                record.update(
                    apple_gloss=gloss,
                    expected_apple_gloss=expected,
                    marker_seen=gloss == expected,
                )
            if large:
                name = f"populated-gloss-{rows}-row-{row}"
                typing.screenshot(simulator, artifacts, name)
                lookup["screenshot"] = f"{name}.png"
                assert (artifacts / lookup["screenshot"]).is_file(), lookup
                assert gloss == expected, lookup
            typing.clear_composition(driver, "", pinyin)
        measure("start")

        han_count = 0
        for pinyin in cycle(typing.WORKLOAD) if large else typing.WORKLOAD:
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
            han_count += len(typing.HAN.findall(text))
            if large:
                for milestone in (100, 200):
                    phase = f"after_{milestone}_han"
                    if han_count >= milestone and phase not in record:
                        measure(phase)
                if han_count >= typing.MIN_HAN:
                    break
        measure("end")
        if large:
            name = f"populated-gloss-{rows}-after-300-hanzi"
            typing.screenshot(simulator, artifacts, name)
            assert (artifacts / f"{name}.png").is_file(), f"Missing {name}.png"
            record["workload_screenshot"] = f"{name}.png"
    except (Exception, pytest.fail.Exception) as error:  # noqa: BLE001
        record["measurement_error"] = f"{type(error).__name__}: {error}"
    finally:
        record["committed_han"] = len(typing.HAN.findall(committed))
        phases = ("cold", "start", "end")
        if large:
            phases += ("after_100_han", "after_200_han")
        pids = {
            sample["pid"] for phase in phases if has_sample(sample := record.get(phase))
        }
        if record.get("new_pid") is not None:
            pids.add(record["new_pid"])
        record["process_restarted"] = len(pids) > 1 if pids else None
        save_memory()

    if large:
        assert not record.get("measurement_error"), record.get("measurement_error")
        assert record["committed_han"] >= typing.MIN_HAN, record["committed_han"]
        assert record["process_restarted"] is False, pids
        assert all(has_sample(record.get(phase)) for phase in phases), record
        try:
            expect_within_budget(
                record, phases, typing.FOOTPRINT_BUDGET, required=("end",)
            )
        finally:
            save_memory()
