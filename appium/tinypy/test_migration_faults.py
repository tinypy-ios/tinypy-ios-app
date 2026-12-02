from __future__ import annotations

import json
import os
import plistlib
import signal
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tinypy import test_typing as typing
from tinypy.lifecycle_helpers import candidate_index
from tinypy.migration_faults import (
    FAULT_POINTS,
    failure_marker,
    fault_marker,
    migration_state,
)
from tinypy.simulator import Simulator, simctl

artifacts = typing.artifacts
session = typing.session

LEARNED = (("pingguo", "平果"), ("shijian", "世间"))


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
    home = Path(simctl("getenv", simulator.udid, "HOME"))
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
    marker.touch()
    return marker


def disarm(root: Path, point: str) -> None:
    with suppress(FileNotFoundError):
        fault_marker(root, point).unlink()


def current_pid(simulator: Simulator) -> int | None:
    with suppress(AssertionError):
        return simulator.keyboard_pid()
    return None


def wait_for_process(simulator: Simulator, expected: bool, seconds: int = 20) -> dict:
    deadline = time.monotonic() + seconds
    observed: list[int | None] = []
    while time.monotonic() < deadline:
        current = current_pid(simulator)
        observed.append(current)
        if (current is not None) == expected:
            return {"expected": expected, "observed": observed, "matched": True}
        time.sleep(0.5)
    return {"expected": expected, "observed": observed, "matched": False}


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


def start_keyboard(driver, simulator: Simulator) -> None:
    typing.open_editor(driver, simulator)
    typing.calibrate_keyboard(driver)


def restart_keyboard(driver, simulator: Simulator) -> int:
    if (pid := current_pid(simulator)) is not None:
        kill_keyboard(simulator, pid)
    start_keyboard(driver, simulator)
    return simulator.keyboard_pid()


def launch_fault(
    driver, simulator: Simulator, private: Path, point: str
) -> tuple[Path, dict, str | None]:
    marker = arm(private, point)
    set_full_access(driver, True)
    if (pid := current_pid(simulator)) is not None:
        kill_keyboard(simulator, pid)
    start_error: str | None = None
    try:
        start_keyboard(driver, simulator)
    except BaseException as error:  # noqa: BLE001
        start_error = f"{type(error).__name__}: {error}"
    outcome = wait_for_process(simulator, point == "forced-write-failure")
    return marker, outcome, start_error


def test_migration_faults(session, artifacts: Path) -> None:
    simulator, driver = session
    records: list[dict] = [
        {
            "name": "environment",
            "simulator_udid": simulator.udid,
            "runtime": simulator.runtime,
        }
    ]
    save(artifacts, records)
    typing.enable_keyboard(driver)
    set_full_access(driver, False)
    start_keyboard(driver, simulator)
    centers = {
        letter: typing.center(typing.element(driver, f"{typing.KEY_PREFIX}{letter}"))
        for letter in {letter for pinyin, _ in LEARNED for letter in pinyin}
    }
    from tinypy.test_full_access import teach_and_require_rank

    teach_and_require_rank(driver, centers, *LEARNED[0])
    private = private_rime(simulator)
    set_full_access(driver, True)
    restart_keyboard(driver, simulator)
    teach_and_require_rank(driver, centers, *LEARNED[1])
    group = group_rime(simulator)
    record(
        artifacts,
        records,
        "seeded-both-stores",
        {"words": LEARNED, "private": str(private), "group": str(group)},
    )

    for point in FAULT_POINTS:
        set_full_access(driver, False)
        restart_keyboard(driver, simulator)
        marker, outcome, _start_error = launch_fault(driver, simulator, private, point)
        if point != "forced-write-failure":
            assert outcome["matched"], outcome
        else:
            assert failure_marker(private, "group").is_file()
            failure_details = json.loads(
                failure_marker(private, "group").read_text(encoding="utf-8")
            )
            failure_details["retryAt"] = (
                datetime.now(UTC) - timedelta(seconds=1)
            ).isoformat()
            failure_marker(private, "group").write_text(
                json.dumps(failure_details) + "\n", encoding="utf-8"
            )
        disarm(private, point)
        set_full_access(driver, False)
        restart_keyboard(driver, simulator)
        private_ranks = [require_rank(driver, centers, *word) for word in LEARNED]
        set_full_access(driver, True)
        restart_keyboard(driver, simulator)
        group_ranks = [require_rank(driver, centers, *word) for word in LEARNED]
        residue_detail = residue(private, group)
        assert not residue_detail["incoming"] and not residue_detail["ready"], (
            residue_detail
        )
        assert not residue_detail["failure_markers"], residue_detail
        assert not any(fault_marker(private, name).exists() for name in FAULT_POINTS), (
            residue_detail
        )
        assert len(residue_detail["backups"]) <= 2, residue_detail
        record(
            artifacts,
            records,
            f"{point}-recovered",
            {
                "marker": str(marker),
                "outcome": outcome,
                "private_ranks": private_ranks,
                "group_ranks": group_ranks,
                "residue": residue_detail,
            },
        )

    failure = failure_marker(private, "group")
    for attempt in range(1, 4):
        if attempt > 1:
            details = json.loads(failure.read_text(encoding="utf-8"))
            details["retryAt"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            failure.write_text(json.dumps(details) + "\n", encoding="utf-8")
        set_full_access(driver, False)
        restart_keyboard(driver, simulator)
        marker, outcome, _start_error = launch_fault(
            driver, simulator, private, "forced-write-failure"
        )
        assert failure.is_file(), (
            f"forced failure attempt {attempt} did not record failure"
        )
        disarm(private, "forced-write-failure")
        details = json.loads(failure.read_text(encoding="utf-8"))
        assert details["attempts"] == attempt, details
        record(artifacts, records, f"forced-failure-{attempt}", details)

    before_retry = failure.stat().st_mtime_ns
    if (pid := current_pid(simulator)) is not None:
        kill_keyboard(simulator, pid)
    start_keyboard(driver, simulator)
    assert failure.stat().st_mtime_ns == before_retry, (
        "immediate retry changed back-off marker"
    )
    record(artifacts, records, "forced-failure-backoff", {"failure": str(failure)})

    details = json.loads(failure.read_text(encoding="utf-8"))
    details["retryAt"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    failure.write_text(json.dumps(details) + "\n", encoding="utf-8")
    set_full_access(driver, False)
    restart_keyboard(driver, simulator)
    private_ranks = [require_rank(driver, centers, *word) for word in LEARNED]
    set_full_access(driver, True)
    restart_keyboard(driver, simulator)
    group_ranks = [require_rank(driver, centers, *word) for word in LEARNED]
    assert not failure.exists(), (
        f"back-off did not allow a later successful migration: {failure}"
    )
    record(
        artifacts,
        records,
        "forced-failure-later-success",
        {"private_ranks": private_ranks, "group_ranks": group_ranks},
    )
