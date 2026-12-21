"""KB22/KB23 host tests: exclusive access to the input gate, refused touches without feedback,
single-action long-press, iOS 16.3-17 Shift cancellation, and the keyboard-switch key."""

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
# Exclusive access: nothing a mutating gate method calls may touch the gate
# ---------------------------------------------------------------------------


def block(source: str, start: int, opening: str = "{", closing: str = "}") -> str:
    """The balanced block whose first `opening` is at or after `start`."""
    begin = source.index(opening, start)
    depth = 0
    for index in range(begin, len(source)):
        depth += {opening: 1, closing: -1}.get(source[index], 0)
        if depth == 0:
            return source[begin : index + 1]
    raise AssertionError("unbalanced block")


def members(source: str) -> dict[str, str]:
    """Bodies of the controller's functions and computed properties, by name."""
    found: dict[str, str] = {}
    pattern = r"^  [^\n/]*\b(?:func (\w+)[(<]|var (\w+): [^\n={]+\{)"
    for match in re.finditer(pattern, source, re.MULTILINE):
        start = match.end() - 1
        if match.group(1):
            start = source.index(block(source, start, "(", ")"), start)
            start += len(block(source, start, "(", ")"))
        name = match.group(1) or match.group(2)
        found[name] = found.get(name, "") + block(source, start)
    return found


def closures_passed_to_the_gate(source: str, gate: str) -> list[tuple[str, str]]:
    mutating = set(re.findall(r"mutating func (\w+)", gate))
    found = []
    for match in re.finditer(r"\binputQueue\.(\w+)\(", source):
        if match.group(1) not in mutating:
            continue
        arguments = block(source, match.end() - 1, "(", ")")
        end = match.end() - 1 + len(arguments)
        closures = arguments[arguments.index("{") :] if "{" in arguments else ""
        if re.match(r" *\{", source[end:]) and not re.search(
            r"\b(if|guard|while|switch)\b[^\n]*$", source[: match.start()]
        ):
            closures += block(source, end)
        if closures:
            found.append((match.group(1), closures))
    return found


def reachable(source: str, closure: str) -> dict[str, str]:
    """The closure and every controller member it can run, directly or through another."""
    known = members(source)
    seen = {"closure": closure}
    todo = [closure]
    while todo:
        for name in re.findall(r"\b[A-Za-z_]\w*\b", todo.pop()):
            if name in known and name not in seen:
                seen[name] = known[name]
                todo.append(known[name])
    return seen


def test_no_closure_given_to_a_mutating_gate_method_touches_the_gate() -> None:
    """Swift ends the process on overlapping access: FX22 Critical 1."""
    gate = without_comments(GATE.read_text(encoding="utf-8"))
    ctrl = without_comments(controller())
    takes_closure = {
        name
        for name in re.findall(r"mutating func (\w+)", gate)
        if "->" in block(gate, gate.index(f"func {name}("), "(", ")")
    }
    assert takes_closure == {"didAppear", "resolve"}
    passed = closures_passed_to_the_gate(ctrl, gate)
    assert sorted(name for name, _ in passed) == ["didAppear", "resolve"]
    for method, closure in passed:
        for name, body in reachable(ctrl, closure).items():
            assert "inputQueue" not in body, f"{method}: {name}"

    # The check sees through helpers, which is where the crash was hidden.
    host_read = "return hostRead(TinyPYSafeDocumentIdentifier("
    assert ctrl.count(host_read) == 1
    broken = ctrl.replace(host_read, "_ = inputQueue.phase\n    " + host_read)
    for _, closure in closures_passed_to_the_gate(broken, gate):
        assert any("inputQueue" in body for body in reachable(broken, closure).values())


def test_gate_binds_a_press_only_to_the_identifier_read_when_it_was_pressed() -> None:
    gate = without_comments(GATE.read_text(encoding="utf-8"))
    ownership = block(gate, gate.index("enum Ownership"))
    assert re.findall(r"case (\w+)", ownership) == [
        "none",
        "unprovedBeforeAppear",
        "owned",
    ]
    assert re.findall(r"ownership = \.owned\(([^)]*)\)", gate) == [
        "snapshot.identifier"
    ]
    enqueue = swift_function(gate, "  mutating func enqueue(")
    assert enqueue.index("if snapshot.identifier.isEmpty {") < enqueue.index(
        "ownership = .owned("
    )
    # No identity of our own making.
    for source in (gate, without_comments(controller())):
        assert not re.search(r"local(Identi|Mint)|LocalIdenti|LocalEdit", source)


# ---------------------------------------------------------------------------
# A touch that will be refused gives no feedback; asking changes nothing
# ---------------------------------------------------------------------------


def test_touch_while_not_ready_asks_without_side_effects_and_before_feedback() -> None:
    ctrl = without_comments(controller())
    check = members(ctrl)["canAcceptTouch"]
    for condition in (
        "acceptsFcitxCommands",
        "hasAppearedForCurrentAppearance",
        "!isAwaitingAppearance",
        "!currentDocumentIdentifier().isEmpty",
    ):
        assert condition in check
    assert set(re.findall(r"(\w+)\(", check)) == {"currentDocumentIdentifier"}
    assert not re.search(r"[^=!<>]=[^=]", check)

    vk = read_ui("VirtualKeyboard.swift")
    assert "public var canAcceptTouch: (@MainActor () -> Bool)?" in vk

    mod = read_ui("KeyModifier.swift")
    start = swift_function(mod, "  private func onTouchStart(")
    assert start.index("vm.canAcceptTouch?()") < start.index("isTouchAccepted = true")
    assert start.index("isTouchAccepted = true") < start.index("vm.keyTouchDown()")
    assert start.index("isTouchAccepted = true") < start.index("isPressed = true")
    assert start.index("isTouchAccepted = true") < start.index("vm.setBubble(")
    # Keys must remain hit-testable so a touch right after the identifier appears is accepted
    # before the 200 ms poll tick runs; refused touches return before press feedback.
    body = swift_function(mod, "  func body(content: Content) -> some View")
    assert ".allowsHitTesting(isReady)" not in body
    assert ".opacity(isDimmed ? 0.45 : 1)" in body


# ---------------------------------------------------------------------------
# The keyboard-switch key belongs to the controller on screen
# ---------------------------------------------------------------------------


def test_switch_key_is_wired_to_the_controller_that_is_appearing() -> None:
    """Build 5601: after switching away and back once, 0 of 20 taps on the globe key worked.
    The button was wired only when it was made, while the global still named the old controller."""
    ctrl = without_comments(controller())
    appear = swift_function(ctrl, "  override func viewWillAppear(")
    assert appear.count("inputModeSwitchController = self") == 1
    assert appear.index("inputModeSwitchController = self") < appear.index(
        "installHostingController()"
    )
    assert "installHostingController()" not in members(ctrl)["viewDidLoad"]

    keys = read_ui("Key.swift")
    assert "public weak var inputModeSwitchController: UIInputViewController?" in keys
    button = swift_function(
        keys, "private struct InputModeSwitchButton: UIViewRepresentable"
    )
    for signature in ("func makeUIView(", "func updateUIView("):
        wired = block(button, button.index(signature))
        assert "button.syncTarget(inputModeSwitchController)" in wired, signature
    sync = block(button, button.index("func syncTarget("))
    assert button.count("addTarget(") == sync.count("addTarget(") == 1
    assert (
        sync.index("guard wiredController !== controller")
        < sync.index("removeTarget(")
        < sync.index("wiredController = controller")
        < sync.index("addTarget(")
    )


def test_a_controller_that_disappears_late_leaves_its_successor_alone() -> None:
    ctrl = without_comments(controller())
    disappear = members(ctrl)["viewWillDisappear"]

    # Switch key: nothing on the way out names it, and the two places that set it need a view
    # that is appearing or on screen.
    leaving = reachable(ctrl, disappear)
    leaving["deinit"] = block(ctrl, ctrl.index("  deinit {"))
    for name, body in leaving.items():
        assert "inputModeSwitchController" not in body, name
    setters = {
        name
        for name, body in members(ctrl).items()
        if re.search(r"inputModeSwitchController\s*=[^=]", body)
    }
    assert setters == {"viewWillAppear", "refreshNextKeyboardKey"}
    refresh = members(ctrl)["refreshNextKeyboardKey"]
    assert refresh.index(
        "guard Self.keysOwner === self, hasAppearedForCurrentAppearance, hostingController"
    ) < refresh.index("inputModeSwitchController = self")
    assert disappear.index("hasAppearedForCurrentAppearance = false") < disappear.index(
        "super.viewWillDisappear("
    )

    # The view model is shared too: only the last controller to appear may turn its keys off.
    assert "Self.keysOwner = self" in members(ctrl)["viewWillAppear"]
    assert len(re.findall(r"keysOwner = ", ctrl)) == 1
    guarded = block(disappear, disappear.index("if Self.keysOwner === self"))
    assert "vm.canAcceptTouch = nil" in guarded
    assert disappear.count("vm.canAcceptTouch") == 1
    ready = members(ctrl)["setKeysReady"]
    assert ready.index("guard Self.keysOwner === self else { return }") < ready.index(
        "vm.setKeysReady("
    )


class TouchModel:
    """ViewModel's shared touch collection, with KeyModifier's and the keyboard view's clean-up."""

    def __init__(self) -> None:
        self.session = 0
        self.next_id = 0
        self.presses: dict[int, str] = {}
        self.shifts: set[int] = set()
        self.layer = "default"
        self.bubble = ""
        self.typed = ""

    def clear(self) -> None:
        if self.shifts:
            self.layer = "default"
        self.presses.clear()
        self.shifts.clear()
        self.bubble = ""

    def appear(self) -> int:
        self.session += 1
        self.clear()
        return self.session

    def view_gone(self, session: int) -> None:
        if session == self.session:
            self.clear()

    def touch(self, key: str) -> tuple[int, int, str]:
        self.next_id += 1
        self.bubble = key
        if key == "shift":
            self.shifts.add(self.next_id)
            self.layer = "shift"
        else:
            self.presses[self.next_id] = key
        return (self.session, self.next_id, key)

    def end_shift(self, touch_id: int, *, cancelled: bool) -> None:
        if touch_id not in self.shifts:
            return
        self.shifts.remove(touch_id)
        if cancelled and not self.shifts:
            self.layer = "default"

    def cancel(self, touch: tuple[int, int, str]) -> None:
        session, touch_id, key = touch
        if session == self.session:
            self.bubble = ""
            if key == "shift":
                self.end_shift(touch_id, cancelled=True)
        self.presses.pop(touch_id, None)
        self.end_shift(touch_id, cancelled=False)

    def release(self, touch: tuple[int, int, str]) -> None:
        session, touch_id, _ = touch
        if session == self.session:
            self.bubble = ""
            self.typed += self.presses.pop(touch_id, "")
        self.end_shift(touch_id, cancelled=False)


def test_old_view_going_away_late_keeps_the_touches_of_the_new_keyboard() -> None:
    for old_key in ("q", "shift"):
        m = TouchModel()
        old = m.appear()
        held_on_old = m.touch(old_key)
        m.appear()
        assert m.presses == {} and m.layer == "default"
        shift = m.touch("shift")
        m.release(shift)
        letter = m.touch("A")

        # The old SwiftUI view disappears now: each key still held, then the view itself.
        m.cancel(held_on_old)
        m.view_gone(old)
        assert m.bubble == "A"
        assert m.layer == "shift"
        m.release(letter)
        assert m.typed == "A"

    # A view that is still the current one does clear what it registered.
    m = TouchModel()
    current = m.appear()
    m.touch("a")
    m.touch("shift")
    m.view_gone(current)
    assert m.presses == {} and m.shifts == set() and m.layer == "default"


def test_touch_cleanup_is_tied_to_the_appearance_that_registered_the_touch() -> None:
    vk = read_ui("VirtualKeyboard.swift")
    begin = swift_function(vk, "  public func beginTouchSession(")
    assert begin.index("touchSession += 1") < begin.index("clearActiveTouches()")
    assert len(re.findall(r"touchSession \+= 1", vk)) == 1
    end = swift_function(vk, "  func endTouchSession(")
    assert end.index("guard session == touchSession else { return }") < end.index(
        "clearActiveTouches()"
    )
    # The view knows its session from the start and never clears without naming it.
    view = vk[vk.index("public struct VirtualKeyboardView: View") :]
    assert "public init(touchSession: Int) {" in view
    assert "clearActiveTouches()" not in view
    assert "viewModel.endTouchSession(touchSession)" in block(
        view, view.index(".onDisappear {")
    )
    shift = swift_function(vk, "  func endShiftPress(")
    assert shift.index(
        "guard let press = shiftPresses.removeValue(forKey: id) else { return }"
    ) < shift.index('setLayer("default")')

    ctrl = without_comments(controller())
    appear = swift_function(ctrl, "  override func viewWillAppear(")
    assert appear.index("vm.beginTouchSession()") < appear.index(
        "installHostingController()"
    )
    install = members(ctrl)["installHostingController"]
    assert "VirtualKeyboardView(touchSession: vm.touchSession)" in install

    mod = read_ui("KeyModifier.swift")
    assert "private var ownsTouch: Bool { touchSession == vm.touchSession }" in mod
    start = swift_function(mod, "  private func onTouchStart(")
    assert start.index("touchSession = vm.touchSession") < start.index("if disable {")
    cancel = swift_function(mod, "  private func onTouchCancel(")
    owned = block(cancel, cancel.index("if ownsTouch {"))
    assert "clearBubble()" in owned and "action.onCancel?()" in owned
    assert cancel.count("clearBubble()") == cancel.count("action.onCancel?()") == 1
    # A repeating Backspace still stops, whoever owns the shared state.
    assert "resetTouch()" in cancel.replace(owned, "")
    finish = swift_function(mod, "  private func finishTouch(")
    assert finish.index("if !ownsTouch {") < finish.index(
        "vm.releaseOrderedKeyPress(id)"
    )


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
    assert "clearActiveTouches()" in swift_function(vk, "  func endTouchSession(")
    assert "viewModel.endTouchSession(touchSession)" in vk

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


def test_a_late_view_repeats_no_delete_and_ends_no_recording() -> None:
    key = (ROOT / "uipanel/Key.swift").read_text(encoding="utf-8")
    start = key[key.index("func startDelete()") : key.index("func stopDelete()")]
    assert "let touchSession = vm.touchSession" in start
    assert start.index("touchSession == vm.touchSession else { return }") < start.index(
        'client.keyPressed("", "Backspace")'
    )
    voice = (ROOT / "keyboard/Voice/VoiceCapture.swift").read_text(encoding="utf-8")
    press = voice[voice.index("onPress: {") : voice.index("onSwipe:")]
    assert "pressSession = vm.touchSession" in press
    release = voice[voice.index("onRelease: {") :][:160]
    assert "pressSession == vm.touchSession { voice.finish() }" in release
