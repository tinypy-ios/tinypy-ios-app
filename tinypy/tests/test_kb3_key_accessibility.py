"""Check that key accessibility uses cap geometry and the normal key action."""

from pathlib import Path

import pytest
from test_r10_safe_traits import swift_function, without_comments

UI = Path(__file__).resolve().parents[2] / "uipanel"


def read(name: str) -> str:
    return without_comments((UI / name).read_text(encoding="utf-8"))


def test_accessibility_key_uses_cap_margins_and_ignores_child_content() -> None:
    frame = swift_function(
        read("Key.swift"), "private struct KeycapAccessibility: View"
    )
    modifier = read("KeyModifier.swift")
    for margin in (
        "hMargin ?? (modernPhoneKeycaps ? modernPhoneKeyColumnGap : columnGap)",
        "vMargin ?? (modernPhoneKeycaps ? modernPhoneKeyRowGap : rowGap)",
    ):
        assert margin in frame and margin in modifier
    for dimension in (
        "max(0, width - horizontalGap)",
        "max(0, height - verticalGap)",
        ".position(x: x + width / 2, y: y + height / 2)",
    ):
        assert dimension in frame and dimension in modifier
    assert ".accessibilityElement(children: .ignore)" in frame
    assert ".accessibilityValue(Text(verbatim: value))" in frame
    assert ".accessibilityAddTraits(.isKeyboardKey)" in frame
    assert ".accessibilityRespondsToUserInteraction(true)" in frame
    assert ".accessibilityAction { activate() }" in frame
    assert ".allowsHitTesting(false)" in frame


@pytest.mark.parametrize(
    ("view", "identifier", "label", "action"),
    [
        ("SpaceView", "Space", '"空格"', 'client.keyPressed(" ", "")'),
        ("BackspaceView", "Backspace", '"删除"', 'client.keyPressed("", "Backspace")'),
        ("EnterView", "Return", '"换行"', r'client.keyPressed("\r", "Enter")'),
        ("GlobeView", "Globe", '"下一个输入法"', "client.globe()"),
    ],
)
def test_keycap_element_and_touch_share_the_action(
    view: str, identifier: str, label: str, action: str
) -> None:
    keys = read("Key.swift")
    key = swift_function(keys, f"struct {view}: View")
    assert keys.count(f'"TinyPYKey-{identifier}"') == 1
    assert f'identifier: "TinyPYKey-{identifier}"' in key
    assert label in key
    assert key.index(".accessibilityHidden(true)") < key.index("KeycapAccessibility(")
    assert "x: x, y: y, width: width, height: height" in key
    assert "onTap: { activate() }" in key
    assert "activate: activate" in key
    assert action in swift_function(key, "  private func activate(")


def test_native_globe_keeps_the_system_touch_action_and_uses_the_cap_frame() -> None:
    keys = read("Key.swift")
    native = swift_function(
        keys, "private struct InputModeSwitchButton: UIViewRepresentable"
    )
    globe = swift_function(keys, "struct NextKeyboardView: View")
    assert 'button.accessibilityIdentifier = "TinyPYNextKeyboard"' in native
    assert 'button.accessibilityLabel = "下一个输入法"' in native
    assert "button.isAccessibilityElement = true" in native
    assert "button.accessibilityTraits.insert(.keyboardKey)" in native
    assert "bounds.insetBy(dx: horizontalGap / 2, dy: verticalGap / 2)" in native
    assert "UIAccessibility.convertToScreenCoordinates(keycap, in: self)" in native
    assert "controller.advanceToNextInputMode()" in native
    assert "#selector(UIInputViewController.handleInputModeList(from:with:))" in native
    assert "for: .allTouchEvents" in native
    assert (
        "horizontalGap: modernPhoneKeycaps ? modernPhoneKeyColumnGap : columnGap"
        in globe
    )
    assert "verticalGap: modernPhoneKeycaps ? modernPhoneKeyRowGap : rowGap" in globe
    assert globe.index(".accessibilityHidden(true)") < globe.index(
        "InputModeSwitchButton("
    )


def test_space_announces_the_mode_separately_from_the_key_label() -> None:
    space = swift_function(read("Key.swift"), "struct SpaceView: View")
    assert 'identifier: "TinyPYKey-Space", label: "空格", value: label' in space
