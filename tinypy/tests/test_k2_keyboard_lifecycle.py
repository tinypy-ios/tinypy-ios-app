"""Source checks for keyboard attachment, detachment, and queued input."""

from test_r10_safe_traits import controller, swift_function, without_comments


def test_dismissal_uses_the_focused_uuid_and_has_no_proxy_read() -> None:
    source = without_comments(controller())
    teardown = swift_function(source, "  override func viewWillDisappear(")
    deinit = swift_function(source, "  deinit {")
    assert "override func viewDidDisappear(" not in source

    for body in (teardown, deinit):
        for reader in (
            "textDocumentProxy",
            "currentDocumentIdentifier(",
            "hostText",
            "currentDocumentState(",
            "readInputTraits(",
            "needsInputModeSwitchKey",
        ):
            assert reader not in body, reader

    stopped = teardown.index("acceptsFcitxCommands = false")
    unfocused = teardown.index("Fcitx.focusOut(program, focusedDocumentIdentifier)")
    assert stopped < unfocused < teardown.index("self.focusedDocumentIdentifier = nil")
    assert "if let focusedDocumentIdentifier {" in teardown
    assert "Fcitx.destroyInputContext(uuid)" in deinit

    focus = swift_function(source, "  private func focusInputContext(")
    assert focus.index("focusedDocumentIdentifier = documentIdentifier") < focus.index(
        "Fcitx.focusIn("
    )
    shown = swift_function(source, "  override func viewDidAppear(")
    assert shown.index(
        "let documentIdentifier = currentDocumentIdentifier()"
    ) < shown.index("replayQueuedInputEvents(for: documentIdentifier")
    apply = swift_function(source, "  private func applyQueuedResolution(")
    assert apply.index("case .focusOnly(let documentIdentifier):") < apply.index(
        "focusInputContext(documentIdentifier)"
    )


def test_callbacks_check_lifecycle_before_they_read_the_host() -> None:
    source = without_comments(controller())

    for name in (
        "hostHasText",
        "hostTextBefore",
        "hostTextSelected",
        "hostTextAfter",
        "currentDocumentIdentifier",
        "readInputTraits",
    ):
        reader = swift_function(source, f"  private func {name}(")
        assert reader.index("guard hasAppearedForCurrentAppearance") < reader.index(
            "textDocumentProxy"
        ), name

    effective = swift_function(source, "  private func resolveEffectiveDocumentIdentifier(")
    assert effective.index("guard hasAppearedForCurrentAppearance") < effective.index(
        "currentDocumentIdentifier()"
    )
    reset = swift_function(source, "  public func resetInput(")
    assert reset.index("guard acceptsFcitxCommands") < reset.index(
        "resolveEffectiveDocumentIdentifier("
    )
    poll = swift_function(source, "  private func startDocumentPolling(")
    assert poll.index("self.hasAppearedForCurrentAppearance") < poll.index(
        "self.currentDocumentState()"
    )
    movement = swift_function(source, "  private func scheduleForCurrentDocument(")
    callback = movement[movement.index("let execute:") :]
    assert callback.index("self.appearanceGeneration == generation") < callback.index(
        "self.resolveEffectiveDocumentIdentifier("
    )


def test_pending_input_is_scoped_to_the_current_appearance() -> None:
    source = without_comments(controller())
    appear = swift_function(source, "  override func viewWillAppear(")
    disappear = swift_function(source, "  override func viewWillDisappear(")
    did_appear = swift_function(source, "  override func viewDidAppear(")
    assert appear.index("appearanceGeneration &+= 1") < appear.index(
        "isAwaitingAppearance = true"
    )
    assert appear.index("appearanceGeneration &+= 1") < appear.index(
        "inputQueue.willAppear(generation: appearanceGeneration)"
    )
    assert disappear.index("appearanceGeneration &+= 1") < disappear.index(
        "inputQueue.willDisappear(generation: appearanceGeneration)"
    )
    assert "isAwaitingAppearance = false" in disappear
    assert did_appear.index(
        "guard isAwaitingAppearance else { return }"
    ) < did_appear.index("currentDocumentIdentifier()")
    assert did_appear.index("isAwaitingAppearance = false") < did_appear.index(
        "replayQueuedInputEvents("
    )

    log_drop = swift_function(source, "  private func logQueuedInputDrop(")
    assert r"event=appearance_cancelled reason=\(dropped.reason.rawValue)" in log_drop
    assert r"queue_dropped=\(dropped.count)" in log_drop


def test_opening_keys_delegate_to_queued_input_gate_and_host_signals() -> None:
    source = without_comments(controller())
    enqueue = swift_function(source, "  private func enqueueInputEvent(")
    assert enqueue.index("if isAwaitingAppearance {") < enqueue.index(
        "snapshot: nil, focusedDocumentIdentifier: focusedDocumentIdentifier"
    )
    after_appear = enqueue[
        enqueue.index("let rawIdentifier = currentDocumentIdentifier()") :
    ]
    assert after_appear.index("resolveEffectiveDocumentIdentifier(") < after_appear.index(
        "QueuedDocumentSnapshot("
    )
    assert after_appear.index("QueuedDocumentSnapshot(") < after_appear.index(
        "inputQueue.enqueue("
    )
    assert "updateInputDocument(documentIdentifier)" in after_appear

    shown = swift_function(source, "  override func viewDidAppear(")
    assert (
        shown.index("let documentIdentifier = currentDocumentIdentifier()")
        < shown.index("inputQueue.bindAppearingDocument(")
        < shown.index("replayQueuedInputEvents(for:")
    )
    replay = swift_function(source, "  private func replayQueuedInputEvents(")
    assert "inputQueue.didAppear(" in replay
    assert "inputQueue.resolve(" in replay
    assert "currentDocumentSnapshot()" in replay
    assert "applyQueuedResolution(resolution)" in replay
    assert "inputLayerSnapshot" not in replay

    for name, signal in (
        ("selectionWillChange", ".selectionWillChange"),
        ("selectionDidChange", ".selectionDidChange"),
        ("textWillChange", ".textWillChange"),
        ("textDidChange", ".textDidChange"),
    ):
        callback = swift_function(source, f"  override func {name}(")
        assert f"handleHostChangeSignal({signal})" in callback


def test_replay_drains_once_and_dispatches_the_original_key_in_order() -> None:
    source = without_comments(controller())
    apply = swift_function(source, "  private func applyQueuedResolution(")
    assert (
        apply.index("case .replay(let replay):")
        < apply.index("focusInputContext(replay.documentIdentifier)")
        < apply.index("Fcitx.resetInput(program, replay.documentIdentifier)")
        < apply.index("for event in replay.events")
    )
    assert "key, code, modifiers, documentSnapshot: state," in apply
    assert "expectedDocumentIdentifier: replay.documentIdentifier)" in apply
    assert (
        "Fcitx.forwardQueuedKey(program, replay.documentIdentifier, key, code)" in apply
    )
    assert "return (replay.events.count, 0)" in apply

    callback = swift_function(source, "  public func isCurrentDocument(")
    assert (
        callback.index("guard isCurrentProgram(program), !documentIdentifier.isEmpty")
        < callback.index(
            "let currentIdentifier = resolveEffectiveDocumentIdentifier(allowLocalMint: false)"
        )
        < callback.index("documentIdentifier != currentIdentifier")
        < callback.index('logLatency("host_callback_document_changed")')
        < callback.index("return currentIdentifier == documentIdentifier")
    )


def test_visible_notifications_retry_pending_keys() -> None:
    source = without_comments(controller())
    assert "invalidateQueuedDocument" not in source
    for name in ("selectionDidChange", "textDidChange"):
        callback = swift_function(source, f"  override func {name}(")
        assert callback.index("acceptsFcitxCommands") < callback.index(
            "updateInputDocument(currentDocumentIdentifier())"
        )
    poll = swift_function(source, "  private func startDocumentPolling(")
    assert "self.updateInputDocument(currentDocumentState.identifier)" in poll
    update = swift_function(source, "  private func updateInputDocument(")
    assert update.index("refreshInputTraits(for: effectiveIdentifier)") < update.index(
        "replayQueuedInputEvents(for: effectiveIdentifier)"
    )


def test_first_frame_is_neutral_even_after_a_numeric_field() -> None:
    source = without_comments(controller())
    first = swift_function(source, "  private func applyNeutralInputTraits(")
    assert "verifiedInputTraits = nil" in first
    assert "traitsDocumentIdentifier = nil" in first
    assert "vm.setDisplayMode(.initial, resetReturnMode: true)" in first
    assert "vm.setNeutralReturnKey()" in first
    assert "readInputTraits(" not in first
    assert "vm.setInputLayoutShown(true)" in first
    appear = swift_function(source, "  override func viewWillAppear(")
    assert appear.index("applyNeutralInputTraits()") < appear.index(
        "installHostingController()"
    )

    refresh = swift_function(source, "  private func refreshInputTraits(")
    assert (
        refresh.index("transaction.disablesAnimations = true")
        < refresh.index("withTransaction(transaction)")
        < refresh.index("vm.setDisplayMode(")
        < refresh.index("vm.setReturnKeyType(")
        < refresh.index("vm.setInputLayoutShown(true)")
    )


def test_gap_log_includes_replay_and_drop_counts() -> None:
    shown = swift_function(controller(), "  override func viewDidAppear(")
    assert shown.index("let now = DispatchTime.now().uptimeNanoseconds") < shown.index(
        "currentDocumentIdentifier()"
    )
    assert shown.index("replayQueuedInputEvents(") < shown.index(
        "event=view_did_appear_gap_ms"
    )
    assert r"queue_replayed=\(queue.replayed) queue_dropped=\(queue.dropped)" in shown
