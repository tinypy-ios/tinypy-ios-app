"""Host tests for per-attempt e2e workflow artifacts and release-input resolution (T6)."""

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "e2e.yml"
SPEC = importlib.util.spec_from_file_location(
    "release_inputs", ROOT / "scripts" / "check_release_inputs.py"
)
release_inputs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_inputs)


def upload_steps() -> list[tuple[str, bool]]:
    text = WORKFLOW.read_text(encoding="utf-8").replace("\r\n", "\n")
    found = []
    for match in re.finditer(
        r"uses: actions/upload-artifact@v\d+\n        with:\n((?:          .+\n)+)",
        text,
    ):
        block = match.group(1)
        name_match = re.search(r"^          name: (.+)$", block, re.MULTILINE)
        assert name_match is not None, block
        overwrite = "overwrite: true" in block
        found.append((name_match.group(1), overwrite))
    return found


def test_every_e2e_upload_includes_run_attempt_and_never_overwrites() -> None:
    uploads = upload_steps()
    names = [name for name, _ in uploads]

    assert names == [
        "tinypy-e2e-${{ matrix.attempt }}-attempt-${{ github.run_attempt }}",
        "tinypy-junit-e2e-${{ matrix.attempt }}-attempt-${{ github.run_attempt }}",
        "tinypy-lifecycle-attempt-${{ github.run_attempt }}",
        "tinypy-junit-lifecycle-attempt-${{ github.run_attempt }}",
        "tinypy-migration-${{ matrix.part }}-attempt-${{ github.run_attempt }}",
        "tinypy-junit-migration-${{ matrix.part }}-attempt-${{ github.run_attempt }}",
        "tinypy-screens-${{ matrix.role }}-attempt-${{ github.run_attempt }}",
        "tinypy-junit-screens-${{ matrix.role }}-attempt-${{ github.run_attempt }}",
        "tinypy-screen-overview-attempt-${{ github.run_attempt }}",
    ]
    assert all("${{ github.run_attempt }}" in name for name in names)
    assert all(not overwrite for _, overwrite in uploads)


def test_release_inputs_reads_expected_names_for_attempt_1_attempt_6_and_old_run() -> None:
    scenarios = [
        ("simulator (1)", "tinypy-e2e-1"),
        ("simulator (2)", "tinypy-e2e-2"),
        ("simulator (3)", "tinypy-e2e-3"),
        ("lifecycle", "tinypy-lifecycle"),
        ("migration (a)", "tinypy-migration-a"),
        ("migration (b)", "tinypy-migration-b"),
        ("migration (c)", "tinypy-migration-c"),
        ("screens (largest)", "tinypy-screens-largest"),
        ("screens (standard)", "tinypy-screens-standard"),
        ("screens (smallest)", "tinypy-screens-smallest"),
    ]
    # Attempt 1 run
    window_a1 = ("2026-12-13T01:00:00Z", "2026-12-13T02:00:00Z")
    artifacts_a1 = [
        {
            "name": f"{base}-attempt-1",
            "id": idx,
            "expired": False,
            "created_at": "2026-12-13T01:55:00Z",
        }
        for idx, (_, base) in enumerate(scenarios, start=1)
    ]
    picked_a1 = {
        job_name: release_inputs.attempt_artifact(
            artifacts_a1,
            base,
            {
                "name": job_name,
                "run_attempt": 1,
                "started_at": window_a1[0],
                "completed_at": window_a1[1],
            },
        )["name"]
        for job_name, base in scenarios
    }
    assert picked_a1 == {job_name: f"{base}-attempt-1" for job_name, base in scenarios}

    # Attempt 6 run (with earlier attempt-1 and attempt-2 artifacts still present)
    window_a6 = ("2026-12-13T12:00:00Z", "2026-12-13T13:30:00Z")
    artifacts_a6 = [
        *artifacts_a1,
        *[
            {
                "name": f"{base}-attempt-2",
                "id": 100 + idx,
                "expired": False,
                "created_at": "2026-12-13T07:00:00Z",
            }
            for idx, (_, base) in enumerate(scenarios, start=1)
        ],
        *[
            {
                "name": f"{base}-attempt-6",
                "id": 600 + idx,
                "expired": False,
                "created_at": "2026-12-13T13:25:00Z",
            }
            for idx, (_, base) in enumerate(scenarios, start=1)
        ],
    ]
    picked_a6 = {
        job_name: release_inputs.attempt_artifact(
            artifacts_a6,
            base,
            {
                "name": job_name,
                "run_attempt": 6,
                "started_at": window_a6[0],
                "completed_at": window_a6[1],
            },
        )["name"]
        for job_name, base in scenarios
    }
    assert picked_a6 == {job_name: f"{base}-attempt-6" for job_name, base in scenarios}

    # Old unsuffixed run (like e2e 49053919768)
    artifacts_old = [
        {
            "name": base,
            "id": 900 + idx,
            "expired": False,
            "created_at": "2026-12-13T13:25:00Z",
        }
        for idx, (_, base) in enumerate(scenarios, start=1)
    ]
    picked_old = {
        job_name: release_inputs.attempt_artifact(
            artifacts_old,
            base,
            {
                "name": job_name,
                "run_attempt": 6,
                "started_at": window_a6[0],
                "completed_at": window_a6[1],
            },
        )["name"]
        for job_name, base in scenarios
    }
    assert picked_old == {job_name: base for job_name, base in scenarios}
