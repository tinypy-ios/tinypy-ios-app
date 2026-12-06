#!/usr/bin/env python3
"""Check the main-app runtime override format consumed by english_hints.lua."""
from __future__ import annotations

import sys
from pathlib import Path

from lupa import lua54


def main() -> int:
    lua_file = Path(__file__).parents[1] / "lua" / "english_hints.lua"
    root = Path(__file__).parent / "_english_override"
    root.mkdir(exist_ok=True)
    try:
        (root / "english_hints_override.txt").write_text(
            "hints=0\npos=1\n", encoding="utf-8"
        )
        runtime = lua54.LuaRuntime(unpack_returned_tuples=True)
        runtime.globals().rime_api = runtime.table_from(
            {"get_user_data_dir": lambda: str(root)}
        )
        module = runtime.execute(lua_file.read_text(encoding="utf-8"))
        hints, pos = module._read_runtime_override()
        assert hints is False and pos is True, (hints, pos)
        (root / "english_hints_override.txt").write_text(
            "hints=1\npos=0\n", encoding="utf-8"
        )
        hints, pos = module._read_runtime_override()
        assert hints is True and pos is False, (hints, pos)
        (root / "deleted_phrases.tsv").write_text(
            "# RimeInput-DeletedPhrases-v1\npingguo\tapple\nnihao\thello\n",
            encoding="utf-8",
        )
        (root / "deleted_phrases.restore.claimed").write_text(
            "# RimeInput-RestoreRequests-v1\npingguo\tapple\n", encoding="utf-8"
        )
        (root / "deleted_phrases.restore").write_text(
            "# RimeInput-RestoreRequests-v1\nnihao\thello\n", encoding="utf-8"
        )
        lua_path = str(Path(__file__).parents[1] / "rime-config" / "lua").replace("\\", "/")
        runtime.execute("package.path = " + repr(lua_path + "/?.lua"))
        module._apply_restore_requests()
        actual = (root / "deleted_phrases.tsv").read_text(encoding="utf-8")
        assert "pingguo\t" not in actual and "nihao\t" in actual, repr(actual)
        assert not (root / "deleted_phrases.restore.claimed").exists()
        assert (root / "deleted_phrases.restore").exists()
        module._apply_restore_requests()
        actual = (root / "deleted_phrases.tsv").read_text(encoding="utf-8")
        assert "nihao\t" not in actual
        assert not (root / "deleted_phrases.restore").exists()
        print("runtime override passed")
        return 0
    finally:
        for path in root.glob("*"):
            path.unlink()
        root.rmdir()


if __name__ == "__main__":
    sys.exit(main())
