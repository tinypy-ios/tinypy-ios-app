import importlib.util
import json
import re
from pathlib import Path

import pytest

from appium.tinypy.migration_faults import FAULT_POINTS, PARTS, TAIL_STEPS, migration_part

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
SPEC = importlib.util.spec_from_file_location("release_inputs", SCRIPTS / "check_release_inputs.py")
release_inputs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_inputs)
FIXTURES = SCRIPTS / "fixtures/release-inputs"
PARTS_ABC = tuple(release_inputs.MIGRATION_PARTS)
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


def test_lifecycle_and_migration_artifacts_match_e2e_workflow():
    workflow = (SCRIPTS.parent / release_inputs.E2E_WORKFLOW).read_text(encoding="utf-8")
    blocks = re.split(r"\n  (?=[a-z][\w-]*:\n)", workflow)
    jobs = {block.split(":", 1)[0]: block for block in blocks}
    # job: (test file, the names GitHub gives its runs, the artifact name it uploads)
    scenarios = {
        "lifecycle": ("test_full_access.py", ["lifecycle"], "tinypy-lifecycle"),
        "migration": (
            "test_migration_faults.py",
            [f"migration ({part})" for part in PARTS_ABC],
            "tinypy-migration-${{ matrix.part }}",
        ),
    }
    for job, (test_file, job_names, upload) in scenarios.items():
        # The gate looks jobs up by the names GitHub derives from the matrix.
        assert "\n    name:" not in jobs[job]
        assert f"TINYPY_E2E_TEST: {test_file}\n" in jobs[job]
        assert f"          name: {upload}-attempt-${{{{ github.run_attempt }}}}\n" in jobs[job]
        source = (SCRIPTS.parent / "appium/tinypy" / test_file).read_text(encoding="utf-8")
        for job_name in job_names:
            artifact, test_name = {**release_inputs.REQUIRED_E2E, **release_inputs.MIGRATION_E2E}[
                job_name
            ]
            part = job_name.removeprefix(job).strip(" ()")
            assert artifact == upload.replace("${{ matrix.part }}", part)
            assert re.findall(r"^def (test_\w+)\(", source, re.MULTILINE) == [test_name]
    migration = jobs["migration"]
    matrix = re.search(
        r"\n      fail-fast: false\n      matrix:\n(?:        #.*\n)*(.*)\n", migration
    )
    assert matrix and matrix[1] == f"        part: [{', '.join(PARTS_ABC)}]"
    assert "          TINYPY_MIGRATION_PART: ${{ matrix.part }}\n" in migration
    assert workflow.count("TINYPY_MIGRATION_PART") == 1
    assert "\n    timeout-minutes: 240\n" in migration
    # Nothing else in the workflow waits for the migration job or reads its evidence.
    assert not re.search(r"needs:.*migration|(pattern|name): tinypy-migration(?!-\$)", workflow)


def test_migration_gate_steps_are_the_steps_the_scenario_parts_run():
    assert set(PARTS_ABC) == set(PARTS)
    for part, steps in release_inputs.MIGRATION_PARTS.items():
        assert steps == migration_part(part).steps
        assert release_inputs.MIGRATION_ARTIFACTS[f"tinypy-migration-{part}"] == part
    gated = [step for steps in release_inputs.MIGRATION_PARTS.values() for step in steps]
    # Together the three required parts cover every fault point and every tail step once.
    assert sorted(set(gated)) == sorted(migration_part("all").steps)
    assert [step for step in gated if step != "seeded-both-stores"] == [
        *(f"{point}-recovered" for point in FAULT_POINTS),
        *TAIL_STEPS,
    ]


def preflight(monkeypatch, tmp_path, jobs, failing_scenario=None, incomplete_part=None):
    """Run check_release_inputs on one e2e run with GitHub and the archives stubbed."""
    downloads, scenarios = [], []

    def run_info(repo, run_id, path, events):
        event = "push" if path == release_inputs.CI_WORKFLOW else "workflow_run"
        return {
            "head_branch": "tinypy",
            "conclusion": "success",
            "head_sha": CI_SHA,
            "event": event,
            "run_attempt": 1,
        }

    def latest_jobs(repo, run_id):
        return {"build (OS64)": {"name": "build (OS64)", "conclusion": "success"}} if (
            run_id == RUN
        ) else jobs

    def download(repo, run_id, name, root, job):
        root.mkdir()
        (root / "source.txt").write_text("", encoding="utf-8")
        downloads.append((run_id, name, job["name"]))
        return len(downloads)

    def scenario_pass(root, test_name):
        scenarios.append(test_name)
        return test_name != failing_scenario

    def migration_part_complete(root, part):
        assert root.name == f"7654321-tinypy-migration-{part}"
        scenarios.append(f"part-complete {part}")
        return part != incomplete_part

    monkeypatch.setattr(release_inputs, "migration_part_complete", migration_part_complete)
    monkeypatch.setattr(release_inputs, "run_info", run_info)
    monkeypatch.setattr(release_inputs, "latest_jobs", latest_jobs)
    monkeypatch.setattr(release_inputs, "download", download)
    monkeypatch.setattr(release_inputs, "check_source", lambda *args, **kwargs: None)
    monkeypatch.setattr(release_inputs, "unpack_device", lambda *args: None)
    monkeypatch.setattr(release_inputs, "scenario_pass", scenario_pass)
    release_inputs.check_release_inputs("owner/repo", RUN, ["7654321"], "app.tinypy.ios", tmp_path)
    return downloads, scenarios


def e2e_jobs(migration=True):
    names = [*release_inputs.REQUIRED_E2E, "simulator (1)"]
    if migration:
        names += release_inputs.MIGRATION_E2E
    return {name: {"name": name, "conclusion": "success", "run_attempt": 1} for name in names}


def test_preflight_downloads_and_checks_each_migration_part(monkeypatch, tmp_path, capsys):
    downloads, scenarios = preflight(monkeypatch, tmp_path / "out", e2e_jobs())
    assert PARTS_ABC == ("a", "b", "c")
    for part in PARTS_ABC:
        # Each part comes from its own artifact, uploaded by its own job of the same run.
        assert ("7654321", f"tinypy-migration-{part}", f"migration ({part})") in downloads
        assert scenarios.count(f"part-complete {part}") == 1
    assert not [name for _, name, _ in downloads if name == "tinypy-migration"]
    assert scenarios.count("test_migration_faults") == 3
    output = capsys.readouterr().out
    # 1 lifecycle + 1 stress + 2 screens (standard, Duo) + 3 migration parts.
    assert "1 typing passes and 7 lifecycle, stress, screen and (when run) migration passes:" in output
    assert [line.split("/")[1].split(" attempt")[0] for line in output.splitlines()[2:]] == [
        "simulator (1)",
        *release_inputs.REQUIRED_E2E,
        *release_inputs.MIGRATION_E2E,
    ]


def test_preflight_passes_a_run_without_migration_jobs(monkeypatch, tmp_path, capsys):
    """The migration parts run only for changes to migration code (docs/测试与Mac用量.md)."""
    downloads, scenarios = preflight(monkeypatch, tmp_path / "out", e2e_jobs(migration=False))
    assert not [name for _, name, _ in downloads if name.startswith("tinypy-migration")]
    assert "test_migration_faults" not in scenarios
    assert "1 typing passes and 4 lifecycle, stress, screen" in capsys.readouterr().out


def test_preflight_ignores_a_skipped_migration_job(monkeypatch, tmp_path, capsys):
    jobs = e2e_jobs(migration=False)
    jobs["migration"] = {"name": "migration", "conclusion": "skipped", "run_attempt": 1}
    preflight(monkeypatch, tmp_path / "out", jobs)
    assert "1 typing passes and 4 lifecycle, stress, screen" in capsys.readouterr().out


def test_preflight_rejects_a_run_without_a_typing_pass(monkeypatch, tmp_path):
    jobs = e2e_jobs()
    del jobs["simulator (1)"]
    with pytest.raises(release_inputs.InputError, match="no successful typing jobs"):
        preflight(monkeypatch, tmp_path / "out", jobs)


@pytest.mark.parametrize("part", ["a", "b", "c"])
@pytest.mark.parametrize("conclusion", [None, "failure", "cancelled", "skipped"])
def test_preflight_rejects_a_run_without_every_passing_migration_part(
    monkeypatch, tmp_path, conclusion, part
):
    jobs = e2e_jobs()
    if conclusion is None:
        del jobs[f"migration ({part})"]
    else:
        jobs[f"migration ({part})"]["conclusion"] = conclusion
    with pytest.raises(
        release_inputs.InputError, match=rf"latest migration \({part}\) job must succeed"
    ):
        preflight(monkeypatch, tmp_path / "out", jobs)


def test_preflight_rejects_the_unsplit_migration_job(monkeypatch, tmp_path):
    """A run from before the split has one `migration` job and no part evidence."""
    jobs = {name: job for name, job in e2e_jobs().items() if not name.startswith("migration")}
    jobs["migration"] = {"name": "migration", "conclusion": "success", "run_attempt": 1}
    with pytest.raises(release_inputs.InputError, match=r"latest migration \(a\) job must succeed"):
        preflight(monkeypatch, tmp_path / "out", jobs)


def test_preflight_rejects_a_failed_migration_scenario(monkeypatch, tmp_path):
    with pytest.raises(
        release_inputs.InputError, match="tinypy-migration-a: .*test_migration_faults"
    ):
        preflight(monkeypatch, tmp_path / "out", e2e_jobs(), "test_migration_faults")


@pytest.mark.parametrize("part", ["a", "b", "c"])
def test_preflight_rejects_a_migration_part_that_did_not_finish(monkeypatch, tmp_path, part):
    with pytest.raises(
        release_inputs.InputError,
        match=f"tinypy-migration-{part}: .*every step of part {part} .*part-complete",
    ):
        preflight(monkeypatch, tmp_path / "out", e2e_jobs(), incomplete_part=part)


def migration_evidence(root, part, steps=None, *, attempt=1):
    """Write the artifact of one migration job the way run_ci.py and the scenario do."""
    steps = list(release_inputs.MIGRATION_PARTS[part] if steps is None else steps)
    records = [
        {"name": "environment", "simulator_udid": "UDID", "runtime": "iOS 27.1", "part": part},
        *({"name": step, "passed": True, "detail": {}} for step in steps),
        {
            "name": "part-complete",
            "passed": True,
            "detail": {"part": part, "fault_points": [], "steps": steps},
        },
    ]
    retry = {"attempt": attempt - 1, "infrastructure_retry": True, "passed": False}
    counted = {"attempt": attempt, "infrastructure_retry": False, "passed": True}
    root.mkdir(exist_ok=True)
    (root / "memory.json").write_text(json.dumps({"runs": [retry, counted]}), encoding="utf-8")
    folder = root / f"run-{attempt}"
    folder.mkdir(exist_ok=True)
    (folder / "migration-faults.json").write_text(
        json.dumps({"assertions": records}, ensure_ascii=False), encoding="utf-8"
    )
    return records, folder / "migration-faults.json"


@pytest.mark.parametrize("part", ["a", "b", "c"])
def test_migration_part_evidence_must_be_that_part_run_to_its_end(tmp_path, part):
    records, evidence = migration_evidence(tmp_path, part, attempt=2)
    assert release_inputs.migration_part_complete(tmp_path, part)
    # Another part's evidence under this artifact name does not count.
    for other in set(PARTS_ABC) - {part}:
        assert not release_inputs.migration_part_complete(tmp_path, other)

    def rejected(changed):
        evidence.write_text(json.dumps({"assertions": changed}), encoding="utf-8")
        return not release_inputs.migration_part_complete(tmp_path, part)

    environment, *steps, complete = records
    assert rejected([environment, *steps])  # cut off before part-complete
    assert rejected([environment, *steps[:-1], complete])  # a step never recorded
    assert rejected([environment, *steps[1:], steps[0], complete])  # out of order
    assert rejected([environment, *steps, steps[-1], complete])  # a record too many
    assert rejected([{**environment, "part": "all"}, *steps, complete])
    assert rejected([{k: v for k, v in environment.items() if k != "part"}, *steps, complete])
    assert rejected([environment, {**steps[0], "passed": False}, *steps[1:], complete])
    assert rejected([environment, *steps, {**complete, "passed": False}])
    assert rejected([environment, *steps, {**complete, "name": steps[-1]["name"]}])
    assert rejected(
        [environment, *steps, {**complete, "detail": {**complete["detail"], "part": "all"}}]
    )
    assert rejected(
        [environment, *steps, {**complete, "detail": {**complete["detail"], "steps": []}}]
    )
    assert rejected([environment, *steps, {"name": "part-complete", "passed": True}])
    assert rejected([environment])
    assert rejected([])
    assert not rejected(records)
    # The evidence must sit in the run that counted, not in an infrastructure retry.
    (tmp_path / "run-2").rename(tmp_path / "run-1")
    with pytest.raises(FileNotFoundError):
        release_inputs.migration_part_complete(tmp_path, part)


def test_whole_scenario_evidence_is_not_a_part(tmp_path):
    steps = migration_part("all").steps
    migration_evidence(tmp_path, "a", steps)
    assert not release_inputs.migration_part_complete(tmp_path, "a")


@pytest.mark.parametrize(
    "test_name",
    ["test_typing", "test_full_access_lifecycle", "test_migration_faults", "test_screens"],
)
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


def test_attempt_artifact_picks_newest_attempt_and_supports_partial_reruns():
    # Attempt 1: selects tinypy-e2e-3-attempt-1.
    job_a1 = {
        "name": "simulator (3)",
        "run_attempt": 1,
        "started_at": "2026-12-13T01:59:07Z",
        "completed_at": "2026-12-13T03:30:00Z",
    }
    a1 = {
        "name": "tinypy-e2e-3-attempt-1",
        "expired": False,
        "id": 101,
        "created_at": "2026-12-13T03:29:50Z",
    }
    assert release_inputs.attempt_artifact([a1], "tinypy-e2e-3", job_a1) is a1

    # Attempt 6: picks highest -attempt-N (attempt-6), ignoring attempt-1 and attempt-2.
    job_a6 = {
        "name": "simulator (3)",
        "run_attempt": 6,
        "started_at": "2026-12-13T12:02:36Z",
        "completed_at": "2026-12-13T13:30:51Z",
    }
    a2 = {
        "name": "tinypy-e2e-3-attempt-2",
        "expired": False,
        "id": 102,
        "created_at": "2026-12-13T07:26:56Z",
    }
    a6 = {
        "name": "tinypy-e2e-3-attempt-6",
        "expired": False,
        "id": 106,
        "created_at": "2026-12-13T13:30:36Z",
    }
    assert release_inputs.attempt_artifact([a1, a2, a6], "tinypy-e2e-3", job_a6) is a6
    # If attempt-6 is missing, attempt-2 (outside attempt-6's window) is rejected.
    with pytest.raises(release_inputs.InputError, match="tinypy-e2e-3-attempt-2.*found 0"):
        release_inputs.attempt_artifact([a1, a2], "tinypy-e2e-3", job_a6)

    # Partial rerun (gh run rerun --failed): lifecycle passed in attempt 1, so GitHub's
    # latest-jobs API reports run_attempt=6 while preserving attempt 1's window and artifact.
    lifecycle_job = {
        "name": "lifecycle",
        "run_attempt": 6,
        "started_at": "2026-12-13T01:59:07Z",
        "completed_at": "2026-12-13T03:06:05Z",
    }
    lifecycle_a1 = {
        "name": "tinypy-lifecycle-attempt-1",
        "expired": False,
        "id": 201,
        "created_at": "2026-12-13T03:05:55Z",
    }
    assert (
        release_inputs.attempt_artifact([lifecycle_a1], "tinypy-lifecycle", lifecycle_job)
        is lifecycle_a1
    )

    # Old run (e.g. e2e 49053919768): unsuffixed evidence alongside attempt-scoped JUnit.
    old_e2e = {
        "name": "tinypy-e2e-3",
        "expired": False,
        "id": 16676783022,
        "created_at": "2026-12-13T13:30:36Z",
    }
    old_junit = {
        "name": "tinypy-junit-e2e-3-attempt-6",
        "expired": False,
        "id": 16677121670,
        "created_at": "2026-12-13T13:30:38Z",
    }
    assert (
        release_inputs.attempt_artifact([old_junit, old_e2e], "tinypy-e2e-3", job_a6)
        is old_e2e
    )


def test_run_artifacts_paginates_past_100(monkeypatch):
    pages = {
        1: {"total_count": 3, "artifacts": [{"id": 1}, {"id": 2}]},
        2: {"total_count": 3, "artifacts": [{"id": 3}]},
    }

    def fake_api(repo, path):
        page = int(path.rsplit("page=", 1)[1])
        return pages[page]

    monkeypatch.setattr(release_inputs, "api", fake_api)
    assert release_inputs.run_artifacts("owner/repo", "999") == [{"id": 1}, {"id": 2}, {"id": 3}]


def test_device_test_checks_the_ci_build_without_any_e2e_run(monkeypatch, tmp_path, capsys):
    downloads = []
    info = {"head_branch": "tinypy", "conclusion": "success", "head_sha": CI_SHA, "run_attempt": 1}
    job = {"name": "build (OS64)", "conclusion": "success"}
    monkeypatch.setattr(release_inputs, "run_info", lambda *args: info)
    monkeypatch.setattr(release_inputs, "latest_jobs", lambda *args: {"build (OS64)": job})
    monkeypatch.setattr(release_inputs, "check_source", lambda *args, **kwargs: None)
    monkeypatch.setattr(release_inputs, "unpack_device", lambda *args: None)

    def download(repo, run_id, name, root, job):
        root.mkdir()
        (root / "source.txt").write_text("", encoding="utf-8")
        downloads.append(name)

    monkeypatch.setattr(release_inputs, "download", download)
    release_inputs.check_release_inputs(
        "owner/repo", RUN, [], "app.tinypy.ios", tmp_path / "phone", device_test=True
    )
    assert downloads == ["os64-signing-app", "Fcitx5.ipa"]
    assert "not for TestFlight or release" in capsys.readouterr().out
    # The same call without the flag still refuses: nothing reaches others untested.
    with pytest.raises(release_inputs.InputError, match="need at least 1"):
        release_inputs.check_release_inputs(
            "owner/repo", RUN, [], "app.tinypy.ios", tmp_path / "release", waive_reason="owner"
        )


def test_only_the_device_ipa_operation_skips_the_e2e_runs():
    workflow = (SCRIPTS.parent / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert workflow.count("--device-test") == 1
    guard = workflow.split("--device-test", 1)[0].rsplit("if [[", 1)[1]
    assert guard.startswith(' "$OPERATION" == device-ipa ]]; then')
