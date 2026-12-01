#!/usr/bin/env python3
"""Compile TinyPY bilingual glossaries into compact TSV + native OpenCC .ocd2 (marisa-trie).

Supported modes:
1. Legacy source (# TinyPY-English-v1, 8 cols) -> # RimeInput-English-v1 (4 cols)
2. Direct RimeInput-English-v1 TSV + optional En->Zh TSV (# TinyPY-EnToZh-v1, 3 cols)
   -> rime-config/opencc/{tinypy_gloss.ocd2, tinypy_gloss.json, tinypy_gloss_seg.txt}
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

RIME_CONFIG = Path(__file__).resolve().parent.parent
DEFAULT_GLOSS_TSV = RIME_CONFIG / "data" / "english_gloss.tsv"
DEFAULT_EN_TO_ZH_TSV = RIME_CONFIG / "data" / "en_to_zh_gloss.tsv"
DEFAULT_OPENCC_DIR = RIME_CONFIG / "opencc"

DEFAULT_SOURCES = [
    Path("tinypy-en.tsv"),
    RIME_CONFIG / "data" / "tinypy-en.tsv",
]


def format_senses(pos1: str, g1: str, pos2: str, g2: str) -> tuple[str, str]:
    with_pos: list[str] = []
    plain: list[str] = []
    for pos, gloss in ((pos1.strip(), g1.strip()), (pos2.strip(), g2.strip())):
        if not gloss:
            continue
        plain.append(gloss)
        with_pos.append(f"{pos} {gloss}" if pos else gloss)
    return " / ".join(with_pos), " / ".join(plain)


def build_index(source: Path, output: Path) -> dict[str, int]:
    rows: list[tuple[str, str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    by_word: dict[str, int] = {}
    skipped = 0

    with source.open("r", encoding="utf-8") as fh:
        header = fh.readline().strip()
        if header != "# TinyPY-English-v1":
            raise ValueError(f"Unexpected header in {source}: {header!r}")
        for line in fh:
            line = line.rstrip("\r\n")
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 5:
                skipped += 1
                continue
            while len(parts) < 8:
                parts.append("")
            word = parts[0].strip()
            reading = " ".join(parts[1].strip().lower().split())
            if not word or not reading:
                skipped += 1
                continue
            key = (word, reading)
            if key in seen:
                skipped += 1
                continue
            with_pos, plain = format_senses(parts[3], parts[4], parts[6], parts[7])
            if not plain:
                skipped += 1
                continue
            seen.add(key)
            by_word[word] = by_word.get(word, 0) + 1
            rows.append((word, reading, with_pos, plain))

    rows.sort(key=lambda r: (r[0], r[1]))
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="\n") as out:
        out.write("# RimeInput-English-v1\n")
        for word, reading, with_pos, plain in rows:
            out.write(f"{word}\t{reading}\t{with_pos}\t{plain}\n")

    polyphones = sum(1 for c in by_word.values() if c > 1)
    return {
        "entries": len(rows),
        "unique_words": len(by_word),
        "polyphone_words": polyphones,
        "skipped": skipped,
    }


def find_opencc_dict(explicit: Path | None = None) -> Path:
    if explicit and explicit.is_file():
        return explicit
    on_path = shutil.which("opencc_dict")
    if on_path:
        return Path(on_path)
    try:
        import opencc  # type: ignore

        base = Path(opencc.__file__).parent / "clib" / "bin"
        for name in ("opencc_dict.exe", "opencc_dict"):
            cand = base / name
            if cand.is_file():
                return cand
    except ImportError:
        pass
    raise FileNotFoundError("Could not locate opencc_dict executable (pass --opencc-dict or install opencc wheel).")


def build_opencc_ocd2(
    zh_en_tsv: Path,
    opencc_dir: Path,
    en_zh_tsv: Path | None = None,
    opencc_dict_bin: Path | None = None,
) -> dict[str, int]:
    """Compile Zh->En TSV + optional En->Zh TSV into unified OpenCC marisa-trie (.ocd2)."""
    compiler = find_opencc_dict(opencc_dict_bin)
    kv: dict[str, str] = {}
    zh_count = 0
    en_count = 0

    with zh_en_tsv.open("r", encoding="utf-8") as fh:
        header = fh.readline().strip()
        if not header.startswith("# RimeInput-English-v1"):
            raise ValueError(f"Unexpected header in {zh_en_tsv}: {header!r}")
        for raw in fh:
            raw = raw.rstrip("\r\n")
            if not raw or raw.startswith("#"):
                continue
            p = raw.split("\t")
            if len(p) < 4:
                continue
            w, r, wp, pl = p[0].strip(), p[1].strip(), p[2].strip(), p[3].strip()
            val = wp or pl
            if not w or not r or not val:
                continue
            key = f"{w}|{r.replace(' ', '_')}"
            kv[key] = val.replace(" ", "\x1f")
            zh_count += 1

    if en_zh_tsv and en_zh_tsv.is_file():
        with en_zh_tsv.open("r", encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.rstrip("\r\n")
                if not raw or raw.startswith("#"):
                    continue
                p = raw.split("\t")
                if len(p) < 2:
                    continue
                w = p[0].strip()
                val = p[1].strip()
                if not w or not val:
                    continue
                key = f"en|{w}"
                if key not in kv:
                    kv[key] = val.replace(" ", "\x1f")
                    en_count += 1

    opencc_dir.mkdir(parents=True, exist_ok=True)
    ocd2_path = opencc_dir / "tinypy_gloss.ocd2"
    seg_path = opencc_dir / "tinypy_gloss_seg.txt"
    json_path = opencc_dir / "tinypy_gloss.json"

    with tempfile.TemporaryDirectory() as td:
        txt_path = Path(td) / "tinypy_gloss.txt"
        with txt_path.open("w", encoding="utf-8", newline="\n") as out:
            for k in sorted(kv.keys()):
                out.write(f"{k}\t{kv[k]}\n")
        subprocess.run(
            [str(compiler), "-i", str(txt_path), "-o", str(ocd2_path), "-f", "text", "-t", "ocd2"],
            check=True,
            capture_output=True,
            text=True,
        )

    # Minimal 1-line segmentation file so OpenCC only loads tinypy_gloss.ocd2 ONCE in conversion_chain!
    seg_path.write_text("\x01\t\x01\n", encoding="utf-8", newline="\n")
    json_path.write_text(
        json.dumps(
            {
                "name": "TinyPY Bilingual Gloss",
                "segmentation": {"type": "mmseg", "dict": {"type": "text", "file": "tinypy_gloss_seg.txt"}},
                "conversion_chain": [{"dict": {"type": "ocd2", "file": "tinypy_gloss.ocd2"}}],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )

    return {
        "zh_entries": zh_count,
        "en_entries": en_count,
        "total_keys": len(kv),
        "ocd2_bytes": ocd2_path.stat().st_size,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Build TinyPY English/Bilingual TSV and OpenCC .ocd2 index.")
    parser.add_argument("--source", type=Path, default=None, help="Legacy tinypy-en.tsv path")
    parser.add_argument("--output", type=Path, default=DEFAULT_GLOSS_TSV, help="Output Zh->En TSV path")
    parser.add_argument("--en-to-zh", type=Path, default=DEFAULT_EN_TO_ZH_TSV, help="Optional En->Zh TSV path")
    parser.add_argument("--opencc-dir", type=Path, default=DEFAULT_OPENCC_DIR, help="Output OpenCC directory")
    parser.add_argument("--opencc-dict", type=Path, default=None, help="Explicit path to opencc_dict binary")
    parser.add_argument("--compile-ocd2", action="store_true", help="Compile OpenCC .ocd2 from TSVs")
    args = parser.parse_args()

    if args.source is not None:
        stats = build_index(args.source, args.output)
        print(f"Source : {args.source}")
        print(f"Output : {args.output} ({args.output.stat().st_size:,} bytes)")
        print(f"Stats  : {stats}")
    elif not args.compile_ocd2:
        source = None
        for candidate in DEFAULT_SOURCES:
            if candidate.is_file():
                source = candidate
                break
        if source is None:
            raise FileNotFoundError("Could not locate tinypy-en.tsv (or pass --compile-ocd2)")
        stats = build_index(source, args.output)
        print(f"Source : {source}")
        print(f"Output : {args.output} ({args.output.stat().st_size:,} bytes)")
        print(f"Stats  : {stats}")

    if args.compile_ocd2:
        oc_stats = build_opencc_ocd2(args.output, args.opencc_dir, args.en_to_zh, args.opencc_dict)
        print(f"OpenCC : {args.opencc_dir} -> {oc_stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
