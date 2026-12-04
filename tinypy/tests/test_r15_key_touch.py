"""Round 15: on iOS 18 and later a key takes its touch from a UIKit gesture recognizer.

DragGesture(minimumDistance: 0) reports a touch-down a median 93 ms late on iOS 27, which
swapped or dropped fast taps. Earlier systems keep DragGesture. The Swift is checked by
reading the source (no Swift compiler on the host).
"""

import json
import re
from pathlib import Path

from appium.tinypy import latency

ROOT = Path(__file__).resolve().parents[2]
MODIFIER = ROOT / "uipanel" / "KeyModifier.swift"
GESTURE = ROOT / "uipanel" / "KeyTouchGesture.swift"
CMAKE = ROOT / "uipanel" / "CMakeLists.txt"

# What a release may do and a cancelled touch must not: type, or log a finished touch.
TYPING = (
    "finishTouch(",
    "onTouchEnd(",
    "releaseOrderedKeyPress(",
    "flushOrderedKeyPresses(",
    "onOrderedKeyPress",
    "press()",
    "action.onTap",
    "action.onDoubleTap",
    "action.onLongPress",
    "action.onSwipe",
    "action.onSlide",
    "action.onPress",
    "client.",
    "logKeyTouchFinished(",
)


def swift_function(source: str, signature: str) -> str:
    """The text of a function from `signature` to the next declaration at its indentation."""
    start = source.index(signature)
    indent = len(signature) - len(signature.lstrip())
    following = re.compile(
        rf"\n {{{indent}}}(?://|@|private |func |struct |extension |var |let |override "
        rf"|static |final )"
    )
    end = following.search(source, start + len(signature))
    return source[start : end.start() if end else len(source)]


# The recognizer


def test_the_recognizer_begins_on_touch_down_and_follows_one_touch() -> None:
    gesture = GESTURE.read_text(encoding="utf-8")
    began = swift_function(
        gesture,
        "  override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent) {",
    )

    assert "import UIKit.UIGestureRecognizerSubclass\n" in gesture
    assert "final class KeyTouchRecognizer: UIGestureRecognizer, " in gesture
    # The first touch that lands while none is followed begins the gesture at once.
    assert (
        began.index("if trackedTouch == nil && state == .possible {")
        < began.index("trackedTouch = touch\n")
        < began.index("touchTimestamp = touch.timestamp\n")
        < began.index("state = .began\n")
        < began.index("} else if touch !== trackedTouch {")
        < began.index("ignore(touch, for: event)")
    )
    # Nothing to wait for and no distance to cover.
    for delay in ("asyncAfter", "Timer", "minimumDistance", "allowableMovement"):
        assert delay not in gesture.replace("DragGesture(minimumDistance: 0)", ""), (
            delay
        )
    assert "state = .failed" not in gesture


def test_the_recognizer_moves_ends_and_cancels_with_its_touch_only() -> None:
    gesture = GESTURE.read_text(encoding="utf-8")
    follow = swift_function(gesture, "  private func follow(")

    for phase, state in (
        ("Moved", ".changed"),
        ("Ended", ".ended"),
        ("Cancelled", ".cancelled"),
    ):
        function = swift_function(
            gesture,
            f"  override func touches{phase}(_ touches: Set<UITouch>, with event: UIEvent) {{",
        )
        assert f"super.touches{phase}(touches, with: event)" in function, phase
        assert f"follow(touches, to: {state})" in function, phase
    assert (
        follow.index("guard let touch = trackedTouch, touches.contains(touch) else {")
        < follow.index("if state != .began && state != .changed {")
        < follow.index("touchTimestamp = touch.timestamp\n")
        < follow.index("state = next\n")
    )
    reset = swift_function(gesture, "  override func reset() {")
    assert "super.reset()" in reset and "trackedTouch = nil\n" in reset
    # The time of the touch is still there for the action sent after the touch ended.
    assert "touchTimestamp" not in reset


def test_the_recognizer_never_blocks_delays_or_waits_for_another() -> None:
    gesture = GESTURE.read_text(encoding="utf-8")
    make = swift_function(gesture, "  static func make() -> KeyTouchRecognizer {")

    for setting in (
        "recognizer.cancelsTouchesInView = false",
        "recognizer.delaysTouchesBegan = false",
        "recognizer.delaysTouchesEnded = false",
        "recognizer.delegate = recognizer",
    ):
        assert setting in make, setting
    for signature in (
        "canPrevent(_ preventedGestureRecognizer: UIGestureRecognizer)",
        "canBePrevented(by preventingGestureRecognizer: UIGestureRecognizer)",
    ):
        override = swift_function(gesture, f"  override func {signature} -> Bool {{")
        assert "return false" in override, signature
    simultaneous = gesture[gesture.index("shouldRecognizeSimultaneouslyWith") :]
    assert "return true" in simultaneous[: simultaneous.index("\n  }\n")]
    assert "require(toFail:" not in gesture


def test_the_event_time_comes_from_the_touch_not_from_when_it_was_handled() -> None:
    gesture = GESTURE.read_text(encoding="utf-8")
    time = swift_function(gesture, "  var touchEventTime: Date {")

    assert "ProcessInfo.processInfo.systemUptime - touchTimestamp" in time
    assert "return Date(timeIntervalSinceNow: -age)" in time


# The SwiftUI side of it


def test_the_gesture_hands_each_state_to_its_closure_in_the_keys_coordinates() -> None:
    gesture = GESTURE.read_text(encoding="utf-8")
    declared = gesture.index(
        "struct KeyTouchGesture: UIGestureRecognizerRepresentable {"
    )
    representable = gesture[declared:]
    handle = swift_function(representable, "  func handleUIGestureRecognizerAction(")

    # The protocol is new in iOS 18; the app still runs on 16.3.
    assert gesture[:declared].endswith("@available(iOS 18.0, *)\n")
    assert "func makeUIGestureRecognizer(context: Context) -> KeyTouchRecognizer {" in (
        representable
    )
    assert "return KeyTouchRecognizer.make()" in representable
    assert (
        "func handleUIGestureRecognizerAction(_ recognizer: KeyTouchRecognizer, "
        "context: Context) {"
    ) in representable
    assert re.search(
        r"switch recognizer\.state \{\s*"
        r"case \.began:\s*onStart\(context\.converter\.localLocation, eventTime\)\s*"
        r"case \.changed:\s*onMove\(context\.converter\.localLocation, eventTime\)\s*"
        r"case \.ended:\s*onEnd\(context\.converter\.localLocation, eventTime\)\s*"
        r"case \.cancelled, \.failed:\s*onCancel\(eventTime\)\s*"
        r"default:\s*break\s*\}",
        handle,
    )
    assert "let eventTime = recognizer.touchEventTime" in handle
    # A view's own coordinate space, as DragGesture gives it: never the window's.
    assert "location(in: nil)" not in gesture
    assert "let onCancel: (Date) -> Void" in representable


def test_keys_use_the_recognizer_from_ios_18_and_drag_gesture_before() -> None:
    modifier = MODIFIER.read_text(encoding="utf-8")
    helper = swift_function(modifier, "  private func touchGesture<")
    body = swift_function(modifier, "  func body(content: Content) -> some View {")

    assert "  @ViewBuilder\n  private func touchGesture<" in modifier
    available = helper.index("if #available(iOS 18.0, *) {")
    fallback = helper.index("    } else {\n      target.gesture(\n        DragGesture(")
    assert available < helper.index("KeyTouchGesture(") < fallback
    assert modifier.count("KeyTouchGesture(") == 1
    assert modifier.count("#available(") == 1
    # The fallback is the gesture the keys had, untouched.
    assert (
        "      target.gesture(\n"
        "        DragGesture(minimumDistance: 0)\n"
        "          .onChanged { value in\n"
        "            if !isPressed {\n"
        "              onTouchStart(value.startLocation, value.time)\n"
        "            } else {\n"
        "              traceRestartWhilePressed(value)\n"
        "              lastTouchEventTime = value.time\n"
        "              onTouchMove(value.location)\n"
        "            }\n"
        "          }\n"
        "          .onEnded { value in\n"
        "            onTouchEnd(value.location, value.time)\n"
        "          }\n"
        "      )\n"
    ) in helper[fallback:]
    assert modifier.count("DragGesture(minimumDistance: 0)") == 1
    # The key is placed after the gesture is attached, as before.
    assert (
        "return touchGesture(on: key).position(x: x + width / 2, y: y + height / 2)\n"
        in body
    )
    assert ".gesture(" not in body


def test_the_recognizer_drives_the_same_three_handlers() -> None:
    helper = swift_function(
        MODIFIER.read_text(encoding="utf-8"), "  private func touchGesture<"
    )
    new = helper[: helper.index("    } else {\n      target.gesture(")]

    start = new[new.index("onStart: {") : new.index("onMove: {")]
    # Every touch-down reaches onTouchStart. One on a key whose last touch never ended is
    # traced first, with the record DragGesture's restarts have.
    assert re.search(
        r"onStart: \{ location, eventTime in\s*if isTouchStarted \{.*?"
        r'traceTouch\("key_touch_restart_while_pressed", now, eventTime\)\s*\}\s*'
        r"onTouchStart\(location, eventTime\)\s*\},",
        start,
        re.DOTALL,
    )
    assert re.findall(r"^\s*(\w+) = ", start, re.MULTILINE) == []
    # A move records its event's time first, and only for a key that took the touch.
    assert re.search(
        r"onMove: \{ location, eventTime in\s*(?://[^\n]*\s*)?if isPressed \{\s*"
        r"lastTouchEventTime = eventTime\s*onTouchMove\(location\)\s*\}\s*\},",
        new,
    )
    assert re.search(
        r"onEnd: \{ location, eventTime in\s*onTouchEnd\(location, eventTime\)\s*\},",
        new,
    )
    assert re.search(
        r"onCancel: \{ eventTime in\s*onTouchCancel\(eventTime\)\s*\}\s*\)", new
    )


# A cancelled touch


def test_a_cancelled_touch_resets_the_key_and_types_nothing() -> None:
    modifier = MODIFIER.read_text(encoding="utf-8")
    cancel = swift_function(modifier, "  private func onTouchCancel(")
    reset = swift_function(modifier, "  private func resetTouch(")
    finish = swift_function(modifier, "  private func finishTouch(")

    assert (
        cancel.index('traceTouch("key_touch_cancelled"')
        < cancel.index("clearBubble()")
        < cancel.index("resetTouch()")
    )
    for call in TYPING:
        assert call not in cancel, call
        assert call not in reset, call
    # The queued press is dropped, the key is released and its state cleared.
    assert reset.index("cancelOrderedKeyPress()") < reset.index("isPressed = false")
    # Ending the press is not typing: it stops a repeating backspace and ends Shift's press.
    assert "if isTouchAccepted {\n      action.onRelease?()\n    }\n" in reset
    assert set(re.findall(r"^    (\w+) = ", reset, re.MULTILINE)) == {
        "isTouchAccepted",
        "isTouchStarted",
        "isPressed",
        "startLocation",
        "lastLocation",
        "didTriggerLongPress",
        "didMoveFarEnough",
        "slideActivated",
        "bubbleHighlight",
        "touchDownEventTime",
        "lastTouchEventTime",
        "timerFiredDuringTouch",
        "didLogTouchRestart",
    }
    # A release runs the same reset and nothing of it twice.
    assert finish.count("resetTouch()") == 1
    assert "action.onRelease" not in finish and "isPressed = false" not in finish
    assert modifier.count("action.onRelease?()") == 1


def test_the_cancel_record_is_read_as_an_event_of_its_own() -> None:
    line = json.dumps(
        {
            "eventMessage": "event=key_touch_cancelled t_ns=9000 event_ns=8990 kx=187 ky=92",
            "processID": 7,
        }
    )

    events = latency.parse_ndjson(line)

    assert events == [latency.Event("key_touch_cancelled", 9000, 7)]
    touches = latency.summarize(events)["touches"]
    assert (touches["count"], touches["unreadable"]) == (0, 0)


# The bubble


def test_the_bubble_never_takes_a_touch_meant_for_a_key() -> None:
    # The bubble covers the pressed key and the key above it until the next frame is drawn.
    # A touch landing there in that time (a doubled letter, n then j) went to the bubble.
    for name in ("Keyboard.swift", "Numpad.swift"):
        source = (ROOT / "uipanel" / name).read_text(encoding="utf-8")
        assert source.count("BubbleView(") == 1, name
        assert re.search(
            r"BubbleView\([^()]*\)\s*(?://[^\n]*\s*)?\.allowsHitTesting\(false\)\n",
            source,
        ), name
    bubble = (ROOT / "uipanel" / "Bubble.swift").read_text(encoding="utf-8")
    for handler in (".gesture(", "onTapGesture", "onLongPressGesture", "Button("):
        assert handler not in bubble, handler


# The build


def test_the_new_file_is_built_and_keeps_to_the_line_length() -> None:
    sources = CMAKE.read_text(encoding="utf-8")
    listed = sources[sources.index("add_library(KeyboardUI STATIC") :]
    listed = listed[: listed.index(")")].split()

    assert "KeyTouchGesture.swift" in listed
    assert listed.index("KeyModifier.swift") < listed.index("KeyTouchGesture.swift")
    for path in (GESTURE, MODIFIER):
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            assert len(line) <= 100, f"{path.name}:{number}"
            assert line == line.rstrip(), f"{path.name}:{number}"
            assert "\t" not in line, f"{path.name}:{number}"
            # No statement ends in a semicolon (comments may use one).
            assert ";" not in line.split("//")[0], f"{path.name}:{number}"
