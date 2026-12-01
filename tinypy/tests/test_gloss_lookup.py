#!/usr/bin/env python3
"""Check every bilingual entry against its TSV and measure the Lua bucket reader."""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import pytest
from lupa import lua54

TINYPY = Path(__file__).resolve().parents[1]
DATA = TINYPY / "rime-config" / "data"
LUA = TINYPY / "lua" / "english_hints.lua"
sys.path.insert(0, str(TINYPY / "tools"))

from build_gloss_buckets import build


def load_module(lua_file: Path):
    runtime = lua54.LuaRuntime(unpack_returned_tuples=True)
    return runtime, runtime.execute(lua_file.read_text(encoding="utf-8"))


def heap_bytes(runtime) -> int:
    runtime.execute("collectgarbage('collect'); collectgarbage('collect')")
    return round(runtime.eval("collectgarbage('count')") * 1024)


def rows(path: Path, english: bool):
    with path.open(encoding="utf-8") as source:
        for line in source:
            line = line.rstrip("\r\n")
            if line and not line.startswith("#"):
                *key, with_pos, plain = line.split("\t")
                assert len(key) == (1 if english else 2)
                yield "\t".join(key), with_pos, plain


def compare(module, zh_table: Path, en_table: Path):
    for english, table, count in ((False, zh_table, 115350), (True, en_table, 34514)):
        lookup = module._lookup_en if english else module._gloss_for
        mismatches = []
        total = 0
        for key, with_pos, plain in rows(table, english):
            actual = lookup(key, True), lookup(key, False)
            expected = (with_pos or plain or None, plain or None)
            if actual != expected:
                mismatches.append((key, actual, expected))
            total += 1
        print(f"{table.name}: rows={total}, lookups={total * 2}, differences={len(mismatches)}")
        assert total == count and not mismatches, mismatches[:5]
    assert module._lookup_en("HELLO", True) == "int. 你好"
    assert module._lookup_en("unknown-w29-word", True) is None
    assert module._gloss_for("不存在的词\tbu cun zai de ci", True) is None


def open_bucket(lua_file: Path, bucket: Path):
    runtime, module = load_module(lua_file)
    env = runtime.table_from({"bucket_path": str(bucket)})
    idle = heap_bytes(runtime)
    assert module._ensure_loaded(env) and module._cache.bucketed
    print(f"{bucket.name}: file_bytes={bucket.stat().st_size}, lua_index_delta={heap_bytes(runtime) - idle}")
    return runtime, module, env, idle


def benchmark(lua_file: Path, bucket: Path, zh_table: Path, en_table: Path | None):
    runtime, module, env, idle = open_bucket(lua_file, bucket)
    inputs = [(False, zh_table)] + ([(True, en_table)] if en_table else [])
    for english, table in inputs:
        module.fini(env)
        assert module._ensure_loaded(env)
        entries = list(rows(table, english))
        sample = [entries[index * len(entries) // 1000][0] for index in range(1000)]
        lookup = module._lookup_en if english else module._gloss_for
        start = time.perf_counter()
        for key in sample:
            lookup(key, True)
        elapsed = (time.perf_counter() - start) * 1000
        print(f"{table.name}: 1000 uncached Lua lookups={elapsed:.3f} ms; held_bytes={heap_bytes(runtime) - idle}")
    module.fini(env)
    print(f"{bucket.name}: released_lua_delta={heap_bytes(runtime) - idle}")


@pytest.fixture(scope="module")
def bucket(tmp_path_factory):
    path = tmp_path_factory.mktemp("gloss") / "english_gloss.bkt"
    build(DATA / "english_gloss.tsv", path, en_to_zh=DATA / "en_to_zh_gloss.tsv")
    return path


def test_bilingual_gloss_lookup(bucket):
    _, module, env, _ = open_bucket(LUA, bucket)
    compare(module, DATA / "english_gloss.tsv", DATA / "en_to_zh_gloss.tsv")
    module.fini(env)


def test_legacy_tsv_fallback(tmp_path):
    runtime, module = load_module(LUA)
    tsv = tmp_path / "legacy.tsv"
    env = runtime.table_from({"data_path": str(tsv)})
    assert not module._ensure_loaded(env)
    tsv.write_text("# RimeInput-English-v1\n苹果\tping guo\tn. apple\tapple\n", encoding="utf-8")
    assert module._ensure_loaded(env) and not module._cache.bucketed
    assert module._gloss_for("苹果\tping guo", True) == "n. apple"
    assert module._gloss_for("苹果\tping guo", False) == "apple"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bucket", type=Path)
    parser.add_argument("--baseline", nargs=3, type=Path, metavar=("LUA", "BUCKET", "TSV"))
    args = parser.parse_args()
    zh_table = DATA / "english_gloss.tsv"
    en_table = DATA / "en_to_zh_gloss.tsv"
    _, module, env, _ = open_bucket(LUA, args.bucket)
    compare(module, zh_table, en_table)
    module.fini(env)
    if args.baseline:
        benchmark(*args.baseline, None)
    benchmark(LUA, args.bucket, zh_table, en_table)


if __name__ == "__main__":
    main()
