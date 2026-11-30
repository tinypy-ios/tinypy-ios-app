"""Validate and stage existing CI artifacts without contacting Apple or signing."""

import argparse
import hashlib
import json
import plistlib
import re
import subprocess
import sys
import tarfile
from pathlib import Path
from xml.etree import ElementTree

RUN_ID = re.compile(r"[1-9][0-9]*")
SHA = re.compile(r"[0-9a-f]{40}")
TYPING_JOB = re.compile(r"simulator \(([123])\)")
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
        raise InputError("source.txt test_sha does not match the expected test revision")


def test_only(comparison):
    files = comparison.get("files", [])
    return (
        comparison.get("status") == "ahead"
        and 0 < len(files) < 300
        and all(
            path == E2E_WORKFLOW or path.startswith("appium/")
            for file in files
            for path in (file["filename"], file.get("previous_filename", file["filename"]))
        )
    )


def qualifying_slots(jobs):
    return sorted(
        {
            match[1]
            for job in jobs
            if (match := TYPING_JOB.fullmatch(job["name"])) and job["conclusion"] == "success"
        }
    )


def typing_pass(root):
    runs = json.loads((root / "memory.json").read_text(encoding="utf-8"))["runs"]
    counted = [run for run in runs if run["infrastructure_retry"] is False]
    if len(counted) != 1:
        return False
    run = counted[0]
    if run["passed"] is not True or run["pytest_exit_code"] != 0:
        return False
    report = root / f"run-{int(run['attempt'])}" / "pytest.xml"
    cases = list(ElementTree.parse(report).getroot().iter("testcase"))
    return (
        len(cases) == 1
        and cases[0].get("name") == "test_typing"
        and all(cases[0].find(tag) is None for tag in ("failure", "error", "skipped"))
    )


def gh(*args):
    result = subprocess.run(["gh", *args], capture_output=True, encoding="utf-8", check=False)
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
    # Re-runs are accepted: GitHub cancels macOS jobs that get no runner, and a re-run
    # builds the same commit with the same workflow file. download() refuses an artifact
    # name that appears more than once, so one attempt can never shadow another.
    return info


def single_artifact(artifacts, name):
    matches = [item for item in artifacts if item["name"] == name and not item.get("expired")]
    if len(matches) != 1:
        raise InputError(f"expected exactly one artifact named {name!r}, found {len(matches)}")
    return matches[0]


def download(repo, run_id, name, root):
    listing = api(repo, f"actions/runs/{run_id}/artifacts?per_page=100&name={name}")
    single_artifact(listing["artifacts"], name)
    root.mkdir()
    gh("run", "download", run_id, "--repo", repo, "--name", name, "--dir", str(root))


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
        if template.get("com.apple.security.application-groups") != [f"group.{bundle_id}"]:
            raise InputError(f"{entitlements}: wrong App Group")
        for name in ("Info.plist", info["CFBundleExecutable"]):
            if digest(bundle / name) != digest(ipa_bundle / name):
                raise InputError(f"unsigned IPA and signing archive disagree: {relative / name}")
    data = app / EXTENSION / "share/rime-data"
    if not all(
        (data / path).is_file()
        for path in (
            "build/rime_ice.prism.bin",
            "data/english_gloss.bkt",
        )
    ):
        raise InputError("the signing archive lacks precompiled TinyPY Rime data")


def check_release_inputs(repo, ci_run_id, e2e_run_ids, bundle_id, output):
    ci_info = run_info(repo, ci_run_id, CI_WORKFLOW, {"push", "workflow_dispatch"})
    if ci_info["head_branch"] != "tinypy" or ci_info["conclusion"] != "success":
        raise InputError("the selected CI run must be successful on tinypy")
    ci_sha = ci_info["head_sha"]
    output.mkdir(parents=True)
    device = output / "device"
    download(repo, ci_run_id, "os64-signing-app", device)
    check_source((device / "source.txt").read_text(encoding="utf-8"), ci_run_id, ci_sha)
    ipa = output / "unsigned-ipa"
    download(repo, ci_run_id, "Fcitx5.ipa", ipa)
    unpack_device(device, ipa, bundle_id)

    passes = []
    for run_id in e2e_run_ids:
        info = run_info(repo, run_id, E2E_WORKFLOW, {"workflow_run", "workflow_dispatch"})
        test_sha = ci_sha if info["event"] == "workflow_run" else info["head_sha"]
        if test_sha != ci_sha and not test_only(api(repo, f"compare/{ci_sha}...{test_sha}")):
            raise InputError(f"run {run_id}: manual test revision is not a test-only descendant")
        # The latest attempt of each job: a simulator that passed on a re-run counts.
        jobs = api(repo, f"actions/runs/{run_id}/jobs?filter=latest&per_page=100")["jobs"]
        slots = qualifying_slots(jobs)
        if not slots:
            raise InputError(f"run {run_id} has no successful typing jobs")
        for slot in slots:
            name = f"tinypy-e2e-{slot}"
            root = output / f"{run_id}-{name}"
            download(repo, run_id, name, root)
            try:
                check_source(
                    (root / "source.txt").read_text(encoding="utf-8"),
                    ci_run_id,
                    ci_sha,
                    test_sha=test_sha,
                )
                if not typing_pass(root):
                    raise InputError("expected exactly one non-skipped, passing test_typing result")
            except (OSError, ValueError, KeyError, ElementTree.ParseError) as error:
                raise InputError(f"run {run_id} / {name}: {error}") from error
            passes.append(f"{run_id}/{slot} @ {test_sha}")
    if len(passes) < 3:
        raise InputError(
            f"verified {len(passes)} typing passes for CI {ci_run_id}; need at least 3"
        )

    run_info(repo, ci_run_id, CI_WORKFLOW, {"push", "workflow_dispatch"})
    for run_id in e2e_run_ids:
        run_info(repo, run_id, E2E_WORKFLOW, {"workflow_run", "workflow_dispatch"})
    print(f"CI {ci_run_id} @ {ci_sha}: OS64 archive and unsigned IPA checked and unpacked")
    print(f"Verified {len(passes)} typing passes: {', '.join(passes)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="check inputs without signing")
    parser.add_argument("--repository", required=True)
    parser.add_argument("--ci-run-id", required=True)
    parser.add_argument("--e2e-run-ids", required=True)
    parser.add_argument("--bundle-identifier", default="app.tinypy.ios")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    runs = [value.strip() for value in args.e2e_run_ids.split(",")]
    if not all(RUN_ID.fullmatch(value) for value in [args.ci_run_id, *runs]):
        parser.error(
            "enter a numeric CI run ID and one or more comma-separated numeric e2e run IDs"
        )
    if len(set(runs)) != len(runs):
        parser.error("each e2e run ID may appear only once")
    try:
        check_release_inputs(
            args.repository, args.ci_run_id, runs, args.bundle_identifier, args.output
        )
    except (OSError, ValueError, KeyError, tarfile.TarError, ElementTree.ParseError) as error:
        sys.exit(f"Release input check failed: {error}")
    if args.dry_run:
        print("Dry run complete; no Apple calls or signing.")


if __name__ == "__main__":
    main()
