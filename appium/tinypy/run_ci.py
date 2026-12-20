import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree


def unpack(download: Path) -> Path:
    apps = list(download.rglob("Fcitx5.app"))
    if not apps:
        archives = list(download.rglob("*.zip"))
        assert len(archives) == 1, f"Expected one simulator ZIP; found {archives}"
        output = download / "extracted"
        output.mkdir()
        subprocess.run(["ditto", "-x", "-k", str(archives[0]), str(output)], check=True)
        apps = list(output.rglob("Fcitx5.app"))
    assert len(apps) == 1, f"Expected one Fcitx5.app; found {apps}"
    app = apps[0]
    rime_data = app / "PlugIns/Rime.appex/share/rime-data"
    # TinyPY ships precompiled data only: the keyboard never deploys on the phone.
    assert (rime_data / "build/default.yaml").is_file(), f"RIME data missing in {app}"
    assert (rime_data / "build/rime_ice.table.bin").is_file(), (
        f"RIME dictionary missing in {app}"
    )
    return app.resolve()


def main(download: Path) -> int:
    artifacts = Path("artifacts/tinypy").resolve()
    artifacts.mkdir(parents=True, exist_ok=True)
    grammar = (
        Path(__file__).resolve().parents[2] / "tinypy/tests/data/grammar-ab-paired.tsv"
    )
    if grammar.is_file():
        shutil.copy2(grammar, artifacts / grammar.name)
    app = unpack(download)
    results = []
    test = Path(__file__).with_name(os.environ.get("TINYPY_E2E_TEST", "test_typing.py"))
    runs = int(os.environ.get("TINYPY_E2E_RUNS", "3"))
    # A run that never reached the test body (simulator, Appium or WebDriverAgent did
    # not come up) says nothing about TinyPY: it is recorded and repeated on a fresh
    # simulator, at most twice per job. A failure inside the test body is never retried.
    spare = 2
    counted = 0
    attempt = 0
    while counted < runs:
        attempt += 1
        folder = artifacts / f"run-{attempt}"
        folder.mkdir(exist_ok=True)
        report = folder / "pytest.xml"
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-v",
                str(test),
                f"--junitxml={report}",
            ],
            env={
                **os.environ,
                "TINYPY_SIMULATOR_APP": str(app),
                "TINYPY_E2E_ARTIFACTS": str(folder),
            },
            check=False,
        )
        cases = []
        if report.is_file():
            cases = list(ElementTree.parse(report).getroot().iter("testcase"))
        failures = sum(len(case.findall("failure")) for case in cases)
        errors = sum(len(case.findall("error")) for case in cases)
        skipped = sum(len(case.findall("skipped")) for case in cases)
        passed = (
            result.returncode == 0
            and bool(cases)
            and not (failures or errors or skipped)
        )
        infrastructure = result.returncode != 0 and failures == 0 and spare > 0
        memory_path = folder / "memory.json"
        if not memory_path.is_file():
            memory_path = folder / "populated-gloss/memory.json"
        results.append(
            {
                "attempt": attempt,
                "pytest_exit_code": result.returncode,
                "failures": failures,
                "errors": errors,
                "skipped": skipped,
                "infrastructure_retry": infrastructure,
                "passed": passed,
                "memory": json.loads(memory_path.read_text(encoding="utf-8"))
                if memory_path.is_file()
                else None,
            }
        )
        (artifacts / "memory.json").write_text(
            json.dumps({"runs": results}, indent=2) + "\n", encoding="utf-8"
        )
        if infrastructure:
            # A new UDID cannot help if the same CoreSimulator service is wedged.
            if os.environ.get("TINYPY_WDA_DERIVED_DATA"):
                subprocess.run(
                    [
                        sys.executable,
                        str(Path(__file__).with_name("setup_ci.py")),
                        "restart",
                    ],
                    check=True,
                )
            spare -= 1
            continue
        counted += 1
    return int(
        any(not item["passed"] for item in results if not item["infrastructure_retry"])
    )


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
