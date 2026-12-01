#!/usr/bin/env python3
"""Drive the real RIME engine (official librime rime.dll) against a deployed copy of
the config pack: deploy, type pinyin, read candidates and their comments, delete a
phrase, and report the process memory before and after the gloss filter is used.

usage: rime_engine_test.py <rime.dll> <user_dir (a copy of the pack)> [--label NAME]
The user_dir is modified (build/, userdb, deleted_phrases.tsv), so pass a scratch copy.
"""
from __future__ import annotations

import ctypes as C
import json
import os
import sys
import time
from pathlib import Path

BELOW_NORMAL = 0x00004000


class Traits(C.Structure):
    _fields_ = [("data_size", C.c_int), ("shared_data_dir", C.c_char_p), ("user_data_dir", C.c_char_p),
                ("distribution_name", C.c_char_p), ("distribution_code_name", C.c_char_p),
                ("distribution_version", C.c_char_p), ("app_name", C.c_char_p),
                ("modules", C.POINTER(C.c_char_p)), ("min_log_level", C.c_int), ("log_dir", C.c_char_p),
                ("prebuilt_data_dir", C.c_char_p), ("staging_dir", C.c_char_p)]


class Composition(C.Structure):
    _fields_ = [("length", C.c_int), ("cursor_pos", C.c_int), ("sel_start", C.c_int), ("sel_end", C.c_int),
                ("preedit", C.c_char_p)]


class Candidate(C.Structure):
    _fields_ = [("text", C.c_char_p), ("comment", C.c_char_p), ("reserved", C.c_void_p)]


class Menu(C.Structure):
    _fields_ = [("page_size", C.c_int), ("page_no", C.c_int), ("is_last_page", C.c_int),
                ("highlighted_candidate_index", C.c_int), ("num_candidates", C.c_int),
                ("candidates", C.POINTER(Candidate)), ("select_keys", C.c_char_p)]


class Context(C.Structure):
    _fields_ = [("data_size", C.c_int), ("composition", Composition), ("menu", Menu),
                ("commit_text_preview", C.c_char_p), ("select_labels", C.POINTER(C.c_char_p))]


class Commit(C.Structure):
    _fields_ = [("data_size", C.c_int), ("text", C.c_char_p)]


class PMC(C.Structure):
    _fields_ = [("cb", C.c_ulong), ("PageFaultCount", C.c_ulong), ("PeakWorkingSetSize", C.c_size_t),
                ("WorkingSetSize", C.c_size_t), ("QuotaPeakPagedPoolUsage", C.c_size_t),
                ("QuotaPagedPoolUsage", C.c_size_t), ("QuotaPeakNonPagedPoolUsage", C.c_size_t),
                ("QuotaNonPagedPoolUsage", C.c_size_t), ("PagefileUsage", C.c_size_t),
                ("PeakPagefileUsage", C.c_size_t), ("PrivateUsage", C.c_size_t)]


def private_mb() -> float:
    k32 = C.windll.kernel32
    k32.GetCurrentProcess.restype = C.c_void_p
    pmc = PMC()
    pmc.cb = C.sizeof(PMC)
    C.windll.psapi.GetProcessMemoryInfo(C.c_void_p(k32.GetCurrentProcess()), C.byref(pmc), pmc.cb)
    return pmc.PrivateUsage / 2**20


def init_size(obj):
    obj.data_size = C.sizeof(obj) - C.sizeof(C.c_int)


class Engine:
    def __init__(self, dll: Path, user_dir: Path):
        os.add_dll_directory(str(dll.parent))
        self.r = C.CDLL(str(dll))
        r = self.r
        r.RimeCreateSession.restype = C.c_size_t
        for fn in ("RimeSimulateKeySequence", "RimeGetContext", "RimeFreeContext", "RimeGetCommit",
                   "RimeFreeCommit", "RimeSelectSchema", "RimeSetOption", "RimeClearComposition",
                   "RimeDestroySession", "RimeGetOption"):
            getattr(r, fn).argtypes = None
        log_dir = user_dir.parent / (user_dir.name + "-log")
        log_dir.mkdir(exist_ok=True)
        t = Traits()
        init_size(t)
        d = str(user_dir).encode("utf-8")
        t.shared_data_dir = d
        t.user_data_dir = d
        t.distribution_name = b"TinyPY-test"
        t.distribution_code_name = b"tinypy-test"
        t.distribution_version = b"2.1.4"
        t.app_name = b"rime.tinypy-test"
        t.min_log_level = 1
        t.log_dir = str(log_dir).encode("utf-8")
        self._traits = t
        r.RimeSetup(C.byref(t))
        r.RimeInitialize(C.byref(t))
        t0 = time.time()
        if r.RimeStartMaintenance(1):
            r.RimeJoinMaintenanceThread()
        self.deploy_seconds = time.time() - t0
        self.sid = C.c_size_t(r.RimeCreateSession())
        ok = r.RimeSelectSchema(self.sid, b"rime_ice")
        self.schema_ok = bool(ok)

    def keys(self, seq: str):
        self.r.RimeSimulateKeySequence(self.sid, seq.encode("utf-8"))

    def clear(self):
        self.r.RimeClearComposition(self.sid)

    def option(self, name: str, on: bool):
        self.r.RimeSetOption(self.sid, name.encode(), 1 if on else 0)

    def candidates(self):
        ctx = Context()
        init_size(ctx)
        out = []
        if self.r.RimeGetContext(self.sid, C.byref(ctx)):
            for i in range(ctx.menu.num_candidates):
                c = ctx.menu.candidates[i]
                out.append(((c.text or b"").decode("utf-8", "replace"), (c.comment or b"").decode("utf-8", "replace")))
            self.r.RimeFreeContext(C.byref(ctx))
        return out

    def commit(self) -> str:
        cm = Commit()
        init_size(cm)
        s = ""
        if self.r.RimeGetCommit(self.sid, C.byref(cm)):
            s = (cm.text or b"").decode("utf-8", "replace")
            self.r.RimeFreeCommit(C.byref(cm))
        return s

    def type(self, pinyin: str):
        self.clear()
        self.keys(pinyin)
        return self.candidates()


def main() -> int:
    dll = Path(sys.argv[1])
    user = Path(sys.argv[2])
    label = sys.argv[4] if len(sys.argv) > 4 and sys.argv[3] == "--label" else user.name
    C.windll.kernel32.SetPriorityClass(C.c_void_p(C.windll.kernel32.GetCurrentProcess()), BELOW_NORMAL)

    res: dict = {"label": label, "checks": []}

    def check(name: str, ok: bool, detail=""):
        res["checks"].append({"name": name, "pass": bool(ok), "detail": detail})

    mem0 = private_mb()
    e = Engine(dll, user)
    res["deploy_seconds"] = round(e.deploy_seconds, 1)
    check("schema rime_ice selected", e.schema_ok)
    mem_ready = private_mb()

    # 1. gloss off first: memory with the filter idle
    e.option("hide_english_hints", True)
    c = e.type("pingguo")
    mem_no_gloss = private_mb()
    check("gloss hidden when switched off", all(cm == "" or not cm.isascii() for _, cm in c[:5]) and len(c) > 0,
          str(c[:3]))

    # 2. gloss on
    e.option("hide_english_hints", False)
    c = e.type("pingguo")
    mem_gloss = private_mb()
    check("pingguo -> 苹果 with 'apple'", c[:1] == [("苹果", "n. apple")], str(c[:3]))

    for pinyin, expected in (("sheshipin", ("奢侈品", "奢侈(chǐ)品")),
                             ("daijinjuan", ("代金券", "代金券(quàn)"))):
        candidates = e.type(pinyin)
        check(f"{pinyin} -> {expected[0]} with correction", candidates[:1] == [expected], str(candidates))

    for hide_hints, hide_pos, expected in ((False, False, "int. 你好"),
                                          (False, True, "你好"), (True, False, "")):
        e.option("hide_english_hints", hide_hints)
        e.option("hide_english_pos", hide_pos)
        candidates = e.type("hello")
        check(f"hello; hide hints={hide_hints}, hide POS={hide_pos}",
              ("hello", expected) in candidates, str(candidates))
    candidates = e.type("sheshipin")
    check("corrector reminder survives hidden hints",
          candidates[:1] == [("奢侈品", "奢侈(chǐ)品")], str(candidates))
    e.option("hide_english_hints", False)

    for pinyin, expected in (("shechipin", "奢侈品"), ("daijinquan", "代金券")):
        candidates = e.type(pinyin)
        check(f"{pinyin} ranks {expected} first", bool(candidates) and candidates[0][0] == expected,
              str(candidates))

    c = e.type("diannao")
    check("diannao -> 电脑 with 'computer'", "computer" in dict(c).get("电脑", "").lower(), str(c[:3]))

    longest = ("", "")
    for py in ("pingguo", "diannao", "shijian", "pinggu", "wenti", "jingji", "fazhan", "guanxi", "yanjiu", "zhongyao"):
        for t, cm in e.type(py):
            if cm.isascii() and len(cm) > len(longest[1]):
                longest = (t, cm)
    res["longest_gloss_seen"] = longest
    if "--max-gloss" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--max-gloss") + 1])
        check(f"glosses stay within {limit} characters", 0 < len(longest[1]) <= limit, str(longest))

    c = e.type("pg")
    multi = [(t, cm) for t, cm in c if len(t) >= 2]
    check("abbreviation pg shows gloss on a multi-char word", any(cm and cm.isascii() for _, cm in multi), str(c[:5]))

    c = e.type("h")
    check("single letter shows no gloss", all(cm == "" or not cm.isascii() for _, cm in c), str(c[:3]))

    c = e.type("hao")
    check("single char full pinyin hao -> 好 with gloss", bool(dict(c).get("好", "")), str(c[:3]))

    # 3. part-of-speech switch
    e.option("hide_english_pos", True)
    c1 = dict(e.type("pingguo")).get("苹果", "")
    e.option("hide_english_pos", False)
    c2 = dict(e.type("pingguo")).get("苹果", "")
    check("part-of-speech switch changes or keeps a valid gloss", bool(c1) and bool(c2), f"{c1!r} / {c2!r}")

    # 4. math symbol (personal_symbols has low weight, so look through the first pages)
    def pages(pinyin, n=4):
        e.clear(); e.keys(pinyin)
        seen = []
        for _ in range(n):
            seen += [t for t, _ in e.candidates()]
            e.keys("{Page_Down}")
        return seen
    seen = pages("genhao", 1)
    check("genhao offers √ on the first page", "√" in seen, str(seen))
    seen = pages("chuyi", 2)
    check("chuyi offers ÷ within 2 pages", "÷" in seen, str(seen))

    # 5. delete a phrase with Control+Shift+Delete, then check it is gone and recorded
    c = e.type("pingguo")
    target = c[0][0] if c else ""
    e.keys("{Control+Shift+Delete}")
    after = [t for t, _ in e.candidates()]
    check(f"Control+Shift+Delete removes first candidate {target!r}", bool(target) and target not in after, str(after))
    tsv = user / "deleted_phrases.tsv"
    rec = tsv.read_text(encoding="utf-8") if tsv.exists() else ""
    check("deleted_phrases.tsv records it", bool(target) and target in rec, rec.strip()[:80])
    again = [t for t, _ in e.type("pingguo")]
    hidden = bool(target) and target not in again
    check("deleted phrase stays hidden on retype", hidden, str(again[:5]))
    restore_request = user / "deleted_phrases.restore"
    restore_request.write_text(
        "# RimeInput-RestoreRequests-v1\npingguo\t%s\n" % target,
        encoding="utf-8",
    )
    restored = [t for t, _ in e.type("pingguo")]
    check(
        "home-screen restore request brings it back and is consumed",
        hidden and target in restored and not restore_request.exists(),
        f"hidden={again[:5]} restored={restored[:5]}",
    )

    # 6. single characters are protected
    c = e.type("hao")
    single = c[0][0] if c else ""
    e.keys("{Control+Shift+Delete}")
    after = [t for t, _ in e.type("hao")]
    check(f"single char {single!r} cannot be deleted", bool(single) and single in after, str(after[:5]))

    # 7. recovery: type the phrase explicitly by segments twice
    def pick(pinyin, ch):
        e.keys(pinyin)
        for _ in range(12):
            cands = [t for t, _ in e.candidates()]
            if ch in cands:
                e.keys(str(cands.index(ch) + 1))
                return True
            e.keys("{Page_Down}")
        return False

    def spell_out():
        e.clear()
        return pick("ping", "苹") and pick("guo", "果")
    e.type("pingguo")
    e.keys("{Control+Shift+Delete}")
    ok1 = spell_out()
    first_commit = e.commit()
    still_hidden = target not in dict(e.type("pingguo"))
    ok2 = spell_out()
    second_commit = e.commit()
    back = e.type("pingguo")
    check("phrase returns only after being spelled out twice",
          ok1 and ok2 and first_commit == second_commit == target and still_hidden
          and (target, "n. apple") in back,
          f"commits={first_commit!r},{second_commit!r}; hidden after first={still_hidden}; {back}")

    # 8. Control+Alt+N deletes the Nth candidate on the page (touch keyboards)
    c = [t for t, _ in e.type("shijian")]
    multi_idx = [i for i, t in enumerate(c) if len(t) >= 2 and i >= 1]
    if multi_idx:
        i = multi_idx[0]
        victim = c[i]
        e.keys("{Control+Alt+%d}" % (i + 1))
        after = [t for t, _ in e.candidates()]
        check(f"Control+Alt+{i+1} removes candidate {victim!r} and keeps the rest", victim not in after and c[0] in after,
              f"{c} -> {after}")
    else:
        check("Control+Alt+N removes Nth candidate", False, f"no multi-char candidate after the first in {c}")
    c = [t for t, _ in e.type("hao")]
    e.keys("{Control+Alt+9}")
    after = [t for t, _ in e.candidates()]
    check("Control+Alt+9 on a 5-candidate page does nothing", after == c, f"{c} -> {after}")

    # 9. (reserved)
    e.clear()
    res["memory_mb"] = {"python_before_engine": round(mem0, 1), "engine_ready": round(mem_ready, 1),
                        "after_typing_gloss_off": round(mem_no_gloss, 1), "after_typing_gloss_on": round(mem_gloss, 1),
                        "gloss_cost": round(mem_gloss - mem_no_gloss, 1), "end": round(private_mb(), 1)}
    res["passed"] = sum(1 for x in res["checks"] if x["pass"])
    res["total"] = len(res["checks"])
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res["passed"] == res["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
