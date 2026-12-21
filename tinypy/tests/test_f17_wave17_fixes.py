"""Host regression tests for F17 (Wave 17 fixes M1-M5 and m1-m6).

Each test fails on ec5245a and passes once its fix is applied.
"""
from __future__ import annotations

import ast
import importlib.util
import os
from pathlib import Path

ROOT = Path(os.environ.get("TINYPY_REPO_ROOT") or Path(__file__).resolve().parents[2])


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _slice_block(source: str, signature: str) -> str:
    start = source.index(signature)
    brace = source.index("{", start)
    depth = 0
    for idx in range(brace, len(source)):
        ch = source[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return source[start : idx + 1]
    raise AssertionError(f"Unclosed block for {signature!r}")


def _slice_py_def(source: str, name: str) -> str:
    tree = ast.parse(source)
    lines = source.splitlines()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            assert node.end_lineno is not None
            return "\n".join(lines[node.lineno - 1 : node.end_lineno])
    raise AssertionError(f"Missing Python function {name!r}")


def _load_bpb():
    path = ROOT / "tinypy" / "rime-config" / "tools" / "build_prediction_buckets.py"
    spec = importlib.util.spec_from_file_location("bpb_f17_under_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _read_bucket_value(bpb_mod, path: Path, key: str, magic: bytes) -> str | None:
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
    b = bpb_mod.bucket_of(kbytes, buckets)
    chunk = raw[offsets[b] : offsets[b + 1]]
    needle = b"\n" + kbytes + b"\t"
    idx = chunk.find(needle)
    if idx < 0:
        return None
    start = idx + len(needle)
    stop = chunk.find(b"\n", start)
    return chunk[start : stop if stop >= 0 else len(chunk)].decode("utf-8")


# --- M1: slideBackspace allowed when only next-word suggestions exist ---


def test_m1_slide_backspace_allowed_with_next_word_suggestions() -> None:
    vk = _read("uipanel/VirtualKeyboard.swift")
    body = _slice_block(vk, "  func slideBackspace(_ step: Int)")
    assert "if hasPreedit {" in body
    assert "!candidates.isEmpty" not in body


# --- M2: long-pressing next-word suggestion must not offer delete/forget ---


def test_m2_rime_patch_disables_delete_actions_without_raw_input() -> None:
    patch = _read("patches/rime.patch")
    assert "bool hasTinyPyRawInput(RimeEngine *engine, RimeState *state)" in patch
    assert "api->get_input(session)" in patch
    has_action = patch[
        patch.index("RimeCandidateList::hasAction(") : patch.index(
            "RimeCandidateList::candidateActions("
        )
    ]
    assert "!hasTinyPyRawInput(engine_, engine_->state(ic_))" in has_action
    assert has_action.index("hasTinyPyRawInput") < has_action.index("canDeleteTinyPyWord")

    actions = patch[
        patch.index("RimeCandidateList::candidateActions(") : patch.index(
            "RimeCandidateList::deleteTinyPYWord("
        )
    ]
    assert "!hasTinyPyRawInput(engine_, engine_->state(ic_))" in actions
    assert actions.index("hasTinyPyRawInput") < actions.index("supportsTinyPyDelete")

    delete_fn = patch[
        patch.index("RimeCandidateList::deleteTinyPYWord(") : patch.index(
            "RimeCandidateList::triggerAction("
        )
    ]
    assert "!hasTinyPyRawInput(engine_, state)" in delete_fn


# --- M3: commitCandidatesThenInsert clears stale predictions after punctuation ---


def test_m3_commit_candidates_then_insert_clears_stale_predictions() -> None:
    cpp = _read("uipanel/uipanel.cpp")
    body = _slice_block(cpp, "void commitCandidatesThenInsert(")
    commit_pos = body.index("ic->commitString(literal);")
    after_commit = body[commit_pos:]
    assert "panel.preedit().empty()" in after_commit
    assert "panel.clientPreedit().empty()" in after_commit
    assert "panel.candidateList()" in after_commit
    assert "ic->reset();" in after_commit


# --- M4: appium/tinypy handles next-word suggestions, off-strip rank, voice default ---


def test_m4_appium_e2e_handles_next_word_and_voice_default() -> None:
    typing_py = _read("appium/tinypy/test_typing.py")
    first_cand = _slice_py_def(typing_py, "first_candidate")
    assert "is_composing(driver)" in first_cand
    assert "Missing composing first candidate" in first_cand

    recover_slice = typing_py[
        typing_py.index("def run_pair_attempt(") : typing_py.index("measured = timing_guards.retry_recovery_pair(")
    ]
    assert "if is_composing(driver)" in recover_slice

    full_access_py = _read("appium/tinypy/test_full_access.py")
    teach = _slice_py_def(full_access_py, "teach_candidate")
    assert teach.count("typing.first_candidate(driver)") >= 2
    teach_req = _slice_py_def(full_access_py, "teach_and_require_rank")
    assert "index < 0 or index >= 2" in teach_req
    assert "max(detail[\"before_indices\"]) >= 2" not in teach_req
    fa_recover = _slice_py_def(full_access_py, "recover_apple")
    assert "if typing.is_composing(driver)" in fa_recover

    screens_py = _read("appium/tinypy/test_screens.py")
    voice_sw = _slice_py_def(screens_py, "voice_switch")
    assert voice_sw.index("Voice key should show by default once Full Access is on") < voice_sw.index(
        'self.set_switch("TinyPYHome-VoiceToggle", True)'
    )
    restore_v = _slice_py_def(screens_py, "restore_voice")
    assert 'run.set_switch("TinyPYHome-VoiceToggle", False)' in restore_v
    assert 'run.set_switch("TinyPYHome-VoiceToggle", True)' not in restore_v


# --- M5: Home voice copy matches the Apple route and Full Access gate ---


def test_m5_home_voice_copy_reflects_apple_route() -> None:
    home = _read("src/TinyPYHomeView.swift")
    voice_sec = _slice_block(home, "  private var voiceSection: some View")
    assert "默认关闭" not in voice_sec
    assert "开启完全访问后可用" in voice_sec
    assert "VoiceRelayConfig.isConfigured" not in voice_sec
    assert 'NavigationLink("语音识别") { VoiceSettingsView() }' in voice_sec
    assert 'NavigationLink("语音纠错与润色", destination: VoiceTextSettingsView())' in voice_sec
    keyboard = _read("uipanel/VirtualKeyboard.swift")
    assert "let shown = TinyPYVoice.enabled && fullAccess" in keyboard
    assert "model.voiceEnabled" in voice_sec


# --- m1: setNextWord guards Full Access, isolates mirror write, calls clearPredictions ---


def test_m1_minor_set_next_word_guards_full_access_and_clears_predictions() -> None:
    kvc = _read("keyboard/KeyboardViewController.swift")
    body = _slice_block(kvc, "  public func setNextWord(_ enabled: Bool)")
    assert "if hasFullAccess && appGroupAvailable && keyboardDataRoot != appGroup" in body
    assert "Failed to mirror TinyPY next-word setting" in body
    assert "removeItem(at: sharedTemporary)" in body
    assert "clearPredictions()" in body
    assert "resetInput()" not in body


# --- m2: clearPredictions guarded by QueuedInputGate; clipboard paths clear without touching forwardKey ---


def test_m2_minor_clear_predictions_guarded_and_used_in_clipboard_paths_only() -> None:
    proto = _read("protocol/FcitxProtocol.swift")
    assert "func clearPredictions()" in proto

    kvc = _read("keyboard/KeyboardViewController.swift")
    clear_fn = _slice_block(kvc, "  public func clearPredictions()")
    assert (
        "guard acceptsFcitxCommands, !inputQueue.hasPendingEvents, !inputQueue.hasInFlightReplay else"
        in clear_fn
    )
    forward_fn = _slice_block(kvc, "  public func forwardKey(_ key: String, _ code: String)")
    assert "clearPredictions(" not in forward_fn

    vk = _read("uipanel/VirtualKeyboard.swift")
    paste_sug = _slice_block(vk, "  func pasteClipboardSuggestion()")
    assert paste_sug.index("client.clearPredictions()") < paste_sug.index("client.forwardKey(")

    clip = _read("uipanel/Clipboard.swift")
    commit_entry = _slice_block(clip, "  private func commitEntry()")
    assert commit_entry.index("client.clearPredictions()") < commit_entry.index("client.forwardKey(")


# --- m3: locked .symbol returnMode & 123->pinyin clear stale predictions ---


def test_m3_minor_symbol_return_mode_and_layer_switch_clear_predictions() -> None:
    vk = _read("uipanel/VirtualKeyboard.swift")
    set_mode = _slice_block(vk, "  public func setDisplayMode(")
    assert "else if self.mode == .candidates && hasPreedit && mode == .symbol" in set_mode
    assert "client.clearPredictions()" in set_mode

    set_cands = _slice_block(vk, "  func setCandidates(")
    assert "else if returnMode == .candidates {" in set_cands
    assert "returnMode = .initial" in set_cands


# --- m4: DismissKeyboardButton has distinct symbol + VoiceOver label and always shows for predictions ---


def test_m4_minor_dismiss_button_accessible_and_shown_for_all_predictions() -> None:
    toolbar = _read("uipanel/Toolbar.swift")
    dismiss = _slice_block(toolbar, "struct DismissKeyboardButton: View")
    assert 'Image(systemName: "keyboard.chevron.compact.down")' in dismiss
    assert '.accessibilityLabel(Text("收起键盘"))' in dismiss
    assert '.accessibilityIdentifier("TinyPYDismissKeyboard")' in dismiss

    bar = _read("uipanel/CandidateBar.swift")
    assert "candidates.isEmpty || (!hasPreedit && !expanded)" in bar
    assert "!hasPreedit && !expanded && candidates.count <= widths.count" not in bar


# --- m5: 词后联想 grouped after gloss controls under accurate section header ---


def test_m5_minor_next_word_toggle_grouped_outside_gloss_pair() -> None:
    home = _read("src/TinyPYHomeView.swift")
    gloss_idx = home.index('"TinyPYHome-GlossToggle"')
    pos_idx = home.index('"TinyPYHome-PartOfSpeechToggle"')
    user_idx = home.index('"TinyPYHome-UserGloss"')
    next_idx = home.index('"TinyPYHome-NextWordToggle"')
    assert gloss_idx < pos_idx < user_idx < next_idx
    assert 'Text("候选与释义")' in home


# --- m6: build_prediction_buckets drops clause/particle/locative/verb/category collocations ---


def test_m6_minor_prediction_buckets_drop_clause_locative_and_loose_ext_phrases(
    tmp_path: Path,
) -> None:
    bpb = _load_bpb()
    cn = tmp_path / "cn_dicts"
    cn.mkdir()
    (cn / "8105.dict.yaml").write_text(
        "---\nname: 8105\n...\n"
        "吗\tma\t500000\n"
        "啊\ta\t400000\n"
        "吧\tba\t400000\n"
        "了\tle\t9000000\n"
        "的\tde\t9000000\n"
        "里\tli\t500000\n"
        "放\tfang\t300000\n"
        "条\ttiao\t300000\n"
        "店\tdian\t300000\n"
        "盒\the\t150000\n"
        "家\tjia\t800000\n"
        "们\tmen\t500000\n"
        "你\tni\t5000000\n",
        encoding="utf-8",
        newline="\n",
    )
    (cn / "base.dict.yaml").write_text(
        "---\nname: base\n...\n"
        "抖音\tdou yin\t50000\n"
        "衣服\tyi fu\t100000\n"
        "请假\tqing jia\t50000\n"
        "请假条\tqing jia tiao\t2695\n"
        "空调\tkong tiao\t100000\n"
        "空调系统\tkong tiao xi tong\t29920\n"
        "空调维修\tkong tiao wei xiu\t15815\n"
        "邻居\tlin ju\t50000\n"
        "邻居家\tlin ju jia\t13650\n"
        "礼物\tli wu\t50000\n"
        "礼物盒\tli wu he\t3333\n"
        "吃饭\tchi fan\t100000\n"
        "吃饭的人\tchi fan de ren\t3375\n"
        "吃饭了\tchi fan le\t16295\n"
        "喝水\the shui\t50000\n"
        "垃圾桶\tla ji tong\t10000\n"
        "垃圾桶里\tla ji tong li\t5000\n"
        "书包\tshu bao\t50000\n"
        "喜欢\txi huan\t200000\n"
        "喜欢你\txi huan ni\t66170\n"
        "你好\tni hao\t400000\n"
        "你好吗\tni hao ma\t24275\n"
        "你好啊\tni hao a\t7365\n"
        "系统\txi tong\t500000\n"
        "市场\tshi chang\t500000\n"
        "使用\tshi yong\t500000\n"
        "给我\tgei wo\t500000\n"
        "里面\tli mian\t500000\n"
        "的人\tde ren\t500000\n"
        "就是\tjiu shi\t500000\n"
        "没给\tmei gei\t10000\n"
        "维修\twei xiu\t50000\n",
        encoding="utf-8",
        newline="\n",
    )
    (cn / "ext.dict.yaml").write_text(
        "---\nname: ext\n...\n"
        "抖音给我\tdou yin gei wo\t100\n"
        "衣服里面\tyi fu li mian\t100\n"
        "衣服店\tyi fu dian\t100\n"
        "请假的人\tqing jia de ren\t100\n"
        "请假了吗\tqing jia le ma\t100\n"
        "空调市场\tkong tiao shi chang\t100\n"
        "空调使用\tkong tiao shi yong\t100\n"
        "邻居就是\tlin ju jiu shi\t100\n"
        "礼物吧\tli wu ba\t100\n"
        "礼物没给\tli wu mei gei\t100\n"
        "喝水啊\the shui a\t100\n"
        "喝水了吗\the shui le ma\t100\n"
        "书包放\tshu bao fang\t100\n",
        encoding="utf-8",
        newline="\n",
    )

    first_out = tmp_path / "first_row.bkt"
    next_out = tmp_path / "next_word.bkt"
    bpb.build_all(cn, first_out, next_out, grammar_model=None, buckets=64)

    def suffixes(head: str) -> list[str]:
        val = _read_bucket_value(bpb, first_out, head, bpb.FIRST_ROW_MAGIC)
        return [] if val is None else [e.split("|")[0] for e in val.split("\t")]

    # Odd clause / particle / locative / verb-after-noun / generic-category phrases dropped
    assert "给我" not in suffixes("抖音")
    assert "里面" not in suffixes("衣服")
    assert "的人" not in suffixes("请假")
    assert "了吗" not in suffixes("请假")
    assert "市场" not in suffixes("空调")
    assert "使用" not in suffixes("空调")
    assert "就是" not in suffixes("邻居")
    assert "吧" not in suffixes("礼物")
    assert "没给" not in suffixes("礼物")
    assert "啊" not in suffixes("喝水")
    assert "了吗" not in suffixes("喝水")
    assert "的人" not in suffixes("吃饭")
    assert "了" not in suffixes("吃饭")
    assert "里" not in suffixes("垃圾桶")
    assert "放" not in suffixes("书包")

    # Curated dictionary compounds preserved
    assert "条" in suffixes("请假")
    assert "系统" in suffixes("空调")
    assert "维修" in suffixes("空调")
    assert "店" in suffixes("衣服")
    assert "家" in suffixes("邻居")
    assert "盒" in suffixes("礼物")
    assert "你" in suffixes("喜欢")

    # Next-word prediction still predicts natural particles after commit
    nh = _read_bucket_value(bpb, next_out, "你好", bpb.NEXT_WORD_MAGIC)
    assert nh is not None and nh.split("\t")[:2] == ["吗", "啊"]


def test_blocklist_covers_illness_and_body_words_gate14() -> None:
    """Gate 14 found 割了 → 包皮, 慢 → 性病 and 得了 → 癌症 among the next-word suggestions."""
    path = Path(__file__).resolve().parents[1] / "rime-config/tools/suggestion_blocklist.txt"
    pieces = {line.strip() for line in path.read_text(encoding="utf-8").splitlines()}
    for piece in ("包皮", "性病", "癌", "肿瘤", "绝症", "残疾", "大便"):
        assert piece in pieces, piece
