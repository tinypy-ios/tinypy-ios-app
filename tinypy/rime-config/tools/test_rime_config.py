#!/usr/bin/env python3
"""Offline test suite for RimeInput shared RIME configuration, glossary index, and migration tools."""
from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

TOOLS_DIR = Path(__file__).resolve().parent
RIME_CONFIG_DIR = TOOLS_DIR.parent
REPO_ROOT = RIME_CONFIG_DIR.parent

sys.path.insert(0, str(TOOLS_DIR))
import build_english_index  # noqa: E402
import clean_cn_dicts  # noqa: E402
import migrate_tinypy  # noqa: E402


class TestEnglishIndex(unittest.TestCase):
    def test_build_index_synthetic_and_polyphones(self) -> None:
        sample = (
            "# TinyPY-English-v1\n"
            "花\thua\tflower\tn.\tflower\tspend\tv.\tspend\n"
            "行\txing\twalk\tv.\twalk\tgo\tv.\tgo\n"
            "行\thang\trow\tn.\trow\ttrade\tn.\ttrade\n"
            "行\txing\tdup\tv.\tdup\t\t\t\n"
            "空\tkong\t\t\t\t\t\t\n"
            "坏行\n"
        )
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "tinypy-en.tsv"
            out = Path(td) / "english_gloss.tsv"
            src.write_text(sample, encoding="utf-8")
            stats = build_english_index.build_index(src, out)

            self.assertEqual(stats["entries"], 3)
            self.assertEqual(stats["unique_words"], 2)
            self.assertEqual(stats["polyphone_words"], 1)
            self.assertEqual(stats["skipped"], 3)

            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], "# RimeInput-English-v1")
            rows = {tuple(l.split("\t")[:2]): l.split("\t")[2:] for l in lines[1:]}
            self.assertEqual(rows[("花", "hua")], ["n. flower / v. spend", "flower / spend"])
            self.assertEqual(rows[("行", "xing")], ["v. walk / v. go", "walk / go"])
            self.assertEqual(rows[("行", "hang")], ["n. row / n. trade", "row / trade"])

    def test_generated_english_gloss_integrity(self) -> None:
        gloss_path = RIME_CONFIG_DIR / "data" / "english_gloss.tsv"
        self.assertTrue(gloss_path.is_file(), f"Missing generated file: {gloss_path}")
        lines = gloss_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "# RimeInput-English-v1")
        self.assertGreater(len(lines), 100_000)

        spot: dict[tuple[str, str], tuple[str, str]] = {}
        for idx, line in enumerate(lines[1:], start=2):
            parts = line.split("\t")
            self.assertEqual(len(parts), 4, f"Line {idx} should have 4 columns: {line!r}")
            w, r, wp, pl = parts
            self.assertTrue(w and r and wp and pl, f"Empty field at line {idx}: {line!r}")
            if w in ("花", "行", "女", "略", "中国"):
                spot[(w, r)] = (wp, pl)

        self.assertIn(("花", "hua"), spot)
        self.assertIn(("行", "xing"), spot)
        self.assertIn(("行", "hang"), spot)
        self.assertNotEqual(spot[("行", "xing")], spot[("行", "hang")])
        self.assertIn(("女", "nv"), spot)
        self.assertIn(("略", "lve"), spot)
        self.assertIn(("中国", "zhong guo"), spot)

    def test_v211_full_bilingual_pos_and_purity_gates(self) -> None:
        import re

        pos_re = re.compile(r"^(?:n|v|vt|vi|adj|adv|prep|conj|pron|num|det|int|part|cl|aux|phr|abbr)\.\s+")
        bad_meta_re = re.compile(
            r"(?:\b(?:interjection of|interjection expressing|modal particle indicating|"
            r"classifier used before|classifier indicating|variant of|old variant|erhua variant|"
            r"CL:|Kangxi radical|nonverbal grunt|completed action marker)\b|\(|\)|\[|\]|[\u4e00-\u9fff])",
            re.I,
        )
        zh_lines = (RIME_CONFIG_DIR / "data" / "english_gloss.tsv").read_text(encoding="utf-8").splitlines()[1:]
        zh_map: dict[tuple[str, str], str] = {}
        for idx, ln in enumerate(zh_lines, start=2):
            w, py, wp, pl = ln.split("\t")
            self.assertRegex(wp, pos_re, f"ZH->EN line {idx} missing POS: {ln!r}")
            self.assertIsNone(bad_meta_re.search(wp), f"ZH->EN line {idx} has forbidden meta/paren/CJK: {ln!r}")
            zh_map[(w, py)] = wp
        for k in (("先前", "xian qian"), ("闲钱", "xian qian"), ("现钱", "xian qian"), ("啊", "a"), ("呢", "ne"), ("个", "ge"), ("我知道", "wo zhi dao")):
            self.assertIn(k, zh_map)
            self.assertRegex(zh_map[k], pos_re)
        self.assertNotIn("interjection", zh_map[("啊", "a")].lower())
        self.assertNotIn("empress", zh_map[("后", "hou")].lower())

        en_lines = (RIME_CONFIG_DIR / "data" / "en_to_zh_gloss.tsv").read_text(encoding="utf-8").splitlines()[1:]
        self.assertGreater(len(en_lines), 20_000)
        en_map: dict[str, str] = {}
        for idx, ln in enumerate(en_lines, start=2):
            w, wp, pl = ln.split("\t")
            self.assertRegex(wp, pos_re, f"EN->ZH line {idx} missing POS: {ln!r}")
            self.assertTrue(re.search(r"[\u4e00-\u9fff]", wp), f"EN->ZH line {idx} missing CJK: {ln!r}")
            self.assertFalse(any(c in wp for c in "()（）[]"), f"EN->ZH line {idx} has paren: {ln!r}")
            en_map[w] = wp
        for w in ("AJAX", "APIs", "latency", "cache", "adds", "caches", "latencies", "has"):
            self.assertIn(w, en_map)
            self.assertRegex(en_map[w], pos_re)


class TestMigrateTinyPY(unittest.TestCase):
    @staticmethod
    def _pack_del(deleted: int, letters: str, word: str) -> bytes:
        lb = letters.encode("ascii").ljust(24, b"\x00")[:24]
        wb = word.encode("utf-16-le").ljust(24, b"\x00")[:24]
        return struct.pack("<IBBBB", migrate_tinypy.TPD1_MAGIC, deleted, len(letters), len(word), 0) + lb + wb

    @staticmethod
    def _pack_user(items: list[tuple[int, str, str, int]]) -> bytes:
        buf = bytearray(struct.pack("<4I", migrate_tinypy.TPU2_MAGIC, migrate_tinypy.USER_ITEM_SIZE, len(items), 0))
        for cnt, letters, word, segs in items:
            lb = letters.encode("ascii").ljust(24, b"\x00")[:24]
            wb = word.encode("utf-16-le").ljust(24, b"\x00")[:24]
            buf.extend(struct.pack("<HBBI", cnt, len(letters), len(word), segs) + lb + wb)
        return bytes(buf)

    def test_deleted_log_replay_and_single_char_protection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "deleted.bin"
            raw = b"".join([
                self._pack_del(1, "ceshi", "策士"),
                self._pack_del(1, "ba", "保安"),
                self._pack_del(0, "ceshi", "策士"),  # restored later
                self._pack_del(1, "wo", "我"),        # single char must be ignored
            ])
            p.write_bytes(raw)
            active = migrate_tinypy.parse_deleted_bin(p)
            self.assertEqual(active, {("ba", "保安")})

    def test_user_bin_migration_filters_deleted_singles_and_initials(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "user.bin"
            # "shuai ba" -> segs bit 5 (index of 'b')
            # "ba" -> segs bit 1 -> pure initials ('b', 'a') -> skipped as ambiguous
            # "ce shi" -> segs bit 2 -> excluded because in deleted set
            raw = self._pack_user([
                (12, "shuaiba", "帅爸", (1 << 5)),
                (99, "wo", "我", 0),
                (5, "ceshi", "策士", (1 << 2)),
                (7, "ba", "保安", (1 << 1)),
            ])
            p.write_bytes(raw)
            entries, stats = migrate_tinypy.parse_user_bin(p, {("ceshi", "策士")})
            self.assertEqual(entries, [("帅爸", "shuai ba", 12)])
            self.assertEqual(stats["skipped_single"], 1)
            self.assertEqual(stats["skipped_deleted"], 1)
            self.assertEqual(stats["skipped_ambiguous"], 1)


class TestRimeConfigsAndLua(unittest.TestCase):
    def test_yaml_files_parse_and_align(self) -> None:
        custom_dir = RIME_CONFIG_DIR / "custom"
        default_cfg = yaml.safe_load((custom_dir / "default.custom.yaml").read_text(encoding="utf-8"))
        ice_cfg = yaml.safe_load((custom_dir / "rime_ice.custom.yaml").read_text(encoding="utf-8"))
        weasel_cfg = yaml.safe_load((custom_dir / "weasel.custom.yaml").read_text(encoding="utf-8"))

        self.assertEqual(default_cfg["patch"]["menu/page_size"], 5)
        self.assertEqual(default_cfg["patch"]["ascii_composer"]["switch_key"]["Shift_L"], "commit_code")
        self.assertEqual(default_cfg["patch"]["ascii_composer"]["switch_key"]["Shift_R"], "commit_code")
        self.assertTrue(default_cfg["patch"]["ascii_composer"]["good_old_caps_lock"])

        save_opts = set(default_cfg["patch"]["switcher/save_options"])
        self.assertIn("hide_english_hints", save_opts)
        self.assertIn("hide_english_pos", save_opts)

        switches = {s["name"]: s for s in ice_cfg["patch"]["switches"]}
        self.assertIn("hide_english_hints", switches)
        self.assertNotIn("reset", switches["hide_english_hints"])
        self.assertIn("hide_english_pos", switches)
        self.assertNotIn("reset", switches["hide_english_pos"])

        self.assertTrue(ice_cfg["patch"]["translator/keep_comments"])
        filters = ice_cfg["patch"]["engine/filters"]
        self.assertLess(filters.index("lua_filter@*corrector"), filters.index("lua_filter@*tinypy_corrector"))
        self.assertLess(filters.index("lua_filter@*tinypy_corrector"), filters.index("lua_filter@*english_hints"))
        self.assertIn("lua_filter@*phrase_blacklist_filter", filters)

        procs = ice_cfg["patch"]["engine/processors"]
        self.assertEqual(procs[0], "lua_processor@*escape_commit_processor")
        self.assertEqual(procs[1], "lua_processor@*phrase_blacklist_processor")
        self.assertEqual(ice_cfg["patch"]["phrase_blacklist"]["recover_threshold"], 2)
        self.assertFalse(ice_cfg["patch"]["english_hints"]["strict_full_pinyin"])
        self.assertTrue(ice_cfg["patch"]["english_hints"]["strict_single_char_full_pinyin"])
        self.assertTrue(ice_cfg["patch"]["english_hints"]["enable_en_to_zh"])

        # Verify every lua_*@*<name> in rime_ice.custom.yaml exists in either rime-config/lua or upstream/rime-ice/lua
        lua_dirs = [RIME_CONFIG_DIR / "lua", REPO_ROOT / "upstream" / "rime-ice" / "lua"]
        for section in ("engine/processors", "engine/translators", "engine/filters"):
            for item in ice_cfg["patch"][section]:
                if "@*" in item:
                    mod = item.split("@*", 1)[1].split("@", 1)[0]
                    exists = any(
                        (d / f"{mod}.lua").is_file() or (d / mod / "init.lua").is_file()
                        for d in lua_dirs
                    )
                    self.assertTrue(exists, f"Lua module not found for {item}")

        self.assertFalse(weasel_cfg["patch"]["show_notifications"])
        self.assertFalse(weasel_cfg["patch"]["style"]["horizontal"])
        self.assertEqual(weasel_cfg["patch"]["style"]["color_scheme"], "rimeinput_light")
        self.assertEqual(weasel_cfg["patch"]["style"]["color_scheme_dark"], "rimeinput_dark")
        schemes = weasel_cfg["patch"]["preset_color_schemes"]
        self.assertEqual(schemes["rimeinput_light"]["comment_text_color"], 0x49A160FF)
        self.assertEqual(schemes["rimeinput_dark"]["comment_text_color"], 0x40C977FF)

    def test_lua_files_exist_and_utf8_clean(self) -> None:
        lua_dir = RIME_CONFIG_DIR / "lua"
        expected = [
            "english_hints.lua",
            "tinypy_corrector.lua",
            "phrase_blacklist_store.lua",
            "phrase_blacklist_processor.lua",
            "phrase_blacklist_filter.lua",
            "escape_commit_processor.lua",
        ]
        for name in expected:
            p = lua_dir / name
            self.assertTrue(p.is_file(), f"Missing {p}")
            text = p.read_text(encoding="utf-8")
            self.assertIn("return ", text)
            if name != "phrase_blacklist_store.lua":
                self.assertIn("function M.func(", text)

    def test_typo_purification_pipeline(self) -> None:
        banlist = RIME_CONFIG_DIR / "data" / "typo_banlist.txt"
        corrector = RIME_CONFIG_DIR / "data" / "typo_corrector.tsv"
        self.assertTrue(banlist.is_file())
        self.assertTrue(corrector.is_file())
        banned = clean_cn_dicts.load_banlist(banlist)
        self.assertIn("奢饰品", banned)
        self.assertIn("上司公司", banned)
        self.assertIn("证卷公司", banned)
        self.assertIn("变数箱", banned)
        self.assertIn("办公司", banned)
        self.assertNotIn("奢侈品", banned)
        self.assertNotIn("渡过难关", banned)
        self.assertNotIn("殊礼", banned)
        self.assertNotIn("罗辑", banned)
        self.assertNotIn("倒阁", banned)
        self.assertNotIn("悲恸欲绝", banned)
        self.assertNotIn("取指", banned)
        self.assertNotIn("按闹分配", banned)

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "tencent.dict.yaml").write_text("---\nname: tencent\n...\n奢饰品\t100\n奢侈品\t100\n", encoding="utf-8")
            (d / "others.dict.yaml").write_text("---\nname: others\n...\n剖腹产\tpao fu chan\n", encoding="utf-8")
            stats = clean_cn_dicts.clean_staged_dicts(d, banlist, corrector)
            self.assertEqual(stats["removed_tencent.dict.yaml"], 1)
            self.assertGreaterEqual(stats["redirects_added"], 8)
            t_out = (d / "tencent.dict.yaml").read_text(encoding="utf-8")
            self.assertNotIn("奢饰品", t_out)
            self.assertIn("奢侈品\t100", t_out)
            o_out = (d / "others.dict.yaml").read_text(encoding="utf-8")
            self.assertIn("奢侈品\tshe shi pin", o_out)
            # Idempotent re-run adds 0 duplicates
            stats2 = clean_cn_dicts.clean_staged_dicts(d, banlist, corrector)
            self.assertEqual(stats2["redirects_added"], 0)

    def test_personal_symbols_format(self) -> None:
        sym_path = RIME_CONFIG_DIR / "custom" / "personal_symbols.txt"
        lines = [l for l in sym_path.read_text(encoding="utf-8").splitlines() if l and not l.startswith("#")]
        self.assertGreaterEqual(len(lines), 10)
        for line in lines:
            parts = line.split("\t")
            self.assertGreaterEqual(len(parts), 2, f"Bad symbol line: {line!r}")
            self.assertTrue(parts[0] and parts[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
