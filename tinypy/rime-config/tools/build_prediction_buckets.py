#!/usr/bin/env python3
"""Build read-only hash-bucket tables for first-row completions and next-word prediction.

Both tables use the same byte-offset hash-bucket layout as build_gloss_buckets.py:
    line 1   "# TinyPY-<Kind>-bkt-v1 <buckets>\n"
    index    (<buckets> + 1) lines of 10-digit absolute byte offsets + "\n"
    data     bucket i spans [offset[i], offset[i+1]); starts with "\n" followed by
             "key\tpayload\n" lines.

Built purely from data already in the pack: cn_dicts/{8105,base,ext,tinypy_everyday}.dict.yaml
and (when present) the Wanxiang octagram .gram model.
"""
from __future__ import annotations

import math
import mmap
import re
import struct
from collections import defaultdict
from pathlib import Path
from typing import Self

BUCKETS = 4096
OFFSET_WIDTH = 10
FIRST_ROW_MAGIC = b"# TinyPY-FirstRow-bkt-v1 "
NEXT_WORD_MAGIC = b"# TinyPY-NextWord-bkt-v1 "

# 1-char function / modal / aspect / structural / locative tails dropped from first_row.bkt
# (next_word.bkt still predicts particles/continuations after a word is committed).
DROP_1CHAR_TAILS = set(
    "的地得了着过吗呢吧啊呀哦嘛啦咧呗么哇咯喽呐罢"
    "之与和为中时在而其亦于则即并乃"
    "把被给让对向从是也都就还又才却很太最更不没"
    "里内外上下前后旁边"
)
# 1-char pronouns: keep only in high-weight curated base entries (e.g. 喜欢你).
PRONOUN_1CHAR_TAILS = set("我你他她它")
# 1-char predicate/directional complements: drop in ext and low-weight base (e.g. 吃饭去, 书包放).
WEAK_PREDICATE_1CHAR_TAILS = set(
    "来去说到看有会做打走跑吃喝穿买用想叫给问拿放开早晚快慢大小高低多少长短"
)
# 2-char suffix head/tail chars marking clauses, negation, pronouns, particles, or locatives.
# Excludes '地' from head chars so bound compounds like 下载地址 / 卫生间地砖 stay intact.
CLAUSE_HEAD_CHARS = set(
    "的得了着过吗呢吧啊呀不没别莫很太最更都也就还又才却已刚正在把被给让对向从是我你他她它"
)
PARTICLE_TAIL_CHARS = set("了吗呢吧啊呀哦嘛啦咧呗么哇咯喽着过的地得里")
# 2-char place, temporal, clause, discourse, generic-verb, and broad-category collocation tails.
DROP_2CHAR_TAILS = {
    # Place / locative / spatial postpositions
    "里面", "外面", "上面", "下面", "前面", "后面", "旁边", "附近", "中间",
    "底下", "背后", "脚下", "身边", "眼前", "手边", "地方", "地区", "地点",
    "位置", "周围", "四周", "角落", "这里", "那里", "哪里", "这儿", "那儿",
    "哪儿", "方面", "内部", "外部", "顶部", "底部",
    # Temporal / clause / discourse / quantifier / interrogative
    "时候", "之前", "之后", "以后", "以前", "以来", "之间", "之内", "之外",
    "之上", "之下", "之中", "什么", "怎么", "怎样", "哪个", "哪些", "一个",
    "一下", "一点", "一些", "一起", "一样", "一般", "一种", "一声", "可以",
    "可能", "应该", "需要", "必须", "能够", "愿意", "已经", "如果", "因为",
    "所以", "但是", "虽然", "或者", "还是", "只是", "就是", "不是", "没有",
    # Generic predicate / verb tails after nouns or clauses
    "使用", "学习", "行动", "调整", "感觉", "要求", "检查", "开始", "继续",
    "结束", "完成", "进行", "发生", "出现", "存在", "知道", "觉得", "认为",
    "希望", "想要", "喜欢", "讨厌", "害怕", "担心", "滑落", "出行", "过来",
    "过去", "下来", "下去", "起来", "出来", "进去", "回去", "上去", "上来",
    "收藏", "睡觉", "上传", "暴扣", "防噎", "惊魂",
    # Broad non-bound abstract / category tails (loose 2+2 collocations)
    "市场", "行业", "系列", "色系", "模式", "程度", "速度", "关系", "环境",
    "类别", "大小", "语言", "情况", "问题", "原因", "结果", "意义", "作用",
    "特点", "优势", "缺点", "现状", "趋势", "前景", "背景",
}

# Classical/literary particles avoided as standalone next-word suggestions
BANNED_NEXT_1CHAR = set("之与亦而其于则即并乃曰焉乎哉兮")

# Sentence-final modal particles do not start normal 1-char -> next-word chains
# (e.g. "你好" -> "吗" should not chain to "吗啡").
SENTENCE_FINAL_PARTICLES = set("吗呢吧啊呀哦嘛啦咧呗了的")


def load_blocklist(path: Path | None = None) -> tuple[str, ...]:
    """Pieces of text that must never be offered unasked (see suggestion_blocklist.txt)."""
    path = path or Path(__file__).with_name("suggestion_blocklist.txt")
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return tuple(line for line in lines if line and not line.startswith("#"))


def is_blocked(text: str, blocked: tuple[str, ...]) -> bool:
    return any(piece in text for piece in blocked)


# These fragments can be harmless inside a compound (性能, 操作), but read
# differently when displayed alone. Family subjects also change neutral verbs.
STANDALONE = frozenset("性操干草奶阴精滚猪狗鬼臭贼穷肥痴毒鸡")
FAMILY = ("爸", "妈", "爹", "娘", "爷", "奶", "婆", "公", "父亲", "母亲", "全家", "孩子")
FAMILY_LOSS = ("走了", "没了", "不在了", "不行了", "离开了", "出事", "完了", "倒了")


def blocked_context(key: str, suffix: str) -> bool:
    return suffix in STANDALONE or (key.endswith(FAMILY) and suffix.startswith(FAMILY_LOSS))


GRAM_CAP = {2: 13.80, 3: 16.05, 4: 18.42, 5: 22.33}


def bucket_of(key: bytes, buckets: int = BUCKETS) -> int:
    h = 0
    for b in key:
        h = (h * 31 + b) % 65521
    return h % buckets


def is_cjk_word(text: str) -> bool:
    return bool(text) and all("\u4e00" <= ch <= "\u9fff" for ch in text)


def gram_encode(text: str) -> bytes:
    """Encode UTF-8 text into librime-octagram's compact double-array key bytes."""
    out = bytearray()
    for ch in text:
        u = ord(ch)
        if 0x4000 <= u < 0xA000:
            if (u & 0xFF) == 0:
                out.append(0xE1)
                out.append(((u >> 8) + 0x40) & 0xFF)
            else:
                out.append(((u >> 8) + 0x40) & 0xFF)
                out.append(u & 0xFF)
        elif u < 0x80:
            out.append(0xE0 if u == 0 else u)
        else:
            bits = 32
            tmp = u
            while bits > 0 and (tmp & 0xFE000000) == 0:
                bits -= 7
                tmp = (tmp << 7) & 0xFFFFFFFF
            count = (bits + 6) // 7
            out.append(0xE0 | count)
            while count > 0:
                count -= 1
                out.append(((tmp >> 25) & 0x7F) | 0x80)
                tmp = (tmp << 7) & 0xFFFFFFFF
    return bytes(out)


class GramReader:
    """Read-only mmap reader for librime-octagram .gram (Rime::Grammar/1.0)."""

    def __init__(self, path: Path) -> None:
        self._fh = path.open("rb")
        self._mm = mmap.mmap(self._fh.fileno(), 0, access=mmap.ACCESS_READ)
        header = self._mm[0:32].split(b"\x00", 1)[0]
        if not header.startswith(b"Rime::Grammar/"):
            self.close()
            raise ValueError(f"unsupported grammar file header: {header!r}")
        _, self._da_size, da_rel = struct.unpack_from("<IIi", self._mm, 32)
        self._da_off = 40 + da_rel

    def close(self) -> None:
        self._mm.close()
        self._fh.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def lookup(self, text: str) -> float | None:
        mm = self._mm
        da_off = self._da_off
        da_size = self._da_size
        pos = 0
        unit = struct.unpack_from("<I", mm, da_off)[0]
        for b in gram_encode(text):
            off = (unit >> 10) << ((unit & (1 << 9)) >> 6)
            pos = pos ^ off ^ b
            if pos >= da_size:
                return None
            unit = struct.unpack_from("<I", mm, da_off + pos * 4)[0]
            if (unit & 0x800000FF) != b:
                return None
        if not ((unit >> 8) & 1):
            return None
        off = (unit >> 10) << ((unit & (1 << 9)) >> 6)
        leaf_pos = pos ^ off
        if leaf_pos >= da_size:
            return None
        leaf = struct.unpack_from("<I", mm, da_off + leaf_pos * 4)[0]
        return (leaf & 0x7FFFFFFF) / 10000.0


def _write_buckets(
    out: Path,
    magic: bytes,
    entries: list[tuple[bytes, bytes]],
    buckets: int = BUCKETS,
) -> dict[str, int]:
    rows: list[list[bytes]] = [[] for _ in range(buckets)]
    for key, payload in entries:
        rows[bucket_of(key, buckets)].append(key + b"\t" + payload + b"\n")

    head = magic + str(buckets).encode() + b"\n"
    index_len = (buckets + 1) * (OFFSET_WIDTH + 1)
    pos = len(head) + index_len
    offsets: list[int] = []
    blobs: list[bytes] = []
    for bkt in rows:
        offsets.append(pos)
        blob = b"\n" + b"".join(bkt)
        blobs.append(blob)
        pos += len(blob)
    offsets.append(pos)

    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("wb") as fh:
        fh.write(head)
        for off in offsets:
            fh.write(f"{off:0{OFFSET_WIDTH}d}\n".encode())
        for blob in blobs:
            fh.write(blob)

    sizes = [len(b) for b in blobs]
    return {
        "keys": len(entries),
        "buckets": buckets,
        "bytes": pos,
        "max_bucket_bytes": max(sizes) if sizes else 0,
        "avg_bucket_bytes": round(sum(sizes) / buckets) if buckets else 0,
    }


def _iter_dict_rows(path: Path):
    if not path.is_file():
        return
    in_body = False
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            if not in_body:
                if line.strip() == "...":
                    in_body = True
                continue
            if not line or line[0] == "#" or "\t" not in line:
                continue
            parts = line.rstrip("\r\n").split("\t")
            if parts and parts[0]:
                yield parts


def build_all(
    cn_dicts: Path,
    first_row_out: Path,
    next_word_out: Path,
    *,
    grammar_model: Path | None = None,
    buckets: int = BUCKETS,
) -> dict[str, dict[str, int]]:
    """Build both first_row.bkt and next_word.bkt in one pass over cn_dicts."""
    # Compile once for the full dictionary pass. Check the visible fragment
    # separately from the compound, before ranking so safe alternatives move up.
    match = re.compile("|".join(map(re.escape, load_blocklist()))).search

    def excluded(key: str, suffix: str) -> bool:
        return blocked_context(key, suffix) or bool(match(suffix) or match(key + suffix))

    char_w: dict[str, int] = {}
    for parts in _iter_dict_rows(cn_dicts / "8105.dict.yaml"):
        if len(parts) >= 3 and len(parts[0]) == 1 and parts[2].isdigit():
            wt = int(parts[2])
            if wt > char_w.get(parts[0], 0):
                char_w[parts[0]] = wt

    base_w: dict[str, int] = {}
    # word -> (max_base_weight, pinyin, from_base)
    longer_cands: dict[str, tuple[int, str, bool]] = {}
    ext_words: set[str] = set()

    for fname, is_base in (("base.dict.yaml", True), ("ext.dict.yaml", False)):
        for parts in _iter_dict_rows(cn_dicts / fname):
            word = parts[0]
            length = len(word)
            if length < 2 or length > 5 or not is_cjk_word(word):
                continue
            py = parts[1].strip() if len(parts) >= 2 else ""
            syls = py.split(" ") if py else []
            has_py = len(syls) == length
            wt = int(parts[2]) if is_base and len(parts) >= 3 and parts[2].isdigit() else 0
            if is_base:
                if wt > base_w.get(word, -1):
                    base_w[word] = wt
            elif length <= 4 and word not in base_w:
                ext_words.add(word)
            if length >= 3 and has_py:
                old = longer_cands.get(word)
                if old is None or (is_base and wt > old[0]):
                    longer_cands[word] = (
                        wt if is_base else 0,
                        py,
                        is_base or (old[2] if old else False),
                    )

    everyday_words: list[str] = []
    for parts in _iter_dict_rows(cn_dicts / "tinypy_everyday.dict.yaml"):
        word = parts[0]
        if not is_cjk_word(word):
            continue
        everyday_words.append(word)
        length = len(word)
        if 3 <= length <= 5 and len(parts) >= 2:
            py = parts[1].strip()
            if len(py.split(" ")) == length:
                wt = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 20000
                old = longer_cands.get(word)
                if old is None or not old[2] or wt > old[0]:
                    longer_cands[word] = (max(wt, 20000), py, True)

    # Track 3-char heads from ext so 4-char ext compounds can index under them
    head_w: dict[str, int] = {w: wt for w, wt in base_w.items() if len(w) in (2, 3)}
    for w in ext_words:
        if len(w) == 3 and w not in head_w:
            head_w[w] = 100

    gram = GramReader(grammar_model) if grammar_model and grammar_model.is_file() else None
    gram_cache: dict[str, float | None] = {}

    def lookup_gram(word: str) -> float | None:
        if gram is None:
            return None
        if word not in gram_cache:
            gram_cache[word] = gram.lookup(word)
        return gram_cache[word]

    try:
        # 1. Score longer-word completions for first_row.bkt
        by_prefix: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
        for word, (wt, py, from_base) in longer_cands.items():
            length = len(word)
            pref_lens: list[int] = []
            if (
                length in (3, 4)
                and head_w.get(word[:2], 0) >= 800
                and not (length == 4 and word[:2] == word[2:])
            ):
                pref_lens.append(2)
            if length in (4, 5) and head_w.get(word[:3], 0) >= 100:
                pref_lens.append(3)
            if not pref_lens:
                continue
            if from_base and wt < 100:
                continue

            g = lookup_gram(word)
            cap = GRAM_CAP[length]
            if from_base:
                if g is not None:
                    g_eff = min(g, cap)
                    if g_eff >= cap - 0.15:
                        eff_w = max(int(wt * 1.8), 22000 + min(wt, 3000))
                    elif g_eff >= cap - 0.5:
                        eff_w = max(wt, 8000)
                    elif g_eff < cap - 2.5:
                        eff_w = int(wt * 0.4)
                    else:
                        eff_w = wt
                elif gram is not None:
                    eff_w = int(wt * 0.55) if wt >= 2000 else int(wt * 0.25)
                else:
                    eff_w = wt
            else:
                if g is None:
                    if gram is None:
                        eff_w = 1800
                    elif length == 4 and 3 in pref_lens:
                        eff_w = 600
                    else:
                        continue
                else:
                    g_eff = min(g, cap)
                    is_ext_two_char_suf = (length == 4 and 2 in pref_lens) or length == 5
                    if is_ext_two_char_suf:
                        # Non-base 2+2 / 3+2 entries are mostly loose scraped bigrams; keep only
                        # strongly bound terms.
                        if g_eff < cap - 0.15:
                            pref_lens = [pl for pl in pref_lens if length - pl == 1]
                            if not pref_lens:
                                continue
                            eff_w = 7000 if g_eff >= cap - 0.5 else 2200
                        else:
                            eff_w = 14000
                    else:
                        if g_eff >= cap - 0.15:
                            eff_w = 22000
                        elif g_eff >= cap - 0.5:
                            eff_w = 7000
                        elif g_eff >= cap - 2.6:
                            eff_w = 2200
                        else:
                            continue

            syls = py.split(" ")
            for pl in pref_lens:
                suf = word[pl:]
                if excluded(word[:pl], suf):
                    continue
                if len(suf) == 1:
                    if suf in DROP_1CHAR_TAILS:
                        continue
                    if suf in PRONOUN_1CHAR_TAILS and (not from_base or wt < 30000):
                        continue
                    if suf in WEAK_PREDICATE_1CHAR_TAILS and (not from_base or wt < 5000):
                        continue
                else:
                    if suf[0] in CLAUSE_HEAD_CHARS or suf[-1] in PARTICLE_TAIL_CHARS:
                        continue
                    if suf in DROP_2CHAR_TAILS:
                        continue
                    if not from_base and len(suf) == 2 and suf.endswith("面"):
                        continue

                score = eff_w
                if not from_base and len(suf) == 1:
                    sw = char_w.get(suf, 0)
                    if sw > 0:
                        excess = max(0.0, math.log10(sw + 10) - 4.5)
                        score += int(excess * 1500)
                if length == 5:
                    score = int(score * 0.65)
                if score < 400:
                    continue
                by_prefix[word[:pl]].append((score, suf, " ".join(syls[pl:])))

        first_row_entries: list[tuple[bytes, bytes]] = []
        for pref, items in by_prefix.items():
            items.sort(key=lambda x: (-x[0], len(x[1]), x[1]))
            top = items[:5]
            if top[0][0] < (500 if len(pref) == 3 else 1200):
                continue
            payload = "\t".join(f"{suf}|{spy}|{sc}" for sc, suf, spy in top)
            first_row_entries.append((pref.encode("utf-8"), payload.encode("utf-8")))

        # 2. Build next-word prediction transitions for next_word.bkt
        transitions: dict[str, dict[str, int]] = defaultdict(dict)

        def add_trans(key: str, nxt: str, score: int) -> None:
            if score <= 0 or not nxt or key == nxt or excluded(key, nxt):
                return
            if len(key) >= 2 and nxt == key[-1]:
                return
            if len(nxt) == 1 and nxt in BANNED_NEXT_1CHAR:
                return
            cur = transitions[key].get(nxt, 0)
            if score > cur:
                transitions[key][nxt] = score

        for word, wt in base_w.items():
            length = len(word)
            if length == 2:
                if wt >= 3000 and char_w.get(word[0], 0) >= 10000:
                    add_trans(word[0], word[1], wt)
            elif length == 3:
                if wt < 300:
                    continue
                g = lookup_gram(word)
                cap = GRAM_CAP[3]
                if g is not None:
                    g_eff = min(g, cap)
                    if g_eff >= cap - 0.30:
                        eff = max(int(wt * 1.5), 24000)
                    elif g_eff >= cap - 0.60:
                        eff = max(wt, 7000)
                    else:
                        eff = wt
                elif gram is not None:
                    eff = int(wt * 0.5) if wt >= 2000 else int(wt * 0.25)
                else:
                    eff = wt
                if base_w.get(word[:2], 0) >= 1000:
                    add_trans(word[:2], word[2], eff)
                if (
                    wt >= 8000
                    and base_w.get(word[1:], 0) >= 5000
                    and char_w.get(word[0], 0) >= 50000
                ):
                    add_trans(word[0], word[1:], int(eff * 0.75))
            elif length == 4:
                if wt < 200:
                    continue
                g = lookup_gram(word)
                cap = GRAM_CAP[4]
                if g is not None:
                    g_eff = min(g, cap)
                    if g_eff >= cap - 0.15:
                        eff = max(int(wt * 1.6), 24000)
                    elif g_eff >= cap - 0.50:
                        eff = max(wt, 7000)
                    else:
                        eff = wt
                elif gram is not None:
                    eff = int(wt * 0.5) if wt >= 2000 else int(wt * 0.25)
                else:
                    eff = wt
                if base_w.get(word[:2], 0) >= 1000 and base_w.get(word[2:], 0) >= 1000:
                    add_trans(word[:2], word[2:], eff)
                if base_w.get(word[:3], 0) >= 500:
                    add_trans(word[:3], word[3], eff)

        for word in ext_words:
            length = len(word)
            if length not in (3, 4):
                continue
            g = lookup_gram(word)
            if g is None:
                if gram is not None:
                    continue
                eff = 2000
            else:
                cap = GRAM_CAP[length]
                g_eff = min(g, cap)
                if g_eff < cap - 0.6:
                    continue
                eff = 22000 if g_eff >= cap - 0.15 else 9000
            if length == 3 and base_w.get(word[:2], 0) >= 1000:
                sw = char_w.get(word[2], 0)
                if sw >= 20000:
                    bonus = int(max(0.0, math.log10(sw + 10) - 4.0) * 3000)
                    add_trans(word[:2], word[2], eff + bonus)
            elif (
                length == 4
                and base_w.get(word[:2], 0) >= 1000
                and base_w.get(word[2:], 0) >= 2000
            ):
                sw = base_w.get(word[2:], 0)
                bonus = int(max(0.0, math.log10(sw + 10) - 4.0) * 4500)
                add_trans(word[:2], word[2:], eff + bonus)

        for word in everyday_words:
            if len(word) == 3 and base_w.get(word[:2], 0) >= 500:
                add_trans(word[:2], word[2], 40000)
            elif (
                len(word) == 4
                and base_w.get(word[:2], 0) >= 500
                and base_w.get(word[2:], 0) >= 500
            ):
                add_trans(word[:2], word[2:], 40000)

        next_word_entries: list[tuple[bytes, bytes]] = []
        for key, nxt_map in transitions.items():
            if len(key) == 1 and (
                char_w.get(key, 0) < 30000 or key in SENTENCE_FINAL_PARTICLES
            ):
                continue
            if len(key) in (2, 3) and base_w.get(key, 0) < 2000:
                continue
            items = sorted(nxt_map.items(), key=lambda kv: (-kv[1], len(kv[0]), kv[0]))[:5]
            if not items or items[0][1] < 1500:
                continue
            next_word_entries.append(
                (key.encode("utf-8"), "\t".join(w for w, _ in items).encode("utf-8"))
            )
    finally:
        if gram is not None:
            gram.close()

    return {
        "first_row": _write_buckets(first_row_out, FIRST_ROW_MAGIC, first_row_entries, buckets),
        "next_word": _write_buckets(next_word_out, NEXT_WORD_MAGIC, next_word_entries, buckets),
    }
