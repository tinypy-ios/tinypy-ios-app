import importlib.util
import json
from pathlib import Path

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
    assert json.loads((artifacts / "crashes.json").read_text(encoding="utf-8"))["reports"] == []
    assert crash_reports.main(["check", str(artifacts)]) == 0


def test_every_scenario_job_collects_before_upload_and_checks_after() -> None:
    workflow = (ROOT / ".github" / "workflows" / "e2e.yml").read_text(encoding="utf-8")
    assert workflow.count("crash_reports.py collect artifacts/tinypy") == 4
    assert workflow.count("crash_reports.py check artifacts/tinypy") == 4
    for block in workflow.split("crash_reports.py collect artifacts/tinypy")[1:]:
        assert block.index("upload-artifact") < block.index("crash_reports.py check")


def watchdog_ips(folder: Path, name: str, bundle: str, visibility: str, app_cpu: int) -> None:
    """Shaped like Fcitx5-2026-12-13-113227.ips from simulator (3) of e2e 49053919768."""
    folder.mkdir(parents=True, exist_ok=True)
    reasons = [
        "<RBSTerminateContext| domain:10 code:0x8BADF00D explanation:scene-update watchdog "
        "transgression: exhausted real (wall clock) time allowance of 10.00 seconds",
        f"ProcessVisibility: {visibility}",
        "WatchdogEvent: scene-update",
        "WatchdogCPUStatistics: (",
        '"Elapsed total CPU time (seconds): 30.300 (user 9.930, system 20.370), 100% CPU",',
        f'"Elapsed application CPU time (seconds): 0.875, {app_cpu}% CPU"',
        ") reportType:CrashLog>",
    ]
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

    assert [entry["host_starved"] for entry in entries] == [True]
    assert (artifacts / "crashes" / "Fcitx5-2026-12-13-113227.ips").exists()
    assert crash_reports.main(["check", str(artifacts)]) == 0


def test_watchdog_kills_that_are_not_host_starvation_still_fail(tmp_path: Path) -> None:
    reports = tmp_path / "DiagnosticReports"
    watchdog_ips(reports, "a.ips", "app.tinypy.ios.Rime", "Background", 3)  # the keyboard
    watchdog_ips(reports, "b.ips", "app.tinypy.ios", "Foreground", 3)  # the user saw it hang
    watchdog_ips(reports, "c.ips", "app.tinypy.ios", "Background", 60)  # the app itself was busy
    artifacts = tmp_path / "artifacts"

    entries = crash_reports.collect(reports, artifacts)

    assert [entry["host_starved"] for entry in entries] == [False, False, False]
    assert crash_reports.main(["check", str(artifacts)]) == 1


def test_one_real_crash_next_to_a_starved_kill_fails(tmp_path: Path) -> None:
    reports = tmp_path / "DiagnosticReports"
    watchdog_ips(reports, "Fcitx5-1.ips", "app.tinypy.ios", "Background", 3)
    ips(reports, "Rime-1.ips", app_name="Rime", bundleID="app.tinypy.ios.Rime")
    artifacts = tmp_path / "artifacts"

    crash_reports.collect(reports, artifacts)

    assert crash_reports.main(["check", str(artifacts)]) == 1
