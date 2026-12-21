"""KB5 deterministic host tests: Gate 13 reproductions and early-key invariants."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from test_kb4_queued_input import (
    CONTROLLER_SWIFT,
    GATE_SWIFT,
    DropReason,
    FakeField,
    HostChangeSignal,
    QueuedInputDrop,
    QueuedInputEvent,
    SimulatedKeyboardController,
)

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "appium") not in sys.path:
    sys.path.insert(0, str(ROOT / "appium"))

from tinypy.latency import parse_queue_dispositions, summarize_probe_queue

# ---------------------------------------------------------------------------
# 1. Gate 13 Major 2 reproductions (failed before KB5, pass after KB5)
# ---------------------------------------------------------------------------


def test_gate13_repro1_silent_empty_to_empty_switch_before_appear_never_types_in_b() -> (
    None
):
    """Gate 13 M2 repro #1: empty A -> queue 'n' before appear -> silent switch to empty B."""
    field_a = FakeField("doc-A", text="")
    field_b = FakeField("doc-B", text="")
    ctrl = SimulatedKeyboardController(active_field=field_a)

    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("n"))

    # Active field silently changes from empty A to empty B with NO host-change notice.
    ctrl.active_field = field_b
    ctrl.view_did_appear()
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})

    assert field_a.text == ""
    assert field_b.text == ""
    assert ctrl.drops == [QueuedInputDrop(1, DropReason.UNPROVED_ORIGIN)]
    assert ctrl.focused_document_identifier == "doc-B"
    assert ctrl.proxy_reads_while_hidden == 0


def test_gate13_repro2_same_field_text_did_change_does_not_drop_batch() -> None:
    """Same-field textDidChange preserves an .owned batch and an own local-edit echo."""
    field_a = FakeField("doc-A", text="")
    field_b = FakeField("doc-B", text="")
    ctrl = SimulatedKeyboardController(active_field=field_a)

    ctrl.view_will_appear()
    ctrl.view_did_appear()
    assert ctrl.focused_document_identifier == "doc-A"

    # Switch to doc-B with transient empty confirm, then textDidChange on doc-B keeps batch.
    ctrl.active_field = field_b
    ctrl.confirm_override = lambda: field_b.snapshot(hide_uuid=True)
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    assert ctrl.gate.has_pending_events
    ctrl.host_signal(HostChangeSignal.TEXT_DID_CHANGE)
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})

    assert field_b.text == "n"
    assert ctrl.drops == []

    # Own local-edit echo on an unidentified field keeps the local identity alive.
    field_u = FakeField("doc-U", text="")
    ctrl.active_field = field_u
    ctrl.hide_uuid = True
    ctrl.press(QueuedInputEvent.key_pressed("k"))
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b, "doc-U": field_u})
    assert field_u.text == "k"
    ctrl.host_signal(HostChangeSignal.TEXT_DID_CHANGE)
    assert ctrl.gate.active_local_identifier is not None


# ---------------------------------------------------------------------------
# 2. Press-time identity recording and delivery binding
# ---------------------------------------------------------------------------


def test_press_time_identity_binds_and_delivers_only_to_matching_field() -> None:
    field_a = FakeField("doc-A")
    field_b = FakeField("doc-B")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)

    ctrl.view_will_appear()
    ctrl.view_did_appear()
    assert ctrl.focused_document_identifier is None

    # Host provides doc-A at press time, but confirm read is transiently empty.
    ctrl.hide_uuid = False
    ctrl.confirm_override = lambda: field_a.snapshot(hide_uuid=True)
    ctrl.press(QueuedInputEvent.key_pressed("k"))
    assert ctrl.gate.has_pending_events

    # Switching to doc-B before confirm drops the doc-A batch and focuses doc-B.
    ctrl.active_field = field_b
    assert ctrl.poll_or_update() == (0, 1)
    assert ctrl.drops == [QueuedInputDrop(1, DropReason.DOCUMENT_CHANGED)]
    assert ctrl.focused_document_identifier == "doc-B"
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == ""
    assert field_b.text == ""


# ---------------------------------------------------------------------------
# 3. Return / Send / Go keys and voice key never replay when ownership uncertain
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sensitive_event",
    [
        QueuedInputEvent.key_pressed("\r", "Enter"),
        QueuedInputEvent.key_pressed("\n", ""),
        QueuedInputEvent.forward_key("\r", "Enter"),
        QueuedInputEvent.forward_key("line1\r\nline2", ""),
    ],
)
def test_return_send_go_and_voice_never_replay_when_ownership_uncertain(
    sensitive_event: QueuedInputEvent,
) -> None:
    # Case A: Pressed before viewDidAppear (no host identity).
    field_a = FakeField("doc-A")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    assert ctrl.current_voice_destination() is None
    assert not ctrl.voice_start()[0]
    assert not ctrl.carriage_return()
    ctrl.press(sensitive_event)
    assert ctrl.view_did_appear() == (0, 0)
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == ""
    assert all(d.reason == DropReason.UNCERTAIN_SENSITIVE_KEY for d in ctrl.drops)

    # Case B: Focused on doc-A, identifier disappears -> voice refuses, sensitive keys queued
    # behind an in-flight local press drop, and returning to earlier doc-A never replays them.
    ctrl2 = SimulatedKeyboardController(active_field=field_a)
    ctrl2.view_will_appear()
    ctrl2.view_did_appear()
    assert ctrl2.current_voice_destination() == ("doc-A", ctrl2.appearance_generation)
    assert ctrl2.voice_start()[0]

    ctrl2.hide_uuid = True
    assert ctrl2.current_voice_destination() is None
    assert not ctrl2.voice_start()[0]
    ctrl2.press(QueuedInputEvent.key_pressed("h"))
    assert ctrl2.current_voice_destination() is None
    assert not ctrl2.voice_start()[0]
    ctrl2.press(sensitive_event)
    assert not ctrl2.carriage_return()
    assert ctrl2.drops == [
        QueuedInputDrop(1, DropReason.UNCERTAIN_SENSITIVE_KEY),
        QueuedInputDrop(1, DropReason.UNCERTAIN_SENSITIVE_KEY),
    ]

    ctrl2.hide_uuid = False
    ctrl2.poll_or_update()
    ctrl2.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == ""
    assert ctrl2.current_voice_destination() == ("doc-A", ctrl2.appearance_generation)
    assert ctrl2.voice_start()[0]


# ---------------------------------------------------------------------------
# 4. Same-field text/selection changes vs external replacement / field switch
# ---------------------------------------------------------------------------


def test_same_field_selection_change_caret_and_range_does_not_drop_batch() -> None:
    field_a = FakeField("doc-A", text="hello", cursor=5)
    field_b = FakeField("doc-B", text="hello", cursor=5)
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.view_did_appear()

    # Switch to doc-B with pending .owned batch (transient empty confirm).
    ctrl.active_field = field_b
    ctrl.confirm_override = lambda: field_b.snapshot(hide_uuid=True)
    ctrl.press(QueuedInputEvent.key_pressed("w"))
    assert ctrl.gate.has_pending_events

    # Caret moves inside doc-B; UIKit fires selectionWillChange + selectionDidChange.
    ctrl.host_signal(HostChangeSignal.SELECTION_WILL_CHANGE)
    field_b.cursor = 2
    ctrl.host_signal(HostChangeSignal.SELECTION_DID_CHANGE)
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})

    assert ctrl.drops == []
    assert field_b.text == "hewllo"

    # Range selection in doc-B during pending .owned batch also preserves key.
    field_b.text = "world"
    field_b.cursor = 5
    field_b.selection = None
    ctrl.active_field = field_a
    ctrl.poll_or_update()
    ctrl.active_field = field_b
    ctrl.confirm_override = lambda: field_b.snapshot(hide_uuid=True)
    ctrl.press(QueuedInputEvent.key_pressed("!"))
    field_b.selection = (1, 4)  # "orl" selected
    ctrl.host_signal(HostChangeSignal.SELECTION_DID_CHANGE)
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert ctrl.drops == []
    assert field_b.text == "w!d"


def test_same_field_text_change_consistent_with_earlier_keys_keeps_batch() -> None:
    field_a = FakeField("doc-A", text="")
    field_b = FakeField("doc-B", text="")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.view_did_appear()

    # Switch to doc-B with transient empty confirm, then earlier text update in doc-B fires.
    ctrl.active_field = field_b
    ctrl.confirm_override = lambda: field_b.snapshot(hide_uuid=True)
    ctrl.press(QueuedInputEvent.key_pressed("i"))
    assert ctrl.gate.has_pending_events

    field_b.text = "h"
    ctrl.host_signal(HostChangeSignal.TEXT_WILL_CHANGE)
    ctrl.host_signal(HostChangeSignal.TEXT_DID_CHANGE)
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})

    assert ctrl.drops == []
    assert field_b.text == "hi"


def test_same_field_own_commit_and_backspace_do_not_drop_batch() -> None:
    # Subcase A: Own commit on an unidentified field records local context so echo keeps local ID.
    field_a = FakeField("doc-A", text="")
    field_u = FakeField("doc-U", text="")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.view_did_appear()

    ctrl.active_field = field_u
    ctrl.hide_uuid = True
    ctrl.press(QueuedInputEvent.key_pressed("a"))
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-U": field_u})
    assert field_u.text == "a"
    ctrl.host_signal(HostChangeSignal.TEXT_DID_CHANGE)
    assert ctrl.gate.active_local_identifier is not None
    ctrl.hide_uuid = False
    ctrl.poll_or_update()
    ctrl.press(QueuedInputEvent.key_pressed("b"))
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-U": field_u})
    assert ctrl.drops == []
    assert field_u.text == "ab"

    # Subcase B: Backspace on identified field keeps working normally with no drops.
    field_b = FakeField("doc-B", text="hi")
    ctrl2 = SimulatedKeyboardController(active_field=field_b)
    ctrl2.view_will_appear()
    ctrl2.view_did_appear()
    ctrl2.press(QueuedInputEvent.key_pressed("", "Backspace"))
    ctrl2.press(QueuedInputEvent.key_pressed("o"))
    ctrl2.flush_engine_callbacks({"doc-B": field_b})
    assert ctrl2.drops == []
    assert field_b.text == "ho"


def test_same_field_external_unrelated_text_replacement_drops_batch() -> None:
    field_a = FakeField("doc-A", text="alice")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.view_did_appear()

    ctrl.hide_uuid = True
    ctrl.press(QueuedInputEvent.key_pressed("x"))
    ctrl.press(QueuedInputEvent.forward_key("y"))

    # Host app externally clears/replaces field (not from earlier keys), ending local identity.
    field_a.text = ""
    ctrl.hide_uuid = False
    ctrl.host_signal(HostChangeSignal.TEXT_DID_CHANGE)
    ctrl.flush_engine_callbacks({"doc-A": field_a})

    assert field_a.text == ""
    assert ctrl.drops == [QueuedInputDrop(1, DropReason.DOCUMENT_CHANGED)]


# ---------------------------------------------------------------------------
# 5. Required scenarios: empty-to-empty, transient missing ID, mail form, pre-appear
# ---------------------------------------------------------------------------


def test_empty_to_empty_field_switch_after_appear_never_types_in_b() -> None:
    # Subcase A: Never focused (viewDidAppear saw empty ID), empty A -> empty B without signal.
    field_a = FakeField("doc-A", text="")
    field_b = FakeField("doc-B", text="")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)
    ctrl.view_will_appear()
    ctrl.view_did_appear()
    ctrl.press(QueuedInputEvent.key_pressed("z"))
    ctrl.active_field = field_b
    ctrl.hide_uuid = False
    assert ctrl.poll_or_update() == (0, 1)
    assert ctrl.drops == [QueuedInputDrop(1, DropReason.UNPROVED_ORIGIN)]
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_b.text == ""

    # Subcase B: Focused on empty A, switch to unidentified empty B, press z, host signals change
    # to empty C -> never leaks into A or C.
    field_c = FakeField("doc-C", text="")
    ctrl2 = SimulatedKeyboardController(active_field=field_a)
    ctrl2.view_will_appear()
    ctrl2.view_did_appear()
    ctrl2.active_field = field_b
    ctrl2.hide_uuid = True
    ctrl2.press(QueuedInputEvent.key_pressed("z"))
    ctrl2.active_field = field_c
    ctrl2.hide_uuid = False
    ctrl2.host_signal(HostChangeSignal.TEXT_DID_CHANGE)
    ctrl2.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b, "doc-C": field_c})
    assert field_a.text == ""
    assert field_b.text == ""
    assert field_c.text == ""


def test_mail_form_recipient_switch_never_leaks_key_or_send_into_wrong_field() -> None:
    """Mail-like form: To -> Cc -> Subject -> Body with switches, transient IDs, and Return."""
    to_field = FakeField("mail-to", text="")
    cc_field = FakeField("mail-cc", text="")
    subject_field = FakeField("mail-subject", text="")
    body_field = FakeField("mail-body", text="")
    fields = {
        "mail-to": to_field,
        "mail-cc": cc_field,
        "mail-subject": subject_field,
        "mail-body": body_field,
    }
    ctrl = SimulatedKeyboardController(active_field=to_field)

    # 1. Pre-appear key intended for To while focus silently jumps to empty Cc -> dropped, Cc clean.
    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("a"))
    ctrl.press(QueuedInputEvent.key_pressed("\r", "Enter"))
    ctrl.active_field = cc_field
    ctrl.view_did_appear()
    ctrl.flush_engine_callbacks(fields)
    assert to_field.text == ""
    assert cc_field.text == ""
    assert ctrl.focused_document_identifier == "mail-cc"

    # 2. Typing in Cc works normally once focused.
    ctrl.press(QueuedInputEvent.key_pressed("b"))
    ctrl.flush_engine_callbacks(fields)
    assert cc_field.text == "b"

    # 3. Switching from Cc to Subject during transient missing ID: key + Send never land in Subject.
    ctrl.hide_uuid = True
    ctrl.press(QueuedInputEvent.key_pressed("o"))
    ctrl.press(QueuedInputEvent.key_pressed("\r", "Enter"))
    ctrl.active_field = subject_field
    ctrl.hide_uuid = False
    ctrl.host_signal(HostChangeSignal.TEXT_DID_CHANGE)
    ctrl.flush_engine_callbacks(fields)
    assert subject_field.text == ""

    # 4. Typing in Subject after switch lands only in Subject; Body untouched.
    ctrl.press(QueuedInputEvent.key_pressed("s"))
    ctrl.flush_engine_callbacks(fields)
    assert subject_field.text == "s"
    assert body_field.text == ""


def test_key_queued_before_view_did_appear_logs_reason_and_next_key_works() -> None:
    field_a = FakeField("doc-A")
    ctrl = SimulatedKeyboardController(active_field=field_a)

    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    assert ctrl.proxy_reads_while_hidden == 0
    assert ctrl.view_did_appear() == (0, 1)
    assert ctrl.drops == [QueuedInputDrop(1, DropReason.UNPROVED_ORIGIN)]
    assert "queue_dropped=1" in ctrl.drop_logs[0]
    assert "queue_reason=unproved_origin" in ctrl.drop_logs[0]
    assert (
        "queue_replayed=0 queue_dropped=1 queue_reason=unproved_origin"
        in ctrl.gap_logs[0]
    )

    # Next key after viewDidAppear lands cleanly in doc-A.
    ctrl.press(QueuedInputEvent.key_pressed("i"))
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "i"


# ---------------------------------------------------------------------------
# 6. Logging contract & e2e parser compatibility
# ---------------------------------------------------------------------------


def test_drop_logs_keep_e2e_fields_and_add_queue_reason() -> None:
    controller = CONTROLLER_SWIFT.read_text(encoding="utf-8")
    assert (
        "queue_dropped=\\(dropped.count) queue_reason=\\(dropped.reason.rawValue)"
        in controller
    )
    assert (
        "queue_replayed=\\(queue.replayed) queue_dropped=\\(queue.dropped)"
        in controller
    )
    assert 'gapLine += " queue_reason=\\(reason.rawValue)"' in controller

    # Verify appium/tinypy/latency.py parses emitted drop + gap logs without double-counting.
    field_a = FakeField("doc-A")
    field_b = FakeField("doc-B")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    ctrl.active_field = field_b
    ctrl.view_did_appear()

    ndjson = "\n".join(
        json.dumps(
            {
                "timestamp": "2026-12-13 10:00:01.000000+0000",
                "processID": 42,
                "eventMessage": msg,
            }
        )
        for msg in (*ctrl.drop_logs, *ctrl.gap_logs)
    )
    records = parse_queue_dispositions(ndjson)
    matched, summary = summarize_probe_queue(records, start=0.0, end=9_999_999_999.0)
    assert len(matched) == 2
    assert summary["queue_replayed"] == 0
    assert summary["queue_dropped"] == 1
    assert summary["queue_reasons"] == ["unproved_origin"]
    assert "unproved_origin" in summary["queue_fields"]["queue_reason"]


def test_controller_and_gate_wiring_invariants() -> None:
    controller = CONTROLLER_SWIFT.read_text(encoding="utf-8")
    gate = GATE_SWIFT.read_text(encoding="utf-8")

    # Controller passes current snapshot on host change only when appeared.
    assert (
        "let snapshot = hasAppearedForCurrentAppearance ? currentDocumentSnapshot() : nil"
        in controller
    )
    assert "inputQueue.noteHostChange(signal, snapshot: snapshot)" in controller
    # Voice destination consults inputQueue; carriageReturn routes through forwardKey.
    assert "inputQueue.allowsVoiceAction(for: documentIdentifier)" in controller
    assert 'forwardKey("\\r", "")' in controller
    # Own key dispatches and own text mutations are recorded for same-field consistency.
    assert "inputQueue.noteDispatchedEvent(" in controller
    assert "inputQueue.noteOwnDocumentContext(" in controller
    # Gate enforces unproved origin and sensitive key protections.
    assert "var requiresProvenOwnership: Bool" in gate
    assert 'case unprovedOrigin = "unproved_origin"' in gate
    assert 'case uncertainSensitiveKey = "uncertain_sensitive_key"' in gate
