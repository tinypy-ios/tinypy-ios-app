#!/usr/bin/env python3
"""Write the custom keyboard file for 仓输入法 (Hamster): an iPhone-style 26-key layout
plus iPhone-style number and symbol pages, with TinyPY's delete-word actions.

Import in 仓: 键盘设置 -> 键盘布局 -> "+" and pick this file (top-level node `keyboards`).
Syntax follows https://ihsiao.com/apps/hamster/docs/guides/custom_keyboard/ (read 2026-11-30).

Delete-word actions (handled by lua/phrase_blacklist_processor.lua in the pack):
    swipe up on backspace      -> Control+Shift+Delete  (delete the highlighted, i.e. first, candidate)
    long-press the 123 key     -> Control+Alt+1..5      (delete the Nth candidate on the page)
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

MAIN, NUM, SYM = "TinyPY", "TinyPY数字", "TinyPY符号"


def ch(c, **kw):
    return {"action": {"character": {"char": c}}, **kw}


def margin(c):
    return {"action": {"characterMargin": {"char": c}}, "width": "available"}


def sym(c, **kw):
    return {"action": {"symbol": {"char": c}}, "label": c, **kw}


def send(keys):
    return {"shortcutCommand": {"sendKeys": {"keys": keys}}}


def to(name, label, width):
    return {"action": {"keyboardType": name}, "label": label, "width": {"percentage": width}}


def backspace(with_delete_word: bool):
    k = {"action": "backspace", "width": {"percentage": 0.13}}
    if with_delete_word:
        k["swipe"] = [{"direction": "up", "action": send("Control+Shift+Delete"), "label": "删词",
                       "display": False, "processByRIME": True}]
    return k


def bottom(left_key, comma_period: bool):
    row = [left_key]
    if comma_period:
        row.append(ch(",", label="，", width={"percentage": 0.1}))
    else:
        row.append({"action": {"shortcutCommand": "#中英切换"}, "label": "中/英", "width": {"percentage": 0.125}})
    row.append({"action": "space", "width": "available", "label": {"loadingText": "TinyPY", "text": "空格"}})
    if comma_period:
        row.append(ch(".", label="。", width={"percentage": 0.1}))
    row.append({"action": "enter", "width": {"percentage": 0.25 if not comma_period else 0.22}})
    return row


def main_keyboard(name: str, primary: bool, comma_period: bool):
    k123 = to(NUM, "123", 0.125)
    k123["callout"] = [{"action": send(f"Control+Alt+{i}"), "label": f"删{i}"} for i in range(1, 6)]
    return {
        "name": name,
        "isPrimary": primary,
        "rows": [
            {"keys": [ch(c) for c in "qwertyuiop"]},
            {"keys": [margin("a")] + [ch(c) for c in "asdfghjkl"] + [margin("l")]},
            {"keys": [{"action": "shift", "width": {"percentage": 0.13}}, margin("z")]
                     + [ch(c) for c in "zxcvbnm"] + [margin("m"), backspace(True)]},
            {"keys": bottom(k123, comma_period)},
        ],
    }


def page(name, row1, row2, row3, switch_to, switch_label, back_to):
    return {
        "name": name,
        "rows": [
            {"keys": [sym(c) for c in row1]},
            {"keys": [sym(c) for c in row2]},
            {"keys": [to(switch_to, switch_label, 0.13)] + [sym(c, width="available") for c in row3] + [backspace(False)]},
            {"keys": [to(back_to, "拼音", 0.25),
                      {"action": "space", "width": "available", "label": {"text": "空格"}},
                      {"action": "enter", "width": {"percentage": 0.25}}]},
        ],
    }


def build() -> dict:
    return {"keyboards": [
        main_keyboard(MAIN, True, comma_period=False),
        page(NUM, "1234567890", ["-", "/", "：", "；", "（", "）", "¥", "@", "“", "”"],
             ["。", "，", "、", "？", "！", "."], SYM, "#+=", MAIN),
        page(SYM, ["【", "】", "｛", "｝", "#", "%", "^", "*", "+", "="],
             ["_", "—", "\\", "｜", "～", "《", "》", "$", "&", "·"],
             ["…", "，", "、", "？", "！", "’"], NUM, "123", MAIN),
        main_keyboard("TinyPY安卓习惯", False, comma_period=True),
    ]}


if __name__ == "__main__":
    out = Path(sys.argv[1])
    doc = build()
    text = ("# TinyPY 键盘布局（仓输入法自定义键盘）\n"
            "# 导入：键盘设置 -> 键盘布局 -> + 。退格键上划 = 删除首个候选词；长按 123 = 删除第 1-5 个候选词。\n"
            + yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, default_flow_style=False, width=120))
    out.write_text(text, encoding="utf-8", newline="\n")
    back = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert back == doc
    for kb in back["keyboards"]:
        print(kb["name"], [len(r["keys"]) for r in kb["rows"]])
