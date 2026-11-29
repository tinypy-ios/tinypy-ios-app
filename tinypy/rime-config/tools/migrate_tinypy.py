#!/usr/bin/env python3
"""Read-only migration from TinyPY (%APPDATA%\\TinyPY\\deleted.bin and user.bin) to RimeInput.

Never modifies or deletes any source TinyPY file.
Outputs:
  1. deleted_phrases.tsv          (for phrase_blacklist_store.lua)
  2. tinypy_migrated.dict.yaml    (optional RIME personal dict from user.bin, excluding deleted phrases)
"""
from __future__ import annotations

import argparse
import os
import struct
from pathlib import Path

TPU2_MAGIC = 0x32555054  # 'TPU2'
TPD1_MAGIC = 0x31445054  # 'TPD1'
USER_ITEM_SIZE = 56      # uint16 count, uint8 nLetters, uint8 nChars, uint32 segs, char[24], wchar_t[12]
DEL_REC_SIZE = 56        # uint32 magic, uint8 deleted, nLetters, nChars, reserved, char[24], wchar_t[12]


def is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return (0x3400 <= cp <= 0x4DBF) or (0x4E00 <= cp <= 0x9FFF)


def parse_deleted_bin(path: Path) -> set[tuple[str, str]]:
    """Replay append-only TPD1 log and return active (code, word) pairs."""
    active: set[tuple[str, str]] = set()
    if not path.is_file():
        return active
    raw = path.read_bytes()
    for off in range(0, len(raw) - (len(raw) % DEL_REC_SIZE), DEL_REC_SIZE):
        magic, deleted, n_letters, n_chars, _res = struct.unpack_from("<IBBBB", raw, off)
        if magic != TPD1_MAGIC or deleted not in (0, 1):
            continue
        if not (1 <= n_letters <= 24 and 2 <= n_chars <= 12):
            continue
        letters = raw[off + 8 : off + 8 + n_letters].decode("ascii", errors="ignore").lower()
        word = raw[off + 32 : off + 32 + n_chars * 2].decode("utf-16-le", errors="ignore")
        if len(letters) != n_letters or len(word) != n_chars:
            continue
        if not all("a" <= c <= "z" for c in letters):
            continue
        if not all(is_cjk(c) for c in word):
            continue
        pair = (letters, word)
        if deleted == 1:
            active.add(pair)
        else:
            active.discard(pair)
    return active


def split_by_segs(letters: str, segs: int, n_chars: int) -> list[str] | None:
    """Recover space-separated syllables from TinyPY's segs bitmask if exact."""
    starts = [0]
    for i in range(1, len(letters)):
        if (segs >> i) & 1:
            starts.append(i)
    if len(starts) != n_chars:
        return None
    parts: list[str] = []
    for idx, st in enumerate(starts):
        ed = starts[idx + 1] if idx + 1 < len(starts) else len(letters)
        syl = letters[st:ed]
        if not syl:
            return None
        parts.append(syl)
    return parts


def parse_user_bin(path: Path, deleted: set[tuple[str, str]]) -> tuple[list[tuple[str, str, int]], dict[str, int]]:
    """Read TPU2 snapshot; return multi-char full-pinyin phrases with weights."""
    stats = {"total": 0, "multi_char": 0, "exported": 0, "skipped_single": 0, "skipped_deleted": 0, "skipped_ambiguous": 0}
    if not path.is_file():
        return [], stats
    raw = path.read_bytes()
    if len(raw) < 16:
        raise ValueError(f"user.bin too short: {len(raw)}")
    magic, item_size, count, reserved = struct.unpack_from("<4I", raw, 0)
    if magic != TPU2_MAGIC or item_size != USER_ITEM_SIZE or reserved != 0:
        raise ValueError(f"Invalid user.bin header: magic={hex(magic)} item_size={item_size}")
    if len(raw) != 16 + count * USER_ITEM_SIZE:
        raise ValueError(f"Truncated user.bin: expected {16 + count * USER_ITEM_SIZE}, got {len(raw)}")

    stats["total"] = count
    exported: list[tuple[str, str, int]] = []
    for i in range(count):
        off = 16 + i * USER_ITEM_SIZE
        cnt, n_letters, n_chars, segs = struct.unpack_from("<HBBI", raw, off)
        if not (1 <= n_letters <= 24 and 1 <= n_chars <= 12):
            continue
        letters = raw[off + 8 : off + 8 + n_letters].decode("ascii", errors="ignore").lower()
        word = raw[off + 32 : off + 32 + n_chars * 2].decode("utf-16-le", errors="ignore")
        if len(letters) != n_letters or len(word) != n_chars:
            continue
        if not all("a" <= c <= "z" for c in letters) or not all(is_cjk(c) for c in word):
            continue
        if n_chars <= 1:
            stats["skipped_single"] += 1
            continue
        stats["multi_char"] += 1
        if (letters, word) in deleted:
            stats["skipped_deleted"] += 1
            continue
        syls = split_by_segs(letters, segs, n_chars)
        # Skip pure initials / abbreviations (every syllable length 1) or unsegmentable entries
        if not syls or all(len(s) == 1 for s in syls):
            stats["skipped_ambiguous"] += 1
            continue
        # Weight scaled conservatively so migrated personal phrases assist without overriding grammar
        weight = max(1, min(cnt, 500))
        exported.append((word, " ".join(syls), weight))

    exported.sort(key=lambda x: (-x[2], x[0], x[1]))
    stats["exported"] = len(exported)
    return exported, stats


def write_deleted_tsv(deleted: set[tuple[str, str]], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("# RimeInput-DeletedPhrases-v1\n")
        for code, word in sorted(deleted):
            fh.write(f"{code}\t{word}\n")


def write_rime_dict(entries: list[tuple[str, str, int]], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(
            "# Rime dictionary (migrated read-only from TinyPY user.bin)\n"
            "---\n"
            "name: tinypy_migrated\n"
            'version: "1.0"\n'
            "sort: by_weight\n"
            "...\n"
        )
        for word, pinyin, weight in entries:
            fh.write(f"{word}\t{pinyin}\t{weight}\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Migrate TinyPY deleted.bin & user.bin (read-only) to RimeInput.")
    appdata = Path(os.environ.get("APPDATA", "")) / "TinyPY"
    parser.add_argument("--source-dir", type=Path, default=appdata, help="Directory with user.bin and deleted.bin")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "local-migrated",
        help="Output directory for migrated files",
    )
    args = parser.parse_args()

    deleted = parse_deleted_bin(args.source_dir / "deleted.bin")
    entries, stats = parse_user_bin(args.source_dir / "user.bin", deleted)

    del_out = args.output_dir / "deleted_phrases.tsv"
    dict_out = args.output_dir / "tinypy_migrated.dict.yaml"
    write_deleted_tsv(deleted, del_out)
    write_rime_dict(entries, dict_out)

    print(f"Source dir      : {args.source_dir}")
    print(f"Deleted phrases : {len(deleted)} -> {del_out}")
    print(f"User dict stats : {stats} -> {dict_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
