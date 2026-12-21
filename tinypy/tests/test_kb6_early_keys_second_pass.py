"""KB6 tests: close every M2 early-key path found open in FC13."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from test_kb4_queued_input import (
    CONTROLLER_SWIFT,
    GATE_SWIFT,
    DocumentContext,
    DocumentSnapshot,
    DropReason,
    FakeField,
    HostChangeSignal,
    QueuedInputDrop,
    QueuedInputEvent,
    QueuedInputGateModel,
    SimulatedKeyboardController,
)
from test_r10_safe_traits import swift_function, without_comments
from test_vr4_voice_destination_and_errors import VOICE_CAPTURE, brace_block

ROOT = Path(__file__).resolve().parents[2]
SYMBOL_SWIFT = ROOT / "uipanel" / "Symbol.swift"
CLIPBOARD_SWIFT = ROOT / "uipanel" / "Clipboard.swift"
VIRTUAL_KEYBOARD_SWIFT = ROOT / "uipanel" / "VirtualKeyboard.swift"


# ---------------------------------------------------------------------------
# Gap 1: Direct inserts (Symbol, Clipboard, Clipboard suggestion, paste)
# ---------------------------------------------------------------------------


def test_gap1_direct_inserts_route_through_forward_key_in_swift() -> None:
    symbol_src = without_comments(SYMBOL_SWIFT.read_text(encoding="utf-8"))
    clipboard_src = without_comments(CLIPBOARD_SWIFT.read_text(encoding="utf-8"))
    vk_src = without_comments(VIRTUAL_KEYBOARD_SWIFT.read_text(encoding="utf-8"))
    controller_src = without_comments(CONTROLLER_SWIFT.read_text(encoding="utf-8"))

    assert "client.commitString(" not in symbol_src
    assert 'client.forwardKey(symbol, "")' in symbol_src

    assert "client.commitString(" not in clipboard_src
    assert 'client.forwardKey(entry.text, "")' in clipboard_src

    paste_suggestion = swift_function(vk_src, "  func pasteClipboardSuggestion()")
    assert "client.commitString(" not in paste_suggestion
    assert 'client.forwardKey(text, "")' in paste_suggestion

    paste_fn = swift_function(controller_src, "  public func paste()")
    assert "commitString(" not in paste_fn
    assert 'forwardKey(text, "")' in paste_fn
    assert 'forwardKey(KeyboardViewController.clipboardText, "")' in paste_fn

    # Multiline / newline strings (including CRLF) require proven ownership just like Enter/Return.
    gate_src = without_comments(GATE_SWIFT.read_text(encoding="utf-8"))
    assert 'key.unicodeScalars.contains("\\r")' in gate_src
    assert 'key.unicodeScalars.contains("\\n")' in gate_src


@pytest.mark.parametrize("path", ["symbol", "clipboard", "suggestion", "paste"])
def test_gap1_direct_inserts_respect_gate_order_and_unproved_fields(path: str) -> None:
    def trigger(ctrl: SimulatedKeyboardController, text: str) -> None:
        if path == "symbol":
            ctrl.tap_symbol(text)
        elif path == "clipboard":
            ctrl.tap_clipboard_entry(text)
        elif path == "suggestion":
            ctrl.tap_clipboard_suggestion(text)
        else:
            ctrl.paste(text)

    # 1. Normal identified field: inserts immediately with zero wait.
    field_a = FakeField("doc-A", text="")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.view_did_appear()
    trigger(ctrl, "★")
    assert field_a.text == "★"
    assert ctrl.drops == []

    # 2. Unidentified host (never gives an identifier):
    #    - Rule 1: with an empty queue after viewDidAppear, direct inserts write synchronously
    #      to the field on screen (matching shipped 5201), including multiline text.
    #    - An ordinary key is refused, never queued, so later direct inserts have nothing to
    #      wait for and still write at once.
    no_id_field = FakeField("", text="")
    ctrl_noid = SimulatedKeyboardController(active_field=no_id_field)
    ctrl_noid.view_will_appear()
    ctrl_noid.view_did_appear()
    trigger(ctrl_noid, "★")
    trigger(ctrl_noid, "line1\nline2")
    assert no_id_field.text == "★line1\nline2"
    assert not ctrl_noid.gate.has_pending_events
    assert ctrl_noid.drops == []

    ctrl_noid.press(QueuedInputEvent.key_pressed("k"))
    assert not ctrl_noid.gate.has_pending_events
    trigger(ctrl_noid, "☆")
    trigger(ctrl_noid, "line1\r\nline2")
    assert no_id_field.text == "★line1\nline2☆line1\r\nline2"
    assert ctrl_noid.drops == [
        QueuedInputDrop(1, DropReason.UNPROVED_ORIGIN),
    ]

    # 3. Older keys still in the engine: direct insert keeps order after them, never lands in
    #    field B on switch, and replays in order on field A.
    field_a2 = FakeField("doc-A", text="")
    field_b2 = FakeField("doc-B", text="")
    ctrl2 = SimulatedKeyboardController(active_field=field_a2)
    ctrl2.view_will_appear()
    ctrl2.view_did_appear()
    ctrl2.press(QueuedInputEvent.key_pressed("n"))
    trigger(ctrl2, "。")
    assert field_a2.text == ""
    assert ctrl2.poll_or_update() == (0, 0)
    ctrl2.flush_engine_callbacks({"doc-A": field_a2, "doc-B": field_b2})
    assert field_a2.text == "n。"
    assert field_b2.text == ""

    # Field switch while the engine is busy: the direct insert is dropped, the key's answer refused.
    ctrl3 = SimulatedKeyboardController(active_field=field_a2)
    ctrl3.view_will_appear()
    ctrl3.view_did_appear()
    ctrl3.press(QueuedInputEvent.key_pressed("x"))
    trigger(ctrl3, "★")
    ctrl3.active_field = field_b2
    assert ctrl3.poll_or_update() == (0, 1)
    ctrl3.flush_engine_callbacks({"doc-A": field_a2, "doc-B": field_b2})
    assert field_a2.text == "n。"
    assert field_b2.text == ""


# ---------------------------------------------------------------------------
# Gap 2: Return out of order after empty-ID second key or while keys are queued
# ---------------------------------------------------------------------------


def test_gap2_owned_batch_waits_on_empty_uuid_and_return_follows_queued_keys() -> None:
    # 1. Gate unit test: an empty-UUID second key is refused and leaves the .owned batch waiting;
    #    allowsSensitiveAction is False while any events are pending.
    gate = QueuedInputGateModel()
    gate.will_appear(1)
    snap_a = DocumentSnapshot("doc-A", DocumentContext(has_text=False))
    snap_empty = DocumentSnapshot("", DocumentContext(has_text=False))
    gate.did_appear(
        generation=1,
        accepts_input=True,
        is_probe=False,
        focused_document_identifier=None,
        confirm=lambda: snap_empty,
        snapshot=snap_empty,
    )
    # Press 'a' with proven doc-A -> .owned("doc-A")
    outcome1 = gate.enqueue(
        QueuedInputEvent.key_pressed("a"),
        snapshot=snap_a,
        focused_document_identifier=None,
    )
    assert outcome1.kind == "queued"
    assert gate.ownership.kind == "owned"
    assert not gate.allows_sensitive_action("doc-A")

    # Press 'b' while UUID is empty -> only 'b' is dropped; it is never bound to doc-A.
    outcome2 = gate.enqueue(
        QueuedInputEvent.key_pressed("b"),
        snapshot=snap_empty,
        focused_document_identifier=None,
    )
    assert outcome2.kind == "refused"
    assert outcome2.dropped == QueuedInputDrop(1, DropReason.UNPROVED_ORIGIN)
    assert gate.ownership.kind == "owned"
    assert gate.pending_events == [QueuedInputEvent.key_pressed("a")]
    assert not gate.allows_sensitive_action("doc-A")

    # 2. Full controller test: the engine is busy with 'a', 'b' waits, and the user long-presses
    #    Return -> Return MUST follow ['a', 'b'], never commit ahead of them!
    field_a = FakeField("doc-A", text="")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)
    ctrl.view_will_appear()
    ctrl.view_did_appear()
    ctrl.hide_uuid = False
    ctrl.press(QueuedInputEvent.key_pressed("a"))
    ctrl.press(QueuedInputEvent.key_pressed("b"))
    assert ctrl.gate.has_pending_events
    assert ctrl.gate.ownership.kind == "owned"

    # The user long-presses Return BEFORE the engine is done with 'a'.
    assert ctrl.carriage_return()
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "ab\r"
    assert ctrl.drops == []

    # The same with 'a' waiting for its confirming read and 'b' refused in the gap.
    field_a = FakeField("doc-A", text="")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)
    ctrl.view_will_appear()
    ctrl.view_did_appear()
    ctrl.hide_uuid = False
    ctrl.confirm_override = lambda: field_a.snapshot(hide_uuid=True)
    ctrl.press(QueuedInputEvent.key_pressed("a"))
    ctrl.hide_uuid = True
    ctrl.press(QueuedInputEvent.key_pressed("b"))
    assert ctrl.gate.has_pending_events
    ctrl.hide_uuid = False
    assert ctrl.carriage_return()
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "a\r"
    assert ctrl.drops == [QueuedInputDrop(1, DropReason.UNPROVED_ORIGIN)]

    # 3. Swift source check: carriageReturn routes through forwardKey("\r", ""), not bare commitString.
    controller_src = without_comments(CONTROLLER_SWIFT.read_text(encoding="utf-8"))
    cr_fn = swift_function(controller_src, "  public func carriageReturn()")
    assert 'forwardKey("\\r", "")' in cr_fn
    assert 'commitString("\\r")' not in cr_fn


# ---------------------------------------------------------------------------
# Gap 3: Voice with no destination & dead voiceKey cleanup
# ---------------------------------------------------------------------------


def test_gap3_voice_refuses_start_without_destination_and_removes_dead_voice_key() -> (
    None
):
    gate_src = GATE_SWIFT.read_text(encoding="utf-8")
    controller_src = CONTROLLER_SWIFT.read_text(encoding="utf-8")
    capture_src = without_comments(VOICE_CAPTURE.read_text(encoding="utf-8"))

    # Dead QueuedInputEvent.voiceKey is removed.
    assert "case voiceKey" not in gate_src
    assert ".voiceKey" not in gate_src
    assert ".voiceKey" not in controller_src

    # VoiceRuntime.start() refuses to start when destinationProvider?() is nil and shows a Chinese hint.
    start_fn = brace_block(capture_src, "  func start()")
    guard_idx = start_fn.index("guard let destination = destinationProvider?()")
    hint_idx = start_fn.index("showError(", guard_idx)
    stamp_idx = start_fn.index("let stamp = VoiceRequestStamp(")
    gen_idx = start_fn.index("captureGeneration &+= 1")
    assert guard_idx < hint_idx < stamp_idx < gen_idx
    assert "destination?.documentIdentifier" not in start_fn
    assert "destination?.appearanceGeneration" not in start_fn
    # Plain Chinese hint inside the destination guard.
    guard_block = start_fn[guard_idx:stamp_idx]
    hint_match = re.search(r'showError\("([^"]+)"\)', guard_block)
    assert hint_match is not None
    assert any("\u4e00" <= ch <= "\u9fff" for ch in hint_match.group(1))

    # Executable controller model matches VoiceRuntime.start().
    field_a = FakeField("doc-A", text="")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    started, hint = ctrl.voice_start()
    assert not started and hint is not None
    ctrl.view_did_appear()
    started, hint = ctrl.voice_start()
    assert started and hint is None
    ctrl.hide_uuid = True
    started, hint = ctrl.voice_start()
    assert not started and hint is not None


# ---------------------------------------------------------------------------
# Gap 4: Direct forwardKey compares identities at dispatch and records key
# ---------------------------------------------------------------------------


def test_gap4_direct_forward_key_compares_identity_and_records_event() -> None:
    controller_src = without_comments(CONTROLLER_SWIFT.read_text(encoding="utf-8"))
    enqueue_fn = swift_function(controller_src, "  private func enqueueInputEvent(")
    forward_fn = swift_function(controller_src, "  public func forwardKey(")

    # Fast path compares focusedDocumentIdentifier == documentIdentifier, not != nil.
    assert "focusedDocumentIdentifier == documentIdentifier" in enqueue_fn
    assert (
        "focusedDocumentIdentifier != nil, !documentIdentifier.isEmpty"
        not in enqueue_fn
    )
    # Direct forwardKey records the dispatched event in inputQueue.
    assert "inputQueue.noteDispatchedEvent(" in forward_fn

    # Behavioral test: switch field A -> B before poll, press forwardKey in B ->
    # focusedDocumentIdentifier updates to doc-B, key lands in B (not A), and is recorded.
    field_a = FakeField("doc-A", text="")
    field_b = FakeField("doc-B", text="")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.view_did_appear()
    assert ctrl.focused_document_identifier == "doc-A"

    # Switch to B without running the poll timer first.
    ctrl.active_field = field_b
    ctrl.press(QueuedInputEvent.forward_key("，"))
    assert ctrl.focused_document_identifier == "doc-B"
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == ""
    assert field_b.text == "，"

    # Direct forwardKey in the same field records the event so a subsequent transient empty UUID
    # + textDidChange from that edit does not drop the next key.
    ctrl.press(QueuedInputEvent.forward_key("!"))
    assert field_b.text == "，!"
    assert ctrl.gate._recent_earlier_events[-1] == QueuedInputEvent.forward_key("!")


# ---------------------------------------------------------------------------
# Gap 5: Pre-appear keys drop (unreachable helper removed); Rule 4 known identity is proof
# ---------------------------------------------------------------------------


def test_gap5_unreachable_pre_appear_known_identity_removed_and_rule4_known_identity_is_proof() -> (
    None
):
    # Unreachable enqueueWithKnownIdentityBeforeAppear was removed in KB7.
    gate_src = GATE_SWIFT.read_text(encoding="utf-8")
    assert "enqueueWithKnownIdentityBeforeAppear" not in gate_src

    # Any key pressed before viewDidAppear drops as unprovedOrigin.
    gate = QueuedInputGateModel()
    gate.will_appear(1)
    snap_a = DocumentSnapshot("doc-A", DocumentContext(has_text=True, before="hi"))
    outcome = gate.enqueue(
        QueuedInputEvent.key_pressed("n"),
        snapshot=snap_a,
        focused_document_identifier=None,
    )
    assert outcome.kind == "queued"
    assert outcome.dropped is None
    res = gate.did_appear(
        generation=1,
        accepts_input=True,
        is_probe=False,
        focused_document_identifier=None,
        confirm=lambda: snap_a,
        snapshot=snap_a,
    )
    assert res.kind == "droppedAndFocus"
    assert res.dropped == QueuedInputDrop(1, DropReason.UNPROVED_ORIGIN)
    assert res.document_identifier == "doc-A"

    # Rule 4 (after appear): known press-time identity doc-B delivers even if B's text changes,
    # and drops only when the host switches to another field doc-C.
    snap_b1 = DocumentSnapshot("doc-B", DocumentContext(has_text=True, before="pre"))
    snap_b2 = DocumentSnapshot("doc-B", DocumentContext(has_text=True, before="pre!"))
    snap_c = DocumentSnapshot("doc-C", DocumentContext(has_text=False))
    out_b = gate.enqueue(
        QueuedInputEvent.key_pressed("x"),
        snapshot=snap_b1,
        focused_document_identifier="doc-A",
    )
    assert out_b.kind == "queued" and out_b.should_resolve
    assert (
        gate.note_host_change(HostChangeSignal.TEXT_DID_CHANGE, snapshot=snap_b2)
        is None
    )
    res_b = gate.resolve(
        snapshot=snap_b2,
        focused_document_identifier="doc-A",
        confirm=lambda: snap_b2,
    )
    assert res_b.kind == "replay" and res_b.replay is not None
    assert res_b.replay.document_identifier == "doc-B"
    assert res_b.replay.events == (QueuedInputEvent.key_pressed("x"),)

    out_b2 = gate.enqueue(
        QueuedInputEvent.key_pressed("y"),
        snapshot=snap_b1,
        focused_document_identifier="doc-A",
    )
    assert out_b2.kind == "queued"
    res_c = gate.resolve(
        snapshot=snap_c,
        focused_document_identifier="doc-A",
        confirm=lambda: snap_c,
    )
    assert res_c.kind == "droppedAndFocus"
    assert res_c.dropped == QueuedInputDrop(1, DropReason.DOCUMENT_CHANGED)
    assert res_c.document_identifier == "doc-C"


def test_pre_appear_key_without_press_time_identity_drops_as_decided_safe_choice() -> (
    None
):
    """With no press-time identity (as in KeyboardViewController before viewDidAppear),
    dropping the key is the decided safe choice to prevent leaking into a silently switched field.
    """
    field_a = FakeField("doc-A", text="hi")
    ctrl = SimulatedKeyboardController(active_field=field_a)

    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    assert ctrl.proxy_reads_while_hidden == 0
    assert ctrl.view_did_appear() == (0, 1)
    assert ctrl.drops == [QueuedInputDrop(1, DropReason.UNPROVED_ORIGIN)]
    assert ctrl.focused_document_identifier == "doc-A"
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "hi"


# ---------------------------------------------------------------------------
# Gap 6: Empty-queue poll focus update parity
# ---------------------------------------------------------------------------


def test_gap6_empty_queue_poll_updates_focused_document_on_field_switch() -> None:
    field_a = FakeField("doc-A", text="")
    field_b = FakeField("doc-B", text="")
    ctrl = SimulatedKeyboardController(active_field=field_a)

    ctrl.view_will_appear()
    ctrl.view_did_appear()
    assert ctrl.focused_document_identifier == "doc-A"
    assert not ctrl.gate.has_pending_events

    # Host switches to B with no pending events; poll timer fires.
    ctrl.active_field = field_b
    assert ctrl.poll_or_update() == (0, 0)
    assert ctrl.focused_document_identifier == "doc-B"
    assert ctrl.fcitx_focused_doc == "doc-B"
