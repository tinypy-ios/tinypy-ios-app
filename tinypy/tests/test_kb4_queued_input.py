"""Executable host tests for KB4: queued first keys never land in the wrong field.

Runs two complementary layers:
1. Direct Swift 6 compilation and execution of `keyboard/QueuedInputGate.swift` via `swiftc`
   (runs on macOS CI without skips; skipped only when `swiftc` is unavailable on the host).
2. An executable Python model of `QueuedInputGate` + `KeyboardViewController` + `FcitxRuntime`
   that runs on every host (including Windows), verifies every decision-table row, drives
   combinatorial UIKit timing sequences against two simulated text fields (A and B), and checks
   exact structural parity with the Swift and C++ sources.
"""

from __future__ import annotations

import itertools
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

import pytest
from test_gloss_formatter import swift_tool

ROOT = Path(__file__).resolve().parents[2]
GATE_SWIFT = ROOT / "keyboard" / "QueuedInputGate.swift"
CONTROLLER_SWIFT = ROOT / "keyboard" / "KeyboardViewController.swift"
RUNTIME_CPP = ROOT / "common" / "runtime_keyboard.cpp"


class Phase(Enum):
    INACTIVE = "inactive"
    AWAITING_APPEARANCE = "awaitingAppearance"
    APPEARED = "appeared"


class HostChangeSignal(Enum):
    TEXT_WILL_CHANGE = "host_text_will_change"
    TEXT_DID_CHANGE = "host_text_did_change"
    SELECTION_WILL_CHANGE = "host_selection_will_change"
    SELECTION_DID_CHANGE = "host_selection_did_change"


class DropReason(Enum):
    APPEARANCE_RESTARTED = "appearance_restarted"
    APPEARANCE_ENDED = "appearance_ended"
    CONFIG_SYNC = "config_sync"
    FULL_ACCESS_PROBE = "full_access_probe"
    DOCUMENT_CHANGED = "document_changed"
    DOCUMENT_CONTEXT_CHANGED = "document_context_changed"
    HOST_TEXT_WILL_CHANGE = "host_text_will_change"
    HOST_TEXT_DID_CHANGE = "host_text_did_change"
    HOST_SELECTION_WILL_CHANGE = "host_selection_will_change"
    HOST_SELECTION_DID_CHANGE = "host_selection_did_change"

    @classmethod
    def from_signal(cls, signal: HostChangeSignal) -> DropReason:
        return cls(signal.value)


@dataclass(frozen=True)
class QueuedInputEvent:
    kind: str  # "keyPressed" or "forwardKey"
    key: str
    code: str
    modifiers: int = 0

    @classmethod
    def key_pressed(
        cls, key: str, code: str = "", modifiers: int = 0
    ) -> QueuedInputEvent:
        return cls("keyPressed", key, code, modifiers)

    @classmethod
    def forward_key(cls, key: str, code: str = "") -> QueuedInputEvent:
        return cls("forwardKey", key, code, 0)


@dataclass(frozen=True)
class DocumentContext:
    has_text: bool | None = None
    before: str | None = None
    selected: str | None = None
    after: str | None = None


EMPTY_CONTEXT = DocumentContext()


@dataclass(frozen=True)
class DocumentSnapshot:
    identifier: str
    context: DocumentContext = EMPTY_CONTEXT


@dataclass(frozen=True)
class QueuedInputDrop:
    count: int
    reason: DropReason


@dataclass(frozen=True)
class QueuedInputReplay:
    document_identifier: str
    events: tuple[QueuedInputEvent, ...]
    needs_focus: bool
    snapshot: DocumentSnapshot


@dataclass(frozen=True)
class EnqueueOutcome:
    kind: str  # "ignored", "dispatchDirectly", "queued"
    dropped: QueuedInputDrop | None = None
    should_resolve: bool = False


@dataclass(frozen=True)
class Resolution:
    kind: str  # "noAction", "waiting", "focusOnly", "dropped", "replay"
    document_identifier: str | None = None
    dropped: QueuedInputDrop | None = None
    replay: QueuedInputReplay | None = None


@dataclass(frozen=True)
class Ownership:
    kind: str  # "none", "unownedBeforeAppear", "unownedAfterAppear", "owned"
    identifier: str | None = None
    anchor_context: DocumentContext | None = None
    previous_focused: str | None = None


class QueuedInputGateModel:
    """Line-for-line executable Python model of `keyboard/QueuedInputGate.swift`."""

    def __init__(self) -> None:
        self.phase: Phase = Phase.INACTIVE
        self.active_generation: int = 0
        self.pending_events: list[QueuedInputEvent] = []
        self.ownership: Ownership = Ownership("none")
        self._appearing_snapshot: DocumentSnapshot | None = None

    @property
    def has_pending_events(self) -> bool:
        return bool(self.pending_events)

    def _clear_queue(self, reason: DropReason) -> QueuedInputDrop | None:
        count = len(self.pending_events)
        self.pending_events.clear()
        self.ownership = Ownership("none")
        if count <= 0:
            return None
        return QueuedInputDrop(count=count, reason=reason)

    def will_appear(self, generation: int) -> QueuedInputDrop | None:
        dropped = self._clear_queue(DropReason.APPEARANCE_RESTARTED)
        self.active_generation = generation
        self.phase = Phase.AWAITING_APPEARANCE
        self._appearing_snapshot = None
        return dropped

    def will_disappear(self, generation: int) -> QueuedInputDrop | None:
        dropped = self._clear_queue(DropReason.APPEARANCE_ENDED)
        self.active_generation = generation
        self.phase = Phase.INACTIVE
        self._appearing_snapshot = None
        return dropped

    def discard(self, reason: DropReason) -> QueuedInputDrop | None:
        return self._clear_queue(reason)

    def note_host_change(self, signal: HostChangeSignal) -> QueuedInputDrop | None:
        if not self.pending_events:
            return None
        if self.ownership.kind in ("unownedBeforeAppear", "unownedAfterAppear"):
            return self._clear_queue(DropReason.from_signal(signal))
        return None

    def bind_appearing_document(
        self, generation: int, snapshot: DocumentSnapshot
    ) -> None:
        if (
            self.phase != Phase.AWAITING_APPEARANCE
            or generation != self.active_generation
        ):
            return
        self._appearing_snapshot = snapshot
        if not self.pending_events:
            return
        if self.ownership.kind == "unownedBeforeAppear":
            if not snapshot.identifier:
                self.ownership = Ownership(
                    "unownedAfterAppear",
                    anchor_context=snapshot.context,
                    previous_focused=None,
                )
            else:
                self.ownership = Ownership(
                    "owned",
                    identifier=snapshot.identifier,
                    anchor_context=snapshot.context,
                )

    def did_appear(
        self,
        generation: int,
        accepts_input: bool,
        is_probe: bool,
        focused_document_identifier: str | None,
        confirm: Callable[[], DocumentSnapshot],
        snapshot: DocumentSnapshot | None = None,
    ) -> Resolution:
        if (
            self.phase != Phase.AWAITING_APPEARANCE
            or generation != self.active_generation
        ):
            return Resolution("noAction")
        resolved_snapshot = (
            snapshot
            if snapshot is not None
            else (
                self._appearing_snapshot
                if self._appearing_snapshot is not None
                else DocumentSnapshot("", EMPTY_CONTEXT)
            )
        )
        self._appearing_snapshot = None
        if is_probe:
            self.phase = Phase.APPEARED if accepts_input else Phase.INACTIVE
            dropped = self._clear_queue(DropReason.FULL_ACCESS_PROBE)
            return (
                Resolution("dropped", dropped=dropped)
                if dropped
                else Resolution("noAction")
            )
        if not accepts_input:
            self.phase = Phase.INACTIVE
            dropped = self._clear_queue(DropReason.CONFIG_SYNC)
            return (
                Resolution("dropped", dropped=dropped)
                if dropped
                else Resolution("noAction")
            )

        self.phase = Phase.APPEARED
        if not self.pending_events:
            if not resolved_snapshot.identifier:
                return Resolution("waiting")
            if focused_document_identifier != resolved_snapshot.identifier:
                return Resolution(
                    "focusOnly", document_identifier=resolved_snapshot.identifier
                )
            return Resolution("noAction")

        if self.ownership.kind == "unownedBeforeAppear":
            if not resolved_snapshot.identifier:
                self.ownership = Ownership(
                    "unownedAfterAppear",
                    anchor_context=resolved_snapshot.context,
                    previous_focused=None,
                )
            else:
                self.ownership = Ownership(
                    "owned",
                    identifier=resolved_snapshot.identifier,
                    anchor_context=resolved_snapshot.context,
                )
        return self.resolve(
            snapshot=resolved_snapshot,
            focused_document_identifier=focused_document_identifier,
            confirm=confirm,
        )

    def enqueue(
        self,
        event: QueuedInputEvent,
        snapshot: DocumentSnapshot | None,
        focused_document_identifier: str | None,
    ) -> EnqueueOutcome:
        if self.phase == Phase.INACTIVE:
            return EnqueueOutcome("ignored")
        if self.phase == Phase.AWAITING_APPEARANCE:
            self.pending_events.append(event)
            if self.ownership.kind == "none":
                self.ownership = Ownership("unownedBeforeAppear")
            return EnqueueOutcome("queued", dropped=None, should_resolve=False)

        assert self.phase == Phase.APPEARED
        if snapshot is None:
            return EnqueueOutcome("ignored")
        if not self.pending_events:
            if focused_document_identifier is not None and snapshot.identifier:
                return EnqueueOutcome("dispatchDirectly")
            self.pending_events.append(event)
            if not snapshot.identifier:
                self.ownership = Ownership(
                    "unownedAfterAppear",
                    anchor_context=snapshot.context,
                    previous_focused=focused_document_identifier,
                )
                return EnqueueOutcome("queued", dropped=None, should_resolve=False)
            self.ownership = Ownership(
                "owned",
                identifier=snapshot.identifier,
                anchor_context=snapshot.context,
            )
            return EnqueueOutcome("queued", dropped=None, should_resolve=True)

        dropped: QueuedInputDrop | None = None
        if self.ownership.kind in ("none", "unownedBeforeAppear"):
            if not snapshot.identifier:
                self.ownership = Ownership(
                    "unownedAfterAppear",
                    anchor_context=snapshot.context,
                    previous_focused=focused_document_identifier,
                )
            else:
                self.ownership = Ownership(
                    "owned",
                    identifier=snapshot.identifier,
                    anchor_context=snapshot.context,
                )
            self.pending_events.append(event)
            return EnqueueOutcome(
                "queued", dropped=None, should_resolve=bool(snapshot.identifier)
            )

        if self.ownership.kind == "unownedAfterAppear":
            anchor = self.ownership.anchor_context
            prev = self.ownership.previous_focused
            if not snapshot.identifier:
                if snapshot.context != anchor:
                    dropped = self._clear_queue(DropReason.DOCUMENT_CONTEXT_CHANGED)
                    self.ownership = Ownership(
                        "unownedAfterAppear",
                        anchor_context=snapshot.context,
                        previous_focused=prev,
                    )
                self.pending_events.append(event)
                return EnqueueOutcome("queued", dropped=dropped, should_resolve=False)
            if prev is not None and prev != snapshot.identifier:
                dropped = self._clear_queue(DropReason.DOCUMENT_CHANGED)
                self.ownership = Ownership(
                    "owned",
                    identifier=snapshot.identifier,
                    anchor_context=snapshot.context,
                )
            elif snapshot.context != anchor:
                dropped = self._clear_queue(DropReason.DOCUMENT_CONTEXT_CHANGED)
                self.ownership = Ownership(
                    "owned",
                    identifier=snapshot.identifier,
                    anchor_context=snapshot.context,
                )
            else:
                self.ownership = Ownership(
                    "owned",
                    identifier=snapshot.identifier,
                    anchor_context=anchor,
                )
            self.pending_events.append(event)
            return EnqueueOutcome("queued", dropped=dropped, should_resolve=True)

        assert self.ownership.kind == "owned"
        target = self.ownership.identifier
        anchor = self.ownership.anchor_context
        if not snapshot.identifier:
            if anchor is not None and snapshot.context != anchor:
                dropped = self._clear_queue(DropReason.DOCUMENT_CONTEXT_CHANGED)
                self.ownership = Ownership(
                    "unownedAfterAppear",
                    anchor_context=snapshot.context,
                    previous_focused=target,
                )
            self.pending_events.append(event)
            return EnqueueOutcome("queued", dropped=dropped, should_resolve=False)
        if snapshot.identifier != target:
            dropped = self._clear_queue(DropReason.DOCUMENT_CHANGED)
            self.ownership = Ownership(
                "owned",
                identifier=snapshot.identifier,
                anchor_context=snapshot.context,
            )
        self.pending_events.append(event)
        return EnqueueOutcome("queued", dropped=dropped, should_resolve=True)

    def resolve(
        self,
        snapshot: DocumentSnapshot,
        focused_document_identifier: str | None,
        confirm: Callable[[], DocumentSnapshot],
    ) -> Resolution:
        if self.phase != Phase.APPEARED:
            return Resolution("noAction")
        if not self.pending_events:
            self.ownership = Ownership("none")
            if not snapshot.identifier:
                return Resolution("noAction")
            if focused_document_identifier is None:
                return Resolution("focusOnly", document_identifier=snapshot.identifier)
            return Resolution("noAction")

        if self.ownership.kind in ("none", "unownedBeforeAppear"):
            if not snapshot.identifier:
                self.ownership = Ownership(
                    "unownedAfterAppear",
                    anchor_context=snapshot.context,
                    previous_focused=focused_document_identifier,
                )
                return Resolution("waiting")
            target = snapshot.identifier
            anchor_context: DocumentContext | None = snapshot.context
            self.ownership = Ownership(
                "owned", identifier=target, anchor_context=anchor_context
            )
        elif self.ownership.kind == "unownedAfterAppear":
            saved_context = self.ownership.anchor_context
            prev = self.ownership.previous_focused
            if not snapshot.identifier:
                if snapshot.context != saved_context:
                    dropped = self._clear_queue(DropReason.DOCUMENT_CONTEXT_CHANGED)
                    if dropped:
                        return Resolution("dropped", dropped=dropped)
                return Resolution("waiting")
            if prev is not None and prev != snapshot.identifier:
                dropped = self._clear_queue(DropReason.DOCUMENT_CHANGED)
                return (
                    Resolution("dropped", dropped=dropped)
                    if dropped
                    else Resolution("noAction")
                )
            if snapshot.context != saved_context:
                dropped = self._clear_queue(DropReason.DOCUMENT_CONTEXT_CHANGED)
                return (
                    Resolution("dropped", dropped=dropped)
                    if dropped
                    else Resolution("noAction")
                )
            target = snapshot.identifier
            anchor_context = saved_context
            self.ownership = Ownership(
                "owned", identifier=target, anchor_context=anchor_context
            )
        else:
            assert self.ownership.kind == "owned"
            bound_id = self.ownership.identifier
            saved_context = self.ownership.anchor_context
            if not snapshot.identifier:
                if saved_context is not None and snapshot.context != saved_context:
                    dropped = self._clear_queue(DropReason.DOCUMENT_CONTEXT_CHANGED)
                    if dropped:
                        return Resolution("dropped", dropped=dropped)
                return Resolution("waiting")
            if snapshot.identifier != bound_id:
                dropped = self._clear_queue(DropReason.DOCUMENT_CHANGED)
                return (
                    Resolution("dropped", dropped=dropped)
                    if dropped
                    else Resolution("noAction")
                )
            assert bound_id is not None
            target = bound_id
            anchor_context = saved_context

        confirmed = confirm()
        if not confirmed.identifier:
            if anchor_context is not None and confirmed.context != anchor_context:
                dropped = self._clear_queue(DropReason.DOCUMENT_CONTEXT_CHANGED)
                if dropped:
                    return Resolution("dropped", dropped=dropped)
            return Resolution("waiting")
        if confirmed.identifier != target:
            dropped = self._clear_queue(DropReason.DOCUMENT_CHANGED)
            return (
                Resolution("dropped", dropped=dropped)
                if dropped
                else Resolution("noAction")
            )

        events = tuple(self.pending_events)
        self.pending_events.clear()
        self.ownership = Ownership("none")
        return Resolution(
            "replay",
            replay=QueuedInputReplay(
                document_identifier=target,
                events=events,
                needs_focus=(focused_document_identifier != target),
                snapshot=confirmed,
            ),
        )


@dataclass
class FakeField:
    uuid: str
    text: str = ""
    is_probe: bool = False
    is_sync_config: bool = False

    def snapshot(self, *, hide_uuid: bool = False) -> DocumentSnapshot:
        return DocumentSnapshot(
            identifier="" if hide_uuid else self.uuid,
            context=DocumentContext(
                has_text=bool(self.text),
                before=self.text or None,
                selected=None,
                after=None,
            ),
        )


@dataclass
class SimulatedKeyboardController:
    """Simulates `KeyboardViewController` + `runtime_keyboard.cpp` + `iosfrontend`."""

    gate: QueuedInputGateModel = field(default_factory=QueuedInputGateModel)
    appearance_generation: int = 0
    is_awaiting_appearance: bool = False
    has_appeared: bool = False
    accepts_fcitx_commands: bool = False
    focused_document_identifier: str | None = None
    active_field: FakeField | None = None
    hide_uuid: bool = False
    confirm_override: Callable[[], DocumentSnapshot] | None = None
    # Simulated Fcitx engine state (async queue drained on demand).
    fcitx_focused_doc: str | None = None
    pending_engine_callbacks: list[tuple[str, str]] = field(default_factory=list)
    # Observability
    drops: list[QueuedInputDrop] = field(default_factory=list)
    dispatched: list[tuple[str, QueuedInputEvent]] = field(default_factory=list)
    proxy_reads_while_hidden: int = 0

    def _current_snapshot(self) -> DocumentSnapshot:
        if not self.has_appeared:
            self.proxy_reads_while_hidden += 1
            return DocumentSnapshot("", EMPTY_CONTEXT)
        if self.active_field is None:
            return DocumentSnapshot("", EMPTY_CONTEXT)
        return self.active_field.snapshot(hide_uuid=self.hide_uuid)

    def _confirm_snapshot(self) -> DocumentSnapshot:
        if self.confirm_override is not None:
            fn = self.confirm_override
            self.confirm_override = None
            return fn()
        return self._current_snapshot()

    def _record_drop(self, dropped: QueuedInputDrop | None) -> None:
        if dropped is not None and dropped.count > 0:
            self.drops.append(dropped)

    def _focus_input_context(self, doc_id: str) -> None:
        self.focused_document_identifier = doc_id
        self.fcitx_focused_doc = doc_id

    def _submit_to_engine(self, doc_id: str, event: QueuedInputEvent) -> None:
        if not self.accepts_fcitx_commands or not doc_id:
            return
        self.focused_document_identifier = doc_id
        self.fcitx_focused_doc = doc_id
        self.dispatched.append((doc_id, event))
        text = "\n" if event.code == "Enter" else event.key
        self.pending_engine_callbacks.append((doc_id, text))

    def _forward_queued_to_engine(self, doc_id: str, event: QueuedInputEvent) -> None:
        # Mirrors common/runtime_keyboard.cpp: guard empty docId and active focused IC.
        if not doc_id or self.fcitx_focused_doc != doc_id:
            return
        self.dispatched.append((doc_id, event))
        text = "\n" if event.code == "Enter" else event.key
        self.pending_engine_callbacks.append((doc_id, text))

    def flush_engine_callbacks(self, fields: dict[str, FakeField]) -> None:
        callbacks = list(self.pending_engine_callbacks)
        self.pending_engine_callbacks.clear()
        for doc_id, text in callbacks:
            # Mirrors isCurrentDocument: rejects inactive controller, empty doc_id, or mismatch.
            if not self.accepts_fcitx_commands or not doc_id:
                continue
            current = self._current_snapshot().identifier
            if current != doc_id:
                continue
            fields[doc_id].text += text

    def _apply(self, resolution: Resolution) -> tuple[int, int]:
        if resolution.kind in ("noAction", "waiting"):
            return (0, 0)
        if resolution.kind == "focusOnly":
            assert resolution.document_identifier
            self._focus_input_context(resolution.document_identifier)
            return (0, 0)
        if resolution.kind == "dropped":
            assert resolution.dropped
            self._record_drop(resolution.dropped)
            return (0, resolution.dropped.count)
        assert resolution.kind == "replay" and resolution.replay is not None
        replay = resolution.replay
        if replay.needs_focus:
            self._focus_input_context(replay.document_identifier)
        for event in replay.events:
            if event.kind == "keyPressed":
                self._submit_to_engine(replay.document_identifier, event)
            else:
                self._forward_queued_to_engine(replay.document_identifier, event)
        return (len(replay.events), 0)

    def view_will_appear(self) -> None:
        self.appearance_generation += 1
        self.is_awaiting_appearance = True
        self.has_appeared = False
        self.accepts_fcitx_commands = False
        self._record_drop(self.gate.will_appear(self.appearance_generation))

    def view_did_appear(self) -> tuple[int, int]:
        if not self.is_awaiting_appearance:
            return (0, 0)
        self.has_appeared = True
        initial = self._current_snapshot()
        self.gate.bind_appearing_document(self.appearance_generation, initial)
        is_sync = bool(self.active_field and self.active_field.is_sync_config)
        is_probe = bool(self.active_field and self.active_field.is_probe)
        self.accepts_fcitx_commands = not is_sync
        self.is_awaiting_appearance = False
        res = self.gate.did_appear(
            generation=self.appearance_generation,
            accepts_input=self.accepts_fcitx_commands,
            is_probe=is_probe,
            focused_document_identifier=self.focused_document_identifier,
            confirm=self._confirm_snapshot,
        )
        return self._apply(res)

    def view_will_disappear(self) -> None:
        self.appearance_generation += 1
        self.is_awaiting_appearance = False
        self.has_appeared = False
        self.accepts_fcitx_commands = False
        self._record_drop(self.gate.will_disappear(self.appearance_generation))
        if self.focused_document_identifier is not None:
            if self.fcitx_focused_doc == self.focused_document_identifier:
                self.fcitx_focused_doc = None
            self.focused_document_identifier = None

    def host_signal(self, signal: HostChangeSignal) -> None:
        self._record_drop(self.gate.note_host_change(signal))
        if (
            signal
            in (
                HostChangeSignal.TEXT_DID_CHANGE,
                HostChangeSignal.SELECTION_DID_CHANGE,
            )
            and self.has_appeared
            and not self.is_awaiting_appearance
            and self.accepts_fcitx_commands
        ):
            if (
                signal == HostChangeSignal.TEXT_DID_CHANGE
                and self.active_field
                and self.active_field.is_probe
            ):
                self._record_drop(self.gate.discard(DropReason.FULL_ACCESS_PROBE))
                return
            self.poll_or_update()

    def poll_or_update(self) -> tuple[int, int]:
        if not self.has_appeared or not self.accepts_fcitx_commands:
            return (0, 0)
        snap = self._current_snapshot()
        if not snap.identifier and not self.gate.has_pending_events:
            return (0, 0)
        res = self.gate.resolve(
            snapshot=snap,
            focused_document_identifier=self.focused_document_identifier,
            confirm=self._confirm_snapshot,
        )
        return self._apply(res)

    def press(self, event: QueuedInputEvent) -> None:
        if self.is_awaiting_appearance:
            outcome = self.gate.enqueue(
                event,
                snapshot=None,
                focused_document_identifier=self.focused_document_identifier,
            )
            self._record_drop(outcome.dropped)
            return
        if not self.accepts_fcitx_commands:
            return
        snap = self._current_snapshot()
        if (
            not self.gate.has_pending_events
            and self.focused_document_identifier is not None
            and snap.identifier
        ):
            if event.kind == "keyPressed":
                self._submit_to_engine(snap.identifier, event)
            else:
                self._forward_queued_to_engine(snap.identifier, event)
            return
        outcome = self.gate.enqueue(
            event,
            snapshot=snap,
            focused_document_identifier=self.focused_document_identifier,
        )
        self._record_drop(outcome.dropped)
        if outcome.kind == "dispatchDirectly":
            if event.kind == "keyPressed":
                self._submit_to_engine(snap.identifier, event)
            else:
                self._forward_queued_to_engine(snap.identifier, event)
        elif outcome.kind == "queued" and outcome.should_resolve:
            self.poll_or_update()


# --- Executable host scenarios ---


def test_ordinary_opening_replays_letter_punctuation_and_return_once_in_order() -> None:
    field_a = FakeField("doc-A")
    ctrl = SimulatedKeyboardController(active_field=field_a)

    ctrl.view_will_appear()
    events = [
        QueuedInputEvent.key_pressed("n"),
        QueuedInputEvent.forward_key(","),
        QueuedInputEvent.key_pressed("\r", "Enter"),
    ]
    for event in events:
        ctrl.press(event)

    assert ctrl.proxy_reads_while_hidden == 0
    assert ctrl.dispatched == []
    assert ctrl.view_did_appear() == (3, 0)
    # Repeated polls / late didAppear cannot duplicate replay.
    assert ctrl.poll_or_update() == (0, 0)
    assert ctrl.view_did_appear() == (0, 0)

    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert [e for _, e in ctrl.dispatched] == events
    assert all(doc == "doc-A" for doc, _ in ctrl.dispatched)
    assert field_a.text == "n,\n"
    assert ctrl.drops == []


def test_same_field_identified_late_keeps_waiting_across_empty_ids_then_replays() -> (
    None
):
    field_a = FakeField("doc-A", text="hi")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)

    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    ctrl.press(QueuedInputEvent.forward_key("，"))
    ctrl.press(QueuedInputEvent.key_pressed("\r", "Enter"))

    # viewDidAppear sees transient empty UUID: must keep waiting, not drop or replay.
    assert ctrl.view_did_appear() == (0, 0)
    assert ctrl.drops == []
    assert ctrl.gate.has_pending_events

    # Repeated polls with transient empty UUID and unchanged context keep waiting.
    assert ctrl.poll_or_update() == (0, 0)
    assert ctrl.poll_or_update() == (0, 0)
    assert ctrl.gate.has_pending_events

    # Same field finally supplies its UUID with matching context -> replay once, in order.
    ctrl.hide_uuid = False
    assert ctrl.poll_or_update() == (3, 0)
    assert ctrl.poll_or_update() == (0, 0)
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "hin，\n"
    assert ctrl.drops == []


@pytest.mark.parametrize(
    "signal",
    [
        HostChangeSignal.TEXT_WILL_CHANGE,
        HostChangeSignal.TEXT_DID_CHANGE,
        HostChangeSignal.SELECTION_WILL_CHANGE,
        HostChangeSignal.SELECTION_DID_CHANGE,
    ],
)
def test_field_change_before_appear_drops_unowned_batch_never_types_in_b(
    signal: HostChangeSignal,
) -> None:
    field_a = FakeField("doc-A")
    field_b = FakeField("doc-B")
    ctrl = SimulatedKeyboardController(active_field=field_a)

    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    ctrl.press(QueuedInputEvent.key_pressed("\r", "Enter"))

    # Focus moves from A to B before viewDidAppear runs; UIKit notifies the delegate.
    ctrl.active_field = field_b
    ctrl.host_signal(signal)

    assert ctrl.proxy_reads_while_hidden == 0
    assert ctrl.drops == [QueuedInputDrop(2, DropReason.from_signal(signal))]
    assert ctrl.view_did_appear() == (0, 0)
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == ""
    assert field_b.text == ""
    assert ctrl.focused_document_identifier == "doc-B"


@pytest.mark.parametrize(
    "signal",
    [
        HostChangeSignal.TEXT_WILL_CHANGE,
        HostChangeSignal.TEXT_DID_CHANGE,
        HostChangeSignal.SELECTION_WILL_CHANGE,
        HostChangeSignal.SELECTION_DID_CHANGE,
    ],
)
def test_field_change_while_empty_uuid_after_appear_drops_unowned_batch(
    signal: HostChangeSignal,
) -> None:
    field_a = FakeField("doc-A")
    field_b = FakeField("doc-B")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)

    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    assert ctrl.view_did_appear() == (0, 0)
    assert ctrl.gate.has_pending_events

    # Even when A and B are both empty, the host delegate notification drops the unowned batch.
    ctrl.active_field = field_b
    ctrl.hide_uuid = False
    ctrl.host_signal(signal)

    assert ctrl.drops == [QueuedInputDrop(1, DropReason.from_signal(signal))]
    assert ctrl.poll_or_update() == (0, 0)
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == ""
    assert field_b.text == ""


def test_context_change_while_unidentified_drops_without_host_delegate_signal() -> None:
    field_a = FakeField("doc-A", text="")
    field_b = FakeField("doc-B", text="existing draft")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)

    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("\r", "Enter"))
    assert ctrl.view_did_appear() == (0, 0)

    # Even if UIKit delivered no text/selection delegate callback, context differs (hasText/before).
    ctrl.active_field = field_b
    ctrl.hide_uuid = False
    assert ctrl.poll_or_update() == (0, 1)
    assert ctrl.drops == [QueuedInputDrop(1, DropReason.DOCUMENT_CONTEXT_CHANGED)]
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_b.text == "existing draft"


def test_second_read_mismatch_during_view_did_appear_drops_batch() -> None:
    field_a = FakeField("doc-A")
    field_b = FakeField("doc-B")
    ctrl = SimulatedKeyboardController(active_field=field_a)

    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    ctrl.confirm_override = lambda: field_b.snapshot()

    assert ctrl.view_did_appear() == (0, 1)
    assert ctrl.drops == [QueuedInputDrop(1, DropReason.DOCUMENT_CHANGED)]
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == ""
    assert field_b.text == ""


def test_transient_empty_second_read_keeps_waiting_then_replays_or_drops() -> None:
    # Branch 1: Read #1 sees A, Read #2 is transiently empty, later A confirms -> replay to A.
    field_a = FakeField("doc-A")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.forward_key("!"))
    ctrl.confirm_override = lambda: field_a.snapshot(hide_uuid=True)

    assert ctrl.view_did_appear() == (0, 0)
    assert ctrl.gate.has_pending_events
    assert ctrl.poll_or_update() == (1, 0)
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "!"

    # Branch 2: Read #1 sees A, Read #2 is transiently empty, then B arrives -> drop!
    field_a2 = FakeField("doc-A2")
    field_b2 = FakeField("doc-B2")
    ctrl2 = SimulatedKeyboardController(active_field=field_a2)
    ctrl2.view_will_appear()
    ctrl2.press(QueuedInputEvent.forward_key("!"))
    ctrl2.confirm_override = lambda: field_a2.snapshot(hide_uuid=True)
    assert ctrl2.view_did_appear() == (0, 0)
    ctrl2.active_field = field_b2
    assert ctrl2.poll_or_update() == (0, 1)
    assert ctrl2.drops == [QueuedInputDrop(1, DropReason.DOCUMENT_CHANGED)]
    ctrl2.flush_engine_callbacks({"doc-A2": field_a2, "doc-B2": field_b2})
    assert field_a2.text == ""
    assert field_b2.text == ""


def test_same_controller_switch_with_transient_empty_uuid_drops_on_b_replays_on_a() -> (
    None
):
    # Focused on A -> UUID transiently empty -> user taps key -> B arrives -> DROP!
    field_a = FakeField("doc-A")
    field_b = FakeField("doc-B")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.view_did_appear()
    assert ctrl.focused_document_identifier == "doc-A"

    ctrl.hide_uuid = True
    ctrl.press(QueuedInputEvent.key_pressed("s"))
    assert ctrl.gate.has_pending_events

    ctrl.active_field = field_b
    ctrl.hide_uuid = False
    assert ctrl.poll_or_update() == (0, 1)
    assert ctrl.drops == [QueuedInputDrop(1, DropReason.DOCUMENT_CHANGED)]
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == ""
    assert field_b.text == ""

    # Focused on A -> UUID transiently empty -> user taps key -> A returns unchanged -> REPLAY!
    ctrl2 = SimulatedKeyboardController(active_field=field_a)
    ctrl2.view_will_appear()
    ctrl2.view_did_appear()
    ctrl2.hide_uuid = True
    ctrl2.press(QueuedInputEvent.key_pressed("s"))
    ctrl2.hide_uuid = False
    assert ctrl2.poll_or_update() == (1, 0)
    ctrl2.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "s"


def test_dismiss_before_identification_drops_and_ignores_stale_generation() -> None:
    field_a = FakeField("doc-A")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    gen = ctrl.appearance_generation
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    ctrl.press(QueuedInputEvent.forward_key("."))

    ctrl.view_will_disappear()
    assert ctrl.proxy_reads_while_hidden == 0
    assert ctrl.drops == [QueuedInputDrop(2, DropReason.APPEARANCE_ENDED)]

    # A stale didAppear from the dismissed generation is ignored.
    stale = ctrl.gate.did_appear(
        generation=gen,
        accepts_input=True,
        is_probe=False,
        focused_document_identifier=None,
        confirm=lambda: field_a.snapshot(),
        snapshot=field_a.snapshot(),
    )
    assert stale == Resolution("noAction")
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == ""


def test_restarted_appearance_probe_and_config_sync_drop_queued_keys() -> None:
    field_a = FakeField("doc-A")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    ctrl.view_will_appear()
    assert ctrl.drops == [QueuedInputDrop(1, DropReason.APPEARANCE_RESTARTED)]
    assert ctrl.view_did_appear() == (0, 0)

    probe_field = FakeField("doc-probe", is_probe=True)
    ctrl_probe = SimulatedKeyboardController(active_field=probe_field)
    ctrl_probe.view_will_appear()
    ctrl_probe.press(QueuedInputEvent.key_pressed("n"))
    assert ctrl_probe.view_did_appear() == (0, 1)
    assert ctrl_probe.drops == [QueuedInputDrop(1, DropReason.FULL_ACCESS_PROBE)]

    sync_field = FakeField("doc-sync", is_sync_config=True)
    ctrl_sync = SimulatedKeyboardController(active_field=sync_field)
    ctrl_sync.view_will_appear()
    ctrl_sync.press(QueuedInputEvent.key_pressed("n"))
    assert ctrl_sync.view_did_appear() == (0, 1)
    assert ctrl_sync.drops == [QueuedInputDrop(1, DropReason.CONFIG_SYNC)]


def test_host_signals_before_any_key_do_not_drop_subsequent_keys() -> None:
    field_a = FakeField("doc-A")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    # Initial proxy attachment notifications arrive before the user taps anything.
    ctrl.host_signal(HostChangeSignal.TEXT_WILL_CHANGE)
    ctrl.host_signal(HostChangeSignal.TEXT_DID_CHANGE)
    ctrl.host_signal(HostChangeSignal.SELECTION_WILL_CHANGE)
    ctrl.host_signal(HostChangeSignal.SELECTION_DID_CHANGE)

    ctrl.press(QueuedInputEvent.key_pressed("n"))
    assert ctrl.view_did_appear() == (1, 0)
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "n"
    assert ctrl.drops == []


def test_async_callback_after_switch_cannot_land_in_b() -> None:
    field_a = FakeField("doc-A")
    field_b = FakeField("doc-B")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    ctrl.press(QueuedInputEvent.forward_key("。"))
    assert ctrl.view_did_appear() == (2, 0)

    # Focus moves to B before the async engine callbacks return on the main thread.
    ctrl.active_field = field_b
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == ""
    assert field_b.text == ""


def test_combinatorial_switch_timings_never_deliver_field_a_key_to_field_b() -> None:
    """Exhaustively sweep field-A -> field-B switch timings with letters, punctuation, Return."""
    events = (
        QueuedInputEvent.key_pressed("a"),
        QueuedInputEvent.forward_key(","),
        QueuedInputEvent.key_pressed("\r", "Enter"),
    )
    switch_points = (
        "before_appear",
        "during_confirm",
        "after_empty_appear",
        "after_replay",
    )
    signals = (
        HostChangeSignal.TEXT_WILL_CHANGE,
        HostChangeSignal.TEXT_DID_CHANGE,
        HostChangeSignal.SELECTION_WILL_CHANGE,
        HostChangeSignal.SELECTION_DID_CHANGE,
    )
    for event, switch_point, signal, b_has_text in itertools.product(
        events, switch_points, signals, (False, True)
    ):
        field_a = FakeField("doc-A", text="")
        field_b = FakeField("doc-B", text="draft" if b_has_text else "")
        ctrl = SimulatedKeyboardController(
            active_field=field_a,
            hide_uuid=(switch_point == "after_empty_appear"),
        )
        ctrl.view_will_appear()
        ctrl.press(event)

        if switch_point == "before_appear":
            ctrl.active_field = field_b
            ctrl.host_signal(signal)
            ctrl.view_did_appear()
        elif switch_point == "during_confirm":
            ctrl.confirm_override = lambda fb=field_b: fb.snapshot()
            ctrl.view_did_appear()
            ctrl.active_field = field_b
        elif switch_point == "after_empty_appear":
            ctrl.view_did_appear()
            ctrl.active_field = field_b
            ctrl.hide_uuid = False
            ctrl.host_signal(signal)
            ctrl.poll_or_update()
        elif switch_point == "after_replay":
            ctrl.view_did_appear()
            ctrl.active_field = field_b

        ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
        expected_b = "draft" if b_has_text else ""
        assert field_b.text == expected_b, (event, switch_point, signal, b_has_text)
        assert ctrl.proxy_reads_while_hidden == 0


# --- Parity and Swift/C++ source hygiene ---


def test_swift_gate_and_cpp_runtime_match_decision_table_and_hygiene() -> None:
    gate_text = GATE_SWIFT.read_text(encoding="utf-8")
    controller_text = CONTROLLER_SWIFT.read_text(encoding="utf-8")
    runtime_text = RUNTIME_CPP.read_text(encoding="utf-8")

    # Every drop reason and host change signal exists verbatim in QueuedInputGate.swift.
    for reason in DropReason:
        assert f'= "{reason.value}"' in gate_text, reason
    for signal in HostChangeSignal:
        assert f'= "{signal.value}"' in gate_text, signal

    # Swift-format / Swift 6 hygiene checks on the new Swift file.
    for lineno, line in enumerate(gate_text.splitlines(), 1):
        assert len(line) <= 100, (
            f"QueuedInputGate.swift:{lineno} exceeds 100 cols ({len(line)})"
        )
        assert not line.endswith(" "), f"QueuedInputGate.swift:{lineno} trailing space"
        assert "/*" not in line and "*/" not in line, f"block comment at line {lineno}"
        code_line = line.split("//", 1)[0].rstrip()
        assert "case let " not in code_line, (
            f"use let in each bound var at line {lineno}"
        )
        assert not code_line.endswith(";"), f"semicolon at line {lineno}"
    assert "Sendable" in gate_text
    assert "import UIKit" not in gate_text

    # Controller guards empty identifiers in both isCurrentDocument and submitKey.
    assert (
        "guard isCurrentProgram(program), !documentIdentifier.isEmpty"
        in controller_text
    )
    assert "guard !state.identifier.isEmpty else { return }" in controller_text

    # C++ runtime guards empty identifiers and checks active focused IC in forwardQueuedKey.
    process_key = runtime_text[
        runtime_text.index("void processKey(") : runtime_text.index(
            "void forwardQueuedKey("
        )
    ]
    forward_key = runtime_text[
        runtime_text.index("void forwardQueuedKey(") : runtime_text.index(
            "void resetInput("
        )
    ]
    assert "if (documentIdentifier.empty())" in process_key
    assert "if (documentIdentifier.empty())" in forward_key
    assert (
        "auto *ic = frontend->inputContext(program, documentIdentifier);" in forward_key
    )
    assert "if (!ic || !ic->hasFocus())" in forward_key


# --- Direct Swift 6 compilation and execution (macOS CI / any Swift host) ---


SWIFT_HARNESS = r"""
@MainActor
private final class FakeController {
  private var inputQueue = QueuedInputGate()
  private var appearanceGeneration: UInt64 = 0
  private var hasAppeared = false
  private var focusedDocumentIdentifier: String?
  private var currentIdentifier = ""
  private var currentContext = QueuedDocumentContext.empty
  private var confirmOverride: QueuedDocumentSnapshot?
  var replayed = [(String, [QueuedInputEvent])]()
  var drops = [QueuedInputDrop]()

  private func currentDocumentSnapshot() -> QueuedDocumentSnapshot {
    precondition(hasAppeared, "proxy read before viewDidAppear")
    return QueuedDocumentSnapshot(identifier: currentIdentifier, context: currentContext)
  }

  private func confirmSnapshot() -> QueuedDocumentSnapshot {
    if let override = confirmOverride {
      confirmOverride = nil
      return override
    }
    return currentDocumentSnapshot()
  }

  func setHost(
    identifier: String,
    hasText: Bool? = false,
    before: String? = nil,
    selected: String? = nil,
    after: String? = nil
  ) {
    currentIdentifier = identifier
    currentContext = QueuedDocumentContext(
      hasText: hasText,
      contextBeforeInput: before,
      selectedText: selected,
      contextAfterInput: after)
  }

  func setConfirmOverride(_ snapshot: QueuedDocumentSnapshot) {
    confirmOverride = snapshot
  }

  func willAppear() {
    appearanceGeneration &+= 1
    hasAppeared = false
    if let dropped = inputQueue.willAppear(generation: appearanceGeneration) {
      drops.append(dropped)
    }
  }

  func willDisappear() {
    appearanceGeneration &+= 1
    hasAppeared = false
    focusedDocumentIdentifier = nil
    if let dropped = inputQueue.willDisappear(generation: appearanceGeneration) {
      drops.append(dropped)
    }
  }

  func hostChange(_ signal: QueuedHostChangeSignal) {
    if let dropped = inputQueue.noteHostChange(signal) {
      drops.append(dropped)
    }
  }

  func press(_ event: QueuedInputEvent) {
    if !hasAppeared {
      let outcome = inputQueue.enqueue(
        event, snapshot: nil, focusedDocumentIdentifier: focusedDocumentIdentifier)
      if case .queued(let dropped, _) = outcome, let dropped {
        drops.append(dropped)
      }
      return
    }
    let snapshot = currentDocumentSnapshot()
    let outcome = inputQueue.enqueue(
      event, snapshot: snapshot, focusedDocumentIdentifier: focusedDocumentIdentifier)
    if case .queued(let dropped, let shouldResolve) = outcome {
      if let dropped { drops.append(dropped) }
      if shouldResolve { _ = resolve() }
    }
  }

  func didAppear(accepts: Bool = true, isProbe: Bool = false) -> QueuedInputResolution {
    hasAppeared = true
    let first = currentDocumentSnapshot()
    inputQueue.bindAppearingDocument(generation: appearanceGeneration, snapshot: first)
    let res = inputQueue.didAppear(
      generation: appearanceGeneration,
      acceptsInput: accepts,
      isProbe: isProbe,
      focusedDocumentIdentifier: focusedDocumentIdentifier
    ) {
      self.confirmSnapshot()
    }
    apply(res)
    return res
  }

  func resolve() -> QueuedInputResolution {
    let snapshot = currentDocumentSnapshot()
    let res = inputQueue.resolve(
      snapshot: snapshot,
      focusedDocumentIdentifier: focusedDocumentIdentifier
    ) {
      self.confirmSnapshot()
    }
    apply(res)
    return res
  }

  private func apply(_ res: QueuedInputResolution) {
    switch res {
    case .noAction, .waiting:
      break
    case .focusOnly(let id):
      focusedDocumentIdentifier = id
    case .dropped(let drop):
      drops.append(drop)
    case .replay(let replay):
      focusedDocumentIdentifier = replay.documentIdentifier
      replayed.append((replay.documentIdentifier, replay.events))
    }
  }
}

@main
struct QueuedInputGateTests {
  @MainActor
  static func main() {
    // 1. Ordinary opening: letters + punctuation + Return/Search replayed once, in order.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      let batch: [QueuedInputEvent] = [
        .keyPressed("n", "", 0),
        .forwardKey(",", ""),
        .keyPressed("\r", "Enter", 0),
      ]
      for event in batch { ctrl.press(event) }
      _ = ctrl.didAppear()
      _ = ctrl.resolve()
      precondition(ctrl.replayed.count == 1)
      precondition(ctrl.replayed[0].0 == "doc-A" && ctrl.replayed[0].1 == batch)
      precondition(ctrl.drops.isEmpty)
    }

    // 2. Late identification across transient empty UUIDs -> replay once, in order.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "", hasText: true, before: "hi")
      ctrl.willAppear()
      ctrl.press(.keyPressed("n", "", 0))
      ctrl.press(.keyPressed("\r", "Enter", 0))
      precondition(ctrl.didAppear() == .waiting)
      precondition(ctrl.resolve() == .waiting)
      ctrl.setHost(identifier: "doc-A", hasText: true, before: "hi")
      _ = ctrl.resolve()
      precondition(ctrl.replayed.count == 1 && ctrl.replayed[0].0 == "doc-A")
      precondition(ctrl.replayed[0].1.count == 2)
      precondition(ctrl.resolve() == .noAction)
      precondition(ctrl.replayed.count == 1)
    }

    // 3. Field switch before appear via every host delegate signal -> drop, never land in B.
    let signals: [QueuedHostChangeSignal] = [
      .textWillChange, .textDidChange, .selectionWillChange, .selectionDidChange,
    ]
    for signal in signals {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      ctrl.press(.keyPressed("n", "", 0))
      ctrl.setHost(identifier: "doc-B")
      ctrl.hostChange(signal)
      _ = ctrl.didAppear()
      precondition(ctrl.replayed.isEmpty)
      precondition(ctrl.drops == [QueuedInputDrop(count: 1, reason: .from(signal))])
    }

    // 4. Context change while unidentified -> drop without needing host delegate signal.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "", hasText: false, before: nil)
      ctrl.willAppear()
      ctrl.press(.keyPressed("\r", "Enter", 0))
      precondition(ctrl.didAppear() == .waiting)
      ctrl.setHost(identifier: "doc-B", hasText: true, before: "draft")
      _ = ctrl.resolve()
      precondition(ctrl.replayed.isEmpty)
      precondition(ctrl.drops == [QueuedInputDrop(count: 1, reason: .documentContextChanged)])
    }

    // 5. Dismiss before identification -> drop and ignore stale generation.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      ctrl.press(.forwardKey("。", ""))
      ctrl.willDisappear()
      precondition(ctrl.replayed.isEmpty)
      precondition(ctrl.drops == [QueuedInputDrop(count: 1, reason: .appearanceEnded)])
    }

    // 6. Confirm mismatch -> drop (document_changed).
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      ctrl.press(.keyPressed("n", "", 0))
      ctrl.setConfirmOverride(
        QueuedDocumentSnapshot(identifier: "doc-B", context: .empty))
      _ = ctrl.didAppear()
      precondition(ctrl.replayed.isEmpty)
      precondition(ctrl.drops == [QueuedInputDrop(count: 1, reason: .documentChanged)])
    }

    // 7. Same-controller transient empty UUID during switch A -> B drops; A -> A replays.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      _ = ctrl.didAppear()
      ctrl.setHost(identifier: "")
      ctrl.press(.keyPressed("s", "", 0))
      ctrl.setHost(identifier: "doc-B")
      _ = ctrl.resolve()
      precondition(ctrl.replayed.isEmpty)
      precondition(ctrl.drops == [QueuedInputDrop(count: 1, reason: .documentChanged)])
    }
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      _ = ctrl.didAppear()
      ctrl.setHost(identifier: "")
      ctrl.press(.keyPressed("s", "", 0))
      ctrl.setHost(identifier: "doc-A")
      _ = ctrl.resolve()
      precondition(ctrl.replayed.count == 1 && ctrl.replayed[0].0 == "doc-A")
      precondition(ctrl.replayed[0].1 == [.keyPressed("s", "", 0)])
      precondition(ctrl.drops.isEmpty)
    }

    // 8. Transient empty second read keeps waiting, then replays on A or drops on B.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      ctrl.press(.forwardKey("!", ""))
      ctrl.setConfirmOverride(
        QueuedDocumentSnapshot(identifier: "", context: QueuedDocumentContext(
          hasText: false, contextBeforeInput: nil, selectedText: nil, contextAfterInput: nil)))
      precondition(ctrl.didAppear() == .waiting)
      _ = ctrl.resolve()
      precondition(ctrl.replayed.count == 1 && ctrl.replayed[0].0 == "doc-A")
      precondition(ctrl.replayed[0].1 == [.forwardKey("!", "")])
    }

    // 9. Host signal before any key is queued does not drop a later key.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      ctrl.hostChange(.textWillChange)
      ctrl.hostChange(.textDidChange)
      ctrl.press(.keyPressed("n", "", 0))
      _ = ctrl.didAppear()
      precondition(ctrl.replayed.count == 1 && ctrl.replayed[0].0 == "doc-A")
      precondition(ctrl.drops.isEmpty)
    }

    print("QueuedInputGateSwift: all checks passed")
  }
}
"""


def test_swift_queued_input_gate(tmp_path: Path) -> None:
    swift = swift_tool()
    swiftc = Path(swift).with_name("swiftc") if swift else None
    if swiftc is None or not swiftc.is_file():
        swiftc = shutil.which("swiftc")
    if not swiftc:
        pytest.skip("Swift compiler unavailable")

    harness = tmp_path / "harness.swift"
    harness.write_text(SWIFT_HARNESS, encoding="utf-8")
    exe = tmp_path / (
        "queued_input_test.exe" if os.name == "nt" else "queued_input_test"
    )
    compiled = subprocess.run(
        [
            str(swiftc),
            "-swift-version",
            "6",
            str(GATE_SWIFT),
            str(harness),
            "-o",
            str(exe),
        ],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert compiled.returncode == 0, compiled.stderr
    result = subprocess.run(
        [str(exe)], cwd=tmp_path, capture_output=True, encoding="utf-8", check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "QueuedInputGateSwift: all checks passed" in result.stdout


def test_swift_gate_enum_cases_not_empty() -> None:
    gate_text = GATE_SWIFT.read_text(encoding="utf-8")
    reasons = set(re.findall(r'case \w+ = "([a-z_]+)"', gate_text))
    expected = {r.value for r in DropReason} | {s.value for s in HostChangeSignal}
    assert reasons == expected
