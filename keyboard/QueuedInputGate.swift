// Decision table for input events tapped before viewDidAppear, while the host identifier is
// transiently missing, or while an earlier queued replay is still in flight:
// - After viewDidAppear with an empty queue and no blocking replay, direct inserts execute
//   synchronously in the field on screen regardless of documentIdentifier.
// - Direct inserts queue only to stay behind earlier queued or in-flight replayed keys.
// - Known press-time identity (.owned) is proof: a batch pressed in B and delivered while the
//   host still reports B is delivered even if B's text changed in between.
// - An unidentified field never inherits a previously focused real document. It gets a local
//   identity valid for this appearance until the next external host-change signal or return to an
//   earlier real identifier. If a brand-new real identifier arrives with no host-change signal in
//   between, that local identity adopts it for the same field. Any press whose owner is uncertain
//   drops and is never replayed elsewhere.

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
    case owned(String)
  }

  static let localIdentityPrefix = "tinypy-local:"

  static func isLocalIdentifier(_ identifier: String) -> Bool {
    identifier.hasPrefix(localIdentityPrefix)
  }

  private static let maxHistoryCount = 16

  private(set) var phase: Phase = .inactive
  private(set) var activeGeneration: UInt64 = 0
  private(set) var pendingEvents = [QueuedInputEvent]()
  private(set) var ownership: Ownership = .none
  private(set) var lastDropReason: QueuedInputDropReason?
  private(set) var inFlightReplayID: UInt64?
  private(set) var inFlightReplayDocument: String?
  private(set) var activeLocalIdentifier: String?
  private var activeLocalFullText: String?
  private var localIdentitySequence: UInt64 = 0
  private var seenRealIdentifiers = Set<String>()
  private var adoptedLocalByReal = [String: String]()
  private var pendingLocalEditEchoText: String?
  private var nextReplayID: UInt64 = 0
  private var appearingSnapshot: QueuedDocumentSnapshot?
  private var historyDocumentIdentifier: String?
  private var recentEarlierEvents = [QueuedInputEvent]()
  private var recentOwnContexts = [QueuedDocumentContext]()

  var hasPendingEvents: Bool { !pendingEvents.isEmpty }
  var hasInFlightReplay: Bool { inFlightReplayID != nil }

  func canonicalIdentifier(for identifier: String) -> String {
    if identifier.isEmpty {
      return activeLocalIdentifier ?? ""
    }
    if Self.isLocalIdentifier(identifier) {
      return identifier
    }
    return adoptedLocalByReal[identifier] ?? identifier
  }

  mutating func resolveDocumentIdentifier(
    for hostIdentifier: String,
    context: QueuedDocumentContext? = nil,
    allowLocalMint: Bool = false
  ) -> String {
    if hostIdentifier.isEmpty {
      if let active = activeLocalIdentifier {
        if let context, let expected = activeLocalFullText, context.fullText != expected {
          endLocalIdentity()
        } else {
          return active
        }
      }
      guard allowLocalMint, phase == .appeared else { return "" }
      localIdentitySequence &+= 1
      let local = "\(Self.localIdentityPrefix)\(activeGeneration):\(localIdentitySequence)"
      activeLocalIdentifier = local
      activeLocalFullText = context?.fullText
      pendingLocalEditEchoText = nil
      return local
    }
    if Self.isLocalIdentifier(hostIdentifier) {
      if hostIdentifier == activeLocalIdentifier
        || adoptedLocalByReal.values.contains(hostIdentifier)
      {
        return hostIdentifier
      }
      return ""
    }
    if let adopted = adoptedLocalByReal[hostIdentifier] {
      endLocalIdentity()
      return adopted
    }
    if let active = activeLocalIdentifier {
      let expected = activeLocalFullText
      endLocalIdentity()
      let contextConsistent =
        expected == nil || context == nil || context?.fullText == expected
      if !seenRealIdentifiers.contains(hostIdentifier), contextConsistent {
        seenRealIdentifiers.insert(hostIdentifier)
        adoptedLocalByReal[hostIdentifier] = active
        return active
      }
      seenRealIdentifiers.insert(hostIdentifier)
      return hostIdentifier
    }
    seenRealIdentifiers.insert(hostIdentifier)
    return hostIdentifier
  }

  mutating func endLocalIdentity() {
    activeLocalIdentifier = nil
    activeLocalFullText = nil
    pendingLocalEditEchoText = nil
  }

  mutating func noteOwnLocalEdit(documentIdentifier: String, fullText: String) {
    guard Self.isLocalIdentifier(documentIdentifier),
      activeLocalIdentifier == documentIdentifier
    else { return }
    activeLocalFullText = fullText
    pendingLocalEditEchoText = fullText.isEmpty ? nil : fullText
  }

  func blocksNewInput(for documentIdentifier: String) -> Bool {
    guard let replayDocument = inFlightReplayDocument else { return false }
    let canonical = canonicalIdentifier(for: documentIdentifier)
    return canonical.isEmpty || canonical == replayDocument
  }

  func needsContext(for documentIdentifier: String) -> Bool {
    documentIdentifier.isEmpty
  }

  func allowsSensitiveAction(for documentIdentifier: String) -> Bool {
    guard phase == .appeared, !documentIdentifier.isEmpty,
      !Self.isLocalIdentifier(documentIdentifier), pendingEvents.isEmpty,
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
    if let activeLocal = activeLocalIdentifier {
      let isOwnEcho =
        snapshot?.identifier.isEmpty == true
        && pendingLocalEditEchoText != nil
        && snapshot?.context.fullText == pendingLocalEditEchoText
      if isOwnEcho {
        return nil
      }
      endLocalIdentity()
      guard !pendingEvents.isEmpty else { return nil }
      if case .owned(let boundIdentifier) = ownership, boundIdentifier == activeLocal {
        if let snapshot, !snapshot.identifier.isEmpty {
          return clearQueue(reason: .documentChanged)
        }
        return clearQueue(reason: .from(signal))
      }
    }
    guard !pendingEvents.isEmpty else { return nil }
    switch ownership {
    case .none:
      return nil
    case .unprovedBeforeAppear, .unprovedAfterAppear:
      return clearQueue(reason: .from(signal))
    case .owned(let boundIdentifier):
      guard let snapshot, !snapshot.identifier.isEmpty else {
        if Self.isLocalIdentifier(boundIdentifier) {
          return clearQueue(reason: .from(signal))
        }
        return nil
      }
      let canonical = canonicalIdentifier(for: snapshot.identifier)
      return canonical == boundIdentifier ? nil : clearQueue(reason: .documentChanged)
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
    if !resolved.identifier.isEmpty, !Self.isLocalIdentifier(resolved.identifier) {
      seenRealIdentifiers.insert(resolved.identifier)
    }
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
          ownership = .unprovedAfterAppear(snapshot.context)
          pendingEvents.append(event)
          return .queued(nil, false)
        }
        if Self.isLocalIdentifier(snapshot.identifier), replayBlocks,
          event.requiresProvenOwnership
        {
          return rejectSensitiveKey()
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
        case .owned:
          dropped = clearQueue(reason: .unprovedOrigin)
          ownership = .unprovedAfterAppear(snapshot.context)
        }
        pendingEvents.append(event)
        return .queued(dropped, false)
      }

      if Self.isLocalIdentifier(snapshot.identifier), event.requiresProvenOwnership {
        return rejectSensitiveKey()
      }
      var dropped: QueuedInputDrop?
      switch ownership {
      case .none, .unprovedBeforeAppear, .unprovedAfterAppear:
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
      if Self.isLocalIdentifier(bound) {
        return drop(.unprovedOrigin, focus: "", focused: focused)
      }
      return .waiting
    }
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
    activeLocalIdentifier = nil
    activeLocalFullText = nil
    seenRealIdentifiers.removeAll()
    adoptedLocalByReal.removeAll()
    pendingLocalEditEchoText = nil
    appearingSnapshot = nil
    historyDocumentIdentifier = nil
    recentEarlierEvents.removeAll()
    recentOwnContexts.removeAll()
  }
}
