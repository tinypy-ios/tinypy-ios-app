from __future__ import annotations

import csv
import re
from collections import Counter
from pathlib import Path

import pytest
import yaml

DATA = Path(__file__).with_name("data")
ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "tinypy/rime-config"


def test_daily_grammar_corpus() -> None:
    path = DATA / "grammar-daily.tsv"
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


def test_heldout_grammar_corpus_is_separate() -> None:
    corpora = {}
    for name in ("daily", "confirmation", "heldout", "heldout-r14"):
        with (DATA / f"grammar-{name}.tsv").open(encoding="utf-8", newline="") as file:
            reader = csv.DictReader(file, delimiter="\t")
            assert reader.fieldnames == ["pinyin", "expected", "category", "source"]
            corpora[name] = list(reader)

    assert len(corpora["daily"]) == 440
    assert len(corpora["confirmation"]) == 80
    heldout = corpora["heldout"]
    assert len(heldout) >= 200
    assert {row["category"] for row in heldout} == {
        "chat",
        "shopping",
        "time",
        "plans",
        "food",
        "work",
    }
    assert all(row["source"] == "heldout" for row in heldout)

    heldout_r14 = corpora["heldout-r14"]
    assert len(heldout_r14) >= 150
    assert {row["category"] for row in heldout_r14} == {
        "chat",
        "food",
        "travel",
        "work",
        "time",
        "particles",
    }
    assert all(row["source"] == "heldout_r14" for row in heldout_r14)

    all_rows = corpora["daily"] + corpora["confirmation"] + heldout + heldout_r14
    assert len({row["pinyin"] for row in all_rows}) == len(all_rows)
    assert all(re.fullmatch("[a-z]+", row["pinyin"]) for row in all_rows)
    all_text = [row["expected"] for row in all_rows]
    assert len(set(all_text)) == len(all_text)


def test_paired_grammar_replays() -> None:
    total_new = 0
    total_reg_5201 = 0
    total_reg_4301 = 0
    total_reg_4801 = 0
    total_reg_pred_union = 0
    all_by_expected: dict[str, dict[str, str]] = {}

    for corpus_names, prefix, paired_arms in (
        (("daily", "confirmation"), "ab", ("no_model", "4301", "new")),
        (("heldout",), "heldout", ("no_model", "4301", "new")),
        (
            ("heldout-r14",),
            "heldout-r14",
            ("no_model", "4301", "shipped_4801", "new"),
        ),
    ):
        expected = []
        for corpus_name in corpus_names:
            with (DATA / f"grammar-{corpus_name}.tsv").open(
                encoding="utf-8", newline=""
            ) as file:
                expected.extend(
                    (row["pinyin"], row["expected"])
                    for row in csv.DictReader(file, delimiter="\t")
                )
        with (DATA / f"grammar-{prefix}-paired.tsv").open(
            encoding="utf-8", newline=""
        ) as file:
            reader = csv.DictReader(file, delimiter="\t")
            assert reader.fieldnames == ["pinyin", "expected", *paired_arms]
            rows = list(reader)
        with (DATA / f"grammar-{prefix}-shipped-4801.tsv").open(
            encoding="utf-8", newline=""
        ) as file:
            reader_48 = csv.DictReader(file, delimiter="\t")
            assert reader_48.fieldnames == ["pinyin", "expected", "shipped_4801"]
            rows_48 = list(reader_48)
        with (DATA / f"grammar-{prefix}-shipped-5201.tsv").open(
            encoding="utf-8", newline=""
        ) as file:
            reader_52 = csv.DictReader(file, delimiter="\t")
            assert reader_52.fieldnames == ["pinyin", "expected", "shipped_5201"]
            rows_52 = list(reader_52)

        assert [(row["pinyin"], row["expected"]) for row in rows] == expected
        assert [(row["pinyin"], row["expected"]) for row in rows_48] == expected
        assert [(row["pinyin"], row["expected"]) for row in rows_52] == expected
        if "shipped_4801" in paired_arms:
            assert [row["shipped_4801"] for row in rows] == [
                row["shipped_4801"] for row in rows_48
            ]

        hits = {
            arm: sum(row[arm] == row["expected"] for row in rows) for arm in paired_arms
        }
        hits_48 = sum(row["shipped_4801"] == row["expected"] for row in rows_48)
        hits_52 = sum(row["shipped_5201"] == row["expected"] for row in rows_52)
        reg_nm = sum(
            row["no_model"] == row["expected"] and row["new"] != row["expected"]
            for row in rows
        )
        lost_4301 = sum(
            row["4301"] == row["expected"] and row["new"] != row["expected"]
            for row in rows
        )
        lost_4801 = sum(
            r48["shipped_4801"] == row["expected"] and row["new"] != row["expected"]
            for row, r48 in zip(rows, rows_48, strict=True)
        )
        lost_5201 = sum(
            r52["shipped_5201"] == row["expected"] and row["new"] != row["expected"]
            for row, r52 in zip(rows, rows_52, strict=True)
        )
        lost_union = sum(
            (row["4301"] == row["expected"] or r48["shipped_4801"] == row["expected"])
            and row["new"] != row["expected"]
            for row, r48 in zip(rows, rows_48, strict=True)
        )

        total_new += hits["new"]
        total_reg_5201 += lost_5201
        total_reg_4301 += lost_4301
        total_reg_4801 += lost_4801
        total_reg_pred_union += lost_union
        for row in rows:
            all_by_expected[row["expected"]] = row

        if prefix == "ab":
            assert hits["no_model"] == 370
            assert hits["4301"] == 425
            assert hits_48 == 435
            assert hits_52 == 451
            assert hits["new"] >= 451
            assert lost_4301 <= 3
            assert reg_nm <= 7
            for sentence in (
                "我今天在家待着",
                "我们买好票再出门",
                "你把地址发给我吧",
                "你那边下雨了吗",
                "这碗面不要放葱",
            ):
                assert all_by_expected[sentence]["new"] == sentence
        elif prefix == "heldout":
            assert hits["no_model"] == 81
            assert hits["4301"] == 120
            assert hits_48 == 125
            assert hits_52 == 132
            assert hits["new"] >= 132
            assert lost_4301 <= 3
            assert reg_nm <= 2
            assert all_by_expected["你还有几站到家"]["new"] == "你还有几站到家"
        else:
            assert hits["no_model"] == 118
            assert hits["4301"] == 140
            assert hits_48 == 136
            assert hits_52 == 141
            assert hits["new"] >= hits["4301"]
            assert hits["new"] >= hits_48

    assert total_new >= 735
    assert total_reg_5201 == 0
    assert total_reg_4301 <= 3
    assert total_reg_4801 <= 3
    assert total_reg_pred_union <= 3
    for sentence, forbidden in (
        ("你把这个文件转发给小王吧", "你把这个文件转发给小王八"),
        ("我想喝杯不加糖的豆浆", "我想和背部加糖的豆浆"),
        ("等你有空了我们再约", "等你有空了我们在余额"),
    ):
        assert all_by_expected[sentence]["new"] == sentence
        assert all_by_expected[sentence]["new"] != forbidden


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
    ) == (5, 3, -18, -7, -100, -24)
    assert ice["patch"]["translator/contextual_suggestions"] is True
    assert (CONFIG / "lua/emoji_page_filter.lua").is_file()
    everyday = CONFIG / "data/tinypy_everyday.dict.yaml"
    assert everyday.is_file()
    all_sentences = {
        row["expected"]
        for name in ("daily", "confirmation", "heldout", "heldout-r14")
        for row in csv.DictReader(
            (DATA / f"grammar-{name}.tsv").open(encoding="utf-8", newline=""),
            delimiter="\t",
        )
    }
    dict_words = [
        line.split("\t")[0]
        for line in everyday.read_text(encoding="utf-8").splitlines()
        if "\t" in line and not line.startswith("#")
    ]
    assert dict_words
    assert all(word not in all_sentences for word in dict_words)
    build_pack = (ROOT / "tinypy/tools/build_pack.py").read_text(encoding="utf-8")
    assert "cn_dicts/tinypy_everyday" in build_pack
    assert "tinypy_everyday.dict.yaml" in build_pack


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
