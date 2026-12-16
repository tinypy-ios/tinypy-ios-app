"""Capture host-level diagnostics (`sample <pid> 5` + `ps`) when the keyboard freezes.

Simulator app extensions run as ordinary macOS host processes, so macOS `sample(1)` and
BSD `ps(1)` inspect a frozen `Rime` keyboard process without needing the frozen main
thread or XCUITest's accessibility IPC.

Verified against macOS `sample(1)` and `ps(1)` manuals:
- `ps axww -o pid=,command=` lists every process with its full executable path.
- `ps -p <pid> -o pid,ppid,stat,pcpu,pmem,time,etime,command` records CPU, memory,
  process state, cumulative CPU time, and elapsed time for one PID.
- `sample <pid> 5 -mayDie -file <path>` samples `<pid>` for 5 seconds at the default
  1 ms interval, caches symbols immediately (`-mayDie`), and writes directly to `<path>`.

Every step is best-effort: diagnostics capture must never raise or fail a CI job.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SAMPLE_DURATION_SECONDS = 5
SAMPLE_TIMEOUT_SECONDS = SAMPLE_DURATION_SECONDS + 25
PS_TIMEOUT_SECONDS = 10
TOTAL_TIMEOUT_SECONDS = 60.0
PS_COLUMNS = "pid,ppid,stat,pcpu,pmem,time,etime,command"

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _slug(label: str) -> str:
    cleaned = _SLUG_RE.sub("-", label.strip()).strip("-.")
    return cleaned[:80] or "keyboard-freeze"


def keyboard_pids(
    extension_path: Path,
    *,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    timeout: float = PS_TIMEOUT_SECONDS,
) -> list[int]:
    """Return every live host PID whose executable matches `extension_path`."""
    if timeout <= 0:
        return []
    target = str(extension_path)
    try:
        result = run(
            ["ps", "axww", "-o", "pid=,command="],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except Exception:  # noqa: BLE001
        return []
    if result.returncode != 0:
        return []
    pids: list[int] = []
    for line in (result.stdout or "").splitlines():
        fields = line.strip().split(maxsplit=1)
        if len(fields) != 2:
            continue
        pid_text, command = fields
        if command == target or command.startswith(f"{target} "):
            try:
                pid = int(pid_text)
            except ValueError:
                continue
            if pid not in pids:
                pids.append(pid)
    return pids


def _safe_write_text(path: Path, text: str) -> str | None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return None
    except Exception as error:  # noqa: BLE001
        return f"{type(error).__name__}: {error}"


def _capture_ps(
    pid: int,
    target: Path,
    *,
    run: Callable[..., subprocess.CompletedProcess[str]],
    timeout: float = PS_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    command = ["ps", "-p", str(pid), "-o", PS_COLUMNS]
    entry: dict[str, Any] = {
        "pid": pid,
        "command": command,
        "file": target.name,
    }
    try:
        result = run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        entry["returncode"] = result.returncode
        entry["stdout"] = result.stdout
        entry["stderr"] = result.stderr
        body = (
            f"$ {' '.join(command)}\n"
            f"returncode={result.returncode}\n"
            f"{result.stdout or ''}"
            + (f"\n--- stderr ---\n{result.stderr}" if result.stderr else "")
            + "\n"
        )
    except Exception as error:  # noqa: BLE001
        entry["error"] = f"{type(error).__name__}: {error}"
        body = f"$ {' '.join(command)}\nerror={entry['error']}\n"
    write_error = _safe_write_text(target, body)
    if write_error:
        entry["write_error"] = write_error
    return entry


def _capture_sample(
    pid: int,
    target: Path,
    duration: int,
    *,
    run: Callable[..., subprocess.CompletedProcess[str]],
    which: Callable[[str], str | None],
    timeout: float | None = None,
) -> dict[str, Any]:
    sample_bin = which("sample") or "/usr/bin/sample"
    effective_timeout = (
        max(duration + 25, SAMPLE_TIMEOUT_SECONDS)
        if timeout is None
        else min(max(duration + 25, SAMPLE_TIMEOUT_SECONDS), timeout)
    )
    command = [sample_bin, str(pid), str(duration), "-mayDie", "-file", str(target)]
    entry: dict[str, Any] = {
        "pid": pid,
        "command": command,
        "file": target.name,
        "duration_seconds": duration,
    }
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        result = run(
            command,
            capture_output=True,
            text=True,
            timeout=effective_timeout,
            check=False,
        )
        entry["returncode"] = result.returncode
        if result.stderr:
            entry["stderr"] = result.stderr[:4000]
        if target.is_file():
            entry["bytes"] = target.stat().st_size
        elif result.stdout:
            write_error = _safe_write_text(target, result.stdout)
            if write_error:
                entry["write_error"] = write_error
            elif target.is_file():
                entry["bytes"] = target.stat().st_size
    except Exception as error:  # noqa: BLE001
        entry["error"] = f"{type(error).__name__}: {error}"
    return entry


def capture_freeze_diagnostics(
    simulator: Any,
    folder: Path,
    label: str,
    *,
    reason: str = "",
    duration: int = SAMPLE_DURATION_SECONDS,
    max_total_seconds: float = TOTAL_TIMEOUT_SECONDS,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Save `ps` CPU/state and `sample <Rime pid> 5` before any recovery action.

    Always writes `{slug}-freeze.json` (even without an extension path), caps total
    wall-clock time at `max_total_seconds` (60 s default), and never raises.
    """
    started = clock()
    deadline = started + max(0.0, max_total_seconds)

    def remaining() -> float:
        return max(0.0, deadline - clock())

    slug = _slug(label)
    summary: dict[str, Any] = {
        "captured_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "label": label,
        "reason": reason[:1000],
        "extension_path": None,
        "budget_seconds": round(max(0.0, max_total_seconds), 1),
        "elapsed_seconds": 0.0,
        "truncated": False,
        "pids": [],
        "ps": [],
        "sample": [],
        "errors": [],
    }
    try:
        extension_path = getattr(simulator, "extension_path", None)
        summary["extension_path"] = str(extension_path) if extension_path else None
        if not extension_path:
            summary["errors"].append("simulator has no extension_path")
        else:
            rem = remaining()
            if rem <= 0:
                summary["truncated"] = True
                summary["errors"].append(
                    f"freeze diagnostics reached {max_total_seconds:.0f}s time cap before ps"
                )
            else:
                pids = keyboard_pids(
                    Path(extension_path),
                    run=run,
                    timeout=min(PS_TIMEOUT_SECONDS, rem),
                )
                summary["pids"] = pids
                if not pids:
                    summary["errors"].append(
                        f"no running keyboard process matched {extension_path}"
                    )
                for pid in pids:
                    rem = remaining()
                    if rem <= 0:
                        summary["truncated"] = True
                        summary["errors"].append(
                            f"freeze diagnostics reached {max_total_seconds:.0f}s time cap "
                            f"before ps for pid {pid}"
                        )
                        break
                    summary["ps"].append(
                        _capture_ps(
                            pid,
                            folder / f"{slug}-ps-{pid}.txt",
                            run=run,
                            timeout=min(PS_TIMEOUT_SECONDS, rem),
                        )
                    )
                    rem = remaining()
                    if rem <= 0:
                        summary["truncated"] = True
                        summary["errors"].append(
                            f"freeze diagnostics reached {max_total_seconds:.0f}s time cap "
                            f"before sample for pid {pid}"
                        )
                        break
                    summary["sample"].append(
                        _capture_sample(
                            pid,
                            folder / f"{slug}-sample-{pid}.txt",
                            duration,
                            run=run,
                            which=which,
                            timeout=rem,
                        )
                    )
    except Exception as error:  # noqa: BLE001
        summary["errors"].append(f"{type(error).__name__}: {error}")
    finally:
        summary["elapsed_seconds"] = round(max(0.0, clock() - started), 2)
        write_error = _safe_write_text(
            folder / f"{slug}-freeze.json",
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
        )
        if write_error:
            summary["errors"].append(write_error)
    return summary
