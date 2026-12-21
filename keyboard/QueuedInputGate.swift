// Decision table for input events tapped before viewDidAppear, in a field whose identifier the
// host does not give, or while an earlier queued replay is still in flight:
// - After viewDidAppear with an empty queue and no blocking replay, direct inserts execute
//   synchronously in the field on screen regardless of documentIdentifier.
// - Direct inserts queue only to stay behind earlier queued or in-flight replayed keys.
// - Every queued press is bound to the identifier read when it was pressed (.owned): a batch
//   pressed in B is delivered only while the host still reports B, even if B's text changed.
// - Without an identifier nothing is queued: a press cannot be told from one meant for the next
//   field, so it acts at once on the field on screen or is refused. Whatever still waits for the
//   field before it is dropped.
// - Keys before viewDidAppear drop.
//
// confirm runs while the gate is being modified. It may read the host and nothing else: touching
// this gate again from it breaks Swift's exclusive access and ends the keyboard process.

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
  // A record of what was sent and written. No decision reads it since batches are bound to an
  // identifier only.
  private var historyDocumentIdentifier: String?
  private var recentEarlierEvents = [QueuedInputEvent]()
  private var recentOwnContexts = [QueuedDocumentContext]()

  var hasPendingEvents: Bool { !pendingEvents.isEmpty }
  var hasInFlightReplay: Bool { inFlightReplayID != nil }

  func blocksNewInput(for documentIdentifier: String) -> Bool {
    guard let replayDocument = inFlightReplayDocument else { return false }
    return documentIdentifier.isEmpty || documentIdentifier == replayDocument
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
    case .unprovedBeforeAppear:
      return clearQueue(reason: .from(signal))
    case .owned(let boundIdentifier):
      guard let snapshot else { return nil }
      if snapshot.identifier.isEmpty { return clearQueue(reason: .unprovedOrigin) }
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
      if event.requiresProvenOwnership { return refuse(.uncertainSensitiveKey) }
      ownership = .unprovedBeforeAppear
      pendingEvents.append(event)
      return .queued(nil, false)
    case .appeared:
      guard let snapshot else { return .ignored }
      if snapshot.identifier.isEmpty {
        if pendingEvents.isEmpty, !hasInFlightReplay, event.isDirectInsert {
          return .dispatchDirectly
        }
        return refuse(event.requiresProvenOwnership ? .uncertainSensitiveKey : .unprovedOrigin)
      }
      let replayBlocks = blocksNewInput(for: snapshot.identifier)
      if pendingEvents.isEmpty, !replayBlocks,
        event.isDirectInsert || focusedDocumentIdentifier == snapshot.identifier
      {
        return .dispatchDirectly
      }
      var dropped: QueuedInputDrop?
      switch ownership {
      case .none, .unprovedBeforeAppear:
        dropped = clearQueue(reason: .unprovedOrigin)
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
    let focused = focusedDocumentIdentifier
    if snapshot.identifier.isEmpty {
      return drop(.unprovedOrigin, focus: "", focused: focused)
    }
    if blocksNewInput(for: snapshot.identifier) { return .waiting }

    switch ownership {
    case .none, .unprovedBeforeAppear:
      return drop(.unprovedOrigin, focus: snapshot.identifier, focused: focused)
    case .owned(let bound):
      if let early = checkOwned(snapshot, bound: bound, focused: focused) { return early }
      let confirmed = confirm()
      if let early = checkOwned(confirmed, bound: bound, focused: focused) { return early }
      return replayPendingEvents(for: bound, focused: focused, snapshot: nil)
    }
  }

  private mutating func checkOwned(
    _ snapshot: QueuedDocumentSnapshot,
    bound: String,
    focused: String?
  ) -> QueuedInputResolution? {
    if snapshot.identifier.isEmpty {
      return drop(.unprovedOrigin, focus: "", focused: focused)
    }
    return snapshot.identifier == bound
      ? nil : drop(.documentChanged, focus: snapshot.identifier, focused: focused)
  }

  // The press itself is dropped. A press after viewDidAppear without an identifier also ends the
  // wait of the batch before it, which belongs to another field or to no known one.
  private mutating func refuse(_ reason: QueuedInputDropReason) -> QueuedInputEnqueueOutcome {
    var count = 1
    if phase == .appeared, let waiting = clearQueue(reason: reason) { count += waiting.count }
    lastDropReason = reason
    return .queued(QueuedInputDrop(count: count, reason: reason), false)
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
}
