"""Round 14, a diagnostic build that is never released: the touches UIKit hands the keyboard
extension are logged next to what the key gestures make of them.

The Swift is checked by reading the source (no Swift compiler on the host); the parser of
the trace records (appium/tinypy/latency.py) is run on the lines the Swift builds and on
synthetic logs.
"""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

from appium.tinypy import fast_typing, latency

ROOT = Path(__file__).resolve().parents[2]
KEY = ROOT / "uipanel" / "Key.swift"
MODIFIER = ROOT / "uipanel" / "KeyModifier.swift"
TRACE = ROOT / "keyboard" / "TouchTrace.swift"
CONTROLLER = ROOT / "keyboard" / "KeyboardViewController.swift"
CMAKE = ROOT / "keyboard" / "CMakeLists.txt"

FINISHED = (
    "event=key_touch_finished t_ns={t_ns} event_ms=67 processing_ms=1 timer=0 "
    "outcome=tap event_ns=8990 kx=187 ky=92 handled_ns=8995"
)
STARTED = "event=key_touch_started t_ns={t_ns} event_ns=8000 kx=187 ky=92"
RESTART = "event=key_touch_restart_while_pressed t_ns={t_ns} event_ns=8000 kx=187 ky=92"
ORPHAN = "event=key_touch_end_orphan t_ns={t_ns} event_ns=8000 kx=187 ky=92"
UIKIT = (
    "event=uikit_touch t_ns={t_ns} phase={phase} serial=3 touch_ns=7000 "
    "uievent_ns=7001 batch={batch} taps=1 x=187 y=92"
)
NEW_KINDS = (
    "uikit_touch",
    "key_touch_started",
    "key_touch_restart_while_pressed",
    "key_touch_end_orphan",
)


def swift_function(source: str, signature: str) -> str:
    """The text of a function from `signature` to the next declaration at its indentation."""
    start = source.index(signature)
    indent = len(signature) - len(signature.lstrip())
    following = re.compile(
        rf"\n {{{indent}}}(?://|@|private |func |struct |extension |var |let |override )"
    )
    end = following.search(source, start + len(signature))
    return source[start : end.start() if end else len(source)]


def built_message(function: str, values: dict[str, str]) -> str:
    """The line a Swift function builds in `message`, with its interpolations filled in."""
    message = "".join(re.findall(r'(?:var message = |message \+= )"(.*)"', function))
    for interpolation, value in values.items():
        assert message.count(f"\\({interpolation})") == 1, interpolation
        message = message.replace(f"\\({interpolation})", value)
    assert "\\(" not in message, message
    return message


def record(message: str, at: float | None = None, pid: int = 7) -> str:
    row: dict = {"eventMessage": message, "processID": pid}
    if at is not None:
        row["timestamp"] = datetime.fromtimestamp(at, UTC).strftime(
            "%Y-%m-%d %H:%M:%S.%f+0000"
        )
    return json.dumps(row)


# The parser


def test_a_finished_touch_with_the_appended_fields_still_parses() -> None:
    events = latency.parse_ndjson(record(FINISHED.format(t_ns=9000)))

    assert events == [
        latency.Event("key_touch_finished", 9000, 7, latency.Touch(67, 1, False, "tap"))
    ]
    touches = latency.summarize(events)["touches"]
    assert (touches["count"], touches["unreadable"]) == (1, 0)
    assert touches["outcomes"]["tap"] == 1


def test_the_new_records_are_parsed_and_change_no_existing_summary() -> None:
    old = [
        record("event=view_did_load t_ns=100"),
        record("event=key_touch_received t_ns=2000000000"),
        record(FINISHED.format(t_ns=2005000000)),
        record("event=candidates_published t_ns=2010000000"),
        record("event=key_reset t_ns=2020000000"),
    ]
    new = [
        record(UIKIT.format(t_ns=1999000000, phase="began", batch=1)),
        record(STARTED.format(t_ns=1999500000)),
        # Between the key press and its candidates: the pairing must not see them.
        record(UIKIT.format(t_ns=2004000000, phase="ended", batch=1)),
        record(RESTART.format(t_ns=2004500000)),
        record(ORPHAN.format(t_ns=2006000000)),
    ]

    before = latency.summarize(latency.parse_ndjson("\n".join(old)))
    events = latency.parse_ndjson("\n".join(old + new))
    after = latency.summarize(events)

    assert sorted({event.kind for event in events} - {"view_did_load"}) == sorted(
        (*NEW_KINDS, "key_touch_received", "key_touch_finished")
        + ("candidates_published", "key_reset")
    )
    assert all(event.touch is None for event in events if event.kind in NEW_KINDS)
    assert (before["events"], after["events"]) == (5, 10)
    assert after["uikit_touches"]["count"] == 2
    for summary in (before, after):
        del summary["events"], summary["uikit_touches"]
    assert after == before
    assert after["key_to_candidates_ms"]["count"] == 1
    assert after["touches"]["count"] == 1 and after["touches"]["unreadable"] == 0
    assert after["document_resets"]["key_reset"] == 1


def test_uikit_touches_are_counted_by_phase_with_the_largest_batch() -> None:
    summary = latency.summarize_uikit_touches(
        latency.parse_ndjson(
            "\n".join(
                (
                    record(UIKIT.format(t_ns=10, phase="began", batch=1)),
                    record(UIKIT.format(t_ns=20, phase="ended", batch=1)),
                    record(UIKIT.format(t_ns=30, phase="began", batch=2)),
                    record(UIKIT.format(t_ns=30, phase="began", batch=2)),
                    record(UIKIT.format(t_ns=40, phase="cancelled", batch=2)),
                    record("event=uikit_touch t_ns=50 phase=ended"),
                    record(FINISHED.format(t_ns=60)),
                )
            )
        )
    )

    assert summary == {
        "count": 5,
        "unreadable": 1,
        "phases": {"began": 3, "ended": 1, "cancelled": 1},
        "max_batch": 2,
    }


def test_a_log_without_the_uikit_trace_gives_zero_counts() -> None:
    summary = latency.summarize(
        latency.parse_ndjson(record("event=key_touch_received t_ns=1000"))
    )

    assert summary["uikit_touches"] == {
        "count": 0,
        "unreadable": 0,
        "phases": {"began": 0, "ended": 0, "cancelled": 0},
        "max_batch": None,
    }
    assert json.loads(json.dumps(summary)) == summary


def test_the_fast_typing_record_counts_finished_touches_only(tmp_path: Path) -> None:
    """fast-typing.json compares the touches of a word with its taps; the new records of
    the same taps must not be counted as touches."""
    word = {"word": "gg", "fingers": 2, "sent_at": 100.0, "returned_at": 101.0}
    result = {"profiles": [{"profile": "steady-60-150", "words": [word]}]}
    (tmp_path / fast_typing.RESULT_FILE).write_text(
        json.dumps(result), encoding="utf-8"
    )
    lines = []
    for tap, at in enumerate((100.3, 100.45)):
        t_ns = int(at * 1e9)
        lines += [
            record(UIKIT.format(t_ns=t_ns, phase="began", batch=1), at),
            record(STARTED.format(t_ns=t_ns + 1000), at),
            record(UIKIT.format(t_ns=t_ns + 2000, phase="ended", batch=1), at + 0.06),
            record(FINISHED.format(t_ns=t_ns + 3000), at + 0.06),
        ]
        if tap:
            lines.append(record(RESTART.format(t_ns=t_ns + 1500), at))
            lines.append(record(ORPHAN.format(t_ns=t_ns + 4000), at + 0.07))
    (tmp_path / "latency.ndjson").write_text("\n".join(lines), encoding="utf-8")
    said: list[str] = []

    updated = fast_typing.record_touches(tmp_path, said.append)

    assert updated is not None
    entry = updated["profiles"][0]
    assert entry["words"][0]["touches"] == {
        "count": 2,
        "event_ms": [67, 67],
        "outcomes": {"tap": 2},
    }
    assert entry["one_touch_per_tap"] == 1
    assert said == [
        (
            "FAST_TYPING_TOUCHES profile=steady-60-150 one_touch_per_tap=1/1 touches=2 "
            "taps=2 event_ms min=67 median=67 max=67"
        )
    ]


# The UIKit boundary trace (keyboard/TouchTrace.swift)


def test_the_recognizer_is_built_into_the_keyboard_and_installed_once() -> None:
    assert '"${PROJECT_SOURCE_DIR}/keyboard/TouchTrace.swift"' in CMAKE.read_text(
        encoding="utf-8"
    )
    controller = CONTROLLER.read_text(encoding="utf-8")
    install = swift_function(controller, "  private func installHostingController(")
    uninstall = swift_function(controller, "  private func uninstallHostingController(")

    assert "private var touchTraceRecognizer: TouchTraceRecognizer?" in controller
    assert controller.count("TouchTraceRecognizer.make()") == 1
    assert "hostingController.view.addGestureRecognizer(touchTrace)" in install
    assert "touchTraceRecognizer = touchTrace" in install
    assert "hostingController.view.removeGestureRecognizer(touchTrace)" in uninstall
    assert "touchTraceRecognizer = nil" in uninstall


def test_the_recognizer_only_watches() -> None:
    source = TRACE.read_text(encoding="utf-8")

    assert source.startswith(
        "import UIKit\nimport UIKit.UIGestureRecognizerSubclass\nimport os\n"
    )
    make = swift_function(source, "  static func make(")
    for setting in (
        "recognizer.cancelsTouchesInView = false",
        "recognizer.delaysTouchesBegan = false",
        "recognizer.delaysTouchesEnded = false",
        "recognizer.delegate = recognizer",
    ):
        assert setting in make, setting
    for signature in (
        "  override func canPrevent(_ preventedGestureRecognizer: UIGestureRecognizer)",
        "  override func canBePrevented(by preventingGestureRecognizer: UIGestureRecognizer)",
    ):
        assert "return false" in swift_function(source, signature), signature
    together = swift_function(source, "  func gestureRecognizer(")
    assert "shouldRecognizeSimultaneouslyWith otherGestureRecognizer" in together
    assert "return true" in together
    # It never recognizes: the only state it sets is failed, and only once no touch is left.
    assert re.findall(r"\bstate = \.(\w+)", source) == ["failed"]
    assert "if serials.isEmpty && state == .possible {\n      state = .failed" in source
    assert "serials.removeAll()" in swift_function(source, "  override func reset(")
    # Moves are not logged: a record per move would cost more than the touches it explains.
    assert set(re.findall(r"override func (touches\w+)\(", source)) == {
        "touchesBegan",
        "touchesEnded",
        "touchesCancelled",
    }
    for name in ("touchesBegan", "touchesEnded", "touchesCancelled"):
        assert (
            f"  override func {name}(_ touches: Set<UITouch>, with event: UIEvent) {{\n"
            f"    super.{name}(touches, with: event)\n"
        ) in source, name


def test_the_uikit_record_is_what_the_parser_reads() -> None:
    source = TRACE.read_text(encoding="utf-8")
    log = swift_function(source, "  private func logTouch(")

    assert 'Logger(subsystem: "app.tinypy.ios.Rime", category: "latency")' in source
    assert 'touchTraceLogger.notice("\\(message, privacy: .public)")' in log
    assert set(re.findall(r'logTouch\("(\w+)"|finish\("(\w+)"', source)) == {
        ("began", ""),
        ("", "ended"),
        ("", "cancelled"),
    }
    message = built_message(
        log,
        {
            "now": "9000",
            "phase": "began",
            "serial": "12",
            "touchTraceNanoseconds(touch.timestamp)": "8990",
            "touchTraceNanoseconds(event.timestamp)": "8991",
            "batch": "2",
            "touch.tapCount": "1",
            "touchTracePoints(location.x)": "187",
            "touchTracePoints(location.y)": "-3",
        },
    )

    assert message == (
        "event=uikit_touch t_ns=9000 phase=began serial=12 touch_ns=8990 "
        "uievent_ns=8991 batch=2 taps=1 x=187 y=-3"
    )
    assert latency.parse_ndjson(record(message)) == [
        latency.Event(
            "uikit_touch", 9000, 7, uikit_touch=latency.UikitTouch("began", 2)
        )
    ]


# The key gestures' side (uipanel/KeyModifier.swift, uipanel/Key.swift)


def test_the_gesture_records_are_what_the_parser_reads() -> None:
    log = swift_function(KEY.read_text(encoding="utf-8"), "func logKeyTouchTrace(")

    assert 'latencyLogger.notice("\\(message, privacy: .public)")' in log
    message = built_message(
        log,
        {
            "event": "key_touch_end_orphan",
            "handledNs": "9000",
            "keyTouchEventUptime(eventTime)": "8990",
            "kx": "187",
            "ky": "92",
        },
    )

    assert message == "event=key_touch_end_orphan t_ns=9000 event_ns=8990 kx=187 ky=92"
    assert latency.parse_ndjson(record(message)) == [
        latency.Event("key_touch_end_orphan", 9000, 7)
    ]


def test_a_start_a_restart_and_an_orphan_release_are_traced() -> None:
    modifier = MODIFIER.read_text(encoding="utf-8")
    start = swift_function(modifier, "  private func onTouchStart(")
    end = swift_function(modifier, "  private func onTouchEnd(")
    restart = swift_function(modifier, "  private func traceRestartWhilePressed(")
    finish = swift_function(modifier, "  private func finishTouch(")

    # Round 15 adds the record of a touch the system cancelled.
    assert set(re.findall(r'"(key_touch_\w+)"', modifier)) == {
        *NEW_KINDS[1:],
        "key_touch_cancelled",
    }
    # Only a start that is accepted as one, and before a disabled key refuses the touch.
    assert (
        start.index("if isTouchStarted {\n      return\n    }")
        < start.index('traceTouch("key_touch_started"')
        < start.index("if disable {")
    )
    # A release with no recorded start used to leave no record at all.
    assert re.search(
        r"if let downEventTime = downEventTime \{.*?logKeyTouchFinished\(.*?"
        r'\} else \{.*?traceTouch\("key_touch_end_orphan", endUptime, eventTime\)',
        end,
        re.DOTALL,
    )
    assert "handledNs: endUptime," in end
    # Logged once per touch, then the change is handled as a move as before.
    assert restart.index("if didLogTouchRestart {\n      return") < restart.index(
        "didLogTouchRestart = true"
    )
    assert "value.translation == CGSize.zero" in restart
    assert "if dx > 0.5 || dy > 0.5 {" in restart
    assert (
        "            } else {\n"
        "              traceRestartWhilePressed(value)\n"
        "              lastTouchEventTime = value.time\n"
        "              onTouchMove(value.location)\n"
    ) in modifier
    assert "@State private var didLogTouchRestart = false" in modifier
    # Round 15: the reset every release runs is a function of its own.
    assert "resetTouch()\n" in finish[: finish.index("if !isTouchAccepted")]
    assert "didLogTouchRestart = false\n" in swift_function(
        modifier, "  private func resetTouch("
    )


def test_the_trace_changes_nothing_a_key_does() -> None:
    """The helpers only read the key's state, apart from the flag that limits the log."""
    modifier = MODIFIER.read_text(encoding="utf-8")
    helpers = swift_function(modifier, "  private func traceTouch(") + swift_function(
        modifier, "  private func traceRestartWhilePressed("
    )

    assert re.findall(r"^\s*(\w+) = ", helpers, re.MULTILINE) == [
        "restarted",
        "didLogTouchRestart",
    ]
    for call in ("vm.", "action.", "client.", "onTouchMove(", "cancelOrderedKeyPress("):
        assert call not in helpers, call


def test_the_swift_of_the_trace_keeps_to_the_line_length() -> None:
    for path in (TRACE, KEY, MODIFIER, CONTROLLER):
        for number, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            assert len(line) <= 100, f"{path.name}:{number}"
            assert line == line.rstrip(), f"{path.name}:{number}"
