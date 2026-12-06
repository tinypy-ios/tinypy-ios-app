from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "tinypy/rime-config"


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
    assert ice["patch"]["translator/contextual_suggestions"] is True
    assert (CONFIG / "lua/emoji_page_filter.lua").is_file()


def test_emoji_filter_moves_only_one_emoji_after_two_words() -> None:
    lupa = pytest.importorskip("lupa")
    lua = lupa.LuaRuntime(unpack_returned_tuples=True)
    source = (CONFIG / "lua/emoji_page_filter.lua").read_text(encoding="utf-8")
    lua.execute("seen = {}\nyield = function(c) table.insert(seen, c.text) end")
    module = lua.execute(source)
    lua.execute(
        'candidates = {"word1", "🍎", "word2", "🍏", "word3", "word4"}'
    )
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
    lua.execute(
        'candidates = {"word1", "word2", "word3", "word4", "word5", "word6"}'
    )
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
