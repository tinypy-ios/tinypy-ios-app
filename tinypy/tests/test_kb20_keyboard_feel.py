"""Check the shared key path and the pinned fcitx-rime ToggleAction contract."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_light_feedback_once_per_accepted_touch_not_repeat():
    vm = read("uipanel/VirtualKeyboard.swift")
    keys = read("uipanel/KeyModifier.swift")
    assert vm.count("UIImpactFeedbackGenerator(style: .light)") == 1
    assert vm.count("impact?.prepare()") == 1
    setup = vm.split("func configureHaptics")[1].split("func keyTouchDown")[0]
    assert setup.index("if hapticsEnabled && impact == nil") < setup.index(
        "UIImpactFeedbackGenerator("
    )
    fire = vm.split("func keyTouchDown() {")[1].split("\n  }")[0]
    assert fire.strip() == "if hapticsEnabled { impact?.impactOccurred() }"
    assert vm.count(".impactOccurred()") == keys.count("vm.keyTouchDown()") == 1
    start = keys.split("private func onTouchStart")[1].split("\n  }")[0]
    assert (
        start.index("if isTouchStarted")
        < start.index("if disable")
        < start.index("vm.keyTouchDown()")
    )
    assert start.index("vm.keyTouchDown()") < start.index("vm.keyPressTracker.press(")
    assert "onTouchStart(location, eventTime)" in keys
    assert "onTouchStart(value.startLocation, value.time)" in keys


def test_full_access_and_default_on_file_contract():
    vm = read("uipanel/VirtualKeyboard.swift")
    app = read("src/KeyboardFeelSettingsView.swift")
    for source in (app, vm):
        assert 'appGroup.appendingPathComponent("tinypy.hapticEnabled")' in source
        assert '(try? String(contentsOf: setting, encoding: .utf8)) != "0"' in source
    assert 'try (value ? "1" : "0").write(to: setting, atomically: true' in app
    assert "允许完全访问" in app
    assert "let fullAccess = cli.hasKeyboardFullAccess()" in vm
    assert "vm.configureHaptics(fullAccess: fullAccess)" in vm
    assert "hapticsEnabled = fullAccess\n    if fullAccess && appGroupAvailable {" in vm
    appear = read("keyboard/KeyboardViewController.swift").split(
        "override func viewWillAppear"
    )[1]
    assert "KeyboardUI.setClient(self)" in appear.split("\n  }")[0]


def test_script_switch_on_toolbar_and_language_menu():
    vm = read("uipanel/VirtualKeyboard.swift")
    toolbar = read("uipanel/Toolbar.swift")
    custom = read("tinypy/rime-config/custom/rime_ice.custom.yaml")
    assert "name: traditionalization\n      states: [ 简, 繁 ]" in custom
    assert 'actions.first { $0.desc == "简 → 繁" || $0.desc == "繁 → 简" }' in vm
    assert 'action.desc == "简 → 繁" ? "切换到繁体" : "切换到简体"' in vm
    assert "[inputContext] in activateStatusAreaAction(inputContext, action.id)" in vm
    assert "scriptItems + [" in vm
    button = toolbar.split("if let action = viewModel.scriptAction")[1].split(
        "} else {"
    )[0]
    assert 'Text(simplified ? "简" : "繁")' in button
    assert ".frame(width: width / 7," in button
    assert "activateStatusAreaAction(viewModel.inputContext, action.id)" in button


def test_script_toggle_persists_only_verified_change_and_restores_session():
    cpp = read("uipanel/uipanel.cpp")
    bridge = read("uipanel/keyboardui.swift")
    assert '"fcitx-rime-rime_ice-traditionalization"' in cpp
    dispatch = cpp.split("void activateStatusAreaAction(")[1]
    assert (
        dispatch.index("findInputContext")
        < dispatch.index("ic->hasFocus()")
        < dispatch.index("fcitx::toggleScript")
    )
    toggle = cpp.split("void toggleScript(")[1].split("\n}")[0]
    assert toggle.index("choice = 1 - before") < toggle.index("action->activate(ic)")
    assert toggle.index("if (scriptValue(action, ic) == choice)") < toggle.index(
        "KeyboardUI::saveTraditionalization"
    )
    assert "choice = previous" in toggle
    assert "static int choice = KeyboardUI::savedTraditionalization()" in cpp
    assert "action == script && scriptChoice() >= 0" in cpp
    assert "current >= 0 && current != scriptChoice()" in cpp
    assert cpp.index("action->activate(&ic)") < cpp.index(
        "actions.append(convertAction(action, &ic))"
    )
    assert (
        'UserDefaults.standard.set(enabled, forKey: "tinypy.traditionalization")'
        in bridge
    )
    assert (
        'UserDefaults.standard.object(forKey: "tinypy.traditionalization") as? Bool'
        in bridge
    )
