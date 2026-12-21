"""KB21 host tests: never a dead keyboard, no dim flicker, slow Space, merge guard, VoiceOver, cancelled Shift."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_r10_safe_traits import controller, swift_function, without_comments

ROOT = Path(__file__).resolve().parents[2]
UI = ROOT / "uipanel"
SYNC = ROOT / "src" / "Sync"
SNAPSHOT = "rime_ice.userdb.txt"


def read_ui(name: str) -> str:
    return without_comments((UI / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Items 1 & 2: Never a dead keyboard, no dim flicker, switch key always ready
# ---------------------------------------------------------------------------


class ReadinessClockModel:
    """Faithful model of KeyboardViewController's readiness, dimming and fallback timers."""

    DIM_DELAY = 0.3
    FALLBACK_DELAY = 0.6

    def __init__(self) -> None:
        self.now = 0.0
        self.generation = 0
        self.is_awaiting_appearance = False
        self.has_appeared = False
        self.accepts_fcitx = False
        self.focused_doc: str | None = None
        self.host_doc = ""
        self.keys_ready = True
        self.keys_dimmed = False
        self.unidentified_ready = False
        self.dim_timer: tuple[float, int] | None = None
        self.fallback_timer: tuple[float, int] | None = None
        self.visible_field_text = ""
        self.fcitx_events: list[tuple[str, str]] = []

    def _cancel_timers(self) -> None:
        self.dim_timer = None
        self.fallback_timer = None

    def _set_keys_ready(self, ready: bool) -> None:
        self.keys_ready = ready
        self._cancel_timers()
        if ready:
            self.keys_dimmed = False
            return
        self.keys_dimmed = False
        if self.is_awaiting_appearance or self.has_appeared:
            self.dim_timer = (self.now + self.DIM_DELAY, self.generation)

    def view_will_appear(self) -> None:
        self.generation += 1
        self.is_awaiting_appearance = True
        self.has_appeared = False
        self.accepts_fcitx = False
        self.unidentified_ready = False
        self._set_keys_ready(False)

    def view_did_appear(self, *, config_sync: bool = False) -> None:
        if not self.is_awaiting_appearance:
            return
        self.has_appeared = True
        self.accepts_fcitx = not config_sync
        self.is_awaiting_appearance = False
        if self.accepts_fcitx and self.host_doc:
            self.focused_doc = self.host_doc
        if not self.accepts_fcitx or self.focused_doc is not None:
            self.unidentified_ready = False
            self._set_keys_ready(True)
        else:
            self.fallback_timer = (self.now + self.FALLBACK_DELAY, self.generation)

    def hold_keys(self) -> None:
        if self.unidentified_ready and self.focused_doc is None:
            return
        if self.fallback_timer is not None:
            return
        self.unidentified_ready = False
        self._set_keys_ready(False)
        self.fallback_timer = (self.now + self.FALLBACK_DELAY, self.generation)

    def update_input_document(self) -> None:
        if not self.accepts_fcitx:
            return
        if not self.host_doc:
            self.hold_keys()
            return
        self.focused_doc = self.host_doc
        if not self.is_awaiting_appearance:
            self.unidentified_ready = False
            self._set_keys_ready(True)

    def view_will_disappear(self) -> None:
        self.generation += 1
        self.is_awaiting_appearance = False
        self.has_appeared = False
        self.accepts_fcitx = False
        self.focused_doc = None
        self.unidentified_ready = False
        self._set_keys_ready(False)

    def advance(self, seconds: float) -> None:
        target = self.now + seconds
        while True:
            events: list[tuple[float, str, int]] = []
            if self.dim_timer and self.dim_timer[0] <= target + 1e-9:
                events.append((self.dim_timer[0], "dim", self.dim_timer[1]))
            if self.fallback_timer and self.fallback_timer[0] <= target + 1e-9:
                events.append(
                    (self.fallback_timer[0], "fallback", self.fallback_timer[1])
                )
            if not events:
                break
            events.sort()
            t, kind, gen = events[0]
            self.now = t
            if kind == "dim":
                self.dim_timer = None
                if gen == self.generation and not self.keys_ready:
                    self.keys_dimmed = True
            else:
                self.fallback_timer = None
                if gen == self.generation and self.has_appeared and not self.keys_ready:
                    if self.host_doc:
                        self.update_input_document()
                    else:
                        self.focused_doc = None
                        self.unidentified_ready = True
                        self._set_keys_ready(True)
        self.now = target

    def key_pressed(self, key: str) -> str:
        if not self.keys_ready:
            return "blocked"
        if (
            self.accepts_fcitx
            and self.has_appeared
            and self.unidentified_ready
            and self.focused_doc is None
            and not self.host_doc
        ):
            self.visible_field_text += key
            return "direct"
        if self.host_doc:
            self.update_input_document()
            self.fcitx_events.append((self.host_doc, key))
            return "engine"
        return "queued"


def test_normal_opening_never_dims_and_unidentified_host_recovers_within_bound() -> (
    None
):
    # 1. Normal opening (~0.2 s): never visibly dimmed.
    m = ReadinessClockModel()
    m.host_doc = "doc-A"
    m.view_will_appear()
    assert not m.keys_ready and not m.keys_dimmed
    m.advance(0.2)
    assert not m.keys_dimmed
    m.view_did_appear()
    assert m.keys_ready and not m.keys_dimmed
    m.advance(1.0)
    assert m.keys_ready and not m.keys_dimmed

    # 2. Unidentified host: no dim at 0.2 s, dims at 0.3 s, usable at viewDidAppear + 0.6 s.
    u = ReadinessClockModel()
    u.view_will_appear()
    u.advance(0.1)
    u.view_did_appear()
    assert not u.keys_ready and not u.keys_dimmed
    assert u.key_pressed("a") == "blocked"
    u.advance(0.2)  # t = 0.3 s
    assert not u.keys_ready and u.keys_dimmed
    u.advance(0.4)  # t = 0.7 s == viewDidAppear + 0.6 s
    assert u.keys_ready and not u.keys_dimmed and u.unidentified_ready
    assert u.key_pressed("h") == "direct"
    assert u.key_pressed("i") == "direct"
    assert u.visible_field_text == "hi"
    assert u.fcitx_events == []

    # If a real field later supplies an identifier, engine takes over cleanly.
    u.host_doc = "doc-B"
    assert u.key_pressed("n") == "engine"
    assert not u.unidentified_ready
    assert u.fcitx_events == [("doc-B", "n")]

    # 3. Disappearing before timers fire cancels them cleanly.
    d = ReadinessClockModel()
    d.view_will_appear()
    d.advance(0.1)
    d.view_did_appear()
    d.view_will_disappear()
    d.advance(1.0)
    assert not d.keys_ready and not d.keys_dimmed and not d.unidentified_ready


def test_losing_the_identifier_follows_the_rule_of_a_first_appearance() -> None:
    m = ReadinessClockModel()
    m.host_doc = "doc-A"
    m.view_will_appear()
    m.advance(0.1)
    m.view_did_appear()
    m.advance(1.0)
    assert m.key_pressed("a") == "engine"

    # A gap shorter than 0.3 s is never visible, and typing goes on through the engine.
    m.host_doc = ""
    m.update_input_document()
    assert not m.keys_ready and not m.keys_dimmed
    assert m.key_pressed("b") == "blocked"
    m.advance(0.2)
    m.update_input_document()  # the next poll neither restarts nor shortens the wait
    assert not m.keys_dimmed
    m.host_doc = "doc-A"
    m.update_input_document()
    assert m.keys_ready and not m.keys_dimmed
    assert m.key_pressed("c") == "engine"

    # A field that stays unidentified: dimmed at 0.3 s, plain direct typing at 0.6 s.
    m.host_doc = ""
    m.update_input_document()
    m.advance(0.29)
    assert not m.keys_ready and not m.keys_dimmed
    m.advance(0.02)
    assert not m.keys_ready and m.keys_dimmed
    m.advance(0.28)
    assert not m.keys_ready
    m.advance(0.02)
    assert m.keys_ready and not m.keys_dimmed and m.focused_doc is None
    assert m.key_pressed("x") == "direct"
    m.advance(5.0)
    m.update_input_document()
    assert m.key_pressed("y") == "direct"
    assert m.visible_field_text == "xy"

    # As soon as an identifier is known the engine takes over again.
    m.host_doc = "doc-B"
    m.update_input_document()
    assert m.key_pressed("n") == "engine"
    assert m.fcitx_events == [("doc-A", "a"), ("doc-A", "c"), ("doc-B", "n")]

    ctrl = without_comments(controller())
    set_ready = swift_function(ctrl, "  private func setKeysReady(")
    assert (
        "guard isAwaitingAppearance || hasAppearedForCurrentAppearance else"
        in set_ready
    )
    update = swift_function(ctrl, "  private func updateInputDocument(")
    assert update.index("holdKeysForUnidentifiedField()") < update.index(
        "replayQueuedInputEvents("
    )
    hold = swift_function(ctrl, "  private func holdKeysForUnidentifiedField(")
    assert (
        hold.index("if unidentifiedFieldReady, focusedDocumentIdentifier == nil")
        < hold.index("guard keysFallbackTimer == nil")
        < hold.index("setKeysReady(false)")
        < hold.index("scheduleKeysReadyFallback()")
    )
    assert "discard" not in hold  # keys pressed in the earlier field keep waiting
    fallback = swift_function(ctrl, "  private func scheduleKeysReadyFallback(")
    assert (
        fallback.index("if self.inputQueue.hasInFlightReplay")
        < fallback.index("self.discardQueuedInputEvents(reason: .unprovedOrigin)")
        < fallback.index("self.leaveFocusedDocument()")
        < fallback.index("self.unidentifiedFieldReady = true")
    )
    enqueue = swift_function(ctrl, "  private func enqueueInputEvent(")
    assert (
        enqueue.index("let documentIdentifier = currentDocumentIdentifier()")
        < enqueue.index("holdKeysForUnidentifiedField()")
        < enqueue.index("inputQueue.enqueue(\n      action, snapshot: snapshot")
    )


def test_controller_and_views_implement_delayed_dim_fallback_and_switch_key() -> None:
    ctrl = without_comments(controller())
    assert "private static let keysDimDelay: TimeInterval = 0.3" in ctrl
    assert "private static let keysFallbackReadyDelay: TimeInterval = 0.6" in ctrl

    set_ready = swift_function(ctrl, "  private func setKeysReady(")
    assert "vm.setKeysReady(false, dimmed: false)" in set_ready
    assert "vm.setKeysReady(false, dimmed: true)" in set_ready
    assert "vm.setKeysReady(true, dimmed: false)" in set_ready
    assert "self.appearanceGeneration == generation" in set_ready
    assert "Self.keysDimDelay" in set_ready

    fallback = swift_function(ctrl, "  private func scheduleKeysReadyFallback(")
    assert "self.appearanceGeneration == generation" in fallback
    assert "self.hasAppearedForCurrentAppearance" in fallback
    assert "self.unidentifiedFieldReady = true" in fallback
    assert "self.setKeysReady(true)" in fallback
    assert "Self.keysFallbackReadyDelay" in fallback

    will_appear = swift_function(ctrl, "  override func viewWillAppear(")
    assert will_appear.index("inputModeSwitchController = self") < will_appear.index(
        "installHostingController()"
    )
    did_appear = swift_function(ctrl, "  override func viewDidAppear(")
    assert "scheduleKeysReadyFallback()" in did_appear
    disappear = swift_function(ctrl, "  override func viewWillDisappear(")
    assert disappear.index("isAwaitingAppearance = false") < disappear.index(
        "setKeysReady(false)"
    )

    key_pressed = swift_function(ctrl, "  public func keyPressed(")
    assert "unidentifiedFieldReady" in key_pressed
    assert "performForwardedKey(key, code)" in key_pressed

    # Keyboard-switch keys stay ready and full alpha from the very first frame.
    keys = read_ui("Key.swift")
    next_kb = swift_function(keys, "struct NextKeyboardView: View")
    globe = swift_function(keys, "struct GlobeView: View")
    switch_btn = swift_function(
        keys, "private struct InputModeSwitchButton: UIViewRepresentable"
    )
    assert "alwaysReady: true" in next_kb
    assert globe.count("alwaysReady: true") == 2
    assert "button.syncTarget(inputModeSwitchController)" in switch_btn

    vk = read_ui("VirtualKeyboard.swift")
    assert ".environment(\\.keysReady, viewModel.keysReady)" in vk
    assert ".environment(\\.keysDimmed, viewModel.keysDimmed)" in vk
    mod = read_ui("KeyModifier.swift")
    assert "private var isReady: Bool { alwaysReady || keysReady }" in mod
    assert "private var isDimmed: Bool { !alwaysReady && keysDimmed }" in mod
    assert ".opacity(isDimmed ? 0.45 : 1)" in mod
    assert "if !isReady && !(vm.canAcceptTouch?() ?? false) {" in mod
    assert ".accessibilityHidden(!isReady)" in mod


# ---------------------------------------------------------------------------
# Item 3: Slow Space and other long-press keys keep quick taps on stalled main
# ---------------------------------------------------------------------------


def test_slow_space_and_long_press_keys_recover_quick_taps_and_keep_holds() -> None:
    mod = read_ui("KeyModifier.swift")
    finish = swift_function(mod, "  private func finishTouch(")
    short_branch = finish[finish.index("if didMoveFarEnough {") :]
    assert "isShortTouch(dx, dy, eventTime)" in short_branch
    assert (
        "action.onLongPress == nil && action.onHoldEnd == nil && action.onTap != nil"
        in short_branch
    )
    assert short_branch.index("isShortTouch(dx, dy, eventTime)") < short_branch.index(
        "action.onHoldEnd?()"
    )

    # Menu keys close any menu opened by a late timer when the quick tap recovers.
    keys = read_ui("Key.swift")
    for view_name in ("LanguageKeyView", "GlobeView"):
        view_src = swift_function(keys, f"struct {view_name}: View")
        act = swift_function(view_src, "  private func activate(")
        assert "vm.showMenu = false" in act, view_name

    # Behavioral check of Space / Lang / Backspace / Letter decisions under stall vs hold.
    def decide(
        *,
        down_t: float,
        last_t: float,
        up_t: float,
        dx: float = 0.0,
        dy: float = 0.0,
        slide_activated: bool = False,
        did_move: bool = False,
        has_cells: bool = False,
        has_hold_end: bool = False,
        has_long_press: bool = False,
        has_tap: bool = True,
        timer_fired: bool = True,
    ) -> str:
        if slide_activated:
            return "slide"
        short = (
            not did_move
            and not slide_activated
            and abs(dx) <= 30
            and abs(dy) <= 30
            and up_t > last_t
            and 0.0 <= (up_t - down_t) < 0.3
        )
        if timer_fired and has_cells:
            return "late-tap" if short else "hold"
        if did_move:
            return "none" if timer_fired else "swipe"
        if not timer_fired:
            return "tap"
        if not has_long_press and not has_hold_end and has_tap and short:
            return "late-tap"
        return "hold" if has_long_press else "none"

    # Space: quick tap under 0.35 s stall types space; genuine 0.5 s hold types nothing; slide slides.
    assert decide(down_t=1.0, last_t=1.0, up_t=1.08) == "late-tap"
    assert decide(down_t=1.0, last_t=1.0, up_t=1.50) == "none"
    assert decide(down_t=1.0, last_t=1.0, up_t=1.0) == "none"  # repeated timestamp
    assert decide(down_t=1.0, last_t=1.05, up_t=1.15, slide_activated=True) == "slide"
    # 中／英, Globe, 123/#+= (browser): onTimer already performed onLongPress -> NEVER also fire onTap.
    assert decide(down_t=1.0, last_t=1.0, up_t=1.09, has_long_press=True) == "hold"
    assert decide(down_t=1.0, last_t=1.0, up_t=1.45, has_long_press=True) == "hold"
    # Backspace: uses onHoldEnd (never double-fires).
    assert (
        decide(
            down_t=1.0, last_t=1.0, up_t=1.08, has_long_press=True, has_hold_end=True
        )
        == "hold"
    )
    # Letter with cells / Return with 换行: quick tap recovers via isLateTap.
    assert decide(down_t=1.0, last_t=1.0, up_t=1.08, has_cells=True) == "late-tap"
    assert decide(down_t=1.0, last_t=1.0, up_t=1.45, has_cells=True) == "hold"


# ---------------------------------------------------------------------------
# Item 5: VoiceOver activation on all keys
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("view", "identifier", "action_snippet"),
    [
        ("KeyView", r"TinyPYKey-\(key)", "client.keyPressed(key, code)"),
        ("ShiftView", "TinyPYKey-Shift", "vm.beginShiftPress(state: state)"),
        ("SymbolsKeyView", "TinyPYKey-Symbols", "vm.setDisplayMode(.symbols)"),
        ("NumpadKeyView", "TinyPYKey-123", "vm.setDisplayMode(.numbers)"),
        ("LanguageKeyView", "TinyPYKey-Lang", "vm.toggleAsciiMode()"),
        ("PinyinKeyView", "TinyPYKey-Pinyin", "vm.returnToPinyin()"),
    ],
)
def test_all_other_keys_have_voiceover_activation_and_keep_identifiers(
    view: str, identifier: str, action_snippet: str
) -> None:
    keys = read_ui("Key.swift")
    key = swift_function(keys, f"struct {view}: View")
    assert f'identifier: "{identifier}"' in key
    assert key.index(".accessibilityHidden(true)") < key.index("KeycapAccessibility(")
    assert "activate: activate" in key
    activate = swift_function(key, "  private func activate(")
    assert action_snippet in activate


# ---------------------------------------------------------------------------
# Item 6: Cancelled Shift never leaves a capital or CapsLock on
# ---------------------------------------------------------------------------


def test_cancelled_shift_never_leaves_capital_on() -> None:
    mod = read_ui("KeyModifier.swift")
    cancel = swift_function(mod, "  private func onTouchCancel(")
    assert (
        cancel.index("clearBubble()")
        < cancel.index("action.onCancel?()")
        < cancel.index("resetTouch()")
    )
    assert "var onCancel: (() -> Void)? = nil" in mod

    vk = read_ui("VirtualKeyboard.swift")
    end_shift = swift_function(vk, "  func endShiftPress(")
    assert "cancelled: Bool = false" in end_shift
    assert (
        "if (cancelled || usedWithKey) && !lock && shiftPresses.isEmpty {" in end_shift
    )

    shift = swift_function(read_ui("Key.swift"), "struct ShiftView: View")
    assert "vm.endShiftPress(shiftPressId, cancelled: true)" in shift
    assert 'vm.setLayer("default", lock: false)' in shift

    # State-machine verification of Shift lifecycle.
    layer = "default"
    lock = False
    presses: dict[int, bool] = {}
    next_id = 0
    locked_by_touch = False
    press_id: int | None = None

    def begin(state: str) -> None:
        nonlocal layer, lock, next_id, press_id, locked_by_touch
        locked_by_touch = False
        next_id += 1
        presses[next_id] = False
        press_id = next_id
        layer = "shift" if state == "normal" else "default"
        lock = False

    def cancel_touch() -> None:
        nonlocal layer, lock, press_id, locked_by_touch
        if locked_by_touch:
            locked_by_touch = False
            layer, lock = "default", False
        if press_id is not None:
            presses.pop(press_id, None)
            if not lock and not presses:
                layer = "default"
            press_id = None

    def release_touch() -> None:
        nonlocal layer, press_id, locked_by_touch
        locked_by_touch = False
        if press_id is not None:
            used = presses.pop(press_id, False)
            if used and not lock and not presses:
                layer = "default"
            press_id = None

    # Cancelled single press from normal must return to lowercase.
    begin("normal")
    assert layer == "shift"
    cancel_touch()
    release_touch()
    assert layer == "default" and not lock and not presses

    # Normal tap from normal keeps capital on.
    begin("normal")
    release_touch()
    assert layer == "shift" and not lock

    # Cancelled double-tap must not leave CapsLock on.
    locked_by_touch = True
    layer, lock = "shift", True
    cancel_touch()
    release_touch()
    assert layer == "default" and not lock


# ---------------------------------------------------------------------------
# Item 4: Merge crash loop protection and per-start size/peer bounds (native)
# ---------------------------------------------------------------------------


def _compile_bridge(tmp_path: Path) -> tuple[Path, Path]:
    from test_w25_bridge import _vcvars

    dll = Path(
        os.getenv("TINYPY_LIBRIME_DLL", "E:/AI/Tools/librime/1.18.0/dist/lib/rime.dll")
    )
    vc = _vcvars()
    if not vc or not dll.is_file():
        pytest.skip("Windows librime 1.18 + MSVC needed")
    script = tmp_path / "compile.cmd"
    script.write_text(
        f'@call "{vc}"\n'
        "if errorlevel 1 exit /b 1\n"
        f'cl /nologo /EHsc /MD /std:c++17 /LD /I "{dll.parent.parent / "include"}" '
        f'"{SYNC / "RimeSnapshots.cpp"}" "{dll.with_suffix(".lib")}" '
        "/link /export:tinypy_sync_snapshots /out:bridge.dll\n",
        encoding="ascii",
    )
    subprocess.run(["cmd", "/d", "/c", script], cwd=tmp_path, check=True)
    return dll, tmp_path / "bridge.dll"


def _run_native(tmp_path: Path, dll: Path, mode: str, root: Path) -> bool:
    env = dict(
        os.environ, TINYPY_LIBRIME_DLL=str(dll), TINYPY_RIME_USER_DIR=str(tmp_path)
    )
    result = subprocess.run(
        [sys.executable, "-B", __file__, mode, str(root)],
        cwd=tmp_path,
        env=env,
        check=False,
    )
    return result.returncode == 0


def _make_snapshot(words: list[tuple[str, str]], pad_bytes: int = 0) -> str:
    lines = [
        "# Rime user dictionary",
        "#@/db_name\trime_ice",
        "#@/db_type\tuserdb",
        "#@/rime_version\t1.18.0",
        "#@/tick\t10",
    ]
    for code, word in words:
        lines.append(f"{code} \t{word}\tc=5 d=1 t=10")
    body = "\n".join(lines) + "\n"
    if pad_bytes > len(body.encode("utf-8")):
        extra_line = "# " + ("x" * 98) + "\n"
        needed = pad_bytes - len(body.encode("utf-8"))
        body += extra_line * ((needed + len(extra_line) - 1) // len(extra_line))
    return body


def test_merge_crash_loop_drops_request_keeps_peers_and_bounds_start(
    tmp_path: Path,
) -> None:
    dll, _ = _compile_bridge(tmp_path)

    # 1. Two unfinished attempts (simulated memory kills): third start drops request
    #    immediately without deleting peer files and records merge_result = aborted.
    killed = tmp_path / "killed"
    queue = killed / ".tinypy-sync"
    peer_file = queue / "pending" / "peer_a" / SNAPSHOT
    peer_file.parent.mkdir(parents=True)
    peer_file.write_text(_make_snapshot([("ni", "你")]), encoding="utf-8", newline="\n")
    (queue / "requested").write_text("1\n", encoding="utf-8")
    (queue / "attempts").write_text("2\n", encoding="utf-8")

    assert not _run_native(tmp_path, dll, "sync", killed)
    assert not (queue / "requested").exists()
    assert not (queue / "attempts").exists()
    assert peer_file.exists()
    assert (queue / "merge_result").read_text(encoding="utf-8").strip() == "aborted"

    # 2. Two consecutive soft failures (corrupt snapshot): attempt 1 keeps requested
    #    and marks peer retry; attempt 2 quarantines the peer by itself, drops requested,
    #    records per-peer failed and overall aborted.
    corrupt = tmp_path / "corrupt"
    (corrupt / ".tinypy-sync").mkdir(parents=True)
    assert _run_native(tmp_path, dll, "seed", corrupt)
    c_queue = corrupt / ".tinypy-sync"
    bad_peer = c_queue / "pending" / "bad_peer" / SNAPSHOT
    bad_peer.parent.mkdir(parents=True)
    bad_peer.write_text(
        "# Rime user dictionary\n#@/db_name\t../evil\n", encoding="utf-8"
    )
    (c_queue / "requested").write_text("1\n", encoding="utf-8")

    assert not _run_native(tmp_path, dll, "sync", corrupt)
    assert (c_queue / "requested").exists()
    assert (c_queue / "pending" / "bad_peer" / "attempts").read_text(
        encoding="utf-8"
    ).split()[0] == "1"
    assert (c_queue / "merge_result").read_text(encoding="utf-8").strip() == "failed"
    assert (c_queue / "peer_results").read_text(encoding="utf-8").strip() == (
        "bad_peer\tretry"
    )
    assert bad_peer.exists()

    assert not _run_native(tmp_path, dll, "sync", corrupt)
    assert not (c_queue / "requested").exists()
    assert not (c_queue / "attempts").exists()
    assert not bad_peer.exists()
    assert (c_queue / "quarantine" / "bad_peer" / SNAPSHOT).exists()
    assert (c_queue / "merge_result").read_text(encoding="utf-8").strip() == "aborted"
    assert (c_queue / "peer_results").read_text(encoding="utf-8").strip() == (
        "bad_peer\tfailed"
    )

    # 3. Per-start peer count bound (kMaxPeersPerStart = 4): 6 peers split across 2 starts.
    many = tmp_path / "many"
    (many / ".tinypy-sync").mkdir(parents=True)
    assert _run_native(tmp_path, dll, "seed", many)
    m_queue = many / ".tinypy-sync"
    for idx in range(6):
        p = m_queue / "pending" / f"peer_{idx}" / SNAPSHOT
        p.parent.mkdir(parents=True)
        p.write_text(
            _make_snapshot([(f"k{idx}", f"peer_word_{idx}")]),
            encoding="utf-8",
            newline="\n",
        )
    (m_queue / "requested").write_text("1\n", encoding="utf-8")

    assert _run_native(tmp_path, dll, "sync", many)
    remaining = sorted(
        p.parent.name for p in (m_queue / "pending").glob(f"*/{SNAPSHOT}")
    )
    assert len(remaining) == 2
    assert (m_queue / "requested").exists()
    assert not (m_queue / "attempts").exists()
    assert (m_queue / "merge_result").read_text(encoding="utf-8").strip() == "partial"

    assert _run_native(tmp_path, dll, "sync", many)
    assert list((m_queue / "pending").glob(f"*/{SNAPSHOT}")) == []
    assert not (m_queue / "requested").exists()
    assert (m_queue / "merge_result").read_text(encoding="utf-8").strip() == "ok"
    device = (m_queue / "device").read_text(encoding="utf-8").strip()
    exported = (many / "sync" / device / SNAPSHOT).read_text(encoding="utf-8")
    for idx in range(6):
        assert f"peer_word_{idx}" in exported

    # 4. Per-start byte bound (4 MiB): two ~2.5 MiB peers split across 2 starts,
    #    and a single >4 MiB peer is rejected cleanly with merge_result = oversized.
    sized = tmp_path / "sized"
    (sized / ".tinypy-sync").mkdir(parents=True)
    assert _run_native(tmp_path, dll, "seed", sized)
    s_queue = sized / ".tinypy-sync"
    for name in ("big_1", "big_2"):
        p = s_queue / "pending" / name / SNAPSHOT
        p.parent.mkdir(parents=True)
        p.write_text(
            _make_snapshot([("ab", f"{name}_word")], pad_bytes=2_600_000),
            encoding="utf-8",
            newline="\n",
        )
    (s_queue / "requested").write_text("1\n", encoding="utf-8")
    assert _run_native(tmp_path, dll, "sync", sized)
    assert len(list((s_queue / "pending").glob(f"*/{SNAPSHOT}"))) == 1
    assert (s_queue / "requested").exists()
    assert (s_queue / "merge_result").read_text(encoding="utf-8").strip() == "partial"

    assert _run_native(tmp_path, dll, "sync", sized)
    assert list((s_queue / "pending").glob(f"*/{SNAPSHOT}")) == []
    assert not (s_queue / "requested").exists()
    assert (s_queue / "merge_result").read_text(encoding="utf-8").strip() == "ok"

    huge = s_queue / "pending" / "too_big" / SNAPSHOT
    huge.parent.mkdir(parents=True, exist_ok=True)
    huge.write_text(
        _make_snapshot([("cd", "huge_word")], pad_bytes=4_300_000),
        encoding="utf-8",
        newline="\n",
    )
    (s_queue / "requested").write_text("1\n", encoding="utf-8")
    assert not _run_native(tmp_path, dll, "sync", sized)
    assert not (s_queue / "requested").exists()
    assert not (s_queue / "attempts").exists()
    assert not huge.exists()
    assert (s_queue / "quarantine" / "too_big" / SNAPSHOT).exists()
    assert (s_queue / "merge_result").read_text(encoding="utf-8").strip() == "oversized"
    assert (s_queue / "peer_results").read_text(encoding="utf-8").splitlines() == [
        "big_1\tok",
        "big_2\tok",
        "too_big\toversized",
    ]


def test_one_bad_peer_never_blocks_later_peers_and_retries_on_new_file(
    tmp_path: Path,
) -> None:
    dll, _ = _compile_bridge(tmp_path)

    root = tmp_path / "three_peers"
    queue = root / ".tinypy-sync"
    queue.mkdir(parents=True)
    assert _run_native(tmp_path, dll, "seed", root)

    def peer_results() -> dict[str, str]:
        text = (queue / "peer_results").read_text(encoding="utf-8")
        return dict(line.split("\t", 1) for line in text.splitlines() if "\t" in line)

    # Three peers in sorted order: too large first, broken second, good third.
    huge = queue / "pending" / "01_huge" / SNAPSHOT
    broken = queue / "pending" / "02_broken" / SNAPSHOT
    good = queue / "pending" / "03_good" / SNAPSHOT
    for p in (huge, broken, good):
        p.parent.mkdir(parents=True, exist_ok=True)
    huge.write_text(
        _make_snapshot([("hg", "huge_word")], pad_bytes=4_300_000),
        encoding="utf-8",
        newline="\n",
    )
    broken.write_text(
        "# Rime user dictionary\n#@/db_name\t../evil\n",
        encoding="utf-8",
        newline="\n",
    )
    good.write_text(
        _make_snapshot([("gd", "good_word")]),
        encoding="utf-8",
        newline="\n",
    )
    (queue / "requested").write_text("1\n", encoding="utf-8")

    # Start 1: 01_huge quarantined immediately, 02_broken kept for one retry, 03_good merged!
    assert not _run_native(tmp_path, dll, "sync", root)
    assert not huge.exists()
    assert (queue / "quarantine" / "01_huge" / SNAPSHOT).exists()
    assert broken.exists()
    assert not good.exists()
    assert (queue / "requested").exists()
    assert peer_results() == {
        "01_huge": "oversized",
        "02_broken": "retry",
        "03_good": "ok",
    }
    device = (queue / "device").read_text(encoding="utf-8").strip()
    exported = (root / "sync" / device / SNAPSHOT).read_text(encoding="utf-8")
    assert "good_word" in exported and "huge_word" not in exported

    # Start 2: 02_broken fails its second attempt and is quarantined by itself; queue clears.
    assert not _run_native(tmp_path, dll, "sync", root)
    assert not broken.exists()
    assert (queue / "quarantine" / "02_broken" / SNAPSHOT).exists()
    assert not (queue / "requested").exists()
    assert peer_results() == {
        "01_huge": "oversized",
        "02_broken": "failed",
        "03_good": "ok",
    }

    # Start 3: a different, valid file arrives for both 01_huge and 02_broken -> retried & merged.
    for peer_name, code, word in (
        ("01_huge", "hf", "huge_fixed_word"),
        ("02_broken", "bf", "broken_fixed_word"),
    ):
        target = queue / "pending" / peer_name / SNAPSHOT
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            _make_snapshot([(code, word)]),
            encoding="utf-8",
            newline="\n",
        )
    (queue / "requested").write_text("1\n", encoding="utf-8")

    assert _run_native(tmp_path, dll, "sync", root)
    assert not (queue / "requested").exists()
    assert not (queue / "quarantine" / "01_huge" / SNAPSHOT).exists()
    assert not (queue / "quarantine" / "02_broken" / SNAPSHOT).exists()
    assert peer_results() == {
        "01_huge": "ok",
        "02_broken": "ok",
        "03_good": "ok",
    }
    exported = (root / "sync" / device / SNAPSHOT).read_text(encoding="utf-8")
    assert (
        "good_word" in exported
        and "huge_fixed_word" in exported
        and "broken_fixed_word" in exported
    )

    # Start 4: a peer whose per-peer attempts already hit 2 (simulated OOM crash loop) is
    # quarantined without blocking a healthy peer behind it.
    crashed = queue / "pending" / "01_crashed" / SNAPSHOT
    healthy = queue / "pending" / "02_healthy" / SNAPSHOT
    for p in (crashed, healthy):
        p.parent.mkdir(parents=True, exist_ok=True)
    crashed.write_text(
        _make_snapshot([("cr", "crash_word")]),
        encoding="utf-8",
        newline="\n",
    )
    (crashed.parent / "attempts").write_text("2\n", encoding="utf-8")
    healthy.write_text(
        _make_snapshot([("hl", "healthy_word")]),
        encoding="utf-8",
        newline="\n",
    )
    (queue / "requested").write_text("1\n", encoding="utf-8")

    assert not _run_native(tmp_path, dll, "sync", root)
    assert not crashed.exists()
    assert (queue / "quarantine" / "01_crashed" / SNAPSHOT).exists()
    assert not healthy.exists()
    assert not (queue / "requested").exists()
    results = peer_results()
    assert results["01_crashed"] == "failed"
    assert results["02_healthy"] == "ok"
    exported = (root / "sync" / device / SNAPSHOT).read_text(encoding="utf-8")
    assert "healthy_word" in exported and "crash_word" not in exported


if __name__ == "__main__":
    mode, folder = sys.argv[1:]
    if mode == "seed":
        from test_w22_librime_merge import _import_seed

        _import_seed(Path(folder), f"{Path(folder).name}_word\tabc\t10\n", Path.cwd())
        sys.exit(0)
    with os.add_dll_directory(str(Path(os.environ["TINYPY_LIBRIME_DLL"]).parent)):
        lib = ctypes.CDLL(str(Path.cwd() / "bridge.dll"))
        sync = lib.tinypy_sync_snapshots
        sync.restype = ctypes.c_bool
        sync.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        ok = bool(sync(os.fsencode(Path.cwd()), os.fsencode(folder)))
        sys.exit(0 if ok else 1)
