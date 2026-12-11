#!/usr/bin/env python3
"""Personal gloss overrides (user_english_gloss.tsv) and locale independence of the Lua filter.

The override table must behave like TinyPY 2.1.4 (tinypy/rime-config/lua/english_hints.lua is
an unchanged copy of it): same file name and format, looked up before the built-in table, "-"
hides a gloss. The filter must also give byte-identical output in any C library locale.
"""

from __future__ import annotations

import locale
import struct
import sys
from pathlib import Path

import pytest
from lupa import lua54

TINYPY = Path(__file__).resolve().parents[1]
DATA = TINYPY / "rime-config" / "data"
OURS = TINYPY / "lua" / "english_hints.lua"
UPSTREAM = TINYPY / "rime-config" / "lua" / "english_hints.lua"
sys.path.insert(0, str(TINYPY / "tools"))

from build_gloss_buckets import build

USER_FILE = "user_english_gloss.tsv"
INDEX_FILE = "user_english_gloss.idx"

ZH_ROWS = [
    ("苹果", "ping guo", "n. apple", "apple"),
    ("花", "hua", "n. flower / v. spend", "flower / spend"),
    ("行", "xing", "v. walk", "walk"),
    ("行", "hang", "n. row", "row"),
    ("你好", "ni hao", "int. hello", "hello"),
    ("包子", "bao zi", "n. steamed bun", "steamed bun"),
]
EN_ROWS = [
    ("hello", "int. 你好", "你好"),
    ("apple", "n. 苹果", "苹果"),
    ("bun", "n. 小圆面包", "小圆面包"),
]

# (text, reading comment, typed preedit); reading "" marks an English candidate.
CANDIDATES = [
    ("苹果", "ping guo", "pingguo"),
    ("花", "hua", "hua"),
    ("行", "xing", "xing"),
    ("行", "hang", "hang"),
    ("你好", "ni hao", "nihao"),
    ("包子", "bao zi", "baozi"),
    ("hello", "", "hello"),
    ("Hello", "", "hello"),
    ("HELLO", "", "hello"),
    ("apple", "", "apple"),
    ("bun", "", "bun"),
]

OVERRIDES = (
    "# 个人释义：词<TAB>读音或 *<TAB>释义\n"
    "苹果\t*\tmy apple\n"
    "行\thang\tn. line / v. rank\n"
    "你好\t*\t-\n"
    "花\thua\tv. spend money\n"
    "en\tHello\tint. 哈喽\n"
    "EN\tapple\t\n"
    "包子\tbao zi\tNONE\n"
    "\n"
    "   \n"
    "bun\t*\n"
    "bun\ttoo\tmany\tcolumns\n"
    "\t*\tno word\n"
    "#en\tbun\tcommented out"
)
OVERRIDDEN = {
    "苹果": "my apple",
    "行/hang": "n. line / v. rank",
    "行/xing": "v. walk",
    "你好": "",
    "包子": "",
    "花": "v. spend money",
    "hello": "int. 哈喽",
    "Hello": "int. 哈喽",
    "HELLO": "int. 哈喽",
    "apple": "",
    "bun": "n. 小圆面包",
}

DRIVER = """
function(M, env, rows, show_pos, committed)
  local out = {}
  _G.yield = function(c) out[#out + 1] = c.comment or "" end
  env.engine = { context = {
    get_option = function(_, name) return name == "hide_english_pos" and not show_pos end,
    get_commit_text = function() return committed end,
  } }
  local cands = {}
  for i = 1, #rows do
    cands[i] = { text = rows[i][1], comment = rows[i][2], preedit = rows[i][3] }
  end
  local input = { iter = function()
    local i = 0
    return function() i = i + 1; return cands[i] end
  end }
  M.func(input, env)
  return out
end
"""


@pytest.fixture(scope="module")
def tables(tmp_path_factory):
    root = tmp_path_factory.mktemp("o1-tables")
    zh = root / "english_gloss.tsv"
    zh.write_text(
        "# RimeInput-English-v1\n" + "".join("\t".join(row) + "\n" for row in ZH_ROWS),
        encoding="utf-8",
    )
    en = root / "en_to_zh_gloss.tsv"
    en.write_text(
        "# TinyPY-EnToZh-v1\n" + "".join("\t".join(row) + "\n" for row in EN_ROWS),
        encoding="utf-8",
    )
    bucket = root / "english_gloss.bkt"
    build(zh, bucket, en_to_zh=en)
    # 2.1.4's single-table fallback keeps En->Zh rows in the same TSV as "en<TAB>word".
    legacy = root / "data" / "english_gloss.tsv"
    legacy.parent.mkdir()
    legacy.write_text(
        zh.read_text(encoding="utf-8")
        + "".join(f"en\t{word}\t{wp}\t{pl}\n" for word, wp, pl in EN_ROWS),
        encoding="utf-8",
    )
    return {"bucket": bucket, "legacy": legacy}


class Filter:
    """One english_hints.lua in its own Lua state, as librime-lua would run it."""

    def __init__(self, source: Path, tables: dict, user_dir: Path, shared_dir: Path | None = None):
        self.runtime = lua54.LuaRuntime(unpack_returned_tuples=True)
        api = {"get_user_data_dir": lambda: str(user_dir)}
        if shared_dir is not None:
            api["get_shared_data_dir"] = lambda: str(shared_dir)
        self.runtime.globals().rime_api = self.runtime.table_from(api)
        self.module = self.runtime.execute(source.read_text(encoding="utf-8"))
        settings = {
            "delimiter": " ",
            "strict_full_pinyin": False,
            "strict_single_char_full_pinyin": True,
            "enable_en_to_zh": True,
            "max_len": 36,
        }
        if source == UPSTREAM:
            settings.update(force_tsv=True, data_path=str(tables["legacy"]))
        else:
            settings["bucket_path"] = str(tables["bucket"])
        self.env = self.runtime.table_from(settings)
        self.driver = self.runtime.eval(DRIVER)

    def comments(self, show_pos=True, committed="", candidates=CANDIDATES) -> dict[str, str]:
        rows = self.runtime.table_from([self.runtime.table_from(list(c)) for c in candidates])
        out = self.driver(self.module, self.env, rows, show_pos, committed)
        result = {}
        for index, (text, reading, _) in enumerate(candidates, 1):
            key = f"{text}/{reading}" if text == "行" else text
            result[key] = out[index]
        return result


def write_user(folder: Path, text: str, newline: str = "\n") -> None:
    (folder / USER_FILE).write_bytes((text.replace("\n", newline) + newline).encode("utf-8"))


def test_override_wins_and_dash_hides(tables, tmp_path):
    write_user(tmp_path, OVERRIDES)
    assert Filter(OURS, tables, tmp_path).comments() == OVERRIDDEN


def test_part_of_speech_off_strips_override_prefix(tables, tmp_path):
    write_user(tmp_path, OVERRIDES)
    comments = Filter(OURS, tables, tmp_path).comments(show_pos=False)
    assert comments["行/hang"] == "line / rank"
    assert comments["花"] == "spend money"
    assert comments["hello"] == "哈喽"
    assert comments["苹果"] == "my apple"
    assert comments["行/xing"] == "walk"


def test_missing_file_and_comment_only_file_keep_builtin(tables, tmp_path):
    builtin = Filter(OURS, tables, tmp_path).comments()
    assert builtin["苹果"] == "n. apple" and builtin["hello"] == "int. 你好"
    assert builtin["包子"] == "n. steamed bun"
    write_user(tmp_path, "# nothing yet\n\n苹果\tonly two columns\n  \n")
    assert Filter(OURS, tables, tmp_path).comments() == builtin


def test_crlf_whitespace_and_last_line_wins(tables, tmp_path):
    write_user(
        tmp_path,
        "苹果\t*\tfirst\n  苹果 \t * \t  my apple  \n行\tHANG\tcolumn\nen\t hello \t 嗨 ",
        newline="\r\n",
    )
    comments = Filter(OURS, tables, tmp_path).comments()
    assert comments["苹果"] == "my apple"
    assert comments["行/hang"] == "column"
    assert comments["hello"] == "嗨"


def test_user_dir_before_shared_dir(tables, tmp_path):
    user_dir, shared_dir = tmp_path / "user", tmp_path / "shared"
    user_dir.mkdir()
    shared_dir.mkdir()
    write_user(shared_dir, "苹果\t*\tshared apple")
    assert Filter(OURS, tables, user_dir, shared_dir).comments()["苹果"] == "shared apple"
    write_user(user_dir, "苹果\t*\tuser apple")
    assert Filter(OURS, tables, user_dir, shared_dir).comments()["苹果"] == "user apple"


def test_edits_reach_a_running_keyboard(tables, tmp_path):
    lua = Filter(OURS, tables, tmp_path)
    assert lua.comments()["苹果"] == "n. apple"
    write_user(tmp_path, "苹果\t*\tmy apple")
    state = lua.module._user_gloss
    # Re-read at most once per second while typing; pretend a second has passed.
    state.checked = None
    assert lua.comments()["苹果"] == "my apple"
    (tmp_path / USER_FILE).unlink()
    state.checked = None
    assert lua.comments()["苹果"] == "n. apple"
    assert state.fh is None


def test_legacy_saved_glosses_keep_the_readable_prefix(tables, tmp_path):
    keyboard = Filter(OURS, tables, tmp_path)
    apple = "苹果\t*\tmy apple"
    others = [f"词{index}\t*\tgloss" for index in range(19_999)]
    at_entry_limit = "\n".join([apple, *others])
    duplicate = "苹果\t*\tlast apple"
    exact_bytes = apple + "\n#" + "x" * (1024 * 1024 - len(apple.encode()) - 3)
    for text, expected in [
        (at_entry_limit, "my apple"),
        (at_entry_limit + "\n" + duplicate, "last apple"),
        (at_entry_limit + "\nextra\t*\tx", "my apple"),
        (exact_bytes, "my apple"),
        (exact_bytes + "x" * 100, "my apple"),
        (apple, "my apple"),
    ]:
        write_user(tmp_path, text)
        keyboard.module._user_gloss.checked = None
        assert keyboard.comments()["苹果"] == expected


def test_flower_collocation_applies_like_upstream(tables, tmp_path):
    write_user(tmp_path, OVERRIDES)
    for source in (OURS, UPSTREAM):
        for show_pos, expected in ((True, "n. flower"), (False, "flower")):
            comments = Filter(source, tables, tmp_path).comments(show_pos, "一朵")
            assert comments["花"] == expected, (source.parent.name, show_pos)


@pytest.mark.parametrize(
    "content",
    [
        None,
        OVERRIDES,
        "苹果\tping guo\tmy apple\n苹果\t*\tany reading\n",
        "苹果\tping_guo\tunderscored\n行\t*\t-\nen\tBUN\tn. 面包\n",
        "苹果\t*\tNONE\nen\thello\t-\n",
        "﻿# BOM line is a comment\n苹果\t*\tafter bom\n",
    ],
    ids=["missing", "mixed", "reading-first", "underscore", "none-dash", "bom"],
)
@pytest.mark.parametrize("committed", ["", "一束"])
@pytest.mark.parametrize("show_pos", [True, False])
def test_upstream_parity(tables, tmp_path, content, committed, show_pos):
    if content is not None:
        write_user(tmp_path, content)
    ours = Filter(OURS, tables, tmp_path).comments(show_pos, committed)
    upstream = Filter(UPSTREAM, tables, tmp_path).comments(show_pos, committed)
    assert ours == upstream


def test_parse_matches_upstream_tables(tables, tmp_path):
    write_user(tmp_path, OVERRIDES + "\nen\tWorld\tn. 世界\n苹果\tPING  GUO\tspaced\n")
    ours = Filter(OURS, tables, tmp_path)
    upstream = Filter(UPSTREAM, tables, tmp_path)
    assert ours.comments() == upstream.comments()
    assert ours.module._user_gloss_zh("苹果", "ping guo") == ("spaced", True)
    assert ours.module._user_gloss_en("World") == ("n. 世界", True)


# ---------- locale independence over the full tables ----------

FULL_DRIVER = """
function(M, env, rows, show_pos)
  local out = {}
  _G.yield = function(c) out[#out + 1] = c.comment or "" end
  env.engine = { context = {
    get_option = function(_, name) return name == "hide_english_pos" and not show_pos end,
    get_commit_text = function() return "" end,
  } }
  local cands = {}
  for i = 1, #rows do
    cands[i] = { text = rows[i][1], comment = rows[i][2], preedit = rows[i][3] }
  end
  local input = { iter = function()
    local i = 0
    return function() i = i + 1; return cands[i] end
  end }
  M.func(input, env)
  return table.concat(out, "\\n")
end
"""

# The in-memory reference uses the 4301 key order with the 3801 size limits. Inject only
# its two lookup functions so both paths go through the same candidate filter and formatter.
IN_MEMORY_REFERENCE = r"""
return function(M, text)
  local zh, exact, aliases = {}, {}, {}
  local ws = "[ \t\r\n\f\v]+"
  local function lower(s)
    return (s:gsub("[A-Z]", function(c) return string.char(c:byte() + 32) end))
  end
  local function trim(s) return (s:gsub("^" .. ws, ""):gsub(ws .. "$", "")) end
  for line in text:gmatch("[^\n]+") do
    line = line:gsub("\r$", "")
    if line:sub(1, 1) ~= "#" then
      local a, b, c = line:match("^([^\t]+)\t([^\t]+)\t([^\t]*)$")
      if a then
        a, b, c = trim(a), trim(b), trim(c)
        if lower(a) == "en" and b ~= "" then
          exact[b], aliases[lower(b)] = c, c
        elseif a ~= "" and b ~= "" then
          zh[a .. "|" .. lower(b):gsub(ws, "_")] = c
        end
      end
    end
  end
  local function resolved(value)
    if value == nil then return nil, false end
    if value == "-" or value == "NONE" or value == "" then return nil, true end
    return value, true
  end
  local function zh_lookup(word, reading)
    return resolved(zh[word .. "|" .. reading:gsub(" ", "_")] or zh[word .. "|*"])
  end
  local function en_lookup(word)
    local lw = lower(word)
    return resolved(exact[word] or exact[lw] or aliases[lw])
  end
  local replaced = 0
  for i = 1, 100 do
    local name = debug.getupvalue(M.func, i)
    if not name then break end
    if name == "user_gloss_zh" or name == "user_gloss_en" then
      debug.setupvalue(M.func, i, name == "user_gloss_zh" and zh_lookup or en_lookup)
      replaced = replaced + 1
    end
  end
  assert(replaced == 2)
end
"""

# Locales whose ctype tables differ from "C" for bytes >= 0x80: macOS UTF-8 (0x85 and 0xA0
# are spaces), Windows-1252 (0xA0 is a space, 0xC0-0xFF are letters, tolower changes them).
OTHER_LOCALES = ("en_US.UTF-8", "C.UTF-8", "English_United States.1252", "en_US.ISO8859-1")


def full_rows():
    zh, en = [], []
    for line in (DATA / "english_gloss.tsv").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            word, reading, *_ = line.split("\t")
            zh.append((word, reading, reading.replace(" ", "")))
    for line in (DATA / "en_to_zh_gloss.tsv").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            word = line.split("\t")[0]
            en.append((word, "", word))
    return zh, en


def run_full(
    bucket: Path, zh, en, user_dir: Path, reference: bytes | None = None, *, require_index=False
) -> dict[str, bytes]:
    # Strings cross as latin-1 so a corrupted UTF-8 byte shows up instead of failing to decode.
    runtime = lua54.LuaRuntime(unpack_returned_tuples=True, encoding="latin-1")
    runtime.globals().rime_api = runtime.table_from({"get_user_data_dir": lambda: str(user_dir)})
    module = runtime.execute(OURS.read_bytes())
    if require_index:
        module._refresh_user_gloss(True)
        assert module._user_gloss.directory is not None
    if reference is not None:
        runtime.execute(IN_MEMORY_REFERENCE)(module, reference)
    driver = runtime.eval(FULL_DRIVER)
    env = runtime.table_from({"bucket_path": str(bucket), "delimiter": " ", "max_len": 36,
                              "strict_full_pinyin": False,
                              "strict_single_char_full_pinyin": True,
                              "enable_en_to_zh": True})
    results = {}
    for name, rows in (("zh", zh), ("en", en)):
        lua_rows = runtime.table_from(
            [runtime.table_from([value.encode("utf-8") for value in row]) for row in rows]
        )
        for show_pos in (True, False):
            text = driver(module, env, lua_rows, show_pos)
            results[f"{name}-pos{int(show_pos)}"] = text.encode("latin-1")
    module.fini(env)
    return results


def test_full_tables_identical_in_every_locale(tmp_path_factory):
    bucket = tmp_path_factory.mktemp("o1-full") / "english_gloss.bkt"
    build(DATA / "english_gloss.tsv", bucket, en_to_zh=DATA / "en_to_zh_gloss.tsv")
    user_dir = bucket.parent
    write_user(user_dir, OVERRIDES)
    zh, en = full_rows()
    previous = locale.setlocale(locale.LC_CTYPE)
    tested = []
    try:
        locale.setlocale(locale.LC_CTYPE, "C")
        reference = run_full(bucket, zh, en, user_dir)
        counts = {k: sum(1 for line in v.split(b"\n") if line) for k, v in reference.items()}
        assert counts["zh-pos1"] >= 115000 and counts["en-pos1"] >= 34000, counts
        for name in OTHER_LOCALES:
            try:
                actual_name = locale.setlocale(locale.LC_CTYPE, name)
            except locale.Error:
                continue
            actual = run_full(bucket, zh, en, user_dir)
            for key, value in reference.items():
                if actual[key] != value:
                    pairs = zip(value.split(b"\n"), actual[key].split(b"\n"))
                    diff = next((a, b) for a, b in pairs if a != b)
                    pytest.fail(f"{actual_name} {key}: {diff[0]!r} != {diff[1]!r}")
            tested.append(actual_name)
    finally:
        locale.setlocale(locale.LC_CTYPE, previous)
    print(f"identical to C locale in: {tested}")
    if not tested:
        pytest.skip("no non-C locale available")


def large_gloss_table():
    personal = [
        ("苹果", "ping_guo", "n. my apple / v. edit"),
        ("苹果", "*", "n. fallback"),
        ("行", "xing", "NONE"),
        ("行", "hang", "n. line"),
        ("你好", "*", "-"),
        ("包子", "*", ""),
        ("花", "*", "v. spend"),
        ("en", "hello", "int. 小写"),
        ("en", "Hello", "int. 大写"),
        ("en", "WOrld", "n. 世界"),
        ("en", "BU.N+", "n. 点心"),
        # These exact spellings share an FNV-1a value and still resolve separately.
        ("en", "gloss95d7dfe6c5d53059", "n. 第一个词"),
        ("en", "gloss82d12eb47a392c2e", "n. 第二个词"),
    ]
    zh = [(chr(0x4E00 + i), "shi", "shi") for i in range(10_000)]
    en = [(f"user{i}", "", "user") for i in range(20_000 - len(zh) - len(personal))]
    personal.extend((word, "shi", f"n. example {i} / v. test") for i, (word, _, _) in enumerate(zh))
    personal.extend(("en", word, f"n. 自定义词语{i}") for i, (word, _, _) in enumerate(en))
    assert len(personal) == 20_000
    raw = "".join("\t".join(row) + "\n" for row in personal).encode()
    assert 256 * 1024 < len(raw) < 1024 * 1024
    return raw, personal, zh, en


def write_index_fixture(folder, raw, personal):
    """Encode the wire format on hosts without Swift, independently of the Lua reader."""
    header = b"# TinyPY-Gloss-v1 00000000-0000-0000-0000-000000000001 0\n"
    entries, aliases = {}, {}
    for word, reading, gloss in personal:
        if word == "en":
            entries[("e" + reading).encode()] = gloss.encode()
            aliases[("e" + reading.lower()).encode()] = gloss.encode()
        else:
            entries[("z" + word + "|" + reading).encode()] = gloss.encode()

    def make_record(key, value):
        fingerprint = 2166136261
        for byte in key:
            fingerprint = ((fingerprint ^ byte) * 16777619) & 0xFFFFFFFF
        return fingerprint % 4096, fingerprint, key, value

    records = sorted(make_record(k, v) for k, v in (aliases | entries).items())
    starts = []
    index = 0
    for bucket in range(4097):
        while index < len(records) and records[index][0] < bucket:
            index += 1
        starts.append(index)
    descriptors = bytearray()
    payload = bytearray()
    start = len(header) + len(starts) * 4 + len(records) * 16
    for _, fingerprint, key, value in records:
        descriptors.extend(struct.pack("<4I", fingerprint, start + len(payload), len(key), len(value)))
        payload.extend(key + value)
    (folder / USER_FILE).write_bytes(header + raw)
    (folder / INDEX_FILE).write_bytes(header + struct.pack("<4097I", *starts) + descriptors + payload)


def assert_indexed_parity(folder, raw, zh, en):
    bucket = folder / "english_gloss.bkt"
    build(DATA / "english_gloss.tsv", bucket, en_to_zh=DATA / "en_to_zh_gloss.tsv")
    bundled_zh, bundled_en = full_rows()
    zh = bundled_zh + zh + [(w, r, pre) for w, r, pre in CANDIDATES if r]
    en = bundled_en + en + [(w, r, pre) for w, r, pre in CANDIDATES if not r]
    extra = ("WORLD", "bu.n+", "miss", "gloss95d7dfe6c5d53059", "gloss82d12eb47a392c2e")
    en += [(word, "", word) for word in extra]
    expected = run_full(bucket, zh, en, folder, reference=raw)
    actual = run_full(bucket, zh, en, folder, require_index=True)
    differences = 0
    for key, text in expected.items():
        want, got = text.split(b"\n"), actual[key].split(b"\n")
        differences += sum(a != b for a, b in zip(want, got, strict=True))
    print(f"{differences} differences across {2 * (len(zh) + len(en)):,} candidate lookups")
    assert differences == 0


def test_indexed_glosses_match_in_memory_over_all_tables(tmp_path):
    raw, personal, zh, en = large_gloss_table()
    write_index_fixture(tmp_path, raw, personal)
    assert_indexed_parity(tmp_path, raw, zh, en)


def test_index_generation_changes_and_mismatches(tables, tmp_path):
    raw = "苹果\t*\tn. first\n".encode()
    write_index_fixture(tmp_path, raw, [("苹果", "*", "n. first")])
    keyboard = Filter(OURS, tables, tmp_path)
    state = keyboard.module._user_gloss
    assert keyboard.comments()["苹果"] == "n. first"
    assert state.directory is not None

    source = tmp_path / USER_FILE
    index = tmp_path / INDEX_FILE
    header = source.read_bytes().split(b"\n", 1)[0] + b"\n"
    changed = header.replace(b"000001 0", b"000002 0")
    staged_index = tmp_path / "next.idx"
    staged_index.write_bytes(
        index.read_bytes().replace(header, changed, 1).replace(b"n. first", b"n. fresh", 1)
    )
    # On Windows, close the old index before replacing its name.
    keyboard.module.fini(keyboard.env)
    staged_index.replace(index)
    assert keyboard.comments()["苹果"] == "n. first"
    assert state.directory is None  # Interrupted write: keep using the committed TSV.

    source.write_bytes(changed + raw.replace(b"n. first", b"n. fresh"))
    state.checked = None
    assert keyboard.comments()["苹果"] == "n. fresh"
    assert state.directory is not None
    for i in range(200):
        assert keyboard.module._user_gloss_en(f"miss{i}") == (None, False)
    assert state.hot_n == 64


def test_index_formats_a_single_gloss_at_the_byte_limit(tables, tmp_path):
    overhead = len("苹果\t*\tn. startend\n".encode())
    gloss = "n. start" + " " * (1024 * 1024 - overhead) + "end"
    raw = f"苹果\t*\t{gloss}\n".encode()
    assert len(raw) == 1024 * 1024
    write_index_fixture(tmp_path, raw, [("苹果", "*", gloss)])
    keyboard = Filter(OURS, tables, tmp_path)
    row = [("苹果", "ping guo", "pingguo")]
    assert keyboard.comments(candidates=row)["苹果"] == "n. start end"
    assert keyboard.comments(show_pos=False, candidates=row)["苹果"] == "start end"
    assert keyboard.module._user_gloss.directory is not None


def test_locale_sensitive_classes_are_gone():
    import re

    for path in (TINYPY / "lua").glob("*.lua"):
        code = "\n".join(
            line.split("--", 1)[0] for line in path.read_text(encoding="utf-8").splitlines()
        )
        assert not re.search(r"%[aAcCdDgGlLpPsSuUwWxX]", code), path.name
        assert not re.search(r"(:|string\.)(lower|upper)\(", code), path.name


@pytest.mark.parametrize(
    "lines",
    [
        ["en	hello	int. new", "en	Hello	int. old"],
        ["en	Hello	int. old", "en	hello	int. new"],
    ],
)
def test_case_variants_do_not_override_each_other(tables, tmp_path, lines):
    # Gate round 5 M3: the editor writes the newest row first, and 2.1.4's single table let
    # the older "Hello" row's lowercase alias replace the newer exact "hello" row.
    write_user(tmp_path, chr(10).join(lines) + chr(10))
    f = Filter(OURS, tables, tmp_path)
    f.comments()
    state = f.module
    assert state._user_gloss_en("hello")[0] == "int. new"
    assert state._user_gloss_en("Hello")[0] == "int. old"
    assert state._user_gloss_en("HELLO")[0] == "int. new"
