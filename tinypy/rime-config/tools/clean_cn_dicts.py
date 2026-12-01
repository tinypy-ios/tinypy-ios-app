#!/usr/bin/env python3
"""Build-time Chinese dictionary purifier for TinyPY.
Filters dual-model-audited typo/noise words out of STAGED cn_dicts/*.dict.yaml
and appends curated mispronunciation redirects to STAGED cn_dicts/others.dict.yaml.
Never modifies upstream/rime-ice/ in place.
"""
from __future__ import annotations

import argparse
from pathlib import Path

TARGET_DICTS = ("base.dict.yaml", "ext.dict.yaml", "tencent.dict.yaml")


def load_banlist(path: Path) -> set[str]:
    banned: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        word = line.split("\t")[0].strip()
        if word:
            banned.add(word)
    return banned


def load_corrector_redirects(path: Path) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 2:
            wrong_py = parts[0].strip()
            word = parts[1].strip()
            if wrong_py and word:
                pairs.append((word, wrong_py))
    return pairs


def clean_staged_dicts(dicts_dir: Path, banlist_path: Path, corrector_path: Path | None = None) -> dict[str, int]:
    banned = load_banlist(banlist_path)
    stats: dict[str, int] = {"banned_loaded": len(banned), "removed_total": 0, "redirects_added": 0}

    for fname in TARGET_DICTS:
        fpath = dicts_dir / fname
        if not fpath.is_file():
            continue
        lines = fpath.read_text(encoding="utf-8").splitlines(keepends=True)
        out: list[str] = []
        in_body = False
        removed = 0
        for line in lines:
            stripped = line.rstrip("\r\n")
            if not in_body:
                out.append(line)
                if stripped == "...":
                    in_body = True
                continue
            if not stripped or stripped.startswith("#"):
                out.append(line)
                continue
            word = stripped.split("\t", 1)[0].strip()
            if word in banned:
                removed += 1
                continue
            out.append(line)
        if removed > 0:
            fpath.write_text("".join(out), encoding="utf-8")
        stats[f"removed_{fname}"] = removed
        stats["removed_total"] += removed

    if corrector_path and corrector_path.is_file():
        others_path = dicts_dir / "others.dict.yaml"
        if others_path.is_file():
            redirects = load_corrector_redirects(corrector_path)
            existing_text = others_path.read_text(encoding="utf-8")
            existing_pairs = set()
            for raw in existing_text.splitlines():
                p = raw.split("\t")
                if len(p) >= 2:
                    existing_pairs.add((p[0].strip(), p[1].strip()))
            to_add = [f"{w}\t{py}\n" for w, py in redirects if (w, py) not in existing_pairs]
            if to_add:
                sep = "" if existing_text.endswith("\n") else "\n"
                others_path.write_text(
                    existing_text + sep + "\n# TinyPY mispronunciation redirects\n" + "".join(to_add),
                    encoding="utf-8",
                )
                stats["redirects_added"] = len(to_add)

    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Purify staged RIME cn_dicts using TinyPY typo banlist.")
    parser.add_argument("--dicts-dir", type=Path, required=True, help="Staged cn_dicts directory")
    parser.add_argument("--banlist", type=Path, required=True, help="Path to typo_banlist.txt")
    parser.add_argument("--corrector", type=Path, default=None, help="Optional typo_corrector.tsv for others.dict.yaml")
    args = parser.parse_args()

    stats = clean_staged_dicts(args.dicts_dir, args.banlist, args.corrector)
    print(f"Cleaned {args.dicts_dir}: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
