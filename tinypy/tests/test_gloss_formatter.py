#!/usr/bin/env python3
"""Compare iOS's formatted glosses with Android's mobile formatter."""
from __future__ import annotations

import json
import locale
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from lupa import lua54

# Lua's %s and %a follow the C library locale. Python switches LC_CTYPE to the
# user's locale at start-up; on macOS a UTF-8 locale makes isspace() true for
# bytes 0x85 and 0xA0, which occur inside Chinese characters (包 = E5 8C 85), so
# gsub("%s+", " ") would cut them (ci 46818326391). The keyboard process never
# calls setlocale and iOS gives it no LANG, so librime-lua runs in the "C"
# locale; test the Lua the same way.
locale.setlocale(locale.LC_CTYPE, "C")


ASCII_SPACE = re.compile(r"[ \t\r\n\f\v]+")
POS = re.compile(r"\b(n|v|vt|vi|adj|adv|prep|conj|pron|num|art|int|aux|abbr|phr|idiom|part|cl|det)\.")
ROOT = Path(__file__).resolve().parents[2]


def swift_tool() -> str | None:
    if sys.platform == "darwin":
        xcrun = shutil.which("xcrun")
        if xcrun:
            result = subprocess.run(
                [xcrun, "--find", "swift"], capture_output=True, text=True, check=False
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
    return shutil.which("swift")


def android_shell(raw: str) -> str:
    # compactMobileGloss in apply-tinypy-android.py; Kotlin's \s does not match U+00A0.
    raw = raw.strip()
    has_cjk = any("\u4e00" <= char <= "\u9fff" for char in raw)
    if has_cjk and "(" in raw and " / " not in raw and not POS.search(raw):
        return raw
    parts = [
        ASCII_SPACE.sub(" ", re.sub(r"[ \t\r\n\f\v]*\([^)]*\)", "", part)).strip()
        for part in raw.split(" / ")
    ]
    parts = [part for part in parts if part and not re.fullmatch(r"[a-z]+\.", part)]
    if not parts:
        return raw
    if len(parts) >= 2:
        dual = f"{parts[0]} / {parts[1]}"
        if len(dual.encode("utf-16-le")) // 2 <= (9 if has_cjk else 14):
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
    formatter = module._compact_gloss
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
                ours = android_shell(formatter(raw, 36, False))
                android = android_shell(android_lua._compact_gloss(raw, 36))
                formatted += 1
                if ours != android:
                    differences += 1
                    if differences <= 5:
                        print("MISMATCH", word, reading, show_pos, repr(ours), repr(android))
                if word in {"平菇", "枰", "司马辽太郎", "哈季奇"} and show_pos:
                    named[word] = (ours, android)

    expected = {
        "平菇": "n. oyster mushroom",
        "枰": "n. chessboard",
        "司马辽太郎": "n. Shiba Ryotaro",
        "哈季奇": "n. Goran Hadžić",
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


def test_chinese_gloss_cap():
    _, module = load_module(ROOT / "tinypy/lua/english_hints.lua", False)
    table = ROOT / "tinypy/rime-config/data/en_to_zh_gloss.tsv"
    for row in table.read_text(encoding="utf-8").splitlines()[1:]:
        word, with_pos, plain = row.split("\t")
        for gloss in (with_pos, plain):
            actual = module._compact_gloss(gloss, 36, True)
            assert len(actual) <= 18 and "\ufffd" not in actual, (word, actual)
    assert module._compact_gloss("学" * 16 + "，术" * 8, 36, True) == "学" * 16 + "…"


def test_swift_collapsed_formatter(tmp_path):
    swift = swift_tool()
    if not swift:
        pytest.skip("Swift interpreter unavailable")
    source = (ROOT / "uipanel/Candidate.swift").read_text(encoding="utf-8")
    prefix = "private let candidatePartOfSpeechPattern"
    formatter = prefix + source.split(prefix, 1)[1].split("struct CandidateAction", 1)[0]
    script = tmp_path / "Formatter.swift"
    cases = [
        "int. 你好", "你好", "奢侈(chǐ)品", "代金券(quàn)", "n. 嗨 / 喂",
        "n. 你好 / 再见", "adj. good / v. like", "a (detail) / b", "n.", "",
    ]
    script.write_text(
        "import Foundation\n" + formatter
        + "let inputs = " + json.dumps(cases, ensure_ascii=False) + "\n"
        + "for input in inputs { print(compactMobileGloss(input)) }\n",
        encoding="utf-8",
    )
    result = subprocess.run([swift, str(script)], capture_output=True, encoding="utf-8", check=True)
    assert result.stdout.splitlines() == [android_shell(raw) for raw in cases]


if __name__ == "__main__":
    sys.exit(main())
