import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "crash_reports", ROOT / "appium" / "tinypy" / "crash_reports.py"
)
crash_reports = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(crash_reports)


def ips(folder: Path, name: str, **header: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(header) + "\n{}\n", encoding="utf-8")


def test_only_tinypy_reports_are_collected_and_fail_the_check(tmp_path: Path) -> None:
    """Screens job of e2e 46996377928: the keyboard came back as a new process and nothing
    in the evidence could tell a crash from a fresh start."""
    reports = tmp_path / "DiagnosticReports"
    ips(reports, "Rime-2026-12-03-013024.ips", app_name="Rime", bundleID="app.tinypy.ios.Rime")
    ips(reports / "Retired", "x.ips", app_name="Fcitx5", bundleID="app.tinypy.ios")
    ips(reports, "MobileSMS-2026-12-03.ips", app_name="MobileSMS", bundleID="com.apple.MobileSMS")
    (reports / "notes.txt").write_text("Rime", encoding="utf-8")
    artifacts = tmp_path / "artifacts"

    entries = crash_reports.collect(reports, artifacts)

    assert sorted(entry["bundle"] for entry in entries) == ["app.tinypy.ios", "app.tinypy.ios.Rime"]
    assert (artifacts / "crashes" / "Rime-2026-12-03-013024.ips").exists()
    assert crash_reports.main(["check", str(artifacts)]) == 1


def test_no_report_is_written_down_as_zero_and_passes(tmp_path: Path) -> None:
    artifacts = tmp_path / "artifacts"

    assert crash_reports.collect(tmp_path / "missing", artifacts) == []
    summary = json.loads((artifacts / "crashes.json").read_text(encoding="utf-8"))
    assert summary["reports"] == []
    assert summary["host_starved_count"] == 0
    assert crash_reports.main(["check", str(artifacts)]) == 0


def test_every_scenario_job_collects_before_upload_and_checks_after() -> None:
    workflow = (ROOT / ".github" / "workflows" / "e2e.yml").read_text(encoding="utf-8")
    assert workflow.count("crash_reports.py collect artifacts/tinypy") == 4
    assert workflow.count("crash_reports.py check artifacts/tinypy") == 4
    for block in workflow.split("crash_reports.py collect artifacts/tinypy")[1:]:
        assert block.index("upload-artifact") < block.index("crash_reports.py check")


def watchdog_ips(
    folder: Path,
    name: str,
    bundle: str,
    visibility: str,
    app_cpu: int,
    *,
    event: str | None = "scene-update",
) -> None:
    """Shaped like Fcitx5-2026-12-13-113227.ips from simulator (3) of e2e 49053919768."""
    folder.mkdir(parents=True, exist_ok=True)
    reasons = [
        "<RBSTerminateContext| domain:10 code:0x8BADF00D explanation:scene-update watchdog "
        "transgression: exhausted real (wall clock) time allowance of 10.00 seconds",
        f"ProcessVisibility: {visibility}",
    ]
    if event is not None:
        reasons.append(f"WatchdogEvent: {event}")
    reasons.extend(
        [
            "WatchdogCPUStatistics: (",
            '"Elapsed total CPU time (seconds): 30.300 (user 9.930, system 20.370), 100% CPU",',
            f'"Elapsed application CPU time (seconds): 0.875, {app_cpu}% CPU"',
            ") reportType:CrashLog>",
        ]
    )
    report = {"termination": {"namespace": "FRONTBOARD", "code": 0x8BADF00D, "reasons": reasons}}
    head = {"app_name": "Fcitx5", "bundleID": bundle, "bug_type": "309"}
    (folder / name).write_text(json.dumps(head) + "\n" + json.dumps(report, indent=2), encoding="utf-8")


def test_background_watchdog_kill_on_a_starved_host_is_listed_but_passes(tmp_path: Path) -> None:
    """Simulator (3) of e2e 49053919768 typed its whole suite green three times, then failed on
    a main-app 0x8BADF00D kill in the background with the app at 3% CPU and the host at 100%."""
    reports = tmp_path / "DiagnosticReports"
    watchdog_ips(reports, "Fcitx5-2026-12-13-113227.ips", "app.tinypy.ios", "Background", 3)
    artifacts = tmp_path / "artifacts"

    entries = crash_reports.collect(reports, artifacts)
    summary = json.loads((artifacts / "crashes.json").read_text(encoding="utf-8"))

    assert [entry["host_starved"] for entry in entries] == [True]
    assert summary["host_starved_count"] == 1
    assert (artifacts / "crashes" / "Fcitx5-2026-12-13-113227.ips").exists()
    assert crash_reports.main(["check", str(artifacts)]) == 0


def test_watchdog_kills_that_are_not_host_starvation_still_fail(tmp_path: Path) -> None:
    reports = tmp_path / "DiagnosticReports"
    watchdog_ips(reports, "a.ips", "app.tinypy.ios.Rime", "Background", 3)  # the keyboard
    watchdog_ips(reports, "b.ips", "app.tinypy.ios", "Foreground", 3)  # the user saw it hang
    watchdog_ips(reports, "c.ips", "app.tinypy.ios", "Background", 60)  # the app itself was busy
    artifacts = tmp_path / "artifacts"

    entries = crash_reports.collect(reports, artifacts)
    summary = json.loads((artifacts / "crashes.json").read_text(encoding="utf-8"))

    assert [entry["host_starved"] for entry in entries] == [False, False, False]
    assert summary["host_starved_count"] == 0
    assert crash_reports.main(["check", str(artifacts)]) == 1


@pytest.mark.parametrize(
    "event",
    ["process-launch", "scene-create", "scene-update-extra", None],
)
def test_other_or_missing_watchdog_event_fails_even_with_low_app_cpu(
    tmp_path: Path, event: str | None
) -> None:
    """Gate 13 m2: only WatchdogEvent: scene-update qualifies as host-starved."""
    reports = tmp_path / "DiagnosticReports"
    watchdog_ips(
        reports, "Fcitx5-other.ips", "app.tinypy.ios", "Background", 3, event=event
    )
    artifacts = tmp_path / "artifacts"

    entries = crash_reports.collect(reports, artifacts)
    summary = json.loads((artifacts / "crashes.json").read_text(encoding="utf-8"))

    assert [entry["host_starved"] for entry in entries] == [False]
    assert summary["host_starved_count"] == 0
    assert (artifacts / "crashes" / "Fcitx5-other.ips").exists()
    assert crash_reports.main(["check", str(artifacts)]) == 1


def test_two_host_starved_kills_pass_and_keep_reports(tmp_path: Path) -> None:
    reports = tmp_path / "DiagnosticReports"
    for index in (1, 2):
        watchdog_ips(reports, f"Fcitx5-{index}.ips", "app.tinypy.ios", "Background", 3)
    artifacts = tmp_path / "artifacts"

    entries = crash_reports.collect(reports, artifacts)
    summary = json.loads((artifacts / "crashes.json").read_text(encoding="utf-8"))

    assert [entry["host_starved"] for entry in entries] == [True, True]
    assert summary["host_starved_count"] == 2
    assert sorted(p.name for p in (artifacts / "crashes").iterdir()) == [
        "Fcitx5-1.ips",
        "Fcitx5-2.ips",
    ]
    assert crash_reports.main(["check", str(artifacts)]) == 0


@pytest.mark.parametrize("count", [3, 4])
def test_three_or_more_host_starved_kills_fail_with_clear_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], count: int
) -> None:
    reports = tmp_path / "DiagnosticReports"
    for index in range(1, count + 1):
        watchdog_ips(reports, f"Fcitx5-{index}.ips", "app.tinypy.ios", "Background", 3)
    artifacts = tmp_path / "artifacts"

    entries = crash_reports.collect(reports, artifacts)
    summary = json.loads((artifacts / "crashes.json").read_text(encoding="utf-8"))

    assert len(entries) == count
    assert all(entry["host_starved"] for entry in entries)
    assert summary["host_starved_count"] == count
    assert len(list((artifacts / "crashes").iterdir())) == count
    assert crash_reports.main(["check", str(artifacts)]) == 1
    out = capsys.readouterr().out
    assert f"FAIL: {count} host-starved kills in one job" in out
    assert len(list((artifacts / "crashes").iterdir())) == count


def test_one_real_crash_next_to_a_starved_kill_fails(tmp_path: Path) -> None:
    reports = tmp_path / "DiagnosticReports"
    watchdog_ips(reports, "Fcitx5-1.ips", "app.tinypy.ios", "Background", 3)
    ips(reports, "Rime-1.ips", app_name="Rime", bundleID="app.tinypy.ios.Rime")
    artifacts = tmp_path / "artifacts"

    crash_reports.collect(reports, artifacts)
    summary = json.loads((artifacts / "crashes.json").read_text(encoding="utf-8"))

    assert summary["host_starved_count"] == 1
    assert crash_reports.main(["check", str(artifacts)]) == 1
