#!/usr/bin/env python3
"""Compile audited TinyPY English glossary TSV into a compact cross-platform RIME Lua TSV.

Input format (# TinyPY-English-v1, 8 tab-separated columns):
  0: word (Chinese)
  1: reading (space-separated lowercase pinyin, e.g. 'ni hao')
  2: key1
  3: pos1 (e.g. 'n.', 'v.', 'adj.', or empty)
  4: gloss1
  5: key2
  6: pos2
  7: gloss2

Output format (# RimeInput-English-v1, 4 tab-separated columns):
  0: word
  1: reading
  2: formatted_with_pos (e.g. 'v. spend / n. flower')
  3: formatted_plain    (e.g. 'spend / flower')
"""
from __future__ import annotations

import argparse
from pathlib import Path


DEFAULT_SOURCES = [
    Path("tinypy-en.tsv"),
    Path(__file__).resolve().parent.parent / "data" / "tinypy-en.tsv",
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Build compact English glossary TSV for RIME Lua.")
    parser.add_argument("--source", type=Path, default=None, help="Path to tinypy-en.tsv")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "data" / "english_gloss.tsv",
        help="Output TSV path",
    )
    args = parser.parse_args()

    source = args.source
    if source is None:
        for candidate in DEFAULT_SOURCES:
            if candidate.is_file():
                source = candidate
                break
    if source is None or not source.is_file():
        raise FileNotFoundError("Could not locate tinypy-en.tsv")

    stats = build_index(source, args.output)
    print(f"Source : {source}")
    print(f"Output : {args.output} ({args.output.stat().st_size:,} bytes)")
    print(f"Stats  : {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
