#!/usr/bin/env python3
"""Assemble the TinyPY config pack for an iOS RIME keyboard (仓输入法 / Hamster).

Inputs:
    --win       TinyPY-Windows-2.1.4.zip -> rime-ice/ (Windows path)
    --rime-ice  checked-out rime-ice tree (Linux/CI path)
    --src       source root containing rime-config/, or rime-config/ itself
Output:
    <out>/TinyPY-iOS-<ver>/            the RIME user directory, ready to deploy
    <out>/TinyPY-iOS-<ver>.zip         same files, no root folder (what 仓 expects on import)

Differences from the Windows layout:
    - weasel.custom.yaml (Windows candidate-window look) is left out
    - the Chinese->English and English->Chinese tables are combined into data/english_gloss.bkt
    - lua/english_hints.lua is the low-memory version from ../lua/
"""
from __future__ import annotations

import argparse
import hashlib
import json
import runpy
import shutil
import subprocess
import zipfile
from pathlib import Path

import build_gloss_buckets

HERE = Path(__file__).resolve().parent
SKIP_ICE = {"README.md", "LICENSE", ".gitignore", "AGENTS.md"}
TEXT_SUFFIXES = {".yaml", ".txt", ".lua", ".json", ".tsv"}
RIME_ICE_COMMIT = "927e1cf1d3eeb9bf4be85e3f684dba4dd485b6f6"
LIBRIME_VERSION = "1.17.0"


def prebuilt_data_version(version: str) -> str:
    return f"tinypy-{version}-rime-ice-{RIME_ICE_COMMIT}-librime-{LIBRIME_VERSION}"


def copy_tree(src: Path, root: Path) -> int:
    git = ["git", "-C", str(src)]
    commit = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    if commit != RIME_ICE_COMMIT:
        raise SystemExit(f"expected rime-ice {RIME_ICE_COMMIT}, got {commit}")
    paths = subprocess.check_output([
        *git, "ls-files", "-z", "--", ":(glob)*.yaml", "custom_phrase.txt",
        "cn_dicts", "en_dicts", "lua", "opencc",
    ]).decode("utf-8").split("\0")
    files = [Path(path) for path in paths if path and Path(path).name != "weasel.custom.yaml"]
    for rel in files:
        dst = root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / rel, dst)
    return len(files)


def copy_zip(src: Path, root: Path) -> int:
    n_ice = 0
    target_root = root.resolve()
    with zipfile.ZipFile(src) as z:
        for info in z.infolist():
            if info.is_dir() or not info.filename.startswith("rime-ice/"):
                continue
            rel = info.filename[len("rime-ice/"):]
            if (not rel or rel in SKIP_ICE or rel.startswith((".github/", "opencc/tinypy_gloss."))
                    or rel == "opencc/tinypy_gloss_seg.txt"
                    or Path(rel).name in {"weasel.custom.yaml", "user_english_gloss.tsv",
                                          "english_gloss.tsv", "en_to_zh_gloss.tsv"}):
                continue
            dst = root / rel
            if target_root not in dst.resolve().parents:
                raise SystemExit(f"unsafe path in zip: {info.filename}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as fsrc, dst.open("wb") as fdst:
                shutil.copyfileobj(fsrc, fdst)
            n_ice += 1
    return n_ice


def main() -> int:
    ap = argparse.ArgumentParser()
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--win", type=Path, help="TinyPY Windows zip containing rime-ice/")
    source.add_argument("--rime-ice", type=Path, help="checked-out rime-ice directory")
    ap.add_argument("--src", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--version", default="2.1.4")
    ap.add_argument("--gloss-max-len", type=int, default=36)
    ap.add_argument("--grammar-model", type=Path, default=None)
    ap.add_argument("--grammar-language", default=None)
    a = ap.parse_args()

    name = f"TinyPY-iOS-{a.version}"
    output = a.out.resolve()
    root = output / name
    if root.resolve().parent != output or root.name != name:
        ap.error("version must form a single directory name within --out")
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)

    n_ice = copy_zip(a.win, root) if a.win else copy_tree(a.rime_ice, root)

    cfg = a.src / "rime-config" if (a.src / "rime-config").is_dir() else a.src
    if not (cfg / "custom" / "default.custom.yaml").is_file():
        raise SystemExit(f"rime-config not found under {a.src}")
    clean_staged_dicts = runpy.run_path(str(cfg / "tools" / "clean_cn_dicts.py"))["clean_staged_dicts"]
    clean_stats = clean_staged_dicts(
        root / "cn_dicts", cfg / "data" / "typo_banlist.txt", cfg / "data" / "typo_corrector.tsv"
    )
    # Load everyday spoken phrase overrides before upstream tables so reweights win.
    everyday = cfg / "data" / "tinypy_everyday.dict.yaml"
    shutil.copyfile(everyday, root / "cn_dicts" / everyday.name)
    dictionary = root / "rime_ice.dict.yaml"
    dict_text = dictionary.read_text(encoding="utf-8")
    import_tables = "import_tables:\n"
    if dict_text.count(import_tables) != 1:
        raise SystemExit("expected one import_tables block in rime_ice.dict.yaml")
    dictionary.write_text(
        dict_text.replace(import_tables, import_tables + "  - cn_dicts/tinypy_everyday\n"),
        encoding="utf-8",
        newline="",
    )
    # 2. shared custom config (no weasel.custom.yaml)
    for f in ("default.custom.yaml", "rime_ice.custom.yaml", "personal_symbols.txt"):
        shutil.copy2(cfg / "custom" / f, root / f)
    grammar_model = None if str(a.grammar_model).lower() == "none" else a.grammar_model
    if grammar_model is not None:
        if not grammar_model.is_file() or grammar_model.stat().st_size == 0:
            raise SystemExit(f"grammar model not found or empty: {grammar_model}")
        if not a.grammar_language:
            raise SystemExit("--grammar-language is required with --grammar-model")
        if grammar_model.suffix != ".gram":
            raise SystemExit(f"grammar model must have .gram suffix: {grammar_model}")
        shutil.copy2(grammar_model, root / f"{a.grammar_language}.gram")
    # 3. Lua: originals, then the low-memory english_hints.lua on top
    (root / "lua").mkdir(exist_ok=True)
    for f in sorted((cfg / "lua").glob("*.lua")):
        shutil.copy2(f, root / "lua" / f.name)
    for f in sorted((HERE.parent / "lua").glob("*.lua")):
        shutil.copy2(f, root / "lua" / f.name)
    # 4. gloss and prediction tables as buckets
    (root / "data").mkdir(exist_ok=True)
    stats = build_gloss_buckets.build(
        cfg / "data" / "english_gloss.tsv",
        root / "data" / "english_gloss.bkt",
        en_to_zh=cfg / "data" / "en_to_zh_gloss.tsv",
    )
    build_prediction_buckets = runpy.run_path(
        str(cfg / "tools" / "build_prediction_buckets.py")
    )["build_all"]
    pred_stats = build_prediction_buckets(
        root / "cn_dicts",
        root / "data" / "first_row.bkt",
        root / "data" / "next_word.bkt",
        grammar_model=grammar_model,
    )

    # 4b. Keep the full Android-selected sense in Lua; Swift shortens only the
    # collapsed candidate strip at display time.
    custom = root / "rime_ice.custom.yaml"
    text = custom.read_text(encoding="utf-8")
    if "    max_len: 36" not in text:
        raise SystemExit("english_hints/max_len: 36 not found in rime_ice.custom.yaml")
    custom.write_text(text.replace("    max_len: 36", f"    max_len: {a.gloss_max_len}"), encoding="utf-8", newline="")
    lines = custom.read_text(encoding="utf-8").splitlines(keepends=True)
    grammar_start = next((i for i, line in enumerate(lines) if line == "  grammar:\n"), None)
    if grammar_start is None:
        raise SystemExit("grammar block not found in rime_ice.custom.yaml")
    grammar_end = grammar_start + 1
    while grammar_end < len(lines) and (lines[grammar_end].startswith("    ") or lines[grammar_end].strip() == ""):
        grammar_end += 1
    if grammar_model is None:
        del lines[grammar_start:grammar_end]
    else:
        language_line = next((i for i in range(grammar_start + 1, grammar_end) if lines[i].startswith("    language:")), None)
        if language_line is None:
            raise SystemExit("grammar language not found in rime_ice.custom.yaml")
        lines[language_line] = f"    language: {a.grammar_language}\n"
    custom.write_text("".join(lines), encoding="utf-8", newline="")
    # The iOS upgrade path uses this marker to clear only the cached schema and dictionary.
    revision = hashlib.sha256(
        custom.read_bytes().replace(b"\r\n", b"\n")
        + b"\0"
        + everyday.read_bytes().replace(b"\r\n", b"\n")
    )
    (root / ".tinypy-data-version").write_text(
        f"{prebuilt_data_version(a.version)}-{revision.hexdigest()[:12]}\n",
        encoding="utf-8",
        newline="",
    )

    # 4c. LF line endings everywhere (the Windows package ships CRLF; Android's copy is LF)
    n_lf = 0
    for p in root.rglob("*"):
        if p.is_file() and p.suffix.lower() in TEXT_SUFFIXES:
            data = p.read_bytes()
            if b"\r\n" in data:
                p.write_bytes(data.replace(b"\r\n", b"\n"))
                n_lf += 1

    # 5. zip without a root folder
    zpath = a.out / f"{name}.zip"
    files = sorted(p for p in root.rglob("*") if p.is_file())
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in files:
            z.write(p, p.relative_to(root).as_posix())
    sha = hashlib.sha256(zpath.read_bytes()).hexdigest()
    (a.out / f"{name}.zip.sha256").write_text(f"{sha}  {zpath.name}\n", encoding="utf-8")

    print(json.dumps({
        "pack": str(zpath), "zip_bytes": zpath.stat().st_size, "sha256": sha,
        "files": len(files), "unpacked_bytes": sum(p.stat().st_size for p in files),
        "rime_ice_files": n_ice, "converted_to_lf": n_lf, "gloss_max_len": a.gloss_max_len, "gloss": stats,
        "predictions": pred_stats,
        "dict_clean": clean_stats,
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
