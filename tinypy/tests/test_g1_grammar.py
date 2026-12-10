from __future__ import annotations

import csv
import re
from collections import Counter
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "tinypy/rime-config"


def test_daily_grammar_corpus() -> None:
    path = Path(__file__).with_name("data") / "grammar-daily.tsv"
    with path.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file, delimiter="\t")
        assert reader.fieldnames == ["pinyin", "expected", "category", "source"]
        rows = list(reader)

    assert len({row["pinyin"] for row in rows}) == len(rows)
    assert all(re.fullmatch("[a-z]+", row["pinyin"]) for row in rows)
    assert all(
        row["expected"] and row["expected"].strip() == row["expected"] for row in rows
    )
    sources = Counter(row["source"] for row in rows)
    assert sources["original80"] == 80
    assert sources.keys() == {"daily", "original80"}
    short = [row for row in rows if row["category"] == "short"]
    assert len(short) == 40
    assert all(row["source"] == "daily" and len(row["expected"]) <= 2 for row in short)
    assert sources["daily"] - len(short) >= 300


def test_grammar_defaults_and_filter_order() -> None:
    default = yaml.safe_load(
        (CONFIG / "custom/default.custom.yaml").read_text(encoding="utf-8")
    )
    ice = yaml.safe_load(
        (CONFIG / "custom/rime_ice.custom.yaml").read_text(encoding="utf-8")
    )
    assert default["patch"]["menu/page_size"] == 5
    filters = ice["patch"]["engine/filters"]
    assert filters.index("lua_filter@*long_word_filter") < filters.index(
        "simplifier@emoji"
    )
    assert filters.index("simplifier@emoji") < filters.index(
        "lua_filter@*emoji_page_filter"
    )
    grammar = ice["patch"]["grammar"]
    assert grammar["language"] == "wanxiang-lts-zh-hans"
    assert (
        grammar["collocation_max_length"],
        grammar["collocation_min_length"],
        grammar["collocation_penalty"],
        grammar["non_collocation_penalty"],
        grammar["weak_collocation_penalty"],
        grammar["rear_penalty"],
    ) == (5, 3, -16, -8, -100, -24)
    assert ice["patch"]["translator/contextual_suggestions"] is True
    assert (CONFIG / "lua/emoji_page_filter.lua").is_file()


def test_emoji_filter_moves_only_one_emoji_after_two_words() -> None:
    lupa = pytest.importorskip("lupa")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    source = (CONFIG / "lua/emoji_page_filter.lua").read_text(encoding="utf-8")
    lua.execute("seen = {}\nyield = function(c) table.insert(seen, c.text) end")
    module = lua.execute(source)
    lua.execute('candidates = {"word1", "🍎", "word2", "🍏", "word3", "word4"}')
    lua.execute(
        "function input_iter() local i = 0; return function() i = i + 1; if not candidates[i] then return nil end; return {text = candidates[i]} end end"
    )
    lua.execute(
        "local iterator = input_iter(); input_table = {iter = function(self) return iterator end}"
    )
    input_table = lua.globals().input_table
    config = lua.table_from({"get_int": lua.eval("function() return 5 end")})
    env = lua.table_from(
        {"engine": lua.table_from({"schema": lua.table_from({"config": config})})}
    )
    module["func"](input_table, env)
    seen = [value for value in lua.globals().seen.values()]
    assert seen[:5] == ["word1", "word2", "🍎", "word3", "word4"]

    lua.execute("seen = {}")
    lua.execute('candidates = {"地铁", "Ⓜ️", "🚇", "地", "第", "底", "低"}')
    lua.execute(
        "local iterator = input_iter(); input_table = {iter = function(self) return iterator end}"
    )
    module["func"](lua.globals().input_table, env)
    seen = [value for value in lua.globals().seen.values()]
    assert seen[:5] == ["地铁", "地", "Ⓜ️", "第", "底"]
    assert module["_is_emoji"]("1⃣")

    lua.execute("seen = {}")
    lua.execute('candidates = {"word1", "word2", "word3", "word4", "word5", "word6"}')
    lua.execute(
        "local iterator = input_iter(); input_table = {iter = function(self) return iterator end}"
    )
    input_table = lua.globals().input_table
    module["func"](input_table, env)
    seen = [value for value in lua.globals().seen.values()]
    assert seen[:5] == ["word1", "word2", "word3", "word4", "word5"]

    lua.execute("seen = {}")
    lua.execute('candidates = {"word1", "🍎", "word2"}')
    lua.execute(
        "local iterator = input_iter(); input_table = {iter = function(self) return iterator end}"
    )
    input_table = lua.globals().input_table
    module["func"](input_table, env)
    seen = [value for value in lua.globals().seen.values()]
    assert seen[:2] == ["word1", "word2"]

    lua.execute("seen = {}")
    lua.execute('candidates = {"word1", "🍎"}')
    lua.execute(
        "local iterator = input_iter(); input_table = {iter = function(self) return iterator end}"
    )
    input_table = lua.globals().input_table
    module["func"](input_table, env)
    seen = [value for value in lua.globals().seen.values()]
    assert seen == ["word1"]
