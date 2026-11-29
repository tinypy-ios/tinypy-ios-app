#!/usr/bin/env python3
"""Compare the low-memory english_hints.lua against the original on every row.

Runs both Lua modules in a real Lua 5.4 runtime (lupa), asks each for the gloss of
all keys in english_gloss.tsv in both modes (with and without part of speech), and
reports the Lua heap each one holds after loading.

usage: test_gloss_lookup.py <original english_hints.lua> <new english_hints.lua>
                            <english_gloss.tsv> <english_gloss.bkt>
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from lupa import lua54


def load_module(lua_file: Path):
    rt = lua54.LuaRuntime(unpack_returned_tuples=True)
    mod = rt.execute(lua_file.read_text(encoding="utf-8"))
    return rt, mod


def heap_kb(rt) -> float:
    rt.execute("collectgarbage('collect'); collectgarbage('collect')")
    return float(rt.eval("collectgarbage('count')"))


def main() -> int:
    orig_lua, new_lua, tsv, bkt = (Path(a) for a in sys.argv[1:5])

    keys: list[bytes] = []
    with tsv.open("rb") as fh:
        fh.readline()
        for raw in fh:
            p = raw.rstrip(b"\r\n").split(b"\t")
            if len(p) == 4 and p[0] and p[1] and not raw.startswith(b"#"):
                keys.append(p[0] + b"\t" + p[1])
    misses = [b"\xe4\xb8\x8d\xe5\xad\x98\xe5\x9c\xa8\xe7\x9a\x84\xe8\xaf\x8d\tbu cun zai de ci", b"zzz\tzzz", b"\tx", b"x\t"]

    # --- original: whole table in memory
    rt_o, mod_o = load_module(orig_lua)
    base_o = heap_kb(rt_o)
    env_o = rt_o.table_from({"data_path": str(tsv)})
    assert mod_o._ensure_loaded(env_o), "original failed to load TSV"
    heap_o = heap_kb(rt_o) - base_o
    get_o = rt_o.eval("function(c, k, pos) return pos and c.with_pos[k] or c.plain[k] end")
    cache_o = mod_o._cache

    # --- new: bucketed file
    rt_n, mod_n = load_module(new_lua)
    base_n = heap_kb(rt_n)
    env_n = rt_n.table_from({"bucket_path": str(bkt)})
    assert mod_n._ensure_loaded(env_n), "new module failed to open bucket file"
    assert mod_n._cache.bucketed, "new module did not enter bucketed mode"
    heap_n_idle = heap_kb(rt_n) - base_n
    get_n = mod_n._gloss_for

    def as_bytes(v):
        if v is None or v is False:
            return None
        return v.encode("utf-8") if isinstance(v, str) else bytes(v)

    bad = 0
    checked = 0
    t0 = time.perf_counter()
    for k in keys + misses:
        ks = k.decode("utf-8")
        for pos in (True, False):
            a = as_bytes(get_o(cache_o, ks, pos))
            b = as_bytes(get_n(ks, pos))
            checked += 1
            if a != b:
                bad += 1
                if bad <= 5:
                    print("MISMATCH", ks.replace("\t", " | "), pos, a, b)
    elapsed = time.perf_counter() - t0
    heap_n_after = heap_kb(rt_n) - base_n

    # lookup speed of the new module alone, cold cache per key
    t1 = time.perf_counter()
    for k in keys[:20000]:
        get_n(k.decode("utf-8"), True)
    per_lookup_us = (time.perf_counter() - t1) / 20000 * 1e6

    # fallback: without a .bkt the new module must behave like the original
    rt_f, mod_f = load_module(new_lua)
    env_f = rt_f.table_from({"data_path": str(tsv.with_name("no_such_dir") / "english_gloss.tsv")})
    assert not mod_f._ensure_loaded(env_f), "fallback should report not loaded when nothing exists"
    rt_g, mod_g = load_module(new_lua)
    tmp_tsv = bkt.with_name("fallback_only.tsv")
    tmp_tsv.write_bytes(tsv.read_bytes())
    try:
        env_g = rt_g.table_from({"data_path": str(tmp_tsv)})
        assert mod_g._ensure_loaded(env_g) and not mod_g._cache.bucketed, "fallback to TSV failed"
        sample = keys[12345].decode("utf-8")
        assert as_bytes(mod_g._gloss_for(sample, True)) == as_bytes(get_o(cache_o, sample, True))
    finally:
        tmp_tsv.unlink()

    # fini then reuse: handle must reopen
    mod_n.fini(env_n)
    assert as_bytes(get_n(keys[777].decode("utf-8"), False)) == as_bytes(get_o(cache_o, keys[777].decode("utf-8"), False))

    print(f"rows={len(keys)} lookups_compared={checked} mismatches={bad}")
    print(f"lua_heap_original_MB={heap_o/1024:.2f}")
    print(f"lua_heap_bucketed_idle_MB={heap_n_idle/1024:.3f}")
    print(f"lua_heap_bucketed_after_all_lookups_MB={heap_n_after/1024:.3f}")
    print(f"new_lookup_avg_us={per_lookup_us:.1f} (20,000 uncached keys, incl. Python call overhead)")
    print(f"compare_pass_seconds={elapsed:.1f}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
