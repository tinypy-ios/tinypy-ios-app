from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_probe_state_belongs_to_the_access_sheet_and_restarts_on_other_text() -> None:
    home = read("src/TinyPYHomeView.swift")
    sheet = home.split("private struct TinyPYAccessCheckView: View {", 1)[1]
    assert "_probe = State(initialValue: probe)" in sheet
    assert "_probeText = State(initialValue: probe.text)" in sheet
    response = sheet.split(".onChange(of: probeText) { value in", 1)[1]
    assert response.index("probe.result(in: value)") < response.index(
        "onResult(allowed)"
    )
    assert response.index("else if value != probe.text") < response.index(
        "let newProbe = TinyPYFullAccessProbe()"
    )
    assert "probe = newProbe" in response and "probeText = newProbe.text" in response


def test_new_keyboard_process_can_answer_from_the_host_text_alone() -> None:
    keyboard = read("keyboard/KeyboardViewController.swift")
    probe = keyboard.split("private func answerFullAccessProbe", 1)[1].split(
        "override func viewWillAppear", 1
    )[0]
    assert "TinyPYFullAccessProbe(text: textBefore)" in probe
    assert "hostTextSelected()?.isEmpty != false" in probe
    assert "hostTextAfter()?.isEmpty != false" in probe
    assert "lastFullAccessProbeAnswer = nil" in probe
    assert "insertText(probe.answer(fullAccess: hasFullAccess))" in probe
    assert "answerFullAccessProbe(hostTextBefore())" in keyboard
    assert "answerFullAccessProbe(currentDocumentState.contextBeforeInput)" in keyboard
    sync = keyboard.split("textBefore.hasPrefix(syncConfigMagicText)", 1)[1].split(
        "acceptsFcitxCommands = true", 1
    )[0]
    assert (
        "insertText(hasFullAccess ? syncConfigFullAccess : syncConfigNoFullAccess)"
        in sync
    )


def test_private_notice_timer_only_dismisses_its_own_showing() -> None:
    keyboard = read("keyboard/KeyboardViewController.swift")
    assert "private static var privateDataNoticeGeneration: UInt64 = 0" in keyboard
    notice = keyboard.split("Self.privateDataNoticeGeneration &+= 1", 1)[1].split(
        "startClipboardMonitoring()", 1
    )[0]
    assert notice.index(
        "let generation = Self.privateDataNoticeGeneration"
    ) < notice.index("vm.showPrivateRimeDataNotice = true")
    assert (
        notice.index("DispatchQueue.main.asyncAfter(deadline: .now() + 6)")
        < notice.index(
            "guard generation == KeyboardViewController.privateDataNoticeGeneration"
        )
        < notice.index("vm.showPrivateRimeDataNotice = false")
    )


def test_waiting_row_and_hint_belong_to_the_current_check() -> None:
    home = read("src/TinyPYHomeView.swift")
    sheet = home.split("private struct TinyPYAccessCheckView: View {", 1)[1]
    assert "ProgressView()" in sheet
    assert 'Text("正在等键盘回答…")' in sheet
    assert '.accessibilityIdentifier("TinyPYAccessWaiting")' in sheet
    # What to do is on screen from the start: a first-time user's keyboard is not TinyPY yet.
    assert 'Text("键盘不是 TinyPY 的话，长按地球键，选「TinyPY 拼音」。")' in sheet
    assert "showsKeyboardHint" not in sheet and "Task.sleep" not in sheet
    assert ".task { focused = true }" in sheet
