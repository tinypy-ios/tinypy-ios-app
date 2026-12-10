"""Host-side checks for the delete result and candidate-action bridge."""

import re
from pathlib import Path

from test_w26_recovery import Keyboard

REPO = Path(__file__).resolve().parents[2]
UI = REPO / "uipanel"


def body(source: str, signature: str) -> str:
    start = source.index("{", source.index(signature))
    depth = 0
    for index in range(start, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start + 1 : index]
    raise AssertionError(f"Unclosed body for {signature}")


def test_dispatcher_reports_all_action_outcomes_once():
    cpp = (UI / "uipanel.cpp").read_text(encoding="utf-8")
    dispatch = body(cpp, "void activateCandidateAction(")
    assert "std::string(candidateText, candidateTextSize)" in dispatch
    assert re.search(
        r'catch \(\.\.\.\) \{\s*outcome = \{"failed", "exception"\};', dispatch
    )
    assert dispatch.count("KeyboardUI::reportCandidateAction(") == 1
    assert "return" not in dispatch

    perform = body(cpp, "performCandidateAction(")
    assert not re.search(r"\breturn\s*;", perform)
    assert set(re.findall(r'"([a-z_]+)"', perform)) == {
        "applied",
        "applied_by_text",
        "failed",
        "no_focus",
        "stale_list_no_match",
        "not_actionable",
        "no_action",
        "delete_not_applied",
    }


def test_action_scope_and_fallback_use_the_displayed_text_and_action_id():
    cpp = (UI / "uipanel.cpp").read_text(encoding="utf-8")
    perform = body(cpp, "performCandidateAction(")
    assert "findInputContext(instance.get(), token)" in perform
    assert perform.index("!ic || !ic->hasFocus()") < perform.index(
        "candidateListForRevision"
    )
    assert "list = ic->inputPanel().candidateList();" in body(
        perform, "if (matchByText)"
    )
    assert "initialBulkCandidateCount = 72;" in cpp
    assert "initialBulkCandidateCount" in body(cpp, "void UIPanel::expand(")
    assert "initialBulkCandidateCount" in perform
    assert "displayCandidateText" in body(cpp, "convertCandidate(")

    fresh = " ".join(body(perform, "if (!matchByText)").split())
    assert "candidateFromAll(index)" in fresh
    assert fresh.index("!= text") < fresh.index("runCandidateAction(")
    assert fresh.index("offersCandidateAction") < fresh.index("runCandidateAction(")
    assert fresh.index("delete_not_applied") < fresh.index('"applied"')

    stale = body(perform, "for (int i = 0; i < end; ++i)")
    assert re.search(r"!=\s*text\) \{\s*continue;", stale)
    assert "if (offersCandidateAction(*actionableList, *candidate, id))" in stale
    assert "runCandidateAction(*actionableList, *candidate, id," in stale
    assert stale.index("delete_not_applied") < stale.index('"applied_by_text"')
    run = body(cpp, "static bool runCandidateAction(")
    assert "deletion->deleteTinyPYWord(candidate)" in run
    assert "list.triggerAction(candidate, id)" in run
    assert "action.id() == id" in body(cpp, "static bool offersCandidateAction(")


def test_confirmation_captures_text_but_logs_only_the_outcome():
    candidate = (UI / "Candidate.swift").read_text(encoding="utf-8")
    assert re.search(
        r"activateCandidateAction\(\s*inputContext, revision, Int32\(index\), action.id,"
        r" candidate.text,\s*candidate.text.utf8.count, deletesWord, noticeGeneration\)",
        candidate,
    )
    report = body(candidate, "public func reportCandidateAction(")
    assert (
        'let fields = failed ? "result=failed reason=\\(reason)" : "result=\\(result)"'
        in report
    )
    assert 'logLatency("candidate_action", fields: fields)' in report
    assert "guard !deleteWord.isEmpty" in report
    assert "DispatchQueue.main.async" in report
    assert (
        "vm.showCandidateActionNotice(failed ? .failed : .deleted(deleteWord)" in report
    )


def test_the_menu_logs_both_ways_it_can_close():
    menu = (UI / "ContextMenu.swift").read_text(encoding="utf-8")
    assert menu.index('fields: "reason=action"') < menu.index("item.action()")
    assert menu.count("logLatency(") == 2
    backdrop = body(menu, ".onTapGesture")
    assert 'fields: "reason=backdrop"' in backdrop
    assert "onDismiss()" in backdrop


def test_notices_expire_and_key_press_invalidates_pending_notices():
    vk = (UI / "VirtualKeyboard.swift").read_text(encoding="utf-8")
    notice = body(vk, "func showCandidateActionNotice(")
    assert (
        'ToastView(message: "没删掉，请再长按一次", actionTitle: nil, action: {})' in vk
    )
    assert 'Text("已删除「\\(word)」")' in vk
    assert 'accessibilityIdentifier("TinyPYDeleteConfirmation")' in vk
    assert "case .deleted: duration = 1.2" in notice
    assert "case .failed: duration = 3" in notice
    assert "deadline: .now() + duration" in notice
    assert "dismissCandidateActionNotice()" in body(vk, "func clearInputPanel(")
    assert "guard generation == candidateActionNoticeGeneration" in notice
    assert "generation == self.candidateActionNoticeGeneration" in notice
    assert "candidateActionNoticeGeneration &+= 1" in body(
        vk, "func dismissCandidateActionNotice("
    )
    assert "dismissCandidateActionNotice()" in body(vk, "}.onDisappear")
    controller = (REPO / "keyboard/KeyboardViewController.swift").read_text(
        encoding="utf-8"
    )
    assert "submitKey(key, code, modifiers)" in body(
        controller, "public func keyPressed("
    )
    assert "vm.dismissCandidateActionNotice()" in body(
        controller, "private func submitKey("
    )


def test_lua_acknowledges_only_a_recorded_blacklist_entry(tmp_path):
    keyboard = Keyboard(tmp_path)
    delete = keyboard.lua.eval("""
        function(word, reading, pending)
            local result = pending and "pending" or ""
            local forgot, refreshed = false, false
            local ctx = {
                has_menu = function() return true end,
                get_selected_candidate = function() return {text=word, preedit=reading} end,
                get_property = function() return result end,
                set_property = function(_, _, value) result = value end,
                delete_current_selection = function() forgot = true end,
                refresh_non_confirmed_composition = function() refreshed = true end,
            }
            local key = {
                release = function() return false end,
                ctrl = function() return true end,
                alt = function() return false end,
                repr = function() return "Control+Shift+Delete" end,
            }
            local consumed = processor.func(key, {engine={context=ctx}, delete_key=key:repr()})
            return consumed, result, forgot, refreshed
        end
    """)
    assert delete("苹果", "pingguo", True) == (1, "applied", True, True)
    assert keyboard.hidden("pingguo")
    assert b"\t" + "苹果".encode() in keyboard.rows()
    assert delete("苹", "ping", True) == (1, "pending", False, False)
    assert delete("中文", "", True) == (1, "pending", True, True)
    assert delete("键盘", "jianpan", False) == (1, "", True, True)
    keyboard.store.path = (tmp_path / "missing" / "deleted_phrases.tsv").as_posix()
    assert delete("文字", "wenzi", True) == (1, "pending", True, True)
