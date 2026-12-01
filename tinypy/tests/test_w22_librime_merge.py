"""Windows proof that librime levers merge two learned-word stores."""
from __future__ import annotations

import ctypes as C
import os
import shutil
from pathlib import Path

import pytest


DLL = Path(os.environ.get("TINYPY_LIBRIME_DLL", "__missing_librime.dll"))
BASE = Path(os.environ.get("TINYPY_RIME_USER_DIR", "__missing_rime_user"))


class Traits(C.Structure):
    _fields_ = [
        ("data_size", C.c_int),
        ("shared_data_dir", C.c_char_p),
        ("user_data_dir", C.c_char_p),
        ("distribution_name", C.c_char_p),
        ("distribution_code_name", C.c_char_p),
        ("distribution_version", C.c_char_p),
        ("app_name", C.c_char_p),
        ("modules", C.POINTER(C.c_char_p)),
        ("min_log_level", C.c_int),
        ("log_dir", C.c_char_p),
        ("prebuilt_data_dir", C.c_char_p),
        ("staging_dir", C.c_char_p),
    ]


class Module(C.Structure):
    pass


GetApi = C.CFUNCTYPE(C.c_void_p)
Module._fields_ = [
    ("data_size", C.c_int),
    ("module_name", C.c_char_p),
    ("initialize", C.c_void_p),
    ("finalize", C.c_void_p),
    ("get_api", GetApi),
]


ExportImport = C.CFUNCTYPE(C.c_int, C.c_char_p, C.c_char_p)


class Levers(C.Structure):
    _fields_ = [("data_size", C.c_int)] + [
        (f"reserved_{index}", C.c_void_p) for index in range(24)
    ] + [
        ("user_dict_iterator_init", C.c_void_p),
        ("user_dict_iterator_destroy", C.c_void_p),
        ("next_user_dict", C.c_void_p),
        ("backup_user_dict", C.c_void_p),
        ("restore_user_dict", C.c_void_p),
        ("export_user_dict", ExportImport),
        ("import_user_dict", ExportImport),
    ]


def _init_size(value: C.Structure) -> None:
    value.data_size = C.sizeof(value) - C.sizeof(C.c_int)


def _session(user_dir: Path):
    dll_dir = DLL.parent
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(str(dll_dir))
    rime = C.CDLL(str(DLL))
    traits = Traits()
    _init_size(traits)
    traits.shared_data_dir = str(BASE).encode()
    traits.user_data_dir = str(user_dir).encode()
    traits.distribution_name = b"TinyPY W22 proof"
    traits.distribution_code_name = b"tinypy-w22-proof"
    traits.distribution_version = b"2.0.4"
    traits.app_name = b"rime.tinypy-w22-proof"
    traits.min_log_level = 3
    traits.log_dir = str(user_dir.parent / "logs").encode()
    rime.RimeSetup(C.byref(traits))
    rime.RimeInitialize(C.byref(traits))
    rime.RimeFindModule.restype = C.POINTER(Module)
    module = rime.RimeFindModule(b"levers")
    assert module and module.contents.module_name == b"levers"
    api = C.cast(module.contents.get_api(), C.POINTER(Levers)).contents
    return rime, api


def _import_seed(user_dir: Path, seed: str, root: Path) -> None:
    rime, api = _session(user_dir)
    try:
        seed_path = root / f"{user_dir.name}-seed.txt"
        seed_path.write_text(seed, encoding="utf-8")
        assert api.import_user_dict(b"rime_ice", str(seed_path).encode()) >= 0
    finally:
        rime.RimeFinalize()


def _export(user_dir: Path, output: Path) -> str:
    rime, api = _session(user_dir)
    try:
        assert api.export_user_dict(b"rime_ice", str(output).encode()) >= 0
    finally:
        rime.RimeFinalize()
    return output.read_text(encoding="utf-8")


@pytest.mark.skipif(
    not DLL.is_file() or not BASE.is_dir(),
    reason="set TINYPY_LIBRIME_DLL and TINYPY_RIME_USER_DIR for the Windows proof",
)
def test_librime_levers_merge_keeps_words_from_both_stores(tmp_path: Path) -> None:
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    shutil.copytree(BASE, source)
    shutil.copytree(BASE, destination)
    _import_seed(source, "苹果\tpingguo\t10\n", tmp_path)
    _import_seed(destination, "香蕉\txiangjiao\t10\n", tmp_path)

    source_export = tmp_path / "source-export.txt"
    destination_export = tmp_path / "destination-export.txt"
    _export(source, source_export)
    rime, api = _session(destination)
    try:
        assert api.import_user_dict(b"rime_ice", str(source_export).encode()) >= 0
    finally:
        rime.RimeFinalize()

    merged = _export(destination, destination_export)
    assert "pingguo" in merged
    assert "xiangjiao" in merged
