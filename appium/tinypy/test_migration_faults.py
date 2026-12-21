from __future__ import annotations

import json
import os
import plistlib
import signal
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from tinypy import test_typing as typing
from tinypy.lifecycle_helpers import candidate_index
from tinypy.migration_faults import (
    BLACKLIST_FILE,
    FAULT_POINTS,
    FORCED_FAILURE_ATTEMPTS,
    PART_COMPLETE,
    PART_VARIABLE,
    RECOVERED_SUFFIX,
    SEED_STEP,
    backoff_delay_seconds,
    blacklisted_words,
    check_fault_hit,
    expire_failure,
    failure_marker,
    fault_hit,
    fault_marker,
    from_swift_date,
    migration_part,
    migration_state,
    parse_fault_hit,
    read_failure,
)
from tinypy.simulator import Simulator

artifacts = typing.artifacts
session = typing.session

LEARNED = (("pingguo", "平果"), ("shijian", "世间"))
# A fresh phrase is deleted with Full Access off right before each fault, so every fault
# interrupts a migration that still has to carry that deletion into the App Group.
DELETED = {
    "after-staging": ("hanyu", "汉语"),
    "after-ready-marker": ("diannao", "电脑"),
    "between-swap-and-backup-move": ("wenti", "问题"),
    "before-marker-removal": ("yanjiu", "研究"),
    "forced-write-failure": ("fazhan", "发展"),
}
RETRY_DELETED = ("nihao", "你好")


def save(folder: Path, records: list[dict]) -> None:
    (folder / "migration-faults.json").write_text(
        json.dumps({"assertions": records}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def record(folder: Path, records: list[dict], name: str, detail: dict) -> None:
    records.append({"name": name, "passed": True, "detail": detail})
    save(folder, records)
    print(f"PASS {name}: {detail}")


def container_for(simulator: Simulator, identifier: str) -> Path:
    # The simulator's HOME is fixed by its UDID. `simctl getenv` hung past 30 s three
    # times in a row on free runners (runs 46996377928, 48850148435), so read no env.
    home = (
        Path.home()
        / "Library/Developer/CoreSimulator/Devices"
        / simulator.udid
        / "data"
    )
    for container_root in (
        home / "Containers/Shared/AppGroup",
        home / "Containers/Data/PluginKitPlugin",
    ):
        for metadata in container_root.glob(
            "*/.com.apple.mobile_container_manager.metadata.plist"
        ):
            with metadata.open("rb") as source:
                values = plistlib.load(source)
            if values.get("MCMMetadataIdentifier") == identifier:
                return metadata.parent
    raise AssertionError(f"Simulator container not found for {identifier}")


def private_rime(simulator: Simulator) -> Path:
    return container_for(simulator, simulator.extension_id) / "Documents/data/rime"


def group_rime(simulator: Simulator) -> Path:
    app_bundle = simulator.extension_path.parents[2]
    with (app_bundle / "Info.plist").open("rb") as source:
        app_group = plistlib.load(source)["TinyPYAppGroupIdentifier"]
    return container_for(simulator, app_group) / "data/rime"


def arm(root: Path, point: str) -> Path:
    marker = fault_marker(root, point)
    marker.parent.mkdir(parents=True, exist_ok=True)
    with suppress(FileNotFoundError):
        fault_hit(root, point).unlink()
    marker.touch()
    return marker


def disarm(root: Path, point: str) -> None:
    for path in (fault_marker(root, point), fault_hit(root, point)):
        with suppress(FileNotFoundError):
            path.unlink()


def current_pid(simulator: Simulator) -> int | None:
    with suppress(AssertionError):
        return simulator.keyboard_pid()
    return None


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def wait_until(check: Callable[[], object], seconds: float = 20) -> object:
    deadline = time.monotonic() + seconds
    while not (result := check()) and time.monotonic() < deadline:
        time.sleep(0.5)
    return result


def kill_keyboard(simulator: Simulator, pid: int) -> None:
    del simulator
    os.kill(pid, signal.SIGKILL)
    time.sleep(1)


def set_full_access(driver, on: bool) -> None:
    from tinypy.test_full_access import set_full_access as set_access

    set_access(driver, on)


def type_pinyin(driver, centers: dict[str, tuple[int, int]], text: str) -> None:
    _, hold, gap, single = next(
        profile for profile in typing.TAP_PROFILES if profile[3]
    )
    typing.tap_points(
        driver,
        [centers[letter] for letter in text],
        hold=hold,
        gap=gap,
        single=single,
    )


def require_rank(
    driver, centers: dict[str, tuple[int, int]], pinyin: str, word: str
) -> dict:
    type_pinyin(driver, centers, pinyin)

    def labels_if_present(_):
        labels = [
            item.get_attribute("label") or "" for item in typing.candidates(driver)
        ]
        return labels if candidate_index(labels, word) >= 0 else False

    labels = typing.wait(driver, 30).until(labels_if_present)
    detail = {
        "pinyin": pinyin,
        "word": word,
        "index": candidate_index(labels, word),
        "labels": labels,
    }
    assert detail["index"] == 0, detail
    typing.clear_composition(driver, "")
    return detail


def listed_deletions(root: Path) -> set[str]:
    path = root / BLACKLIST_FILE
    return (
        blacklisted_words(path.read_text(encoding="utf-8")) if path.is_file() else set()
    )


def delete_phrase(
    driver,
    centers: dict[str, tuple[int, int]],
    private: Path,
    group: Path,
    pinyin: str,
    word: str,
) -> dict:
    """Delete `word` with Full Access off, as test_full_access deletes 汉语."""
    assert word not in listed_deletions(private) | listed_deletions(group), word
    type_pinyin(driver, centers, pinyin)
    # The editor is new and empty here. A press read as a tap commits `word`; it is
    # deleted and the pinyin retyped before the next press.
    delete_word = typing.open_delete_menu(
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
    typing.tap(delete_word)
    typing.wait(driver).until(
        lambda _: (
            typing.is_composing(driver) and typing.candidate(driver, word) is None
        ),
        message=f"{word!r} stayed on the candidate bar after Delete",
    )
    typing.clear_composition(driver, "", pinyin)
    seeded = wait_until(lambda: word in listed_deletions(private))
    assert seeded, f"{word!r} was not written to the private {BLACKLIST_FILE}"
    # Only the migration may carry the deletion into the App Group.
    assert word not in listed_deletions(group), word
    return {"pinyin": pinyin, "word": word, "private": True, "group": False}


def require_hidden(
    driver, centers: dict[str, tuple[int, int]], pinyin: str, word: str
) -> dict:
    from tinypy.test_full_access import expect_hidden

    type_pinyin(driver, centers, pinyin)
    expect_hidden(driver, word)
    typing.clear_composition(driver, "", pinyin)
    return {"pinyin": pinyin, "word": word, "hidden_on_all_pages": True}


def require_stores_hide(private: Path, group: Path, words: list[str]) -> dict:
    listed = {"private": listed_deletions(private), "group": listed_deletions(group)}
    missing = {name: sorted(set(words) - rows) for name, rows in listed.items()}
    assert not any(missing.values()), {"missing": missing}
    return {"words": words, "stores": sorted(listed)}


def residue(*roots: Path) -> dict:
    states = {
        str(root): [item.name for item in migration_state(root).iterdir()]
        if migration_state(root).is_dir()
        else []
        for root in roots
    }
    backups = sorted(
        f"{root}:{item.name}"
        for root in roots
        for item in root.glob("rime_ice.userdb.backup-*")
    )
    backups.extend(
        f"{root}:{migration_state(root) / 'previous'}"
        for root in roots
        if (migration_state(root) / "previous").exists()
    )
    return {
        "state_entries": states,
        "backups": sorted(backups),
        "incoming": any(
            (migration_state(root) / "incoming").exists() for root in roots
        ),
        "ready": any((migration_state(root) / "ready").exists() for root in roots),
        "failure_markers": [
            str(path)
            for root in roots
            for path in migration_state(root).glob(".tinypy-migration-failure.json-*")
        ],
    }


def require_clean(private: Path, group: Path) -> dict:
    detail = residue(private, group)
    assert not detail["incoming"] and not detail["ready"], detail
    assert not detail["failure_markers"], detail
    leftovers = [
        str(path)
        for name in FAULT_POINTS
        for path in (fault_marker(private, name), fault_hit(private, name))
        if path.exists()
    ]
    assert not leftovers, {"fault_files": leftovers, **detail}
    assert len(detail["backups"]) <= 2, detail
    return detail


def start_keyboard(driver, simulator: Simulator) -> None:
    typing.open_editor(driver, simulator)
    typing.calibrate_keyboard(driver)


def restart_keyboard(driver, simulator: Simulator) -> int:
    if (pid := current_pid(simulator)) is not None:
        kill_keyboard(simulator, pid)
    start_keyboard(driver, simulator)
    return simulator.keyboard_pid()


def launch_fault(driver, simulator: Simulator, private: Path, point: str) -> dict:
    """Start the keyboard with Full Access on and prove it reached `point`."""
    marker = arm(private, point)
    set_full_access(driver, True)
    killed = current_pid(simulator)
    if killed is not None:
        kill_keyboard(simulator, killed)
    start_error: str | None = None
    try:
        start_keyboard(driver, simulator)
    except BaseException as error:  # noqa: BLE001
        start_error = f"{type(error).__name__}: {error}"
    hit_file = fault_hit(private, point)
    assert wait_until(hit_file.is_file), {
        "point": point,
        "error": "the keyboard never reached the fault point",
        "start_error": start_error,
    }
    hit = parse_fault_hit(hit_file.read_text(encoding="utf-8"))
    detail = {
        "marker": str(marker),
        "killed_pid": killed,
        "hit": hit,
        "start_error": start_error,
    }
    assert not marker.exists(), {"error": "the fault did not disarm", **detail}
    assert hit["pid"] != killed, {"error": "fault fired in the old process", **detail}
    check_fault_hit(point, hit)
    if point == "forced-write-failure":
        assert pid_alive(hit["pid"]), {"error": "write failure killed it", **detail}
    else:
        exited = wait_until(lambda: not pid_alive(hit["pid"]), seconds=10)
        assert exited, {"error": "the faulting process did not exit", **detail}
    return detail


def wait_for_failure(path: Path, attempts: int) -> dict:
    seen: list[dict] = []

    def recorded() -> dict | None:
        with suppress(FileNotFoundError):
            seen.append(read_failure(path))
            if seen[-1]["attempts"] == attempts:
                return seen[-1]
        return None

    details = wait_until(recorded)
    assert details, {"path": str(path), "attempts": attempts, "seen": seen[-1:]}
    written = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
    delay = (from_swift_date(details["retryAt"]) - written).total_seconds()
    assert abs(delay - backoff_delay_seconds(attempts)) < 5, {**details, "delay": delay}
    return {**details, "retry_delay_seconds": round(delay, 1)}


def recover(
    driver,
    simulator: Simulator,
    centers: dict[str, tuple[int, int]],
    stores: tuple[Path, Path],
    faulting_pid: int,
    deleted: list[tuple[str, str]],
) -> dict:
    """Restart without and then with Full Access; check both stores in each mode."""
    private, group = stores
    pinyin, word = deleted[-1]
    modes = {}
    for name, on in (("private", False), ("group", True)):
        set_full_access(driver, on)
        pid = restart_keyboard(driver, simulator)
        assert pid != faulting_pid, {"mode": name, "pid": pid}
        modes[name] = {
            "pid": pid,
            "ranks": [require_rank(driver, centers, *item) for item in LEARNED],
            "hidden": require_hidden(driver, centers, pinyin, word),
        }
    modes["blacklist_files"] = require_stores_hide(
        private, group, [item for _, item in deleted]
    )
    return modes


def forced_failure_tail(
    driver,
    simulator: Simulator,
    centers: dict[str, tuple[int, int]],
    stores: tuple[Path, Path],
    deleted: list[tuple[str, str]],
    artifacts: Path,
    records: list[dict],
) -> None:
    """Fail the write three times in a row, see the back-off hold, then succeed.

    Records TAIL_STEPS; `deleted` gains the phrase deleted before the first attempt.
    """
    private, group = stores
    failure = failure_marker(private, "group")
    for attempt in range(1, FORCED_FAILURE_ATTEMPTS + 1):
        if attempt > 1:
            expire_failure(failure, datetime.now(UTC))
        set_full_access(driver, False)
        restart_keyboard(driver, simulator)
        seeded = None
        if attempt == 1:
            seeded = delete_phrase(driver, centers, private, group, *RETRY_DELETED)
            deleted.append(RETRY_DELETED)
        fault = launch_fault(driver, simulator, private, "forced-write-failure")
        details = wait_for_failure(failure, attempt)
        disarm(private, "forced-write-failure")
        record(
            artifacts,
            records,
            f"forced-failure-{attempt}",
            {"seeded_deletion": seeded, "fault": fault, "failure": details},
        )

    before_retry = failure.stat().st_mtime_ns
    backed_off = read_failure(failure)
    old_pid = current_pid(simulator)
    if old_pid is not None:
        kill_keyboard(simulator, old_pid)
    start_keyboard(driver, simulator)
    new_pid = simulator.keyboard_pid()
    assert new_pid != old_pid, {"old_pid": old_pid, "new_pid": new_pid}
    assert failure.stat().st_mtime_ns == before_retry, (
        "immediate retry changed back-off marker"
    )
    assert read_failure(failure) == backed_off, backed_off
    record(
        artifacts,
        records,
        "forced-failure-backoff",
        {
            "failure": str(failure),
            "kept": backed_off,
            "old_pid": old_pid,
            "new_pid": new_pid,
        },
    )

    expire_failure(failure, datetime.now(UTC))
    recovered = recover(driver, simulator, centers, stores, new_pid, deleted)
    assert not failure.exists(), (
        f"back-off did not allow a later successful migration: {failure}"
    )
    record(
        artifacts,
        records,
        "forced-failure-later-success",
        {"recovered": recovered, "residue": require_clean(private, group)},
    )


def test_migration_faults(session, artifacts: Path) -> None:
    simulator, driver = session
    part = migration_part(os.environ.get(PART_VARIABLE))
    records: list[dict] = [
        {
            "name": "environment",
            "simulator_udid": simulator.udid,
            "runtime": simulator.runtime,
            "part": part.name,
        }
    ]
    save(artifacts, records)
    wda_recovery = getattr(typing, "wda_recovery", None)
    run_step = (
        wda_recovery.run_with_wda_recovery
        if wda_recovery is not None
        else (lambda _d, _w, fn: fn())
    )
    run_step(driver, "enable keyboard", lambda: typing.enable_keyboard(driver))
    set_full_access(driver, False)
    start_keyboard(driver, simulator)
    # Only the phrases this part types: every part seeds a fresh simulator itself.
    words = [*LEARNED, *(DELETED[point] for point in part.fault_points)]
    if part.tail_steps:
        words.append(RETRY_DELETED)
    centers = {
        letter: typing.center(typing.element(driver, f"{typing.KEY_PREFIX}{letter}"))
        for letter in {letter for pinyin, _ in words for letter in pinyin}
    }
    from tinypy.test_full_access import teach_and_require_rank

    teach_and_require_rank(driver, centers, *LEARNED[0])
    private = private_rime(simulator)
    set_full_access(driver, True)
    restart_keyboard(driver, simulator)
    teach_and_require_rank(driver, centers, *LEARNED[1])
    group = group_rime(simulator)
    stores = (private, group)
    record(
        artifacts,
        records,
        SEED_STEP,
        {"words": LEARNED, "private": str(private), "group": str(group)},
    )

    deleted: list[tuple[str, str]] = []
    for point in part.fault_points:
        set_full_access(driver, False)
        restart_keyboard(driver, simulator)
        seeded = delete_phrase(driver, centers, private, group, *DELETED[point])
        deleted.append(DELETED[point])
        fault = launch_fault(driver, simulator, private, point)
        failure = None
        if point == "forced-write-failure":
            failure = wait_for_failure(failure_marker(private, "group"), 1)
            expire_failure(failure_marker(private, "group"), datetime.now(UTC))
        disarm(private, point)
        recovered = recover(
            driver, simulator, centers, stores, fault["hit"]["pid"], deleted
        )
        record(
            artifacts,
            records,
            f"{point}{RECOVERED_SUFFIX}",
            {
                "seeded_deletion": seeded,
                "fault": fault,
                "failure": failure,
                "recovered": recovered,
                "residue": require_clean(private, group),
            },
        )

    if part.tail_steps:
        forced_failure_tail(
            driver, simulator, centers, stores, deleted, artifacts, records
        )

    # Every check above looked only at what this part learned and deleted itself; the
    # last record shows the part ran to its end and names the steps it recorded.
    ran = [item["name"] for item in records[1:]]
    assert ran == list(part.steps), {"ran": ran, "planned": part.steps}
    record(
        artifacts,
        records,
        PART_COMPLETE,
        {
            "part": part.name,
            "fault_points": list(part.fault_points),
            "steps": ran,
            "learned": [word for _, word in LEARNED],
            "deleted": [word for _, word in deleted],
        },
    )
