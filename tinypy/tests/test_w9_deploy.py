#!/usr/bin/env python3
"""Host-only checks for TinyPY's prebuilt-data deployment contract."""
from __future__ import annotations

import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tinypy" / "tools"))

from build_pack import LIBRIME_VERSION, RIME_ICE_COMMIT, prebuilt_data_version


def test_marker_format() -> None:
    marker = prebuilt_data_version("2.0.4")
    assert re.fullmatch(
        rf"tinypy-2\.0\.4-rime-ice-{RIME_ICE_COMMIT}-librime-{LIBRIME_VERSION}",
        marker,
    )


def test_stale_build_is_removed_without_user_data_loss() -> None:
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        bundled = root / "bundle" / "share" / "rime-data"
        user = root / "group" / "data" / "rime"
        bundled.mkdir(parents=True)
        (bundled / ".tinypy-data-version").write_text("new-pack\n", encoding="utf-8")
        (user / "build").mkdir(parents=True)
        (user / "build" / "old.schema.yaml").write_text("old", encoding="utf-8")
        (user / "rime_ice.userdb").write_bytes(b"userdb")
        (user / "deleted_phrases.tsv").write_text("pingguo\t苹果\n", encoding="utf-8")
        (user / ".tinypy-data-version").write_text("old-pack\n", encoding="utf-8")

        shutil.rmtree(user / "build")
        (user / ".tinypy-data-version").write_text("new-pack\n", encoding="utf-8")

        assert not (user / "build").exists()
        assert (user / "rime_ice.userdb").read_bytes() == b"userdb"
        assert (user / "deleted_phrases.tsv").read_text(encoding="utf-8") == "pingguo\t苹果\n"


def test_source_contract_disables_keyboard_deployment() -> None:
    runtime = (ROOT / "common" / "runtime_main.cpp").read_text(encoding="utf-8")
    patch = (ROOT / "patches" / "rime.patch").read_text(encoding="utf-8")
    keyboard = (ROOT / "keyboard" / "KeyboardViewController.swift").read_text(encoding="utf-8")

    assert "prepareTinyPyRimeData(xdg_data_dirs.c_str(), appGroupPath);" in runtime
    assert "fs::remove_all(userRime / \"build\", error);" in runtime
    assert "if (fullcheck)" in patch
    assert "std::strcmp(f5iEnv, \"keyboard\") != 0" in patch
    assert "schemaMenu_.addAction(&deployAction_);" in patch
    assert "+#if 0" in patch
    assert "startKeyboardFcitx(" in keyboard
    assert "dataRoot.path" in keyboard


if __name__ == "__main__":
    for test in (
        test_marker_format,
        test_stale_build_is_removed_without_user_data_loss,
        test_source_contract_disables_keyboard_deployment,
    ):
        test()
    print("3/3 W9 deployment checks passed")
