"""KB22 host tests: local identity for unidentified fields, early 0.3 s touch, single-action
long-press, and iOS 16.3-17 Shift cancellation."""

from __future__ import annotations

import re
from pathlib import Path

from test_r10_safe_traits import controller, swift_function, without_comments

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "uipanel"
GATE = ROOT / "keyboard" / "QueuedInputGate.swift"


def read_ui(name: str) -> str:
    return without_comments((UI / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Item 1 & Item 2: Local identity, no previous-field inheritance, Pinyin on unidentified fields
# ---------------------------------------------------------------------------


def test_gate_never_inherits_previous_focused_field_and_tracks_local_identity() -> None:
    gate = without_comments(GATE.read_text(encoding="utf-8"))
    assert "case anchoredToFocused" not in gate
    assert "activeLocalIdentifier" in gate
    assert "resolveDocumentIdentifier(" in gate
    assert "seenRealIdentifiers" in gate
    assert "adoptedLocalByReal" in gate


def test_unidentified_field_uses_engine_local_identity_not_raw_letter_fallback() -> None:
    ctrl = without_comments(controller())
    assert "unidentifiedFieldReady" not in ctrl
    key_pressed = swift_function(ctrl, "  public func keyPressed(")
    assert "performForwardedKey(" not in key_pressed

    fallback = swift_function(ctrl, "  private func scheduleKeysReadyFallback(")
    assert "allowLocalMint: true" in fallback
    assert "focusInputContext(" in fallback
    assert "setKeysReady(true)" in fallback
    assert "Self.keysFallbackReadyDelay" in fallback


# ---------------------------------------------------------------------------
# Item 3: First 0.3 s touch probes readiness; provable press delivers, unprovable gives no feedback
# ---------------------------------------------------------------------------


def test_early_touch_probes_readiness_and_suppresses_unprovable_feedback() -> None:
    ctrl = without_comments(controller())
    probe = swift_function(ctrl, "  private func tryPrepareForTouch(")
    assert "acceptsFcitxCommands" in probe
    assert "hasAppearedForCurrentAppearance" in probe
    assert "currentDocumentIdentifier()" in probe
    assert "updateInputDocument(" in probe

    vk = read_ui("VirtualKeyboard.swift")
    assert "public var tryPrepareForTouch: (@MainActor () -> Bool)?" in vk

    mod = read_ui("KeyModifier.swift")
    start = swift_function(mod, "  private func onTouchStart(")
    assert "vm.tryPrepareForTouch?()" in start
    assert start.index("vm.tryPrepareForTouch?()") < start.index("isTouchAccepted = true")
    assert start.index("isTouchAccepted = true") < start.index("vm.keyTouchDown()")
    assert start.index("isTouchAccepted = true") < start.index("isPressed = true")
    assert start.index("isTouchAccepted = true") < start.index("vm.setBubble(")
    # Keys must remain hit-testable so a touch right after viewDidAppear can prove ownership
    # before the 200 ms poll tick runs; unprovable touches return before press feedback.
    body = swift_function(mod, "  func body(content: Content) -> some View")
    assert ".allowsHitTesting(isReady)" not in body
    assert ".opacity(isDimmed ? 0.45 : 1)" in body


# ---------------------------------------------------------------------------
# Item 4: One touch, one action on long-press menu/browser keys
# ---------------------------------------------------------------------------


def test_late_timer_on_immediate_long_press_key_never_also_fires_tap() -> None:
    mod = read_ui("KeyModifier.swift")
    finish = swift_function(mod, "  private func finishTouch(")
    short_branch = finish[finish.index("if didMoveFarEnough {") :]
    assert "action.onLongPress == nil" in short_branch
    assert "action.onHoldEnd == nil" in short_branch
    assert "action.onTap != nil" in short_branch
    assert "isShortTouch(dx, dy, eventTime)" in short_branch

    # Simulate the exact sequence: onTimer fires at 0.3 s, then release arrives with short event_ms.
    def run_touch(
        *,
        has_cells: bool,
        has_long_press: bool,
        has_hold_end: bool,
        has_tap: bool,
        has_slide: bool = False,
        event_ms: int = 80,
        timer_fired: bool = True,
    ) -> tuple[list[str], str]:
        actions: list[str] = []
        did_trigger_long_press = False
        if timer_fired and (has_cells or has_long_press or has_slide):
            did_trigger_long_press = True
            if not has_cells and has_long_press:
                actions.append("onLongPress")

        is_short = 0 <= event_ms < 300
        if did_trigger_long_press and has_cells:
            if is_short:
                actions.append("onTap")
                return actions, "late-tap"
            actions.append("onLongPress")
            return actions, "hold"
        if not did_trigger_long_press:
            if has_tap:
                actions.append("onTap")
                return actions, "tap"
            return actions, "none"
        if not has_long_press and not has_hold_end and has_tap and is_short:
            actions.append("onTap")
            return actions, "late-tap"
        if has_hold_end:
            actions.append("onHoldEnd")
        return actions, ("hold" if has_long_press else "none")

    # 中／英, Globe, 123 (browser), #+= (browser): onTimer already opened menu/browser -> NO second tap!
    for key_name in ("中／英", "Globe", "123", "#+="):
        actions, outcome = run_touch(
            has_cells=False, has_long_press=True, has_hold_end=False, has_tap=True
        )
        assert actions == ["onLongPress"], key_name
        assert outcome == "hold", key_name

    # Space: onTimer did nothing -> quick tap recovers Space; genuine hold does nothing.
    assert run_touch(
        has_cells=False,
        has_long_press=False,
        has_hold_end=False,
        has_tap=True,
        has_slide=True,
        event_ms=80,
    ) == (["onTap"], "late-tap")
    assert run_touch(
        has_cells=False,
        has_long_press=False,
        has_hold_end=False,
        has_tap=True,
        has_slide=True,
        event_ms=500,
    ) == ([], "none")

    # Letter with bubble cells / Return with 换行: bubble preview only -> quick tap recovers tap.
    assert run_touch(
        has_cells=True,
        has_long_press=True,
        has_hold_end=False,
        has_tap=True,
        event_ms=80,
    ) == (["onTap"], "late-tap")
    assert run_touch(
        has_cells=True,
        has_long_press=True,
        has_hold_end=False,
        has_tap=True,
        event_ms=500,
    ) == (["onLongPress"], "hold")


# ---------------------------------------------------------------------------
# Item 5: Shift cancellation on iOS 16.3-17 (DragGesture) and keyboard disappearance
# ---------------------------------------------------------------------------


def test_drag_gesture_and_disappearance_cancel_outstanding_shift_presses() -> None:
    mod = read_ui("KeyModifier.swift")
    assert "@GestureState private var isDragGestureActive = false" in mod
    helper = swift_function(mod, "  private func touchGesture<")
    fallback = helper[helper.index("} else {") :]
    assert ".updating($isDragGestureActive)" in fallback
    assert ".onChange(of: isDragGestureActive)" in fallback
    assert "onTouchCancel()" in fallback

    body = swift_function(mod, "  func body(content: Content) -> some View")
    assert ".onDisappear" in body
    assert "onTouchCancel()" in body

    vk = read_ui("VirtualKeyboard.swift")
    clear_touches = swift_function(vk, "  public func clearActiveTouches(")
    assert "shiftPresses.removeAll()" in clear_touches
    assert "orderedKeyPresses.removeAll()" in clear_touches
    assert "orderedKeyPressOrder.removeAll()" in clear_touches
    assert 'layer = "default"' in clear_touches
    assert "viewModel.clearActiveTouches()" in vk

    ctrl = without_comments(controller())
    disappear = swift_function(ctrl, "  override func viewWillDisappear(")
    assert "vm.clearActiveTouches()" in disappear

    # Swift formatting hygiene on all owned Swift files.
    for rel in (
        "keyboard/QueuedInputGate.swift",
        "keyboard/KeyboardViewController.swift",
        "uipanel/KeyModifier.swift",
        "uipanel/Key.swift",
        "uipanel/KeyTouchGesture.swift",
        "uipanel/VirtualKeyboard.swift",
    ):
        path = ROOT / rel
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            assert len(line) <= 100, f"{rel}:{lineno} exceeds 100 cols ({len(line)})"
            assert not line.endswith(" "), f"{rel}:{lineno} has trailing space"
            assert "\t" not in line, f"{rel}:{lineno} has tab"
            assert not re.search(r";\s*$", line.split("//", 1)[0]), (
                f"{rel}:{lineno} ends with semicolon"
            )
