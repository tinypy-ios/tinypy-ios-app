"""Production bridge regression tests for learned-word store merging."""

from __future__ import annotations

import ctypes as C
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DLL = Path(os.environ.get("TINYPY_LIBRIME_DLL", "__missing_librime.dll"))
BASE = Path(os.environ.get("TINYPY_RIME_USER_DIR", "__missing_rime_user"))
INCLUDE = DLL.parent.parent / "include"
LIB = DLL.parent / "rime.lib"
USERDB = "rime_ice.userdb"
PRIVATE_WORD = "w25_private_entry\tw25private\t10\n"
GROUP_WORD = "w25_group_entry\tw25group\t10\n"


def _vcvars() -> Path | None:
    candidates = [
        Path(os.environ.get("VCVARSALL", "")),
        Path(
            "C:\\Program Files\\Microsoft Visual Studio\\2022\\BuildTools\\VC\\"
            "Auxiliary\\Build\\vcvars64.bat"
        ),
        Path(
            "C:\\Program Files (x86)\\Microsoft Visual Studio\\2022\\BuildTools\\VC\\"
            "Auxiliary\\Build\\vcvars64.bat"
        ),
    ]
    for candidate in candidates:
        if str(candidate) and candidate.is_file():
            return candidate
    return None


def _compile_bridge(output: Path) -> None:
    vcvars = _vcvars()
    if vcvars is None or shutil.which("cmd") is None:
        pytest.skip("MSVC vcvars64.bat is unavailable")
    source = ROOT / "common" / "RimeUserDataBridge.cpp"
    script = output.parent / "build-bridge.cmd"
    script.write_text(
        "@echo off\n"
        f'call "{vcvars}"\n'
        "if errorlevel 1 exit /b 1\n"
        f'cl /nologo /EHsc /MD /std:c++17 /LD /I "{INCLUDE}" '
        f'"{source}" "{LIB}" /link '
        f'/export:tinypy_rime_merge_user_data /out:"{output}"\n',
        encoding="ascii",
    )
    result = subprocess.run(
        ["cmd", "/d", "/c", str(script)],
        check=False,
        capture_output=True,
        text=True,
        cwd=output.parent,
    )
    if result.returncode:
        raise AssertionError(result.stdout + result.stderr)


def _run_bridge(bridge: Path, source: Path, destination: Path, work: Path) -> bool:
    exports = work / "exports"
    result = subprocess.run(
        [
            sys.executable,
            __file__,
            str(bridge),
            str(source),
            str(destination),
            str(exports),
        ],
        cwd=work.parent,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() in {"True", "False"}, result.stderr
    return result.stdout.strip() == "True"


def _seed(user_dir: Path, text: str, root: Path) -> None:
    from test_w22_librime_merge import _import_seed

    shutil.copytree(BASE / USERDB, user_dir / USERDB)
    (root / "logs").mkdir(exist_ok=True)
    _import_seed(user_dir, text, root)
    exported = _export(user_dir, root / f"{user_dir.name}-before.txt")
    assert all(line.split("\t", 2)[0] + "\t" in exported for line in text.splitlines())


def _export(user_dir: Path, output: Path) -> str:
    from test_w22_librime_merge import _export

    return _export(user_dir, output)


@pytest.fixture(scope="module")
def bridge(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if (
        not DLL.is_file()
        or not BASE.is_dir()
        or not INCLUDE.is_dir()
        or not LIB.is_file()
    ):
        pytest.skip("set TINYPY_LIBRIME_DLL and TINYPY_RIME_USER_DIR")
    output = tmp_path_factory.mktemp("bridge") / "tinypy-bridge.dll"
    _compile_bridge(output)
    return output


def _case(
    bridge: Path,
    tmp_path: Path,
    private_seed: str | None,
    group_seed: str | None,
    *,
    group_to_private: bool = False,
) -> tuple[bool, str]:
    private = tmp_path / "private"
    group = tmp_path / "group"
    for root, seed in [(private, private_seed), (group, group_seed)]:
        root.mkdir()
        if seed is not None:
            _seed(root, seed, tmp_path)
    source, destination = (group, private) if group_to_private else (private, group)
    return _merge_staged(bridge, tmp_path, source, destination)


def _merge_staged(
    bridge: Path, root: Path, source: Path, destination: Path
) -> tuple[bool, str]:
    work = root / "work"
    staged_source = work / "source"
    staged_destination = work / "destination"
    for original, staged in [
        (source, staged_source),
        (destination, staged_destination),
    ]:
        staged.mkdir(parents=True)
        store = original / USERDB
        if store.is_dir():
            shutil.copytree(store, staged / USERDB)
        elif store.exists():
            shutil.copyfile(store, staged / USERDB)
    result = _run_bridge(bridge, staged_source, staged_destination, work)
    return result, _export(staged_destination, root / "merged.txt") if result else ""


def test_private_first(bridge: Path, tmp_path: Path) -> None:
    result, text = _case(bridge, tmp_path, PRIVATE_WORD, GROUP_WORD)
    print(f"private-first bridge_return={result}")
    assert result
    assert PRIVATE_WORD in text and GROUP_WORD in text


def test_group_first(bridge: Path, tmp_path: Path) -> None:
    result, text = _case(
        bridge, tmp_path, PRIVATE_WORD, GROUP_WORD, group_to_private=True
    )
    print(f"group-first bridge_return={result}")
    assert result
    assert PRIVATE_WORD in text and GROUP_WORD in text


@pytest.mark.parametrize("private_empty", [True, False])
def test_empty_store(bridge: Path, tmp_path: Path, private_empty: bool) -> None:
    seed = PRIVATE_WORD
    result, text = _case(
        bridge,
        tmp_path,
        None if private_empty else seed,
        seed if private_empty else None,
    )
    print(f"one-empty bridge_return={result}")
    assert result
    assert seed in text


@pytest.mark.parametrize("group_to_private", [False, True])
def test_corrupt_store(bridge: Path, tmp_path: Path, group_to_private: bool) -> None:
    private = tmp_path / "private"
    group = tmp_path / "group"
    private.mkdir()
    group.mkdir()
    (private / USERDB).write_text("not a leveldb", encoding="utf-8")
    _seed(group, GROUP_WORD, tmp_path)
    source, destination = (group, private) if group_to_private else (private, group)
    result, _ = _merge_staged(bridge, tmp_path, source, destination)
    print(f"one-corrupt bridge_return={result}")
    assert not result
    assert (private / USERDB).read_text(encoding="utf-8") == "not a leveldb"
    assert GROUP_WORD in _export(group, tmp_path / "check-group.txt")


def test_both_populated(bridge: Path, tmp_path: Path) -> None:
    additional_private = "w25_private_other\tw25privateother\t10\n"
    additional_group = "w25_group_other\tw25groupother\t10\n"
    shared = "w25_shared_entry\tw25shared\t10\n"
    result, text = _case(
        bridge,
        tmp_path,
        PRIVATE_WORD + additional_private + shared,
        GROUP_WORD + additional_group + shared,
    )
    print(f"both-populated bridge_return={result}")
    assert result
    assert all(
        text.count(word) == 1
        for word in (
            PRIVATE_WORD,
            GROUP_WORD,
            additional_private,
            additional_group,
            shared,
        )
    )


if __name__ == "__main__":
    dll_path, source_root, destination_root, exports_path = sys.argv[1:]
    with os.add_dll_directory(str(DLL.parent)):
        library = C.CDLL(dll_path)
        merge = library.tinypy_rime_merge_user_data
        merge.argtypes = [C.c_char_p] * 4
        merge.restype = C.c_bool
        print(
            merge(
                *map(os.fsencode, (BASE, source_root, destination_root, exports_path))
            )
        )
