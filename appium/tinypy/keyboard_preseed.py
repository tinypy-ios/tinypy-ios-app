"""Settings-free TinyPY keyboard preseed and verification helpers for iOS simulators.

Standard library only, so host unit tests can import this module without Appium or
Selenium installed.

Mechanism verified against:
- `appium/appium-ios-simulator` `lib/extensions/settings.ts` (`.GlobalPreferences.plist`
  `AppleKeyboards` and `com.apple.Preferences` `KeyboardsCurrentAndNext` /
  `KeyboardLastUsed`).
- `appium/coresim` `src/native/tcc_privacy.mm` and `wix/AppleSimulatorUtils`
  `SetServicePermission.m` (`data/Library/TCC/TCC.db` `access` table, inspecting
  `PRAGMA table_info(access)` for `auth_value` on iOS 14+ / iOS 27 vs legacy `allowed`).
- iOS `kTCCServiceKeyboardNetwork` TCC service controlling `UIInputViewController.hasFullAccess`
  for a keyboard extension bundle identifier (`Simulator.extension_id`).
"""

from __future__ import annotations

import json
import os
import plistlib
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

try:
    from . import retries, wda_recovery
except ImportError:
    import retries
    import wda_recovery

PRESEED_ENV_VAR = "TINYPY_E2E_PRESEED_KEYBOARD"
PRESEED_RECORD_FILE = "keyboard-preseed.json"

PRIMARY_APPLE_KEYBOARD = "en_US@sw=QWERTY;hw=Automatic"
DEFAULT_APPLE_KEYBOARDS: tuple[str, ...] = (
    PRIMARY_APPLE_KEYBOARD,
    "emoji@sw=Emoji",
)

TCC_KEYBOARD_NETWORK_SERVICE = "kTCCServiceKeyboardNetwork"
TCC_CLIENT_TYPE_BUNDLE_ID = 0
TCC_AUTH_VALUE_ALLOWED = 2
TCC_AUTH_REASON_USER_CONSENT = 2
TCC_AUTH_VERSION_DEFAULT = 1

_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})


def is_preseed_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Return True when Settings-free keyboard preseed is opted in via env var."""
    source = os.environ if env is None else env
    raw = source.get(PRESEED_ENV_VAR, "")
    return raw.strip().casefold() in _TRUTHY_VALUES


def device_data_dir(udid: str, *, devices_root: Path | None = None) -> Path:
    root = (
        Path.home() / "Library/Developer/CoreSimulator/Devices"
        if devices_root is None
        else devices_root
    )
    return root / udid / "data"


def global_preferences_path(udid: str, *, devices_root: Path | None = None) -> Path:
    return (
        device_data_dir(udid, devices_root=devices_root)
        / "Library/Preferences/.GlobalPreferences.plist"
    )


def preferences_plist_path(udid: str, *, devices_root: Path | None = None) -> Path:
    return (
        device_data_dir(udid, devices_root=devices_root)
        / "Library/Preferences/com.apple.Preferences.plist"
    )


def tcc_db_path(udid: str, *, devices_root: Path | None = None) -> Path:
    return device_data_dir(udid, devices_root=devices_root) / "Library/TCC/TCC.db"


def build_keyboards_list(
    existing: Sequence[object] | None, extension_id: str
) -> list[str]:
    """Return the `AppleKeyboards` array with `extension_id` enabled once."""
    keyboards: list[str] = []
    if existing:
        for item in existing:
            if isinstance(item, str) and item and item not in keyboards:
                keyboards.append(item)
    if not keyboards:
        keyboards.extend(DEFAULT_APPLE_KEYBOARDS)
    if extension_id not in keyboards:
        keyboards.append(extension_id)
    return keyboards


def build_current_and_next(keyboards: Sequence[str], extension_id: str) -> list[str]:
    """Return `[extension_id, fallback_apple_keyboard]` for `KeyboardsCurrentAndNext`."""
    other = next(
        (item for item in keyboards if item != extension_id),
        PRIMARY_APPLE_KEYBOARD,
    )
    return [extension_id, other]


def build_preseed_defaults_commands(
    udid: str,
    extension_id: str,
    *,
    keyboards: Sequence[str] | None = None,
) -> list[list[str]]:
    """Build `xcrun simctl spawn <udid> defaults write` commands for keyboard preseed."""
    enabled = build_keyboards_list(keyboards, extension_id)
    current_and_next = build_current_and_next(enabled, extension_id)
    return [
        [
            "xcrun",
            "simctl",
            "spawn",
            udid,
            "defaults",
            "write",
            "-g",
            "AppleKeyboards",
            "-array",
            *enabled,
        ],
        [
            "xcrun",
            "simctl",
            "spawn",
            udid,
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
            udid,
            "defaults",
            "write",
            "com.apple.Preferences",
            "KeyboardsCurrentAndNext",
            "-array",
            *current_and_next,
        ],
        [
            "xcrun",
            "simctl",
            "spawn",
            udid,
            "defaults",
            "write",
            "com.apple.Preferences",
            "KeyboardLastUsed",
            "-string",
            extension_id,
        ],
    ]


def build_tcc_grant_statements(
    columns_info: Sequence[tuple[Any, ...]],
    extension_id: str,
    *,
    service: str = TCC_KEYBOARD_NETWORK_SERVICE,
    now: int | None = None,
) -> tuple[str, tuple[object, ...], str, tuple[object, ...]]:
    """Build parameterized DELETE + INSERT SQL statements for `TCC.db`'s `access` table.

    Inspects `PRAGMA table_info(access)` rows `(cid, name, type, notnull, dflt_value, pk)`
    so the grant matches both modern iOS 14–27 (`auth_value`) and legacy (`allowed`)
    schemas, and supplies safe defaults for any additional NOT NULL columns without
    SQLite column defaults.
    """
    delete_sql = (
        "DELETE FROM access WHERE service = ? AND client = ? AND client_type = 0"
    )
    delete_params: tuple[object, ...] = (service, extension_id)

    column_names = [str(row[1]) for row in columns_info]
    timestamp = int(time.time()) if now is None else int(now)

    if "auth_value" in column_names:
        values_by_col: dict[str, object] = {
            "service": service,
            "client": extension_id,
            "client_type": TCC_CLIENT_TYPE_BUNDLE_ID,
            "auth_value": TCC_AUTH_VALUE_ALLOWED,
            "auth_reason": TCC_AUTH_REASON_USER_CONSENT,
            "auth_version": TCC_AUTH_VERSION_DEFAULT,
        }
        if "flags" in column_names:
            values_by_col["flags"] = 0

        fallback_defaults: dict[str, object] = {
            "indirect_object_identifier": "UNUSED",
            "indirect_object_identifier_type": 0,
            "last_modified": timestamp,
            "boot_uuid": "UNUSED",
            "policy_id": 0,
            "pid": 0,
            "pid_version": 0,
            "last_reminded": 0,
        }
        for row in columns_info:
            name = str(row[1])
            col_type = str(row[2] or "").upper()
            notnull = int(row[3] or 0)
            dflt_value = row[4]
            if name in values_by_col or not notnull or dflt_value is not None:
                continue
            if name in fallback_defaults:
                values_by_col[name] = fallback_defaults[name]
            elif "INT" in col_type:
                values_by_col[name] = 0
            elif "BLOB" in col_type:
                values_by_col[name] = b""
            else:
                values_by_col[name] = ""

        cols = list(values_by_col.keys())
        placeholders = ", ".join("?" for _ in cols)
        insert_sql = f"INSERT INTO access ({', '.join(cols)}) VALUES ({placeholders})"
        insert_params = tuple(values_by_col[col] for col in cols)
        return delete_sql, delete_params, insert_sql, insert_params

    insert_sql = (
        "REPLACE INTO access (service, client, client_type, allowed, prompt_count) "
        "VALUES (?, ?, 0, 1, 1)"
    )
    insert_params = (service, extension_id)
    return delete_sql, delete_params, insert_sql, insert_params


def _load_plist_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("rb") as source:
        data = plistlib.load(source)
    return dict(data) if isinstance(data, dict) else {}


def _write_plist_atomic(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    with tmp_path.open("wb") as target:
        plistlib.dump(dict(data), target, fmt=plistlib.FMT_BINARY)
    os.replace(tmp_path, path)


def write_keyboard_plists(
    udid: str,
    extension_id: str,
    *,
    devices_root: Path | None = None,
) -> dict[str, object]:
    """Write `.GlobalPreferences.plist` and `com.apple.Preferences.plist` for a shut-down simulator."""
    global_path = global_preferences_path(udid, devices_root=devices_root)
    prefs_path = preferences_plist_path(udid, devices_root=devices_root)

    global_prefs = _load_plist_dict(global_path)
    existing_keyboards = global_prefs.get("AppleKeyboards")
    keyboards = build_keyboards_list(
        existing_keyboards if isinstance(existing_keyboards, list) else None,
        extension_id,
    )
    global_prefs["AppleKeyboards"] = keyboards
    global_prefs["AppleKeyboardsExpanded"] = 1
    _write_plist_atomic(global_path, global_prefs)

    current_and_next = build_current_and_next(keyboards, extension_id)
    prefs = _load_plist_dict(prefs_path)
    prefs["KeyboardsCurrentAndNext"] = current_and_next
    prefs["KeyboardLastUsed"] = extension_id
    _write_plist_atomic(prefs_path, prefs)

    return {
        "global_preferences": str(global_path),
        "preferences_plist": str(prefs_path),
        "AppleKeyboards": keyboards,
        "AppleKeyboardsExpanded": 1,
        "KeyboardsCurrentAndNext": current_and_next,
        "KeyboardLastUsed": extension_id,
    }


def grant_keyboard_full_access_tcc(
    udid: str,
    extension_id: str,
    *,
    devices_root: Path | None = None,
    now: int | None = None,
) -> dict[str, object]:
    """Grant `kTCCServiceKeyboardNetwork` in the simulator's `TCC.db`."""
    db_path = tcc_db_path(udid, devices_root=devices_root)
    if not db_path.is_file():
        return {
            "granted": False,
            "tcc_db": str(db_path),
            "service": TCC_KEYBOARD_NETWORK_SERVICE,
            "client": extension_id,
            "error": f"TCC database not found at {db_path}",
        }

    connection = sqlite3.connect(
        f"file:{db_path.as_posix()}?mode=rw",
        uri=True,
        isolation_level=None,
        timeout=5.0,
    )
    try:
        connection.execute("PRAGMA busy_timeout = 5000")
        columns_info = connection.execute("PRAGMA table_info(access)").fetchall()
        if not columns_info:
            return {
                "granted": False,
                "tcc_db": str(db_path),
                "service": TCC_KEYBOARD_NETWORK_SERVICE,
                "client": extension_id,
                "error": "TCC database has no access table",
            }
        delete_sql, delete_params, insert_sql, insert_params = (
            build_tcc_grant_statements(columns_info, extension_id, now=now)
        )
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(delete_sql, delete_params)
            connection.execute(insert_sql, insert_params)
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        schema_mode = (
            "auth_value"
            if any(str(row[1]) == "auth_value" for row in columns_info)
            else "legacy_allowed"
        )
        return {
            "granted": True,
            "tcc_db": str(db_path),
            "service": TCC_KEYBOARD_NETWORK_SERVICE,
            "client": extension_id,
            "schema": schema_mode,
        }
    finally:
        connection.close()


def _save_record(artifacts: Path | None, record: Mapping[str, Any]) -> None:
    if artifacts is None:
        return
    try:
        artifacts.mkdir(parents=True, exist_ok=True)
        (artifacts / PRESEED_RECORD_FILE).write_text(
            json.dumps(dict(record), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    except OSError:
        pass


def _load_record(artifacts: Path | None) -> dict[str, Any]:
    if artifacts is None:
        return {}
    path = artifacts / PRESEED_RECORD_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def preseed_simulator_data(
    udid: str,
    extension_id: str,
    *,
    devices_root: Path | None = None,
    artifacts: Path | None = None,
    now: int | None = None,
) -> dict[str, object]:
    """Write keyboard preferences and Full Access TCC entry directly to simulator data.

    Never raises on plist/SQLite errors: failures are captured in the returned record
    and `keyboard-preseed.json` so in-session verification falls back cleanly to UI.
    """
    record: dict[str, Any] = {
        "udid": udid,
        "extension_id": extension_id,
        "applied": False,
        "plists": None,
        "tcc": None,
        "errors": [],
    }
    try:
        record["plists"] = write_keyboard_plists(
            udid, extension_id, devices_root=devices_root
        )
    except (OSError, ValueError, plistlib.InvalidFileException) as error:
        record["errors"].append(f"plists: {retries.describe(error)}")

    try:
        tcc_result = grant_keyboard_full_access_tcc(
            udid, extension_id, devices_root=devices_root, now=now
        )
        record["tcc"] = tcc_result
        if not tcc_result.get("granted"):
            record["errors"].append(f"tcc: {tcc_result.get('error', 'not granted')}")
    except (OSError, sqlite3.Error) as error:
        record["errors"].append(f"tcc: {retries.describe(error)}")

    record["applied"] = bool(record["plists"] and (record["tcc"] or {}).get("granted"))
    _save_record(artifacts, record)
    return record


def record_preseed_verification(
    artifacts: Path | None,
    *,
    verified: bool,
    detail: str,
    fallback: bool,
) -> None:
    if artifacts is None:
        return
    record = _load_record(artifacts)
    record.update(
        verified=verified,
        verify_detail=detail,
        fallback_to_ui=fallback,
    )
    _save_record(artifacts, record)


def ensure_keyboard_with_fallback(
    *,
    preseed_enabled: bool,
    verify_preseed: Callable[[], tuple[bool, str]],
    fallback_enable: Callable[[], None],
    artifacts: Path | None = None,
    on_fallback: Callable[[str], None] | None = None,
) -> dict[str, object]:
    """Verify preseeded keyboard + Full Access in-session, falling back to UI if needed.

    WDA-death and CoreSimulator-wedge errors propagate immediately so `wda_recovery`
    can recover the session/simulator instead of treating an infrastructure failure as
    a preseed miss.
    """
    if not preseed_enabled:
        fallback_enable()
        return {
            "mode": "ui",
            "verified": False,
            "fallback": False,
            "detail": "preseed disabled",
        }

    try:
        ok, detail = verify_preseed()
    except BaseException as error:
        if (
            isinstance(error, wda_recovery.WDASessionLostError)
            or wda_recovery.is_wda_death_error(error)
            or wda_recovery.is_coresimulator_wedge_error(error)
        ):
            raise
        ok = False
        detail = retries.describe(error)

    if ok:
        record_preseed_verification(
            artifacts, verified=True, detail=detail, fallback=False
        )
        retries.announce(f"Preseeded TinyPY keyboard verified: {detail}")
        return {
            "mode": "preseed",
            "verified": True,
            "fallback": False,
            "detail": detail,
        }

    retries.record_retry(
        "preseed keyboard verification",
        1,
        2,
        detail,
        action="fallback_enable_keyboard",
    )
    record_preseed_verification(artifacts, verified=False, detail=detail, fallback=True)
    if on_fallback is not None:
        on_fallback(detail)
    fallback_enable()
    return {
        "mode": "preseed",
        "verified": False,
        "fallback": True,
        "detail": detail,
    }
