"""Host-side contracts for the candidate-action bridge and failure paths."""

import re
from pathlib import Path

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
    assert fresh.index("!= text") < fresh.index("triggerAction(candidate, id)")
    assert fresh.index("offersCandidateAction") < fresh.index(
        "triggerAction(candidate, id)"
    )

    stale = body(perform, "for (int i = 0; i < end; ++i)")
    assert re.search(r"!=\s*text\) \{\s*continue;", stale)
    assert "if (offersCandidateAction(*actionableList, *candidate, id))" in stale
    assert "triggerAction(*candidate, id)" in stale
    assert "action.id() == id" in body(cpp, "static bool offersCandidateAction(")


def test_confirmation_captures_text_but_logs_only_the_outcome():
    candidate = (UI / "Candidate.swift").read_text(encoding="utf-8")
    assert re.search(
        r"activateCandidateAction\(\s*inputContext, revision, Int32\(index\), action.id,"
        r" candidate.text,\s*candidate.text.utf8.count, noticeGeneration\)",
        candidate,
    )
    report = body(candidate, "public func reportCandidateAction(")
    assert (
        'logLatency("candidate_action", fields: "result=failed reason=\\(reason)")'
        in report
    )
    assert 'logLatency("candidate_action", fields: "result=\\(result)")' in report
    assert "DispatchQueue.main.async" in report
    assert "vm.showCandidateActionFailure(for: noticeGeneration)" in report
    assert "candidate.text" not in report


def test_the_menu_logs_both_ways_it_can_close():
    menu = (UI / "ContextMenu.swift").read_text(encoding="utf-8")
    assert menu.index('fields: "reason=action"') < menu.index("item.action()")
    assert menu.count("logLatency(") == 2
    backdrop = body(menu, ".onTapGesture")
    assert 'fields: "reason=backdrop"' in backdrop
    assert "onDismiss()" in backdrop


def test_failure_notice_expires_and_key_press_invalidates_pending_notices():
    vk = (UI / "VirtualKeyboard.swift").read_text(encoding="utf-8")
    notice = body(vk, "func showCandidateActionFailure(")
    assert (
        'ToastView(message: "没删掉，请再长按一次", actionTitle: nil, action: {})' in vk
    )
    assert "deadline: .now() + 3" in notice
    assert "guard generation == candidateActionNoticeGeneration" in notice
    assert "generation == self.candidateActionNoticeGeneration" in notice
    assert "candidateActionNoticeGeneration &+= 1" in body(
        vk, "func dismissCandidateActionNotice("
    )
    assert "dismissCandidateActionNotice()" in body(vk, "}.onDisappear")
    controller = (REPO / "keyboard/KeyboardViewController.swift").read_text(
        encoding="utf-8"
    )
    assert "vm.dismissCandidateActionNotice()" in body(
        controller, "public func keyPressed("
    )
