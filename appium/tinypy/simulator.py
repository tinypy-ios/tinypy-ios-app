import json
import os
import plistlib
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

try:
    from .retries import retry_call
except ImportError:
    # screen_device.py runs as a script and imports this file as a top-level module.
    from retries import retry_call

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
        return tuple(map(int, value.split(".iOS-")[1].split("-")))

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
