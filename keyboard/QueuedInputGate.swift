// Explicit decision table for input events tapped while the host field is opening or
// temporarily unidentified. A key is delivered only when its originating field is proved:
// - When the host gives a nonempty documentIdentifier at press time (before or after
//   viewDidAppear), the batch binds to that exact identifier and replays only if delivery
//   double-confirms the same identifier with consistent context.
// - When press-time identity is missing during a transient empty identifier in an already-focused
//   field, ordinary keys replay only if that same focused identifier returns with consistent text
//   and no field switch occurred; Return/Send/Go and newline-bearing inserts are never replayed
//   when ownership is uncertain.
// - When no field identity was ever established (including keys tapped before viewDidAppear
//   without a press-time snapshot, where reading textDocumentProxy is unsafe), the batch is
//   dropped and logged rather than risking delivery into another field.

enum QueuedInputEvent: Equatable, Sendable {
  case keyPressed(String, String, UInt32)
  case forwardKey(String, String)

  var requiresProvenOwnership: Bool {
    switch self {
    case .keyPressed(let key, let code, _), .forwardKey(let key, let code):
      return code == "Enter" || key.unicodeScalars.contains("\r")
        || key.unicodeScalars.contains("\n")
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
    case .textWillChange:
      return .hostTextWillChange
    case .textDidChange:
      return .hostTextDidChange
    case .selectionWillChange:
      return .hostSelectionWillChange
    case .selectionDidChange:
      return .hostSelectionDidChange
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
  let snapshot: QueuedDocumentSnapshot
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
    case owned(String, QueuedDocumentContext)
  }

  private static let maxHistoryCount = 16

  private(set) var phase: Phase = .inactive
  private(set) var activeGeneration: UInt64 = 0
  private(set) var pendingEvents = [QueuedInputEvent]()
  private(set) var ownership: Ownership = .none
  private(set) var lastDropReason: QueuedInputDropReason?
  private var appearingSnapshot: QueuedDocumentSnapshot?
  private var historyDocumentIdentifier: String?
  private var recentEarlierEvents = [QueuedInputEvent]()
  private var recentOwnContexts = [QueuedDocumentContext]()

  var hasPendingEvents: Bool { !pendingEvents.isEmpty }

  func allowsSensitiveAction(for documentIdentifier: String) -> Bool {
    guard phase == .appeared, !documentIdentifier.isEmpty, pendingEvents.isEmpty else {
      return false
    }
    if case .none = ownership {
      return true
    }
    return false
  }

  func allowsVoiceAction(for documentIdentifier: String) -> Bool {
    allowsSensitiveAction(for: documentIdentifier)
  }

  mutating func noteDispatchedEvent(documentIdentifier: String, event: QueuedInputEvent) {
    guard !documentIdentifier.isEmpty else { return }
    if historyDocumentIdentifier != documentIdentifier {
      historyDocumentIdentifier = documentIdentifier
      recentEarlierEvents.removeAll()
      recentOwnContexts.removeAll()
    }
    recentEarlierEvents.append(event)
    if recentEarlierEvents.count > Self.maxHistoryCount {
      recentEarlierEvents.removeFirst(recentEarlierEvents.count - Self.maxHistoryCount)
    }
  }

  mutating func noteOwnDocumentContext(_ snapshot: QueuedDocumentSnapshot) {
    guard !snapshot.identifier.isEmpty else { return }
    if historyDocumentIdentifier != snapshot.identifier {
      historyDocumentIdentifier = snapshot.identifier
      recentEarlierEvents.removeAll()
      recentOwnContexts.removeAll()
    }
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
    appearingSnapshot = nil
    resetHistory()
    return dropped
  }

  mutating func willDisappear(generation: UInt64) -> QueuedInputDrop? {
    let dropped = clearQueue(reason: .appearanceEnded)
    activeGeneration = generation
    phase = .inactive
    appearingSnapshot = nil
    resetHistory()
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
    case .anchoredToFocused(let expectedIdentifier, let anchorContext):
      guard let snapshot else {
        return clearQueue(reason: .from(signal))
      }
      let consistent = isContextConsistent(
        for: expectedIdentifier, from: anchorContext, to: snapshot.context)
      if !snapshot.identifier.isEmpty {
        if snapshot.identifier != expectedIdentifier {
          return clearQueue(reason: .documentChanged)
        }
        if consistent {
          ownership = .anchoredToFocused(expectedIdentifier, snapshot.context)
          return nil
        }
        return clearQueue(reason: .from(signal))
      }
      if !consistent {
        return clearQueue(reason: .documentContextChanged)
      }
      return nil
    case .owned(let boundIdentifier, let anchorContext):
      guard let snapshot else { return nil }
      let consistent = isContextConsistent(
        for: boundIdentifier, from: anchorContext, to: snapshot.context)
      if !snapshot.identifier.isEmpty {
        if snapshot.identifier != boundIdentifier {
          return clearQueue(reason: .documentChanged)
        }
        if consistent {
          ownership = .owned(boundIdentifier, snapshot.context)
          return nil
        }
        return clearQueue(reason: .from(signal))
      }
      if !consistent {
        return clearQueue(reason: .documentContextChanged)
      }
      return nil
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
    guard phase == .awaitingAppearance, generation == activeGeneration else {
      return .noAction
    }
    let resolvedSnapshot =
      snapshot ?? appearingSnapshot ?? QueuedDocumentSnapshot(identifier: "", context: .empty)
    appearingSnapshot = nil
    if isProbe {
      phase = acceptsInput ? .appeared : .inactive
      if let dropped = clearQueue(reason: .fullAccessProbe) {
        return .dropped(dropped)
      }
      return .noAction
    }
    if !acceptsInput {
      phase = .inactive
      if let dropped = clearQueue(reason: .configSync) {
        return .dropped(dropped)
      }
      return .noAction
    }

    phase = .appeared
    if pendingEvents.isEmpty {
      guard !resolvedSnapshot.identifier.isEmpty else { return .waiting }
      if focusedDocumentIdentifier != resolvedSnapshot.identifier {
        return .focusOnly(resolvedSnapshot.identifier)
      }
      return .noAction
    }

    return resolve(
      snapshot: resolvedSnapshot,
      focusedDocumentIdentifier: focusedDocumentIdentifier,
      confirm: confirm)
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
      if let snapshot, !snapshot.identifier.isEmpty {
        return enqueueWithKnownIdentityBeforeAppear(event, snapshot: snapshot)
      }
      if event.requiresProvenOwnership {
        lastDropReason = .uncertainSensitiveKey
        return .queued(QueuedInputDrop(count: 1, reason: .uncertainSensitiveKey), false)
      }
      var dropped: QueuedInputDrop?
      switch ownership {
      case .none:
        ownership = .unprovedBeforeAppear
      case .unprovedBeforeAppear, .unprovedAfterAppear:
        break
      case .anchoredToFocused(let previousFocused, let anchorContext):
        if let snapshot {
          let consistent = isContextConsistent(
            for: previousFocused, from: anchorContext, to: snapshot.context)
          if !consistent {
            dropped = clearQueue(reason: .documentContextChanged)
            ownership = .anchoredToFocused(previousFocused, snapshot.context)
          }
        } else {
          dropped = clearQueue(reason: .unprovedOrigin)
          ownership = .unprovedBeforeAppear
        }
      case .owned(let target, let anchorContext):
        if let snapshot {
          let consistent = isContextConsistent(
            for: target, from: anchorContext, to: snapshot.context)
          if !consistent {
            dropped = clearQueue(reason: .documentContextChanged)
            ownership = .anchoredToFocused(target, snapshot.context)
          } else {
            ownership = .anchoredToFocused(target, anchorContext)
          }
        } else {
          dropped = clearQueue(reason: .unprovedOrigin)
          ownership = .unprovedBeforeAppear
        }
      }
      pendingEvents.append(event)
      return .queued(dropped, false)
    case .appeared:
      guard let snapshot else {
        return .ignored
      }
      if pendingEvents.isEmpty {
        if focusedDocumentIdentifier == snapshot.identifier, !snapshot.identifier.isEmpty {
          return .dispatchDirectly
        }
        if snapshot.identifier.isEmpty {
          if event.requiresProvenOwnership {
            lastDropReason = .uncertainSensitiveKey
            return .queued(QueuedInputDrop(count: 1, reason: .uncertainSensitiveKey), false)
          }
          pendingEvents.append(event)
          if let focusedDocumentIdentifier, !focusedDocumentIdentifier.isEmpty {
            ownership = .anchoredToFocused(focusedDocumentIdentifier, snapshot.context)
          } else {
            ownership = .unprovedAfterAppear(snapshot.context)
          }
          return .queued(nil, false)
        }
        pendingEvents.append(event)
        ownership = .owned(snapshot.identifier, snapshot.context)
        return .queued(nil, true)
      }

      var dropped: QueuedInputDrop?
      switch ownership {
      case .none, .unprovedBeforeAppear:
        if snapshot.identifier.isEmpty {
          if event.requiresProvenOwnership {
            lastDropReason = .uncertainSensitiveKey
            return .queued(QueuedInputDrop(count: 1, reason: .uncertainSensitiveKey), false)
          }
          pendingEvents.append(event)
          return .queued(nil, false)
        }
        dropped = clearQueue(reason: .unprovedOrigin)
        ownership = .owned(snapshot.identifier, snapshot.context)
        pendingEvents.append(event)
        return .queued(dropped, true)
      case .unprovedAfterAppear(let anchorContext):
        if snapshot.identifier.isEmpty {
          if event.requiresProvenOwnership {
            lastDropReason = .uncertainSensitiveKey
            return .queued(QueuedInputDrop(count: 1, reason: .uncertainSensitiveKey), false)
          }
          if snapshot.context != anchorContext {
            dropped = clearQueue(reason: .documentContextChanged)
            ownership = .unprovedAfterAppear(snapshot.context)
          }
          pendingEvents.append(event)
          return .queued(dropped, false)
        }
        dropped = clearQueue(reason: .unprovedOrigin)
        ownership = .owned(snapshot.identifier, snapshot.context)
        pendingEvents.append(event)
        return .queued(dropped, true)
      case .anchoredToFocused(let previousFocused, let anchorContext):
        let consistent = isContextConsistent(
          for: previousFocused, from: anchorContext, to: snapshot.context)
        if snapshot.identifier.isEmpty {
          if event.requiresProvenOwnership {
            lastDropReason = .uncertainSensitiveKey
            return .queued(QueuedInputDrop(count: 1, reason: .uncertainSensitiveKey), false)
          }
          if !consistent {
            dropped = clearQueue(reason: .documentContextChanged)
            ownership = .anchoredToFocused(previousFocused, snapshot.context)
          }
          pendingEvents.append(event)
          return .queued(dropped, false)
        }
        if snapshot.identifier != previousFocused {
          dropped = clearQueue(reason: .documentChanged)
          ownership = .owned(snapshot.identifier, snapshot.context)
        } else if !consistent {
          dropped = clearQueue(reason: .documentContextChanged)
          ownership = .owned(snapshot.identifier, snapshot.context)
        } else {
          ownership = .owned(snapshot.identifier, snapshot.context)
        }
        pendingEvents.append(event)
        return .queued(dropped, true)
      case .owned(let target, let anchorContext):
        let consistent = isContextConsistent(
          for: target, from: anchorContext, to: snapshot.context)
        if snapshot.identifier.isEmpty {
          if event.requiresProvenOwnership {
            lastDropReason = .uncertainSensitiveKey
            return .queued(QueuedInputDrop(count: 1, reason: .uncertainSensitiveKey), false)
          }
          if !consistent {
            dropped = clearQueue(reason: .documentContextChanged)
            ownership = .anchoredToFocused(target, snapshot.context)
          } else {
            ownership = .anchoredToFocused(target, anchorContext)
          }
          pendingEvents.append(event)
          return .queued(dropped, false)
        }
        if snapshot.identifier != target {
          dropped = clearQueue(reason: .documentChanged)
          ownership = .owned(snapshot.identifier, snapshot.context)
        } else if !consistent {
          dropped = clearQueue(reason: .documentContextChanged)
          ownership = .owned(snapshot.identifier, snapshot.context)
        } else {
          ownership = .owned(target, snapshot.context)
        }
        pendingEvents.append(event)
        return .queued(dropped, true)
      }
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
      guard !snapshot.identifier.isEmpty else { return .noAction }
      if focusedDocumentIdentifier == nil {
        return .focusOnly(snapshot.identifier)
      }
      return .noAction
    }

    let target: String
    let anchorContext: QueuedDocumentContext
    switch ownership {
    case .none, .unprovedBeforeAppear:
      return dropResolution(
        reason: .unprovedOrigin,
        focusCandidate: snapshot.identifier,
        focusedDocumentIdentifier: focusedDocumentIdentifier)
    case .unprovedAfterAppear(let savedContext):
      if snapshot.identifier.isEmpty {
        if snapshot.context != savedContext {
          return dropResolution(
            reason: .documentContextChanged,
            focusCandidate: "",
            focusedDocumentIdentifier: focusedDocumentIdentifier)
        }
        return .waiting
      }
      return dropResolution(
        reason: .unprovedOrigin,
        focusCandidate: snapshot.identifier,
        focusedDocumentIdentifier: focusedDocumentIdentifier)
    case .anchoredToFocused(let previousFocused, let savedContext):
      let consistent = isContextConsistent(
        for: previousFocused, from: savedContext, to: snapshot.context)
      if snapshot.identifier.isEmpty {
        if !consistent {
          return dropResolution(
            reason: .documentContextChanged,
            focusCandidate: "",
            focusedDocumentIdentifier: focusedDocumentIdentifier)
        }
        return .waiting
      }
      guard snapshot.identifier == previousFocused else {
        return dropResolution(
          reason: .documentChanged,
          focusCandidate: snapshot.identifier,
          focusedDocumentIdentifier: focusedDocumentIdentifier)
      }
      guard consistent else {
        return dropResolution(
          reason: .documentContextChanged,
          focusCandidate: snapshot.identifier,
          focusedDocumentIdentifier: focusedDocumentIdentifier)
      }
      guard !pendingEvents.contains(where: { $0.requiresProvenOwnership }) else {
        return dropResolution(
          reason: .uncertainSensitiveKey,
          focusCandidate: snapshot.identifier,
          focusedDocumentIdentifier: focusedDocumentIdentifier)
      }
      target = previousFocused
      anchorContext = snapshot.context
    case .owned(let boundIdentifier, let savedContext):
      let consistent = isContextConsistent(
        for: boundIdentifier, from: savedContext, to: snapshot.context)
      if snapshot.identifier.isEmpty {
        if !consistent {
          return dropResolution(
            reason: .documentContextChanged,
            focusCandidate: "",
            focusedDocumentIdentifier: focusedDocumentIdentifier)
        }
        return .waiting
      }
      guard snapshot.identifier == boundIdentifier else {
        return dropResolution(
          reason: .documentChanged,
          focusCandidate: snapshot.identifier,
          focusedDocumentIdentifier: focusedDocumentIdentifier)
      }
      guard consistent else {
        return dropResolution(
          reason: .documentContextChanged,
          focusCandidate: snapshot.identifier,
          focusedDocumentIdentifier: focusedDocumentIdentifier)
      }
      target = boundIdentifier
      anchorContext = snapshot.context
    }

    let confirmed = confirm()
    let confirmConsistent = isContextConsistent(
      for: target, from: anchorContext, to: confirmed.context)
    if confirmed.identifier.isEmpty {
      if !confirmConsistent {
        return dropResolution(
          reason: .documentContextChanged,
          focusCandidate: "",
          focusedDocumentIdentifier: focusedDocumentIdentifier)
      }
      return .waiting
    }
    guard confirmed.identifier == target else {
      return dropResolution(
        reason: .documentChanged,
        focusCandidate: confirmed.identifier,
        focusedDocumentIdentifier: focusedDocumentIdentifier)
    }
    guard confirmConsistent else {
      return dropResolution(
        reason: .documentContextChanged,
        focusCandidate: confirmed.identifier,
        focusedDocumentIdentifier: focusedDocumentIdentifier)
    }

    let events = pendingEvents
    pendingEvents.removeAll()
    ownership = .none
    return .replay(
      QueuedInputReplay(
        documentIdentifier: target,
        events: events,
        needsFocus: focusedDocumentIdentifier != target,
        snapshot: confirmed))
  }

  private mutating func enqueueWithKnownIdentityBeforeAppear(
    _ event: QueuedInputEvent,
    snapshot: QueuedDocumentSnapshot
  ) -> QueuedInputEnqueueOutcome {
    if pendingEvents.isEmpty {
      pendingEvents.append(event)
      ownership = .owned(snapshot.identifier, snapshot.context)
      return .queued(nil, false)
    }
    var dropped: QueuedInputDrop?
    switch ownership {
    case .none, .unprovedBeforeAppear, .unprovedAfterAppear:
      dropped = clearQueue(reason: .unprovedOrigin)
      ownership = .owned(snapshot.identifier, snapshot.context)
    case .anchoredToFocused(let previousFocused, let anchorContext):
      let consistent = isContextConsistent(
        for: previousFocused, from: anchorContext, to: snapshot.context)
      if snapshot.identifier != previousFocused {
        dropped = clearQueue(reason: .documentChanged)
      } else if !consistent {
        dropped = clearQueue(reason: .documentContextChanged)
      }
      ownership = .owned(snapshot.identifier, snapshot.context)
    case .owned(let target, let anchorContext):
      let consistent = isContextConsistent(
        for: target, from: anchorContext, to: snapshot.context)
      if snapshot.identifier != target {
        dropped = clearQueue(reason: .documentChanged)
      } else if !consistent {
        dropped = clearQueue(reason: .documentContextChanged)
      }
      ownership = .owned(snapshot.identifier, snapshot.context)
    }
    pendingEvents.append(event)
    return .queued(dropped, false)
  }

  private mutating func dropResolution(
    reason: QueuedInputDropReason,
    focusCandidate: String,
    focusedDocumentIdentifier: String?
  ) -> QueuedInputResolution {
    guard let dropped = clearQueue(reason: reason) else {
      if !focusCandidate.isEmpty, focusedDocumentIdentifier != focusCandidate {
        return .focusOnly(focusCandidate)
      }
      return .noAction
    }
    if !focusCandidate.isEmpty, focusedDocumentIdentifier != focusCandidate {
      return .droppedAndFocus(dropped, focusCandidate)
    }
    return .dropped(dropped)
  }

  private mutating func clearQueue(reason: QueuedInputDropReason) -> QueuedInputDrop? {
    let count = pendingEvents.count
    pendingEvents.removeAll()
    ownership = .none
    guard count > 0 else { return nil }
    lastDropReason = reason
    return QueuedInputDrop(count: count, reason: reason)
  }

  private mutating func resetHistory() {
    historyDocumentIdentifier = nil
    recentEarlierEvents.removeAll()
    recentOwnContexts.removeAll()
  }

  private func isContextConsistent(
    for documentIdentifier: String,
    from anchor: QueuedDocumentContext,
    to current: QueuedDocumentContext
  ) -> Bool {
    if current == anchor {
      return true
    }
    if current.fullText == anchor.fullText {
      if let anchorHasText = anchor.hasText, let currentHasText = current.hasText,
        anchorHasText != currentHasText, currentHasText != !current.fullText.isEmpty
      {
        return false
      }
      return true
    }
    guard historyDocumentIdentifier == documentIdentifier else {
      return false
    }
    for recorded in recentOwnContexts {
      if recorded == current {
        return true
      }
      guard recorded.fullText == current.fullText else { continue }
      if let recordedHasText = recorded.hasText, let currentHasText = current.hasText,
        recordedHasText != currentHasText
      {
        continue
      }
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
    if let currentHasText = current.hasText, currentHasText != !targetFull.isEmpty {
      return false
    }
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
        }
        if (before + selected + after) == targetFull, after == targetAfter {
          return true
        }
      }
    }
    return false
  }
}
