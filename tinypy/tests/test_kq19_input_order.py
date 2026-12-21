"""Exercise ordinary submissions with the KB7 dispatcher and main-queue host."""

import itertools

import pytest
from test_kb4_queued_input import DropReason, HostChangeSignal
from test_kb7_vs_5201 import (
    CONTROLLER_SWIFT,
    AsyncFakeField,
    AsyncKeyboardModel,
    swift_function,
    without_comments,
)


class Keyboard(AsyncKeyboardModel):
    def touch(self, key):
        """KeyModifier.onTouchStart: a refused touch gives no feedback and sends nothing."""
        if not self.can_accept_touch():
            return False
        self.key_pressed(key)
        return True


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


# --- KB23: a field without an identifier (FX21 Critical 1, FX22 Critical 2) ---

SIGNALS = (
    None,
    HostChangeSignal.TEXT_DID_CHANGE,
    HostChangeSignal.SELECTION_DID_CHANGE,
)


class Session:
    """Fields, an engine that runs a fixed number of steps after every action, and a check that
    text shows up only in the field that was on screen when it was typed."""

    def __init__(self, *, waited, signal=None, steps=0, polls=True, **texts):
        self.fields = {
            name: AsyncFakeField(name, text=text) for name, text in texts.items()
        }
        first = next(iter(self.fields.values()))
        self.m = Keyboard(dict(self.fields), first)
        self.waited, self.signal, self.steps, self.polls = waited, signal, steps, polls
        self.original = dict(texts)
        self.typed = {name: "" for name in texts}
        self.m.view_will_appear()
        self.m.view_did_appear()
        self.m.drain_all()

    def _pump(self):
        for _ in range(self.steps):
            self.m.step_engine()
            self.m.step_main_async()

    def show(self, name, *, identified):
        """Another field (or the same one) is on screen, with or without its identifier."""
        self.m.active_field = self.fields[name]
        self.m.hide_uuid = not identified
        if self.signal is not None:
            self.m.host_signal(self.signal)
        if self.polls:
            self.m.poll()
        self._pump()
        if self.waited and not identified:
            self.m.poll()
            self.m.drain_all()
            self.m.fire_fallback_ready()
            assert self.m.keys_ready

    def _on_screen(self):
        return self.m.active_field.uuid

    def key(self, key, code=""):
        self.typed[self._on_screen()] += key
        self.m.key_pressed(key, code)
        self._pump()

    def paste(self, text):
        self.typed[self._on_screen()] += text
        self.m.paste(text)
        self._pump()

    def finish(self):
        self.m.poll()
        self.m.drain_all()
        self.m.poll()
        self.m.drain_all()
        assert not self.m.gate.has_pending_events
        assert not self.m.gate.has_in_flight_replay
        for name, field in self.fields.items():
            before = self.original[name]
            assert field.text.startswith(before), (name, field.text)
            # A subsequence of what was typed while this field was on screen: nothing foreign,
            # nothing twice, nothing out of order.
            rest = iter(self.typed[name])
            assert all(ch in rest for ch in field.text[len(before) :]), (
                name,
                field.text,
            )
        return tuple(field.text for field in self.fields.values())


def every_unidentified_timing(test):
    test = pytest.mark.parametrize("polls", [True, False])(test)
    test = pytest.mark.parametrize("steps", [0, 1, 2, 5])(test)
    test = pytest.mark.parametrize("signal", SIGNALS)(test)
    return pytest.mark.parametrize("waited", [False, True])(test)


# The seven rows of the FX22 Critical 2 table. Before the 0.6 s bound a key is refused and a paste
# acts at once; after it both act at once. Either way they act on the field on screen.


@every_unidentified_timing
@pytest.mark.parametrize("last", ["known A", "unseen C", "unidentified C"])
def test_unidentified_b_key_and_paste_stay_in_b(last, waited, signal, steps, polls):
    s = Session(
        waited=waited, signal=signal, steps=steps, polls=polls, A="", B="", C=""
    )
    s.show("B", identified=False)
    s.key("x")
    s.paste("private")
    s.show("A" if last == "known A" else "C", identified=last != "unidentified C")
    assert s.finish() == ("", "xprivate" if waited else "private", "")


@every_unidentified_timing
@pytest.mark.parametrize("b_seen_before", [False, True])
def test_unidentified_b_then_b_is_identified(
    b_seen_before, waited, signal, steps, polls
):
    s = Session(waited=waited, signal=signal, steps=steps, polls=polls, A="", B="")
    if b_seen_before:
        s.show("B", identified=True)
        s.show("A", identified=True)
    s.show("B", identified=False)
    s.key("y")
    s.show("B", identified=True)
    assert s.finish() == ("", "y" if waited else "")
    s.key("z")
    assert s.finish() == ("", "yz" if waited else "z")


@pytest.mark.parametrize("signal", SIGNALS)
@pytest.mark.parametrize("polls", [True, False])
def test_fast_ab_in_a_then_cd_in_b(signal, polls):
    s = Session(waited=False, signal=signal, polls=polls, A="", B="")
    s.key("a")
    s.key("b")
    s.show("B", identified=True)
    s.key("c")
    s.key("d")
    assert s.finish() == ("", "cd")


@every_unidentified_timing
def test_backspace_in_unidentified_b_never_deletes_in_unidentified_c(
    waited, signal, steps, polls
):
    s = Session(
        waited=waited, signal=signal, steps=steps, polls=polls, A="", B="", C="x"
    )
    s.show("B", identified=False)
    s.paste("x")
    s.key("", "Backspace")
    s.show("C", identified=False)
    assert s.finish() == ("", "" if waited else "x", "x")


@every_unidentified_timing
def test_return_in_unidentified_field_acts_there_or_nowhere(
    waited, signal, steps, polls
):
    s = Session(waited=waited, signal=signal, steps=steps, polls=polls, A="", B="")
    s.show("B", identified=False)
    s.typed["B"] += "\n"
    s.m.key_pressed("\r", "Enter")
    s.show("A", identified=True)
    assert s.finish() == ("", "\n" if waited else "")


@every_unidentified_timing
def test_unidentified_typing_then_identifier_then_typing(waited, signal, steps, polls):
    """The brief's second sequence: type after 0.6 s, the identifier arrives, type on."""
    s = Session(waited=waited, signal=signal, steps=steps, polls=polls, A="", B="")
    s.show("B", identified=False)
    for key in "hi":
        s.key(key)
    assert s.fields["B"].text == ("hi" if waited else "")
    s.show("B", identified=True)
    for key in "cde":
        s.key(key)
    s.paste("f")
    assert s.finish() == ("", ("hi" if waited else "") + "cdef")
    assert s.m.focused_document_identifier == "B"
    assert not s.m.unidentified_field_ready


@every_unidentified_timing
def test_every_key_from_a_through_b_to_c_stays_in_its_own_field(
    waited, signal, steps, polls
):
    s = Session(
        waited=waited, signal=signal, steps=steps, polls=polls, A="", B="", C=""
    )
    s.key("a")
    s.key("b")
    s.paste("c")
    s.show("B", identified=False)
    s.key("d")
    s.paste("e")
    s.show("C", identified=True)
    s.key("f")
    s.paste("g")
    _a, b, c = s.finish()
    assert c == "fg"
    assert b.endswith("e") or b == ""


# Engine and main-queue progress between two presses: every mix of 0 to 3 steps on each side.
PROGRESS = tuple(itertools.product(range(4), repeat=2))


@pytest.mark.parametrize("engine_first", [True, False])
@pytest.mark.parametrize("second", PROGRESS)
def test_identified_field_types_a_b_backspace_c_at_every_timing(second, engine_first):
    for first, third in itertools.product(PROGRESS, repeat=2):
        for poll_after in range(4):
            m, a, b = ready()
            presses = (("a", ""), ("b", ""), ("", "Backspace"), ("c", ""))
            for index, (key, code) in enumerate(presses):
                assert m.can_accept_touch()
                m.key_pressed(key, code)
                engine, main = (first, second, third, (0, 0))[index]
                order = [m.step_engine] * engine + [m.step_main_async] * main
                for step in order if engine_first else reversed(order):
                    step()
                if index == poll_after:
                    m.poll()
                    m.host_signal(HostChangeSignal.TEXT_DID_CHANGE)
            m.drain_all()
            assert (a.text, b.text) == ("ac", ""), (first, second, third, poll_after)
            assert m.drops == []
            assert m.keys_ready


@pytest.mark.parametrize("steps", range(6))
def test_short_gap_keeps_the_composition_in_the_same_field(steps):
    m, a, _ = ready(pinyin=True)
    m.key_pressed("n")
    m.drain_all()
    m.hide_uuid = True
    m.poll()
    assert not m.touch("i")  # refused, without feedback
    for _ in range(steps):
        m.step_engine()
        m.step_main_async()
    m.hide_uuid = False
    assert m.touch("i")  # before the next poll
    m.key_pressed(" ")
    m.poll()
    m.drain_all()
    assert a.visible_text() == "你"


def test_abc_survives_one_empty_poll_before_the_callbacks():
    """FX23 section 3."""
    m, a, _ = ready()
    for key in "abc":
        m.key_pressed(key)
    m.hide_uuid = True
    m.poll()
    m.hide_uuid = False
    m.drain_all()
    assert a.text == "abc"
    assert m.drops == []


def test_abc_survives_one_empty_confirm_read():
    m, a, _ = ready()
    for key in "abc":
        m.key_pressed(key)
    m.confirm_override = lambda: a.snapshot(hide_uuid=True)
    m.drain_all()
    assert m.confirm_override is None
    assert a.text == "a"
    m.poll()
    m.drain_all()
    assert a.text == "abc"
    assert m.drops == []


@pytest.mark.parametrize("end", ["A returns", "B arrives", "direct typing"])
@pytest.mark.parametrize("signal", SIGNALS)
@pytest.mark.parametrize("refused_presses", [0, 1, 2])
def test_waiting_batch_across_a_gap(refused_presses, signal, end):
    m, a, b = ready()
    m.key_pressed("a")
    m.drain_all()
    m.key_pressed("b")
    m.confirm_override = lambda: a.snapshot(hide_uuid=True)
    m.key_pressed("c")  # waits behind 'b', then for the confirming read
    m.key_pressed("d")
    m.drain_all()
    assert a.text == "ab" and m.gate.has_pending_events

    m.hide_uuid = True
    m.poll()
    if signal is not None:
        m.host_signal(signal)
    for _ in range(refused_presses):
        m.key_pressed("x")
        m.paste("y")
        m.key_pressed("\r", "Enter")
    assert len(m.gate.pending_events) == 2
    assert sum(drop.count for drop in m.drops) == 3 * refused_presses
    m.drops.clear()

    if end == "A returns":
        m.hide_uuid = False
        m.key_pressed("e")  # before the poll: follows the waiting ones
        m.drain_all()
        assert (a.text, b.text) == ("abcde", "")
        assert m.drops == []
        return
    m.active_field = b
    if end == "B arrives":
        m.hide_uuid = False
        m.poll()
        assert [drop.reason for drop in m.drops] == [DropReason.DOCUMENT_CHANGED]
    else:
        m.fire_fallback_ready()
        assert [drop.reason for drop in m.drops] == [DropReason.UNPROVED_ORIGIN]
    assert m.drops[0].count == 2
    assert not m.gate.has_pending_events
    m.key_pressed("z")
    m.drain_all()
    # Even when A returns afterwards nothing is left to deliver.
    m.active_field = a
    m.hide_uuid = False
    m.poll()
    m.drain_all()
    assert (a.text, b.text) == ("ab", "z")


@pytest.mark.parametrize("gap_after", range(1, 7))
@pytest.mark.parametrize("gap_length", range(1, 4))
def test_known_presses_never_disappear_in_a_gap_between_callbacks(
    gap_after, gap_length
):
    """The identifier is missing for some polls while no answer for A reaches the main queue."""
    m, a, _ = ready()
    for index, key in enumerate("abcdefg", 1):
        m.key_pressed(key)
        if index == gap_after:
            m.hide_uuid = True
            for _ in range(gap_length):
                m.poll()
                m.step_engine()
            m.hide_uuid = False
    m.drain_all()
    m.poll()
    m.drain_all()
    assert a.text == "abcdefg"
    assert m.drops == []


@pytest.mark.parametrize("first, expected", [("Backspace", ""), ("a", "Qa")])
def test_direct_typing_never_overtakes_a_waiting_key(first, expected):
    """Direct typing was on, A became known, its key still waits for the confirming read, and the
    identifier goes missing again: nothing may be typed ahead of the waiting key."""
    m, a, _ = ready()
    a.text = "Q"
    m.hide_uuid = True
    m.poll()
    m.fire_fallback_ready()
    assert m.unidentified_field_ready
    m.hide_uuid = False
    m.confirm_override = lambda: a.snapshot(hide_uuid=True)
    m.key_pressed("" if first == "Backspace" else first, first if len(first) > 1 else "")
    assert m.gate.has_pending_events
    m.hide_uuid = True
    m.key_pressed("x")  # refused: the waiting key comes first
    assert a.text == "Q"
    m.confirm_override = None
    m.hide_uuid = False
    m.poll()
    m.drain_all()
    assert a.text == expected
    # When the identifier stays away the waiting key is dropped, then direct typing resumes.
    m.hide_uuid = True
    m.poll()
    m.fire_fallback_ready()
    m.key_pressed("z")
    assert a.text == expected + "z"


def test_refused_suggestion_leaves_a_waiting_one_alone():
    m, a, _ = ready()
    m.key_pressed("a")
    m.show_clipboard_suggestion("clip")
    m.tap_clipboard_suggestion()
    m.hide_uuid = True
    m.key_pressed("x")
    m.poll()
    m.hide_uuid = False
    m.drain_all()
    assert a.text == "aclip"
    assert m.suggestion_presented is None


def test_long_gap_keeps_the_letters_of_an_unfinished_composition():
    m, a, _ = ready(pinyin=True)
    m.key_pressed("n")
    m.drain_all()
    assert (a.text, a.marked_text) == ("", "n")
    m.hide_uuid = True
    m.poll()
    m.fire_fallback_ready()
    assert m.touch("x")
    m.hide_uuid = False
    m.poll()
    m.key_pressed("n")
    m.key_pressed(" ")
    m.drain_all()
    assert a.visible_text() == "nx你"


def test_direct_typing_waits_until_the_engine_has_answered_earlier_keys():
    m, a, _ = ready()
    m.key_pressed("a")
    m.hide_uuid = True
    m.poll()
    m.fire_fallback_ready()  # 0.6 s later the engine is still busy
    assert not m.keys_ready
    assert not m.touch("b")
    m.paste("p")
    assert a.text == ""
    m.hide_uuid = False
    m.drain_all()
    m.poll()
    assert m.touch("c")
    m.drain_all()
    assert a.text == "ac"

    m.hide_uuid = True
    m.poll()
    m.fire_fallback_ready()
    assert m.touch("d")
    assert a.text == "acd"


def test_undo_cannot_carry_text_between_two_unidentified_fields():
    m, _, b = ready()
    c = AsyncFakeField("C", text="same")
    b.text = "same"
    m.fields["C"] = c
    m.active_field = b
    m.hide_uuid = True
    m.poll()
    m.fire_fallback_ready()
    m.key_pressed("", "Backspace")
    assert b.text == "sam"
    m.active_field = c
    assert not m.undo()
    assert c.text == "same"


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
