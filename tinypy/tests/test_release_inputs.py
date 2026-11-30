import importlib.util
import json
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
SPEC = importlib.util.spec_from_file_location("release_inputs", SCRIPTS / "check_release_inputs.py")
release_inputs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_inputs)
FIXTURES = SCRIPTS / "fixtures/release-inputs"
RUN = "1234567"
CI_SHA = "1" * 40
TEST_SHA = "2" * 40


def test_fields_match_despite_extra_field_and_different_order():
    device = (FIXTURES / "device-source.txt").read_text(encoding="utf-8")
    typing = (FIXTURES / "typing-source.txt").read_text(encoding="utf-8")
    release_inputs.check_source(device, RUN, CI_SHA)
    release_inputs.check_source(typing, RUN, CI_SHA, test_sha=TEST_SHA)
    automatic = typing.replace(TEST_SHA, CI_SHA)
    release_inputs.check_source(automatic, RUN, CI_SHA, test_sha=CI_SHA)


@pytest.mark.parametrize(
    ("run_id", "ci_sha", "test_sha"),
    [
        ("2345678", CI_SHA, TEST_SHA),
        (RUN, "3" * 40, TEST_SHA),
        (RUN, CI_SHA, CI_SHA),
    ],
)
def test_rejects_each_mismatched_field(run_id, ci_sha, test_sha):
    typing = (FIXTURES / "typing-source.txt").read_text(encoding="utf-8")
    with pytest.raises(release_inputs.InputError, match="different CI run or app SHA|test_sha"):
        release_inputs.check_source(typing, run_id, ci_sha, test_sha=test_sha)


@pytest.mark.parametrize(
    "change",
    [
        lambda text: text + f"ci_run_id={RUN}\n",
        lambda text: text.replace(f"ci_sha={CI_SHA}\n", ""),
        lambda text: text + "unexpected=value\n",
    ],
)
def test_rejects_duplicate_missing_and_extra_fields(change):
    device = (FIXTURES / "device-source.txt").read_text(encoding="utf-8")
    with pytest.raises(release_inputs.InputError):
        release_inputs.check_source(change(device), RUN, CI_SHA)


def test_manual_revision_must_be_test_only_descendant():
    files = [
        {"filename": "appium/tinypy/test_typing.py"},
        {"filename": release_inputs.E2E_WORKFLOW},
    ]
    assert release_inputs.test_only({"status": "ahead", "files": files})
    assert not release_inputs.test_only({"status": "diverged", "files": files})
    assert not release_inputs.test_only({"status": "ahead", "files": files * 150})
    files.append({"filename": "appium/renamed.swift", "previous_filename": "src/AboutView.swift"})
    assert not release_inputs.test_only({"status": "ahead", "files": files})


def test_only_successful_typing_jobs_qualify():
    jobs = [
        {"name": "simulator (1)", "conclusion": "success"},
        {"name": "simulator (2)", "conclusion": "failure"},
        {"name": "screens (largest)", "conclusion": "success"},
    ]
    assert release_inputs.qualifying_slots(jobs + jobs) == ["1"]


@pytest.mark.parametrize(("outcome", "expected"), [("", True), ("<skipped/>", False)])
def test_only_real_typing_pass_counts(tmp_path, outcome, expected):
    retry = {"attempt": 1, "infrastructure_retry": True, "pytest_exit_code": 1, "passed": False}
    typing = {"attempt": 2, "infrastructure_retry": False, "pytest_exit_code": 0, "passed": True}
    (tmp_path / "memory.json").write_text(json.dumps({"runs": [retry, typing]}), encoding="utf-8")
    run = tmp_path / "run-2"
    run.mkdir()
    (run / "pytest.xml").write_text(
        f'<testsuite><testcase name="test_typing">{outcome}</testcase></testsuite>',
        encoding="utf-8",
    )
    assert release_inputs.typing_pass(tmp_path) is expected


def test_rerun_artifacts_must_be_unique_by_name():
    live = {"name": "os64-signing-app", "expired": False}
    stale = {"name": "os64-signing-app", "expired": True}
    other = {"name": "Fcitx5.ipa", "expired": False}
    assert release_inputs.single_artifact([live, stale, other], "os64-signing-app") is live
    with pytest.raises(release_inputs.InputError):
        release_inputs.single_artifact([live, dict(live), other], "os64-signing-app")
    with pytest.raises(release_inputs.InputError):
        release_inputs.single_artifact([stale, other], "os64-signing-app")
