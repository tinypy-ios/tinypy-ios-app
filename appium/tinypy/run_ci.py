import json
import os
import subprocess
import sys
from pathlib import Path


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
    app = unpack(download)
    results = []
    test = Path(__file__).with_name(os.environ.get("TINYPY_E2E_TEST", "test_typing.py"))
    runs = int(os.environ.get("TINYPY_E2E_RUNS", "3"))
    for attempt in range(1, runs + 1):
        folder = artifacts / f"run-{attempt}"
        folder.mkdir(exist_ok=True)
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-v",
                str(test),
                f"--junitxml={folder / 'pytest.xml'}",
            ],
            env={
                **os.environ,
                "TINYPY_SIMULATOR_APP": str(app),
                "TINYPY_E2E_ARTIFACTS": str(folder),
            },
            check=False,
        )
        memory_path = folder / "memory.json"
        results.append(
            {
                "attempt": attempt,
                "pytest_exit_code": result.returncode,
                "memory": json.loads(memory_path.read_text(encoding="utf-8"))
                if memory_path.is_file()
                else None,
            }
        )
        (artifacts / "memory.json").write_text(
            json.dumps({"runs": results}, indent=2) + "\n", encoding="utf-8"
        )
    return int(any(item["pytest_exit_code"] != 0 for item in results))


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
