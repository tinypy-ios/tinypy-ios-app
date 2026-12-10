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
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

try:
    from .retries import describe, record_retry, retry_call
except ImportError:
    # screen_device.py runs as a script and imports this file as a top-level module.
    from retries import describe, record_retry, retry_call

DEVICE_NAME = os.environ.get("TINYPY_E2E_DEVICE", "iPhone 17")
APPIUM_URL = "http://127.0.0.1:4723"
FOOTPRINT = re.compile(
    r"^\s*Physical footprint:\s*([\d.]+)\s*([KMGT]?i?B|[KMGT])\b", re.MULTILINE
)
UNIT_POWER = {"B": 0, "K": 1, "M": 2, "G": 3, "T": 4}


def simctl(*arguments: str, timeout: int = 60) -> str:
    result = subprocess.run(
        ["xcrun", "simctl", *arguments],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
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


def png_size(path: Path) -> tuple[int, int]:
    header = path.read_bytes()[16:24]
    return int.from_bytes(header[:4], "big"), int.from_bytes(header[4:], "big")


def choose_duo_screen(udid: str, artifacts: Path) -> None:
    """Give the iPhone Duo's primary screen the inner screen's size, unless asked not to.

    The Duo simulator boots on its 466 x 678 pt cover screen. simctl lists the
    inner screen too (2007 x 2853 px, 669 x 951 pt), but powering it on left it
    black and powering the cover screen off hung for two minutes: iOS stays on the
    cover screen. So the inner screen is stood in for by resizing the primary screen
    to the inner screen's pixel size. TINYPY_E2E_DUO_SCREEN=cover keeps the cover
    screen. Every step is written to duo-screens.txt and none is fatal.
    """
    wanted = os.environ.get("TINYPY_E2E_DUO_SCREEN", "inner")
    notes = [f"wanted: {wanted}"]

    def attempt(*arguments: str) -> str | None:
        try:
            output = simctl("io", udid, *arguments, timeout=120)
            notes.append(f"ok: io {' '.join(arguments)}")
            return output
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            notes.append(f"failed: io {' '.join(arguments)}: {error}")
            return None

    def primary_size(label: str) -> tuple[int, int] | None:
        shot = artifacts / f"duo-screen-{label}.png"
        if attempt("screenshot", "--display=1", str(shot)) is None:
            return None
        with suppress(OSError):
            return png_size(shot)
        return None

    listing = attempt("enumerate") or ""
    sizes: dict[str, tuple[int, int]] = {}
    for block in listing.split("Screen ID: ")[1:]:
        size = re.search(r"Pixel Size: \{(\d+), (\d+)\}", block)
        if "Screen Type: Integrated" in block and size:
            sizes[block.split()[0]] = (int(size.group(1)), int(size.group(2)))
    notes.append(f"integrated screens: {sizes}")
    before = primary_size("before")
    notes.append(f"primary before: {before}")
    inner = max(sizes.values(), key=lambda size: size[0] * size[1], default=None)
    if wanted == "inner" and inner and before and inner != before:
        width, height = inner
        for geometry in (f"{width}x{height}@3", f"{width // 3}x{height // 3}@3"):
            attempt("screenConfig", "--display=1", "geometry", geometry)
            time.sleep(5)
            after = primary_size("after")
            notes.append(f"primary after {geometry}: {after}")
            if after and after != before:
                break
    (artifacts / "duo-screens.txt").write_text(
        "\n".join(notes) + "\n", encoding="utf-8"
    )


def wait_for_boot(udid: str, pause: float = 10) -> None:
    """Block until the simulator has booted.

    `simctl bootstatus` itself once crashed inside CoreSimulator (an
    NSInternalInconsistencyException about `devicePair`) while the simulator was
    fine, so a call that exits with an error is repeated, three calls in all. A call
    that runs into its timeout is not: then the simulator is not booting.
    """
    retry_call(
        lambda: simctl("bootstatus", udid, "-b", timeout=600),
        "simctl bootstatus",
        errors=(RuntimeError,),
        between=lambda: time.sleep(pause),
    )


def set_appearance(udid: str, wanted: str, reads: int = 5, pause: float = 2) -> str:
    """Switch the simulator to `wanted` (light or dark) and confirm it by reading it back.

    `simctl ui <udid> appearance` printed nothing once right after the switch, so the
    value is read up to `reads` times, `pause` seconds apart. If none of them shows
    `wanted`, the appearance is set once more and read the same number of times. A first
    read that is empty or wrong is recorded as a retry. Returns what simctl printed.
    """

    def switch() -> None:
        for _ in range(4):
            # simctl hangs now and then on the CI runner.
            with suppress(RuntimeError, subprocess.TimeoutExpired):
                simctl("ui", udid, "appearance", wanted, timeout=30)
                return
            time.sleep(5)

    actual = ""
    for setting in (1, 2):
        switch()
        for read in range(1, reads + 1):
            actual = ""
            with suppress(RuntimeError, subprocess.TimeoutExpired):
                actual = simctl("ui", udid, "appearance", timeout=30)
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


@dataclass(frozen=True)
class Simulator:
    udid: str
    runtime: str
    bundle_id: str
    extension_id: str
    extension_path: Path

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
                log.write(f"$ {' '.join(command)}\n")
                try:
                    result = subprocess.run(
                        command, capture_output=True, text=True, timeout=30, check=False
                    )
                except (OSError, subprocess.TimeoutExpired) as error:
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


@contextmanager
def boot_simulator(app: Path, artifacts: Path) -> Generator[Simulator, None, None]:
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
    try:
        simctl("boot", udid)
        wait_for_boot(udid)
        if DEVICE_NAME.startswith("iPhone Duo"):
            choose_duo_screen(udid, artifacts)
        simctl("install", udid, str(app), timeout=600)
        installed = Path(
            simctl("get_app_container", udid, bundle_id, "app", timeout=300)
        )
        yield Simulator(
            udid,
            runtime,
            bundle_id,
            extension["CFBundleIdentifier"],
            installed / "PlugIns/Rime.appex" / extension["CFBundleExecutable"],
        )
    finally:
        with suppress(OSError):
            collect_keyboard_logs(udid, artifacts)
        with (artifacts / "simulator-cleanup.txt").open("w", encoding="utf-8") as log:
            for action in ("shutdown", "delete"):
                try:
                    simctl(action, udid)
                except (RuntimeError, subprocess.TimeoutExpired) as error:
                    log.write(f"{error}\n")
                    if action == "delete":
                        raise


@contextmanager
def appium_server(artifacts: Path) -> Generator[str, None, None]:
    with (artifacts / "appium.log").open("w", encoding="utf-8") as log:
        server = subprocess.Popen(
            ["appium", "--address", "127.0.0.1", "--port", "4723"],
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
