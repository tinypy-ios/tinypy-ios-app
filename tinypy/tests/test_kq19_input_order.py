"""Exercise ordinary submissions with the KB7 dispatcher and main-queue host."""

import pytest
from test_kb4_queued_input import QueuedInputEvent
from test_kb7_vs_5201 import (
    CONTROLLER_SWIFT,
    AsyncFakeField,
    AsyncKeyboardModel,
    swift_function,
    without_comments,
)


class Keyboard(AsyncKeyboardModel):
    def _track(self, document):
        self._cpp_finish_queued_replay(self.gate.begin_replay(document))

    def _submit_key(self, key, code, modifiers=0, expected_document_identifier=None):
        count = len(self.dispatched_events)
        super()._submit_key(key, code, modifiers, expected_document_identifier)
        if expected_document_identifier is None and len(self.dispatched_events) > count:
            self._track(self.dispatched_events[-1][0])

    def commit_candidates_then_insert(self, input_context, text):
        event = QueuedInputEvent.commit_candidates_then_insert(input_context, text)
        if self._enqueue_input_event(event):
            return
        self._cpp_commit_candidates_then_insert(input_context, text)
        self._track(self.last_checked_document_identifier)

    def touch(self, key):
        if self.accepts_fcitx_commands and self.focused_document_identifier:
            self.key_pressed(key)
            return True
        return False


def ready(text="", *, pinyin=False):
    a, b = AsyncFakeField("A", text=text), AsyncFakeField("B")
    m = Keyboard({"A": a, "B": b}, a, pinyin_mode=pinyin)
    m.view_will_appear()
    m.view_did_appear()
    m.drain_all()
    return m, a, b


@pytest.mark.parametrize("steps", range(4))
def test_ni_space_then_paste(steps):
    m, a, _ = ready(pinyin=True)
    for key in "ni ":
        m.key_pressed(key)
        for _ in range(steps):
            m.step_engine()
            m.step_main_async()
    m.paste("★")
    m.drain_all()
    assert a.visible_text() == "你★"
    assert not m.gate.has_in_flight_replay


def test_backspace_then_paste():
    m, a, _ = ready("xy")
    m.key_pressed("", "Backspace")
    m.step_engine()  # the deletion is still waiting on main
    m.paste("★")
    m.drain_all()
    assert a.text == "x★"


def test_fast_letters_and_symbol():
    m, a, _ = ready()
    m.key_pressed("a")
    m.tap_symbol("★")
    m.key_pressed("b")
    m.tap_clipboard_entry("😀")
    m.key_pressed("c")
    m.carriage_return()
    m.drain_all()
    assert a.text == "a★b😀c\r"


def test_number_layer_and_suggestion():
    m, a, _ = ready(pinyin=True)
    m.key_pressed("n")
    m.drain_all()
    assert m.vm_input_context
    m.tap_number_layer_symbol("1")
    m.show_clipboard_suggestion("★")
    m.tap_clipboard_suggestion()
    m.drain_all()
    assert a.text == "你1★"
    assert m.suggestion_presented is None


def test_forwarded_delete_and_paste_wait_for_letter():
    m, a, _ = ready("x")
    m.key_pressed("y")
    m.forward_key("", "Backspace")
    m.paste("★")
    m.drain_all()
    assert a.text == "x★"


def test_number_layer_waits_for_pinyin_then_paste():
    m, a, _ = ready(pinyin=True)
    m.key_pressed("n")
    m.key_pressed("i")
    m.tap_number_layer_symbol("2")
    m.paste("★")
    m.drain_all()
    assert a.text == "你2★"


def test_suggestion_waits_for_commit_already_posted_to_main():
    m, a, _ = ready(pinyin=True)
    m.key_pressed("n")
    m.drain_all()
    m.key_pressed(" ")
    while m.step_engine():
        pass
    m.show_clipboard_suggestion("★")
    m.tap_clipboard_suggestion()
    assert not a.text
    m.drain_all()
    assert a.text == "你★"
    assert m.suggestion_presented is None


def test_recipient_change_during_ordinary_work():
    m, a, b = ready()
    m.key_pressed("x")
    m.paste("private")
    m.active_field = b
    m.drain_all()
    assert a.text == b.text == ""
    m.key_pressed("b")
    m.drain_all()
    assert b.text == "b"


def test_unidentified_b_press_and_paste_never_replays_back_into_a():
    """FX21 Critical 1 repro 1: A -> unidentified B -> x -> paste private -> back to A."""
    m, a, b = ready()
    m.active_field = b
    m.hide_uuid = True
    m.key_pressed("x")
    m.paste("private")
    m.active_field = a
    m.hide_uuid = False
    m.poll()
    m.drain_all()
    assert a.text == ""
    assert b.text == ""


def test_unidentified_b_press_adopts_b_identifier_and_delivers_y_to_b():
    """FX21 Critical 1 repro 2: A -> unidentified B -> y -> B gets its identifier."""
    m, a, b = ready()
    m.active_field = b
    m.hide_uuid = True
    m.key_pressed("y")
    m.hide_uuid = False
    m.poll()
    m.drain_all()
    assert a.text == ""
    assert b.text == "y"


def test_unidentified_b_pinyin_keeps_composition_when_b_gets_identifier():
    """Pinyin started on unidentified B continues seamlessly when B reveals its ID."""
    m, a, b = ready(pinyin=True)
    m.active_field = b
    m.hide_uuid = True
    m.key_pressed("n")
    m.drain_all()
    assert b.visible_text() == "n"
    m.hide_uuid = False
    m.poll()
    m.key_pressed("i")
    m.key_pressed(" ")
    m.drain_all()
    assert a.text == ""
    assert b.text == "你"


def test_permanently_unidentified_field_gets_pinyin_after_fallback():
    """Major 5: a field that never gives an identifier still runs pinyin via local identity."""
    u = AsyncFakeField("")
    m = Keyboard({"": u}, u, hide_uuid=True, pinyin_mode=True)
    m.view_will_appear()
    m.view_did_appear()
    assert not m.keys_ready
    m.fire_fallback_ready()
    assert m.keys_ready
    m.key_pressed("n")
    m.key_pressed("i")
    m.key_pressed(" ")
    m.drain_all()
    assert u.text == "你"


def test_host_change_signal_blocks_local_identity_from_adopting_next_field():
    """A host-change signal between an unidentified press and a new field ID drops the press."""
    from test_kb4_queued_input import HostChangeSignal

    m, a, b = ready()
    c = AsyncFakeField("C")
    m.fields["C"] = c
    m.active_field = b
    m.hide_uuid = True
    m.key_pressed("y")
    m.active_field = c
    m.hide_uuid = False
    m.host_signal(HostChangeSignal.SELECTION_DID_CHANGE)
    m.poll()
    m.drain_all()
    assert a.text == ""
    assert b.text == ""
    assert c.text == ""


@pytest.mark.parametrize("same_editor", [True, False])
def test_switch_keyboard_and_reopen_editor(same_editor):
    m, a, b = ready()
    m.view_will_disappear()
    assert not m.touch("x")
    m.view_will_appear()
    assert not m.touch("y")
    m.active_field = a if same_editor else b
    m.hide_uuid = True
    m.view_did_appear()
    assert not m.touch("z")
    m.hide_uuid = False
    m.poll()
    assert m.touch("k")
    m.drain_all()
    assert (a.text, b.text) == (("k", "") if same_editor else ("", "k"))


def test_controller_uses_dispatcher_completion_and_gates_touch_feedback():
    source = without_comments(CONTROLLER_SWIFT.read_text(encoding="utf-8"))

    def body(signature):
        return swift_function(source, "  " + signature + "(")

    track = body("private func trackEngineWork")
    assert track.index("inputQueue.beginReplay(") < track.index(
        "Fcitx.finishQueuedReplay("
    )
    submit = body("private func submitKey")
    assert (
        submit.index("Fcitx.processKey(")
        < submit.index("if expectedDocumentIdentifier == nil")
        < submit.index("trackEngineWork(for: documentIdentifier)")
    )
    panel = body("public func commitCandidatesThenInsert")
    assert (
        panel.index("enqueueInputEvent(")
        < panel.index("commitPanelCandidatesThenInsert(")
        < panel.index("trackEngineWork(")
    )
    assert "trackEngineWork(for: replay.documentIdentifier)" in body(
        "private func applyQueuedResolution"
    )
    gate = body("private func setKeysReady")
    assert "keysReady = ready" in gate
    assert "cancelKeysReadyTimers()" in gate
    assert "vm.setKeysReady(true, dimmed: false)" in gate
    assert "vm.setKeysReady(false, dimmed: false)" in gate
    assert "vm.setKeysReady(false, dimmed: true)" in gate
    assert "Self.keysDimDelay" in gate
    will = body("override func viewWillAppear")
    assert will.index("installHostingController()") < will.index("setKeysReady(false)")
    assert "setKeysReady(false)" in body("override func viewWillDisappear")
    for signature in (
        "override func viewDidAppear",
        "private func updateInputDocument",
    ):
        code = body(signature)
        assert (
            code.index("replayQueuedInputEvents(")
            < code.index("focusedDocumentIdentifier != nil")
            < code.index("setKeysReady(true)")
        )
