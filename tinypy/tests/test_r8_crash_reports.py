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
