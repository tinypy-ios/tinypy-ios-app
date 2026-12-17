"""Host tests for A17: first-row candidate ranking and next-word prediction (联想)."""
from __future__ import annotations

import csv
import hashlib
import re
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(__file__).with_name("data")
CONFIG = ROOT / "tinypy" / "rime-config"
sys.path.insert(0, str(CONFIG / "tools"))

import build_prediction_buckets as bpb


def _read_bucket_value(path: Path, key: str, magic: bytes) -> str | None:
    raw = path.read_bytes()
    nl = raw.index(b"\n")
    header = raw[:nl]
    assert header.startswith(magic)
    buckets = int(header[len(magic) :].decode("ascii"))
    offsets = []
    pos = nl + 1
    for _ in range(buckets + 1):
        end = raw.index(b"\n", pos)
        offsets.append(int(raw[pos:end].decode("ascii")))
        pos = end + 1
    kbytes = key.encode("utf-8")
    b = bpb.bucket_of(kbytes, buckets)
    chunk = raw[offsets[b] : offsets[b + 1]]
    needle = b"\n" + kbytes + b"\t"
    idx = chunk.find(needle)
    if idx < 0:
        return None
    start = idx + len(needle)
    stop = chunk.find(b"\n", start)
    return chunk[start : stop if stop >= 0 else len(chunk)].decode("utf-8")


def test_frozen_first_row_sets_integrity() -> None:
    existing = set()
    for name in ("daily", "confirmation", "heldout", "heldout-r14"):
        with (DATA / f"grammar-{name}.tsv").open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh, delimiter="\t"):
                existing.add(row["pinyin"])

    dev_path = DATA / "first-row-dev.tsv"
    blind_path = DATA / "first-row-blind.tsv"
    assert (
        hashlib.sha256(dev_path.read_bytes()).hexdigest()
        == "6d0e204ea73a82641c4466767c72687892e24a08f3a6fce06d4490180ca140d6"
    )
    assert (
        hashlib.sha256(blind_path.read_bytes()).hexdigest()
        == "c6e4db470f9a45d62693bb3508e6c6b32ec9796a7630b8f4f7630907b3c17db8"
    )

    seen_all = set()
    for path, expected_count in ((dev_path, 150), (blind_path, 60)):
        with path.open(encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh, delimiter="\t")
            assert reader.fieldnames == ["pinyin", "primary", "expected", "syllables", "category"]
            rows = list(reader)
        assert len(rows) == expected_count
        for row in rows:
            py = row["pinyin"]
            assert re.fullmatch(r"[a-z]+", py)
            assert 2 <= int(row["syllables"]) <= 4
            assert row["primary"] in row["expected"].split("|")
            assert py not in existing
            assert py not in seen_all
            seen_all.add(py)


def test_build_prediction_buckets_without_gram(tmp_path: Path) -> None:
    cn = tmp_path / "cn_dicts"
    cn.mkdir()
    (cn / "8105.dict.yaml").write_text(
        "---\nname: 8105\n...\n"
        "吗\tma\t500000\n"
        "啊\ta\t400000\n"
        "的\tde\t9000000\n"
        "站\tzhan\t600000\n"
        "票\tpiao\t400000\n"
        "啡\tfei\t40000\n"
        "我\two\t8000000\n"
        "们\tmen\t5000000\n",
        encoding="utf-8",
        newline="\n",
    )
    (cn / "base.dict.yaml").write_text(
        "---\nname: base\n...\n"
        "苹果\tping guo\t1143881\n"
        "苹果电脑\tping guo dian nao\t21495\n"
        "苹果公司\tping guo gong si\t19725\n"
        "苹果的\tping guo de\t25000\n"
        "电脑\tdian nao\t900000\n"
        "公司\tgong si\t1200000\n"
        "手机\tshou ji\t2000000\n"
        "火车\thuo che\t500000\n"
        "火车站\thuo che zhan\t249385\n"
        "火车票\thuo che piao\t74430\n"
        "你好\tni hao\t400000\n"
        "你好吗\tni hao ma\t24275\n"
        "你好啊\tni hao a\t7365\n"
        "吗啡\tma fei\t15000\n"
        "我们\two men\t3000000\n",
        encoding="utf-8",
        newline="\n",
    )
    (cn / "ext.dict.yaml").write_text(
        "---\nname: ext\n...\n"
        "苹果手机\tping guo shou ji\t100\n",
        encoding="utf-8",
        newline="\n",
    )

    first_out = tmp_path / "first_row.bkt"
    next_out = tmp_path / "next_word.bkt"
    stats = bpb.build_all(cn, first_out, next_out, grammar_model=None, buckets=64)
    # 苹果 and 火车 have compound completions; 你好 only has modal-particle tails (next_word only).
    assert stats["first_row"]["keys"] >= 2
    assert stats["next_word"]["keys"] >= 4

    pg_val = _read_bucket_value(first_out, "苹果", bpb.FIRST_ROW_MAGIC)
    assert pg_val is not None
    items = [entry.split("|")[0] for entry in pg_val.split("\t")]
    assert "电脑" in items and "公司" in items and "手机" in items
    assert items.index("电脑") < items.index("的") if "的" in items else True

    hc_val = _read_bucket_value(first_out, "火车", bpb.FIRST_ROW_MAGIC)
    assert hc_val is not None
    assert [entry.split("|")[0] for entry in hc_val.split("\t")][:2] == ["站", "票"]

    nh_next = _read_bucket_value(next_out, "你好", bpb.NEXT_WORD_MAGIC)
    assert nh_next is not None
    assert nh_next.split("\t")[:2] == ["吗", "啊"]
    # Sentence-final particle 吗 must not produce 1-char continuation 啡
    assert _read_bucket_value(next_out, "吗", bpb.NEXT_WORD_MAGIC) is None

    t0 = time.perf_counter()
    for _ in range(100):
        _read_bucket_value(next_out, "你好", bpb.NEXT_WORD_MAGIC)
    avg_ms = (time.perf_counter() - t0) * 1000.0 / 100.0
    assert avg_ms < 5.0


def test_first_row_filter_lua_ranking_and_guards(tmp_path: Path) -> None:
    lupa = pytest.importorskip("lupa")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    # Build tiny first_row.bkt
    bkt = tmp_path / "first_row.bkt"
    bpb._write_buckets(
        bkt,
        bpb.FIRST_ROW_MAGIC,
        [(
            "苹果".encode(),
            "电脑|dian nao|38000\t手机|shou ji|37000\t公司|gong si|35000".encode(),
        )],
        buckets=16,
    )
    source = (CONFIG / "lua" / "first_row_filter.lua").read_text(encoding="utf-8")
    lua.execute(
        """
        seen = {}
        yield = function(c) table.insert(seen, {text = c.text, comment = c.comment, _end = c._end}) end
        Candidate = function(t, s, e, txt, cmt)
            return {type = t, start = s, _end = e, text = txt, comment = cmt, quality = 0}
        end
        """
    )
    module = lua.execute(source)
    module["_reset_cache"]()

    # Complete pinyin pingguo: exact + longer before rare 平果 and partial 评估
    lua.execute(
        """
        cands = {
            {text = "苹果", type = "phrase", start = 0, _end = 7, quality = 2.211439, preedit = "ping guo", comment = "ping guo"},
            {text = "评过", type = "phrase", start = 0, _end = 7, quality = 2.200012, preedit = "ping guo", comment = "ping guo"},
            {text = "平果", type = "phrase", start = 0, _end = 7, quality = 2.200002, preedit = "ping guo", comment = "ping guo"},
            {text = "评估", type = "phrase", start = 0, _end = 6, quality = 2.062148, preedit = "ping gu", comment = "ping gu"},
            {text = "平", type = "phrase", start = 0, _end = 4, quality = 1.785828, preedit = "ping", comment = "ping"},
        }
        function make_input(list)
            local i = 0
            return {iter = function() return function() i = i + 1; return list[i] end end}
        end
        """
    )
    env = lua.table_from({
        "data_path": bkt.as_posix(),
        "engine": lua.table_from({"context": lua.table_from({"input": "pingguo"})}),
    })
    module["func"](lua.eval("make_input(cands)"), env)
    out = [dict(v) for v in lua.globals().seen.values()]
    texts = [r["text"] for r in out]
    assert texts[0] == "苹果"
    # Two longer words, then the waiting exact match gets its turn
    assert texts[:5] == ["苹果", "苹果电脑", "苹果手机", "评过", "苹果公司"]
    assert texts.index("平果") < texts.index("评估")
    # Injected readings have no brackets so english_hints processes and clears them
    assert out[1]["comment"] == "ping guo dian nao"

    # User-learned exact match stays ahead of longer words
    lua.execute(
        """
        seen = {}
        cands_user = {
            {text = "苹果", type = "phrase", start = 0, _end = 7, quality = 2.211439, preedit = "ping guo", comment = "ping guo"},
            {text = "平果", type = "user_phrase", start = 0, _end = 7, quality = 2.200002, preedit = "ping guo", comment = "ping guo"},
            {text = "评估", type = "phrase", start = 0, _end = 6, quality = 2.062148, preedit = "ping gu", comment = "ping gu"},
        }
        """
    )
    module["func"](lua.eval("make_input(cands_user)"), env)
    user_texts = [v["text"] for v in lua.globals().seen.values()]
    assert user_texts[:3] == ["苹果", "平果", "苹果电脑"]

    # Abbreviated pinyin (pg) must not be altered
    lua.execute(
        """
        seen = {}
        cands_abbr = {
            {text = "苹果", type = "phrase", start = 0, _end = 2, quality = 1.21, preedit = "p g", comment = "ping guo"},
            {text = "评估", type = "phrase", start = 0, _end = 2, quality = 1.20, preedit = "p g", comment = "ping gu"},
        }
        """
    )
    env_abbr = lua.table_from({
        "data_path": bkt.as_posix(),
        "engine": lua.table_from({"context": lua.table_from({"input": "pg"})}),
    })
    module["func"](lua.eval("make_input(cands_abbr)"), env_abbr)
    assert [v["text"] for v in lua.globals().seen.values()] == ["苹果", "评估"]
    module["_reset_cache"]()


def test_emoji_filter_skips_partial_match_emoji() -> None:
    lupa = pytest.importorskip("lupa")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    source = (CONFIG / "lua" / "emoji_page_filter.lua").read_text(encoding="utf-8")
    lua.execute("seen = {}\nyield = function(c) table.insert(seen, c.text) end")
    module = lua.execute(source)
    lua.execute(
        """
        cands = {
            {text = "海底捞", _end = 8},
            {text = "海底捞月", _end = 8},
            {text = "海底", _end = 5},
            {text = "海地", _end = 5},
            {text = "🇭🇹", _end = 5},
            {text = "还低", _end = 5},
        }
        function make_input()
            local i = 0
            return {iter = function() return function() i = i + 1; return cands[i] end end}
        end
        """
    )
    config = lua.table_from({"get_int": lua.eval("function() return 5 end")})
    env = lua.table_from({
        "engine": lua.table_from({
            "schema": lua.table_from({"config": config}),
            "context": lua.table_from({"input": "haidilao"}),
        })
    })
    module["func"](lua.eval("make_input()"), env)
    seen = [v for v in lua.globals().seen.values()]
    assert "🇭🇹" not in seen[:5]


def test_next_word_processor_lua_lookup_and_cjk_guard(tmp_path: Path) -> None:
    lupa = pytest.importorskip("lupa")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    bkt = tmp_path / "next_word.bkt"
    bpb._write_buckets(
        bkt,
        bpb.NEXT_WORD_MAGIC,
        [
            ("你好".encode(), "吗\t呀\t啊\t世界\t朋友".encode()),
            ("好".encode(), "的\t了\t吗".encode()),
        ],
        buckets=16,
    )
    source = (CONFIG / "lua" / "next_word_processor.lua").read_text(encoding="utf-8")
    module = lua.execute(source)
    module["_reset_cache"]()

    assert module["_bucket_of"]("你好", 16) == bpb.bucket_of("你好".encode(), 16)
    assert module["_extract_cjk_chars"]("你好") is not None
    assert module["_extract_cjk_chars"]("，") is None
    assert module["_extract_cjk_chars"]("hello") is None
    assert module["_extract_cjk_chars"]("🍎") is None

    chars = module["_extract_cjk_chars"]("你好")
    found = [v for v in module["_lookup_next_words"](chars, bkt.as_posix()).values()]
    assert found == ["吗", "呀", "啊", "世界", "朋友"]

    # A key starts where a word starts: 很好 sent as one word never continues from 好 alone,
    # a single 好 does, and 很 + 你好 still finds 你好.
    def look(text: str, starts: list[bool]) -> list[str]:
        got = module["_lookup_next_words"](
            module["_extract_cjk_chars"](text), bkt.as_posix(), lua.table_from(starts)
        )
        return list(got.values()) if got else []

    assert look("很好", [True, False]) == []
    assert look("好", [True]) == ["的", "了", "吗"]
    assert look("很你好", [True, True, False])[:2] == ["吗", "呀"]
    assert look("对不好", [True, False, True]) == ["的", "了", "吗"]
    module["_reset_cache"]()


def test_blocked_words_are_never_offered(tmp_path: Path) -> None:
    blocked = bpb.load_blocklist()
    assert len(blocked) > 80 and len(set(blocked)) == len(blocked)
    for phrase in ("老公操我", "对不起党", "妈妈走了", "妈的", "体内射精"):
        assert bpb.is_blocked(phrase, blocked), phrase
    for phrase in ("老公身边", "苹果电脑", "妈妈说", "今天晚上", "操作系统", "走了吗", "性能测试"):
        assert not bpb.is_blocked(phrase, blocked), phrase
    cn = tmp_path / "cn_dicts"
    cn.mkdir()
    head = "---\nname: x\n...\n"
    (cn / "8105.dict.yaml").write_text(
        head + "".join(f"{c}\tx\t900000\n" for c in "老公操我司身边"), encoding="utf-8"
    )
    (cn / "base.dict.yaml").write_text(
        head
        + "老公\tlao gong\t9000\n操我\tcao wo\t9000\n身边\tshen bian\t9000\n"
        + "老公操我\tlao gong cao wo\t9000\n老公身边\tlao gong shen bian\t9000\n",
        encoding="utf-8",
    )
    (cn / "ext.dict.yaml").write_text(head, encoding="utf-8")
    (cn / "tinypy_everyday.dict.yaml").write_text(head, encoding="utf-8")
    bpb.build_all(cn, tmp_path / "f.bkt", tmp_path / "n.bkt", grammar_model=None, buckets=8)
    for name in ("f.bkt", "n.bkt"):
        text = (tmp_path / name).read_text(encoding="utf-8")
        assert "操我" not in text, name
    assert "身边" in (tmp_path / "n.bkt").read_text(encoding="utf-8")


def test_config_and_ios_wiring_and_formatting() -> None:
    ice = yaml.safe_load((CONFIG / "custom" / "rime_ice.custom.yaml").read_text(encoding="utf-8"))
    default = yaml.safe_load((CONFIG / "custom" / "default.custom.yaml").read_text(encoding="utf-8"))

    switches = [s["name"] for s in ice["patch"]["switches"]]
    assert switches.index("hide_next_word") == switches.index("hide_english_hints") + 1
    assert "hide_next_word" in default["patch"]["switcher/save_options"]
    assert ice["patch"]["engine/processors"][0] == "lua_processor@*next_word_processor"
    filters = ice["patch"]["engine/filters"]
    assert filters.index("lua_filter@*first_row_filter") < filters.index("lua_filter@*english_hints")

    build_pack = (ROOT / "tinypy" / "tools" / "build_pack.py").read_text(encoding="utf-8")
    assert "build_prediction_buckets.py" in build_pack
    assert "first_row.bkt" in build_pack and "next_word.bkt" in build_pack

    # iOS formatting and source contracts
    for rel in ("uipanel/CandidateBar.swift", "keyboard/KeyboardViewController.swift"):
        lines = (ROOT / rel).read_text(encoding="utf-8").splitlines()
        too_long = [(i + 1, len(line)) for i, line in enumerate(lines) if len(line) > 100]
        trailing = [i + 1 for i, line in enumerate(lines) if line != line.rstrip(" \t")]
        assert not too_long, f"{rel} lines > 100 cols: {too_long[:5]}"
        assert not trailing, f"{rel} trailing spaces on lines: {trailing[:5]}"

    kvc = (ROOT / "keyboard" / "KeyboardViewController.swift").read_text(encoding="utf-8")
    assert "public func nextWordEnabled() -> Bool" in kvc
    assert "public func setNextWord(_ enabled: Bool)" in kvc
    for name in ("carriageReturn", "paste"):
        start = kvc.index(f"public func {name}()")
        body = kvc[start : start + 400]
        assert "clearPredictions()" in body and "resetInput()" not in body

    bar = (ROOT / "uipanel" / "CandidateBar.swift").read_text(encoding="utf-8")
    assert "candidates.isEmpty || (!hasPreedit && !expanded)" in bar

    frontend = (ROOT / "iosfrontend" / "iosfrontend.cpp").read_text(encoding="utf-8")
    assert "#include <fcitx/inputpanel.h>" in frontend
    assert "panel.preedit().empty() && panel.clientPreedit().empty()" in frontend
