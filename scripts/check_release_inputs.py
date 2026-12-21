"""Validate and stage existing CI artifacts without contacting Apple or signing."""

import argparse
import hashlib
import json
import plistlib
import re
import subprocess
import sys
import tarfile
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

RUN_ID = re.compile(r"[1-9][0-9]*")
SHA = re.compile(r"[0-9a-f]{40}")
TYPING_JOB = re.compile(r"simulator \(([123])\)")
# The migration scenario runs as three jobs, each on a fresh simulator. A part's
# migration-faults.json must hold exactly these passed records and then `part-complete`
# (appium/tinypy/migration_faults.py decides which part runs which step).
MIGRATION_PARTS = {
    "a": (
        "seeded-both-stores",
        "after-staging-recovered",
        "after-ready-marker-recovered",
    ),
    "b": (
        "seeded-both-stores",
        "between-swap-and-backup-move-recovered",
        "before-marker-removal-recovered",
    ),
    "c": (
        "seeded-both-stores",
        "forced-write-failure-recovered",
        "forced-failure-1",
        "forced-failure-2",
        "forced-failure-3",
        "forced-failure-backoff",
        "forced-failure-later-success",
    ),
}
MIGRATION_ARTIFACTS = {f"tinypy-migration-{part}": part for part in MIGRATION_PARTS}
# The release set (docs/测试与Mac用量.md): one typing pass, the stress check, the Full Access
# lifecycle and the standard and Duo screens. The migration parts run only when a change touches
# migration code; when a run has them, each must pass.
REQUIRED_E2E = {
    "lifecycle": ("tinypy-lifecycle", "test_full_access_lifecycle"),
    # A frozen keyboard must block a release.
    "simulator (stress)": ("tinypy-e2e-stress", "test_expand_collapse_stress"),
    **{
        f"screens ({size})": (f"tinypy-screens-{size}", "test_screens")
        for size in ("standard", "duo")
    },
}
MIGRATION_E2E = {
    f"migration ({part})": (name, "test_migration_faults")
    for name, part in MIGRATION_ARTIFACTS.items()
}
TYPING_PASSES = 1
CI_WORKFLOW = ".github/workflows/ci.yml"
E2E_WORKFLOW = ".github/workflows/e2e.yml"
APP = Path("src/Fcitx5.app")
EXTENSION = Path("PlugIns/Rime.appex")


class InputError(ValueError):
    pass


def parse_source(text, *, evidence):
    expected = {"ci_run_id": RUN_ID, "ci_sha": SHA}
    if evidence:
        expected["test_sha"] = SHA
    fields = {}
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key not in expected or key in fields or not expected[key].fullmatch(value):
            raise InputError(f"invalid or duplicate source.txt field: {key!r}")
        fields[key] = value
    if fields.keys() != expected.keys():
        raise InputError(f"source.txt must contain {', '.join(expected)}")
    return fields


def check_source(text, run_id, ci_sha, *, test_sha=None):
    fields = parse_source(text, evidence=test_sha is not None)
    if (fields["ci_run_id"], fields["ci_sha"]) != (run_id, ci_sha):
        raise InputError("source.txt names a different CI run or app SHA")
    if test_sha is not None and fields["test_sha"] != test_sha:
        raise InputError(
            "source.txt test_sha does not match the expected test revision"
        )


def test_only(comparison):
    files = comparison.get("files", [])
    return (
        comparison.get("status") == "ahead"
        and 0 < len(files) < 300
        and all(
            path == E2E_WORKFLOW or path.startswith("appium/")
            for file in files
            for path in (
                file["filename"],
                file.get("previous_filename", file["filename"]),
            )
        )
    )


def required_job(jobs, name, run_id):
    job = jobs.get(name)
    if job is None or job["conclusion"] != "success":
        result = (
            "missing"
            if job is None
            else f"attempt {job['run_attempt']}: {job['conclusion']}"
        )
        raise InputError(f"run {run_id}: latest {name} job must succeed ({result})")
    return job


def counted_run(root):
    """The one run of an artifact that is not an infrastructure retry, or None."""
    runs = json.loads((root / "memory.json").read_text(encoding="utf-8"))["runs"]
    counted = [run for run in runs if run["infrastructure_retry"] is False]
    return counted[0] if len(counted) == 1 else None


def scenario_pass(root, test_name):
    run = counted_run(root)
    if run is None or run["passed"] is not True or run["pytest_exit_code"] != 0:
        return False
    report = root / f"run-{int(run['attempt'])}" / "pytest.xml"
    cases = list(ElementTree.parse(report).getroot().iter("testcase"))
    return (
        len(cases) == 1
        and cases[0].get("name") == test_name
        and all(cases[0].find(tag) is None for tag in ("failure", "error", "skipped"))
    )


def migration_part_complete(root, part):
    """Whether the counted run's evidence shows `part` ran each of its steps to the end."""
    run = counted_run(root)
    if run is None:
        return False
    evidence = root / f"run-{int(run['attempt'])}" / "migration-faults.json"
    records = json.loads(evidence.read_text(encoding="utf-8"))["assertions"]
    if len(records) < 2:
        return False
    environment, *steps, complete = records
    expected = list(MIGRATION_PARTS[part])
    detail = complete.get("detail") or {}
    return (
        environment.get("name") == "environment"
        and environment.get("part") == part
        and [step.get("name") for step in steps] == expected
        and all(step.get("passed") is True for step in (*steps, complete))
        and complete.get("name") == "part-complete"
        and detail.get("part") == part
        and detail.get("steps") == expected
    )


def gh(*args):
    result = subprocess.run(
        ["gh", *args], capture_output=True, encoding="utf-8", check=False
    )
    if result.returncode != 0:
        raise InputError(f"gh {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout


def api(repo, path):
    return json.loads(gh("api", f"repos/{repo}/{path}"))


def run_info(repo, run_id, path, events):
    info = api(repo, f"actions/runs/{run_id}")
    if (
        (info.get("head_repository") or {}).get("full_name") != repo
        or info["path"] != path
        or info["event"] not in events
        or info["status"] != "completed"
        or not SHA.fullmatch(info["head_sha"])
    ):
        raise InputError(f"run {run_id} is not a completed {path} run in {repo}")
    return info


def latest_jobs(repo, run_id):
    listing = api(repo, f"actions/runs/{run_id}/jobs?filter=latest&per_page=100")
    jobs = {job["name"]: job for job in listing["jobs"]}
    if len(jobs) != listing["total_count"]:
        raise InputError(f"run {run_id}: incomplete or ambiguous latest job listing")
    return jobs


def attempt_number(artifact_name, base_name):
    prefix = f"{base_name}-attempt-"
    if not artifact_name.startswith(prefix):
        return None
    suffix = artifact_name.removeprefix(prefix)
    return int(suffix) if RUN_ID.fullmatch(suffix) else None


def attempt_artifact(artifacts, name, job):
    started = datetime.fromisoformat(job["started_at"])
    completed = datetime.fromisoformat(job["completed_at"])
    scoped = [
        (number, item)
        for item in artifacts
        if (number := attempt_number(item["name"], name)) is not None
    ]
    if scoped:
        newest = max(number for number, _ in scoped)
        target_name = f"{name}-attempt-{newest}"
        matches = [
            item
            for number, item in scoped
            if number == newest
            and started <= datetime.fromisoformat(item["created_at"]) <= completed
        ]
    else:
        target_name = name
        matches = [
            item
            for item in artifacts
            if item["name"] == name
            and started <= datetime.fromisoformat(item["created_at"]) <= completed
        ]
    if len(matches) != 1:
        raise InputError(
            f"expected one {target_name!r} artifact during {job['name']} attempt {job['run_attempt']}, "
            f"found {len(matches)}"
        )
    if matches[0]["expired"]:
        raise InputError(
            f"{target_name!r} artifact for attempt {job['run_attempt']} has expired"
        )
    return matches[0]


def run_artifacts(repo, run_id):
    artifacts = []
    page = 1
    while True:
        listing = api(repo, f"actions/runs/{run_id}/artifacts?per_page=100&page={page}")
        batch = listing["artifacts"]
        artifacts.extend(batch)
        if len(artifacts) >= listing["total_count"] or not batch:
            break
        page += 1
    if len(artifacts) != listing["total_count"]:
        raise InputError(f"run {run_id}: incomplete artifact listing")
    return artifacts


def download(repo, run_id, name, root, job):
    artifact = attempt_artifact(run_artifacts(repo, run_id), name, job)
    root.mkdir()
    archive = root.with_suffix(".zip")
    endpoint = f"repos/{repo}/actions/artifacts/{artifact['id']}/zip"
    try:
        with archive.open("wb") as target:
            result = subprocess.run(
                ["gh", "api", endpoint],
                stdout=target,
                stderr=subprocess.PIPE,
                encoding="utf-8",
                check=False,
            )
        if result.returncode != 0:
            raise InputError(f"gh api {endpoint}: {result.stderr.strip()}")
        with ZipFile(archive) as packed:
            packed.extractall(root)
    finally:
        archive.unlink(missing_ok=True)
    return artifact["id"]


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def unpack_device(root, ipa, bundle_id):
    archive = root / "Fcitx5-app.tar.gz"
    expected = (root / "SHA256SUMS").read_text(encoding="utf-8").split()
    if expected != [digest(archive), archive.name]:
        raise InputError(f"SHA256SUMS does not match {archive.name}")
    with tarfile.open(archive, "r:gz") as packed:
        packed.extractall(root, filter="data")
    app = root / APP
    if list((app / "PlugIns").glob("*.appex")) != [app / EXTENSION]:
        raise InputError("expected only PlugIns/Rime.appex in the signing archive")
    for relative, identifier, entitlements in (
        (Path(), bundle_id, "app.entitlements"),
        (EXTENSION, f"{bundle_id}.Rime", "keyboard.entitlements"),
    ):
        bundle = app / relative
        ipa_bundle = ipa / "Payload" / APP.name / relative
        plist = bundle / "Info.plist"
        info = plistlib.loads(plist.read_bytes())
        if (
            info["CFBundleIdentifier"] != identifier
            or info["TinyPYAppGroupIdentifier"] != f"group.{bundle_id}"
        ):
            raise InputError(f"{relative}: wrong compiled bundle ID or App Group")
        template = plistlib.loads((root / "assets" / entitlements).read_bytes())
        if template.get("com.apple.security.application-groups") != [
            f"group.{bundle_id}"
        ]:
            raise InputError(f"{entitlements}: wrong App Group")
        for name in ("Info.plist", info["CFBundleExecutable"]):
            if digest(bundle / name) != digest(ipa_bundle / name):
                raise InputError(
                    f"unsigned IPA and signing archive disagree: {relative / name}"
                )
    data = app / EXTENSION / "share/rime-data"
    if not all(
        (data / path).is_file()
        for path in (
            "build/rime_ice.prism.bin",
            "data/english_gloss.bkt",
            "data/first_row.bkt",
            "data/next_word.bkt",
        )
    ):
        raise InputError("the signing archive lacks precompiled TinyPY Rime data")


def check_release_inputs(
    repo, ci_run_id, e2e_run_ids, bundle_id, output, waive_reason="", device_test=False
):
    """With device_test set, only the CI build is checked: that IPA installs on the
    registered test iPhones alone, and typing on a real phone is the test it is for.
    Anything given to other people (release, TestFlight) needs the e2e runs below.

    With waive_reason set (who decided and why, quoted in the release log), required
    scenarios that did not pass are listed as waived instead of blocking, and one
    verified typing pass is enough. Every scenario that did pass is still verified."""
    ci_info = run_info(repo, ci_run_id, CI_WORKFLOW, {"push", "workflow_dispatch"})
    if ci_info["head_branch"] != "tinypy" or ci_info["conclusion"] != "success":
        raise InputError("the selected CI run must be successful on tinypy")
    ci_sha = ci_info["head_sha"]
    e2e_inputs = []
    waived = []
    for run_id in e2e_run_ids:
        info = run_info(
            repo, run_id, E2E_WORKFLOW, {"workflow_run", "workflow_dispatch"}
        )
        test_sha = ci_sha if info["event"] == "workflow_run" else info["head_sha"]
        if test_sha != ci_sha and not test_only(
            api(repo, f"compare/{ci_sha}...{test_sha}")
        ):
            raise InputError(
                f"run {run_id}: manual test revision is not a test-only descendant"
            )
        jobs = latest_jobs(repo, run_id)
        required = []
        expected = dict(REQUIRED_E2E)
        # A migration job the run skipped (not asked for) does not count as run.
        if any(
            name.startswith("migration") and job.get("conclusion") != "skipped"
            for name, job in jobs.items()
        ):
            expected |= MIGRATION_E2E
        for job_name, (name, test_name) in expected.items():
            try:
                required.append((required_job(jobs, job_name, run_id), name, test_name))
            except InputError as error:
                if not waive_reason:
                    raise
                waived.append(str(error))
        typing = [
            (job, f"tinypy-e2e-{match[1]}", "test_typing")
            for job_name, job in sorted(jobs.items())
            if (match := TYPING_JOB.fullmatch(job_name))
            and job["conclusion"] == "success"
        ]
        if not typing and not waive_reason:
            raise InputError(f"run {run_id} has no successful typing jobs")
        e2e_inputs.append((run_id, info["run_attempt"], test_sha, required + typing))

    device_job = required_job(latest_jobs(repo, ci_run_id), "build (OS64)", ci_run_id)
    output.mkdir(parents=True)
    device = output / "device"
    download(repo, ci_run_id, "os64-signing-app", device, device_job)
    check_source((device / "source.txt").read_text(encoding="utf-8"), ci_run_id, ci_sha)
    ipa = output / "unsigned-ipa"
    download(repo, ci_run_id, "Fcitx5.ipa", ipa, device_job)
    unpack_device(device, ipa, bundle_id)

    passes = []
    required_passes = []
    for run_id, _, test_sha, scenarios in e2e_inputs:
        for job, name, test_name in scenarios:
            root = output / f"{run_id}-{name}"
            try:
                artifact_id = download(repo, run_id, name, root, job)
                check_source(
                    (root / "source.txt").read_text(encoding="utf-8"),
                    ci_run_id,
                    ci_sha,
                    test_sha=test_sha,
                )
                if not scenario_pass(root, test_name):
                    raise InputError(
                        f"expected exactly one non-skipped, passing {test_name} result"
                    )
                part = MIGRATION_ARTIFACTS.get(name)
                if part and not migration_part_complete(root, part):
                    raise InputError(
                        f"migration-faults.json must record every step of part {part} "
                        "and end with its part-complete record"
                    )
            except (
                OSError,
                ValueError,
                KeyError,
                BadZipFile,
                ElementTree.ParseError,
            ) as error:
                raise InputError(f"run {run_id} / {name}: {error}") from error
            verified = (
                f"{run_id}/{job['name']} attempt {job['run_attempt']} "
                f"artifact {artifact_id} @ {test_sha}"
            )
            (passes if test_name == "test_typing" else required_passes).append(verified)
    need = TYPING_PASSES
    if len(passes) < need and not device_test:
        raise InputError(
            f"verified {len(passes)} typing passes for CI {ci_run_id}; need at least {need}"
        )

    current_ci = run_info(repo, ci_run_id, CI_WORKFLOW, {"push", "workflow_dispatch"})
    if current_ci["run_attempt"] != ci_info["run_attempt"]:
        raise InputError(
            f"CI run {ci_run_id} was rerun during preflight; run the check again"
        )
    for run_id, attempt, _, _ in e2e_inputs:
        current = run_info(
            repo, run_id, E2E_WORKFLOW, {"workflow_run", "workflow_dispatch"}
        )
        if current["run_attempt"] != attempt:
            raise InputError(
                f"e2e run {run_id} was rerun during preflight; run the check again"
            )
    print(
        f"CI {ci_run_id} @ {ci_sha}: OS64 archive and unsigned IPA checked and unpacked"
    )
    if device_test:
        print(
            "Test iPhone build: simulator e2e not checked; not for TestFlight or release"
        )
        return
    print(
        f"Verified {len(passes)} typing passes and {len(required_passes)} "
        "lifecycle, stress, screen and (when run) migration passes:"
    )
    for verified in passes + required_passes:
        print(f"  {verified}")
    if waive_reason:
        print(f"WAIVED: {waive_reason}")
        for line in waived:
            print(f"  waived: {line}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run", action="store_true", help="check inputs without signing"
    )
    parser.add_argument("--repository", required=True)
    parser.add_argument("--ci-run-id", required=True)
    parser.add_argument("--e2e-run-ids", default="")
    parser.add_argument("--bundle-identifier", default="app.tinypy.ios")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--waive-reason",
        default="",
        help="who decided, and why, to let failed required scenarios through (logged)",
    )
    parser.add_argument(
        "--device-test",
        action="store_true",
        help="IPA for the registered test iPhones only: check the CI build, no e2e runs",
    )
    args = parser.parse_args()
    if args.device_test and (args.e2e_run_ids.strip() or args.waive_reason.strip()):
        parser.error("--device-test takes no e2e run IDs and no waive reason")
    runs = (
        []
        if args.device_test
        else [value.strip() for value in args.e2e_run_ids.split(",")]
    )
    if not all(RUN_ID.fullmatch(value) for value in [args.ci_run_id, *runs]):
        parser.error(
            "enter a numeric CI run ID and one or more comma-separated numeric e2e run IDs"
        )
    if len(set(runs)) != len(runs):
        parser.error("each e2e run ID may appear only once")
    try:
        check_release_inputs(
            args.repository,
            args.ci_run_id,
            runs,
            args.bundle_identifier,
            args.output,
            args.waive_reason.strip(),
            args.device_test,
        )
    except (
        OSError,
        ValueError,
        KeyError,
        BadZipFile,
        tarfile.TarError,
        ElementTree.ParseError,
    ) as error:
        sys.exit(f"Release input check failed: {error}")
    if args.dry_run:
        print("Dry run complete; no Apple calls or signing.")


if __name__ == "__main__":
    main()
