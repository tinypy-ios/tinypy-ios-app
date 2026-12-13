"""Collect crash reports of the TinyPY app and keyboard after a simulator scenario.

A simulator process that crashes leaves an .ips report in the Mac's
~/Library/Logs/DiagnosticReports. The scenarios end the keyboard on purpose with
SIGKILL or _exit, which leave none, so any report here is a real crash, with one
exception: the shared GitHub Mac can starve the simulator, and FrontBoard then kills
the background main app for a slow scene update (0x8BADF00D) although the app itself
used almost no CPU. Those reports are kept and listed as host-starved, and do not fail
the check unless 3 or more occur in one job. Any keyboard report, another watchdog
event, or a main-app kill that used real CPU still fails.

    crash_reports.py collect <artifacts>   copy the reports, write crashes.json
    crash_reports.py check <artifacts>     exit 1 if crashes.json lists a report
"""

import json
import re
import shutil
import sys
from pathlib import Path

REPORTS = Path.home() / "Library/Logs/DiagnosticReports"
BUNDLE_PREFIX = "app.tinypy.ios"
PROCESS_NAMES = ("Rime", "Fcitx5")
SUFFIXES = (".ips", ".crash")
SUMMARY = "crashes.json"
MAIN_APP = "app.tinypy.ios"
WATCHDOG_CODE = 0x8BADF00D
WATCHDOG_EVENT = "scene-update"
STARVED_APP_CPU = 10  # percent of the wall clock the app itself got
STARVED_HOST_CPU = 90  # percent the whole simulator host was busy
HOST_STARVED_FAIL_COUNT = 3  # repeated host-starved kills in one job need a look


def header(path: Path) -> dict:
    """The first line of an .ips report is a JSON object naming the process."""
    try:
        with path.open(encoding="utf-8", errors="replace") as source:
            values = json.loads(source.readline())
    except (OSError, ValueError):
        return {}
    return values if isinstance(values, dict) else {}


def is_tinypy(path: Path) -> bool:
    if path.suffix not in SUFFIXES:
        return False
    values = header(path)
    bundle = str(values.get("bundleID") or "")
    name = str(values.get("app_name") or values.get("name") or "")
    return (
        bundle.startswith(BUNDLE_PREFIX)
        or name in PROCESS_NAMES
        or path.name.startswith(tuple(f"{process}-" for process in PROCESS_NAMES))
    )


def body(path: Path) -> dict:
    """The rest of an .ips report is one JSON object with the termination details."""
    try:
        with path.open(encoding="utf-8", errors="replace") as source:
            source.readline()
            values = json.loads(source.read())
    except (OSError, ValueError):
        return {}
    return values if isinstance(values, dict) else {}


def host_starved(path: Path) -> bool:
    """A background scene-update watchdog kill of the main app on a starved host."""
    if str(header(path).get("bundleID") or "") != MAIN_APP:
        return False
    termination = body(path).get("termination") or {}
    if (
        termination.get("namespace") != "FRONTBOARD"
        or termination.get("code") != WATCHDOG_CODE
    ):
        return False
    reasons = " ".join(str(reason) for reason in termination.get("reasons") or [])
    if "ProcessVisibility: Background" not in reasons:
        return False
    if not re.search(
        rf"(?:^|\s)WatchdogEvent:\s*{re.escape(WATCHDOG_EVENT)}(?:\s|$)",
        reasons,
    ):
        return False
    total = re.search(r"Elapsed total CPU time[^,]*,[^%]*?(\d+)% CPU", reasons)
    app = re.search(r"Elapsed application CPU time[^,]*,\s*(\d+)% CPU", reasons)
    if not total or not app:
        return False
    return (
        int(app.group(1)) <= STARVED_APP_CPU and int(total.group(1)) >= STARVED_HOST_CPU
    )


def collect(reports: Path, artifacts: Path) -> list[dict]:
    found = sorted(path for path in reports.rglob("*") if is_tinypy(path))
    target = artifacts / "crashes"
    entries = []
    for path in found:
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target / path.name)
        values = header(path)
        entries.append(
            {
                "file": f"crashes/{path.name}",
                "process": values.get("app_name") or values.get("name"),
                "bundle": values.get("bundleID"),
                "time": values.get("timestamp"),
                "bug_type": values.get("bug_type"),
                "host_starved": host_starved(path),
            }
        )
    host_starved_count = sum(1 for entry in entries if entry["host_starved"])
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / SUMMARY).write_text(
        json.dumps(
            {
                "searched": str(reports),
                "host_starved_count": host_starved_count,
                "reports": entries,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return entries


def listed(artifacts: Path) -> list[dict]:
    return json.loads((artifacts / SUMMARY).read_text(encoding="utf-8"))["reports"]


def main(arguments: list[str]) -> int:
    if len(arguments) != 2 or arguments[0] not in ("collect", "check"):
        print(__doc__)
        return 2
    artifacts = Path(arguments[1])
    if arguments[0] == "collect":
        entries = collect(REPORTS, artifacts)
        print(f"TinyPY crash reports: {len(entries)}")
        return 0
    entries = listed(artifacts)
    failing = [entry for entry in entries if not entry.get("host_starved")]
    starved = len(entries) - len(failing)
    for entry in entries:
        label = "HOST-STARVED" if entry.get("host_starved") else "CRASH"
        print(f"{label} {entry['process']} {entry['bundle']} {entry['file']}")
    print(f"TinyPY crash reports: {len(entries)} ({starved} host-starved)")
    if starved >= HOST_STARVED_FAIL_COUNT:
        print(
            f"FAIL: {starved} host-starved kills in one job "
            f"(limit < {HOST_STARVED_FAIL_COUNT}; repeated kills need investigation)"
        )
        return 1
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
