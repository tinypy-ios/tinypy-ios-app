"""Unit tests for Settings-free keyboard preseed, CoreSimulator wedge recovery, and fast-skip cleanup.

Runnable locally without Appium or Selenium:
    python -m pytest -q appium/tinypy/test_keyboard_preseed.py
"""

from __future__ import annotations

import json
import plistlib
import re
import sqlite3
import subprocess
from pathlib import Path

import pytest

from tinypy import keyboard_preseed, retries, simulator, wda_recovery

REPO_ROOT = Path(__file__).resolve().parents[2]


class FakeWebDriverError(Exception):
    pass


class FakeDriver:
    def __init__(
        self,
        session_id: int,
        *,
        fail_with: list[BaseException | None] | None = None,
    ) -> None:
        self.session_id = session_id
        self._fail_with = list(fail_with or [])
        self.calls: list[str] = []
        self.quit_called = False

    def execute_script(self, script: str, args: dict | None = None) -> object:
        self.calls.append(f"execute_script:{script}")
        if self._fail_with:
            error = self._fail_with.pop(0)
            if error is not None:
                raise error
        return {"session_id": self.session_id, "script": script, "args": args}

    def quit(self) -> None:
        self.quit_called = True


@pytest.fixture
def retry_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, list[str]]:
    lines: list[str] = []
    monkeypatch.setattr(retries, "_state", {"folder": None, "emit": None})
    retries.start(tmp_path, lines.append)
    simulator.clear_simctl_wedged()
    yield tmp_path, lines
    simulator.clear_simctl_wedged()


def read_retries(folder: Path) -> list[dict]:
    return json.loads((folder / retries.RETRIES_FILE).read_text(encoding="utf-8"))


def create_tcc_db(
    db_path: Path, *, modern: bool = True, extra_notnull: bool = False
) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        if modern:
            extra = ", boot_uuid TEXT NOT NULL" if extra_notnull else ""
            conn.execute(
                f"""
                CREATE TABLE access (
                    service TEXT NOT NULL,
                    client TEXT NOT NULL,
                    client_type INTEGER NOT NULL,
                    auth_value INTEGER NOT NULL,
                    auth_reason INTEGER NOT NULL,
                    auth_version INTEGER NOT NULL,
                    csreq BLOB,
                    policy_id INTEGER,
                    indirect_object_identifier_type INTEGER,
                    indirect_object_identifier TEXT NOT NULL DEFAULT 'UNUSED',
                    indirect_object_code_identity BLOB,
                    flags INTEGER,
                    last_modified INTEGER NOT NULL DEFAULT 0
                    {extra},
                    PRIMARY KEY (service, client, client_type, indirect_object_identifier)
                )
                """
            )
        else:
            conn.execute(
                """
                CREATE TABLE access (
                    service TEXT NOT NULL,
                    client TEXT NOT NULL,
                    client_type INTEGER NOT NULL,
                    allowed INTEGER NOT NULL,
                    prompt_count INTEGER NOT NULL,
                    csreq BLOB,
                    PRIMARY KEY (service, client, client_type)
                )
                """
            )
        conn.commit()
    finally:
        conn.close()


# --- 1. Opt-in env var & workflow configuration ---


def test_preseed_env_var_defaults_off_and_parses_truthy_values() -> None:
    assert keyboard_preseed.is_preseed_enabled({}) is False
    assert (
        keyboard_preseed.is_preseed_enabled({"TINYPY_E2E_PRESEED_KEYBOARD": "0"})
        is False
    )
    assert (
        keyboard_preseed.is_preseed_enabled({"TINYPY_E2E_PRESEED_KEYBOARD": "false"})
        is False
    )
    for value in ("1", "true", "TRUE", "yes", "on"):
        assert (
            keyboard_preseed.is_preseed_enabled({"TINYPY_E2E_PRESEED_KEYBOARD": value})
            is True
        )


def test_e2e_workflow_enables_preseed_only_for_simulator_typing_matrix() -> None:
    workflow = (REPO_ROOT / ".github/workflows/e2e.yml").read_text(encoding="utf-8")
    jobs_block = workflow.split("\njobs:\n", 1)[1]
    parts = re.split(r"(?m)^  ([a-z0-9-]+):\s*$", jobs_block)
    by_job = {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}
    assert "TINYPY_E2E_PRESEED_KEYBOARD: '1'" in by_job["simulator"]
    assert "TINYPY_E2E_PRESEED_KEYBOARD" not in by_job["lifecycle"]
    assert "TINYPY_E2E_PRESEED_KEYBOARD" not in by_job["migration"]
    assert "TINYPY_E2E_PRESEED_KEYBOARD" not in by_job["screens"]


# --- 2. Preseed command construction & offline simulator data writes ---


def test_preseed_defaults_command_construction() -> None:
    commands = keyboard_preseed.build_preseed_defaults_commands(
        "SIM-UDID-1",
        "app.tinypy.ios.Rime",
    )
    assert commands == [
        [
            "xcrun",
            "simctl",
            "spawn",
            "SIM-UDID-1",
            "defaults",
            "write",
            "-g",
            "AppleKeyboards",
            "-array",
            "en_US@sw=QWERTY;hw=Automatic",
            "emoji@sw=Emoji",
            "app.tinypy.ios.Rime",
        ],
        [
            "xcrun",
            "simctl",
            "spawn",
            "SIM-UDID-1",
            "defaults",
            "write",
            "-g",
            "AppleKeyboardsExpanded",
            "-int",
            "1",
        ],
        [
            "xcrun",
            "simctl",
            "spawn",
            "SIM-UDID-1",
            "defaults",
            "write",
            "com.apple.Preferences",
            "KeyboardsCurrentAndNext",
            "-array",
            "app.tinypy.ios.Rime",
            "en_US@sw=QWERTY;hw=Automatic",
        ],
        [
            "xcrun",
            "simctl",
            "spawn",
            "SIM-UDID-1",
            "defaults",
            "write",
            "com.apple.Preferences",
            "KeyboardLastUsed",
            "-string",
            "app.tinypy.ios.Rime",
        ],
    ]


def test_preseed_keyboards_list_preserves_existing_and_avoids_duplicates() -> None:
    existing = [
        "zh_Hans-Pinyin@sw=Pinyin-Simplified;hw=Automatic",
        "app.tinypy.ios.Rime",
        "en_US@sw=QWERTY;hw=Automatic",
    ]
    result = keyboard_preseed.build_keyboards_list(existing, "app.tinypy.ios.Rime")
    assert result == existing
    assert keyboard_preseed.build_current_and_next(result, "app.tinypy.ios.Rime") == [
        "app.tinypy.ios.Rime",
        "zh_Hans-Pinyin@sw=Pinyin-Simplified;hw=Automatic",
    ]


@pytest.mark.parametrize(
    ("modern", "extra_notnull", "expected_schema"),
    [
        (True, False, "auth_value"),
        (True, True, "auth_value"),
        (False, False, "legacy_allowed"),
    ],
)
def test_preseed_simulator_data_writes_plists_and_tcc_grant(
    tmp_path: Path,
    modern: bool,
    extra_notnull: bool,
    expected_schema: str,
) -> None:
    devices_root = tmp_path / "Devices"
    artifacts = tmp_path / "artifacts"
    udid = "11111111-2222-3333-4444-555555555555"
    ext_id = "app.tinypy.ios.Rime"

    global_plist = keyboard_preseed.global_preferences_path(
        udid, devices_root=devices_root
    )
    global_plist.parent.mkdir(parents=True, exist_ok=True)
    with global_plist.open("wb") as handle:
        plistlib.dump({"AppleLocale": "en_US"}, handle, fmt=plistlib.FMT_BINARY)

    tcc_path = keyboard_preseed.tcc_db_path(udid, devices_root=devices_root)
    create_tcc_db(tcc_path, modern=modern, extra_notnull=extra_notnull)

    record = keyboard_preseed.preseed_simulator_data(
        udid, ext_id, devices_root=devices_root, artifacts=artifacts, now=1_700_000_000
    )
    assert record["applied"] is True
    assert record["errors"] == []
    assert record["tcc"]["schema"] == expected_schema

    with global_plist.open("rb") as handle:
        saved_global = plistlib.load(handle)
    assert saved_global["AppleLocale"] == "en_US"
    assert saved_global["AppleKeyboards"] == [
        "en_US@sw=QWERTY;hw=Automatic",
        "emoji@sw=Emoji",
        ext_id,
    ]
    assert saved_global["AppleKeyboardsExpanded"] == 1

    prefs_plist = keyboard_preseed.preferences_plist_path(
        udid, devices_root=devices_root
    )
    with prefs_plist.open("rb") as handle:
        saved_prefs = plistlib.load(handle)
    assert saved_prefs["KeyboardsCurrentAndNext"] == [
        ext_id,
        "en_US@sw=QWERTY;hw=Automatic",
    ]
    assert saved_prefs["KeyboardLastUsed"] == ext_id

    conn = sqlite3.connect(tcc_path)
    try:
        if modern:
            row = conn.execute(
                "SELECT service, client, client_type, auth_value, auth_reason, auth_version, flags "
                "FROM access WHERE service = ? AND client = ?",
                ("kTCCServiceKeyboardNetwork", ext_id),
            ).fetchone()
            assert row == ("kTCCServiceKeyboardNetwork", ext_id, 0, 2, 2, 1, 0)
        else:
            row = conn.execute(
                "SELECT service, client, client_type, allowed, prompt_count "
                "FROM access WHERE service = ? AND client = ?",
                ("kTCCServiceKeyboardNetwork", ext_id),
            ).fetchone()
            assert row == ("kTCCServiceKeyboardNetwork", ext_id, 0, 1, 1)
    finally:
        conn.close()

    saved_record = json.loads(
        (artifacts / keyboard_preseed.PRESEED_RECORD_FILE).read_text(encoding="utf-8")
    )
    assert saved_record["applied"] is True


def test_preseed_missing_tcc_db_does_not_create_empty_db(tmp_path: Path) -> None:
    devices_root = tmp_path / "Devices"
    udid = "MISSING-TCC"
    tcc_path = keyboard_preseed.tcc_db_path(udid, devices_root=devices_root)
    record = keyboard_preseed.preseed_simulator_data(
        udid, "app.tinypy.ios.Rime", devices_root=devices_root, artifacts=tmp_path
    )
    assert record["applied"] is False
    assert record["tcc"]["granted"] is False
    assert not tcc_path.exists()
    assert any("TCC database not found" in err for err in record["errors"])


def test_apply_keyboard_preseed_shuts_down_writes_then_boots(tmp_path: Path) -> None:
    events: list[str] = []

    def fake_simctl(*args: str, timeout: float = 180) -> str:
        events.append(f"simctl:{' '.join(args)}")
        return ""

    def fake_wait_boot(udid: str) -> None:
        events.append(f"wait_boot:{udid}")

    def fake_preseed(
        udid: str, extension_id: str, *, devices_root=None, artifacts=None
    ) -> dict[str, object]:
        events.append(f"preseed:{udid}:{extension_id}")
        return {"applied": True, "errors": []}

    result = simulator.apply_keyboard_preseed(
        "UDID-1",
        "app.tinypy.ios.Rime",
        artifacts=tmp_path,
        simctl_fn=fake_simctl,
        wait_boot_fn=fake_wait_boot,
        preseed_fn=fake_preseed,
    )
    assert result["applied"] is True
    assert events == [
        "simctl:shutdown UDID-1",
        "preseed:UDID-1:app.tinypy.ios.Rime",
        "simctl:boot UDID-1",
        "wait_boot:UDID-1",
    ]


# --- 3. In-session verification and fallback to UI ---


def test_ensure_keyboard_skips_ui_when_preseed_verified(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, _ = retry_log
    fallback_calls: list[str] = []

    outcome = keyboard_preseed.ensure_keyboard_with_fallback(
        preseed_enabled=True,
        verify_preseed=lambda: (True, "keyboard active and Full Access confirmed"),
        fallback_enable=lambda: fallback_calls.append("ui"),
        artifacts=folder,
    )
    assert outcome["mode"] == "preseed"
    assert outcome["verified"] is True
    assert outcome["fallback"] is False
    assert fallback_calls == []
    assert read_retries(folder) == []


def test_ensure_keyboard_falls_back_to_ui_when_check_fails(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, _ = retry_log
    fallback_calls: list[str] = []

    outcome = keyboard_preseed.ensure_keyboard_with_fallback(
        preseed_enabled=True,
        verify_preseed=lambda: (False, "keyboard active but Full Access reported off"),
        fallback_enable=lambda: fallback_calls.append("ui"),
        artifacts=folder,
    )
    assert outcome["verified"] is False
    assert outcome["fallback"] is True
    assert fallback_calls == ["ui"]

    recorded = read_retries(folder)
    assert len(recorded) == 1
    assert recorded[0]["what"] == "preseed keyboard verification"
    assert recorded[0]["action"] == "fallback_enable_keyboard"
    assert "Full Access reported off" in recorded[0]["reason"]

    saved = json.loads(
        (folder / keyboard_preseed.PRESEED_RECORD_FILE).read_text(encoding="utf-8")
    )
    assert saved["verified"] is False
    assert saved["fallback_to_ui"] is True


def test_ensure_keyboard_propagates_wda_death_and_wedge_errors_without_fallback(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, _ = retry_log
    fallback_calls: list[str] = []

    def dying_verify() -> tuple[bool, str]:
        raise FakeWebDriverError(
            "Could not proxy command to the remote server. timeout of 120000ms exceeded"
        )

    with pytest.raises(FakeWebDriverError):
        keyboard_preseed.ensure_keyboard_with_fallback(
            preseed_enabled=True,
            verify_preseed=dying_verify,
            fallback_enable=lambda: fallback_calls.append("ui"),
            artifacts=folder,
        )
    assert fallback_calls == []

    def wedged_verify() -> tuple[bool, str]:
        raise subprocess.TimeoutExpired(
            ["xcrun", "simctl", "io", "UDID", "screenshot"], 30
        )

    with pytest.raises(subprocess.TimeoutExpired):
        keyboard_preseed.ensure_keyboard_with_fallback(
            preseed_enabled=True,
            verify_preseed=wedged_verify,
            fallback_enable=lambda: fallback_calls.append("ui"),
            artifacts=folder,
        )
    assert fallback_calls == []


# --- 4. CoreSimulator wedge detection ---


@pytest.mark.parametrize(
    "error",
    [
        FakeWebDriverError(
            "Message: Unknown device or simulator UDID: '739A79C0-B3C6-4BCF-90EE-27E0B56D788E'"
        ),
        subprocess.TimeoutExpired(
            ["xcrun", "simctl", "io", "UDID", "screenshot", "a.png"], 30
        ),
        simulator.CoreSimulatorWedgedError("Skipped simctl delete: already wedged"),
        RuntimeError("Connection to com.apple.CoreSimulator.CoreSimulatorService lost"),
    ],
)
def test_is_coresimulator_wedge_error_detects_udid_and_simctl_timeouts(
    error: BaseException,
) -> None:
    assert wda_recovery.is_coresimulator_wedge_error(error) is True


@pytest.mark.parametrize(
    "error",
    [
        subprocess.TimeoutExpired(["/usr/bin/sample", "123", "5"], 30),
        AssertionError("Missing candidate 苹果"),
        wda_recovery.WDASessionLostError("already failed"),
        wda_recovery.CoreSimulatorRecoveryError("already failed"),
    ],
)
def test_is_coresimulator_wedge_error_ignores_non_wedge_errors(
    error: BaseException,
) -> None:
    assert wda_recovery.is_coresimulator_wedge_error(error) is False


# --- 5. Wedge detection -> service restart -> one retry; second wedge -> clean failure ---


def test_wda_restart_unknown_udid_recovers_coresimulator_once_and_retries_step(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, _ = retry_log
    created: list[FakeDriver] = []
    recovered_budgets: list[float] = []
    wedge_notes: list[str] = []

    driver1 = FakeDriver(
        1,
        fail_with=[
            FakeWebDriverError(
                "Could not proxy command to the remote server. "
                "Original error: timeout of 120000ms exceeded"
            )
        ],
    )
    driver2 = FakeDriver(2)
    create_attempt = [0]

    def create_driver() -> FakeDriver:
        create_attempt[0] += 1
        if create_attempt[0] == 1:
            raise FakeWebDriverError(
                "Message: Unknown device or simulator UDID: '739A79C0-B3C6-4BCF-90EE-27E0B56D788E'"
            )
        created.append(driver2)
        return driver2

    managed = wda_recovery.ManagedDriver(
        driver1,
        create_driver=create_driver,
        recover_simulator=lambda budget: recovered_budgets.append(budget),
        on_wedge=wedge_notes.append,
    )

    result = wda_recovery.run_with_wda_recovery(
        managed,
        "enable keyboard",
        lambda: managed.execute_script("mobile: tap"),
    )
    assert result["session_id"] == 2
    assert managed.raw is driver2
    assert managed.wedge_recovery_count == 1
    assert len(recovered_budgets) == 1
    assert recovered_budgets[0] == pytest.approx(
        wda_recovery.CORESIMULATOR_RECOVERY_BUDGET_SECONDS, abs=5.0
    )
    assert wedge_notes

    recorded = read_retries(folder)
    assert [entry["action"] for entry in recorded] == [
        "restart_appium_session",
        "restart_coresimulator",
    ]


def test_simctl_timeout_in_step_recovers_coresimulator_once_and_retries(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, _ = retry_log
    driver1 = FakeDriver(1)
    driver2 = FakeDriver(2)
    recovered: list[float] = []
    attempts = [0]

    managed = wda_recovery.ManagedDriver(
        driver1,
        create_driver=lambda: driver2,
        recover_simulator=lambda budget: recovered.append(budget),
    )

    def flaky_step() -> str:
        attempts[0] += 1
        if attempts[0] == 1:
            raise subprocess.TimeoutExpired(
                ["xcrun", "simctl", "ui", "UDID", "appearance", "dark"], 30
            )
        return f"ok-on-session-{managed.session_id}"

    assert (
        wda_recovery.run_with_wda_recovery(managed, "set dark mode", flaky_step)
        == "ok-on-session-2"
    )
    assert attempts[0] == 2
    assert len(recovered) == 1
    assert managed.wedge_recovery_count == 1
    recorded = read_retries(folder)
    assert len(recorded) == 1
    assert recorded[0]["action"] == "restart_coresimulator"


def test_second_wedge_fails_fast_without_second_coresimulator_restart(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, _ = retry_log
    driver1 = FakeDriver(1)
    driver2 = FakeDriver(2)
    recovered: list[float] = []
    wedge_notes: list[str] = []

    managed = wda_recovery.ManagedDriver(
        driver1,
        create_driver=lambda: driver2,
        recover_simulator=lambda budget: recovered.append(budget),
        on_wedge=wedge_notes.append,
    )

    # First wedge succeeds on retry.
    first_calls = [0]

    def step_one() -> str:
        first_calls[0] += 1
        if first_calls[0] == 1:
            raise subprocess.TimeoutExpired(
                ["xcrun", "simctl", "ui", "UDID", "appearance"], 30
            )
        return "step-1-ok"

    assert (
        wda_recovery.run_with_wda_recovery(managed, "step 1", step_one) == "step-1-ok"
    )
    assert len(recovered) == 1

    # Second wedge in a later step must fail fast with CoreSimulatorRecoveryError
    # without calling recover_simulator a second time.
    def step_two() -> str:
        raise subprocess.TimeoutExpired(
            ["xcrun", "simctl", "spawn", "UDID", "log", "show"], 120
        )

    with pytest.raises(wda_recovery.CoreSimulatorRecoveryError) as exc_info:
        wda_recovery.run_with_wda_recovery(managed, "step 2", step_two)

    assert "second time" in str(exc_info.value)
    assert isinstance(exc_info.value, wda_recovery.WDASessionLostError)
    assert len(recovered) == 1
    assert managed.wda_dead is True
    assert any("second CoreSimulator wedge" in note for note in wedge_notes)
    assert len(read_retries(folder)) == 1


def test_coresimulator_recovery_respects_10_minute_budget(
    retry_log: tuple[Path, list[str]],
) -> None:
    now = [0.0]

    def slow_recover(_budget: float) -> None:
        now[0] += 605.0

    managed = wda_recovery.ManagedDriver(
        FakeDriver(1),
        create_driver=lambda: FakeDriver(2),
        recover_simulator=slow_recover,
        wedge_recovery_budget_seconds=600.0,
        clock=lambda: now[0],
    )
    with pytest.raises(wda_recovery.CoreSimulatorRecoveryError) as exc_info:
        wda_recovery.run_with_wda_recovery(
            managed,
            "budgeted step",
            lambda: (_ for _ in ()).throw(
                subprocess.TimeoutExpired(["xcrun", "simctl", "boot", "UDID"], 60)
            ),
        )
    assert "exceeded 600s" in str(exc_info.value)
    assert managed.wda_dead is True


def test_restart_coresimulator_service_kills_service_and_ui_clients_then_clears_wedge(
    retry_log: tuple[Path, list[str]],
) -> None:
    simulator.mark_simctl_wedged("initial timeout")
    commands: list[list[str]] = []
    list_calls = [0]

    def fake_run(cmd, **_kwargs) -> subprocess.CompletedProcess[str]:
        commands.append(list(cmd))
        if cmd[:3] == ["xcrun", "simctl", "list"]:
            list_calls[0] += 1
            if list_calls[0] == 1:
                raise subprocess.TimeoutExpired(cmd, 60)
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps(
                    {"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-27-1": []}}
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    info = simulator.restart_coresimulator_service(
        max_seconds=180.0,
        pause=0.0,
        attempts=3,
        run=fake_run,
        sleep=lambda _: None,
    )
    assert info["attempt"] == 2
    assert simulator.is_simctl_wedged() is False
    assert [
        "sudo",
        "killall",
        "-9",
        "com.apple.CoreSimulator.CoreSimulatorService",
    ] in commands
    assert ["killall", "-9", "Simulator"] in commands
    assert ["killall", "-9", "DeviceHub"] in commands


def test_recover_simulator_device_boots_same_udid_when_present(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, _ = retry_log
    sim = simulator.Simulator(
        udid="KEEP-UDID",
        runtime="com.apple.CoreSimulator.SimRuntime.iOS-27-1",
        bundle_id="app.tinypy.ios",
        extension_id="app.tinypy.ios.Rime",
        extension_path=Path("/keep/PlugIns/Rime.appex/Rime"),
        app_path=Path("/apps/Fcitx5.app"),
        device_type="com.apple.CoreSimulator.SimDeviceType.iPhone-17",
        extension_executable="Rime",
        preseed_keyboard=True,
    )
    simctl_calls: list[tuple[str, ...]] = []

    def fake_run(cmd, **_kwargs) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["xcrun", "simctl", "list"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps(
                    {
                        "devices": {
                            sim.runtime: [{"udid": "KEEP-UDID", "name": "TinyPY E2E"}]
                        }
                    }
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def fake_simctl(*args: str, timeout: float = 180) -> str:
        simctl_calls.append(args)
        if args[0] == "get_app_container":
            return "/keep/container/Fcitx5.app"
        return ""

    record = simulator.recover_simulator_device(
        sim,
        folder,
        max_seconds=600.0,
        run=fake_run,
        simctl_fn=fake_simctl,
        sleep=lambda _: None,
    )
    assert record["recreated"] is False
    assert record["udid"] == "KEEP-UDID"
    assert sim.udid == "KEEP-UDID"
    assert sim.extra_udids == []
    boot_status = "boot" + "status"
    assert [call[0] for call in simctl_calls] == [
        "boot",
        boot_status,
        "get_app_container",
    ]


def test_recover_simulator_device_recreates_with_app_and_preseed_when_udid_missing(
    retry_log: tuple[Path, list[str]],
) -> None:
    folder, _ = retry_log
    sim = simulator.Simulator(
        udid="OLD-UDID",
        runtime="com.apple.CoreSimulator.SimRuntime.iOS-27-1",
        bundle_id="app.tinypy.ios",
        extension_id="app.tinypy.ios.Rime",
        extension_path=Path("/old/PlugIns/Rime.appex/Rime"),
        app_path=Path("/apps/Fcitx5.app"),
        device_type="com.apple.CoreSimulator.SimDeviceType.iPhone-17",
        extension_executable="Rime",
        preseed_keyboard=True,
    )
    simctl_calls: list[tuple[str, ...]] = []
    preseed_calls: list[tuple[str, str]] = []

    def fake_run(cmd, **_kwargs) -> subprocess.CompletedProcess[str]:
        if cmd[:3] == ["xcrun", "simctl", "list"]:
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps({"devices": {sim.runtime: []}}),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    def fake_simctl(*args: str, timeout: float = 180) -> str:
        simctl_calls.append(args)
        if args[0] == "create":
            return "NEW-UDID"
        if args[0] == "get_app_container":
            return "/new/container/Fcitx5.app"
        return ""

    def fake_preseed(
        udid: str, extension_id: str, *, artifacts=None
    ) -> dict[str, object]:
        preseed_calls.append((udid, extension_id))
        return {"applied": True, "errors": []}

    record = simulator.recover_simulator_device(
        sim,
        folder,
        max_seconds=600.0,
        run=fake_run,
        simctl_fn=fake_simctl,
        preseed_fn=fake_preseed,
        sleep=lambda _: None,
    )
    assert record["recreated"] is True
    assert record["udid"] == "NEW-UDID"
    assert record["preseed_applied"] is True
    assert sim.udid == "NEW-UDID"
    assert sim.extra_udids == ["OLD-UDID"]
    assert sim.extension_path == Path(
        "/new/container/Fcitx5.app/PlugIns/Rime.appex/Rime"
    )
    assert preseed_calls == [("NEW-UDID", "app.tinypy.ios.Rime")]
    boot_status = "boot" + "status"
    actions = [call[0] for call in simctl_calls]
    assert actions == [
        "create",
        "boot",
        boot_status,
        "install",
        "get_app_container",
        "shutdown",
        "boot",
        boot_status,
    ]


# --- 6. Fast-skip cleanup & evidence on a wedged CoreSimulator ---


def test_simctl_timeout_fast_skips_subsequent_cleanup_and_evidence_calls(
    retry_log: tuple[Path, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder, _ = retry_log
    subproc_calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        subproc_calls.append(list(cmd))
        raise subprocess.TimeoutExpired(cmd, 30)

    monkeypatch.setattr(subprocess, "run", fake_run)

    # First call times out and marks CoreSimulator wedged.
    with pytest.raises(subprocess.TimeoutExpired):
        simulator.simctl(
            "io", "UDID-1", "screenshot", str(folder / "last.png"), timeout=30
        )
    assert len(subproc_calls) == 1
    assert simulator.is_simctl_wedged() is True

    # Subsequent evidence & cleanup calls must skip immediately without spawning xcrun.
    for args in (
        ("spawn", "UDID-1", "log", "show"),
        ("shutdown", "UDID-1"),
        ("delete", "UDID-1"),
    ):
        with pytest.raises(simulator.CoreSimulatorWedgedError) as exc_info:
            simulator.simctl(*args)
        assert "Skipped simctl" in str(exc_info.value)
        assert "CoreSimulator already wedged" in str(exc_info.value)
    assert len(subproc_calls) == 1

    # set_appearance must also fail fast instead of looping/sleeping.
    with pytest.raises(simulator.CoreSimulatorWedgedError):
        simulator.set_appearance("UDID-1", "light")
    assert len(subproc_calls) == 1


def test_simulator_memory_skips_wedged_simctl_spawn_and_uses_host_footprint(
    retry_log: tuple[Path, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder, _ = retry_log
    simulator.mark_simctl_wedged("simctl io screenshot timed out after 30s")
    sim = simulator.Simulator(
        udid="UDID-1",
        runtime="com.apple.CoreSimulator.SimRuntime.iOS-27-1",
        bundle_id="app.tinypy.ios",
        extension_id="app.tinypy.ios.Rime",
        extension_path=Path("/tmp/Rime.appex/Rime"),
    )
    monkeypatch.setattr(sim, "keyboard_pid", lambda: 4242)
    executed: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        executed.append(list(cmd))
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout="Physical footprint: 32.5 MiB\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)
    sample = sim.memory(folder, "end")
    assert sample["pid"] == 4242
    assert executed == [["/usr/bin/footprint", "4242"]]
    log_text = (folder / "end-memory.txt").read_text(encoding="utf-8")
    assert "Skipped: CoreSimulator already wedged" in log_text


def test_boot_simulator_cleanup_skips_delete_after_shutdown_timeout(
    retry_log: tuple[Path, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder, _ = retry_log
    app_dir = folder / "Fcitx5.app"
    ext_dir = app_dir / "PlugIns/Rime.appex"
    ext_dir.mkdir(parents=True)
    with (app_dir / "Info.plist").open("wb") as handle:
        plistlib.dump({"CFBundleIdentifier": "app.tinypy.ios"}, handle)
    with (ext_dir / "Info.plist").open("wb") as handle:
        plistlib.dump(
            {
                "CFBundleIdentifier": "app.tinypy.ios.Rime",
                "CFBundleExecutable": "Rime",
            },
            handle,
        )

    simctl_subcommands: list[tuple[str, ...]] = []

    def fake_run(cmd, **_kwargs):
        if cmd[:3] == ["xcrun", "--sdk", "iphonesimulator"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="27.1\n", stderr="")
        if cmd[:2] == ["xcrun", "simctl"]:
            args = tuple(cmd[2:])
            simctl_subcommands.append(args)
            if args[:2] == ("list", "devices"):
                payload = {
                    "devices": {
                        "com.apple.CoreSimulator.SimRuntime.iOS-27-1": [
                            {"name": simulator.DEVICE_NAME, "udid": "STOCK-1"}
                        ]
                    }
                }
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps(payload), stderr=""
                )
            if args[:2] == ("list", "devicetypes"):
                payload = {
                    "devicetypes": [
                        {
                            "name": simulator.DEVICE_NAME,
                            "identifier": "com.apple.CoreSimulator.SimDeviceType.iPhone-17",
                        }
                    ]
                }
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps(payload), stderr=""
                )
            if args[0] == "create":
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="FRESH-UDID\n", stderr=""
                )
            if args[0] == "get_app_container":
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=str(app_dir) + "\n", stderr=""
                )
            if args[0] == "shutdown":
                raise subprocess.TimeoutExpired(cmd, 180)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected subprocess command: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)

    with simulator.boot_simulator(app_dir, folder, preseed_keyboard=False) as sim:
        assert sim.udid == "FRESH-UDID"

    cleanup = (folder / "simulator-cleanup.txt").read_text(encoding="utf-8")
    assert "timed out after 180 seconds" in cleanup
    assert "Skipped simctl delete FRESH-UDID" in cleanup
    assert ("shutdown", "FRESH-UDID") in simctl_subcommands
    assert ("delete", "FRESH-UDID") not in simctl_subcommands


@pytest.mark.parametrize(
    ("loads", "settled", "reads"),
    [([400, 90, 30, 60, 35, 20], True, 6), ([400] * 9, False, 5)],
)
def test_wait_until_calm_needs_two_quiet_reads(
    loads: list[int], settled: bool, reads: int
) -> None:
    now = [0.0]
    taken: list[int] = []

    def load() -> float:
        taken.append(loads[len(taken)])
        return taken[-1]

    def sleep(seconds: float) -> None:
        now[0] += seconds

    calm = simulator.wait_until_calm(
        200 if settled else 120, 30, load=load, sleep=sleep, clock=lambda: now[0]
    )
    assert calm is settled
    assert len(taken) == reads
