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


@pytest.mark.parametrize("name", release_inputs.REQUIRED_E2E)
@pytest.mark.parametrize("result", [None, "failure", "cancelled", "skipped"])
def test_latest_required_e2e_job_must_succeed(name, result):
    job = {"name": name, "conclusion": result, "run_attempt": 3}
    with pytest.raises(release_inputs.InputError, match="latest .* job must succeed"):
        release_inputs.required_job({name: job} if result else {}, name, RUN)
    job["conclusion"] = "success"
    assert release_inputs.required_job({name: job}, name, RUN) is job


@pytest.mark.parametrize("test_name", ["test_typing", "test_full_access_lifecycle", "test_screens"])
@pytest.mark.parametrize("outcome", ["", "<skipped/>", "<failure/>", "<error/>"])
def test_only_real_scenario_pass_counts(tmp_path, test_name, outcome):
    retry = {"attempt": 1, "infrastructure_retry": True, "pytest_exit_code": 1, "passed": False}
    typing = {"attempt": 2, "infrastructure_retry": False, "pytest_exit_code": 0, "passed": True}
    (tmp_path / "memory.json").write_text(json.dumps({"runs": [retry, typing]}), encoding="utf-8")
    run = tmp_path / "run-2"
    run.mkdir()
    (run / "pytest.xml").write_text(
        f'<testsuite><testcase name="{test_name}">{outcome}</testcase></testsuite>',
        encoding="utf-8",
    )
    assert release_inputs.scenario_pass(tmp_path, test_name) is (not outcome)
    assert not release_inputs.scenario_pass(tmp_path, "test_unrelated")


def test_only_artifact_created_during_latest_job_attempt_qualifies():
    name = "tinypy-screens-largest"
    job = {
        "name": "screens (largest)",
        "run_attempt": 3,
        "started_at": "2026-12-01T10:48:36Z",
        "completed_at": "2026-12-01T11:43:20Z",
    }
    live = {"name": name, "expired": False, "id": 20, "created_at": "2026-12-01T11:43:17Z"}
    stale = {**live, "id": 10, "created_at": "2026-12-01T08:32:03Z"}
    other = {**live, "id": 21, "name": "tinypy-screens-smallest"}
    late = {**live, "id": 30, "created_at": "2026-12-01T11:43:30Z"}
    assert release_inputs.attempt_artifact([late, stale, other, live], name, job) is live
    with pytest.raises(release_inputs.InputError, match="attempt 3, found 2"):
        release_inputs.attempt_artifact([live, {**live, "id": 22}], name, job)
    with pytest.raises(release_inputs.InputError, match="attempt 3, found 0"):
        release_inputs.attempt_artifact([stale, other], name, job)
    with pytest.raises(release_inputs.InputError, match="attempt 3 has expired"):
        release_inputs.attempt_artifact([stale, {**live, "expired": True}], name, job)
