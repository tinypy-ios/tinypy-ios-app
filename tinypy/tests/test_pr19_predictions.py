"""Exercise both binary tables and the actual empty-input prediction menu."""

import os
import sys
from pathlib import Path

import pytest

CONFIG = Path(__file__).resolve().parents[1] / "rime-config"
sys.path.insert(0, str(CONFIG / "tools"))

import build_prediction_buckets as bpb


@pytest.fixture()
def tables(tmp_path):
    # Point this at a built pack to run the same checks on every production row.
    if pack := os.environ.get("TINYPY_PREDICTION_TABLES"):
        return Path(pack)
    phrases = [
        "慢性病",
        "割了包皮",
        "确诊癌症",
        "得了鼻炎",
        "他的母亲",
        "母亲走了",
        "模仿苹果",
        "你的朋友",
        "谢谢大家",
        "操作系统",
        "可靠性",
        "他的政治",
        "他的情妇",
        "他的葬礼",
        "他的废物",
        "他的家人",
        "模仿学习",
    ]
    words = set(phrases)
    for phrase in phrases:
        words.update((phrase[:2], phrase[-2:]))
    head = "---\nname: test\n...\n"
    for name, entries in (
        ("8105", set("".join(phrases))),
        ("base", words),
        ("ext", set()),
        ("tinypy_everyday", set(phrases)),
    ):
        rows = [f"{w}\t{' '.join('x' * len(w))}\t90000\n" for w in sorted(entries)]
        (tmp_path / f"{name}.dict.yaml").write_text(
            head + "".join(rows), encoding="utf8"
        )
    bpb.build_all(
        tmp_path,
        tmp_path / "first_row.bkt",
        tmp_path / "next_word.bkt",
        grammar_model=None,
        buckets=16,
    )
    return tmp_path


@pytest.mark.parametrize("name", ["first_row", "next_word"])
def test_every_prediction(tables, name):
    blocked = bpb.load_blocklist()
    pairs = set()
    with (tables / f"{name}.bkt").open(encoding="utf8") as f:
        for line in f:
            if "\t" not in line:
                continue
            key, *fields = line.rstrip("\n").split("\t")
            for field in fields:
                suffix = field.split("|")[0]
                assert suffix and not bpb.is_blocked(suffix, blocked), (key, suffix)
                assert not bpb.is_blocked(key + suffix, blocked), (key, suffix)
                assert not bpb.blocked_context(key, suffix), (key, suffix)
                pairs.add((key, suffix))
    assert {("谢谢", "大家"), ("你的", "朋友")} <= pairs
    assert pairs.isdisjoint(
        {
            ("慢", "性病"),
            ("割了", "包皮"),
            ("确诊", "癌症"),
            ("得了", "鼻炎"),
            ("母亲", "走了"),
            ("可靠", "性"),
            ("他的", "政治"),
            ("他的", "情妇"),
            ("他的", "葬礼"),
            ("他的", "废物"),
        }
    )


def test_prediction_deletion_and_recovery(tables, tmp_path):
    lua = pytest.importorskip("lupa.lua54").LuaRuntime(unpack_returned_tuples=True)
    lua.globals().lua_dir = (CONFIG / "lua").as_posix()
    lua.globals().db = (tmp_path / "deleted_phrases.tsv").as_posix()
    lua.globals().bucket = (tables / "next_word.bkt").as_posix()
    lua.execute("""
        package.path = lua_dir .. "/?.lua;" .. package.path
        local store = require("phrase_blacklist_store")
        store.load(db, true)
        local processor = require("next_word_processor")
        local function notifier()
            return {connect = function(self, fn) self.fire = fn end}
        end
        local comp = {
            empty = function(self) return self.seg == nil end,
            push_back = function(self, seg) self.seg = seg end,
            back = function(self) return self.seg end,
        }
        local ctx = {
            input = "", composition = comp,
            commit_notifier = notifier(), update_notifier = notifier(),
            get_commit_text = function(self) return self.text end,
            get_option = function(self, k) return k == "traditionalization" and self.trad end,
        }
        function Opencc(name)
            local map = name == "s2t.json" and {["苹果"]="蘋果"} or {["謝謝"]="谢谢"}
            return {convert = function(_, text) return map[text] or text end}
        end
        function Segment() return {} end
        function Set(tags) return tags end
        function Menu() return {add_translation = function(_, tr) tr() end} end
        function Translation(fn) return fn end
        function Candidate(_, _, _, word) return word end
        local offered
        function yield(word) offered[word] = true end
        processor.init({engine={context=ctx}, data_path=bucket})
        local function commit(text, traditional)
            offered, comp.seg, ctx.text, ctx.trad = {}, nil, text, traditional
            ctx.commit_notifier.fire(ctx)
            ctx.update_notifier.fire(ctx)
            assert((comp.seg ~= nil) == (next(offered) ~= nil))
            return offered
        end
        assert(commit("模仿", false)["苹果"])
        assert(commit("模仿", true)["蘋果"])
        assert(store.add("pingguo", "苹果"))
        store.load(db, true)
        assert(not commit("模仿", false)["苹果"])
        assert(not commit("模仿", true)["蘋果"])
        assert(commit("你的", false)["朋友"] and commit("你的", true)["朋友"])
        assert(commit("谢谢", false)["大家"] and commit("謝謝", true)["大家"])
        store.record_commit_recovery("苹果", nil, "pingguo", 2)
        assert(not commit("模仿", false)["苹果"])
        store.record_commit_recovery("苹果", nil, "pingguo", 2)
        assert(commit("模仿", false)["苹果"])
        assert(store.add("pg", "蘋果"))
        assert(not commit("模仿", false)["苹果"])
        assert(not commit("模仿", true)["蘋果"])
        processor._reset_cache()
    """)
