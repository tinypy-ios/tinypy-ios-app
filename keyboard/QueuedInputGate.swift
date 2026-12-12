// Explicit decision table for input events tapped while the host field is opening or
// temporarily unidentified. A queued key is replayed only when the same field is confirmed
// twice in the same appearance without an intervening host change signal or context change;
// whenever ownership is uncertain, the batch is dropped and logged rather than typed into a
// field the user did not choose.

enum QueuedInputEvent: Equatable, Sendable {
  case keyPressed(String, String, UInt32)
  case forwardKey(String, String)
}

struct QueuedDocumentContext: Equatable, Sendable {
  let hasText: Bool?
  let contextBeforeInput: String?
  let selectedText: String?
  let contextAfterInput: String?

  static let empty = QueuedDocumentContext(
    hasText: nil, contextBeforeInput: nil, selectedText: nil, contextAfterInput: nil)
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
    case unownedBeforeAppear
    case unownedAfterAppear(QueuedDocumentContext, String?)
    case owned(String, QueuedDocumentContext?)
  }

  private(set) var phase: Phase = .inactive
  private(set) var activeGeneration: UInt64 = 0
  private(set) var pendingEvents = [QueuedInputEvent]()
  private(set) var ownership: Ownership = .none
  private var appearingSnapshot: QueuedDocumentSnapshot?

  var hasPendingEvents: Bool { !pendingEvents.isEmpty }

  mutating func willAppear(generation: UInt64) -> QueuedInputDrop? {
    let dropped = clearQueue(reason: .appearanceRestarted)
    activeGeneration = generation
    phase = .awaitingAppearance
    appearingSnapshot = nil
    return dropped
  }

  mutating func willDisappear(generation: UInt64) -> QueuedInputDrop? {
    let dropped = clearQueue(reason: .appearanceEnded)
    activeGeneration = generation
    phase = .inactive
    appearingSnapshot = nil
    return dropped
  }

  mutating func discard(reason: QueuedInputDropReason) -> QueuedInputDrop? {
    clearQueue(reason: reason)
  }

  mutating func noteHostChange(_ signal: QueuedHostChangeSignal) -> QueuedInputDrop? {
    guard !pendingEvents.isEmpty else { return nil }
    switch ownership {
    case .none:
      return nil
    case .unownedBeforeAppear, .unownedAfterAppear:
      return clearQueue(reason: .from(signal))
    case .owned:
      return nil
    }
  }

  mutating func bindAppearingDocument(generation: UInt64, snapshot: QueuedDocumentSnapshot) {
    guard phase == .awaitingAppearance, generation == activeGeneration else { return }
    appearingSnapshot = snapshot
    guard !pendingEvents.isEmpty else { return }
    switch ownership {
    case .unownedBeforeAppear:
      if snapshot.identifier.isEmpty {
        ownership = .unownedAfterAppear(snapshot.context, nil)
      } else {
        ownership = .owned(snapshot.identifier, snapshot.context)
      }
    case .none, .unownedAfterAppear, .owned:
      break
    }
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

    if case .unownedBeforeAppear = ownership {
      if resolvedSnapshot.identifier.isEmpty {
        ownership = .unownedAfterAppear(resolvedSnapshot.context, nil)
      } else {
        ownership = .owned(resolvedSnapshot.identifier, resolvedSnapshot.context)
      }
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
      pendingEvents.append(event)
      if case .none = ownership {
        ownership = .unownedBeforeAppear
      }
      return .queued(nil, false)
    case .appeared:
      guard let snapshot else {
        return .ignored
      }
      if pendingEvents.isEmpty {
        if focusedDocumentIdentifier != nil, !snapshot.identifier.isEmpty {
          return .dispatchDirectly
        }
        pendingEvents.append(event)
        if snapshot.identifier.isEmpty {
          ownership = .unownedAfterAppear(snapshot.context, focusedDocumentIdentifier)
          return .queued(nil, false)
        }
        ownership = .owned(snapshot.identifier, snapshot.context)
        return .queued(nil, true)
      }

      var dropped: QueuedInputDrop?
      switch ownership {
      case .none, .unownedBeforeAppear:
        if snapshot.identifier.isEmpty {
          ownership = .unownedAfterAppear(snapshot.context, focusedDocumentIdentifier)
        } else {
          ownership = .owned(snapshot.identifier, snapshot.context)
        }
        pendingEvents.append(event)
        return .queued(nil, !snapshot.identifier.isEmpty)
      case .unownedAfterAppear(let anchorContext, let previousFocused):
        if snapshot.identifier.isEmpty {
          if snapshot.context != anchorContext {
            dropped = clearQueue(reason: .documentContextChanged)
            ownership = .unownedAfterAppear(snapshot.context, previousFocused)
          }
          pendingEvents.append(event)
          return .queued(dropped, false)
        }
        if let previousFocused, previousFocused != snapshot.identifier {
          dropped = clearQueue(reason: .documentChanged)
          ownership = .owned(snapshot.identifier, snapshot.context)
        } else if snapshot.context != anchorContext {
          dropped = clearQueue(reason: .documentContextChanged)
          ownership = .owned(snapshot.identifier, snapshot.context)
        } else {
          ownership = .owned(snapshot.identifier, anchorContext)
        }
        pendingEvents.append(event)
        return .queued(dropped, true)
      case .owned(let target, let anchorContext):
        if snapshot.identifier.isEmpty {
          if let anchorContext, snapshot.context != anchorContext {
            dropped = clearQueue(reason: .documentContextChanged)
            ownership = .unownedAfterAppear(snapshot.context, target)
          }
          pendingEvents.append(event)
          return .queued(dropped, false)
        }
        if snapshot.identifier != target {
          dropped = clearQueue(reason: .documentChanged)
          ownership = .owned(snapshot.identifier, snapshot.context)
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
    let anchorContext: QueuedDocumentContext?
    switch ownership {
    case .none, .unownedBeforeAppear:
      guard !snapshot.identifier.isEmpty else {
        ownership = .unownedAfterAppear(snapshot.context, focusedDocumentIdentifier)
        return .waiting
      }
      target = snapshot.identifier
      anchorContext = snapshot.context
      ownership = .owned(target, anchorContext)
    case .unownedAfterAppear(let savedContext, let previousFocused):
      if snapshot.identifier.isEmpty {
        if snapshot.context != savedContext {
          if let dropped = clearQueue(reason: .documentContextChanged) {
            return .dropped(dropped)
          }
        }
        return .waiting
      }
      if let previousFocused, previousFocused != snapshot.identifier {
        if let dropped = clearQueue(reason: .documentChanged) {
          return .dropped(dropped)
        }
        return .noAction
      }
      if snapshot.context != savedContext {
        if let dropped = clearQueue(reason: .documentContextChanged) {
          return .dropped(dropped)
        }
        return .noAction
      }
      target = snapshot.identifier
      anchorContext = savedContext
      ownership = .owned(target, anchorContext)
    case .owned(let boundIdentifier, let savedContext):
      if snapshot.identifier.isEmpty {
        if let savedContext, snapshot.context != savedContext {
          if let dropped = clearQueue(reason: .documentContextChanged) {
            return .dropped(dropped)
          }
        }
        return .waiting
      }
      guard snapshot.identifier == boundIdentifier else {
        if let dropped = clearQueue(reason: .documentChanged) {
          return .dropped(dropped)
        }
        return .noAction
      }
      target = boundIdentifier
      anchorContext = savedContext
    }

    let confirmed = confirm()
    if confirmed.identifier.isEmpty {
      if let anchorContext, confirmed.context != anchorContext {
        if let dropped = clearQueue(reason: .documentContextChanged) {
          return .dropped(dropped)
        }
      }
      return .waiting
    }
    guard confirmed.identifier == target else {
      if let dropped = clearQueue(reason: .documentChanged) {
        return .dropped(dropped)
      }
      return .noAction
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

  private mutating func clearQueue(reason: QueuedInputDropReason) -> QueuedInputDrop? {
    let count = pendingEvents.count
    pendingEvents.removeAll()
    ownership = .none
    guard count > 0 else { return nil }
    return QueuedInputDrop(count: count, reason: reason)
  }
}
