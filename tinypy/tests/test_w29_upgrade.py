from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_w9_deploy import LIBRIME_VERSION, ROOT, RIME_ICE_COMMIT, prebuilt_data_version
from test_w25_bridge import _vcvars


MARKER = ".tinypy-data-version"
OLD_VERSION = f"tinypy-2.0.4-rime-ice-{RIME_ICE_COMMIT}-librime-{LIBRIME_VERSION}"
NEW_VERSION = f"tinypy-2.1.4-rime-ice-{RIME_ICE_COMMIT}-librime-{LIBRIME_VERSION}"


def test_data_version():
    assert prebuilt_data_version("2.1.4") == NEW_VERSION != OLD_VERSION
    build_script = (ROOT / "tinypy/ci/build-rime-data.sh").read_text(encoding="utf-8")
    assert 'cd "$output/TinyPY-iOS-2.1.4"' in build_script
    # The app has its own version; an app-only release must not make phones rebuild the data.
    for path in ("cmake/MacOSXBundleInfo.plist.in", "keyboard/Info.plist.in"):
        source = (ROOT / path).read_text(encoding="utf-8")
        for key in ("CFBundleVersion", "CFBundleShortVersionString"):
            assert re.search(rf"<key>{key}</key>\s*<string>2\.1\.5</string>", source)


def test_upgrade_invalidates_only_stale_build(tmp_path):
    runtime = (ROOT / "common/runtime_main.cpp").read_text(encoding="utf-8")
    production = runtime.split("namespace fs = std::filesystem;", 1)[1].split(
        "FCITX_DEFINE_STATIC_ADDON_REGISTRY", 1
    )[0]
    source = tmp_path / "upgrade.cpp"
    source.write_text(
        "#include <filesystem>\n#include <fstream>\n#include <iostream>\n#include <sstream>\n"
        "#define FCITX_WARN() std::cerr\nnamespace fs = std::filesystem;\n"
        + production
        + '\nint main() { prepareTinyPyRimeData("bundle/share", "store"); }\n',
        encoding="utf-8",
    )
    executable = tmp_path / ("upgrade.exe" if os.name == "nt" else "upgrade")
    if os.name == "nt":
        vcvars = _vcvars()
        if vcvars is None:
            pytest.skip("MSVC compiler unavailable")
        script = tmp_path / "compile.cmd"
        script.write_text(
            f'@echo off\ncall "{vcvars}"\nif errorlevel 1 exit /b 1\n'
            f'cl /nologo /EHsc /std:c++17 "{source.name}" /Fe:"{executable.name}"\n',
            encoding="ascii",
        )
        command = ["cmd", "/d", "/c", str(script)]
    else:
        compiler = shutil.which("c++")
        if compiler is None:
            pytest.skip("C++ compiler unavailable")
        command = [compiler, "-std=c++17", str(source), "-o", str(executable)]
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr

    shared = tmp_path / "bundle/share/rime-data"
    shared.mkdir(parents=True)
    (shared / MARKER).write_text(NEW_VERSION + "\n", encoding="utf-8")
    store = tmp_path / "store/data/rime"
    build = store / "build"
    build.mkdir(parents=True)
    (store / MARKER).write_text(OLD_VERSION + "\n", encoding="utf-8")
    (build / "rime_ice.table.bin").write_bytes(b"stale")
    learned = store / "rime_ice.userdb" / "000001.ldb"
    learned.parent.mkdir()
    blacklist = store / "deleted_phrases.tsv"
    saved = {learned: b"learned data", blacklist: "pg\t苹果\t1\n".encode()}
    for path, contents in saved.items():
        path.write_bytes(contents)

    subprocess.run([str(executable)], cwd=tmp_path, check=True)
    assert not build.exists()
    assert (store / MARKER).read_text(encoding="utf-8") == NEW_VERSION + "\n"
    build.mkdir()
    rebuilt = build / "rime_ice.table.bin"
    rebuilt.write_bytes(b"replacement")
    subprocess.run([str(executable)], cwd=tmp_path, check=True)
    assert rebuilt.read_bytes() == b"replacement"
    for path, contents in saved.items():
        assert path.read_bytes() == contents
