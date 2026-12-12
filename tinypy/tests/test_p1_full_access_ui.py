import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_gloss_formatter import swift_tool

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


def test_home_distinguishes_denied_from_waiting_and_has_one_setup_action() -> None:
    home = read("src/TinyPYHomeView.swift")
    setup = home.split("private var setupSection:", 1)[1].split("private func setupStep(", 1)[0]
    assert 'confirmed ? "完全访问已开启" : (model.fullAccess == false ? "完全访问未开启" : "完全访问：未确认")' in setup
    buttons = setup.split('identifier: "TinyPYHome-FullAccessStep")', 1)[1]
    assert buttons.index("if !model.keyboardEnabled") < buttons.index('Button("打开设置")')
    assert buttons.index("} else {") < buttons.index('Button(confirmed ? "检查完全访问" : "去确认")')
    assert buttons.count("Button(") == 2


def test_import_result_separates_over_limit_and_unread_tail() -> None:
    importer = read("src/UserGlossImport.swift")
    view = read("src/UserGlossView.swift")
    assert "var overLimit = 0" in importer
    assert "var inputTruncated = false" in importer
    assert "var limited: Bool { overLimit > 0 || inputTruncated }" in importer
    assert "var overflowIDs = Set<Data>()" in importer
    assert "mergeOverLimit = source.entries.count - accepted.count" in importer
    assert "overLimit: source.overLimit + mergeOverLimit" in importer
    assert "超出上限没导入" in importer
    assert "文件太长，后面没读完" in importer
    assert "importMessage = result.message" in view
    assert "文件超出上限，本次保留" not in view
    assert 'model.inboxLimited ? "\\(count)+ 条" : "\\(count) 条"' in view


def test_home_switches_do_not_fake_private_values_or_green_blocked_voice() -> None:
    home = read("src/TinyPYHomeView.swift")
    assert "在键盘里改" not in home
    assert "toggleStateText" not in home
    assert "glossToggle" not in home
    assert 'return .unreadable("在键盘里查看或更改")' in home
    assert 'return .unreadable("需完全访问才能查看或更改")' in home
    assert '"已打开 · 需完全访问才会出现"' in home
    assert '"已打开 · 需完全访问才会出现，录音还需麦克风"' in home
    assert '"已打开 · 需允许麦克风才能录音"' in home
    assert '"已打开 · 需先打开「显示英文释义」才会显示"' in home
    row_helper = home.split("private func settingRow(", 1)[1].split(
        "private var setupSection:", 1
    )[0]
    unreadable_branch = row_helper.split("case .unreadable(let note):", 1)[1]
    assert "Toggle(" not in unreadable_branch
    saved_branch = row_helper.split(
        "case .savedWithNote(let note, let interactive):", 1
    )[1].split("case .unreadable(let note):", 1)[0]
    assert ".tint(Color(uiColor: .systemGray))" in saved_branch
    assert ".disabled(!interactive)" in saved_branch
    for identifier in (
        "TinyPYHome-GlossToggle",
        "TinyPYHome-PartOfSpeechToggle",
        "TinyPYHome-KeyboardToolbarToggle",
        "TinyPYHome-VoiceToggle",
    ):
        assert f'identifier: "{identifier}"' in home


def test_swift_home_switch_state_matrix(tmp_path: Path) -> None:
    swift = swift_tool()
    swiftc = Path(swift).with_name("swiftc") if swift else None
    if swiftc is None or not swiftc.is_file():
        swiftc = shutil.which("swiftc")
    if not swiftc:
        pytest.skip("Swift compiler unavailable")

    home = read("src/TinyPYHomeView.swift")
    logic = home.split("// TinyPYHomeSwitchState start", 1)[1].split(
        "// TinyPYHomeSwitchState end", 1
    )[0]
    driver = tmp_path / "home_switch_test.swift"
    exe = tmp_path / ("home_switch_test.exe" if os.name == "nt" else "home_switch_test")
    driver.write_text(
        "import Foundation\n"
        + logic
        + r"""
func check(_ ok: @autoclosure () -> Bool, _ message: String) {
  guard ok() else { print(message); exit(1) }
}

// 1. Gloss: editable only with App Group + keyboard enabled + Full Access confirmed.
check(
  TinyPYHomeSwitchState.gloss(appGroupAvailable: true, keyboardEnabled: true, fullAccess: true)
    == .editable,
  "gloss should be editable when full access is on"
)
check(
  TinyPYHomeSwitchState.gloss(appGroupAvailable: true, keyboardEnabled: true, fullAccess: false)
    == .unreadable("在键盘里查看或更改"),
  "gloss with full access off must say 在键盘里查看或更改"
)
check(
  TinyPYHomeSwitchState.gloss(appGroupAvailable: true, keyboardEnabled: true, fullAccess: nil)
    == .unreadable("在键盘里查看或更改"),
  "gloss with unconfirmed full access must not show a value"
)
check(
  TinyPYHomeSwitchState.gloss(appGroupAvailable: false, keyboardEnabled: true, fullAccess: true)
    == .unreadable("在键盘里查看或更改"),
  "gloss without app group must say 在键盘里查看或更改"
)
check(
  TinyPYHomeSwitchState.gloss(appGroupAvailable: true, keyboardEnabled: false, fullAccess: nil)
    == .unreadable("先启用键盘"),
  "gloss before enabling keyboard"
)

// 2. Part of speech: unreadable private setting without Full Access; saved note when gloss is off.
check(
  TinyPYHomeSwitchState.partOfSpeech(
    appGroupAvailable: true,
    keyboardEnabled: true,
    fullAccess: true,
    glossEnabled: true,
    partOfSpeechEnabled: true
  ) == .editable,
  "pos should be editable when full access and gloss are on"
)
check(
  TinyPYHomeSwitchState.partOfSpeech(
    appGroupAvailable: true,
    keyboardEnabled: true,
    fullAccess: true,
    glossEnabled: false,
    partOfSpeechEnabled: true
  ) == .savedWithNote("已打开 · 需先打开「显示英文释义」才会显示", interactive: false),
  "pos on with gloss off must distinguish saved preference from active state"
)
check(
  TinyPYHomeSwitchState.partOfSpeech(
    appGroupAvailable: true,
    keyboardEnabled: true,
    fullAccess: true,
    glossEnabled: false,
    partOfSpeechEnabled: false
  ) == .savedWithNote("已关闭 · 需先打开「显示英文释义」才能改", interactive: false),
  "pos off with gloss off"
)
check(
  TinyPYHomeSwitchState.partOfSpeech(
    appGroupAvailable: true,
    keyboardEnabled: true,
    fullAccess: false,
    glossEnabled: true,
    partOfSpeechEnabled: true
  ) == .unreadable("需完全访问才能查看或更改"),
  "pos with full access off must not show a switch value"
)
check(
  TinyPYHomeSwitchState.partOfSpeech(
    appGroupAvailable: true,
    keyboardEnabled: true,
    fullAccess: nil,
    glossEnabled: true,
    partOfSpeechEnabled: true
  ) == .unreadable("确认完全访问后才能查看或更改"),
  "pos with unconfirmed full access must not show a switch value"
)

// 3. Toolbar: saved App Group preference cannot show when Full Access is off.
check(
  TinyPYHomeSwitchState.toolbar(
    appGroupAvailable: true,
    keyboardEnabled: true,
    fullAccess: true,
    showsKeyboardToolbar: true
  ) == .editable,
  "toolbar editable with full access on"
)
check(
  TinyPYHomeSwitchState.toolbar(
    appGroupAvailable: true,
    keyboardEnabled: true,
    fullAccess: false,
    showsKeyboardToolbar: true
  ) == .savedWithNote("已打开 · 需完全访问才会出现", interactive: false),
  "toolbar saved on with full access off"
)
check(
  TinyPYHomeSwitchState.toolbar(
    appGroupAvailable: true,
    keyboardEnabled: true,
    fullAccess: false,
    showsKeyboardToolbar: false
  ) == .savedWithNote("已关闭 · 需完全访问才能改", interactive: false),
  "toolbar saved off with full access off"
)
check(
  TinyPYHomeSwitchState.toolbar(
    appGroupAvailable: true,
    keyboardEnabled: true,
    fullAccess: nil,
    showsKeyboardToolbar: true
  ) == .savedWithNote("已打开 · 需确认完全访问", interactive: false),
  "toolbar saved on with unconfirmed full access"
)

// 4. Voice: saved preference stays toggleable when configured, but greyed + explained when blocked.
check(
  TinyPYHomeSwitchState.voice(
    appGroupAvailable: true,
    relayConfigured: true,
    keyboardEnabled: true,
    fullAccess: true,
    voiceEnabled: true,
    microphoneGranted: true
  ) == .editable,
  "voice ready when full access and mic are granted"
)
check(
  TinyPYHomeSwitchState.voice(
    appGroupAvailable: true,
    relayConfigured: true,
    keyboardEnabled: true,
    fullAccess: false,
    voiceEnabled: true,
    microphoneGranted: false
  ) == .savedWithNote("已打开 · 需完全访问才会出现，录音还需麦克风", interactive: true),
  "voice saved on without full access or mic"
)
check(
  TinyPYHomeSwitchState.voice(
    appGroupAvailable: true,
    relayConfigured: true,
    keyboardEnabled: true,
    fullAccess: false,
    voiceEnabled: true,
    microphoneGranted: true
  ) == .savedWithNote("已打开 · 需完全访问才会出现", interactive: true),
  "voice saved on without full access"
)
check(
  TinyPYHomeSwitchState.voice(
    appGroupAvailable: true,
    relayConfigured: true,
    keyboardEnabled: true,
    fullAccess: true,
    voiceEnabled: true,
    microphoneGranted: false
  ) == .savedWithNote("已打开 · 需允许麦克风才能录音", interactive: true),
  "voice saved on with full access but no mic"
)
check(
  TinyPYHomeSwitchState.voice(
    appGroupAvailable: true,
    relayConfigured: true,
    keyboardEnabled: true,
    fullAccess: false,
    voiceEnabled: false,
    microphoneGranted: false
  ) == .editable,
  "voice off is honest and editable"
)
check(
  TinyPYHomeSwitchState.voice(
    appGroupAvailable: true,
    relayConfigured: false,
    keyboardEnabled: true,
    fullAccess: true,
    voiceEnabled: true,
    microphoneGranted: true
  ) == .savedWithNote("当前安装包未开启语音服务", interactive: false),
  "voice disabled when relay is not configured"
)
""",
        encoding="utf-8",
    )
    compile_result = subprocess.run(
        [swiftc, "-swift-version", "6", str(driver), "-o", str(exe)],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert compile_result.returncode == 0, compile_result.stderr
    run_result = subprocess.run(
        [exe], capture_output=True, encoding="utf-8", check=False
    )
    assert run_result.returncode == 0, run_result.stdout + run_result.stderr
