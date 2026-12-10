"""Round 11: a late document update no longer takes the first letter of a word.

Typing job 1 of e2e 47093205311 (2026-12-03) typed nihao and the field held ihao: the n had
been composed and was thrown away. The keyboard compares the document with the state it read
after its own last edit and resets the engine when they differ; the host's confirmed state can
arrive after that read. A reset then runs after a key press that began a word (from the polling
timer), or with the second key (while the first letter is marked text). The Swift is checked by
reading the source (no Swift compiler on the host); the trace summary is run.
"""

import re
from pathlib import Path

from appium.tinypy.latency import (
    RESET_EVENTS,
    format_resets,
    parse_ndjson,
    summarize,
)

ROOT = Path(__file__).resolve().parents[2]
CONTROLLER = ROOT / "keyboard" / "KeyboardViewController.swift"
TYPING = ROOT / "appium" / "tinypy" / "test_typing.py"


def swift_function(source: str, signature: str) -> str:
    """The text of a function from `signature` to the next declaration at its indentation."""
    start = source.index(signature)
    indent = len(signature) - len(signature.lstrip())
    following = re.compile(
        rf"\n {{{indent}}}(?://|@|private |public |override |func |struct |var |let |deinit)"
    )
    end = following.search(source, start + len(signature))
    return source[start : end.start() if end else len(source)]


def without_comments(source: str) -> str:
    return re.sub(r"//[^\n]*", "", source)


def controller() -> str:
    return CONTROLLER.read_text(encoding="utf-8")


# The decision


def test_a_new_document_always_resets() -> None:
    decide = without_comments(
        swift_function(controller(), "  private func resetForChangedDocument(")
    )

    unchanged = decide.index("guard changed else { return false }")
    new_document = decide.index("if newDocument {\n      return true\n    }")
    assert unchanged < new_document < decide.index("if hasMarkedText {")


def test_a_composition_in_front_of_the_caret_is_not_reset() -> None:
    decide = without_comments(
        swift_function(controller(), "  private func resetForChangedDocument(")
    )

    marked = decide[decide.index("if hasMarkedText {") :]
    kept = marked.index("if compositionIsBeforeCaret(state) {")
    assert (
        kept
        < marked.index('logLatency("composition_reset_skipped")')
        < marked.index("return false")
        < marked.index('logLatency("composition_reset")')
        < marked.index("return true")
    )


def test_the_composition_is_recognised_by_its_own_text() -> None:
    source = controller()
    stands = without_comments(
        swift_function(source, "  private func compositionIsBeforeCaret(")
    )

    # Marked text, a preedit of its own, and no selection: anything else resets as before.
    assert (
        'guard hasMarkedText, !markedText.isEmpty, (state.selectedText ?? "").isEmpty'
        in stands
    )
    assert 'let before = state.contextBeforeInput ?? ""' in stands
    assert "if before.hasSuffix(markedText) {\n      return true" in stands
    # A caret inside the preedit.
    assert (
        "guard markedCaret > 0, markedCaret < units.count else { return false }"
        in stands
    )
    assert "units[..<markedCaret]" in stands

    preedit = swift_function(source, "  public func setPreedit(")
    assert (
        preedit.index("hasMarkedText = true")
        < preedit.index("markedText = preedit")
        < preedit.index("markedCaret = caret")
        < preedit.index("textDocumentProxy.setMarkedText(")
    )


def test_without_marked_text_a_settling_key_press_is_not_reset() -> None:
    source = controller()
    decide = without_comments(
        swift_function(source, "  private func resetForChangedDocument(")
    )

    plain = decide[decide.index('logLatency("composition_reset")') :]
    assert (
        plain.index("if keyPressIsSettling() {")
        < plain.index('logLatency("key_reset_skipped")')
        < plain.index("return false")
        < plain.index('logLatency("key_reset")')
    )
    assert plain.rstrip().endswith("return true\n  }")

    settling = swift_function(source, "  private func keyPressIsSettling(")
    assert "lastKeyPressUptime != 0 && now >= lastKeyPressUptime" in settling
    assert "now - lastKeyPressUptime < Self.keyPressSettleNanoseconds" in settling
    assert (
        "private static let keyPressSettleNanoseconds: UInt64 = 1_000_000_000" in source
    )


def test_a_key_press_asks_about_the_press_before_it() -> None:
    source = controller()
    entry = swift_function(source, "  public func keyPressed(")
    assert "submitKey(key, code, modifiers)" in entry
    pressed = swift_function(source, "  private func submitKey(")

    assert (
        pressed.index("surroundingTextForInputEvent(")
        < pressed.index("lastKeyPressUptime = DispatchTime.now().uptimeNanoseconds")
        < pressed.index("Fcitx.processKey(")
    )
    assert source.count("lastKeyPressUptime = ") == 1

    event = swift_function(source, "  private func surroundingTextForInputEvent(")
    # The comparison is made before the remembered state is replaced.
    changed = event.index("let stateChanged = currentDocumentState != documentState")
    decided = event.index("let shouldReset = resetForChangedDocument(")
    assert changed < decided < event.index("documentState = currentDocumentState")
    assert (
        "currentDocumentState, changed: stateChanged, newDocument: documentChanged)"
        in event
    )
    # The empty-field state follows the document, reset or not.
    assert "if stateChanged {\n      updateTextIsEmpty()" in event
    assert source.count("resetForChangedDocument(") == 2


def test_the_polling_timer_leaves_a_settling_key_press_alone() -> None:
    poll = swift_function(controller(), "  private func startDocumentPolling(")
    code = without_comments(poll)

    # Marked text is handled before, as it was: the timer never reset a composition.
    marked = code.index("if self.hasMarkedText {")
    differs = code.index(
        "guard currentDocumentState != self.documentState else { return }"
    )
    settling = code.index("if self.keyPressIsSettling() {")
    reset = code.index("self.resetInput()")
    assert marked < differs < settling < reset

    deferred = code[settling:reset]
    # Traced once per document state, and the remembered state is kept, so a later tick
    # still resets.
    assert (
        deferred.index("if self.deferredPollState != currentDocumentState {")
        < deferred.index("self.deferredPollState = currentDocumentState")
        < deferred.index('logLatency("poll_reset_deferred")')
        < deferred.index("return")
    )
    assert "observeDocumentState" not in deferred[: deferred.index("return")]
    assert "self.documentState =" not in deferred[: deferred.index("return")]
    assert deferred.index('logLatency("poll_reset")') > deferred.index("return")
    assert code.count("self.resetInput()") == 1


def test_every_decision_has_a_trace_name_the_summary_knows() -> None:
    source = controller()

    traced = set(re.findall(r'logLatency\("([a-z_]*reset[a-z_]*)"\)', source))
    assert traced == set(RESET_EVENTS)
    for name in RESET_EVENTS:
        assert source.count(f'logLatency("{name}")') == 1, name


# The trace summary


def record(pid: int, message: str) -> str:
    return f'{{"processID": {pid}, "eventMessage": "{message}"}}'


def test_the_summary_counts_resets_by_name() -> None:
    lines = "\n".join(
        (
            record(1, "event=key_touch_received t_ns=1000"),
            record(1, "event=poll_reset_deferred t_ns=1100"),
            record(1, "event=candidates_published t_ns=1200"),
            record(1, "event=composition_reset_skipped t_ns=2000"),
            record(1, "event=composition_reset_skipped t_ns=3000"),
            record(1, "event=poll_reset t_ns=4000"),
            record(2, "event=key_reset t_ns=5000"),
        )
    )

    summary = summarize(parse_ndjson(lines))

    assert summary["document_resets"] == {
        "key_reset": 1,
        "key_reset_skipped": 0,
        "composition_reset": 0,
        "composition_reset_skipped": 2,
        "poll_reset": 1,
        "poll_reset_deferred": 1,
    }
    assert format_resets(summary) == (
        "RESETS key_reset=1 key_reset_skipped=0 composition_reset=0 "
        "composition_reset_skipped=2 poll_reset=1 poll_reset_deferred=1"
    )
    # The reset records do not disturb the key-to-candidates pairing.
    assert summary["key_to_candidates_ms"]["count"] == 1


def test_a_trace_from_an_older_build_counts_zero() -> None:
    summary = summarize(parse_ndjson(record(1, "event=view_did_load t_ns=10")))

    assert set(summary["document_resets"].values()) == {0}


# The trace of a failed job


def test_every_session_saves_the_trace_before_the_driver_quits() -> None:
    typing = TYPING.read_text(encoding="utf-8")

    closing = typing[typing.index("            yield simulator, driver\n") :]
    closing = closing[: closing.index("driver.quit()")]
    assert closing.index(
        'screenshot(simulator, artifacts, "last-screen")'
    ) < closing.index("save_trace_if_missing(simulator, artifacts)")
    assert (
        "with suppress(Exception):\n                save_trace_if_missing(" in closing
    )


def test_saving_the_trace_cannot_replace_the_test_error() -> None:
    typing = TYPING.read_text(encoding="utf-8")

    save = typing[typing.index("def save_trace_if_missing(") :]
    save = save[: save.index("\ndef collect_latency(")]
    # collect_latency has already saved it when the test got that far.
    assert save.index('if (artifacts / "latency.ndjson").exists():\n        return') < (
        save.index("simctl(")
    )
    assert "pytest.fail" not in save and "assert " not in save
    assert (
        "except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired)" in save
    )
    assert '"latency-error.txt"' in save
    assert "print(format_resets(summary))" in save
