import json
import os
import plistlib
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

try:
    from . import keyboard_preseed
    from .retries import announce, describe, record_retry, retry_call
except ImportError:
    # screen_device.py runs as a script and imports this file as a top-level module.
    import keyboard_preseed
    from retries import announce, describe, record_retry, retry_call

DEVICE_NAME = os.environ.get("TINYPY_E2E_DEVICE", "iPhone 17")
APPIUM_URL = "http://127.0.0.1:4723"
FOOTPRINT = re.compile(
    r"^\s*Physical footprint:\s*([\d.]+)\s*([KMGT]?i?B|[KMGT])\b", re.MULTILINE
)
UNIT_POWER = {"B": 0, "K": 1, "M": 2, "G": 3, "T": 4}
CORESIMULATOR_SERVICE = "com.apple.CoreSimulator.CoreSimulatorService"
CORESIMULATOR_UI_CLIENTS = ("Simulator", "DeviceHub")

_simctl_wedge: dict[str, str | None] = {"reason": None}


class CoreSimulatorWedgedError(RuntimeError):
    """Raised when CoreSimulator is wedged and subsequent simctl calls fast-skip."""


def is_simctl_wedged() -> bool:
    return _simctl_wedge["reason"] is not None


def simctl_wedge_reason() -> str | None:
    return _simctl_wedge["reason"]


def mark_simctl_wedged(reason: str) -> None:
    if _simctl_wedge["reason"] is None:
        _simctl_wedge["reason"] = reason


def clear_simctl_wedged() -> None:
    _simctl_wedge["reason"] = None


def simctl(
    *arguments: str, timeout: float = 180, allow_when_wedged: bool = False
) -> str:
    # 180 s: on a loaded free runner (December 2026) list and delete took over 60 s.
    if not allow_when_wedged and is_simctl_wedged():
        raise CoreSimulatorWedgedError(
            f"Skipped simctl {' '.join(arguments)}: CoreSimulator already wedged "
            f"({simctl_wedge_reason()})"
        )
    try:
        result = subprocess.run(
            ["xcrun", "simctl", *arguments],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        mark_simctl_wedged(f"simctl {' '.join(arguments)} timed out after {timeout}s")
        raise
    if result.returncode:
        raise RuntimeError(f"simctl {' '.join(arguments)}: {result.stderr.strip()}")
    return result.stdout.strip()


def collect_keyboard_logs(udid: str, artifacts: Path) -> None:
    """Copy the keyboard's own log (its stderr, log.txt in its data folder) off the simulator.

    The lines starting with "layout" give the screen the keyboard measured, the main screen,
    the keyboard view's size and whether iOS drew its globe; they go to keyboard-layout.txt.
    """
    containers = (
        Path.home()
        / "Library/Developer/CoreSimulator/Devices"
        / udid
        / "data/Containers"
    )
    layout = []
    for number, log in enumerate(sorted(containers.rglob("log.txt"))):
        text = log.read_bytes()[-1_000_000:].decode("utf-8", "replace")
        (artifacts / f"keyboard-log-{number}.txt").write_text(
            f"{log}\n{text}", encoding="utf-8"
        )
        layout += [line for line in text.splitlines() if "layout screen=" in line]
    (artifacts / "keyboard-layout.txt").write_text(
        "\n".join(layout) + "\n", encoding="utf-8"
    )


def wait_for_boot(
    udid: str,
    pause: float = 10,
    *,
    timeout: float = 600,
    attempts: int = 3,
    simctl_fn: Callable[..., str] | None = None,
) -> None:
    """Block until the simulator has booted.

    `simctl bootstatus` itself once crashed inside CoreSimulator (an
    NSInternalInconsistencyException about `devicePair`) while the simulator was
    fine, so a call that exits with an error is repeated, three calls in all. A call
    that runs into its timeout is not: then the simulator is not booting.
    """
    exec_simctl = simctl if simctl_fn is None else simctl_fn
    retry_call(
        lambda: exec_simctl("bootstatus", udid, "-b", timeout=timeout),
        "simctl bootstatus",
        errors=(RuntimeError,),
        attempts=attempts,
        between=lambda: time.sleep(pause),
    )


CALM_LOAD = 40.0


def wait_until_calm(
    limit: float = 1500,
    pause: float = 30,
    *,
    load: Callable[[], float] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> bool:
    """Wait until the Mac's one-minute load stays under CALM_LOAD, two reads in a row.

    A fresh simulator starts hundreds of background processes. On a free 3-core runner
    they push the load past 400 for about 13 minutes after `bootstatus` reports the boot
    finished (measured 2026-12-22), and simctl and WebDriverAgent time out meanwhile.
    Returns False when `limit` seconds pass first; the scenario then starts anyway.
    """
    read = load or (lambda: os.getloadavg()[0])
    started = clock()
    calm = 0
    while True:
        value = read()
        calm = calm + 1 if value < CALM_LOAD else 0
        waited = clock() - started
        if calm >= 2 or waited >= limit:
            settled = calm >= 2
            announce(
                f"Mac load {value:.0f} after waiting {waited:.0f}s"
                f"{'' if settled else ' (never settled)'}"
            )
            return settled
        sleep(pause)


def set_appearance(udid: str, wanted: str, reads: int = 5, pause: float = 2) -> str:
    """Switch the simulator to `wanted` (light or dark) and confirm it by reading it back.

    `simctl ui <udid> appearance` printed nothing once right after the switch, so the
    value is read up to `reads` times, `pause` seconds apart. If none of them shows
    `wanted`, the appearance is set once more and read the same number of times. A first
    read that is empty or wrong is recorded as a retry. Returns what simctl printed.
    """

    def switch() -> None:
        for _ in range(4):
            # simctl hangs now and then on the CI runner, but once CoreSimulator is
            # marked wedged we must fail fast instead of burning minutes in retries.
            try:
                simctl("ui", udid, "appearance", wanted, timeout=30)
                return
            except CoreSimulatorWedgedError:
                raise
            except (RuntimeError, subprocess.TimeoutExpired):
                if is_simctl_wedged():
                    raise
            time.sleep(5)

    actual = ""
    for setting in (1, 2):
        switch()
        for read in range(1, reads + 1):
            actual = ""
            try:
                actual = simctl("ui", udid, "appearance", timeout=30)
            except CoreSimulatorWedgedError:
                raise
            except (RuntimeError, subprocess.TimeoutExpired):
                if is_simctl_wedged():
                    raise
            if actual.casefold().rstrip(".").split()[-1:] == [wanted]:
                return actual
            if setting == read == 1:
                record_retry(
                    f"simctl ui appearance {wanted}",
                    1,
                    2 * reads,
                    f"read {actual!r}, not {wanted!r}",
                )
            time.sleep(pause)
    raise AssertionError(f"Simulator did not enter {wanted} appearance: {actual!r}")


def has_sample(sample: object) -> bool:
    """Whether `sample` is a memory sample with a process and a footprint."""
    return (
        isinstance(sample, dict)
        and sample.get("pid") is not None
        and sample.get("physical_footprint_bytes") is not None
    )


def memory_sample(take: Callable[[], dict], phase: str, pause: float = 2) -> dict:
    """Take one memory sample; a failed one is taken once more after `pause` seconds.

    `take()` returns the sample or raises. A sample that still has no pid or footprint
    the second time is returned as `{"error": "..."}`: the scenario goes on, and the
    checks below note the comparison they could not make.
    """
    reason = ""
    for attempt in (1, 2):
        try:
            sample = take()
        except (AssertionError, OSError, subprocess.SubprocessError) as error:
            reason = describe(error)
        else:
            if has_sample(sample):
                return sample
            reason = f"sample without pid or footprint: {sample!r}"
        if attempt == 1:
            record_retry(f"memory sample {phase}", 1, 2, reason)
            time.sleep(pause)
    return {"error": reason}


def note_skipped(memory: dict, check: str, phase: str) -> None:
    note = f"{check}, {phase}: no sample"
    skipped = memory.setdefault("skipped", [])
    if note not in skipped:
        skipped.append(note)


def expect_one_process(memory: dict, phases: tuple[str, ...]) -> None:
    """Fail if the samples of `phases` came from different keyboard processes.

    A phase without a sample is left out and noted in `memory["skipped"]`.
    """
    pids = {}
    for phase in phases:
        sample = memory.get(phase)
        if has_sample(sample):
            pids[phase] = sample["pid"]
        else:
            note_skipped(memory, "restart check", phase)
    assert len(set(pids.values())) <= 1, f"Keyboard extension restarted: {pids}"


def expect_within_budget(
    memory: dict, phases: tuple[str, ...], budget: int, required: tuple[str, ...]
) -> None:
    """Fail if a sample of `phases` is over `budget` bytes.

    A phase whose sample failed (`{"error": ...}`) is noted in `memory["skipped"]` and
    tolerated. A phase that was never sampled is not, and neither is a run in which
    none of the `required` phases has a sample: then nothing shows the budget held.
    """
    over = []
    for phase in phases:
        sample = memory.get(phase)
        assert isinstance(sample, dict), f"{phase}: memory was never sampled"
        if not has_sample(sample):
            note_skipped(memory, "budget check", phase)
        elif sample["physical_footprint_bytes"] > budget:
            over.append(
                f"{phase}: {sample.get('physical_footprint_mib')} MiB exceeds the "
                f"{budget // 1024**2} MiB budget"
            )
    assert not over, "; ".join(over)
    errors = {phase: (memory.get(phase) or {}).get("error") for phase in required}
    assert any(has_sample(memory.get(phase)) for phase in required), (
        f"No memory sample for any of {required}: {errors}"
    )


def read_plist(path: Path) -> dict:
    with path.open("rb") as source:
        return plistlib.load(source)


@dataclass
class Simulator:
    udid: str
    runtime: str
    bundle_id: str
    extension_id: str
    extension_path: Path
    display_id: int | None = None
    app_path: Path | None = None
    device_type: str | None = None
    extension_executable: str | None = None
    preseed_keyboard: bool = False
    tracked_udids: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.udid not in self.tracked_udids:
            self.tracked_udids.append(self.udid)

    @property
    def extra_udids(self) -> list[str]:
        return [item for item in self.tracked_udids if item != self.udid]

    def replace_device(self, udid: str, extension_path: Path) -> None:
        """Update this handle in place after recreating a wedged simulator."""
        if udid not in self.tracked_udids:
            self.tracked_udids.append(udid)
        self.udid = udid
        self.extension_path = extension_path

    def capture_display(self, target: Path, *, timeout: int = 30) -> None:
        display = () if self.display_id is None else (f"--display={self.display_id}",)
        simctl("io", self.udid, "screenshot", *display, str(target), timeout=timeout)

    def app_group(self) -> Path:
        identifier = read_plist(self.extension_path.parent / "Info.plist")[
            "TinyPYAppGroupIdentifier"
        ]
        root = (
            Path.home()
            / "Library/Developer/CoreSimulator/Devices"
            / self.udid
            / "data/Containers/Shared/AppGroup"
        )
        for metadata in root.glob(
            "*/.com.apple.mobile_container_manager.metadata.plist"
        ):
            if read_plist(metadata).get("MCMMetadataIdentifier") == identifier:
                return metadata.parent
        raise FileNotFoundError(
            f"Simulator App Group container not found for {identifier}"
        )

    def keyboard_pid(self) -> int:
        output = subprocess.check_output(
            ["ps", "axww", "-o", "pid=,command="], text=True
        )
        for line in output.splitlines():
            fields = line.strip().split(maxsplit=1)
            if len(fields) != 2:
                continue
            pid, command = fields
            if command == str(self.extension_path) or command.startswith(
                f"{self.extension_path} "
            ):
                return int(pid)
        raise AssertionError(
            f"Visible keyboard has no process at {self.extension_path}"
        )

    def memory(self, folder: Path, phase: str) -> dict:
        pid = self.keyboard_pid()
        commands = (
            ["xcrun", "simctl", "spawn", self.udid, "footprint", str(pid)],
            ["/usr/bin/footprint", str(pid)],
            ["/usr/bin/vmmap", "-summary", str(pid)],
        )
        with (folder / f"{phase}-memory.txt").open("w", encoding="utf-8") as log:
            # The tools fail now and then on a busy runner; three rounds.
            for command in commands * 3:
                is_simctl_cmd = len(command) >= 2 and command[1] == "simctl"
                if is_simctl_cmd and is_simctl_wedged():
                    log.write(
                        f"$ {' '.join(command)}\n"
                        f"Skipped: CoreSimulator already wedged ({simctl_wedge_reason()})\n"
                    )
                    continue
                log.write(f"$ {' '.join(command)}\n")
                try:
                    result = subprocess.run(
                        command, capture_output=True, text=True, timeout=30, check=False
                    )
                except subprocess.TimeoutExpired as error:
                    if is_simctl_cmd:
                        mark_simctl_wedged(
                            f"simctl spawn footprint timed out after {error.timeout}s"
                        )
                    log.write(f"{error}\n")
                    continue
                except OSError as error:
                    log.write(f"{error}\n")
                    continue
                log.write(f"{result.stdout}\n{result.stderr}\n")
                match = FOOTPRINT.search(result.stdout)
                if result.returncode == 0 and match:
                    amount, unit = match.groups()
                    byte_count = round(float(amount) * 1024 ** UNIT_POWER[unit[0]])
                    assert byte_count > 0, f"Invalid physical footprint: {match[0]}"
                    return {
                        "pid": pid,
                        "command": command,
                        "reported": f"{amount} {unit}",
                        "physical_footprint_bytes": byte_count,
                        "physical_footprint_mib": round(byte_count / 1024**2, 2),
                    }
        raise AssertionError(f"Cannot measure footprint of PID {pid}; see {log.name}")


def apply_keyboard_preseed(
    udid: str,
    extension_id: str,
    *,
    artifacts: Path | None = None,
    devices_root: Path | None = None,
    simctl_fn: Callable[..., str] = simctl,
    wait_boot_fn: Callable[[str], None] = wait_for_boot,
    preseed_fn: Callable[..., dict[str, object]] = (
        keyboard_preseed.preseed_simulator_data
    ),
) -> dict[str, object]:
    """Shut down `udid`, write keyboard prefs + TCC grant directly, and boot again."""
    try:
        simctl_fn("shutdown", udid, timeout=60)
    except RuntimeError as error:
        if "current state: shutdown" not in str(error).casefold():
            raise
    record = preseed_fn(
        udid, extension_id, devices_root=devices_root, artifacts=artifacts
    )
    announce(
        f"Keyboard preseed written for {udid} "
        f"(applied={record.get('applied')}, errors={record.get('errors')})"
    )
    simctl_fn("boot", udid, timeout=60)
    started = time.monotonic()
    announce(f"Waiting for simctl bootstatus {udid} -b after keyboard preseed")
    wait_boot_fn(udid)
    announce(f"Preseeded simulator {udid} booted in {time.monotonic() - started:.1f}s")
    return record


def restart_coresimulator_service(
    *,
    max_seconds: float = 180.0,
    pause: float = 5.0,
    attempts: int = 4,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Force-kill CoreSimulatorService and Simulator/DeviceHub and wait for simctl."""
    started = clock()
    deadline = started + max(0.0, max_seconds)

    def remaining() -> float:
        return max(0.0, deadline - clock())

    last_error = "no attempts ran"
    for attempt in range(1, attempts + 1):
        rem = remaining()
        if rem <= 0:
            break
        kill_timeout = min(15.0, rem)
        try:
            service_kill = run(
                ["sudo", "killall", "-9", CORESIMULATOR_SERVICE],
                capture_output=True,
                text=True,
                timeout=kill_timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            service_kill = None
        if service_kill is None or service_kill.returncode not in (0, 1):
            rem = remaining()
            if rem > 0:
                with suppress(OSError, subprocess.TimeoutExpired):
                    run(
                        ["killall", "-9", CORESIMULATOR_SERVICE],
                        capture_output=True,
                        text=True,
                        timeout=min(15.0, rem),
                        check=False,
                    )
        for client in CORESIMULATOR_UI_CLIENTS:
            rem = remaining()
            if rem <= 0:
                break
            with suppress(OSError, subprocess.TimeoutExpired):
                run(
                    ["killall", "-9", client],
                    capture_output=True,
                    text=True,
                    timeout=min(15.0, rem),
                    check=False,
                )

        rem = remaining()
        if rem <= 0:
            break
        if pause > 0:
            sleep(min(pause, rem))

        rem = remaining()
        if rem <= 0:
            break
        try:
            probe = run(
                ["xcrun", "simctl", "list", "devices", "available", "-j"],
                capture_output=True,
                text=True,
                timeout=min(60.0, rem),
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            last_error = f"simctl list timed out after {error.timeout}s"
            announce(
                f"CoreSimulator restart attempt {attempt}/{attempts}: {last_error}"
            )
            continue
        except OSError as error:
            last_error = describe(error)
            announce(
                f"CoreSimulator restart attempt {attempt}/{attempts}: {last_error}"
            )
            continue

        if probe.returncode == 0:
            try:
                parsed = json.loads(probe.stdout or "{}")
            except ValueError as error:
                last_error = f"invalid simctl list JSON: {error}"
                continue
            if isinstance(parsed, dict) and isinstance(parsed.get("devices"), dict):
                clear_simctl_wedged()
                announce(
                    f"CoreSimulator service answered on attempt {attempt}/{attempts}"
                )
                return {"attempt": attempt, "devices": parsed["devices"]}
            last_error = "simctl list returned unexpected payload"
        else:
            last_error = (
                f"simctl list exited {probe.returncode}: {(probe.stderr or '').strip()}"
            )
            announce(
                f"CoreSimulator restart attempt {attempt}/{attempts}: {last_error}"
            )

    reason = (
        f"CoreSimulator service did not answer within {max_seconds:.0f}s ({last_error})"
    )
    mark_simctl_wedged(reason)
    raise RuntimeError(reason)


def _device_exists(devices: dict[str, Any], udid: str) -> bool:
    for entries in devices.values():
        if isinstance(entries, list) and any(
            isinstance(entry, dict) and entry.get("udid") == udid for entry in entries
        ):
            return True
    return False


def recover_simulator_device(
    simulator: Simulator,
    artifacts: Path,
    *,
    max_seconds: float = 600.0,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    simctl_fn: Callable[..., str] | None = None,
    preseed_fn: Callable[..., dict[str, object]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Restart CoreSimulator and boot `simulator` (or recreate it with app + preseed)."""
    started = clock()
    deadline = started + max(0.0, max_seconds)
    exec_simctl = simctl if simctl_fn is None else simctl_fn
    exec_preseed = (
        keyboard_preseed.preseed_simulator_data if preseed_fn is None else preseed_fn
    )

    def remaining(what: str) -> float:
        rem = deadline - clock()
        if rem <= 0:
            raise TimeoutError(
                f"CoreSimulator device recovery exceeded {max_seconds:.0f}s "
                f"budget before {what}"
            )
        return rem

    def boot_and_wait(udid: str) -> None:
        rem = remaining(f"boot {udid}")
        try:
            exec_simctl("boot", udid, timeout=min(60.0, rem))
        except RuntimeError as error:
            if "current state: booted" not in str(error).casefold():
                raise
        rem = remaining(f"boot wait {udid}")
        wait_for_boot(
            udid,
            pause=0,
            timeout=min(240.0, rem),
            attempts=1,
            simctl_fn=exec_simctl,
        )

    service_info = restart_coresimulator_service(
        max_seconds=min(180.0, remaining("restart CoreSimulatorService")),
        run=run,
        sleep=sleep,
        clock=clock,
    )
    devices = service_info["devices"]
    record: dict[str, Any] = {
        "previous_udid": simulator.udid,
        "service_restart_attempt": service_info["attempt"],
        "recreated": False,
        "udid": simulator.udid,
        "preseed_applied": False,
    }

    same_device_error: str | None = None
    if _device_exists(devices, simulator.udid):
        try:
            boot_and_wait(simulator.udid)
            rem = remaining("verify app container")
            try:
                installed = Path(
                    exec_simctl(
                        "get_app_container",
                        simulator.udid,
                        simulator.bundle_id,
                        "app",
                        timeout=min(60.0, rem),
                    )
                )
            except RuntimeError:
                if simulator.app_path is None:
                    raise
                rem = remaining("reinstall app on recovered simulator")
                exec_simctl(
                    "install",
                    simulator.udid,
                    str(simulator.app_path),
                    timeout=min(180.0, rem),
                )
                rem = remaining("resolve reinstalled app container")
                installed = Path(
                    exec_simctl(
                        "get_app_container",
                        simulator.udid,
                        simulator.bundle_id,
                        "app",
                        timeout=min(60.0, rem),
                    )
                )
            executable = simulator.extension_executable or simulator.extension_path.name
            simulator.extension_path = installed / "PlugIns/Rime.appex" / executable
            record["elapsed_seconds"] = round(max(0.0, clock() - started), 2)
            with suppress(OSError):
                (artifacts / "simulator-recovery.json").write_text(
                    json.dumps(record, indent=2) + "\n", encoding="utf-8"
                )
            return record
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            same_device_error = describe(error)
            record["same_device_error"] = same_device_error
    else:
        record["same_device_error"] = f"UDID {simulator.udid} missing after restart"

    if simulator.device_type is None or simulator.app_path is None:
        raise RuntimeError(
            f"Cannot recreate simulator after CoreSimulator restart "
            f"({record['same_device_error']}): missing device_type or app_path"
        )

    rem = remaining("create replacement simulator")
    new_udid = exec_simctl(
        "create",
        f"TinyPY E2E {uuid4().hex[:8]}",
        simulator.device_type,
        simulator.runtime,
        timeout=min(60.0, rem),
    )
    boot_and_wait(new_udid)
    rem = remaining("install app on replacement simulator")
    exec_simctl("install", new_udid, str(simulator.app_path), timeout=min(180.0, rem))
    rem = remaining("resolve replacement app container")
    installed = Path(
        exec_simctl(
            "get_app_container",
            new_udid,
            simulator.bundle_id,
            "app",
            timeout=min(60.0, rem),
        )
    )
    executable = simulator.extension_executable or simulator.extension_path.name
    new_extension_path = installed / "PlugIns/Rime.appex" / executable
    if simulator.preseed_keyboard:
        rem = remaining("shutdown replacement simulator for preseed")
        try:
            exec_simctl("shutdown", new_udid, timeout=min(60.0, rem))
        except RuntimeError as error:
            if "current state: shutdown" not in str(error).casefold():
                raise
        preseed_record = exec_preseed(
            new_udid, simulator.extension_id, artifacts=artifacts
        )
        record["preseed_applied"] = bool(preseed_record.get("applied"))
        boot_and_wait(new_udid)

    simulator.replace_device(new_udid, new_extension_path)
    record.update(
        recreated=True,
        udid=new_udid,
        elapsed_seconds=round(max(0.0, clock() - started), 2),
    )
    with suppress(OSError):
        (artifacts / "simulator-recovery.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8"
        )
    return record


@contextmanager
def boot_simulator(
    app: Path,
    artifacts: Path,
    *,
    preseed_keyboard: bool | None = None,
) -> Generator[Simulator, None, None]:
    clear_simctl_wedged()
    on_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    should_preseed = (
        keyboard_preseed.is_preseed_enabled()
        if preseed_keyboard is None
        else preseed_keyboard
    )
    bundle_id = read_plist(app / "Info.plist")["CFBundleIdentifier"]
    extension = read_plist(app / "PlugIns/Rime.appex/Info.plist")
    devices = json.loads(simctl("list", "devices", "available", "-j"))["devices"]
    runtimes = [
        runtime
        for runtime, entries in devices.items()
        if ".iOS-" in runtime and any(entry["name"] == DEVICE_NAME for entry in entries)
    ]
    assert runtimes, f"No installed runtime has a {DEVICE_NAME} simulator"

    def version(value: str) -> tuple[int, ...]:
        # Device-specific runtimes carry a suffix: iOS-27-2-iPhone19-4 (the iPhone Duo's).
        parts = value.split(".iOS-")[1].split("-")
        numbers = []
        for part in parts:
            if not part.isdigit():
                break
            numbers.append(int(part))
        return tuple(numbers)

    # WebDriverAgent is built with the active Xcode, which cannot target a runtime
    # newer than its own SDK (Xcode 27.1 refuses an iOS 27.2 simulator).
    sdk = subprocess.run(
        ["xcrun", "--sdk", "iphonesimulator", "--show-sdk-version"],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout.strip()
    limit = tuple(map(int, sdk.split(".")))[:2]
    buildable = [value for value in runtimes if version(value)[:2] <= limit]
    (artifacts / "simulator-runtimes.txt").write_text(
        f"sdk={sdk}\navailable={sorted(runtimes)}\nbuildable={sorted(buildable)}\n",
        encoding="utf-8",
    )
    assert buildable, f"No {DEVICE_NAME} runtime at or below SDK {sdk}: {runtimes}"
    runtime = max(buildable, key=version)
    device_types = json.loads(simctl("list", "devicetypes", "-j"))["devicetypes"]
    device_type = next(
        item["identifier"] for item in device_types if item["name"] == DEVICE_NAME
    )
    udid = simctl("create", f"TinyPY E2E {uuid4().hex[:8]}", device_type, runtime)
    tracked_udids = [udid]
    try:
        simctl("boot", udid)
        started = time.monotonic()
        announce(f"Waiting for simctl bootstatus {udid} -b")
        wait_for_boot(udid)
        announce(f"Simulator {udid} booted in {time.monotonic() - started:.1f}s")
        if on_ci:
            wait_until_calm()
        simctl("install", udid, str(app), timeout=600)
        # Grant the microphone up front: a voice hold otherwise leaves the system
        # prompt over the app's recorder sheet, and no scenario tests the prompt.
        with suppress(RuntimeError, subprocess.SubprocessError):
            simctl("privacy", udid, "grant", "microphone", bundle_id, timeout=60)
        installed = Path(
            simctl("get_app_container", udid, bundle_id, "app", timeout=300)
        )
        if should_preseed:
            apply_keyboard_preseed(
                udid, extension["CFBundleIdentifier"], artifacts=artifacts
            )
            if on_ci:
                wait_until_calm()
        yield Simulator(
            udid,
            runtime,
            bundle_id,
            extension["CFBundleIdentifier"],
            installed / "PlugIns/Rime.appex" / extension["CFBundleExecutable"],
            app_path=app,
            device_type=device_type,
            extension_executable=extension["CFBundleExecutable"],
            preseed_keyboard=should_preseed,
            tracked_udids=tracked_udids,
        )
    finally:
        active_udid = tracked_udids[-1]
        with suppress(OSError):
            collect_keyboard_logs(active_udid, artifacts)
        all_udids = list(dict.fromkeys(tracked_udids))
        with (artifacts / "simulator-cleanup.txt").open("w", encoding="utf-8") as log:
            for target_udid in all_udids:
                for action in ("shutdown", "delete"):
                    try:
                        simctl(action, target_udid)
                    except (RuntimeError, subprocess.TimeoutExpired) as error:
                        # A simulator left behind on a throwaway runner costs nothing;
                        # failing a scenario that already finished over it hid real results.
                        log.write(f"{error}\n")


@contextmanager
def appium_server(artifacts: Path) -> Generator[str, None, None]:
    with (artifacts / "appium.log").open("w", encoding="utf-8") as log:
        server = subprocess.Popen(
            [
                "appium",
                "--address",
                "127.0.0.1",
                "--port",
                "4723",
                "--keep-alive-timeout",
                "1200",
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            for _ in range(180):
                assert server.poll() is None, f"Appium exited; see {log.name}"
                try:
                    with urllib.request.urlopen(
                        f"{APPIUM_URL}/status", timeout=1
                    ) as reply:
                        if json.load(reply)["value"]["ready"]:
                            break
                except (TimeoutError, urllib.error.URLError):
                    pass
                time.sleep(1)
            else:
                raise AssertionError(f"Appium is not ready; see {log.name}")
            yield APPIUM_URL
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
