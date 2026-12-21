"""KB7 table-driven tests: 11 FC14 section 2 scenarios against shipped 5201 (d147274).

Drives an explicit two-queue asynchronous host model (C++ Fcitx dispatcher FIFO +
Swift DispatchQueue.main.async FIFO + RIME pinyin preedit + clipboard suggestion banner)
backed by `QueuedInputGateModel` mirroring the KB7 Swift and C++ implementation.
Every row checks either exact parity with shipped 5201 or an explicitly named safer
wrong-field outcome.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import pytest
from test_kb4_queued_input import (
    CONTROLLER_SWIFT,
    EMPTY_CONTEXT,
    GATE_SWIFT,
    RUNTIME_CPP,
    DocumentContext,
    DocumentSnapshot,
    DropReason,
    QueuedInputDrop,
    QueuedInputEvent,
    QueuedInputGateModel,
    Resolution,
)
from test_r10_safe_traits import swift_function, without_comments

ROOT = Path(__file__).resolve().parents[2]
IOSFRONTEND_SWIFT = ROOT / "iosfrontend" / "iosfrontend.swift"
PROTOCOL_SWIFT = ROOT / "protocol" / "FcitxProtocol.swift"
VIRTUAL_KEYBOARD_SWIFT = ROOT / "uipanel" / "VirtualKeyboard.swift"
KEY_SWIFT = ROOT / "uipanel" / "Key.swift"


@dataclass
class AsyncFakeField:
    """Simulated UITextDocumentProxy with marked text (preedit) and selection."""

    uuid: str
    text: str = ""
    marked_text: str = ""
    cursor: int | None = None
    selection: tuple[int, int] | None = None

    def visible_text(self) -> str:
        pos = (
            len(self.text)
            if self.cursor is None
            else max(0, min(self.cursor, len(self.text)))
        )
        return self.text[:pos] + self.marked_text + self.text[pos:]

    def set_marked_text(self, preedit: str) -> None:
        self.marked_text = preedit

    def insert_text(self, literal: str) -> None:
        # iOS UITextDocumentProxy.insertText replaces active marked text or selection.
        self.marked_text = ""
        if self.selection is not None:
            start, end = self.selection
            self.text = self.text[:start] + literal + self.text[end:]
            self.selection = None
            self.cursor = start + len(literal)
        elif self.cursor is not None:
            pos = max(0, min(self.cursor, len(self.text)))
            self.text = self.text[:pos] + literal + self.text[pos:]
            self.cursor = pos + len(literal)
        else:
            self.text += literal

    def delete_backward(self) -> None:
        if self.marked_text:
            self.marked_text = self.marked_text[:-1]
            return
        if self.selection is not None:
            start, end = self.selection
            self.text = self.text[:start] + self.text[end:]
            self.selection = None
            self.cursor = start
        elif self.cursor is not None:
            pos = max(0, min(self.cursor, len(self.text)))
            if pos > 0:
                self.text = self.text[: pos - 1] + self.text[pos:]
                self.cursor = pos - 1
        elif self.text:
            self.text = self.text[:-1]

    def snapshot(self, *, hide_uuid: bool = False) -> DocumentSnapshot:
        full = self.visible_text()
        if self.selection is not None:
            start, end = self.selection
            before = full[:start] or None
            selected = full[start:end] or None
            after = full[end:] or None
        elif self.cursor is not None:
            pos = max(0, min(self.cursor + len(self.marked_text), len(full)))
            before = full[:pos] or None
            selected = None
            after = full[pos:] or None
        else:
            before = full or None
            selected = None
            after = None
        return DocumentSnapshot(
            identifier="" if hide_uuid else self.uuid,
            context=DocumentContext(
                has_text=bool(full),
                before=before,
                selected=selected,
                after=after,
            ),
        )


@dataclass
class CppInputContext:
    token: str
    document_id: str
    focused: bool = False
    preedit: str = ""


class AsyncKeyboardModel:
    """Explicit async model mirroring KB7 KeyboardViewController + iosfrontend + runtime_keyboard.cpp."""

    PINYIN_TOP_CANDIDATE: ClassVar[dict[str, str]] = {
        "n": "你",
        "ni": "你",
        "h": "好",
        "a": "啊",
    }

    def __init__(
        self,
        fields: dict[str, AsyncFakeField],
        active_field: AsyncFakeField,
        *,
        hide_uuid: bool = False,
        pinyin_mode: bool = False,
    ) -> None:
        self.fields = fields
        self.active_field = active_field
        self.hide_uuid = hide_uuid
        self.pinyin_mode = pinyin_mode
        self.gate = QueuedInputGateModel()
        self.appearance_generation = 0
        self.is_awaiting_appearance = False
        self.has_appeared = False
        self.accepts_fcitx_commands = False
        self.keys_ready = False
        self._is_applying_own_proxy_edit = False
        self.focused_document_identifier: str | None = None
        self.document_state_identifier: str | None = None
        self.document_state: DocumentSnapshot | None = None
        self.last_checked_document_identifier = ""
        self.has_marked_text = False
        self.confirm_override: Callable[[], DocumentSnapshot] | None = None
        self.vm_input_context = ""

        # Clipboard suggestion state (mirrors ClipboardSuggestionState + ViewModel + Controller)
        self.suggestion_captured: str | None = None
        self.suggestion_presented: str | None = None
        self.suggestion_banner: str | None = None
        self._pending_suggestion = False
        self._active_suggestion_text: str | None = None
        self._queued_suggestion_text: str | None = None
        self._in_flight_suggestion_text: str | None = None

        # Explicit async queues
        self.cpp_queue: deque[Callable[[], None]] = deque()
        self.main_queue: deque[Callable[[], None]] = deque()

        # C++ IosFrontend state
        self._next_ic_token = 0
        self._current_ic: CppInputContext | None = None

        # Simple undo/redo & slideBackspace state
        self._undo_stack: list[str] = []
        self._redo_stack: list[str] = []
        self.removed_by_slide = ""
        self.is_sliding_backspace = False

        # Observability
        self.drops: list[QueuedInputDrop] = []
        self.dispatched_events: list[tuple[str, QueuedInputEvent]] = []
        self.reset_calls: list[str] = []
        self.proxy_reads = 0

    def show_clipboard_suggestion(self, text: str) -> None:
        self.suggestion_captured = text
        self.suggestion_presented = text
        self.suggestion_banner = text

    def _complete_clipboard_suggestion(self, *, inserted: bool) -> None:
        self._pending_suggestion = False
        if inserted:
            self.suggestion_captured = None
            self.suggestion_presented = None
            self.suggestion_banner = None
        else:
            self.suggestion_banner = self.suggestion_presented

    def _clear_in_flight_suggestion(self) -> None:
        if self._in_flight_suggestion_text is not None:
            self._in_flight_suggestion_text = None
            self._complete_clipboard_suggestion(inserted=False)

    def _read_identifier(self) -> str:
        if not self.has_appeared:
            return ""
        self.proxy_reads += 1
        return "" if self.hide_uuid else self.active_field.uuid

    def _resolve_effective_identifier(
        self, raw_identifier: str | None = None, *, allow_local_mint: bool = False
    ) -> str:
        if not self.has_appeared:
            return ""
        host_id = self._read_identifier() if raw_identifier is None else raw_identifier
        needs_ctx = self.gate.active_local_identifier is not None or (
            not host_id and allow_local_mint
        )
        ctx = self._read_context() if needs_ctx else None
        return self.gate.resolve_document_identifier(
            host_id, context=ctx, allow_local_mint=allow_local_mint
        )

    def _end_real_document_association_if_needed(self, raw_identifier: str) -> None:
        if (
            raw_identifier
            or self.focused_document_identifier is None
            or self.gate.is_local_identifier(self.focused_document_identifier)
        ):
            return
        self._cpp_focus_out(self.focused_document_identifier)
        self.focused_document_identifier = None
        self.has_marked_text = False
        self.document_state = None

    def _read_document_state(self) -> DocumentSnapshot:
        """Mirrors currentDocumentState(): 4 reads (identifier, before, selected, after)."""
        if not self.has_appeared:
            return DocumentSnapshot("", EMPTY_CONTEXT)
        self.proxy_reads += 4
        snap = self.active_field.snapshot(hide_uuid=self.hide_uuid)
        needs_ctx = (
            not self._is_applying_own_proxy_edit
            and self.gate.active_local_identifier is not None
        )
        effective_id = self.gate.resolve_document_identifier(
            snap.identifier,
            context=snap.context if needs_ctx else None,
            allow_local_mint=False,
        )
        return DocumentSnapshot(
            identifier=effective_id,
            context=DocumentContext(
                has_text=None,
                before=snap.context.before,
                selected=snap.context.selected,
                after=snap.context.after,
            ),
        )

    def _read_context(self) -> DocumentContext:
        if not self.has_appeared:
            return EMPTY_CONTEXT
        self.proxy_reads += 4  # hasText + before + selected + after
        return self.active_field.snapshot(hide_uuid=self.hide_uuid).context

    def _read_snapshot(self) -> DocumentSnapshot:
        return DocumentSnapshot(
            identifier=self._read_identifier(),
            context=self._read_context(),
        )

    def _confirm_snapshot(self, *, needs_context: bool = True) -> DocumentSnapshot:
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
        confirmed_id = self._resolve_effective_identifier(allow_local_mint=False)
        if needs_context:
            return DocumentSnapshot(
                identifier=confirmed_id, context=self._read_context()
            )
        return DocumentSnapshot(identifier=confirmed_id, context=EMPTY_CONTEXT)

    def _record_own_document_context(self) -> None:
        # Zero proxy reads: reuses self.document_state already read by the mutation.
        if not self.has_appeared or self.document_state is None:
            return
        if not self.document_state.identifier:
            return
        ctx = self.document_state.context
        has_text = bool(ctx.before or ctx.selected or ctx.after)
        self.gate.note_own_document_context(
            DocumentSnapshot(
                identifier=self.document_state.identifier,
                context=DocumentContext(
                    has_text=True if has_text else None,
                    before=ctx.before,
                    selected=ctx.selected,
                    after=ctx.after,
                ),
            )
        )
        self.gate.note_own_local_edit(self.document_state.identifier, ctx.full_text)

    def _record_drop(
        self, dropped: QueuedInputDrop | None, *, cleared_prior: bool = False
    ) -> None:
        if dropped is not None and dropped.count > 0:
            if self._queued_suggestion_text is not None and (
                cleared_prior or not self.gate.has_pending_events
            ):
                self._queued_suggestion_text = None
                self._complete_clipboard_suggestion(inserted=False)
            self.drops.append(dropped)

    def _is_current_document(self, doc_id: str) -> bool:
        if not self.accepts_fcitx_commands or not doc_id:
            return False
        return self._resolve_effective_identifier(allow_local_mint=False) == doc_id

    # --- C++ IosFrontend simulation ---

    def _cpp_prepare_ic(self, doc_id: str, reset: bool = False) -> CppInputContext:
        if self._current_ic is None or self._current_ic.document_id != doc_id:
            if self._current_ic is not None:
                self._current_ic.focused = False
            self._next_ic_token += 1
            self._current_ic = CppInputContext(
                token=f"ic-{self._next_ic_token}",
                document_id=doc_id,
                focused=True,
            )
            self.vm_input_context = self._current_ic.token
        else:
            self._current_ic.focused = True
        if reset:
            self._current_ic.preedit = ""
        return self._current_ic

    def _cpp_focus_in(self, doc_id: str) -> None:
        def work() -> None:
            self._cpp_prepare_ic(doc_id, reset=False)

        self.cpp_queue.append(work)

    def _cpp_focus_out(self, doc_id: str) -> None:
        def work() -> None:
            if self._current_ic and self._current_ic.document_id == doc_id:
                self._current_ic.focused = False

        self.cpp_queue.append(work)

    def _cpp_reset_input(self, doc_id: str) -> None:
        self.reset_calls.append(doc_id)

        def work() -> None:
            if self._current_ic and self._current_ic.document_id == doc_id:
                had_preedit = bool(self._current_ic.preedit)
                self._current_ic.preedit = ""
                if had_preedit:
                    self._post_set_preedit(doc_id, "")

        self.cpp_queue.append(work)

    def _post_commit_string(self, doc_id: str, text: str) -> None:
        def cb() -> None:
            if not self._is_current_document(doc_id):
                return
            self.commit_string(text)

        self.main_queue.append(cb)

    def _post_set_preedit(self, doc_id: str, preedit: str) -> None:
        def cb() -> None:
            if not self._is_current_document(doc_id):
                return
            self.set_preedit(preedit)

        self.main_queue.append(cb)

    def _post_forward_key_async(self, doc_id: str, key: str, code: str) -> None:
        def cb() -> None:
            if not self._is_current_document(doc_id):
                return
            # Rule 3: iosfrontend.swift calls client.deliverForwardedKey(key, code)
            self.deliver_forwarded_key(key, code)

        self.main_queue.append(cb)

    def _post_finish_queued_replay_async(self, replay_id: int) -> None:
        def cb() -> None:
            if not self.accepts_fcitx_commands:
                return
            self.finish_queued_replay(replay_id)

        self.main_queue.append(cb)

    def _cpp_process_key(self, doc_id: str, key: str, code: str) -> None:
        if not doc_id:
            return

        def work() -> None:
            ic = self._cpp_prepare_ic(doc_id, reset=False)
            if self.pinyin_mode and len(key) == 1 and "a" <= key <= "z" and not code:
                ic.preedit += key
                self._post_set_preedit(doc_id, ic.preedit)
                return
            if self.pinyin_mode and code == "Backspace" and ic.preedit:
                ic.preedit = ic.preedit[:-1]
                self._post_set_preedit(doc_id, ic.preedit)
                return
            if self.pinyin_mode and key == " " and ic.preedit:
                cand = self.PINYIN_TOP_CANDIDATE.get(ic.preedit, ic.preedit)
                ic.preedit = ""
                self._post_commit_string(doc_id, cand)
                return
            self._post_forward_key_async(doc_id, key, code)

        self.cpp_queue.append(work)

    def _cpp_forward_queued_key(self, doc_id: str, key: str, code: str) -> None:
        if not doc_id:
            return

        def work() -> None:
            ic = self._current_ic
            if ic is None or ic.document_id != doc_id or not ic.focused:
                return
            had_preedit = bool(ic.preedit)
            ic.preedit = ""
            if had_preedit:
                self._post_set_preedit(doc_id, "")
            self._post_forward_key_async(doc_id, key, code)

        self.cpp_queue.append(work)

    def _cpp_finish_queued_replay(self, replay_id: int) -> None:
        def work() -> None:
            self._post_finish_queued_replay_async(replay_id)

        self.cpp_queue.append(work)

    def _cpp_commit_candidates_then_insert(self, token: str, literal: str) -> None:
        def work() -> None:
            ic = self._current_ic
            if ic is None or ic.token != token or not ic.focused:
                return
            if ic.preedit:
                cand = self.PINYIN_TOP_CANDIDATE.get(ic.preedit, ic.preedit)
                ic.preedit = ""
                self._post_commit_string(ic.document_id, cand)
            self._post_commit_string(ic.document_id, literal)

        self.cpp_queue.append(work)

    # --- Explicit stepping ---

    def step_engine(self) -> bool:
        if not self.cpp_queue:
            return False
        self.cpp_queue.popleft()()
        return True

    def step_main_async(self) -> bool:
        if not self.main_queue:
            return False
        self.main_queue.popleft()()
        return True

    def drain_all(self, limit: int = 200) -> None:
        steps = 0
        while (self.cpp_queue or self.main_queue) and steps < limit:
            while self.cpp_queue and steps < limit:
                self.cpp_queue.popleft()()
                steps += 1
            while self.main_queue and steps < limit:
                self.main_queue.popleft()()
                steps += 1

    # --- Controller lifecycle & actions (KB7) ---

    @property
    def _can_run_direct_proxy_edit(self) -> bool:
        return (
            self.accepts_fcitx_commands
            and self.has_appeared
            and not self.gate.has_pending_events
            and not self.gate.blocks_new_input(self._read_identifier())
        )

    def _focus_input_context(self, doc_id: str) -> None:
        self.focused_document_identifier = doc_id
        self._cpp_focus_in(doc_id)

    def view_will_appear(self) -> None:
        self.appearance_generation += 1
        self.is_awaiting_appearance = True
        self.has_appeared = False
        self.accepts_fcitx_commands = False
        self.keys_ready = False
        self._clear_in_flight_suggestion()
        self._record_drop(self.gate.will_appear(self.appearance_generation))

    def view_did_appear(self) -> tuple[int, int]:
        if not self.is_awaiting_appearance:
            return (0, 0)
        self.has_appeared = True
        initial = self._read_snapshot()
        self.gate.bind_appearing_document(self.appearance_generation, initial)
        self.accepts_fcitx_commands = True
        self.document_state_identifier = initial.identifier
        self.document_state = initial
        self.is_awaiting_appearance = False
        res = self.gate.did_appear(
            generation=self.appearance_generation,
            accepts_input=self.accepts_fcitx_commands,
            is_probe=False,
            focused_document_identifier=self.focused_document_identifier,
            confirm=lambda: self._confirm_snapshot(needs_context=True),
        )
        applied = self._apply(res)
        if not self.accepts_fcitx_commands or self.focused_document_identifier is not None:
            self.keys_ready = True
        return applied

    def fire_fallback_ready(self) -> None:
        if not self.has_appeared or self.keys_ready:
            return
        doc_id = self._read_identifier()
        if doc_id:
            self.update_input_document(doc_id)
            if self.keys_ready:
                return
        local_id = self._resolve_effective_identifier("", allow_local_mint=True)
        if local_id:
            self._focus_input_context(local_id)
            self._cpp_reset_input(local_id)
        self.keys_ready = True

    def host_signal(self, signal) -> None:
        if (
            not self.gate.has_pending_events
            and self.gate.active_local_identifier is None
        ):
            return
        had_local = self.gate.active_local_identifier
        snap = self._read_snapshot() if self.has_appeared else None
        self._record_drop(self.gate.note_host_change(signal, snapshot=snap))
        if (
            had_local is not None
            and self.gate.active_local_identifier is None
            and self.focused_document_identifier == had_local
        ):
            self._cpp_focus_out(had_local)
            self.focused_document_identifier = None
            self.has_marked_text = False

    def view_will_disappear(self) -> None:
        self.appearance_generation += 1
        self.is_awaiting_appearance = False
        self.has_appeared = False
        self.accepts_fcitx_commands = False
        self.keys_ready = False
        self._clear_in_flight_suggestion()
        self._record_drop(self.gate.will_disappear(self.appearance_generation))
        if self.focused_document_identifier is not None:
            self._cpp_focus_out(self.focused_document_identifier)
            self.focused_document_identifier = None

    def _finish_enqueue(self, outcome, *, after_appear: bool) -> tuple[bool, bool]:
        if outcome.kind == "ignored":
            if self._active_suggestion_text is not None:
                self._complete_clipboard_suggestion(inserted=False)
            return (after_appear or not self.accepts_fcitx_commands, False)
        if outcome.kind == "dispatchDirectly":
            return (False, False)
        self._record_drop(
            outcome.dropped,
            cleared_prior=outcome.dropped is not None
            and outcome.dropped.reason != DropReason.UNCERTAIN_SENSITIVE_KEY,
        )
        if self._active_suggestion_text is not None:
            if (
                outcome.dropped is not None
                and outcome.dropped.reason == DropReason.UNCERTAIN_SENSITIVE_KEY
            ):
                self._complete_clipboard_suggestion(inserted=False)
            else:
                self._queued_suggestion_text = self._active_suggestion_text
        return (True, outcome.should_resolve)

    def _enqueue_input_event(self, event: QueuedInputEvent) -> bool:
        if self.is_awaiting_appearance:
            outcome = self.gate.enqueue(
                event,
                snapshot=None,
                focused_document_identifier=self.focused_document_identifier,
            )
            return self._finish_enqueue(outcome, after_appear=False)[0]
        if not self.accepts_fcitx_commands:
            if self._active_suggestion_text is not None:
                self._complete_clipboard_suggestion(inserted=False)
            return True
        raw_id = self._read_identifier()
        self._end_real_document_association_if_needed(raw_id)
        doc_id = self._resolve_effective_identifier(
            raw_id, allow_local_mint=self.keys_ready
        )
        self.last_checked_document_identifier = doc_id
        if (
            not self.gate.has_pending_events
            and not self.gate.blocks_new_input(doc_id)
            and (
                event.is_direct_insert
                or (self.focused_document_identifier == doc_id and bool(doc_id))
            )
        ):
            return False
        needs_ctx = self.gate.needs_context(doc_id)
        snapshot = DocumentSnapshot(
            identifier=doc_id,
            context=self._read_context() if needs_ctx else EMPTY_CONTEXT,
        )
        outcome = self.gate.enqueue(
            event,
            snapshot=snapshot,
            focused_document_identifier=self.focused_document_identifier,
        )
        handled, should_resolve = self._finish_enqueue(outcome, after_appear=True)
        if should_resolve:
            self.update_input_document(doc_id)
        return handled

    def _apply(self, resolution: Resolution) -> tuple[int, int]:
        if resolution.kind in ("noAction", "waiting"):
            return (0, 0)
        if resolution.kind == "focusOnly":
            assert resolution.document_identifier
            self._focus_input_context(resolution.document_identifier)
            self._cpp_reset_input(resolution.document_identifier)
            return (0, 0)
        if resolution.kind == "dropped":
            self._record_drop(resolution.dropped)
            return (0, resolution.dropped.count if resolution.dropped else 0)
        if resolution.kind == "droppedAndFocus":
            assert resolution.document_identifier
            self._record_drop(resolution.dropped)
            self._focus_input_context(resolution.document_identifier)
            self._cpp_reset_input(resolution.document_identifier)
            return (0, resolution.dropped.count if resolution.dropped else 0)
        assert resolution.kind == "replay" and resolution.replay is not None
        replay = resolution.replay
        if replay.needs_focus:
            self._focus_input_context(replay.document_identifier)
            self._cpp_reset_input(replay.document_identifier)
        dispatched_async = False
        for ev in replay.events:
            if ev.kind == "keyPressed":
                self._submit_key(
                    ev.key, ev.code, ev.modifiers, replay.document_identifier
                )
                dispatched_async = True
            elif ev.kind == "forwardKey":
                self.gate.note_dispatched_event(replay.document_identifier, ev)
                self.dispatched_events.append((replay.document_identifier, ev))
                if dispatched_async:
                    if not ev.code and self._queued_suggestion_text == ev.key:
                        self._queued_suggestion_text = None
                        self._in_flight_suggestion_text = ev.key
                    self._cpp_forward_queued_key(
                        replay.document_identifier, ev.key, ev.code
                    )
                else:
                    self._cpp_reset_input(replay.document_identifier)
                    self._perform_forwarded_key(ev.key, ev.code)
                    if not ev.code and self._queued_suggestion_text == ev.key:
                        self._queued_suggestion_text = None
                        self._complete_clipboard_suggestion(inserted=True)
            elif ev.kind == "commitCandidatesThenInsert":
                self._cpp_commit_candidates_then_insert(ev.code, ev.key)
                dispatched_async = True
        if dispatched_async:
            replay_id = self.gate.begin_replay(replay.document_identifier)
            self._cpp_finish_queued_replay(replay_id)
        return (len(replay.events), 0)

    def update_input_document(self, doc_id: str | None = None) -> tuple[int, int]:
        if not self.accepts_fcitx_commands:
            return (0, 0)
        if doc_id is None:
            doc_id = self._read_identifier()
        if not doc_id:
            self._end_real_document_association_if_needed("")
        effective_id = self._resolve_effective_identifier(
            doc_id, allow_local_mint=False
        )
        if (
            not (effective_id and self.focused_document_identifier is None)
            and not self.gate.has_pending_events
        ):
            return (0, 0)
        needs_ctx = self.gate.has_pending_events and self.gate.needs_context(
            effective_id
        )
        ctx = self._read_context() if needs_ctx else EMPTY_CONTEXT
        snap = DocumentSnapshot(identifier=effective_id, context=ctx)
        res = self.gate.resolve(
            snapshot=snap,
            focused_document_identifier=self.focused_document_identifier,
            confirm=lambda: self._confirm_snapshot(needs_context=needs_ctx),
        )
        applied = self._apply(res)
        if self.focused_document_identifier is not None and not self.is_awaiting_appearance:
            self.keys_ready = True
        return applied

    def poll(self) -> tuple[int, int]:
        if not self.has_appeared or not self.accepts_fcitx_commands:
            return (0, 0)
        raw_id = self._read_identifier()
        self._end_real_document_association_if_needed(raw_id)
        snap = self._read_document_state()
        result = (0, 0)
        if snap.identifier or self.gate.has_pending_events:
            result = self.update_input_document(snap.identifier)
        if not snap.identifier:
            return result
        if snap.identifier != self.document_state_identifier:
            self.document_state_identifier = snap.identifier
            if (
                not self.gate.has_pending_events
                and self.focused_document_identifier != snap.identifier
            ):
                self._focus_input_context(snap.identifier)
        return result

    def _submit_key(
        self,
        key: str,
        code: str,
        modifiers: int = 0,
        expected_document_identifier: str | None = None,
    ) -> None:
        if not self.accepts_fcitx_commands:
            return
        doc_id = self._read_document_state().identifier
        if not doc_id:
            return
        if expected_document_identifier not in (None, doc_id):
            self._record_drop(QueuedInputDrop(1, DropReason.DOCUMENT_CHANGED))
            return
        self.focused_document_identifier = doc_id
        ev = QueuedInputEvent.key_pressed(key, code, modifiers)
        self.dispatched_events.append((doc_id, ev))
        self._cpp_process_key(doc_id, key, code)
        self.gate.note_dispatched_event(doc_id, ev)

    def key_pressed(self, key: str, code: str = "", modifiers: int = 0) -> None:
        if self._enqueue_input_event(
            QueuedInputEvent.key_pressed(key, code, modifiers)
        ):
            return
        self._submit_key(key, code, modifiers)

    def _perform_forwarded_key(self, key: str, code: str) -> None:
        if code == "Backspace":
            self.document_state = self._read_document_state()
            self._undo_stack.append(self.active_field.text)
            self._redo_stack.clear()
            self._is_applying_own_proxy_edit = True
            try:
                self.active_field.delete_backward()
                self.document_state = self._read_document_state()
                self._record_own_document_context()
            finally:
                self._is_applying_own_proxy_edit = False
            self.proxy_reads += 3  # updateTextIsEmpty()
        elif code == "Enter":
            self.commit_string("\n")
        elif key:
            self.commit_string(key)

    def forward_key(self, key: str, code: str = "") -> None:
        suggestion = key if self._pending_suggestion else None
        self._pending_suggestion = False
        if not key and not code:
            if suggestion is not None:
                self._complete_clipboard_suggestion(inserted=False)
            return
        self._active_suggestion_text = suggestion
        try:
            if self._enqueue_input_event(QueuedInputEvent.forward_key(key, code)):
                return
            if not self.accepts_fcitx_commands or not self.has_appeared:
                if suggestion is not None:
                    self._complete_clipboard_suggestion(inserted=False)
                return
            doc_id = self.last_checked_document_identifier
            if doc_id:
                if self.focused_document_identifier != doc_id:
                    self._focus_input_context(doc_id)
                    self._cpp_reset_input(doc_id)
                ev = QueuedInputEvent.forward_key(key, code)
                self.dispatched_events.append((doc_id, ev))
                self.gate.note_dispatched_event(doc_id, ev)
            self._perform_forwarded_key(key, code)
            if suggestion is not None:
                self._complete_clipboard_suggestion(inserted=True)
        finally:
            self._active_suggestion_text = None

    def deliver_forwarded_key(self, key: str, code: str = "") -> None:
        if not self.accepts_fcitx_commands or not self.has_appeared:
            return
        if not key and not code:
            return
        self._perform_forwarded_key(key, code)
        if not code and self._in_flight_suggestion_text == key:
            self._in_flight_suggestion_text = None
            self._complete_clipboard_suggestion(inserted=True)

    def finish_queued_replay(self, replay_id: int) -> None:
        if not self.gate.finish_replay(replay_id):
            return
        self._clear_in_flight_suggestion()
        if (
            self.accepts_fcitx_commands
            and self.has_appeared
            and self.gate.has_pending_events
        ):
            self.update_input_document(self._read_identifier())

    def commit_candidates_then_insert(self, input_context: str, text: str) -> None:
        if not input_context or not text:
            return
        if (
            self.is_awaiting_appearance
            or self.gate.has_pending_events
            or self.gate.has_in_flight_replay
        ) and self._enqueue_input_event(
            QueuedInputEvent.commit_candidates_then_insert(input_context, text)
        ):
            return
        if not self.accepts_fcitx_commands or not self.has_appeared:
            return
        self._cpp_commit_candidates_then_insert(input_context, text)

    def commit_string(self, text: str) -> None:
        if not self.accepts_fcitx_commands or not self.has_appeared:
            return
        if not self.has_marked_text:
            self.document_state = self._read_document_state()
        self._undo_stack.append(self.active_field.text)
        self._redo_stack.clear()
        self._is_applying_own_proxy_edit = True
        try:
            self.active_field.insert_text(text)
            self.has_marked_text = False
            self.document_state = self._read_document_state()
            self._record_own_document_context()
        finally:
            self._is_applying_own_proxy_edit = False
        self.proxy_reads += 3  # updateTextIsEmpty()

    def set_preedit(self, preedit: str) -> None:
        if not self.accepts_fcitx_commands:
            return
        if preedit and not self.has_marked_text:
            self.document_state = self._read_document_state()
            self.has_marked_text = True
        self._is_applying_own_proxy_edit = True
        try:
            self.active_field.set_marked_text(preedit)
            self.document_state = self._read_document_state()
            if not preedit:
                self.has_marked_text = False
                self.document_state = self._read_document_state()
            self._record_own_document_context()
        finally:
            self._is_applying_own_proxy_edit = False

    def reset_input(self) -> None:
        if (
            not self.accepts_fcitx_commands
            or self.gate.has_pending_events
            or self.gate.has_in_flight_replay
        ):
            return
        self._cpp_reset_input(self._resolve_effective_identifier(allow_local_mint=False))

    def tap_symbol(self, symbol: str) -> None:
        self.reset_input()
        self.forward_key(symbol, "")

    def tap_number_layer_symbol(self, symbol: str) -> None:
        if self.vm_input_context:
            self.commit_candidates_then_insert(self.vm_input_context, symbol)
        else:
            self.reset_input()
            self.forward_key(symbol, "")

    def tap_clipboard_entry(self, text: str) -> None:
        self.forward_key(text, "")

    def tap_clipboard_suggestion(self) -> None:
        if self.suggestion_presented is None:
            return
        text = self.suggestion_presented
        self._pending_suggestion = True
        self.suggestion_banner = None
        self.forward_key(text, "")

    def paste(self, text: str) -> None:
        if not self.accepts_fcitx_commands or not text:
            return
        self.forward_key(text, "")

    def carriage_return(self) -> None:
        if not (self.accepts_fcitx_commands or self.is_awaiting_appearance):
            self._record_drop(QueuedInputDrop(1, DropReason.UNCERTAIN_SENSITIVE_KEY))
            return
        self.forward_key("\r", "")

    def cut(self) -> bool:
        if not self._can_run_direct_proxy_edit:
            return False
        if self.active_field.selection is not None:
            self.active_field.delete_backward()
            return True
        return False

    def undo(self) -> bool:
        if not self._can_run_direct_proxy_edit:
            return False
        if self._undo_stack:
            self._redo_stack.append(self.active_field.text)
            self.active_field.text = self._undo_stack.pop()
            return True
        return False

    def redo(self) -> bool:
        if not self._can_run_direct_proxy_edit:
            return False
        if self._redo_stack:
            self._undo_stack.append(self.active_field.text)
            self.active_field.text = self._redo_stack.pop()
            return True
        return False

    def slide_backspace(self, step: int) -> bool:
        if not self.accepts_fcitx_commands:
            return False
        if step == 0:
            self.removed_by_slide = ""
            self.is_sliding_backspace = False
            return True
        if not self._can_run_direct_proxy_edit:
            return False
        self.is_sliding_backspace = True
        if step < 0:
            take = self.active_field.text[step:]
            self.removed_by_slide = take + self.removed_by_slide
            for _ in range(len(take)):
                self.active_field.delete_backward()
        else:
            refill = self.removed_by_slide[:step]
            self.removed_by_slide = self.removed_by_slide[step:]
            self.active_field.insert_text(refill)
        return True

    def current_voice_destination(self) -> tuple[str, int] | None:
        if not self.accepts_fcitx_commands or not self.has_appeared:
            return None
        doc_id = self._read_identifier()
        if not doc_id or not self.gate.allows_voice_action(doc_id):
            return None
        return (doc_id, self.appearance_generation)

    def voice_start(self) -> bool:
        dest = self.current_voice_destination()
        return dest is not None and bool(dest[0])


# ---------------------------------------------------------------------------
# Table-driven 11 scenarios of FC14 section 2 against shipped 5201 (d147274)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScenarioRow:
    scenario_id: str
    fc14_case: int
    description: str
    baseline_5201: str
    expected: str
    safer_than_5201: str | None
    run: Callable[[], str]


def _case01_ordinary_key() -> str:
    field_a = AsyncFakeField("doc-A")
    m = AsyncKeyboardModel({"doc-A": field_a}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.drain_all()
    m.key_pressed("n")
    assert m.step_engine()
    assert m.step_main_async()
    n_records = sum(1 for ev in m.gate._recent_earlier_events if ev.key == "n")
    return f"text={field_a.text!r} records={n_records}"


def _case02_space() -> str:
    field_a = AsyncFakeField("doc-A")
    m = AsyncKeyboardModel({"doc-A": field_a}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.key_pressed(" ")
    m.drain_all()
    m.reset_input()
    m.forward_key(" ", "")
    m.drain_all()
    return f"text={field_a.text!r}"


def _case03_backspace_held() -> str:
    field_a = AsyncFakeField("doc-A", text="abc")
    m = AsyncKeyboardModel({"doc-A": field_a}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    for _ in range(3):
        m.key_pressed("", "Backspace")
        m.drain_all()
    bs_records = sum(
        1 for ev in m.gate._recent_earlier_events if ev.code == "Backspace"
    )
    return f"text={field_a.text!r} records={bs_records}"


def _case04a_return_tap_and_long_press_normal() -> str:
    field_a = AsyncFakeField("doc-A")
    m = AsyncKeyboardModel({"doc-A": field_a}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.key_pressed("\r", "Enter")
    m.drain_all()
    m.carriage_return()
    m.drain_all()
    return f"text={field_a.text!r}"


def _case04b_long_press_return_empty_uuid_flicker() -> str:
    field_a = AsyncFakeField("doc-A")
    m = AsyncKeyboardModel({"doc-A": field_a}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.hide_uuid = True
    m.carriage_return()
    return f"text={field_a.text!r} drops={len(m.drops)}"


def _case05_symbol_normal_and_queued_drop() -> str:
    field_a = AsyncFakeField("doc-A")
    field_b = AsyncFakeField("doc-B")
    m = AsyncKeyboardModel({"doc-A": field_a, "doc-B": field_b}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.tap_symbol("★")
    sync_text = field_a.text
    m.hide_uuid = True
    m.key_pressed("n")
    m.reset_calls.clear()
    m.tap_symbol("☆")
    premature_resets = len(m.reset_calls)
    m.active_field = field_b
    m.hide_uuid = False
    m.poll()
    m.drain_all()
    return f"a={sync_text!r} b={field_b.text!r} premature_resets={premature_resets}"


def _case06_symbol_while_pinyin_composing() -> str:
    field_a = AsyncFakeField("doc-A")
    field_b = AsyncFakeField("doc-B")
    m = AsyncKeyboardModel(
        {"doc-A": field_a, "doc-B": field_b}, field_a, pinyin_mode=True
    )
    m.view_will_appear()
    m.view_did_appear()
    m.key_pressed("n")
    m.drain_all()
    m.tap_number_layer_symbol("1")
    m.drain_all()
    normal_res = field_a.text
    # On unidentified B, pinyin key 'n' starts under local ID and 123-layer '2' queues behind it;
    # when B reveals its ID, both replay in order into B.
    m.active_field = field_b
    m.hide_uuid = True
    m.key_pressed("n")
    while not m.main_queue and m.step_engine():
        pass  # focus_out(A), focus_in(L1), reset_input(L1), process_key(L1, 'n')
    m.tap_number_layer_symbol("2")
    m.hide_uuid = False
    m.poll()
    m.drain_all()
    return f"normal={normal_res!r} queued={field_a.text + field_b.text!r}"


def _case07a_multiline_clipboard_and_suggestion_flicker() -> str:
    field_a = AsyncFakeField("doc-A")
    m = AsyncKeyboardModel({"doc-A": field_a}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.show_clipboard_suggestion("s1\r\ns2")
    m.hide_uuid = True
    m.tap_clipboard_entry("c1\nc2")
    m.tap_clipboard_suggestion()
    return f"text={field_a.text!r} banner={m.suggestion_banner!r}"


def _case07b_clipboard_suggestion_survives_dropped_queue() -> str:
    field_a = AsyncFakeField("doc-A")
    field_b = AsyncFakeField("doc-B")
    m = AsyncKeyboardModel({"doc-A": field_a, "doc-B": field_b}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.show_clipboard_suggestion("clip")
    # Unidentified B -> x -> tap suggestion -> return to earlier A drops queue & restores banner.
    m.active_field = field_b
    m.hide_uuid = True
    m.key_pressed("x")
    m.tap_clipboard_suggestion()
    m.active_field = field_a
    m.hide_uuid = False
    m.poll()
    m.drain_all()
    banner_after_drop = m.suggestion_banner
    m.active_field = field_b
    m.tap_clipboard_suggestion()
    return (
        f"a={field_a.text!r} after_drop={banner_after_drop!r}"
        f" b={field_b.text!r} after_retry={m.suggestion_banner!r}"
    )


def _case08_paste_flicker_single_and_multiline() -> str:
    field_a = AsyncFakeField("doc-A")
    m = AsyncKeyboardModel({"doc-A": field_a}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.hide_uuid = True
    m.paste("hi")
    m.paste("L1\nL2")
    return f"text={field_a.text!r} drops={len(m.drops)}"


def _case09a_switch_a_to_b_ordinary_key_text_changed() -> str:
    field_a = AsyncFakeField("doc-A", text="old")
    field_b = AsyncFakeField("doc-B", text="pre")
    m = AsyncKeyboardModel({"doc-A": field_a, "doc-B": field_b}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.active_field = field_b

    def mutate_b_and_snapshot() -> DocumentSnapshot:
        field_b.text = "pre!"
        return field_b.snapshot()

    m.confirm_override = mutate_b_and_snapshot
    m.key_pressed("b")
    m.drain_all()
    return f"a={field_a.text!r} b={field_b.text!r} drops={len(m.drops)}"


def _case09b_switch_a_to_b_two_direct_inserts_order() -> str:
    field_a = AsyncFakeField("doc-A")
    field_b = AsyncFakeField("doc-B")
    m = AsyncKeyboardModel({"doc-A": field_a, "doc-B": field_b}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.active_field = field_b
    m.tap_symbol("（")
    m.tap_symbol("）")
    sync_b = field_b.text
    m.drain_all()
    return f"sync_b={sync_b!r} final_b={field_b.text!r}"


def _case09c_switch_a_to_b_key_replay_followed_by_direct_insert() -> str:
    field_a = AsyncFakeField("doc-A")
    field_b = AsyncFakeField("doc-B")
    m = AsyncKeyboardModel({"doc-A": field_a, "doc-B": field_b}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.active_field = field_b
    m.key_pressed("n")
    m.tap_clipboard_entry("★")
    m.drain_all()
    return f"b={field_b.text!r}"


def _case10_no_id_host() -> str:
    no_id = AsyncFakeField("")
    m = AsyncKeyboardModel({"": no_id}, no_id)
    m.view_will_appear()
    m.view_did_appear()
    m.show_clipboard_suggestion("S")
    m.tap_symbol("★")
    m.tap_clipboard_entry("c1\nc2")
    m.tap_clipboard_suggestion()
    m.paste("p1\np2")
    m.carriage_return()
    voice_ok = m.voice_start()
    return f"text={no_id.text!r} voice={voice_ok}"


def _case11_engine_forward_key_async_while_queue_nonempty() -> str:
    field_a = AsyncFakeField("doc-A")
    field_b = AsyncFakeField("doc-B")
    m = AsyncKeyboardModel(
        {"doc-A": field_a, "doc-B": field_b}, field_a, pinyin_mode=True
    )
    m.view_will_appear()
    m.view_did_appear()
    m.drain_all()
    m.active_field = field_b
    m.key_pressed("1")  # switches to B -> replay in flight for doc-B
    while not m.main_queue and m.step_engine():
        pass
    assert len(m.main_queue) == 1
    m.key_pressed("n")  # queues behind in-flight replay of '1' on doc-B
    assert m.gate.has_pending_events
    assert m.step_main_async()  # forwardKeyAsync('1') delivers directly without re-entering queue
    m.drain_all()
    one_records = sum(1 for ev in m.gate._recent_earlier_events if ev.key == "1")
    preedit = m._current_ic.preedit if m._current_ic else ""
    return f"text={field_b.text!r} preedit={preedit!r} one_records={one_records}"


SCENARIOS: tuple[ScenarioRow, ...] = (
    ScenarioRow(
        scenario_id="case01_ordinary_key",
        fc14_case=1,
        description="Ordinary key in normal identified field",
        baseline_5201="text='n' records=1",
        expected="text='n' records=1",
        safer_than_5201=None,
        run=_case01_ordinary_key,
    ),
    ScenarioRow(
        scenario_id="case02_space",
        fc14_case=2,
        description="Space key (ordinary and numpad forward) in normal field",
        baseline_5201="text='  '",
        expected="text='  '",
        safer_than_5201=None,
        run=_case02_space,
    ),
    ScenarioRow(
        scenario_id="case03_backspace_held",
        fc14_case=3,
        description="Backspace held down (repeated) in normal field",
        baseline_5201="text='' records=3",
        expected="text='' records=3",
        safer_than_5201=None,
        run=_case03_backspace_held,
    ),
    ScenarioRow(
        scenario_id="case04a_return_normal",
        fc14_case=4,
        description="Return tap and long press in normal field",
        baseline_5201="text='\\n\\r'",
        expected="text='\\n\\r'",
        safer_than_5201=None,
        run=_case04a_return_tap_and_long_press_normal,
    ),
    ScenarioRow(
        scenario_id="case04b_long_press_return_empty_uuid_flicker",
        fc14_case=4,
        description="Long-press Return with empty queue during empty-UUID flicker",
        baseline_5201="text='\\r' drops=0",
        expected="text='\\r' drops=0",
        safer_than_5201=None,
        run=_case04b_long_press_return_empty_uuid_flicker,
    ),
    ScenarioRow(
        scenario_id="case05_symbol_normal_and_queued_drop",
        fc14_case=5,
        description="Symbol in normal field + queued symbol drops without premature reset",
        baseline_5201="a='★' b='' premature_resets=0",
        expected="a='★' b='' premature_resets=0",
        safer_than_5201="Queued symbol drops on field switch without premature resetInput",
        run=_case05_symbol_normal_and_queued_drop,
    ),
    ScenarioRow(
        scenario_id="case06_symbol_while_pinyin_composing",
        fc14_case=6,
        description="123-layer symbol while pinyin composing (normal and behind queued key)",
        baseline_5201="normal='你1' queued='你1你2'",
        expected="normal='你1' queued='你1你2'",
        safer_than_5201="commitCandidatesThenInsert waits behind queued pinyin key instead of overtaking",
        run=_case06_symbol_while_pinyin_composing,
    ),
    ScenarioRow(
        scenario_id="case07a_multiline_clipboard_and_suggestion_flicker",
        fc14_case=7,
        description="Multi-line clipboard entry and suggestion during empty-UUID flicker",
        baseline_5201="text='c1\\nc2s1\\r\\ns2' banner=None",
        expected="text='c1\\nc2s1\\r\\ns2' banner=None",
        safer_than_5201=None,
        run=_case07a_multiline_clipboard_and_suggestion_flicker,
    ),
    ScenarioRow(
        scenario_id="case07b_clipboard_suggestion_survives_dropped_queue",
        fc14_case=7,
        description="Dropped queued clipboard suggestion keeps banner visible to tap again",
        baseline_5201="a='' after_drop='clip' b='clip' after_retry=None",
        expected="a='' after_drop='clip' b='clip' after_retry=None",
        safer_than_5201="Queued suggestion drops on A->B switch and restores banner for retry",
        run=_case07b_clipboard_suggestion_survives_dropped_queue,
    ),
    ScenarioRow(
        scenario_id="case08_paste_flicker",
        fc14_case=8,
        description="paste() single-line and multi-line during empty-UUID flicker",
        baseline_5201="text='hiL1\\nL2' drops=0",
        expected="text='hiL1\\nL2' drops=0",
        safer_than_5201=None,
        run=_case08_paste_flicker_single_and_multiline,
    ),
    ScenarioRow(
        scenario_id="case09a_switch_a_to_b_ordinary_key_text_changed",
        fc14_case=9,
        description="Switch A->B + ordinary key while B's text changes before confirm",
        baseline_5201="a='old' b='pre!b' drops=0",
        expected="a='old' b='pre!b' drops=0",
        safer_than_5201=None,
        run=_case09a_switch_a_to_b_ordinary_key_text_changed,
    ),
    ScenarioRow(
        scenario_id="case09b_switch_a_to_b_two_direct_inserts",
        fc14_case=9,
        description="Switch A->B + two immediate direct inserts stay synchronous and in order",
        baseline_5201="sync_b='（）' final_b='（）'",
        expected="sync_b='（）' final_b='（）'",
        safer_than_5201=None,
        run=_case09b_switch_a_to_b_two_direct_inserts_order,
    ),
    ScenarioRow(
        scenario_id="case09c_switch_a_to_b_replay_then_direct_insert",
        fc14_case=9,
        description="Switch A->B + ordinary key replay in flight followed by direct insert",
        baseline_5201="b='n★'",
        expected="b='n★'",
        safer_than_5201="Direct insert waits for in-flight replay of earlier key instead of overtaking",
        run=_case09c_switch_a_to_b_key_replay_followed_by_direct_insert,
    ),
    ScenarioRow(
        scenario_id="case10_no_id_host",
        fc14_case=10,
        description="Host with empty documentIdentifier: direct inserts work, voice refuses",
        baseline_5201="text='★c1\\nc2Sp1\\np2\\r' voice=True",
        expected="text='★c1\\nc2Sp1\\np2\\r' voice=False",
        safer_than_5201="Voice refuses without destination (Rule 5); direct inserts match 5201",
        run=_case10_no_id_host,
    ),
    ScenarioRow(
        scenario_id="case11_engine_forward_key_async_while_queue_nonempty",
        fc14_case=11,
        description="Engine forwardKeyAsync while queue non-empty: no re-entry, no reset, 1 record",
        baseline_5201="text='1' preedit='n' one_records=1",
        expected="text='1' preedit='n' one_records=1",
        safer_than_5201="Engine callback delivers directly without re-entering queue or resetting preedit",
        run=_case11_engine_forward_key_async_while_queue_nonempty,
    ),
)


@pytest.mark.parametrize("row", SCENARIOS, ids=[row.scenario_id for row in SCENARIOS])
def test_fc14_section2_vs_5201(row: ScenarioRow) -> None:
    actual = row.run()
    assert actual == row.expected, (
        f"FC14 case {row.fc14_case} ({row.description}): "
        f"got {actual!r}, expected {row.expected!r} (5201={row.baseline_5201!r})"
    )


# ---------------------------------------------------------------------------
# Rule 2 (all clipboard-suggestion drop paths), Rule 6, proxy reads, Swift parity
# ---------------------------------------------------------------------------


def test_clipboard_suggestion_banner_preserved_on_every_drop_path() -> None:
    field_a = AsyncFakeField("doc-A")
    field_b = AsyncFakeField("doc-B")

    # 1. Pre-appear single-line and multi-line taps: dropped, banner stays ready after appear.
    m = AsyncKeyboardModel({"doc-A": field_a, "doc-B": field_b}, field_a)
    m.show_clipboard_suggestion("line1\nline2")
    m.view_will_appear()
    m.tap_clipboard_suggestion()
    assert m.suggestion_banner == "line1\nline2"
    m.show_clipboard_suggestion("hello")
    m.tap_clipboard_suggestion()
    m.view_did_appear()
    assert field_a.text == ""
    assert m.suggestion_banner == "hello"

    # 2. Queued behind earlier key in unidentified B + multi-line suggestion: immediate drop, banner stays.
    m.show_clipboard_suggestion("a\nb")
    m.active_field = field_b
    m.hide_uuid = True
    m.key_pressed("x")
    m.tap_clipboard_suggestion()
    assert m.suggestion_banner == "a\nb"
    m.hide_uuid = False
    m.poll()
    m.drain_all()
    assert field_a.text == ""
    assert field_b.text == "x"

    # 3. Mid-replay field switch: suggestion scheduled on C++ queue behind 'y' on doc-C, then switch to A
    #    before callback lands -> isCurrentDocument rejects it -> finishQueuedReplay restores banner.
    field_c = AsyncFakeField("doc-C")
    m.fields["doc-C"] = field_c
    m.show_clipboard_suggestion("clip")
    m.active_field = field_c
    m.key_pressed("y")
    m.tap_clipboard_suggestion()
    assert m.gate.has_in_flight_replay
    m.active_field = field_a
    m.drain_all()
    assert field_a.text == ""
    assert m.suggestion_banner == "clip"
    m.tap_clipboard_suggestion()
    assert field_a.text == "clip"
    assert m.suggestion_banner is None


def test_rule6_cut_undo_redo_slide_backspace_never_overtake_queued_keys() -> None:
    field_a = AsyncFakeField("doc-A", text="hello")
    field_b = AsyncFakeField("doc-B", text="hello")
    m = AsyncKeyboardModel({"doc-A": field_a, "doc-B": field_b}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.drain_all()

    # Normal empty queue: undo/redo, slideBackspace, cut work immediately (Rule 1).
    m.commit_string("!")
    assert field_a.text == "hello!"
    assert m.undo()
    assert field_a.text == "hello"
    assert m.redo()
    assert field_a.text == "hello!"
    assert m.slide_backspace(-1)
    assert field_a.text == "hello"
    assert m.slide_backspace(0)

    # While a key is in flight on unidentified B, none of them may overtake it.
    field_b.selection = (0, 2)
    m.active_field = field_b
    m.hide_uuid = True
    m.key_pressed("x")
    assert not m.cut()
    assert not m.undo()
    assert not m.redo()
    assert not m.slide_backspace(-1)
    # Release cleanup (step == 0) is still allowed.
    assert m.slide_backspace(0)
    assert field_b.text == "hello"

    # After doc-B adopts the local identity (while replay is still in flight), still cannot overtake.
    m.hide_uuid = False
    m.poll()
    assert m.gate.has_in_flight_replay
    assert not m.cut()
    assert not m.undo()
    assert not m.redo()
    assert not m.slide_backspace(-1)
    m.drain_all()
    assert field_b.text == "xllo"


def _two_fields() -> tuple[AsyncKeyboardModel, AsyncFakeField, AsyncFakeField]:
    field_a, field_b = AsyncFakeField("doc-A"), AsyncFakeField("doc-B")
    m = AsyncKeyboardModel({"doc-A": field_a, "doc-B": field_b}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    return m, field_a, field_b


def test_replayed_key_is_dropped_when_the_field_changes_after_the_last_check() -> None:
    m, field_a, field_b = _two_fields()
    field_c = AsyncFakeField("doc-C")
    m.fields["doc-C"] = field_c
    m.active_field = field_b

    def confirm_b_then_switch_to_c() -> DocumentSnapshot:
        snapshot = field_b.snapshot()
        m.active_field = field_c
        return snapshot

    m.confirm_override = confirm_b_then_switch_to_c
    m.key_pressed("b")
    m.confirm_override = None
    m.drain_all()
    assert (field_a.text, field_b.text, field_c.text) == ("", "", "")
    assert [drop.reason for drop in m.drops] == [DropReason.DOCUMENT_CHANGED]


def test_suggestion_dropped_by_the_next_key_can_be_tapped_again() -> None:
    m, field_a, field_b = _two_fields()
    m.show_clipboard_suggestion("clip")
    m.active_field = field_b
    m.hide_uuid = True
    m.key_pressed("x")
    m.tap_clipboard_suggestion()
    m.active_field = field_a
    m.hide_uuid = False
    m.key_pressed("y")  # Before the poll: enqueue drops the old batch itself on return to A.
    assert m.drops
    assert m.suggestion_banner == "clip"


def test_cut_in_another_field_works_while_a_replay_finishes() -> None:
    m, field_a, field_b = _two_fields()
    m.active_field = field_b
    m.key_pressed("b")
    assert m.gate.has_in_flight_replay
    assert not m._can_run_direct_proxy_edit
    m.active_field = field_a
    assert m._can_run_direct_proxy_edit


def test_proxy_reads_ordinary_key_and_repeated_backspace_match_or_beat_5201() -> None:
    field_a = AsyncFakeField("doc-A", text="abcd")
    m = AsyncKeyboardModel({"doc-A": field_a}, field_a)
    m.view_will_appear()
    m.view_did_appear()
    m.drain_all()

    # Ordinary key: 1 (enqueue identifier) + 4 (submitKey currentDocumentState) +
    # 1 (isCurrentDocument) + 4 (observe before commit) + 4 (observe after commit) + 3 (updateTextIsEmpty) = 17.
    # In 5201: identical + 1 extra identifier read when forwardKeyAsync re-entered enqueueInputEvent = 18.
    m.proxy_reads = 0
    m.key_pressed("z")
    m.drain_all()
    assert m.proxy_reads == 17

    # Repeated Backspace: 1 (enqueue) + 4 (submitKey) + 1 (isCurrentDocument) +
    # 4 (observe before) + 4 (observe after) + 3 (updateTextIsEmpty) = 17.
    # In 5201: 18 (because forwardKeyAsync re-entered enqueueInputEvent); in cf001ca: 23 (+5 in recordOwnDocumentContext).
    m.proxy_reads = 0
    m.key_pressed("", "Backspace")
    m.drain_all()
    assert m.proxy_reads == 17


def test_kb7_swift_and_cpp_source_parity() -> None:
    gate_src = without_comments(GATE_SWIFT.read_text(encoding="utf-8"))
    controller_src = without_comments(CONTROLLER_SWIFT.read_text(encoding="utf-8"))
    frontend_src = without_comments(IOSFRONTEND_SWIFT.read_text(encoding="utf-8"))
    protocol_src = without_comments(PROTOCOL_SWIFT.read_text(encoding="utf-8"))
    runtime_src = RUNTIME_CPP.read_text(encoding="utf-8")
    vk_src = without_comments(VIRTUAL_KEYBOARD_SWIFT.read_text(encoding="utf-8"))
    key_src = without_comments(KEY_SWIFT.read_text(encoding="utf-8"))

    # Rule 3: forwardKeyAsync calls deliverForwardedKey (never public forwardKey).
    fwd_async = swift_function(frontend_src, "public func forwardKeyAsync(")
    assert "client.deliverForwardedKey(key, code)" in fwd_async
    assert "client.forwardKey(" not in fwd_async
    deliver_fn = swift_function(controller_src, "  public func deliverForwardedKey(")
    assert "enqueueInputEvent(" not in deliver_fn
    assert "noteDispatchedEvent(" not in deliver_fn
    assert "resetInput(" not in deliver_fn

    # Rule 2: finishQueuedReplay barrier wired through C++ -> Swift -> gate.
    assert "func deliverForwardedKey(_ key: String, _ code: String)" in protocol_src
    assert "func finishQueuedReplay(_ replayID: UInt64)" in protocol_src
    assert (
        "func commitCandidatesThenInsert(_ inputContext: String, _ text: String)"
        in protocol_src
    )
    assert "void finishQueuedReplay(" in runtime_src
    assert "finishQueuedReplayAsync(" in frontend_src
    assert "inputQueue.beginReplay(" in controller_src
    assert "Fcitx.finishQueuedReplay(" in controller_src
    assert "inputQueue.finishReplay(replayID)" in controller_src

    # Rule 2: clipboard suggestion does not call takePresentedText() before forwardKey.
    paste_sugg = swift_function(vk_src, "  func pasteClipboardSuggestion()")
    assert "takePresentedText()" not in paste_sugg
    assert "clipboardSuggestion.presentedText" in paste_sugg
    assert 'client.forwardKey(text, "")' in paste_sugg

    # Rule 4 & cleanup: .owned carries only String, enqueueWithKnownIdentityBeforeAppear removed.
    assert "case owned(String)" in gate_src
    assert "enqueueWithKnownIdentityBeforeAppear" not in gate_src

    # Rule 6: Key.swift routes commitCandidatesThenInsert through client; proxy editors guarded.
    assert "client.commitCandidatesThenInsert(vm.inputContext, key)" in key_src
    for fn_sig in (
        "  public func cut()",
        "  public func undo()",
        "  public func redo()",
    ):
        assert "guard canRunDirectProxyEdit else { return }" in swift_function(
            controller_src, fn_sig
        )
    slide_fn = swift_function(controller_src, "  public func slideBackspace(")
    assert "guard canRunDirectProxyEdit else { return }" in slide_fn

    # Acceptance #2: recordOwnDocumentContext does not call currentDocumentSnapshot().
    rec_fn = swift_function(controller_src, "  private func recordOwnDocumentContext()")
    assert "currentDocumentSnapshot()" not in rec_fn
    assert "let state = documentState" in rec_fn

    # Swift formatting hygiene on every touched Swift file (<=100 cols, no trailing space).
    for path in (
        GATE_SWIFT,
        CONTROLLER_SWIFT,
        IOSFRONTEND_SWIFT,
        PROTOCOL_SWIFT,
        VIRTUAL_KEYBOARD_SWIFT,
        KEY_SWIFT,
    ):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            assert len(line) <= 100, (
                f"{path.name}:{lineno} exceeds 100 cols ({len(line)})"
            )
            assert not line.endswith(" "), f"{path.name}:{lineno} has trailing space"
