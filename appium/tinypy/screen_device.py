import json
import os
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

from simulator import simctl

DEVICES = {
    "largest": ("iPhone 18 Pro Max", "iPhone 17 Pro Max"),
    "standard": ("iPhone 17",),
    "smallest": ("iPhone 17e", "iPhone 16e", "iPhone SE (3rd generation)"),
    # The foldable: a near-square 7.6-inch inner screen and a 5.4-inch cover screen.
    "duo": ("iPhone Duo",),
    "duo-inner": ("iPhone Duo",),
}


def version(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split("."))


def run(role: str, download: str) -> int:
    artifacts = Path("artifacts/tinypy")
    artifacts.mkdir(parents=True, exist_ok=True)
    for item in ("devicetypes", "runtimes"):
        (artifacts / f"{item}.txt").write_text(
            simctl("list", item) + "\n", encoding="utf-8"
        )
    sdk = subprocess.check_output(
        ["xcrun", "--sdk", "iphonesimulator", "--show-sdk-version"],
        text=True,
        timeout=60,
    ).strip()
    runtimes = json.loads(simctl("list", "runtimes", "-j"))["runtimes"]
    compatible = [
        item
        for item in runtimes
        if item["isAvailable"]
        and ".iOS-" in item["identifier"]
        and version(item["version"])[:2] <= version(sdk)[:2]
    ]
    assert compatible, f"No installed iOS runtime compatible with SDK {sdk}"
    device_types = json.loads(simctl("list", "devicetypes", "-j"))["devicetypes"]
    types = {item["name"]: item["identifier"] for item in device_types}
    # The device profile names each screen and any fold or posture setting the
    # simulator offers; simctl's help shows whether a command can change it.
    for item in device_types:
        if item["name"] in DEVICES[role] and item.get("bundlePath"):
            profile = Path(item["bundlePath"]) / "Contents/Resources/profile.plist"
            (artifacts / "devicetype-profile.txt").write_text(
                subprocess.run(
                    ["plutil", "-p", str(profile)],
                    check=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=60,
                ).stdout,
                encoding="utf-8",
            )
            (artifacts / "simctl-help.txt").write_text(
                subprocess.run(
                    [
                        "sh",
                        "-c",
                        "xcrun simctl help; xcrun simctl help ui; xcrun simctl help io",
                    ],
                    check=False,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=60,
                ).stdout,
                encoding="utf-8",
            )
            break
    existing = json.loads(simctl("list", "devices", "available", "-j"))["devices"]
    # Runtimes that already hold simulators first (the one the typing test is proven
    # on), then newest; a runtime may not offer every phone model, so each is tried.
    compatible.sort(
        key=lambda item: (
            bool(existing.get(item["identifier"])),
            version(item["version"]),
        ),
        reverse=True,
    )
    selection = artifacts / "device-selection.txt"
    attempts = []
    for name in DEVICES[role]:
        device_type = types.get(name)
        if not device_type:
            attempts.append(f"{name}: no such device type")
            continue
        seed = None
        runtime_id = None
        for runtime in compatible:
            candidate = runtime["identifier"]
            if name in {item["name"] for item in existing.get(candidate, [])}:
                runtime_id = candidate
                break
            try:
                seed = simctl("create", name, device_type, candidate)
                runtime_id = candidate
                break
            except RuntimeError as error:
                attempts.append(f"{name} on {candidate}: {error}")
        if runtime_id is None:
            continue
        attempts.append(f"{name}: selected on {runtime_id}, SDK {sdk}")
        selection.write_text("\n".join(attempts) + "\n", encoding="utf-8")
        try:
            return subprocess.run(
                [sys.executable, str(Path(__file__).with_name("run_ci.py")), download],
                env={
                    **os.environ,
                    "TINYPY_E2E_DEVICE": name,
                    "TINYPY_E2E_SCREEN_ROLE": role,
                    "TINYPY_E2E_DUO_SCREEN": "inner"
                    if role == "duo-inner"
                    else "cover",
                },
                check=False,
            ).returncode
        finally:
            if seed:
                with suppress(RuntimeError, subprocess.TimeoutExpired):
                    simctl("delete", seed)
    selection.write_text("\n".join(attempts) + "\n", encoding="utf-8")
    raise RuntimeError(f"No simulator for {role}: {'; '.join(attempts)}")


if __name__ == "__main__":
    sys.exit(run(sys.argv[1], sys.argv[2]))
