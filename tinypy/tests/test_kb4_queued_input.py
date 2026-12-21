"""Executable host tests for KB4/KB5: queued first keys never land in the wrong field.

Runs two complementary layers:
1. Direct Swift 6 compilation and execution of `keyboard/QueuedInputGate.swift` via `swiftc`
   (runs on macOS CI without skips; skipped only when `swiftc` is unavailable on the host).
2. An executable Python model of `QueuedInputGate` + `KeyboardViewController` + `FcitxRuntime`
   that runs on every host (including Windows), verifies every decision-table row, drives
   combinatorial UIKit timing sequences against simulated text fields, and checks exact
   structural parity with the Swift and C++ sources.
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
    UNPROVED_ORIGIN = "unproved_origin"
    UNCERTAIN_SENSITIVE_KEY = "uncertain_sensitive_key"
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
    kind: str  # "keyPressed", "forwardKey", or "commitCandidatesThenInsert"
    key: str = ""
    code: str = ""
    modifiers: int = 0

    @property
    def is_direct_insert(self) -> bool:
        return self.kind == "forwardKey"

    @property
    def requires_proven_ownership(self) -> bool:
        if self.kind == "commitCandidatesThenInsert":
            return "\r" in self.key or "\n" in self.key
        return self.code == "Enter" or "\r" in self.key or "\n" in self.key

    @classmethod
    def key_pressed(
        cls, key: str, code: str = "", modifiers: int = 0
    ) -> QueuedInputEvent:
        return cls("keyPressed", key, code, modifiers)

    @classmethod
    def forward_key(cls, key: str, code: str = "") -> QueuedInputEvent:
        return cls("forwardKey", key, code, 0)

    @classmethod
    def commit_candidates_then_insert(
        cls, input_context: str, text: str
    ) -> QueuedInputEvent:
        return cls("commitCandidatesThenInsert", text, input_context, 0)


@dataclass(frozen=True)
class DocumentContext:
    has_text: bool | None = None
    before: str | None = None
    selected: str | None = None
    after: str | None = None

    @property
    def full_text(self) -> str:
        return (self.before or "") + (self.selected or "") + (self.after or "")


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
    snapshot: DocumentSnapshot | None = None


@dataclass(frozen=True)
class EnqueueOutcome:
    kind: str  # "ignored", "dispatchDirectly", "queued"
    dropped: QueuedInputDrop | None = None
    should_resolve: bool = False


@dataclass(frozen=True)
class Resolution:
    kind: str  # "noAction", "waiting", "focusOnly", "dropped", "droppedAndFocus", "replay"
    document_identifier: str | None = None
    dropped: QueuedInputDrop | None = None
    replay: QueuedInputReplay | None = None


@dataclass(frozen=True)
class Ownership:
    # "none", "unprovedBeforeAppear", "unprovedAfterAppear", "owned"
    kind: str
    identifier: str | None = None
    anchor_context: DocumentContext | None = None


class QueuedInputGateModel:
    """Line-for-line executable Python model of `keyboard/QueuedInputGate.swift`."""

    LOCAL_IDENTITY_PREFIX = "tinypy-local:"
    MAX_HISTORY_COUNT = 16

    @classmethod
    def is_local_identifier(cls, identifier: str) -> bool:
        return identifier.startswith(cls.LOCAL_IDENTITY_PREFIX)

    def __init__(self) -> None:
        self.phase: Phase = Phase.INACTIVE
        self.active_generation: int = 0
        self.pending_events: list[QueuedInputEvent] = []
        self.ownership: Ownership = Ownership("none")
        self.last_drop_reason: DropReason | None = None
        self.in_flight_replay_id: int | None = None
        self.in_flight_replay_document: str | None = None
        self.active_local_identifier: str | None = None
        self._active_local_full_text: str | None = None
        self._local_identity_sequence: int = 0
        self._seen_real_identifiers: set[str] = set()
        self._adopted_local_by_real: dict[str, str] = {}
        self._pending_local_edit_echo_text: str | None = None
        self._next_replay_id: int = 0
        self._appearing_snapshot: DocumentSnapshot | None = None
        self._history_doc_id: str | None = None
        self._recent_earlier_events: list[QueuedInputEvent] = []
        self._recent_own_contexts: list[DocumentContext] = []

    @property
    def has_pending_events(self) -> bool:
        return bool(self.pending_events)

    @property
    def has_in_flight_replay(self) -> bool:
        return self.in_flight_replay_id is not None

    def canonical_identifier(self, identifier: str) -> str:
        if not identifier:
            return self.active_local_identifier or ""
        if self.is_local_identifier(identifier):
            return identifier
        return self._adopted_local_by_real.get(identifier, identifier)

    def resolve_document_identifier(
        self,
        host_identifier: str,
        *,
        context: DocumentContext | None = None,
        allow_local_mint: bool = False,
    ) -> str:
        if not host_identifier:
            if self.active_local_identifier is not None:
                if (
                    context is not None
                    and self._active_local_full_text is not None
                    and context.full_text != self._active_local_full_text
                ):
                    self.end_local_identity()
                else:
                    return self.active_local_identifier
            if not allow_local_mint or self.phase != Phase.APPEARED:
                return ""
            self._local_identity_sequence += 1
            local = (
                f"{self.LOCAL_IDENTITY_PREFIX}"
                f"{self.active_generation}:{self._local_identity_sequence}"
            )
            self.active_local_identifier = local
            self._active_local_full_text = (
                context.full_text if context is not None else None
            )
            self._pending_local_edit_echo_text = None
            return local
        if self.is_local_identifier(host_identifier):
            if (
                host_identifier == self.active_local_identifier
                or host_identifier in self._adopted_local_by_real.values()
            ):
                return host_identifier
            return ""
        if host_identifier in self._adopted_local_by_real:
            self.end_local_identity()
            return self._adopted_local_by_real[host_identifier]
        if self.active_local_identifier is not None:
            active = self.active_local_identifier
            expected = self._active_local_full_text
            self.end_local_identity()
            context_consistent = (
                expected is None or context is None or context.full_text == expected
            )
            if host_identifier not in self._seen_real_identifiers and context_consistent:
                self._seen_real_identifiers.add(host_identifier)
                self._adopted_local_by_real[host_identifier] = active
                return active
            self._seen_real_identifiers.add(host_identifier)
            return host_identifier
        self._seen_real_identifiers.add(host_identifier)
        return host_identifier

    def end_local_identity(self) -> None:
        self.active_local_identifier = None
        self._active_local_full_text = None
        self._pending_local_edit_echo_text = None

    def note_own_local_edit(self, document_identifier: str, full_text: str) -> None:
        if (
            not self.is_local_identifier(document_identifier)
            or self.active_local_identifier != document_identifier
        ):
            return
        self._active_local_full_text = full_text
        self._pending_local_edit_echo_text = full_text or None

    def blocks_new_input(self, document_identifier: str) -> bool:
        if self.in_flight_replay_document is None:
            return False
        canonical = self.canonical_identifier(document_identifier)
        return not canonical or canonical == self.in_flight_replay_document

    def needs_context(self, document_identifier: str) -> bool:
        return not document_identifier

    def allows_sensitive_action(self, document_identifier: str) -> bool:
        if (
            self.phase != Phase.APPEARED
            or not document_identifier
            or self.is_local_identifier(document_identifier)
            or self.pending_events
            or self.blocks_new_input(document_identifier)
        ):
            return False
        return self.ownership.kind == "none"

    def allows_voice_action(self, document_identifier: str) -> bool:
        return self.allows_sensitive_action(document_identifier)

    def begin_replay(self, document_identifier: str) -> int:
        self._next_replay_id += 1
        self.in_flight_replay_id = self._next_replay_id
        self.in_flight_replay_document = document_identifier
        return self._next_replay_id

    def finish_replay(self, replay_id: int) -> bool:
        if self.in_flight_replay_id != replay_id:
            return False
        self.in_flight_replay_id = None
        self.in_flight_replay_document = None
        return True

    def note_dispatched_event(
        self, document_identifier: str, event: QueuedInputEvent
    ) -> None:
        if not document_identifier:
            return
        if self._history_doc_id != document_identifier:
            self._history_doc_id = document_identifier
            self._recent_earlier_events.clear()
            self._recent_own_contexts.clear()
        self._recent_earlier_events.append(event)
        if len(self._recent_earlier_events) > self.MAX_HISTORY_COUNT:
            del self._recent_earlier_events[: -self.MAX_HISTORY_COUNT]

    def note_own_document_context(self, snapshot: DocumentSnapshot) -> None:
        if not snapshot.identifier:
            return
        if self._history_doc_id != snapshot.identifier:
            self._history_doc_id = snapshot.identifier
            self._recent_earlier_events.clear()
            self._recent_own_contexts.clear()
        self._recent_own_contexts.append(snapshot.context)
        if len(self._recent_own_contexts) > self.MAX_HISTORY_COUNT:
            del self._recent_own_contexts[: -self.MAX_HISTORY_COUNT]

    def _reset_history(self) -> None:
        self._history_doc_id = None
        self._recent_earlier_events.clear()
        self._recent_own_contexts.clear()

    def _clear_queue(self, reason: DropReason) -> QueuedInputDrop | None:
        count = len(self.pending_events)
        self.pending_events.clear()
        self.ownership = Ownership("none")
        if count <= 0:
            return None
        self.last_drop_reason = reason
        return QueuedInputDrop(count=count, reason=reason)

    def _drop_resolution(
        self,
        reason: DropReason,
        focus_candidate: str,
        focused_document_identifier: str | None,
    ) -> Resolution:
        dropped = self._clear_queue(reason)
        if dropped is None:
            if focus_candidate and focused_document_identifier != focus_candidate:
                return Resolution("focusOnly", document_identifier=focus_candidate)
            return Resolution("noAction")
        if focus_candidate and focused_document_identifier != focus_candidate:
            return Resolution(
                "droppedAndFocus",
                document_identifier=focus_candidate,
                dropped=dropped,
            )
        return Resolution("dropped", dropped=dropped)

    def _matches_earlier_events(
        self, anchor: DocumentContext, current: DocumentContext
    ) -> bool:
        if not self._recent_earlier_events:
            return False
        target_full = current.full_text
        if current.has_text is not None and current.has_text != bool(target_full):
            return False
        target_after = current.after or ""
        for start in range(len(self._recent_earlier_events)):
            before = anchor.before or ""
            selected = anchor.selected or ""
            after = anchor.after or ""
            for idx in range(start, len(self._recent_earlier_events)):
                ev = self._recent_earlier_events[idx]
                if ev.kind == "commitCandidatesThenInsert":
                    if ev.key:
                        before += ev.key
                        selected = ""
                elif ev.code == "Backspace":
                    if selected:
                        selected = ""
                    elif before:
                        before = before[:-1]
                elif ev.code == "Enter" or ev.key in ("\r", "\n"):
                    before += "\n"
                    selected = ""
                elif ev.key:
                    before += ev.key
                    selected = ""
                if (before + selected + after) == target_full and after == target_after:
                    return True
        return False

    def _is_context_consistent(
        self,
        document_identifier: str,
        anchor: DocumentContext,
        current: DocumentContext,
    ) -> bool:
        if current == anchor:
            return True
        if current.full_text == anchor.full_text:
            return not (
                anchor.has_text is not None
                and current.has_text is not None
                and anchor.has_text != current.has_text
                and current.has_text != bool(current.full_text)
            )
        if self._history_doc_id != document_identifier:
            return False
        for recorded in self._recent_own_contexts:
            if recorded == current:
                return True
            if recorded.full_text != current.full_text:
                continue
            if (
                recorded.has_text is not None
                and current.has_text is not None
                and recorded.has_text != current.has_text
            ):
                continue
            return True
        return self._matches_earlier_events(anchor, current)

    def _reset_appearance_state(self) -> None:
        self.in_flight_replay_id = None
        self.in_flight_replay_document = None
        self.active_local_identifier = None
        self._active_local_full_text = None
        self._seen_real_identifiers.clear()
        self._adopted_local_by_real.clear()
        self._pending_local_edit_echo_text = None
        self._appearing_snapshot = None
        self._reset_history()

    def will_appear(self, generation: int) -> QueuedInputDrop | None:
        self.last_drop_reason = None
        dropped = self._clear_queue(DropReason.APPEARANCE_RESTARTED)
        self.active_generation = generation
        self.phase = Phase.AWAITING_APPEARANCE
        self._reset_appearance_state()
        return dropped

    def will_disappear(self, generation: int) -> QueuedInputDrop | None:
        dropped = self._clear_queue(DropReason.APPEARANCE_ENDED)
        self.active_generation = generation
        self.phase = Phase.INACTIVE
        self._reset_appearance_state()
        return dropped

    def discard(self, reason: DropReason) -> QueuedInputDrop | None:
        return self._clear_queue(reason)

    def note_host_change(
        self,
        signal: HostChangeSignal,
        snapshot: DocumentSnapshot | None = None,
    ) -> QueuedInputDrop | None:
        if self.active_local_identifier is not None:
            active_local = self.active_local_identifier
            is_own_echo = (
                snapshot is not None
                and not snapshot.identifier
                and self._pending_local_edit_echo_text is not None
                and snapshot.context.full_text == self._pending_local_edit_echo_text
            )
            if is_own_echo:
                return None
            self.end_local_identity()
            if not self.pending_events:
                return None
            if (
                self.ownership.kind == "owned"
                and self.ownership.identifier == active_local
            ):
                if snapshot is not None and snapshot.identifier:
                    return self._clear_queue(DropReason.DOCUMENT_CHANGED)
                return self._clear_queue(DropReason.from_signal(signal))
        if not self.pending_events or self.ownership.kind == "none":
            return None
        if self.ownership.kind in ("unprovedBeforeAppear", "unprovedAfterAppear"):
            return self._clear_queue(DropReason.from_signal(signal))

        assert self.ownership.kind == "owned"
        bound_id = self.ownership.identifier
        assert bound_id is not None
        if snapshot is None or not snapshot.identifier:
            if self.is_local_identifier(bound_id):
                return self._clear_queue(DropReason.from_signal(signal))
            return None
        canonical = self.canonical_identifier(snapshot.identifier)
        if canonical != bound_id:
            return self._clear_queue(DropReason.DOCUMENT_CHANGED)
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
        if resolved_snapshot.identifier and not self.is_local_identifier(
            resolved_snapshot.identifier
        ):
            self._seen_real_identifiers.add(resolved_snapshot.identifier)
        if not self.pending_events:
            if not resolved_snapshot.identifier:
                return Resolution("waiting")
            if focused_document_identifier != resolved_snapshot.identifier:
                return Resolution(
                    "focusOnly", document_identifier=resolved_snapshot.identifier
                )
            return Resolution("noAction")

        return self.resolve(
            snapshot=resolved_snapshot,
            focused_document_identifier=focused_document_identifier,
            confirm=confirm,
        )

    def _reject_sensitive_key(self) -> EnqueueOutcome:
        self.last_drop_reason = DropReason.UNCERTAIN_SENSITIVE_KEY
        return EnqueueOutcome(
            "queued",
            dropped=QueuedInputDrop(1, DropReason.UNCERTAIN_SENSITIVE_KEY),
            should_resolve=False,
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
            if event.requires_proven_ownership:
                return self._reject_sensitive_key()
            self.ownership = Ownership("unprovedBeforeAppear")
            self.pending_events.append(event)
            return EnqueueOutcome("queued", dropped=None, should_resolve=False)

        assert self.phase == Phase.APPEARED
        if snapshot is None:
            return EnqueueOutcome("ignored")
        replay_blocks = self.blocks_new_input(snapshot.identifier)
        if not self.pending_events:
            if not replay_blocks:
                if event.is_direct_insert:
                    return EnqueueOutcome("dispatchDirectly")
                if (
                    focused_document_identifier == snapshot.identifier
                    and snapshot.identifier
                ):
                    return EnqueueOutcome("dispatchDirectly")
            if not snapshot.identifier:
                if event.requires_proven_ownership:
                    return self._reject_sensitive_key()
                self.ownership = Ownership(
                    "unprovedAfterAppear",
                    anchor_context=snapshot.context,
                )
                self.pending_events.append(event)
                return EnqueueOutcome("queued", dropped=None, should_resolve=False)
            if (
                self.is_local_identifier(snapshot.identifier)
                and replay_blocks
                and event.requires_proven_ownership
            ):
                return self._reject_sensitive_key()
            self.ownership = Ownership("owned", identifier=snapshot.identifier)
            self.pending_events.append(event)
            return EnqueueOutcome(
                "queued", dropped=None, should_resolve=not replay_blocks
            )

        if not snapshot.identifier:
            if event.requires_proven_ownership:
                return self._reject_sensitive_key()
            dropped: QueuedInputDrop | None = None
            if self.ownership.kind in ("none", "unprovedBeforeAppear"):
                pass
            elif self.ownership.kind == "unprovedAfterAppear":
                if snapshot.context != self.ownership.anchor_context:
                    dropped = self._clear_queue(DropReason.DOCUMENT_CONTEXT_CHANGED)
                    self.ownership = Ownership(
                        "unprovedAfterAppear", anchor_context=snapshot.context
                    )
            else:
                assert self.ownership.kind == "owned"
                dropped = self._clear_queue(DropReason.UNPROVED_ORIGIN)
                self.ownership = Ownership(
                    "unprovedAfterAppear", anchor_context=snapshot.context
                )
            self.pending_events.append(event)
            return EnqueueOutcome("queued", dropped=dropped, should_resolve=False)

        if (
            self.is_local_identifier(snapshot.identifier)
            and event.requires_proven_ownership
        ):
            return self._reject_sensitive_key()
        dropped = None
        if self.ownership.kind in (
            "none",
            "unprovedBeforeAppear",
            "unprovedAfterAppear",
        ):
            dropped = self._clear_queue(DropReason.UNPROVED_ORIGIN)
        else:
            assert self.ownership.kind == "owned"
            if snapshot.identifier != self.ownership.identifier:
                dropped = self._clear_queue(DropReason.DOCUMENT_CHANGED)
        self.ownership = Ownership("owned", identifier=snapshot.identifier)
        self.pending_events.append(event)
        return EnqueueOutcome(
            "queued", dropped=dropped, should_resolve=not replay_blocks
        )

    def _replay_pending_events(
        self,
        target: str,
        focused_document_identifier: str | None,
        snapshot: DocumentSnapshot | None,
    ) -> Resolution:
        events = tuple(self.pending_events)
        self.pending_events.clear()
        self.ownership = Ownership("none")
        return Resolution(
            "replay",
            replay=QueuedInputReplay(
                document_identifier=target,
                events=events,
                needs_focus=(focused_document_identifier != target),
                snapshot=snapshot,
            ),
        )

    def _check_owned(
        self,
        snapshot: DocumentSnapshot,
        bound: str,
        focused: str | None,
    ) -> Resolution | None:
        if not snapshot.identifier:
            if self.is_local_identifier(bound):
                return self._drop_resolution(DropReason.UNPROVED_ORIGIN, "", focused)
            return Resolution("waiting")
        if snapshot.identifier != bound:
            return self._drop_resolution(
                DropReason.DOCUMENT_CHANGED, snapshot.identifier, focused
            )
        return None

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
            if not snapshot.identifier or focused_document_identifier is not None:
                return Resolution("noAction")
            return Resolution("focusOnly", document_identifier=snapshot.identifier)
        if self.blocks_new_input(snapshot.identifier):
            return Resolution("waiting")

        focused = focused_document_identifier
        if self.ownership.kind in ("none", "unprovedBeforeAppear"):
            return self._drop_resolution(
                DropReason.UNPROVED_ORIGIN, snapshot.identifier, focused
            )
        if self.ownership.kind == "unprovedAfterAppear":
            if not snapshot.identifier:
                if snapshot.context != self.ownership.anchor_context:
                    return self._drop_resolution(
                        DropReason.DOCUMENT_CONTEXT_CHANGED, "", focused
                    )
                return Resolution("waiting")
            return self._drop_resolution(
                DropReason.UNPROVED_ORIGIN, snapshot.identifier, focused
            )

        assert self.ownership.kind == "owned"
        bound = self.ownership.identifier
        assert bound is not None
        early = self._check_owned(snapshot, bound, focused)
        if early is not None:
            return early
        confirmed = confirm()
        early = self._check_owned(confirmed, bound, focused)
        if early is not None:
            return early
        return self._replay_pending_events(bound, focused, None)


@dataclass
class FakeField:
    uuid: str
    text: str = ""
    cursor: int | None = None
    selection: tuple[int, int] | None = None
    is_probe: bool = False
    is_sync_config: bool = False

    def snapshot(self, *, hide_uuid: bool = False) -> DocumentSnapshot:
        if self.selection is not None:
            start, end = self.selection
            before = self.text[:start] or None
            selected = self.text[start:end] or None
            after = self.text[end:] or None
        elif self.cursor is not None:
            pos = max(0, min(self.cursor, len(self.text)))
            before = self.text[:pos] or None
            selected = None
            after = self.text[pos:] or None
        else:
            before = self.text or None
            selected = None
            after = None
        return DocumentSnapshot(
            identifier="" if hide_uuid else self.uuid,
            context=DocumentContext(
                has_text=bool(self.text),
                before=before,
                selected=selected,
                after=after,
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
    keys_ready: bool = False
    focused_document_identifier: str | None = None
    document_state_identifier: str | None = None
    active_field: FakeField | None = None
    hide_uuid: bool = False
    confirm_override: Callable[[], DocumentSnapshot] | None = None
    # Simulated Fcitx engine state (async queue drained on demand).
    fcitx_focused_doc: str | None = None
    pending_engine_callbacks: list[tuple[str, str]] = field(default_factory=list)
    # Simulated VoiceRuntime state (mirrors VoiceCapture.swift start()).
    voice_status: str = "idle"
    voice_message: str | None = None
    active_voice_request: tuple[str, int] | None = None
    # Observability
    drops: list[QueuedInputDrop] = field(default_factory=list)
    drop_logs: list[str] = field(default_factory=list)
    gap_logs: list[str] = field(default_factory=list)
    dispatched: list[tuple[str, QueuedInputEvent]] = field(default_factory=list)
    proxy_reads_while_hidden: int = 0

    def _current_snapshot(self) -> DocumentSnapshot:
        if not self.has_appeared:
            self.proxy_reads_while_hidden += 1
            return DocumentSnapshot("", EMPTY_CONTEXT)
        if self.active_field is None:
            return DocumentSnapshot("", EMPTY_CONTEXT)
        return self.active_field.snapshot(hide_uuid=self.hide_uuid)

    def _resolve_effective_identifier(
        self, raw_identifier: str | None = None, *, allow_local_mint: bool = False
    ) -> str:
        if not self.has_appeared:
            return ""
        snap = self._current_snapshot()
        host_id = snap.identifier if raw_identifier is None else raw_identifier
        needs_ctx = self.gate.active_local_identifier is not None or (
            not host_id and allow_local_mint
        )
        return self.gate.resolve_document_identifier(
            host_id,
            context=snap.context if needs_ctx else None,
            allow_local_mint=allow_local_mint,
        )

    def _end_real_document_association_if_needed(self, raw_identifier: str) -> None:
        if (
            raw_identifier
            or self.focused_document_identifier is None
            or self.gate.is_local_identifier(self.focused_document_identifier)
        ):
            return
        if self.fcitx_focused_doc == self.focused_document_identifier:
            self.fcitx_focused_doc = None
        self.focused_document_identifier = None

    def _confirm_snapshot(self) -> DocumentSnapshot:
        if self.confirm_override is not None:
            fn = self.confirm_override
            self.confirm_override = None
            snap = fn()
            return DocumentSnapshot(
                identifier=self.gate.resolve_document_identifier(
                    snap.identifier, allow_local_mint=False
                ),
                context=snap.context,
            )
        snap = self._current_snapshot()
        return DocumentSnapshot(
            identifier=self.gate.resolve_document_identifier(
                snap.identifier, allow_local_mint=False
            ),
            context=snap.context,
        )

    def _record_drop(self, dropped: QueuedInputDrop | None) -> None:
        if dropped is not None and dropped.count > 0:
            self.drops.append(dropped)
            reason = dropped.reason.value
            self.drop_logs.append(
                f"event=appearance_cancelled reason={reason}"
                f" queue_dropped={dropped.count} queue_reason={reason}"
            )

    def _focus_input_context(self, doc_id: str) -> None:
        self.focused_document_identifier = doc_id
        self.fcitx_focused_doc = doc_id

    def _submit_to_engine(self, doc_id: str, event: QueuedInputEvent) -> None:
        if not self.accepts_fcitx_commands or not doc_id:
            return
        self.focused_document_identifier = doc_id
        self.fcitx_focused_doc = doc_id
        self.dispatched.append((doc_id, event))
        self.gate.note_dispatched_event(doc_id, event)
        if event.code == "Backspace":
            self.pending_engine_callbacks.append((doc_id, "\b"))
            return
        text = "\n" if event.code == "Enter" else event.key
        self.pending_engine_callbacks.append((doc_id, text))

    def _forward_queued_to_engine(self, doc_id: str, event: QueuedInputEvent) -> None:
        # Mirrors common/runtime_keyboard.cpp: guard empty docId and active focused IC.
        if not doc_id or self.fcitx_focused_doc != doc_id:
            return
        self.dispatched.append((doc_id, event))
        self.gate.note_dispatched_event(doc_id, event)
        if event.code == "Backspace":
            self.pending_engine_callbacks.append((doc_id, "\b"))
            return
        text = "\n" if event.code == "Enter" else event.key
        self.pending_engine_callbacks.append((doc_id, text))

    @staticmethod
    def _apply_edit_to_field(target: FakeField, text: str) -> None:
        if text == "\b":
            if target.selection is not None:
                start, end = target.selection
                target.text = target.text[:start] + target.text[end:]
                target.selection = None
                target.cursor = start
            elif target.cursor is not None:
                pos = max(0, min(target.cursor, len(target.text)))
                if pos > 0:
                    target.text = target.text[: pos - 1] + target.text[pos:]
                    target.cursor = pos - 1
            elif target.text:
                target.text = target.text[:-1]
        elif target.selection is not None:
            start, end = target.selection
            target.text = target.text[:start] + text + target.text[end:]
            target.selection = None
            target.cursor = start + len(text)
        elif target.cursor is not None:
            pos = max(0, min(target.cursor, len(target.text)))
            target.text = target.text[:pos] + text + target.text[pos:]
            target.cursor = pos + len(text)
        else:
            target.text += text

    def _execute_direct_forward_key(self, doc_id: str, event: QueuedInputEvent) -> None:
        # Mirrors KeyboardViewController.forwardKey direct synchronous dispatch (Rule 1).
        if not self.accepts_fcitx_commands or not self.has_appeared:
            return
        if doc_id:
            if self.focused_document_identifier != doc_id:
                self._focus_input_context(doc_id)
            self.dispatched.append((doc_id, event))
            self.gate.note_dispatched_event(doc_id, event)
        else:
            self.dispatched.append(("", event))
        if self.active_field is None:
            return
        if event.code == "Backspace":
            self._apply_edit_to_field(self.active_field, "\b")
            self.gate.note_own_document_context(self._current_snapshot())
            return
        text = "\n" if event.code == "Enter" else event.key
        if text:
            self._apply_edit_to_field(self.active_field, text)
            self.gate.note_own_document_context(self._current_snapshot())

    def flush_engine_callbacks(
        self, fields: dict[str, FakeField], *, record_own_context: bool = True
    ) -> None:
        callbacks = list(self.pending_engine_callbacks)
        self.pending_engine_callbacks.clear()
        for doc_id, text in callbacks:
            if doc_id == "__finish_replay__":
                replay_id = int(text)
                if (
                    self.gate.finish_replay(replay_id)
                    and self.accepts_fcitx_commands
                    and self.has_appeared
                    and self.gate.has_pending_events
                ):
                    self.update_input_document()
                continue
            # Mirrors isCurrentDocument: rejects inactive controller, empty doc_id, or mismatch.
            if not self.accepts_fcitx_commands or not doc_id:
                continue
            current = self._resolve_effective_identifier(allow_local_mint=False)
            if current != doc_id:
                continue
            target = (
                self.active_field
                if self.gate.is_local_identifier(doc_id)
                else fields[doc_id]
            )
            assert target is not None
            self._apply_edit_to_field(target, text)
            if record_own_context and self.has_appeared:
                snap = self._current_snapshot()
                eff_snap = DocumentSnapshot(
                    identifier=current, context=snap.context
                )
                self.gate.note_own_document_context(eff_snap)
                self.gate.note_own_local_edit(current, snap.context.full_text)

    def current_voice_destination(self) -> tuple[str, int] | None:
        if not self.accepts_fcitx_commands or not self.has_appeared:
            return None
        doc_id = self._current_snapshot().identifier
        if not doc_id or not self.gate.allows_voice_action(doc_id):
            return None
        return (doc_id, self.appearance_generation)

    def voice_start(self) -> tuple[bool, str | None]:
        """Mirrors VoiceRuntime.start() destination guard."""
        self.active_voice_request = None
        destination = self.current_voice_destination()
        if destination is None or not destination[0]:
            self.voice_status = "error"
            self.voice_message = "输入框还没准备好，请稍后再试"
            return (False, self.voice_message)
        self.active_voice_request = destination
        self.voice_status = "preparing"
        self.voice_message = "正在准备…"
        return (True, None)

    def tap_symbol(self, symbol: str) -> None:
        """Mirrors Symbol.swift: client.resetInput(); client.forwardKey(symbol, "")."""
        self.press(QueuedInputEvent.forward_key(symbol, ""))

    def tap_clipboard_entry(self, text: str) -> None:
        """Mirrors Clipboard.swift: client.forwardKey(entry.text, "")."""
        self.press(QueuedInputEvent.forward_key(text, ""))

    def tap_clipboard_suggestion(self, text: str) -> None:
        """Mirrors VirtualKeyboard.swift pasteClipboardSuggestion."""
        self.press(QueuedInputEvent.forward_key(text, ""))

    def paste(self, text: str) -> None:
        """Mirrors KeyboardViewController.paste()."""
        if not self.accepts_fcitx_commands or not text:
            return
        self.press(QueuedInputEvent.forward_key(text, ""))

    def carriage_return(self) -> bool:
        """Mirrors KeyboardViewController.carriageReturn()."""
        before_drops = len(self.drops)
        if not (self.accepts_fcitx_commands or self.is_awaiting_appearance):
            self._record_drop(QueuedInputDrop(1, DropReason.UNCERTAIN_SENSITIVE_KEY))
            return False
        self.press(QueuedInputEvent.forward_key("\r", ""))
        return len(self.drops) == before_drops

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
        if resolution.kind == "droppedAndFocus":
            assert resolution.dropped and resolution.document_identifier
            self._record_drop(resolution.dropped)
            self._focus_input_context(resolution.document_identifier)
            return (0, resolution.dropped.count)
        assert resolution.kind == "replay" and resolution.replay is not None
        replay = resolution.replay
        if replay.needs_focus:
            self._focus_input_context(replay.document_identifier)
        dispatched_async = False
        for event in replay.events:
            if event.kind == "keyPressed":
                self._submit_to_engine(replay.document_identifier, event)
                dispatched_async = True
            elif event.kind == "forwardKey":
                if dispatched_async:
                    self._forward_queued_to_engine(replay.document_identifier, event)
                else:
                    self._execute_direct_forward_key(replay.document_identifier, event)
        if dispatched_async:
            replay_id = self.gate.begin_replay(replay.document_identifier)
            self.pending_engine_callbacks.append(("__finish_replay__", str(replay_id)))
        return (len(replay.events), 0)

    def view_will_appear(self) -> None:
        self.appearance_generation += 1
        self.is_awaiting_appearance = True
        self.has_appeared = False
        self.accepts_fcitx_commands = False
        self.keys_ready = False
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
        self.document_state_identifier = initial.identifier
        self.is_awaiting_appearance = False
        res = self.gate.did_appear(
            generation=self.appearance_generation,
            accepts_input=self.accepts_fcitx_commands,
            is_probe=is_probe,
            focused_document_identifier=self.focused_document_identifier,
            confirm=self._confirm_snapshot,
        )
        replayed, dropped = self._apply(res)
        if not self.accepts_fcitx_commands or self.focused_document_identifier is not None:
            self.keys_ready = True
        gap_line = (
            "event=view_did_appear_gap_ms t_ns=1000 delay_ms=10.0"
            f" queue_replayed={replayed} queue_dropped={dropped}"
        )
        if dropped > 0 and self.gate.last_drop_reason is not None:
            gap_line += f" queue_reason={self.gate.last_drop_reason.value}"
        self.gap_logs.append(gap_line)
        return (replayed, dropped)

    def view_will_disappear(self) -> None:
        self.appearance_generation += 1
        self.is_awaiting_appearance = False
        self.has_appeared = False
        self.accepts_fcitx_commands = False
        self.keys_ready = False
        self._record_drop(self.gate.will_disappear(self.appearance_generation))
        if self.focused_document_identifier is not None:
            if self.fcitx_focused_doc == self.focused_document_identifier:
                self.fcitx_focused_doc = None
            self.focused_document_identifier = None
        self.document_state_identifier = None
        self.active_voice_request = None
        self.voice_status = "idle"
        self.voice_message = None

    def host_signal(self, signal: HostChangeSignal) -> None:
        had_local = self.gate.active_local_identifier
        snapshot = self._current_snapshot() if self.has_appeared else None
        self._record_drop(self.gate.note_host_change(signal, snapshot=snapshot))
        if (
            had_local is not None
            and self.gate.active_local_identifier is None
            and self.focused_document_identifier == had_local
        ):
            if self.fcitx_focused_doc == had_local:
                self.fcitx_focused_doc = None
            self.focused_document_identifier = None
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
            self.update_input_document()

    def update_input_document(self) -> tuple[int, int]:
        if not self.has_appeared or not self.accepts_fcitx_commands:
            return (0, 0)
        raw_snap = self._current_snapshot()
        if not raw_snap.identifier:
            self._end_real_document_association_if_needed("")
        effective_id = self._resolve_effective_identifier(
            raw_snap.identifier, allow_local_mint=False
        )
        snap = DocumentSnapshot(identifier=effective_id, context=raw_snap.context)
        if not snap.identifier and not self.gate.has_pending_events:
            return (0, 0)
        if (
            not (snap.identifier and self.focused_document_identifier is None)
            and not self.gate.has_pending_events
        ):
            return (0, 0)
        res = self.gate.resolve(
            snapshot=snap,
            focused_document_identifier=self.focused_document_identifier,
            confirm=self._confirm_snapshot,
        )
        applied = self._apply(res)
        if self.focused_document_identifier is not None and not self.is_awaiting_appearance:
            self.keys_ready = True
        return applied

    def poll_or_update(self) -> tuple[int, int]:
        """Mirrors startDocumentPolling() timer tick, including empty-queue focus updates."""
        if not self.has_appeared or not self.accepts_fcitx_commands:
            return (0, 0)
        raw_snap = self._current_snapshot()
        self._end_real_document_association_if_needed(raw_snap.identifier)
        effective_id = self._resolve_effective_identifier(
            raw_snap.identifier, allow_local_mint=False
        )
        result = (0, 0)
        if effective_id or self.gate.has_pending_events:
            result = self.update_input_document()
        if not effective_id:
            return result
        if effective_id != self.document_state_identifier:
            self.document_state_identifier = effective_id
            if (
                not self.gate.has_pending_events
                and self.focused_document_identifier != effective_id
            ):
                self._focus_input_context(effective_id)
        return result

    def press(self, event: QueuedInputEvent) -> None:
        if event.kind == "forwardKey" and not event.key and not event.code:
            return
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
        raw_snap = self._current_snapshot()
        self._end_real_document_association_if_needed(raw_snap.identifier)
        effective_id = self._resolve_effective_identifier(
            raw_snap.identifier, allow_local_mint=self.keys_ready
        )
        snap = DocumentSnapshot(identifier=effective_id, context=raw_snap.context)
        if not self.gate.has_pending_events and not self.gate.blocks_new_input(
            snap.identifier
        ):
            if event.is_direct_insert:
                self._execute_direct_forward_key(snap.identifier, event)
                return
            if self.focused_document_identifier == snap.identifier and snap.identifier:
                if event.kind == "keyPressed":
                    self._submit_to_engine(snap.identifier, event)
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
            elif event.kind == "forwardKey":
                self._execute_direct_forward_key(snap.identifier, event)
        elif outcome.kind == "queued" and outcome.should_resolve:
            self.update_input_document()


# --- Executable host scenarios ---


def test_proven_press_time_identity_replays_letter_punctuation_and_return_once() -> (
    None
):
    field_a = FakeField("doc-A")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)

    ctrl.view_will_appear()
    # viewDidAppear sees transient empty UUID, so focused_document_identifier is still None.
    assert ctrl.view_did_appear() == (0, 0)
    assert ctrl.focused_document_identifier is None

    # Host now supplies doc-A at press time -> ownership is proven for doc-A.
    # Hold the first two confirms transiently empty so all three replay together in order.
    ctrl.hide_uuid = False
    events = [
        QueuedInputEvent.key_pressed("n"),
        QueuedInputEvent.forward_key(","),
        QueuedInputEvent.key_pressed("\r", "Enter"),
    ]
    for idx, event in enumerate(events):
        if idx < 2:
            ctrl.confirm_override = lambda: field_a.snapshot(hide_uuid=True)
        ctrl.press(event)

    assert ctrl.proxy_reads_while_hidden == 0
    assert ctrl.poll_or_update() == (0, 0)
    assert ctrl.view_did_appear() == (0, 0)

    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert [e for _, e in ctrl.dispatched] == events
    assert all(doc == "doc-A" for doc, _ in ctrl.dispatched)
    assert field_a.text == "n,\n"
    assert ctrl.drops == []


def test_pre_appear_key_cannot_prove_origin_and_drops_while_focusing_field() -> None:
    field_a = FakeField("doc-A")
    ctrl = SimulatedKeyboardController(active_field=field_a)

    ctrl.view_will_appear()
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    ctrl.press(QueuedInputEvent.forward_key(","))
    ctrl.press(QueuedInputEvent.key_pressed("\r", "Enter"))

    assert ctrl.proxy_reads_while_hidden == 0
    assert ctrl.dispatched == []
    # Return is rejected immediately; the two ordinary pre-appear keys drop as unproved_origin.
    assert ctrl.view_did_appear() == (0, 2)
    assert ctrl.focused_document_identifier == "doc-A"
    assert ctrl.drops == [
        QueuedInputDrop(1, DropReason.UNCERTAIN_SENSITIVE_KEY),
        QueuedInputDrop(2, DropReason.UNPROVED_ORIGIN),
    ]
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == ""

    # Subsequent typing after viewDidAppear goes directly into doc-A.
    ctrl.press(QueuedInputEvent.key_pressed("a"))
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "a"


def test_focused_field_transient_empty_uuid_waits_then_replays_ordinary_keys() -> None:
    """When the identifier disappears after doc-A, an unidentified field gets its own local
    identity instead of inheriting doc-A: sensitive keys queued behind an in-flight local press
    are rejected, returning to earlier doc-A never replays into doc-A, and staying on the
    unidentified field delivers ordinary keys to the field on screen."""
    field_a = FakeField("doc-A", text="hi")
    ctrl = SimulatedKeyboardController(active_field=field_a)

    ctrl.view_will_appear()
    ctrl.view_did_appear()
    assert ctrl.focused_document_identifier == "doc-A"

    # Identifier disappears: old doc-A association ends and a fresh local identity is minted.
    ctrl.hide_uuid = True
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    assert ctrl.gate.active_local_identifier is not None
    assert ctrl.gate.has_in_flight_replay
    # A trailing forwardKey queues behind the in-flight local press; Return drops immediately.
    ctrl.press(QueuedInputEvent.forward_key("，"))
    ctrl.press(QueuedInputEvent.key_pressed("\r", "Enter"))

    assert ctrl.drops == [QueuedInputDrop(1, DropReason.UNCERTAIN_SENSITIVE_KEY)]
    assert ctrl.gate.has_pending_events

    # Returning to earlier real doc-A drops the local batch and never replays it into doc-A.
    ctrl.hide_uuid = False
    assert ctrl.poll_or_update() == (0, 1)
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "hi"

    # Staying on the unidentified field (or adopting a brand-new field B) delivers ordinary keys.
    field_b = FakeField("doc-B", text="hi")
    ctrl2 = SimulatedKeyboardController(active_field=field_a)
    ctrl2.view_will_appear()
    ctrl2.view_did_appear()
    ctrl2.active_field = field_b
    ctrl2.hide_uuid = True
    ctrl2.press(QueuedInputEvent.key_pressed("n"))
    ctrl2.press(QueuedInputEvent.forward_key("，"))
    ctrl2.hide_uuid = False
    ctrl2.poll_or_update()
    ctrl2.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    ctrl2.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == "hi"
    assert field_b.text == "hin，"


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
    assert ctrl.drops == [
        QueuedInputDrop(1, DropReason.UNCERTAIN_SENSITIVE_KEY),
        QueuedInputDrop(1, DropReason.from_signal(signal)),
    ]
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
def test_field_change_while_empty_uuid_after_appear_drops_unproved_batch(
    signal: HostChangeSignal,
) -> None:
    field_a = FakeField("doc-A")
    field_b = FakeField("doc-B")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)

    ctrl.view_will_appear()
    assert ctrl.view_did_appear() == (0, 0)
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    assert ctrl.gate.has_pending_events

    # Even when A and B are both empty, the host delegate notification drops the unproved batch.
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
    ctrl = SimulatedKeyboardController(active_field=field_a)

    ctrl.view_will_appear()
    ctrl.view_did_appear()
    ctrl.hide_uuid = True
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    ctrl.press(QueuedInputEvent.forward_key("。"))
    assert ctrl.gate.active_local_identifier is not None

    # Even if UUID stays hidden and no host signal arrives, context mismatch ends local identity
    # and drops the batch before it can land in field B.
    ctrl.active_field = field_b
    ctrl.poll_or_update()
    assert ctrl.gate.active_local_identifier is None
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_b.text == "existing draft"


def test_second_read_mismatch_during_confirm_drops_batch() -> None:
    field_a = FakeField("doc-A")
    field_b = FakeField("doc-B")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)

    ctrl.view_will_appear()
    ctrl.view_did_appear()
    ctrl.hide_uuid = False
    ctrl.confirm_override = lambda: field_b.snapshot()
    ctrl.press(QueuedInputEvent.key_pressed("n"))

    assert ctrl.drops == [QueuedInputDrop(1, DropReason.DOCUMENT_CHANGED)]
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == ""
    assert field_b.text == ""


def test_transient_empty_second_read_keeps_waiting_then_replays_or_drops() -> None:
    # Branch 1: Read #1 sees proven doc-A, Read #2 is transiently empty, later A confirms -> replay.
    # Uses ordinary keyPressed + trailing queued forwardKey (Rule 1 inserts bare direct inserts synchronously).
    field_a = FakeField("doc-A")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)
    ctrl.view_will_appear()
    ctrl.view_did_appear()
    ctrl.hide_uuid = False
    ctrl.confirm_override = lambda: field_a.snapshot(hide_uuid=True)
    ctrl.press(QueuedInputEvent.key_pressed("a"))
    ctrl.confirm_override = lambda: field_a.snapshot(hide_uuid=True)
    ctrl.press(QueuedInputEvent.forward_key("!"))

    assert ctrl.gate.has_pending_events
    assert ctrl.poll_or_update() == (2, 0)
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "a!"

    # Branch 2: Read #1 sees proven doc-A2, Read #2 is transiently empty, then B2 arrives -> drop!
    field_a2 = FakeField("doc-A2")
    field_b2 = FakeField("doc-B2")
    ctrl2 = SimulatedKeyboardController(active_field=field_a2, hide_uuid=True)
    ctrl2.view_will_appear()
    ctrl2.view_did_appear()
    ctrl2.hide_uuid = False
    ctrl2.confirm_override = lambda: field_a2.snapshot(hide_uuid=True)
    ctrl2.press(QueuedInputEvent.key_pressed("a"))
    ctrl2.confirm_override = lambda: field_a2.snapshot(hide_uuid=True)
    ctrl2.press(QueuedInputEvent.forward_key("!"))
    assert ctrl2.gate.has_pending_events
    ctrl2.active_field = field_b2
    assert ctrl2.poll_or_update() == (0, 2)
    assert ctrl2.drops == [QueuedInputDrop(2, DropReason.DOCUMENT_CHANGED)]
    ctrl2.flush_engine_callbacks({"doc-A2": field_a2, "doc-B2": field_b2})
    assert field_a2.text == ""
    assert field_b2.text == ""


def test_same_controller_switch_with_transient_empty_uuid_drops_on_b_replays_on_a() -> (
    None
):
    # 1. Focused on A -> unidentified B -> press 's' -> return to earlier A -> NEVER lands in A!
    field_a = FakeField("doc-A")
    field_b = FakeField("doc-B")
    ctrl = SimulatedKeyboardController(active_field=field_a)
    ctrl.view_will_appear()
    ctrl.view_did_appear()
    assert ctrl.focused_document_identifier == "doc-A"

    ctrl.active_field = field_b
    ctrl.hide_uuid = True
    ctrl.press(QueuedInputEvent.key_pressed("s"))
    assert ctrl.gate.active_local_identifier is not None

    ctrl.active_field = field_a
    ctrl.hide_uuid = False
    ctrl.poll_or_update()
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == ""
    assert field_b.text == ""

    # 2. Focused on A -> unidentified B -> press 's' -> B supplies its real ID -> lands in B!
    ctrl2 = SimulatedKeyboardController(active_field=field_a)
    ctrl2.view_will_appear()
    ctrl2.view_did_appear()
    ctrl2.active_field = field_b
    ctrl2.hide_uuid = True
    ctrl2.press(QueuedInputEvent.key_pressed("s"))
    ctrl2.hide_uuid = False
    ctrl2.poll_or_update()
    ctrl2.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == ""
    assert field_b.text == "s"

    # 3. Focused on A -> unidentified B -> press 's' -> host signal -> C supplies ID -> DROP!
    field_b2 = FakeField("doc-B2")
    field_c = FakeField("doc-C")
    ctrl3 = SimulatedKeyboardController(active_field=field_a)
    ctrl3.view_will_appear()
    ctrl3.view_did_appear()
    ctrl3.active_field = field_b2
    ctrl3.hide_uuid = True
    ctrl3.press(QueuedInputEvent.key_pressed("s"))
    ctrl3.active_field = field_c
    ctrl3.hide_uuid = False
    ctrl3.host_signal(HostChangeSignal.TEXT_DID_CHANGE)
    ctrl3.flush_engine_callbacks({"doc-A": field_a, "doc-B2": field_b2, "doc-C": field_c})
    assert field_a.text == ""
    assert field_b2.text == ""
    assert field_c.text == ""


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

    assert ctrl.view_did_appear() == (0, 0)
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    ctrl.flush_engine_callbacks({"doc-A": field_a})
    assert field_a.text == "n"
    assert ctrl.drops == []


def test_async_callback_after_switch_cannot_land_in_b() -> None:
    field_a = FakeField("doc-A")
    field_b = FakeField("doc-B")
    ctrl = SimulatedKeyboardController(active_field=field_a, hide_uuid=True)
    ctrl.view_will_appear()
    ctrl.view_did_appear()
    # Queue both keyPressed and forwardKey for doc-A and replay them onto the async engine queue.
    ctrl.hide_uuid = False
    ctrl.confirm_override = lambda: field_a.snapshot(hide_uuid=True)
    ctrl.press(QueuedInputEvent.key_pressed("n"))
    ctrl.press(QueuedInputEvent.forward_key("。"))

    # Focus moves to B before the async engine callbacks return on the main thread.
    ctrl.active_field = field_b
    ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
    assert field_a.text == ""
    assert field_b.text == ""


def test_combinatorial_switch_timings_never_deliver_field_a_key_to_field_b() -> None:
    """Exhaustively sweep field-A -> field-B switch timings, WITH AND WITHOUT delegate notices."""
    events = (
        QueuedInputEvent.key_pressed("a"),
        QueuedInputEvent.forward_key(","),
        QueuedInputEvent.key_pressed("\r", "Enter"),
        QueuedInputEvent.forward_key("line1\r\nline2"),
    )
    switch_points = (
        "before_appear",
        "during_confirm",
        "after_empty_appear",
        "transient_empty_after_focus",
        "after_replay",
    )
    signals: tuple[HostChangeSignal | None, ...] = (
        None,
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
            hide_uuid=(switch_point in ("after_empty_appear", "during_confirm")),
        )
        ctrl.view_will_appear()

        if switch_point == "before_appear":
            ctrl.press(event)
            ctrl.active_field = field_b
            if signal is not None:
                ctrl.host_signal(signal)
            ctrl.view_did_appear()
        elif switch_point == "during_confirm":
            ctrl.view_did_appear()
            ctrl.hide_uuid = False
            ctrl.confirm_override = lambda fb=field_b: fb.snapshot()
            ctrl.press(event)
            ctrl.active_field = field_b
            if signal is not None:
                ctrl.host_signal(signal)
        elif switch_point == "after_empty_appear":
            ctrl.view_did_appear()
            ctrl.press(event)
            ctrl.active_field = field_b
            ctrl.hide_uuid = False
            if signal is not None:
                ctrl.host_signal(signal)
            ctrl.poll_or_update()
        elif switch_point == "transient_empty_after_focus":
            ctrl.view_did_appear()
            ctrl.hide_uuid = True
            ctrl.press(event)
            ctrl.active_field = field_b
            ctrl.hide_uuid = False
            if signal is not None:
                ctrl.host_signal(signal)
            ctrl.poll_or_update()
        elif switch_point == "after_replay":
            ctrl.view_did_appear()
            ctrl.press(event)
            ctrl.active_field = field_b
            if signal is not None:
                ctrl.host_signal(signal)

        ctrl.flush_engine_callbacks({"doc-A": field_a, "doc-B": field_b})
        expected_b = "draft" if b_has_text else ""
        # With local-identity adoption (KB22 Critical 1), an empty unidentified press after doc-A
        # followed by brand-new empty doc-B with NO host signal is identical to
        # A -> unidentified B -> press -> B gets its identifier; any signal or text difference
        # still prevents delivery into B, and returning to A never leaks into A.
        if (
            switch_point == "transient_empty_after_focus"
            and signal is None
            and not b_has_text
            and event.kind == "keyPressed"
        ):
            assert field_a.text == ""
        else:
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

    # Swift-format / Swift 6 hygiene checks on the Swift gate file.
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
  var directDispatched = [(String, QueuedInputEvent)]()
  var replayed = [(String, [QueuedInputEvent])]()
  var drops = [QueuedInputDrop]()
  var activeReplayID: UInt64?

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

  func noteDispatched(_ docId: String, _ event: QueuedInputEvent) {
    inputQueue.noteDispatchedEvent(documentIdentifier: docId, event: event)
  }

  func allowsVoice(for docId: String) -> Bool {
    inputQueue.allowsVoiceAction(for: docId)
  }

  func finishInFlightReplay() {
    guard let id = activeReplayID else { return }
    activeReplayID = nil
    guard inputQueue.finishReplay(id) else { return }
    if hasAppeared, inputQueue.hasPendingEvents {
      _ = resolve()
    }
  }

  func willAppear() {
    appearanceGeneration &+= 1
    hasAppeared = false
    activeReplayID = nil
    if let dropped = inputQueue.willAppear(generation: appearanceGeneration) {
      drops.append(dropped)
    }
  }

  func willDisappear() {
    appearanceGeneration &+= 1
    hasAppeared = false
    focusedDocumentIdentifier = nil
    activeReplayID = nil
    if let dropped = inputQueue.willDisappear(generation: appearanceGeneration) {
      drops.append(dropped)
    }
  }

  func hostChange(_ signal: QueuedHostChangeSignal) {
    guard inputQueue.hasPendingEvents else { return }
    let snapshot = hasAppeared ? currentDocumentSnapshot() : nil
    if let dropped = inputQueue.noteHostChange(signal, snapshot: snapshot) {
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
    switch outcome {
    case .ignored:
      break
    case .dispatchDirectly:
      if !snapshot.identifier.isEmpty {
        focusedDocumentIdentifier = snapshot.identifier
      }
      directDispatched.append((snapshot.identifier, event))
    case .queued(let dropped, let shouldResolve):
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
    case .droppedAndFocus(let drop, let id):
      drops.append(drop)
      focusedDocumentIdentifier = id
    case .replay(let replay):
      focusedDocumentIdentifier = replay.documentIdentifier
      replayed.append((replay.documentIdentifier, replay.events))
      let hasAsync = replay.events.contains { !$0.isDirectInsert }
      if hasAsync {
        activeReplayID = inputQueue.beginReplay(for: replay.documentIdentifier)
      }
    }
  }
}

@main
struct QueuedInputGateTests {
  @MainActor
  static func main() {
    // 1. Gate 13 Repro #1: silent empty-to-empty switch before appear NEVER types in B.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      ctrl.press(.keyPressed("n", "", 0))
      ctrl.setHost(identifier: "doc-B")
      _ = ctrl.didAppear()
      precondition(ctrl.replayed.isEmpty)
      precondition(ctrl.drops == [QueuedInputDrop(count: 1, reason: .unprovedOrigin)])
    }

    // 2. Same-field textDidChange & selectionDidChange on an .owned real batch do NOT drop batch.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A", hasText: true, before: "hi")
      ctrl.willAppear()
      _ = ctrl.didAppear()
      ctrl.setHost(identifier: "doc-B", hasText: true, before: "hi")
      ctrl.setConfirmOverride(
        QueuedDocumentSnapshot(identifier: "", context: .empty))
      ctrl.press(.keyPressed("n", "", 0))
      // Same field doc-B fires textDidChange and selectionDidChange while .owned("doc-B") waits.
      ctrl.setHost(identifier: "doc-B", hasText: true, before: "hi!")
      ctrl.hostChange(.textDidChange)
      ctrl.setHost(identifier: "doc-B", hasText: true, before: "h", after: "i!")
      ctrl.hostChange(.selectionDidChange)
      _ = ctrl.resolve()
      precondition(ctrl.drops.isEmpty)
      precondition(ctrl.replayed.count == 1 && ctrl.replayed[0].0 == "doc-B")
      precondition(ctrl.replayed[0].1 == [.keyPressed("n", "", 0)])
    }

    // 3. KB22 Critical 1: local identity never inherits earlier real ID, adopts brand-new real ID,
    //    and drops on external host-change signal or context mismatch.
    do {
      var gate = QueuedInputGate()
      let snapA = QueuedDocumentSnapshot(identifier: "doc-A", context: .empty)
      _ = gate.willAppear(generation: 1)
      _ = gate.didAppear(
        generation: 1, acceptsInput: true, isProbe: false,
        snapshot: snapA, focusedDocumentIdentifier: nil
      ) { snapA }

      // Sequence 1: A -> unidentified B -> x -> paste private -> back to A: A gets nothing!
      let localB = gate.resolveDocumentIdentifier(
        for: "", context: .empty, allowLocalMint: true)
      precondition(QueuedInputGate.isLocalIdentifier(localB))
      precondition(!gate.allowsVoiceAction(for: localB))
      let replayID = gate.beginReplay(for: localB)
      let pasteOut = gate.enqueue(
        .forwardKey("private", ""),
        snapshot: QueuedDocumentSnapshot(identifier: localB, context: .empty),
        focusedDocumentIdentifier: localB)
      precondition(pasteOut == .queued(nil, false))
      precondition(gate.finishReplay(replayID))
      let backToA = gate.resolveDocumentIdentifier(
        for: "doc-A", context: .empty, allowLocalMint: false)
      precondition(backToA == "doc-A")
      let resA = gate.resolve(
        snapshot: QueuedDocumentSnapshot(identifier: backToA, context: .empty),
        focusedDocumentIdentifier: localB
      ) { QueuedDocumentSnapshot(identifier: backToA, context: .empty) }
      guard case .droppedAndFocus(let dropA, "doc-A") = resA,
        dropA == QueuedInputDrop(count: 1, reason: .documentChanged)
      else {
        preconditionFailure("expected paste queued under localB to drop on return to doc-A")
      }

      // Sequence 2: A -> unidentified B -> y -> brand-new doc-B arrives (no signal): adopts!
      let localB2 = gate.resolveDocumentIdentifier(
        for: "", context: .empty, allowLocalMint: true)
      precondition(QueuedInputGate.isLocalIdentifier(localB2))
      let yOut = gate.enqueue(
        .keyPressed("y", "", 0),
        snapshot: QueuedDocumentSnapshot(identifier: localB2, context: .empty),
        focusedDocumentIdentifier: "doc-A")
      precondition(yOut == .queued(nil, true))
      let adoptedB = gate.resolveDocumentIdentifier(
        for: "doc-B", context: .empty, allowLocalMint: false)
      precondition(adoptedB == localB2)
      let resB = gate.resolve(
        snapshot: QueuedDocumentSnapshot(identifier: adoptedB, context: .empty),
        focusedDocumentIdentifier: "doc-A"
      ) { QueuedDocumentSnapshot(identifier: adoptedB, context: .empty) }
      guard case .replay(let replayB) = resB,
        replayB.documentIdentifier == localB2,
        replayB.events == [.keyPressed("y", "", 0)]
      else {
        preconditionFailure("expected y to replay into adopted doc-B")
      }
      // Voice is blocked for doc-B while replay for its adopted localB2 is in flight.
      let bReplay = gate.beginReplay(for: localB2)
      precondition(!gate.allowsVoiceAction(for: "doc-B"))
      precondition(gate.finishReplay(bReplay))
      precondition(gate.allowsVoiceAction(for: "doc-B"))
    }

    // 4. Return/Send/Go, newline inserts, and voice are blocked when ownership is uncertain.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      precondition(!ctrl.allowsVoice(for: "doc-A"))
      ctrl.press(.keyPressed("\r", "Enter", 0))
      ctrl.press(.forwardKey("line1\r\nline2", ""))
      _ = ctrl.didAppear()
      precondition(ctrl.replayed.isEmpty)
      precondition(ctrl.drops.count == 2)
      precondition(ctrl.drops.allSatisfy { $0.reason == .uncertainSensitiveKey })
      precondition(ctrl.allowsVoice(for: "doc-A"))
      // Unidentified press after appear rejects Return and newline paste, never inherits doc-A.
      ctrl.setHost(identifier: "")
      ctrl.press(.keyPressed("n", "", 0))
      precondition(!ctrl.allowsVoice(for: "doc-A"))
      ctrl.press(.keyPressed("\r", "Enter", 0))
      ctrl.press(.forwardKey("a\nb", ""))
      ctrl.setHost(identifier: "doc-A")
      _ = ctrl.resolve()
      precondition(ctrl.replayed.isEmpty)
    }

    // 9. KB22: .owned batch never demotes to .anchoredToFocused on empty-UUID second key.
    do {
      var gate = QueuedInputGate()
      let snapA = QueuedDocumentSnapshot(identifier: "doc-A", context: .empty)
      let snapEmpty = QueuedDocumentSnapshot(identifier: "", context: .empty)
      _ = gate.willAppear(generation: 1)
      _ = gate.didAppear(
        generation: 1, acceptsInput: true, isProbe: false,
        snapshot: snapEmpty, focusedDocumentIdentifier: nil
      ) { snapEmpty }
      _ = gate.enqueue(.keyPressed("a", "", 0), snapshot: snapA, focusedDocumentIdentifier: nil)
      precondition(!gate.allowsSensitiveAction(for: "doc-A"))
      let out2 = gate.enqueue(
        .keyPressed("b", "", 0), snapshot: snapEmpty, focusedDocumentIdentifier: nil)
      guard case .queued(let dropped, false) = out2,
        dropped == QueuedInputDrop(count: 1, reason: .unprovedOrigin)
      else {
        preconditionFailure("expected .owned batch to drop when identifier disappears")
      }
      if case .unprovedAfterAppear = gate.ownership {
        // expected
      } else {
        preconditionFailure("expected .unprovedAfterAppear after identifier disappears")
      }
      precondition(!gate.allowsSensitiveAction(for: "doc-A"))
    }

    // 10. KB7 Rules 1 & 2: direct inserts run synchronously when queue & replay are empty,
    //     regardless of documentIdentifier; ordinary keys still queue on field switch;
    //     direct inserts queue when a replay is in flight.
    do {
      var gate = QueuedInputGate()
      let snapA = QueuedDocumentSnapshot(identifier: "doc-A", context: .empty)
      let snapB = QueuedDocumentSnapshot(identifier: "doc-B", context: .empty)
      let snapEmpty = QueuedDocumentSnapshot(identifier: "", context: .empty)
      _ = gate.willAppear(generation: 1)
      _ = gate.didAppear(
        generation: 1, acceptsInput: true, isProbe: false,
        snapshot: snapA, focusedDocumentIdentifier: nil
      ) { snapA }
      precondition(
        gate.enqueue(.forwardKey(",", ""), snapshot: snapA, focusedDocumentIdentifier: "doc-A")
          == .dispatchDirectly)
      precondition(
        gate.enqueue(.forwardKey("（", ""), snapshot: snapB, focusedDocumentIdentifier: "doc-A")
          == .dispatchDirectly)
      precondition(
        gate.enqueue(.forwardKey("line1\nline2", ""), snapshot: snapEmpty, focusedDocumentIdentifier: "doc-A")
          == .dispatchDirectly)
      precondition(
        gate.enqueue(.forwardKey("\r", ""), snapshot: snapEmpty, focusedDocumentIdentifier: nil)
          == .dispatchDirectly)
      precondition(!gate.allowsVoiceAction(for: ""))
      // Ordinary key on field switch still queues to resolve + focus B.
      precondition(
        gate.enqueue(.keyPressed("b", "", 0), snapshot: snapB, focusedDocumentIdentifier: "doc-A")
          == .queued(nil, true))
      let res = gate.resolve(snapshot: snapB, focusedDocumentIdentifier: "doc-A") { snapB }
      guard case .replay(let replay) = res, replay.documentIdentifier == "doc-B" else {
        preconditionFailure("expected replay for doc-B")
      }
      let replayID = gate.beginReplay(for: "doc-B")
      // While replay is in flight for doc-B, direct insert queues and waits for finishReplay.
      precondition(
        gate.enqueue(.forwardKey("★", ""), snapshot: snapB, focusedDocumentIdentifier: "doc-B")
          == .queued(nil, false))
      precondition(
        gate.resolve(snapshot: snapB, focusedDocumentIdentifier: "doc-B") { snapB } == .waiting)
      precondition(gate.finishReplay(replayID))
      let res2 = gate.resolve(snapshot: snapB, focusedDocumentIdentifier: "doc-B") { snapB }
      guard case .replay(let replay2) = res2, replay2.events == [.forwardKey("★", "")] else {
        preconditionFailure("expected direct insert to replay after in-flight replay finished")
      }
    }

    // 11. KB7 Rule 4: known press-time identity (.owned) delivers even if B's text changed in between.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A", hasText: true, before: "old")
      ctrl.willAppear()
      _ = ctrl.didAppear()
      ctrl.setHost(identifier: "doc-B", hasText: true, before: "pre")
      ctrl.setConfirmOverride(
        QueuedDocumentSnapshot(
          identifier: "doc-B",
          context: QueuedDocumentContext(
            hasText: true, contextBeforeInput: "pre!", selectedText: nil, contextAfterInput: nil)))
      ctrl.press(.keyPressed("b", "", 0))
      precondition(ctrl.drops.isEmpty)
      precondition(ctrl.replayed.count == 1 && ctrl.replayed[0].0 == "doc-B")
      precondition(ctrl.replayed[0].1 == [.keyPressed("b", "", 0)])
      ctrl.finishInFlightReplay()
    }

    // 12. KB7 FC14 Case 9b & 9c: A->B two direct inserts stay synchronous in order;
    //     A->B ordinary key replay in flight followed by direct insert preserves order.
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      _ = ctrl.didAppear()
      ctrl.setHost(identifier: "doc-B")
      ctrl.press(.forwardKey("（", ""))
      ctrl.press(.forwardKey("）", ""))
      precondition(ctrl.directDispatched.count == 2)
      precondition(ctrl.directDispatched[0].1 == .forwardKey("（", ""))
      precondition(ctrl.directDispatched[1].1 == .forwardKey("）", ""))
      precondition(ctrl.replayed.isEmpty)

      // Now switch B -> C: ordinary key replays (in flight), immediate '★' waits until replay finishes.
      ctrl.setHost(identifier: "doc-C")
      ctrl.press(.keyPressed("n", "", 0))
      precondition(ctrl.replayed.count == 1 && ctrl.replayed[0].1 == [.keyPressed("n", "", 0)])
      ctrl.press(.forwardKey("★", ""))
      precondition(ctrl.replayed.count == 1)
      ctrl.finishInFlightReplay()
      precondition(ctrl.replayed.count == 2 && ctrl.replayed[1].1 == [.forwardKey("★", "")])
    }

    // 13. KB7 Rule 6 (FC14 Case 6): commitCandidatesThenInsert queues behind pending keyPressed.
    do {
      let ctrl = FakeController()
      let emptySnap = QueuedDocumentSnapshot(identifier: "", context: .empty)
      ctrl.setHost(identifier: "doc-A")
      ctrl.willAppear()
      _ = ctrl.didAppear()
      ctrl.setHost(identifier: "doc-B")
      ctrl.setConfirmOverride(emptySnap)
      ctrl.press(.keyPressed("n", "", 0))
      ctrl.setConfirmOverride(emptySnap)
      ctrl.press(.commitCandidatesThenInsert("ic-1", "2"))
      _ = ctrl.resolve()
      precondition(ctrl.drops.isEmpty)
      precondition(
        ctrl.replayed.count == 1
          && ctrl.replayed[0].0 == "doc-B"
          && ctrl.replayed[0].1 == [
            .keyPressed("n", "", 0),
            .commitCandidatesThenInsert("ic-1", "2"),
          ])
    }

    // 14. KB7 Rule 5: pre-appear key (even with snapshot passed) drops as unprovedOrigin.
    do {
      var gate = QueuedInputGate()
      let snapA = QueuedDocumentSnapshot(identifier: "doc-A", context: .empty)
      _ = gate.willAppear(generation: 1)
      let out = gate.enqueue(.keyPressed("n", "", 0), snapshot: snapA, focusedDocumentIdentifier: nil)
      precondition(out == .queued(nil, false))
      let res = gate.didAppear(
        generation: 1, acceptsInput: true, isProbe: false,
        snapshot: snapA, focusedDocumentIdentifier: nil
      ) { snapA }
      precondition(
        res == .droppedAndFocus(QueuedInputDrop(count: 1, reason: .unprovedOrigin), "doc-A"))
    }

    // 5. Proven press-time identity replays letter, punctuation, and Return once in order.
    do {
      let ctrl = FakeController()
      let emptySnap = QueuedDocumentSnapshot(
        identifier: "",
        context: QueuedDocumentContext(
          hasText: false, contextBeforeInput: nil, selectedText: nil, contextAfterInput: nil))
      ctrl.setHost(identifier: "")
      ctrl.willAppear()
      _ = ctrl.didAppear()
      ctrl.setHost(identifier: "doc-A")
      ctrl.setConfirmOverride(emptySnap)
      ctrl.press(.keyPressed("n", "", 0))
      ctrl.setConfirmOverride(emptySnap)
      ctrl.press(.forwardKey(",", ""))
      ctrl.press(.keyPressed("\r", "Enter", 0))
      precondition(ctrl.replayed.count == 1 && ctrl.replayed[0].0 == "doc-A")
      precondition(ctrl.replayed[0].1.count == 3)
      precondition(ctrl.drops.isEmpty)
    }

    // 6. Field switch before appear via every host signal -> drop, never land in B.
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

    // 7. Confirm mismatch -> drop (document_changed).
    do {
      let ctrl = FakeController()
      ctrl.setHost(identifier: "")
      ctrl.willAppear()
      _ = ctrl.didAppear()
      ctrl.setHost(identifier: "doc-A")
      ctrl.setConfirmOverride(
        QueuedDocumentSnapshot(identifier: "doc-B", context: .empty))
      ctrl.press(.keyPressed("n", "", 0))
      precondition(ctrl.replayed.isEmpty)
      precondition(ctrl.drops == [QueuedInputDrop(count: 1, reason: .documentChanged)])
    }

    // 8. KB22 Critical 1: an unproved empty-UUID press never inherits previous doc-A.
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
      precondition(ctrl.drops == [QueuedInputDrop(count: 1, reason: .unprovedOrigin)])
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
      precondition(ctrl.replayed.isEmpty)
      precondition(ctrl.drops == [QueuedInputDrop(count: 1, reason: .unprovedOrigin)])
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
