#!/usr/bin/env python3
"""Compare iOS's formatted glosses with Android's mobile formatter."""
from __future__ import annotations

import re
import sys
from pathlib import Path

from lupa import lua54


ASCII_SPACE = re.compile(r"[ \t\r\n\f\v]+")


def android_shell(raw: str) -> str:
    # compactMobileGloss in apply-tinypy-android.py; Kotlin's \s does not match U+00A0.
    raw = raw.strip()
    if not raw:
        return ""
    parts = [
        ASCII_SPACE.sub(" ", re.sub(r"[ \t\r\n\f\v]*\([^)]*\)", "", part)).strip()
        for part in raw.split(" / ")
    ]
    parts = [part for part in parts if part and not re.fullmatch(r"[a-z]+\.", part)]
    if not parts:
        return raw
    if len(parts) >= 2:
        dual = f"{parts[0]} / {parts[1]}"
        if len(dual) <= 14:
            return dual
    return parts[0]


def load_module(path: Path, expose_formatter: bool):
    source = path.read_text(encoding="utf-8")
    if expose_formatter:
        source = source.replace("return M", "M._compact_gloss = compact_gloss\nreturn M")
    runtime = lua54.LuaRuntime(unpack_returned_tuples=True)
    return runtime, runtime.execute(source)


def main() -> int:
    lua_file, tsv = (Path(value) for value in sys.argv[1:3])
    _, module = load_module(lua_file, False)
    original_path = lua_file.parents[1] / "rime-config" / "lua" / "english_hints.lua"
    _, android_lua = load_module(original_path, True)
    formatter = module._format_gloss
    rows = 0
    formatted = 0
    differences = 0
    named: dict[str, tuple[str, str]] = {}
    with tsv.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\r\n")
            if not line or line.startswith("#"):
                continue
            fields = line.split("\t")
            if len(fields) != 4:
                continue
            word, reading, with_pos, plain = fields
            if not word or not reading or not (with_pos or plain):
                continue
            rows += 1
            for show_pos, raw in ((True, with_pos), (False, plain)):
                if not raw:
                    continue
                ours = formatter(raw, 36)
                android = android_shell(android_lua._compact_gloss(raw, 36))
                formatted += 1
                if ours != android:
                    differences += 1
                    if differences <= 5:
                        print("MISMATCH", word, reading, show_pos, repr(ours), repr(android))
                if word in {"平菇", "枰", "司马辽太郎", "哈季奇"} and show_pos:
                    named[word] = (ours, android)

    expected = {
        "平菇": "oyster mushroom",
        "枰": "chess-like game",
        "司马辽太郎": "SHIBA Ryotarō, Japanese author of…",
        "哈季奇": "Goran Hadžić, Croatian Serb…",
    }
    for word, value in expected.items():
        actual = named.get(word)
        if not actual or actual[0] != value or actual[1] != value:
            raise AssertionError(f"{word}: {actual!r}")
    for word, (ours, android) in named.items():
        if ours != android or "�" in ours:
            raise AssertionError(f"invalid or non-parity gloss for {word}: {ours!r} / {android!r}")

    print(f"rows={rows} formatted_strings={formatted} differences={differences}")
    for word in ("平菇", "枰", "司马辽太郎", "哈季奇"):
        ours, android = named[word]
        print(
            f"{word.encode('unicode_escape').decode()}"
            f" ours={ours.encode('unicode_escape').decode()}"
            f" android={android.encode('unicode_escape').decode()}"
        )
    return 1 if differences else 0


if __name__ == "__main__":
    sys.exit(main())
