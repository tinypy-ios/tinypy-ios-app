// Decision table for input events tapped before viewDidAppear, while the host identifier is
// transiently missing, or while an earlier queued replay is still in flight:
// - After viewDidAppear with an empty queue and no blocking replay, direct inserts execute
//   synchronously in the field on screen regardless of documentIdentifier.
// - Direct inserts queue only to stay behind earlier queued or in-flight replayed keys.
// - Known press-time identity (.owned) is proof: a batch pressed in B and delivered while the
//   host still reports B is delivered even if B's text changed in between.
// - Context comparison applies only when press-time identity was missing (.anchoredToFocused or
//   .unprovedAfterAppear). Missing identity plus any doubt drops; a replayed Return/newline is
//   never sent from an uncertain field; keys before viewDidAppear drop.

enum QueuedInputEvent: Equatable, Sendable {
  case keyPressed(String, String, UInt32)
  case forwardKey(String, String)
  case commitCandidatesThenInsert(String, String)

  var isDirectInsert: Bool {
    if case .forwardKey = self { return true }
    return false
  }

  var requiresProvenOwnership: Bool {
    switch self {
    case .keyPressed(let key, let code, _), .forwardKey(let key, let code):
      return code == "Enter" || key.unicodeScalars.contains("\r")
        || key.unicodeScalars.contains("\n")
    case .commitCandidatesThenInsert(_, let text):
      return text.unicodeScalars.contains("\r") || text.unicodeScalars.contains("\n")
    }
  }
}

struct QueuedDocumentContext: Equatable, Sendable {
  let hasText: Bool?
  let contextBeforeInput: String?
  let selectedText: String?
  let contextAfterInput: String?

  static let empty = QueuedDocumentContext(
    hasText: nil, contextBeforeInput: nil, selectedText: nil, contextAfterInput: nil)

  var fullText: String {
    (contextBeforeInput ?? "") + (selectedText ?? "") + (contextAfterInput ?? "")
  }
}

struct QueuedDocumentSnapshot: Equatable, Sendable {
  let identifier: String
  let context: QueuedDocumentContext
}

enum QueuedHostChangeSignal: String, Equatable, Sendable {
  case textWillChange = "host_text_will_change"
  case textDidChange = "host_text_did_change"
  case selectionWillChange = "host_selection_will_change"
  case selectionDidChange = "host_selection_did_change"
}

enum QueuedInputDropReason: String, Equatable, Sendable {
  case appearanceRestarted = "appearance_restarted"
  case appearanceEnded = "appearance_ended"
  case configSync = "config_sync"
  case fullAccessProbe = "full_access_probe"
  case unprovedOrigin = "unproved_origin"
  case uncertainSensitiveKey = "uncertain_sensitive_key"
  case documentChanged = "document_changed"
  case documentContextChanged = "document_context_changed"
  case hostTextWillChange = "host_text_will_change"
  case hostTextDidChange = "host_text_did_change"
  case hostSelectionWillChange = "host_selection_will_change"
  case hostSelectionDidChange = "host_selection_did_change"

  static func from(_ signal: QueuedHostChangeSignal) -> QueuedInputDropReason {
    switch signal {
    case .textWillChange: return .hostTextWillChange
    case .textDidChange: return .hostTextDidChange
    case .selectionWillChange: return .hostSelectionWillChange
    case .selectionDidChange: return .hostSelectionDidChange
    }
  }
}

struct QueuedInputDrop: Equatable, Sendable {
  let count: Int
  let reason: QueuedInputDropReason
}

struct QueuedInputReplay: Equatable, Sendable {
  let documentIdentifier: String
  let events: [QueuedInputEvent]
  let needsFocus: Bool
  let snapshot: QueuedDocumentSnapshot?
}

enum QueuedInputEnqueueOutcome: Equatable, Sendable {
  case ignored
  case dispatchDirectly
  case queued(QueuedInputDrop?, Bool)
}

enum QueuedInputResolution: Equatable, Sendable {
  case noAction
  case waiting
  case focusOnly(String)
  case dropped(QueuedInputDrop)
  case droppedAndFocus(QueuedInputDrop, String)
  case replay(QueuedInputReplay)
}

struct QueuedInputGate: Equatable, Sendable {
  enum Phase: Equatable, Sendable {
    case inactive
    case awaitingAppearance
    case appeared
  }

  enum Ownership: Equatable, Sendable {
    case none
    case unprovedBeforeAppear
    case unprovedAfterAppear(QueuedDocumentContext)
    case anchoredToFocused(String, QueuedDocumentContext)
    case owned(String)
  }

  private static let maxHistoryCount = 16

  private(set) var phase: Phase = .inactive
  private(set) var activeGeneration: UInt64 = 0
  private(set) var pendingEvents = [QueuedInputEvent]()
  private(set) var ownership: Ownership = .none
  private(set) var lastDropReason: QueuedInputDropReason?
  private(set) var inFlightReplayID: UInt64?
  private(set) var inFlightReplayDocument: String?
  private var nextReplayID: UInt64 = 0
  private var appearingSnapshot: QueuedDocumentSnapshot?
  private var historyDocumentIdentifier: String?
  private var recentEarlierEvents = [QueuedInputEvent]()
  private var recentOwnContexts = [QueuedDocumentContext]()

  var hasPendingEvents: Bool { !pendingEvents.isEmpty }
  var hasInFlightReplay: Bool { inFlightReplayID != nil }

  func blocksNewInput(for documentIdentifier: String) -> Bool {
    guard let replayDocument = inFlightReplayDocument else { return false }
    return documentIdentifier.isEmpty || documentIdentifier == replayDocument
  }

  func needsContext(for documentIdentifier: String) -> Bool {
    if documentIdentifier.isEmpty { return true }
    if case .anchoredToFocused(let expected, _) = ownership {
      return documentIdentifier == expected
    }
    return false
  }

  func allowsSensitiveAction(for documentIdentifier: String) -> Bool {
    guard phase == .appeared, !documentIdentifier.isEmpty, pendingEvents.isEmpty,
      !blocksNewInput(for: documentIdentifier)
    else { return false }
    if case .none = ownership { return true }
    return false
  }

  func allowsVoiceAction(for documentIdentifier: String) -> Bool {
    allowsSensitiveAction(for: documentIdentifier)
  }

  mutating func beginReplay(for documentIdentifier: String) -> UInt64 {
    nextReplayID &+= 1
    inFlightReplayID = nextReplayID
    inFlightReplayDocument = documentIdentifier
    return nextReplayID
  }

  @discardableResult
  mutating func finishReplay(_ replayID: UInt64) -> Bool {
    guard inFlightReplayID == replayID else { return false }
    inFlightReplayID = nil
    inFlightReplayDocument = nil
    return true
  }

  mutating func noteDispatchedEvent(documentIdentifier: String, event: QueuedInputEvent) {
    guard !documentIdentifier.isEmpty else { return }
    selectHistoryDocument(documentIdentifier)
    recentEarlierEvents.append(event)
    if recentEarlierEvents.count > Self.maxHistoryCount {
      recentEarlierEvents.removeFirst(recentEarlierEvents.count - Self.maxHistoryCount)
    }
  }

  mutating func noteOwnDocumentContext(_ snapshot: QueuedDocumentSnapshot) {
    guard !snapshot.identifier.isEmpty else { return }
    selectHistoryDocument(snapshot.identifier)
    recentOwnContexts.append(snapshot.context)
    if recentOwnContexts.count > Self.maxHistoryCount {
      recentOwnContexts.removeFirst(recentOwnContexts.count - Self.maxHistoryCount)
    }
  }

  mutating func willAppear(generation: UInt64) -> QueuedInputDrop? {
    lastDropReason = nil
    let dropped = clearQueue(reason: .appearanceRestarted)
    activeGeneration = generation
    phase = .awaitingAppearance
    resetAppearanceState()
    return dropped
  }

  mutating func willDisappear(generation: UInt64) -> QueuedInputDrop? {
    let dropped = clearQueue(reason: .appearanceEnded)
    activeGeneration = generation
    phase = .inactive
    resetAppearanceState()
    return dropped
  }

  mutating func discard(reason: QueuedInputDropReason) -> QueuedInputDrop? {
    clearQueue(reason: reason)
  }

  mutating func noteHostChange(
    _ signal: QueuedHostChangeSignal,
    snapshot: QueuedDocumentSnapshot? = nil
  ) -> QueuedInputDrop? {
    guard !pendingEvents.isEmpty else { return nil }
    switch ownership {
    case .none:
      return nil
    case .unprovedBeforeAppear, .unprovedAfterAppear:
      return clearQueue(reason: .from(signal))
    case .anchoredToFocused(let expected, let anchorContext):
      guard let snapshot else { return clearQueue(reason: .from(signal)) }
      let consistent = isContextConsistent(
        for: expected, from: anchorContext, to: snapshot.context)
      if snapshot.identifier.isEmpty {
        return consistent ? nil : clearQueue(reason: .documentContextChanged)
      }
      if snapshot.identifier != expected { return clearQueue(reason: .documentChanged) }
      guard consistent else { return clearQueue(reason: .from(signal)) }
      ownership = .anchoredToFocused(expected, snapshot.context)
      return nil
    case .owned(let boundIdentifier):
      guard let snapshot, !snapshot.identifier.isEmpty else { return nil }
      return snapshot.identifier == boundIdentifier ? nil : clearQueue(reason: .documentChanged)
    }
  }

  mutating func bindAppearingDocument(generation: UInt64, snapshot: QueuedDocumentSnapshot) {
    guard phase == .awaitingAppearance, generation == activeGeneration else { return }
    appearingSnapshot = snapshot
  }

  mutating func didAppear(
    generation: UInt64,
    acceptsInput: Bool,
    isProbe: Bool,
    snapshot: QueuedDocumentSnapshot? = nil,
    focusedDocumentIdentifier: String?,
    confirm: () -> QueuedDocumentSnapshot
  ) -> QueuedInputResolution {
    guard phase == .awaitingAppearance, generation == activeGeneration else { return .noAction }
    let resolved =
      snapshot ?? appearingSnapshot ?? QueuedDocumentSnapshot(identifier: "", context: .empty)
    appearingSnapshot = nil
    if isProbe || !acceptsInput {
      phase = isProbe && acceptsInput ? .appeared : .inactive
      let reason: QueuedInputDropReason = isProbe ? .fullAccessProbe : .configSync
      return clearQueue(reason: reason).map { .dropped($0) } ?? .noAction
    }
    phase = .appeared
    if pendingEvents.isEmpty {
      guard !resolved.identifier.isEmpty else { return .waiting }
      return focusedDocumentIdentifier == resolved.identifier
        ? .noAction : .focusOnly(resolved.identifier)
    }
    return resolve(
      snapshot: resolved, focusedDocumentIdentifier: focusedDocumentIdentifier, confirm: confirm)
  }

  mutating func enqueue(
    _ event: QueuedInputEvent,
    snapshot: QueuedDocumentSnapshot?,
    focusedDocumentIdentifier: String?
  ) -> QueuedInputEnqueueOutcome {
    switch phase {
    case .inactive:
      return .ignored
    case .awaitingAppearance:
      if event.requiresProvenOwnership { return rejectSensitiveKey() }
      ownership = .unprovedBeforeAppear
      pendingEvents.append(event)
      return .queued(nil, false)
    case .appeared:
      guard let snapshot else { return .ignored }
      let replayBlocks = blocksNewInput(for: snapshot.identifier)
      if pendingEvents.isEmpty {
        if !replayBlocks {
          if event.isDirectInsert { return .dispatchDirectly }
          if focusedDocumentIdentifier == snapshot.identifier, !snapshot.identifier.isEmpty {
            return .dispatchDirectly
          }
        }
        if snapshot.identifier.isEmpty {
          if event.requiresProvenOwnership { return rejectSensitiveKey() }
          if let anchor = inFlightReplayDocument ?? focusedDocumentIdentifier, !anchor.isEmpty {
            ownership = .anchoredToFocused(anchor, snapshot.context)
          } else {
            ownership = .unprovedAfterAppear(snapshot.context)
          }
          pendingEvents.append(event)
          return .queued(nil, false)
        }
        ownership = .owned(snapshot.identifier)
        pendingEvents.append(event)
        return .queued(nil, !replayBlocks)
      }

      if snapshot.identifier.isEmpty {
        if event.requiresProvenOwnership { return rejectSensitiveKey() }
        var dropped: QueuedInputDrop?
        switch ownership {
        case .none, .unprovedBeforeAppear:
          break
        case .unprovedAfterAppear(let anchor):
          if snapshot.context != anchor {
            dropped = clearQueue(reason: .documentContextChanged)
            ownership = .unprovedAfterAppear(snapshot.context)
          }
        case .anchoredToFocused(let expected, let anchor):
          if !isContextConsistent(for: expected, from: anchor, to: snapshot.context) {
            dropped = clearQueue(reason: .documentContextChanged)
            ownership = .anchoredToFocused(expected, snapshot.context)
          }
        case .owned(let target):
          ownership = .anchoredToFocused(target, snapshot.context)
        }
        pendingEvents.append(event)
        return .queued(dropped, false)
      }

      var dropped: QueuedInputDrop?
      switch ownership {
      case .none, .unprovedBeforeAppear, .unprovedAfterAppear:
        dropped = clearQueue(reason: .unprovedOrigin)
      case .anchoredToFocused(let expected, let anchor):
        if snapshot.identifier != expected {
          dropped = clearQueue(reason: .documentChanged)
        } else if !isContextConsistent(for: expected, from: anchor, to: snapshot.context) {
          dropped = clearQueue(reason: .documentContextChanged)
        }
      case .owned(let target):
        if snapshot.identifier != target {
          dropped = clearQueue(reason: .documentChanged)
        }
      }
      ownership = .owned(snapshot.identifier)
      pendingEvents.append(event)
      return .queued(dropped, !replayBlocks)
    }
  }

  mutating func resolve(
    snapshot: QueuedDocumentSnapshot,
    focusedDocumentIdentifier: String?,
    confirm: () -> QueuedDocumentSnapshot
  ) -> QueuedInputResolution {
    guard phase == .appeared else { return .noAction }
    if pendingEvents.isEmpty {
      ownership = .none
      guard !snapshot.identifier.isEmpty, focusedDocumentIdentifier == nil else { return .noAction }
      return .focusOnly(snapshot.identifier)
    }
    if blocksNewInput(for: snapshot.identifier) { return .waiting }

    let focused = focusedDocumentIdentifier
    switch ownership {
    case .none, .unprovedBeforeAppear:
      return drop(.unprovedOrigin, focus: snapshot.identifier, focused: focused)
    case .unprovedAfterAppear(let savedContext):
      if snapshot.identifier.isEmpty {
        return snapshot.context == savedContext
          ? .waiting : drop(.documentContextChanged, focus: "", focused: focused)
      }
      return drop(.unprovedOrigin, focus: snapshot.identifier, focused: focused)
    case .anchoredToFocused(let expected, let savedContext):
      if let early = checkAnchored(
        snapshot, expected: expected, anchor: savedContext, focused: focused)
      {
        return early
      }
      guard !pendingEvents.contains(where: { $0.requiresProvenOwnership }) else {
        return drop(.uncertainSensitiveKey, focus: snapshot.identifier, focused: focused)
      }
      let confirmed = confirm()
      if let early = checkAnchored(
        confirmed, expected: expected, anchor: snapshot.context, focused: focused)
      {
        return early
      }
      return replayPendingEvents(for: expected, focused: focused, snapshot: confirmed)
    case .owned(let bound):
      if let early = checkOwned(snapshot, bound: bound, focused: focused) { return early }
      let confirmed = confirm()
      if let early = checkOwned(confirmed, bound: bound, focused: focused) { return early }
      return replayPendingEvents(for: bound, focused: focused, snapshot: nil)
    }
  }

  private mutating func checkAnchored(
    _ snapshot: QueuedDocumentSnapshot,
    expected: String,
    anchor: QueuedDocumentContext,
    focused: String?
  ) -> QueuedInputResolution? {
    let id = snapshot.identifier
    let consistent = isContextConsistent(for: expected, from: anchor, to: snapshot.context)
    if id.isEmpty {
      return consistent ? .waiting : drop(.documentContextChanged, focus: "", focused: focused)
    }
    guard id == expected else { return drop(.documentChanged, focus: id, focused: focused) }
    return consistent ? nil : drop(.documentContextChanged, focus: id, focused: focused)
  }

  private mutating func checkOwned(
    _ snapshot: QueuedDocumentSnapshot,
    bound: String,
    focused: String?
  ) -> QueuedInputResolution? {
    if snapshot.identifier.isEmpty { return .waiting }
    return snapshot.identifier == bound
      ? nil : drop(.documentChanged, focus: snapshot.identifier, focused: focused)
  }

  private mutating func rejectSensitiveKey() -> QueuedInputEnqueueOutcome {
    lastDropReason = .uncertainSensitiveKey
    return .queued(QueuedInputDrop(count: 1, reason: .uncertainSensitiveKey), false)
  }

  private mutating func replayPendingEvents(
    for target: String,
    focused: String?,
    snapshot: QueuedDocumentSnapshot?
  ) -> QueuedInputResolution {
    let events = pendingEvents
    pendingEvents.removeAll()
    ownership = .none
    return .replay(
      QueuedInputReplay(
        documentIdentifier: target,
        events: events,
        needsFocus: focused != target,
        snapshot: snapshot))
  }

  private mutating func drop(
    _ reason: QueuedInputDropReason,
    focus: String,
    focused: String?
  ) -> QueuedInputResolution {
    let shouldFocus = !focus.isEmpty && focused != focus
    guard let dropped = clearQueue(reason: reason) else {
      return shouldFocus ? .focusOnly(focus) : .noAction
    }
    return shouldFocus ? .droppedAndFocus(dropped, focus) : .dropped(dropped)
  }

  private mutating func clearQueue(reason: QueuedInputDropReason) -> QueuedInputDrop? {
    let count = pendingEvents.count
    pendingEvents.removeAll()
    ownership = .none
    guard count > 0 else { return nil }
    lastDropReason = reason
    return QueuedInputDrop(count: count, reason: reason)
  }

  private mutating func selectHistoryDocument(_ documentIdentifier: String) {
    guard historyDocumentIdentifier != documentIdentifier else { return }
    historyDocumentIdentifier = documentIdentifier
    recentEarlierEvents.removeAll()
    recentOwnContexts.removeAll()
  }

  private mutating func resetAppearanceState() {
    inFlightReplayID = nil
    inFlightReplayDocument = nil
    appearingSnapshot = nil
    historyDocumentIdentifier = nil
    recentEarlierEvents.removeAll()
    recentOwnContexts.removeAll()
  }

  private func isContextConsistent(
    for documentIdentifier: String,
    from anchor: QueuedDocumentContext,
    to current: QueuedDocumentContext
  ) -> Bool {
    if current == anchor { return true }
    if current.fullText == anchor.fullText {
      if let anchorHasText = anchor.hasText, let currentHasText = current.hasText,
        anchorHasText != currentHasText, currentHasText != !current.fullText.isEmpty
      {
        return false
      }
      return true
    }
    guard historyDocumentIdentifier == documentIdentifier else { return false }
    if recentOwnContexts.contains(where: { recorded in
      recorded == current
        || (recorded.fullText == current.fullText
          && (recorded.hasText == nil || current.hasText == nil
            || recorded.hasText == current.hasText))
    }) {
      return true
    }
    return matchesEarlierEvents(from: anchor, to: current)
  }

  private func matchesEarlierEvents(
    from anchor: QueuedDocumentContext,
    to current: QueuedDocumentContext
  ) -> Bool {
    guard !recentEarlierEvents.isEmpty else { return false }
    let targetFull = current.fullText
    if let currentHasText = current.hasText, currentHasText != !targetFull.isEmpty { return false }
    let targetAfter = current.contextAfterInput ?? ""
    for start in 0..<recentEarlierEvents.count {
      var before = anchor.contextBeforeInput ?? ""
      var selected = anchor.selectedText ?? ""
      let after = anchor.contextAfterInput ?? ""
      for index in start..<recentEarlierEvents.count {
        switch recentEarlierEvents[index] {
        case .keyPressed(let key, let code, _), .forwardKey(let key, let code):
          if code == "Backspace" {
            if !selected.isEmpty {
              selected = ""
            } else if !before.isEmpty {
              before.removeLast()
            }
          } else if code == "Enter" || key == "\r" || key == "\n" {
            before += "\n"
            selected = ""
          } else if !key.isEmpty {
            before += key
            selected = ""
          }
        case .commitCandidatesThenInsert(_, let text) where !text.isEmpty:
          before += text
          selected = ""
        case .commitCandidatesThenInsert:
          break
        }
        if (before + selected + after) == targetFull, after == targetAfter { return true }
      }
    }
    return false
  }
}
