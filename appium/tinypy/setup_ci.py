"""Prepare the disposable GitHub Mac before running simulator scenarios."""

import os
import subprocess
import sys
import time
from pathlib import Path


def restart() -> None:
    for attempt in range(1, 5):
        subprocess.run(
            ["sudo", "killall", "-9", "com.apple.CoreSimulator.CoreSimulatorService"],
            stderr=subprocess.DEVNULL,
            check=False,
        )
        time.sleep(5)
        try:
            subprocess.run(
                ["xcrun", "simctl", "list", "devices", "available", "-j"],
                stdout=subprocess.DEVNULL,
                timeout=120,
                check=True,
            )
        except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as error:
            print(f"simctl list failed on attempt {attempt}/4: {error}", flush=True)
            continue
        print(f"simctl answered on attempt {attempt}", flush=True)
        return
    raise RuntimeError("simctl never answered")


def build() -> None:
    home = Path(os.environ.get("APPIUM_HOME") or Path.home() / ".appium")
    modules = home / "node_modules"
    # npm can hoist the driver's dependency into the top-level node_modules.
    for parent in (modules / "appium-xcuitest-driver/node_modules", modules):
        project = parent / "appium-webdriveragent/WebDriverAgent.xcodeproj"
        if project.is_dir():
            break
    else:
        raise FileNotFoundError(f"No WebDriverAgent.xcodeproj under {modules}")

    data = Path(os.environ["RUNNER_TEMP"]) / "TinyPY-WDA"
    print(f"Building {project} in {data}", flush=True)
    subprocess.run(
        [
            "xcodebuild",
            "build-for-testing",
            "-project",
            str(project),
            "-scheme",
            "WebDriverAgentRunner",
            "-destination",
            "generic/platform=iOS Simulator",
            "-derivedDataPath",
            str(data),
            "GCC_TREAT_WARNINGS_AS_ERRORS=0",
            "COMPILER_INDEX_STORE_ENABLE=NO",
        ],
        check=True,
    )
    products = data / "Build/Products/Debug-iphonesimulator"
    runner = products / "WebDriverAgentRunner-Runner.app"
    if not (runner / "PlugIns/WebDriverAgentRunner.xctest").is_dir():
        raise FileNotFoundError(f"Missing WDA test bundle in {runner}")
    with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as output:
        print(f"TINYPY_WDA_DERIVED_DATA={data}", file=output)


if __name__ == "__main__":
    operation = {"restart": restart, "build": build}[sys.argv[1]]
    started = time.monotonic()
    try:
        operation()
    finally:
        print(
            f"Simulator setup {operation.__name__} elapsed {time.monotonic() - started:.1f}s"
        )
