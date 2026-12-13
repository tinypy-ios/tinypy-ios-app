import importlib.util
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SIGNING = ROOT / "signing"
WORKFLOW = ROOT.parent / ".github" / "workflows" / "wda.yml"
sys.path.insert(0, str(SIGNING))
wda = importlib.import_module("wda")
from asc import SigningError  # noqa: E402

TEAM = "ABCDE12345"
UDIDS = {"00008150-0001020304050607": "A", "00008150-1111111111111111": "B"}


def profile(**changes):
    value = {"Entitlements": {"application-identifier": f"{TEAM}.{wda.RUNNER_ID}", "get-task-allow": True},
             "ProvisionedDevices": [udid.lower() for udid in UDIDS], "DeveloperCertificates": [b"cert"]}
    value.update(changes)
    return value


def test_profile_must_be_development_for_the_runner_devices_and_certificate():
    assert wda.profile_problem(profile(), TEAM, UDIDS, b"cert") is None
    assert wda.profile_problem(profile(ProvisionedDevices=["00008150-0001020304050607"]), TEAM, UDIDS, b"cert")
    assert wda.profile_problem(profile(DeveloperCertificates=[b"other"]), TEAM, UDIDS, b"cert")
    assert wda.profile_problem(profile(Entitlements={"application-identifier": f"{TEAM}.{wda.RUNNER_ID}",
                                                     "get-task-allow": False}), TEAM, UDIDS, b"cert")


def test_runner_archive_must_match_the_pinned_release(tmp_path):
    archive = tmp_path / "WebDriverAgentRunner-Runner.zip"
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr("WebDriverAgentRunner-Runner.app/Info.plist", b"x")
    with pytest.raises(SigningError):
        wda.unpack_runner(archive, tmp_path)


def test_workflow_runs_only_on_tinypy_and_keeps_the_identity_backup_one_day():
    text = WORKFLOW.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "if: github.ref == 'refs/heads/tinypy'" in text
    assert "v16.15.3/WebDriverAgentRunner-Runner.zip" in text
    backup = text.split("name: TinyPY-dev-certificate-backup", 1)[1]
    assert "retention-days: 1" in backup and "if-no-files-found: ignore" in backup


def test_identity_backup_uploads_even_when_signing_fails():
    text = WORKFLOW.read_text(encoding="utf-8").replace("\r\n", "\n")
    backup = text.split("name: Upload the encrypted development identity", 1)[1].split("uses:", 1)[0]
    assert "if: always()" in backup
