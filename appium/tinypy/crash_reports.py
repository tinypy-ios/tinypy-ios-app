"""Collect crash reports of the TinyPY app and keyboard after a simulator scenario.

A simulator process that crashes leaves an .ips report in the Mac's
~/Library/Logs/DiagnosticReports. The scenarios end the keyboard on purpose with
SIGKILL or _exit, which leave none, so any report here is a real crash.

    crash_reports.py collect <artifacts>   copy the reports, write crashes.json
    crash_reports.py check <artifacts>     exit 1 if crashes.json lists a report
"""

import json
import shutil
import sys
from pathlib import Path

REPORTS = Path.home() / "Library/Logs/DiagnosticReports"
BUNDLE_PREFIX = "app.tinypy.ios"
PROCESS_NAMES = ("Rime", "Fcitx5")
SUFFIXES = (".ips", ".crash")
SUMMARY = "crashes.json"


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
            }
        )
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / SUMMARY).write_text(
        json.dumps({"searched": str(reports), "reports": entries}, indent=2) + "\n",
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
    for entry in entries:
        print(f"CRASH {entry['process']} {entry['bundle']} {entry['file']}")
    print(f"TinyPY crash reports: {len(entries)}")
    return 1 if entries else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
