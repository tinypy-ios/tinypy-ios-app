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
    ) < shown.index("focusInputContext(documentIdentifier)")


def test_callbacks_check_lifecycle_before_they_read_the_host() -> None:
    source = without_comments(controller())

    for name in (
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

    reset = swift_function(source, "  public func resetInput(")
    assert reset.index("guard acceptsFcitxCommands") < reset.index(
        "currentDocumentIdentifier()"
    )
    poll = swift_function(source, "  private func startDocumentPolling(")
    assert poll.index("self.hasAppearedForCurrentAppearance") < poll.index(
        "self.currentDocumentState()"
    )
    movement = swift_function(source, "  private func scheduleForCurrentDocument(")
    callback = movement[movement.index("let execute:") :]
    assert callback.index("self.appearanceGeneration == generation") < callback.index(
        "self.currentDocumentIdentifier()"
    )


def test_pending_input_is_scoped_to_the_current_appearance() -> None:
    source = without_comments(controller())
    appear = swift_function(source, "  override func viewWillAppear(")
    disappear = swift_function(source, "  override func viewWillDisappear(")
    did_appear = swift_function(source, "  override func viewDidAppear(")
    assert appear.index("appearanceGeneration &+= 1") < appear.index(
        "isAwaitingAppearance = true"
    )
    assert disappear.index("appearanceGeneration &+= 1") < disappear.index(
        "discardQueuedInputEvents()"
    )
    assert "isAwaitingAppearance = false" in disappear
    assert did_appear.index(
        "guard isAwaitingAppearance else { return }"
    ) < did_appear.index("currentDocumentIdentifier()")
    assert did_appear.index("isAwaitingAppearance = false") < did_appear.index(
        "replayQueuedInputEvents("
    )

    drop = swift_function(source, "  private func discardQueuedInputEvents(")
    assert drop.index("queuedInputEvents.count") < drop.index(
        "queuedInputEvents.removeAll()"
    )
    assert "event=appearance_cancelled queue_dropped=" in drop


def test_replay_filters_snapshot_and_drains_before_key_dispatch() -> None:
    source = without_comments(controller())
    enqueue = swift_function(source, "  private func enqueueInputEvent(")
    assert enqueue.index("guard isAwaitingAppearance") < enqueue.index(
        "queuedInputEvents.append("
    )
    assert "generation: appearanceGeneration" in enqueue
    assert "documentIdentifier: queuedDocumentIdentifier" in enqueue
    assert "layer: vm.inputLayerSnapshot" in enqueue

    replay = swift_function(source, "  private func replayQueuedInputEvents(")
    clear = replay.index("queuedInputEvents.removeAll()")
    loop = replay.index("for event in events")
    dispatch = replay.index("switch event.action")
    assert replay.index("let events = queuedInputEvents") < clear < loop < dispatch
    for condition in (
        "acceptsFcitxCommands",
        "event.generation == appearanceGeneration",
        "event.documentIdentifier == documentIdentifier",
        "event.layer == vm.inputLayerSnapshot",
    ):
        assert loop < replay.index(condition) < dispatch, condition
    assert "queuedDocumentIdentifier == documentIdentifier" in replay
    assert "submitKey(key, code, modifiers, matching: documentIdentifier)" in replay
    assert replay.index(
        "guard currentDocumentIdentifier() == documentIdentifier"
    ) < replay.index("Fcitx.forwardQueuedKey(")
    assert "return (replayed, events.count - replayed)" in replay

    will_change = swift_function(source, "  override func textWillChange(")
    did_change = swift_function(source, "  override func textDidChange(")
    assert "invalidateQueuedDocument()" in will_change
    assert did_change.index("invalidateQueuedDocument()") < did_change.index(
        "hostTextBefore()"
    )
    invalidate = swift_function(source, "  private func invalidateQueuedDocument(")
    assert "isAwaitingAppearance, !queuedInputEvents.isEmpty" in invalidate
    assert "queuedDocumentIdentifier = nil" in invalidate


def test_trait_cache_is_bounded_by_document_and_first_frame_is_neutral() -> None:
    source = without_comments(controller())
    assert "private static let inputTraitsCacheCapacity = 8" in source

    cache = swift_function(source, "  private func cacheInputTraits(")
    assert cache.index("guard !documentIdentifier.isEmpty") < cache.index(
        "Self.recentInputTraits.insert("
    )
    assert "$0.documentIdentifier == documentIdentifier" in cache
    assert cache.index("count > Self.inputTraitsCacheCapacity") < cache.index(
        "Self.recentInputTraits.removeLast()"
    )
    lookup = swift_function(source, "  private func cachedInputTraits(")
    assert "$0.documentIdentifier == documentIdentifier" in lookup
    assert lookup.index("remove(at: index)") < lookup.index("insert(entry, at: 0)")

    first = swift_function(source, "  private func applyCachedInputTraits(")
    assert "lastDocumentIdentifier.flatMap" in first
    assert "vm.setNeutralReturnKey()" in first
    assert "vm.setReturnKeyType(" not in first
    assert "readInputTraits(" not in first
    assert "vm.setInputLayoutShown(true)" in first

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
