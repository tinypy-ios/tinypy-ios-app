"""Round 9: a short tap keeps its letter, and every finished touch leaves a trace record.

The Swift is checked by reading the source (no Swift compiler on the host); the parser of
the trace records (appium/tinypy/latency.py) is run on synthetic log lines.
"""

import json
import re
from pathlib import Path

from appium.tinypy import latency

ROOT = Path(__file__).resolve().parents[2]
KEY = ROOT / "uipanel" / "Key.swift"
MODIFIER = ROOT / "uipanel" / "KeyModifier.swift"


def swift_function(source: str, signature: str) -> str:
    """The text of a function from `signature` to the next declaration at its indentation."""
    start = source.index(signature)
    indent = len(signature) - len(signature.lstrip())
    following = re.compile(
        rf"\n {{{indent}}}(?://|@|private |func |struct |extension |var |let )"
    )
    end = following.search(source, start + len(signature))
    return source[start : end.start() if end else len(source)]


def view(source: str, name: str) -> str:
    start = source.index(f"struct {name}: View {{")
    return source[start : source.index("\n}\n", start)]


def ndjson(*rows: tuple[int, str]) -> str:
    return "\n".join(
        json.dumps(
            {
                "eventMessage": message,
                "subsystem": latency.SUBSYSTEM,
                "category": latency.CATEGORY,
                "processID": pid,
            }
        )
        for pid, message in rows
    )


def touch(
    t_ns: int, event_ms: int, processing_ms: int, timer: int, outcome: str
) -> str:
    return (
        f"event=key_touch_finished t_ns={t_ns} event_ms={event_ms} "
        f"processing_ms={processing_ms} timer={timer} outcome={outcome}"
    )


# Keys with no effective long press


def test_a_key_without_long_press_cells_passes_no_long_press_action() -> None:
    """Gate review, round 6: 26 keys of the number layer and 26 of the symbol layer have no
    cells. Their closure found no cell to perform, and the timer had cancelled the key."""
    key_view = view(KEY.read_text(encoding="utf-8"), "KeyView")

    assert re.search(
        r"onLongPress: !longPressCells\.isEmpty\s*"
        r"\? \{ \(highlight: Int\) in\b.*?\}\s*: nil,",
        key_view,
        re.DOTALL,
    )
    assert "onLongPress: {" not in key_view
    # With no cells the key has no bubble items either, so the timer's guard
    # (no items, no long-press action, no slide) leaves the key its tap.
    assert "longPressItems: longPressCells.map { $0.bubbleItem }" in key_view
    assert "onSlide" not in key_view


def test_layer_keys_pass_no_long_press_action_without_the_symbol_browser() -> None:
    source = KEY.read_text(encoding="utf-8")
    for name in ("SymbolsKeyView", "NumpadKeyView"):
        layer_key = view(source, name)
        assert re.search(
            r"onLongPress: longPressShowsBrowser\s*\? \{ _ in\s*"
            r"vm\.setDisplayMode\(\.symbol\)\s*\}\s*: nil",
            layer_key,
        ), name
        assert "if longPressShowsBrowser" not in layer_key, name


def test_every_long_press_action_in_key_swift_is_accounted_for() -> None:
    """A new key with a closure that can do nothing would bring the held-key loss back."""
    source = KEY.read_text(encoding="utf-8")
    views = re.findall(r"^struct (\w+): View \{", source, re.MULTILINE)

    def long_press_summary(view_source: str) -> str | None:
        match = re.search(r"onLongPress:\s*", view_source)
        if not match:
            return None
        rest = view_source[match.end() :]
        if rest.startswith("{"):
            depth = 0
            for idx, ch in enumerate(rest):
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        body = re.sub(r"\s+", " ", rest[: idx + 1])
                        return body if len(body) <= 60 else "{ _ in"
        return rest.splitlines()[0].rstrip("),").strip()

    long_press = {name: long_press_summary(view(source, name)) for name in views}

    assert {name: expr for name, expr in long_press.items() if expr} == {
        "KeyView": "!longPressCells.isEmpty",
        # Always do something: repeat, the input-method menu, the language menu.
        "BackspaceView": "{ _ in startDelete() }",
        "GlobeView": "{ _ in",
        "LanguageKeyView": "{ _ in vm.showLanguageMenu(x, y, width, height) }",
        # Only with something to show.
        "EnterView": "hasReturnLongPress",
        "SymbolsKeyView": "longPressShowsBrowser",
        "NumpadKeyView": "longPressShowsBrowser",
    }
    assert all(view(source, name).count("GestureAction(") == 1 for name in views)
    assert source.count("GestureAction(") == len(views)


# A short tap the timer overtook


def test_the_gesture_hands_over_the_times_of_its_events() -> None:
    modifier = MODIFIER.read_text(encoding="utf-8")

    assert "onTouchStart(value.startLocation, value.time)" in modifier
    assert "onTouchEnd(value.location, value.time)" in modifier
    start = swift_function(modifier, "  private func onTouchStart(")
    assert "touchDownEventTime = eventTime" in start
    # Recorded before the key can refuse the touch, so disabled keys are traced too.
    assert start.index("touchDownEventTime = eventTime") < start.index("if disable {")
    # One delay for the timer and for the comparison.
    assert "let longPressDelay = 0.3" in modifier
    assert ".now() + longPressDelay" in start
    assert "+ 0.3" not in modifier


def test_a_late_tap_is_decided_by_event_times_and_only_for_keys_with_cells() -> None:
    modifier = MODIFIER.read_text(encoding="utf-8")
    short = swift_function(modifier, "  private func isShortTouch(")
    late = swift_function(modifier, "  private func isLateTap(")

    for condition in (
        "if didMoveFarEnough || slideActivated {",
        "if abs(dx) > threshold || abs(dy) > threshold {",
        # A release without a time of its own proves nothing.
        "if releaseEventTime <= lastEventTime {",
        "let eventSeconds = releaseEventTime.timeIntervalSince(downEventTime)",
        "return eventSeconds >= 0 && eventSeconds < longPressDelay",
    ):
        assert condition in short, condition
    assert short.count("return false") == 4
    # Wall-clock time is what was late; it must not decide.
    assert "DispatchTime" not in short and "Date()" not in short
    for condition in (
        "if longPressIndex < 0 || longPressIndex >= longPressItems.count {",
        "if bubbleHighlight != longPressIndex {",
        "return isShortTouch(dx, dy, releaseEventTime)",
    ):
        assert condition in late, condition
    assert late.count("return false") == 2
    assert "DispatchTime" not in late and "Date()" not in late


def test_a_late_tap_types_the_key_instead_of_the_long_press_cell() -> None:
    """A tap on o whose release was handled after the 0.3 s timer typed the default cell 9,
    which leaves the pinyin as it was: `pinggu` for `pingguo` (typing job 1 of 55dda31)."""
    finish = swift_function(
        MODIFIER.read_text(encoding="utf-8"), "  private func finishTouch("
    )
    branch = finish[
        finish.index("if didTriggerLongPress && bubbleHighlight >= 0") : finish.index(
            "if didMoveFarEnough {"
        )
    ]

    late = branch.index("if isLateTap(dx, dy, eventTime) {")
    press = branch.index("let press = onOrderedKeyPress()")
    tap = branch.index("action.onTap?()")
    returned = branch.index('return "late-tap"')
    cell = branch.index("action.onLongPress?(bubbleHighlight)")
    assert late < press < branch.index("press()", press + 30) < tap < returned < cell
    assert branch.index('return "hold"') > cell
    # The bubble is cleared before anything else, for every outcome.
    assert finish.index("clearBubble()") < finish.index("defer {")
    # Sending other keys' queued presses first would put a later letter before this one.
    assert "flushOrderedKeyPresses" not in finish


def test_the_touch_state_is_reset_for_the_next_touch() -> None:
    modifier = MODIFIER.read_text(encoding="utf-8")
    finish = swift_function(modifier, "  private func finishTouch(")
    # The reset is a function of its own, shared with a cancelled touch. A release still
    # runs it on every way out, after the outcome was read.
    assert (
        "defer {\n      resetTouch()\n    }\n"
        in (finish[: finish.index("if !isTouchAccepted {")])
    )
    reset = swift_function(modifier, "  private func resetTouch(")

    for name in ("touchDownEventTime", "lastTouchEventTime", "timerFiredDuringTouch"):
        assert f"@State private var {name}" in modifier, name
        assert re.search(rf"\b{name} = (nil|false)\n", reset), name
    timer = swift_function(modifier, "  private func onTimer(")
    assert timer.index("timerFiredDuringTouch = true") < timer.index(
        "if processedByAnotherKeyPress() {"
    )


# The trace


def test_every_finished_touch_is_traced_once_with_one_of_six_outcomes() -> None:
    modifier = MODIFIER.read_text(encoding="utf-8")
    end = swift_function(modifier, "  private func onTouchEnd(")
    finish = swift_function(modifier, "  private func finishTouch(")

    assert modifier.count("logKeyTouchFinished(") == 1
    assert end.index("let outcome = finishTouch(location, eventTime)") < end.index(
        "logKeyTouchFinished("
    )
    # Read before finishTouch resets them.
    for captured in (
        "let startUptime = touchStartUptime",
        "let downEventTime = touchDownEventTime",
        "let timerFired = timerFiredDuringTouch",
    ):
        assert end.index(captured) < end.index("finishTouch("), captured
    assert set(re.findall(r'"([a-z-]+)"', finish)) == set(latency.TOUCH_OUTCOMES)
    # Every way out of finishTouch names an outcome.
    assert not re.search(r"\breturn\n", finish)


def test_the_trace_record_names_no_key_and_is_what_the_parser_reads() -> None:
    source = KEY.read_text(encoding="utf-8")
    log = swift_function(source, "func logKeyTouchFinished(")

    assert log.startswith(
        "func logKeyTouchFinished(eventMs: Int, processingMs: Int, timerFired: Bool, "
        "outcome: String) {"
    )
    # Same logger as the other latency records, and nothing but numbers and the outcome.
    assert 'latencyLogger.notice("\\(message, privacy: .public)")' in log
    assert (
        'Logger(subsystem: "app.tinypy.ios.Rime", category: "latency")' in source
        and latency.SUBSYSTEM == "app.tinypy.ios.Rime"
        and latency.CATEGORY == "latency"
    )
    assert set(re.findall(r"\\\((\w+)", log)) == {
        "now",
        "eventMs",
        "processingMs",
        "timerFired",
        "outcome",
        "message",
    }

    # Build the line as Swift would and read it back.
    message = "".join(re.findall(r'(?:var message = |message \+= )"(.*)"', log))
    for interpolation, value in (
        ("\\(now)", "9000"),
        ("\\(eventMs)", "80"),
        ("\\(processingMs)", "420"),
        ("\\(timerFired ? 1 : 0)", "1"),
        ("\\(outcome)", "late-tap"),
    ):
        assert message.count(interpolation) == 1, interpolation
        message = message.replace(interpolation, value)
    assert "\\(" not in message

    assert latency.parse_ndjson(ndjson((7, message))) == [
        latency.Event(
            "key_touch_finished", 9000, 7, latency.Touch(80, 420, True, "late-tap")
        )
    ]


def test_touches_are_counted_by_outcome_with_the_handling_delay() -> None:
    events = latency.parse_ndjson(
        ndjson(
            (1, "event=view_did_load t_ns=100"),
            (1, "event=key_touch_received t_ns=1000"),
            (1, touch(1100, 80, 85, 0, "tap")),
            (1, touch(1200, 70, 72, 0, "tap")),
            (1, touch(1300, 600, 604, 1, "hold")),
            (1, touch(1400, 80, 520, 1, "late-tap")),
            (1, touch(1500, 90, 380, 1, "late-tap")),
            (1, touch(1600, 300, 301, 0, "slide")),
            (1, touch(1700, 150, 149, 0, "swipe")),
            (2, touch(1800, 500, 510, 1, "none")),
        )
    )

    assert [event.kind for event in events[:2]] == [
        "view_did_load",
        "key_touch_received",
    ]
    summary = latency.summarize(events)
    assert summary["events"] == 10
    assert summary["touches"] == {
        "count": 8,
        "unreadable": 0,
        "outcomes": {
            "tap": 2,
            "hold": 1,
            "slide": 1,
            "swipe": 1,
            "late-tap": 2,
            "none": 1,
        },
        "late_taps": 2,
        "timer_fired": 4,
        # Delays: 5, 2, 4, 440, 290, 1, -1, 10.
        "handling_delay_ms": {"count": 8, "p95_ms": 440.0, "max_ms": 440.0},
    }
    assert latency.format_touches(summary) == (
        "TOUCHES count=8 tap=2 hold=1 slide=1 swipe=1 late-tap=2 none=1 timer_fired=4 "
        "handling_delay p95=440.0ms max=440.0ms"
    )


def test_the_p95_delay_leaves_out_the_one_worst_touch_of_many() -> None:
    rows = [(1, touch(1000 + index, 80, 80 + index, 0, "tap")) for index in range(40)]
    rows.append((1, touch(5000, 80, 1580, 1, "late-tap")))

    delay = latency.summarize(latency.parse_ndjson(ndjson(*rows)))["touches"][
        "handling_delay_ms"
    ]

    assert delay == {"count": 41, "p95_ms": 38.0, "max_ms": 1500.0}


def test_a_log_without_touch_records_still_parses() -> None:
    """Logs of builds before round 9 have no key_touch_finished records."""
    summary = latency.summarize(
        latency.parse_ndjson(
            ndjson(
                (1, "event=view_did_load t_ns=990000000"),
                (1, "event=view_will_appear t_ns=1000000000"),
                (1, "event=view_did_appear t_ns=1020000000"),
                (1, "event=key_touch_received t_ns=2000000000"),
                (1, "event=candidates_published t_ns=2010000000"),
            )
        )
    )

    assert summary["key_to_candidates_ms"]["count"] == 1
    assert summary["cold_presentation_ms"]["count"] == 1
    assert summary["touches"] == {
        "count": 0,
        "unreadable": 0,
        "outcomes": dict.fromkeys(latency.TOUCH_OUTCOMES, 0),
        "late_taps": 0,
        "timer_fired": 0,
        "handling_delay_ms": {"count": 0, "p95_ms": None, "max_ms": None},
    }
    assert latency.format_touches(summary).startswith("TOUCHES count=0 tap=0 ")
    assert latency.format_summary(summary).startswith("LATENCY keys=1 ")


def test_touch_records_do_not_disturb_the_key_to_candidates_pairing() -> None:
    summary = latency.summarize(
        latency.parse_ndjson(
            ndjson(
                (1, "event=key_touch_received t_ns=2000000000"),
                (1, touch(2005000000, 80, 82, 0, "tap")),
                (1, "event=candidates_published t_ns=2010000000"),
            )
        )
    )

    assert summary["key_to_candidates_ms"] == {
        "count": 1,
        "p50_ms": 10.0,
        "p95_ms": 10.0,
        "max_ms": 10.0,
    }
    assert summary["keys_without_candidates"] == 0
    assert summary["touches"]["count"] == 1


def test_a_touch_record_the_parser_cannot_read_is_counted_not_guessed() -> None:
    summary = latency.summarize(
        latency.parse_ndjson(
            ndjson(
                (1, "event=key_touch_finished t_ns=10 outcome=tap"),
                (1, "event=key_touch_finished t_ns=20 event_ms=80 processing_ms=81"),
                (1, touch(30, 80, 81, 0, "tap")),
                # An outcome a later build adds is counted under its own name.
                (1, touch(40, 80, 81, 0, "double-tap")),
            )
            + "\nnot json\n"
        )
    )

    touches = summary["touches"]
    assert (touches["count"], touches["unreadable"]) == (2, 2)
    assert touches["outcomes"]["tap"] == 1
    assert touches["outcomes"]["double-tap"] == 1
    assert touches["late_taps"] == 0
