import Darwin
import Fcitx
import FcitxProtocol
import KeyboardUI
import SwiftFrontend
import SwiftUI
import SwiftUtil
import TinyPYSafeTraits
import UIKit
import os

private let latencyLogger = Logger(subsystem: "app.tinypy.ios.Rime", category: "latency")

private func logLatency(_ event: String) {
  let nanoseconds = DispatchTime.now().uptimeNanoseconds
  latencyLogger.notice("event=\(event, privacy: .public) t_ns=\(nanoseconds, privacy: .public)")
}

private func redirectStderr(_ root: URL) {
  let file = fopen("\(root.path)/log.txt", "w")
  if let file = file {
    dup2(fileno(file), STDERR_FILENO)
    fclose(file)
  }
}

private func syncLocale(_ root: URL) -> String {
  let localeFile = root.appendingPathComponent("tmp/locale")
  if let locale = try? String(contentsOf: localeFile, encoding: .utf8) {
    return locale
  }
  return getLocale()
}

private func currentProcessStartTime() -> Date? {
  var mib = [CTL_KERN, KERN_PROC, KERN_PROC_PID, getpid()]
  var processInfo = kinfo_proc()
  var size = MemoryLayout<kinfo_proc>.stride
  guard sysctl(&mib, u_int(mib.count), &processInfo, &size, nil, 0) == 0 else { return nil }

  let startTime = processInfo.kp_proc.p_starttime
  return Date(
    timeIntervalSince1970: TimeInterval(startTime.tv_sec)
      + TimeInterval(startTime.tv_usec) / 1_000_000)
}

@MainActor
class KeyboardViewController: UIInputViewController, FcitxProtocol {
  private struct InputTraits {
    let keyboardType: UIKeyboardType?
    let returnKeyType: UIReturnKeyType?
  }

  private struct SurroundingText {
    let text: String
    let cursor: UInt32
    let anchor: UInt32
  }

  private struct SurroundingTextPosition {
    let utf16Offset: Int
    let characterOffset: Int
  }

  private static let documentPollingInterval: TimeInterval = 0.2
  private static let clipboardPollingInterval: TimeInterval = 0.5
  private static let keysDimDelay: TimeInterval = 0.3
  private static let keysFallbackReadyDelay: TimeInterval = 0.6
  // How long a hidden keyboard keeps its engine session, so that a quick return finds it warm.
  private static let hiddenSessionDelay: TimeInterval = 1
  // The process keeps 2 to 3 MiB for every host app process it has served, although each
  // controller and engine session is gone (iPhone Duo, iOS 27.2.1, 2026-12-23). After about 50
  // it reached 163 MiB, and iOS killed the keyboard in the middle of a word. A keyboard in use
  // stays below 60 MiB. Above this limit it starts afresh while nobody is looking.
  nonisolated private static let restartFootprint: UInt64 = 80 << 20
  private static var lastPasteboardChangeCount: Int?
  nonisolated(unsafe) private static var liveControllerCount = 0

  nonisolated let uuid = UUID().uuidString
  nonisolated(unsafe) private var countedAsLive = false
  // Replaced each time the keyboard appears.
  nonisolated(unsafe) private var engineRelease = EngineRelease()
  private var hostingController: UIHostingController<VirtualKeyboardView>?
  private var hostingConstraints = [NSLayoutConstraint]()
  var removedBySlide = ""
  // Reject queued C++ callbacks after the controller stops accepting input. Its program and
  // documentIdentifier may remain unchanged between viewWillDisappear and deinit. This also stays
  // false for the config-sync document, where Fcitx must not modify the proxy.
  private var acceptsFcitxCommands = false
  private var hasAppearedForCurrentAppearance = false
  private var isAwaitingAppearance = false
  private var appearanceGeneration: UInt64 = 0
  // The controller that last began to appear. An earlier one can disappear after that and must not
  // turn off the keys of its successor: both share one view model.
  private static weak var keysOwner: KeyboardViewController?
  private var keysReady = false
  private var unidentifiedFieldReady = false
  private var keysDimTimer: Timer?
  private var keysFallbackTimer: Timer?
  private var inputQueue = QueuedInputGate()
  private var lastCheckedDocumentIdentifier = ""
  private var activeClipboardSuggestionText: String?
  private var queuedClipboardSuggestionText: String?
  private var inFlightClipboardSuggestionText: String?
  private var viewWillAppearUptimeNanoseconds: UInt64 = 0
  private var documentState: UndoRedoDocumentState?
  private var focusedDocumentIdentifier: String?
  private var traitsDocumentIdentifier: String?
  private var traitsDisplayMode: DisplayMode = .initial
  private var verifiedInputTraits: InputTraits?
  // True from a failed read of the input traits until a read succeeds.
  private var inputTraitsReadFailed = false
  private static var proxyReadFailuresLogged: UInt = 0
  private var documentPollingTimer: Timer?
  private var pasteboardPollingTimer: Timer?
  private let undoRedoManager = UndoRedoManager()
  private var arrowDownGeneration = 0
  private var arrowUpGeneration = 0
  private var isArrowDownMovementInProgress = false
  private var isArrowUpMovementInProgress = false
  private var isChangingLines = false
  private var isSlidingBackspace = false
  private var hasMarkedText = false
  // The preedit setPreedit last put in the document, and its caret. Read only while
  // hasMarkedText is true.
  private var markedText = ""
  private var markedCaret = 0
  // When the last key press was handed to the engine, which answers on another thread.
  private var lastKeyPressUptime: UInt64 = 0
  // The document state the polling timer last left alone because a key press was settling.
  private var deferredPollState: UndoRedoDocumentState?
  // How long a key press may take to come back as a preedit or a commit, with a wide margin: a
  // loaded phone takes tens of milliseconds, a starved simulator several hundred.
  private static let keyPressSettleNanoseconds: UInt64 = 1_000_000_000
  private var lastFullAccessProbeAnswer: (token: String, retryAt: DispatchTime)?
  private var lastBlacklistMirror = Date.distantPast
  static let keyboard = Bundle.main.bundleURL.deletingPathExtension().lastPathComponent
  static private var clipboardText = ""
  static private var firstLoad = true
  static private var capturedKeyboardDataRoot: URL?
  static private var lastMigrationMode: Bool?
  static private var showedPrivateDataNotice = false
  private static var privateDataNoticeGeneration: UInt64 = 0

  private var program: String {
    uuid
  }

  private var keyboardDataRoot: URL {
    Self.capturedKeyboardDataRoot ?? (hasFullAccess ? appGroup : documents)
  }

  private var keyboardRimeRoot: URL {
    keyboardDataRoot.appendingPathComponent("data/rime", isDirectory: true)
  }

  private var rimeDataMigration: RimeDataMigration {
    RimeDataMigration(
      privateRime: documents.appendingPathComponent("data/rime"),
      groupRime: appGroupData.appendingPathComponent("rime"),
      sharedData: Bundle.main.bundleURL.appendingPathComponent("share/rime-data"))
  }

  // The migration opens librime itself, so it may run only
  // before startKeyboardFcitx. If Full Access changes while this process keeps running,
  // log it and leave the marker unchanged: the next keyboard start migrates safely.
  private func noteStorageModeChange() {
    guard appGroupAvailable, let last = Self.lastMigrationMode else { return }
    let mode = hasFullAccess
    if last == mode { return }
    FCITX_INFO("Full Access changed to \(mode) in a running keyboard; migration at next start")
    Self.lastMigrationMode = mode
  }

  private func migrateRimeDataIfNeeded() {
    let mode = hasFullAccess && appGroupAvailable
    if Self.lastMigrationMode == mode { return }
    let marker = documents.appendingPathComponent("data/rime/.tinypy-migration-mode")
    let completed = mode ? "group-v2\n" : (appGroupAvailable ? "private-v2\n" : "local-v2\n")
    let saved = try? String(contentsOf: marker, encoding: .utf8)
    if saved == completed {
      Self.lastMigrationMode = mode
      return
    }
    do {
      try FileManager.default.createDirectory(
        at: marker.deletingLastPathComponent(), withIntermediateDirectories: true)
      if saved != "pending-v2\n" {
        try "pending-v2\n".write(to: marker, atomically: true, encoding: .utf8)
      }
      if mode {
        try rimeDataMigration.migrateToGroup()
      } else {
        try rimeDataMigration.migrateToPrivate(readGroup: appGroupAvailable)
      }
      try completed.write(to: marker, atomically: true, encoding: .utf8)
      Self.lastMigrationMode = mode
    } catch {
      FCITX_ERROR("Failed to migrate RIME data for storage mode \(mode): \(error)")
    }
  }

  private func mirrorRimeBlacklist(force: Bool = false) {
    guard appGroupAvailable else { return }
    let now = Date()
    guard force || now.timeIntervalSince(lastBlacklistMirror) >= 2 else { return }
    lastBlacklistMirror = now
    do {
      try rimeDataMigration.mirrorFromGroup(preservingPrivateEdits: !hasFullAccess)
    } catch {
      if force { FCITX_WARN("App Group RIME blacklist could not be read: \(error)") }
    }
  }

  private func englishGlossSettings() -> (hints: Bool, pos: Bool) {
    var hints = true
    var pos = true
    let file = keyboardRimeRoot.appendingPathComponent("english_hints_override.txt")
    guard let text = try? String(contentsOf: file, encoding: .utf8) else {
      return (hints, pos)
    }
    for line in text.split(whereSeparator: \.isNewline) {
      switch line.filter({ !$0.isWhitespace }) {
      case "0", "hints=0": hints = false
      case "1", "hints=1": hints = true
      case "pos=0": pos = false
      case "pos=1": pos = true
      default: break
      }
    }
    return (hints, pos)
  }

  public func englishGlossEnabled() -> Bool {
    englishGlossSettings().hints
  }

  public func setEnglishGloss(_ enabled: Bool) {
    let settings = englishGlossSettings()
    let file = keyboardRimeRoot.appendingPathComponent("english_hints_override.txt")
    let temporary = file.deletingLastPathComponent().appendingPathComponent(
      ".english_hints_override.\(uuid).tmp")
    let text = "hints=\(enabled ? 1 : 0)\npos=\(settings.pos ? 1 : 0)\n"
    do {
      try FileManager.default.createDirectory(
        at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
      try Data(text.utf8).write(to: temporary)
      if FileManager.default.fileExists(atPath: file.path) {
        _ = try FileManager.default.replaceItemAt(file, withItemAt: temporary)
      } else {
        try FileManager.default.moveItem(at: temporary, to: file)
      }
      if appGroupAvailable && keyboardDataRoot != appGroup {
        let sharedFile = appGroupData.appendingPathComponent(
          "rime/english_hints_override.txt")
        let sharedTemporary = sharedFile.deletingLastPathComponent().appendingPathComponent(
          ".english_hints_override.\(uuid).tmp")
        try FileManager.default.createDirectory(
          at: sharedFile.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: sharedTemporary)
        if FileManager.default.fileExists(atPath: sharedFile.path) {
          _ = try FileManager.default.replaceItemAt(sharedFile, withItemAt: sharedTemporary)
        } else {
          try FileManager.default.moveItem(at: sharedTemporary, to: sharedFile)
        }
      }
    } catch {
      try? FileManager.default.removeItem(at: temporary)
      FCITX_ERROR("Failed to save TinyPY English gloss setting: \(error)")
    }
  }

  public func nextWordEnabled() -> Bool {
    let file = keyboardRimeRoot.appendingPathComponent("next_word_override.txt")
    guard let text = try? String(contentsOf: file, encoding: .utf8) else {
      return true
    }
    let trimmed = text.filter { !$0.isWhitespace }
    return trimmed != "0" && trimmed != "next_word=0"
  }

  public func setNextWord(_ enabled: Bool) {
    let file = keyboardRimeRoot.appendingPathComponent("next_word_override.txt")
    let temporary = file.deletingLastPathComponent().appendingPathComponent(
      ".next_word_override.\(uuid).tmp")
    let text = enabled ? "1\n" : "0\n"
    do {
      try FileManager.default.createDirectory(
        at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
      try Data(text.utf8).write(to: temporary)
      if FileManager.default.fileExists(atPath: file.path) {
        _ = try FileManager.default.replaceItemAt(file, withItemAt: temporary)
      } else {
        try FileManager.default.moveItem(at: temporary, to: file)
      }
      if hasFullAccess && appGroupAvailable && keyboardDataRoot != appGroup {
        let sharedFile = appGroupData.appendingPathComponent("rime/next_word_override.txt")
        let sharedTemporary = sharedFile.deletingLastPathComponent().appendingPathComponent(
          ".next_word_override.\(uuid).tmp")
        do {
          try FileManager.default.createDirectory(
            at: sharedFile.deletingLastPathComponent(), withIntermediateDirectories: true)
          try Data(text.utf8).write(to: sharedTemporary)
          if FileManager.default.fileExists(atPath: sharedFile.path) {
            _ = try FileManager.default.replaceItemAt(sharedFile, withItemAt: sharedTemporary)
          } else {
            try FileManager.default.moveItem(at: sharedTemporary, to: sharedFile)
          }
        } catch {
          try? FileManager.default.removeItem(at: sharedTemporary)
          FCITX_ERROR("Failed to mirror TinyPY next-word setting: \(error)")
        }
      }
      if !enabled {
        clearPredictions()
      }
    } catch {
      try? FileManager.default.removeItem(at: temporary)
      FCITX_ERROR("Failed to save TinyPY next-word setting: \(error)")
    }
  }

  public func isCurrentDocument(_ program: String, _ documentIdentifier: String) -> Bool {
    guard isCurrentProgram(program), !documentIdentifier.isEmpty else { return false }
    let currentIdentifier = currentDocumentIdentifier()
    if !documentIdentifier.isEmpty, !currentIdentifier.isEmpty,
      documentIdentifier != currentIdentifier
    {
      logLatency("host_callback_document_changed")
    }
    return currentIdentifier == documentIdentifier
  }

  public func isCurrentProgram(_ program: String) -> Bool {
    acceptsFcitxCommands && self.program == program
  }

  // Every read of the host's field goes through SafeInputTraits.mm, behind @try. UIKit can
  // throw an Objective-C exception from one while a keyboard process is young, and Swift traps
  // on it: in the crash report of 2026-12-04 (iOS 27 simulator) documentIdentifier threw in
  // viewWillAppear. A read that threw gives nil, like a host with nothing to give.
  private func hostRead(_ value: String?) -> String? {
    let failures = TinyPYProxyReadFailures()
    if failures != Self.proxyReadFailuresLogged {
      Self.proxyReadFailuresLogged = failures
      if failures <= 3 || failures % 100 == 0 {
        let failure = String(cString: TinyPYInputTraitsFailure())
        FCITX_INFO("Host field unreadable \(self.uuid) (\(failures)): \(failure)")
        logLatency("host_read_failed")
      }
    }
    return value
  }

  private func hostHasText() -> Bool? {
    guard hasAppearedForCurrentAppearance else { return nil }
    return textDocumentProxy.hasText
  }

  private func hostTextBefore() -> String? {
    guard hasAppearedForCurrentAppearance else { return nil }
    return hostRead(TinyPYSafeTextBefore(textDocumentProxy))
  }

  private func hostTextSelected() -> String? {
    guard hasAppearedForCurrentAppearance else { return nil }
    return hostRead(TinyPYSafeTextSelected(textDocumentProxy))
  }

  private func hostTextAfter() -> String? {
    guard hasAppearedForCurrentAppearance else { return nil }
    return hostRead(TinyPYSafeTextAfter(textDocumentProxy))
  }

  // UIKit may also return nil here while the host switches between text inputs, even though
  // Swift imports documentIdentifier as a non-optional UUID. "" stands for both.
  private func currentDocumentIdentifier() -> String {
    guard hasAppearedForCurrentAppearance else { return "" }
    return hostRead(TinyPYSafeDocumentIdentifier(textDocumentProxy)) ?? ""
  }

  private func isStartOfNonFirstLine() -> Bool {
    hostTextBefore()?.last?.isNewline ?? false
  }

  private func cancelVerticalMovements() {
    arrowDownGeneration &+= 1
    arrowUpGeneration &+= 1
    isArrowDownMovementInProgress = false
    isArrowUpMovementInProgress = false
    isChangingLines = false
  }

  private func scheduleForCurrentDocument(
    after timeout: TimeInterval = 0, _ action: @escaping @MainActor @Sendable () -> Void
  ) {
    let documentIdentifier = currentDocumentIdentifier()
    let generation = appearanceGeneration
    let execute: @MainActor @Sendable () -> Void = {
      guard self.acceptsFcitxCommands, self.appearanceGeneration == generation else { return }
      guard self.currentDocumentIdentifier() == documentIdentifier else {
        self.cancelVerticalMovements()
        self.resetUndoRedoForCurrentDocument()
        return
      }
      action()
    }
    if timeout == 0 {
      DispatchQueue.main.async(execute: execute)
    } else {
      DispatchQueue.main.asyncAfter(deadline: .now() + timeout, execute: execute)
    }
  }

  private func currentDocumentContext() -> QueuedDocumentContext {
    QueuedDocumentContext(
      hasText: hostHasText(),
      contextBeforeInput: hostTextBefore(),
      selectedText: hostTextSelected(),
      contextAfterInput: hostTextAfter())
  }

  private func currentDocumentSnapshot() -> QueuedDocumentSnapshot {
    QueuedDocumentSnapshot(
      identifier: currentDocumentIdentifier(),
      context: currentDocumentContext())
  }

  private func currentDocumentState() -> UndoRedoDocumentState {
    UndoRedoDocumentState(
      identifier: currentDocumentIdentifier(),
      contextBeforeInput: hostTextBefore(),
      selectedText: hostTextSelected(),
      contextAfterInput: hostTextAfter())
  }

  private func updateUndoRedoAvailability() {
    vm.setUndoRedo(undoRedoManager.canUndo, undoRedoManager.canRedo)
  }

  private func observeDocumentState(_ state: UndoRedoDocumentState) {
    if state.identifier.isEmpty {
      // Two fields without an identifier look the same, so undo could edit the wrong one.
      undoRedoManager.reset(to: state)
    } else {
      undoRedoManager.update(to: state)
    }
    documentState = state
    updateUndoRedoAvailability()
  }

  private func observeCurrentDocumentState() {
    observeDocumentState(currentDocumentState())
  }

  private func resetUndoRedoForCurrentDocument() {
    let state = currentDocumentState()
    undoRedoManager.reset(to: state)
    documentState = state
    updateUndoRedoAvailability()
  }

  // True while the engine may still be answering a key press.
  private func keyPressIsSettling() -> Bool {
    let now = DispatchTime.now().uptimeNanoseconds
    return lastKeyPressUptime != 0 && now >= lastKeyPressUptime
      && now - lastKeyPressUptime < Self.keyPressSettleNanoseconds
  }

  // True when the text in front of the caret still ends with the preedit this keyboard set and
  // nothing is selected: the composition is where the keyboard left it.
  private func compositionIsBeforeCaret(_ state: UndoRedoDocumentState) -> Bool {
    guard hasMarkedText, !markedText.isEmpty, (state.selectedText ?? "").isEmpty else {
      return false
    }
    let before = state.contextBeforeInput ?? ""
    if before.hasSuffix(markedText) {
      return true
    }
    // A caret inside the preedit: the text in front of it ends with the part before the caret.
    let units = Array(markedText.utf16)
    guard markedCaret > 0, markedCaret < units.count else { return false }
    return before.hasSuffix(String(decoding: units[..<markedCaret], as: UTF16.self))
  }

  // A reset sent with a key press empties the engine before the key is processed. The document
  // state the keyboard remembers is read right after its own edit, and the host's confirmed
  // state can arrive later and differ from it. A reset for that difference threw away the
  // letters typed so far: the first letter of a word went missing (nihao arrived as ihao in
  // typing job 1 of e2e 47093205311, 2026-12-03). Two cases keep their letters:
  // - a composition that still stands in front of the caret is not reset;
  // - without marked text, a difference seen while the previous key press is still being
  //   answered is not reset either: the engine holds nothing but that key.
  // A new document always resets. Each decision is traced by name only.
  private func resetForChangedDocument(
    _ state: UndoRedoDocumentState, changed: Bool, newDocument: Bool
  ) -> Bool {
    guard changed else { return false }
    if newDocument {
      return true
    }
    if hasMarkedText {
      if compositionIsBeforeCaret(state) {
        logLatency("composition_reset_skipped")
        return false
      }
      logLatency("composition_reset")
      return true
    }
    if keyPressIsSettling() {
      logLatency("key_reset_skipped")
      return false
    }
    logLatency("key_reset")
    return true
  }

  private func surroundingTextForInputEvent(_ currentDocumentState: UndoRedoDocumentState)
    -> (SurroundingText, String, Bool)
  {
    let documentChanged = currentDocumentState.identifier != documentState?.identifier
    let stateChanged = currentDocumentState != documentState
    let shouldReset = resetForChangedDocument(
      currentDocumentState, changed: stateChanged, newDocument: documentChanged)
    if documentChanged {
      cancelVerticalMovements()
      hasMarkedText = false
      undoRedoManager.reset(to: currentDocumentState)
      documentState = currentDocumentState
      updateUndoRedoAvailability()
    } else if hasMarkedText {
      documentState = currentDocumentState
    } else {
      observeDocumentState(currentDocumentState)
    }
    if documentChanged {
      vm.clearInputPanel()
    } else if shouldReset {
      FCITX_INFO("Document state changed \(self.uuid)")
    }
    if stateChanged {
      updateTextIsEmpty()
    }

    let before = currentDocumentState.contextBeforeInput ?? ""
    let selected = currentDocumentState.selectedText ?? ""
    let anchor = UInt32(before.unicodeScalars.count)
    return (
      SurroundingText(
        text: before + selected + (currentDocumentState.contextAfterInput ?? ""),
        cursor: anchor + UInt32(selected.unicodeScalars.count),
        anchor: anchor),
      currentDocumentState.identifier,
      shouldReset
    )
  }

  private func position(in text: String, atUnicodeScalarOffset target: Int)
    -> SurroundingTextPosition?
  {
    guard target >= 0 else { return nil }
    if target == 0 {
      return SurroundingTextPosition(utf16Offset: 0, characterOffset: 0)
    }

    var unicodeScalarOffset = 0
    var utf16Offset = 0
    var characterOffset = 0
    for character in text {
      let character = String(character)
      unicodeScalarOffset += character.unicodeScalars.count
      utf16Offset += character.utf16.count
      characterOffset += 1
      if unicodeScalarOffset == target {
        return SurroundingTextPosition(
          utf16Offset: utf16Offset, characterOffset: characterOffset)
      }
      if unicodeScalarOffset > target {
        return nil
      }
    }
    return nil
  }

  // Poll is needed because selectionDidChange is never called even for a standard TextField.
  private func startDocumentPolling() {
    let state = currentDocumentState()
    documentState = state
    undoRedoManager.reset(to: state)
    updateUndoRedoAvailability()
    vm.setTextIsEmpty(
      state.contextBeforeInput?.isEmpty != false && state.selectedText?.isEmpty != false
        && state.contextAfterInput?.isEmpty != false)
    guard documentPollingTimer == nil else { return }

    let timer = Timer(timeInterval: Self.documentPollingInterval, repeats: true) {
      [weak self] _ in
      MainActor.assumeIsolated {
        guard let self, self.hasAppearedForCurrentAppearance else { return }
        let currentDocumentState = self.currentDocumentState()
        if self.answerFullAccessProbe(currentDocumentState.contextBeforeInput) {
          self.discardQueuedInputEvents(reason: .fullAccessProbe)
          return
        }
        if self.hasFullAccess { self.mirrorRimeBlacklist() }
        if self.acceptsFcitxCommands {
          self.updateInputDocument(currentDocumentState.identifier)
          guard !currentDocumentState.identifier.isEmpty else { return }
        }
        if currentDocumentState != self.documentState { VoiceRuntime.shared.clearUndo() }
        if currentDocumentState.identifier != self.documentState?.identifier {
          self.cancelVerticalMovements()
          self.isSlidingBackspace = false
          self.hasMarkedText = false
          self.undoRedoManager.reset(to: currentDocumentState)
          self.documentState = currentDocumentState
          self.updateUndoRedoAvailability()
          vm.clearInputPanel()
          if self.acceptsFcitxCommands, !self.inputQueue.hasPendingEvents,
            self.focusedDocumentIdentifier != currentDocumentState.identifier
          {
            self.focusInputContext(currentDocumentState.identifier)
          }
          self.updateTextIsEmpty()
          return
        }
        if self.isChangingLines {
          self.undoRedoManager.reset(to: currentDocumentState)
          self.documentState = currentDocumentState
          self.updateUndoRedoAvailability()
          self.updateTextIsEmpty()
          return
        }
        if self.isSlidingBackspace {
          self.documentState = currentDocumentState
          self.updateTextIsEmpty()
          return
        }
        if self.hasMarkedText {
          self.documentState = currentDocumentState
          self.updateTextIsEmpty()
          return
        }
        // Known issue: if 2 rows are identical, changing between with caret at the same position
        // won't call reset.
        guard currentDocumentState != self.documentState else { return }
        // A reset from here runs in the engine after any key press already handed to it. If
        // that key began a word, the reset would take its first letter (see
        // resetForChangedDocument). The change is left alone while a key press is settling:
        // a later tick resets, unless that key marked text in the meantime.
        if self.keyPressIsSettling() {
          if self.deferredPollState != currentDocumentState {
            self.deferredPollState = currentDocumentState
            logLatency("poll_reset_deferred")
          }
          self.updateTextIsEmpty()
          return
        }
        self.deferredPollState = nil
        logLatency("poll_reset")
        FCITX_INFO("Document state changed \(self.uuid)")
        self.resetInput()
        self.updateTextIsEmpty()
        self.observeDocumentState(currentDocumentState)
      }
    }
    RunLoop.main.add(timer, forMode: .common)
    documentPollingTimer = timer
  }

  private func stopDocumentPolling() {
    documentPollingTimer?.invalidate()
    documentPollingTimer = nil
    documentState = nil
    undoRedoManager.reset()
    cancelVerticalMovements()
    isSlidingBackspace = false
    hasMarkedText = false
    updateUndoRedoAvailability()
  }

  private func updateTextIsEmpty() {
    let text =
      (hostTextBefore() ?? "")
      + (hostTextSelected() ?? "")
      + (hostTextAfter() ?? "")
    vm.setTextIsEmpty(text.isEmpty)
  }

  // The only place that reads the proxy's return key and keyboard type. UIKit can throw an
  // Objective-C exception while it builds the traits (crash reports of 2026-12-03, iOS 27
  // simulator) and Swift traps on one, so the read is behind @try in SafeInputTraits.mm.
  // On failure, only a snapshot verified for this document in this appearance can be reused.
  private func readInputTraits() -> TinyPYInputTraits? {
    guard hasAppearedForCurrentAppearance else { return nil }
    let traits = TinyPYSafeInputTraits(textDocumentProxy)
    if traits.ok {
      inputTraitsReadFailed = false
      return traits
    }
    if !inputTraitsReadFailed {
      inputTraitsReadFailed = true
      let failure = String(cString: TinyPYInputTraitsFailure())
      FCITX_INFO("Input traits unreadable \(self.uuid): \(failure)")
    }
    return nil
  }

  private func knownKeyboardType(_ traits: TinyPYInputTraits?) -> UIKeyboardType? {
    guard let traits, traits.hasKeyboardType else { return nil }
    return traits.keyboardType
  }

  private func applyNeutralInputTraits() {
    traitsDocumentIdentifier = nil
    verifiedInputTraits = nil
    traitsDisplayMode = .initial
    vm.setDisplayMode(.initial, resetReturnMode: true)
    vm.setNeutralReturnKey()
    vm.setInputLayoutShown(true)
  }

  private func refreshInputTraits(for documentIdentifier: String) {
    guard acceptsFcitxCommands, !documentIdentifier.isEmpty else { return }

    let sameDocument = traitsDocumentIdentifier == documentIdentifier
    let newDocument = traitsDocumentIdentifier != nil && !sameDocument
    let traits: InputTraits?
    if let read = readInputTraits() {
      traits = InputTraits(
        keyboardType: knownKeyboardType(read),
        returnKeyType: read.hasReturnKeyType ? read.returnKeyType : nil)
    } else {
      traits = sameDocument ? verifiedInputTraits : nil
    }

    traitsDocumentIdentifier = documentIdentifier
    verifiedInputTraits = traits
    // iOS uses its own keyboard for the system number-pad types.
    let mode: DisplayMode = traits?.keyboardType == .numbersAndPunctuation ? .numpad : .initial
    let resetMode = newDocument || mode != traitsDisplayMode
    traitsDisplayMode = mode

    var transaction = Transaction(animation: nil)
    transaction.disablesAnimations = true
    withTransaction(transaction) {
      if resetMode {
        vm.setDisplayMode(mode, resetReturnMode: true)
      }
      if let traits {
        vm.setReturnKeyType(traits.returnKeyType)
      } else {
        vm.setNeutralReturnKey()
      }
      vm.setInputLayoutShown(true)
    }
  }

  private func focusInputContext(_ documentIdentifier: String) {
    focusedDocumentIdentifier = documentIdentifier
    Fcitx.focusIn(program, documentIdentifier)
  }

  // Direct typing into a field without an identifier is about to begin: the engine and the
  // candidates let go of the field before it.
  private func leaveFocusedDocument() {
    guard let focusedDocumentIdentifier else { return }
    Fcitx.focusOut(program, focusedDocumentIdentifier)
    self.focusedDocumentIdentifier = nil
    cancelVerticalMovements()
    isSlidingBackspace = false
    if hasMarkedText {
      // If this is still the same field, the next letter would replace the marked pinyin.
      textDocumentProxy.unmarkText()
      hasMarkedText = false
    }
    vm.clearInputPanel()
    resetUndoRedoForCurrentDocument()
  }

  override func updateViewConstraints() {
    super.updateViewConstraints()

    // Add custom view sizing constraints here
  }

  override func viewDidLoad() {
    logLatency("view_did_load")
    countedAsLive = true
    Self.liveControllerCount += 1
    FCITX_INFO("viewDidLoad \(self.uuid) liveControllers=\(Self.liveControllerCount)")
    super.viewDidLoad()
    if KeyboardViewController.firstLoad {
      KeyboardViewController.firstLoad = false
      logPaths()
      let dataRoot = hasFullAccess ? appGroup : documents
      Self.capturedKeyboardDataRoot = dataRoot
      redirectStderr(dataRoot)
      migrateRimeDataIfNeeded()
      if hasFullAccess && appGroupAvailable
        && Bundle.main.bundleURL.lastPathComponent == "Rime.appex"
      {
        prepareTinyPYSnapshots()
      }
      if !appGroupAvailable {
        mirrorRimeBlacklist(force: true)
      }
      initProfile(dataRoot)
      // TODO: (this is tested in simulator) when user changes app locale in Settings,
      // app and keyboards are killed, but only if app is started first can it sync
      // locale to keyboards. Need to find a way to update locale on viewWillAppear.
      setLocale(syncLocale(dataRoot))
      startKeyboardFcitx(
        appBundlePath, "\(Bundle.main.bundlePath)/share", dataRoot.path)
    }

    // Spotlight shows that system keyboard has transparent background.
    view.backgroundColor = .clear
  }

  private func installHostingController() {
    guard hostingController == nil else { return }

    // UIKit may retain this KeyboardViewController after its host app stops using the keyboard.
    // Create the SwiftUI tree only while it is visible so inactive hosts do not retain one each.
    let hostingController = UIHostingController(
      rootView: VirtualKeyboardView(touchSession: vm.touchSession)
    )
    // The first measurement can use the previous orientation's height until onAppear updates it.
    // Invalidate UIKit's intrinsic size when SwiftUI publishes the corrected height.
    // Regression test (iPhone 17 simulator): dismiss the Chinese keyboard in landscape,
    // rotate to normal portrait, then reopen it. Verify the toolbar and bottom row aren't clipped.
    hostingController.sizingOptions = .intrinsicContentSize
    hostingController.view.translatesAutoresizingMaskIntoConstraints = false
    hostingController.view.backgroundColor = .clear
    self.hostingController = hostingController

    addChild(hostingController)
    view.addSubview(hostingController.view)
    hostingConstraints = [
      hostingController.view.topAnchor.constraint(equalTo: view.topAnchor),
      hostingController.view.bottomAnchor.constraint(equalTo: view.bottomAnchor),
      hostingController.view.leadingAnchor.constraint(equalTo: view.leadingAnchor),
      hostingController.view.trailingAnchor.constraint(equalTo: view.trailingAnchor),
    ]
    NSLayoutConstraint.activate(hostingConstraints)
    hostingController.didMove(toParent: self)
  }

  private func cancelKeysReadyTimers() {
    keysDimTimer?.invalidate()
    keysDimTimer = nil
    keysFallbackTimer?.invalidate()
    keysFallbackTimer = nil
  }

  // A touch before viewDidAppear has no safe destination, and one in a field without an
  // identifier has none the engine could use. Non-switch keys refuse touches and leave VoiceOver
  // until a document is focused (or the unidentified-field bound fires), keeping the
  // keyboard-switch key usable from the first frame. Dim only if that takes longer than
  // keysDimDelay so normal openings and short gaps never flicker.
  private func setKeysReady(_ ready: Bool) {
    keysReady = ready
    cancelKeysReadyTimers()
    guard Self.keysOwner === self else { return }
    if ready {
      vm.setKeysReady(true, dimmed: false)
      return
    }
    vm.setKeysReady(false, dimmed: false)
    guard isAwaitingAppearance || hasAppearedForCurrentAppearance else { return }
    let generation = appearanceGeneration
    let timer = Timer(timeInterval: Self.keysDimDelay, repeats: false) { [weak self] _ in
      MainActor.assumeIsolated {
        guard let self, self.appearanceGeneration == generation, !self.keysReady,
          Self.keysOwner === self
        else { return }
        self.keysDimTimer = nil
        vm.setKeysReady(false, dimmed: true)
      }
    }
    RunLoop.main.add(timer, forMode: .common)
    keysDimTimer = timer
  }

  private func scheduleKeysReadyFallback() {
    keysFallbackTimer?.invalidate()
    keysFallbackTimer = nil
    let generation = appearanceGeneration
    let timer = Timer(timeInterval: Self.keysFallbackReadyDelay, repeats: false) { [weak self] _ in
      MainActor.assumeIsolated {
        guard let self, self.appearanceGeneration == generation,
          self.hasAppearedForCurrentAppearance, !self.keysReady
        else { return }
        self.keysFallbackTimer = nil
        let documentIdentifier = self.currentDocumentIdentifier()
        if !documentIdentifier.isEmpty {
          self.updateInputDocument(documentIdentifier)
          if self.keysReady { return }
        }
        if self.inputQueue.hasInFlightReplay {
          // The engine still owes an answer for earlier keys. If this is the same field after
          // all, text typed directly now would land in front of that answer.
          self.scheduleKeysReadyFallback()
          return
        }
        // The wait for the earlier field ends here, before anything is typed into this one.
        self.discardQueuedInputEvents(reason: .unprovedOrigin)
        self.leaveFocusedDocument()
        self.unidentifiedFieldReady = true
        self.setKeysReady(true)
        logLatency("keys_ready_without_document")
      }
    }
    RunLoop.main.add(timer, forMode: .common)
    keysFallbackTimer = timer
  }

  // The field on screen has no identifier, so no new press is queued for it. The keys follow the
  // rule of a first appearance: scheduleKeysReadyFallback decides when direct typing starts. Until
  // then the engine keeps the earlier field focused and keys pressed there keep waiting for its
  // identifier, so a composition and fast typing survive a short gap in the same field.
  private func holdKeysForUnidentifiedField() {
    // Direct typing goes on only while no earlier key waits: it must not overtake one that was
    // pressed when the field was known.
    if unidentifiedFieldReady, focusedDocumentIdentifier == nil, !inputQueue.hasPendingEvents,
      !inputQueue.hasInFlightReplay
    {
      return
    }
    guard keysFallbackTimer == nil else { return }
    unidentifiedFieldReady = false
    setKeysReady(false)
    scheduleKeysReadyFallback()
  }

  // Asked by a key touched while the keys are not ready. It changes nothing: a press that would
  // be refused gives no feedback, and one whose field has just become known is accepted without
  // waiting for the next poll.
  private func canAcceptTouch() -> Bool {
    acceptsFcitxCommands && hasAppearedForCurrentAppearance && !isAwaitingAppearance
      && !currentDocumentIdentifier().isEmpty
  }

  private func uninstallHostingController() {
    guard let hostingController else { return }

    hostingController.willMove(toParent: nil)
    NSLayoutConstraint.deactivate(hostingConstraints)
    hostingConstraints.removeAll()
    hostingController.view.removeFromSuperview()
    hostingController.removeFromParent()
    self.hostingController = nil
  }

  @discardableResult
  private func answerFullAccessProbe(_ textBefore: String?) -> Bool {
    guard hasAppearedForCurrentAppearance,
      let textBefore, let probe = TinyPYFullAccessProbe(text: textBefore),
      hostTextSelected()?.isEmpty != false, hostTextAfter()?.isEmpty != false
    else {
      lastFullAccessProbeAnswer = nil
      return false
    }
    // The field still holds only the probe: nothing was answered yet, or the answer was lost
    // because the app's field was not ready. Answer again, at most once a second.
    let now = DispatchTime.now()
    if let lastFullAccessProbeAnswer, lastFullAccessProbeAnswer.token == probe.token,
      now < lastFullAccessProbeAnswer.retryAt
    {
      return true
    }
    lastFullAccessProbeAnswer = (probe.token, now + 1)
    textDocumentProxy.insertText(probe.answer(fullAccess: hasFullAccess))
    return true
  }

  private func logQueuedInputDrop(
    _ dropped: QueuedInputDrop?, clearedPriorQueue: Bool = false
  ) {
    guard let dropped, dropped.count > 0 else { return }
    if queuedClipboardSuggestionText != nil,
      clearedPriorQueue || !inputQueue.hasPendingEvents
    {
      queuedClipboardSuggestionText = nil
      vm.completeClipboardSuggestion(inserted: false)
    }
    let line =
      "event=appearance_cancelled reason=\(dropped.reason.rawValue)"
      + " queue_dropped=\(dropped.count) queue_reason=\(dropped.reason.rawValue)"
    latencyLogger.notice("\(line, privacy: .public)")
  }

  private func handleHostChangeSignal(_ signal: QueuedHostChangeSignal) {
    guard inputQueue.hasPendingEvents else { return }
    let snapshot = hasAppearedForCurrentAppearance ? currentDocumentSnapshot() : nil
    logQueuedInputDrop(inputQueue.noteHostChange(signal, snapshot: snapshot))
  }

  private var canRunDirectProxyEdit: Bool {
    acceptsFcitxCommands && hasAppearedForCurrentAppearance
      && !inputQueue.hasPendingEvents
      && !inputQueue.blocksNewInput(for: currentDocumentIdentifier())
  }

  private func clearInFlightClipboardSuggestion() {
    guard inFlightClipboardSuggestionText != nil else { return }
    inFlightClipboardSuggestionText = nil
    vm.completeClipboardSuggestion(inserted: false)
  }

  private func recordOwnDocumentContext() {
    guard hasAppearedForCurrentAppearance, let state = documentState, !state.identifier.isEmpty
    else { return }
    let hasText =
      state.contextBeforeInput?.isEmpty == false || state.selectedText?.isEmpty == false
      || state.contextAfterInput?.isEmpty == false
    let context = QueuedDocumentContext(
      hasText: hasText ? true : nil,
      contextBeforeInput: state.contextBeforeInput,
      selectedText: state.selectedText,
      contextAfterInput: state.contextAfterInput
    )
    inputQueue.noteOwnDocumentContext(
      QueuedDocumentSnapshot(identifier: state.identifier, context: context)
    )
  }

  private func finishEnqueue(
    _ outcome: QueuedInputEnqueueOutcome, afterAppear: Bool
  ) -> (Bool, Bool) {
    switch outcome {
    case .ignored:
      if activeClipboardSuggestionText != nil { vm.completeClipboardSuggestion(inserted: false) }
      return (afterAppear || !acceptsFcitxCommands, false)
    case .dispatchDirectly:
      return (false, false)
    case .queued(let dropped, let shouldResolve):
      logQueuedInputDrop(dropped, clearedPriorQueue: dropped != nil)
      if let suggestion = activeClipboardSuggestionText {
        queuedClipboardSuggestionText = suggestion
      }
      return (true, shouldResolve)
    case .refused(let dropped):
      logQueuedInputDrop(dropped)
      if activeClipboardSuggestionText != nil { vm.completeClipboardSuggestion(inserted: false) }
      return (true, false)
    }
  }

  private func enqueueInputEvent(_ action: QueuedInputEvent) -> Bool {
    if isAwaitingAppearance {
      let outcome = inputQueue.enqueue(
        action, snapshot: nil, focusedDocumentIdentifier: focusedDocumentIdentifier)
      return finishEnqueue(outcome, afterAppear: false).0
    }
    guard acceptsFcitxCommands else {
      if activeClipboardSuggestionText != nil { vm.completeClipboardSuggestion(inserted: false) }
      return true
    }
    let documentIdentifier = currentDocumentIdentifier()
    lastCheckedDocumentIdentifier = documentIdentifier
    if documentIdentifier.isEmpty {
      holdKeysForUnidentifiedField()
      if unidentifiedFieldReady, case .keyPressed(_, _, 0) = action { return false }
    }
    if !inputQueue.hasPendingEvents, !inputQueue.blocksNewInput(for: documentIdentifier) {
      if action.isDirectInsert
        || (focusedDocumentIdentifier == documentIdentifier && !documentIdentifier.isEmpty)
      {
        return false
      }
    }
    let snapshot = QueuedDocumentSnapshot(identifier: documentIdentifier, context: .empty)
    let outcome = inputQueue.enqueue(
      action, snapshot: snapshot, focusedDocumentIdentifier: focusedDocumentIdentifier)
    let (handled, shouldResolve) = finishEnqueue(outcome, afterAppear: true)
    if shouldResolve { updateInputDocument(documentIdentifier) }
    return handled
  }

  @discardableResult
  private func discardQueuedInputEvents(reason: QueuedInputDropReason) -> Int {
    guard let dropped = inputQueue.discard(reason: reason) else { return 0 }
    logQueuedInputDrop(dropped)
    return dropped.count
  }

  private func applyQueuedResolution(_ resolution: QueuedInputResolution)
    -> (replayed: Int, dropped: Int)
  {
    switch resolution {
    case .noAction, .waiting:
      return (0, 0)
    case .focusOnly(let documentIdentifier):
      focusInputContext(documentIdentifier)
      Fcitx.resetInput(program, documentIdentifier)
      return (0, 0)
    case .dropped(let dropped):
      logQueuedInputDrop(dropped)
      return (0, dropped.count)
    case .droppedAndFocus(let dropped, let documentIdentifier):
      logQueuedInputDrop(dropped)
      focusInputContext(documentIdentifier)
      Fcitx.resetInput(program, documentIdentifier)
      return (0, dropped.count)
    case .replay(let replay):
      if replay.needsFocus {
        focusInputContext(replay.documentIdentifier)
        Fcitx.resetInput(program, replay.documentIdentifier)
      }
      var state = replay.snapshot.map { snapshot in
        UndoRedoDocumentState(
          identifier: snapshot.identifier,
          contextBeforeInput: snapshot.context.contextBeforeInput,
          selectedText: snapshot.context.selectedText,
          contextAfterInput: snapshot.context.contextAfterInput)
      }
      var dispatchedAsync = false
      for event in replay.events {
        switch event {
        case .keyPressed(let key, let code, let modifiers):
          submitKey(
            key, code, modifiers, documentSnapshot: state,
            expectedDocumentIdentifier: replay.documentIdentifier)
          dispatchedAsync = true
        case .forwardKey(let key, let code):
          inputQueue.noteDispatchedEvent(
            documentIdentifier: replay.documentIdentifier, event: event)
          if dispatchedAsync {
            if code.isEmpty, queuedClipboardSuggestionText == key {
              queuedClipboardSuggestionText = nil
              inFlightClipboardSuggestionText = key
            }
            Fcitx.forwardQueuedKey(program, replay.documentIdentifier, key, code)
          } else {
            Fcitx.resetInput(program, replay.documentIdentifier)
            performForwardedKey(key, code)
            state = nil
            if code.isEmpty, queuedClipboardSuggestionText == key {
              queuedClipboardSuggestionText = nil
              vm.completeClipboardSuggestion(inserted: true)
            }
          }
        case .commitCandidatesThenInsert(let inputContext, let text):
          commitPanelCandidatesThenInsert(inputContext, text)
          dispatchedAsync = true
        }
      }
      if dispatchedAsync {
        trackEngineWork(for: replay.documentIdentifier)
      }
      return (replay.events.count, 0)
    }
  }

  private func replayQueuedInputEvents(for documentIdentifier: String, isProbe: Bool = false)
    -> (replayed: Int, dropped: Int)
  {
    if inputQueue.phase == .awaitingAppearance {
      // The closure runs while the gate is being modified: it may read the host, never inputQueue.
      let resolution = inputQueue.didAppear(
        generation: appearanceGeneration,
        acceptsInput: acceptsFcitxCommands,
        isProbe: isProbe,
        focusedDocumentIdentifier: focusedDocumentIdentifier
      ) {
        currentDocumentSnapshot()
      }
      return applyQueuedResolution(resolution)
    }
    if isProbe || !acceptsFcitxCommands {
      let reason: QueuedInputDropReason = isProbe ? .fullAccessProbe : .configSync
      return (0, discardQueuedInputEvents(reason: reason))
    }
    let snapshot = QueuedDocumentSnapshot(identifier: documentIdentifier, context: .empty)
    // The closure runs while the gate is being modified: it may read the host, never inputQueue.
    let resolution = inputQueue.resolve(
      snapshot: snapshot,
      focusedDocumentIdentifier: focusedDocumentIdentifier
    ) {
      QueuedDocumentSnapshot(identifier: currentDocumentIdentifier(), context: .empty)
    }
    return applyQueuedResolution(resolution)
  }

  private func updateInputDocument(_ documentIdentifier: String) {
    guard acceptsFcitxCommands else { return }
    guard !documentIdentifier.isEmpty else {
      holdKeysForUnidentifiedField()
      return
    }
    if documentIdentifier != traitsDocumentIdentifier || inputTraitsReadFailed
      || verifiedInputTraits?.keyboardType == nil
    {
      refreshInputTraits(for: documentIdentifier)
    }
    if focusedDocumentIdentifier == nil || inputQueue.hasPendingEvents {
      let queue = replayQueuedInputEvents(for: documentIdentifier)
      if queue.replayed > 0 {
        latencyLogger.notice(
          "event=appearance_input_replayed queue_replayed=\(queue.replayed, privacy: .public)")
      }
    }
    if focusedDocumentIdentifier != nil, !isAwaitingAppearance {
      unidentifiedFieldReady = false
      if !keysReady { setKeysReady(true) }
    }
  }

  override func viewWillAppear(_ animated: Bool) {
    viewWillAppearUptimeNanoseconds = DispatchTime.now().uptimeNanoseconds
    appearanceGeneration &+= 1
    engineRelease.cancel()
    engineRelease = EngineRelease()
    isAwaitingAppearance = true
    hasAppearedForCurrentAppearance = false
    acceptsFcitxCommands = false
    unidentifiedFieldReady = false
    clearInFlightClipboardSuggestion()
    logQueuedInputDrop(inputQueue.willAppear(generation: appearanceGeneration))
    lastFullAccessProbeAnswer = nil
    logLatency("view_will_appear")
    FCITX_INFO("viewWillAppear \(self.uuid)")
    SwiftFrontend.setClient(self)
    KeyboardUI.setClient(self)
    inputModeSwitchController = self
    Self.keysOwner = self
    vm.canAcceptTouch = { [weak self] in
      self?.canAcceptTouch() ?? false
    }
    vm.refreshVoiceKey(fullAccess: hasFullAccess)
    attachVoiceRuntime()
    // UIKit's proxy crashed inside viewWillAppear on 2026-12-03 and 2026-12-04 (iOS 27 simulator).
    // Set presentation before mounting SwiftUI. Read the actual traits in viewDidAppear.
    applyNeutralInputTraits()
    vm.clearInputPanel()
    vm.beginTouchSession()
    // Mounting in viewDidLoad instead causes a layout shift.
    installHostingController()
    setKeysReady(false)
    noteStorageModeChange()
    Task { await vm.refreshClipboard() }
    super.viewWillAppear(animated)
    if appGroupAvailable {
      if removeFile(appGroupTmp.appendingPathComponent("\(Self.keyboard).reload")) {
        FCITX_INFO("Reload accepted")
        reload()
      }
    }
    logLatency("view_will_appear_finished")
  }

  override func viewDidAppear(_ animated: Bool) {
    super.viewDidAppear(animated)
    guard isAwaitingAppearance else { return }
    hasAppearedForCurrentAppearance = true
    refreshNextKeyboardKey()
    let now = DispatchTime.now().uptimeNanoseconds
    let delayMilliseconds =
      Double(now - viewWillAppearUptimeNanoseconds) / 1_000_000.0
    logLatency("view_did_appear")
    let documentIdentifier = currentDocumentIdentifier()
    let initialSnapshot = QueuedDocumentSnapshot(
      identifier: documentIdentifier,
      context: currentDocumentContext())
    inputQueue.bindAppearingDocument(generation: appearanceGeneration, snapshot: initialSnapshot)
    let textBefore = initialSnapshot.context.contextBeforeInput
    if !appGroupAvailable,
      let textBefore,
      textBefore.hasPrefix(syncConfigMagicText)
    {
      // In sync config context.
      // Focusing this document makes FocusGroup drop any previously active context; focusing it
      // out below then leaves the group without an active context during config sync.
      Fcitx.focusIn(program, documentIdentifier)
      Fcitx.focusOut(program, documentIdentifier)
      textDocumentProxy.insertText(hasFullAccess ? syncConfigFullAccess : syncConfigNoFullAccess)
      if hasFullAccess {
        vm.keyboardDisplayName = getKeyboardDisplayName(Bundle.main.bundleURL)
        syncConfig()
      } else {
        vm.setDisplayMode(.syncPending)
      }
      vm.setInputLayoutShown(true)
    } else {
      acceptsFcitxCommands = true
      refreshInputTraits(for: documentIdentifier)
      // The notice lies over the candidate bar, so it must never outlive its welcome: shown
      // once after each switch to off (the marker survives a new keyboard process), gone
      // after a few seconds, and gone at the first key (ViewModel.setCandidates).
      let noticeMarker = documents.appendingPathComponent(".tinypy-private-notice-shown")
      let noticeShown = FileManager.default.fileExists(atPath: noticeMarker.path)
      let sharedBefore = rimeDataMigration.hasSharedSnapshot
      if hasFullAccess {
        if noticeShown {
          try? FileManager.default.removeItem(at: noticeMarker)
        }
        Self.showedPrivateDataNotice = false
      } else if !Self.showedPrivateDataNotice && !noticeShown && sharedBefore {
        Self.showedPrivateDataNotice = true
        FileManager.default.createFile(atPath: noticeMarker.path, contents: nil)
        Self.privateDataNoticeGeneration &+= 1
        let generation = Self.privateDataNoticeGeneration
        vm.showPrivateRimeDataNotice = true
        DispatchQueue.main.asyncAfter(deadline: .now() + 6) {
          guard generation == KeyboardViewController.privateDataNoticeGeneration,
            vm.showPrivateRimeDataNotice
          else { return }
          vm.showPrivateRimeDataNotice = false
        }
      }
    }
    startDocumentPolling()
    let isProbe = answerFullAccessProbe(hostTextBefore())
    isAwaitingAppearance = false
    let queue = replayQueuedInputEvents(for: documentIdentifier, isProbe: isProbe)
    // Config sync replaces the keys with its own status and controls.
    if !acceptsFcitxCommands || focusedDocumentIdentifier != nil {
      unidentifiedFieldReady = false
      setKeysReady(true)
    } else {
      scheduleKeysReadyFallback()
    }
    // Not in viewWillAppear: with Full Access on it waits for the engine's thread, on the main
    // thread, in the longest stretch of a cold start (viewWillAppear to the first frame, a
    // median of 0.42 s on the simulators of 2026-12-04).
    if acceptsFcitxCommands {
      startClipboardMonitoring()
      VoiceRuntime.shared.appear()
    }
    var gapLine =
      "event=view_did_appear_gap_ms t_ns=\(now) delay_ms=\(delayMilliseconds)"
      + " queue_replayed=\(queue.replayed) queue_dropped=\(queue.dropped)"
    if queue.dropped > 0, let reason = inputQueue.lastDropReason {
      gapLine += " queue_reason=\(reason.rawValue)"
    }
    latencyLogger.notice("\(gapLine, privacy: .public)")
  }

  override func viewWillDisappear(_ animated: Bool) {
    FCITX_INFO("viewWillDisappear \(self.uuid)")
    // The host app may be closing. Stay awake until the engine has closed the word store: in
    // deinit, or below when UIKit keeps this controller.
    engineRelease.hold(atMost: 5)
    appearanceGeneration &+= 1
    let hiddenGeneration = appearanceGeneration
    DispatchQueue.main.asyncAfter(deadline: .now() + Self.hiddenSessionDelay) { [weak self] in
      guard let self, self.countedAsLive, self.appearanceGeneration == hiddenGeneration
      else { return }
      // The next focus makes a new input context, as it does for a new document.
      self.releaseEngine()
    }
    isAwaitingAppearance = false
    hasAppearedForCurrentAppearance = false
    acceptsFcitxCommands = false
    unidentifiedFieldReady = false
    if Self.keysOwner === self {
      vm.canAcceptTouch = nil
      vm.clearActiveTouches()
    }
    setKeysReady(false)
    clearInFlightClipboardSuggestion()
    logQueuedInputDrop(inputQueue.willDisappear(generation: appearanceGeneration))
    if let focusedDocumentIdentifier {
      Fcitx.focusOut(program, focusedDocumentIdentifier)
      self.focusedDocumentIdentifier = nil
    }
    stopDocumentPolling()
    super.viewWillDisappear(animated)
    vm.showPrivateRimeDataNotice = false
    if hasFullAccess { mirrorRimeBlacklist(force: true) }
    inputTraitsReadFailed = false
    stopClipboardMonitoring()
    vm.hideClipboardSuggestion()
    VoiceRuntime.shared.disappear(ownerID: uuid)
    uninstallHostingController()
  }

  deinit {
    if countedAsLive {
      engineRelease.cancel()
      engineRelease = EngineRelease()
      engineRelease.hold(atMost: 5)
      let closed = ContinuousClock.now
      releaseEngine { Self.restartIfHeavy(closed: closed) }
      Self.liveControllerCount -= 1
      FCITX_INFO("deinit \(self.uuid) liveControllers=\(Self.liveControllerCount)")
    }
  }

  nonisolated private func releaseEngine(then last: (@MainActor @Sendable () -> Void)? = nil) {
    engineRelease.destroyInputContext(
      using: { done, context in Fcitx.destroyInputContext(uuid, done, context) }, then: last)
  }

  /// Ends the process when no keyboard exists, its word store is closed and it has grown too large.
  private static func restartIfHeavy(closed: ContinuousClock.Instant) {
    // Late means iOS suspended the process in between: a new keyboard may be about to appear.
    guard liveControllerCount == 0, ContinuousClock.now - closed < .seconds(1),
      let footprint = currentMemoryFootprint(), footprint > restartFootprint
    else { return }
    FCITX_INFO("restart while hidden: footprint=\(footprint >> 20) MiB")
    fflush(nil)
    _exit(EXIT_SUCCESS)
  }

  override func viewWillLayoutSubviews() {
    FCITX_INFO("viewWillLayoutSubviews \(self.uuid)")
    // Size the keyboard by the screen it is on: on an iPhone Duo `UIScreen.main` can be the
    // folded cover screen while the keyboard is on the inner one.
    let screen = view.window?.windowScene?.screen.bounds
    setKeyboardScreenBounds(screen)
    if screen != lastLoggedScreen || view.bounds.width != lastLoggedWidth {
      lastLoggedScreen = screen
      lastLoggedWidth = view.bounds.width
      let main = UIScreen.main.bounds
      let shown = screen.map { "\($0.width)x\($0.height)" } ?? "none"
      // needsInputModeSwitchKey is read only once the view has appeared.
      let globe = hasAppearedForCurrentAppearance ? "\(!needsInputModeSwitchKey)" : "unread"
      FCITX_INFO(
        "layout screen=\(shown) main=\(main.width)x\(main.height)"
          + " view=\(view.bounds.width)x\(view.bounds.height)"
          + " systemGlobe=\(globe)"
      )
    }
    super.viewWillLayoutSubviews()
    // Unfolding or folding an iPhone Duo lays the keyboard out again, and iOS may start or stop
    // drawing its own globe below the keys at that point.
    refreshNextKeyboardKey()
  }

  /// Shows the keyboard's own switch key where iOS draws no globe below the keys. Read only
  /// once the view has appeared, like the other host-dependent values read here.
  private var lastLoggedScreen: CGRect?
  private var lastLoggedWidth: CGFloat = -1

  private func refreshNextKeyboardKey() {
    // A layout pass of an earlier controller must not take the key back from its successor.
    guard Self.keysOwner === self, hasAppearedForCurrentAppearance, hostingController != nil
    else { return }
    inputModeSwitchController = self
    vm.setNextKeyboardKeyShown(needsInputModeSwitchKey)
  }

  override func selectionWillChange(_ textInput: UITextInput?) {
    super.selectionWillChange(textInput)
    handleHostChangeSignal(.selectionWillChange)
  }

  override func selectionDidChange(_ textInput: UITextInput?) {
    super.selectionDidChange(textInput)
    VoiceRuntime.shared.clearUndo()
    handleHostChangeSignal(.selectionDidChange)
    guard !isAwaitingAppearance, acceptsFcitxCommands else { return }
    updateInputDocument(currentDocumentIdentifier())
  }

  override func textWillChange(_ textInput: UITextInput?) {
    super.textWillChange(textInput)
    handleHostChangeSignal(.textWillChange)
  }

  override func textDidChange(_ textInput: UITextInput?) {
    super.textDidChange(textInput)
    VoiceRuntime.shared.clearUndo()
    handleHostChangeSignal(.textDidChange)
    guard hasAppearedForCurrentAppearance else { return }
    guard !isAwaitingAppearance else { return }
    if hostingController != nil,
      answerFullAccessProbe(hostTextBefore())
    {
      discardQueuedInputEvents(reason: .fullAccessProbe)
      return
    }
    if acceptsFcitxCommands {
      updateInputDocument(currentDocumentIdentifier())
    }
    // The app has just changed the document's contents, the document context has been updated.
    updateTextIsEmpty()
  }

  // The dispatcher posts this completion to the main queue after all earlier document
  // callbacks. Use one fence per ordinary submission or complete replay batch.
  private func trackEngineWork(for documentIdentifier: String) {
    let replayID = inputQueue.beginReplay(for: documentIdentifier)
    Fcitx.finishQueuedReplay(program, replayID)
  }

  public func keyPressed(_ key: String, _ code: String, _ modifiers: UInt32 = 0) {
    VoiceRuntime.shared.dismissTransientStatus()
    if enqueueInputEvent(.keyPressed(key, code, modifiers)) { return }
    // The host gives no documentIdentifier and the fallback bound has elapsed: the key acts now,
    // on the field on screen, instead of being queued or dropped.
    if unidentifiedFieldReady, lastCheckedDocumentIdentifier.isEmpty {
      vm.dismissCandidateActionNotice()
      performForwardedKey(key, code)
      return
    }
    submitKey(key, code, modifiers)
  }

  private func submitKey(
    _ key: String, _ code: String, _ modifiers: UInt32,
    documentSnapshot: UndoRedoDocumentState? = nil,
    expectedDocumentIdentifier: String? = nil
  ) {
    guard acceptsFcitxCommands else { return }
    let state = documentSnapshot ?? currentDocumentState()
    guard !state.identifier.isEmpty else { return }
    // The host can switch fields between the last check and this read.
    if state.identifier != (expectedDocumentIdentifier ?? lastCheckedDocumentIdentifier) {
      logQueuedInputDrop(QueuedInputDrop(count: 1, reason: .documentChanged))
      return
    }
    let (surroundingText, documentIdentifier, shouldReset) = surroundingTextForInputEvent(state)
    vm.dismissCandidateActionNotice()
    focusedDocumentIdentifier = documentIdentifier
    // After the comparison above, which asks about the key press before this one.
    lastKeyPressUptime = DispatchTime.now().uptimeNanoseconds
    Fcitx.processKey(
      program, documentIdentifier, key, code, modifiers, surroundingText.text,
      surroundingText.cursor,
      surroundingText.anchor, shouldReset)
    inputQueue.noteDispatchedEvent(
      documentIdentifier: documentIdentifier, event: .keyPressed(key, code, modifiers))
    if expectedDocumentIdentifier == nil {
      trackEngineWork(for: documentIdentifier)
    }
  }

  public func forwardKey(_ key: String, _ code: String) {
    VoiceRuntime.shared.dismissTransientStatus()
    let suggestion = vm.takePendingClipboardSuggestion() ? key : nil
    guard !key.isEmpty || !code.isEmpty else {
      if suggestion != nil { vm.completeClipboardSuggestion(inserted: false) }
      return
    }
    activeClipboardSuggestionText = suggestion
    defer { activeClipboardSuggestionText = nil }
    if enqueueInputEvent(.forwardKey(key, code)) { return }
    guard acceptsFcitxCommands, hasAppearedForCurrentAppearance else {
      if suggestion != nil { vm.completeClipboardSuggestion(inserted: false) }
      return
    }
    let documentIdentifier = lastCheckedDocumentIdentifier
    if !documentIdentifier.isEmpty {
      if focusedDocumentIdentifier != documentIdentifier {
        focusInputContext(documentIdentifier)
        Fcitx.resetInput(program, documentIdentifier)
        if documentIdentifier != traitsDocumentIdentifier {
          refreshInputTraits(for: documentIdentifier)
        }
      }
      inputQueue.noteDispatchedEvent(
        documentIdentifier: documentIdentifier, event: .forwardKey(key, code))
    }
    performForwardedKey(key, code)
    if suggestion != nil { vm.completeClipboardSuggestion(inserted: true) }
  }

  public func deliverForwardedKey(_ key: String, _ code: String) {
    guard acceptsFcitxCommands, hasAppearedForCurrentAppearance else { return }
    guard !key.isEmpty || !code.isEmpty else { return }
    performForwardedKey(key, code)
    if code.isEmpty, inFlightClipboardSuggestionText == key {
      inFlightClipboardSuggestionText = nil
      vm.completeClipboardSuggestion(inserted: true)
    }
  }

  public func finishQueuedReplay(_ replayID: UInt64) {
    guard inputQueue.finishReplay(replayID) else { return }
    clearInFlightClipboardSuggestion()
    guard acceptsFcitxCommands, hasAppearedForCurrentAppearance,
      inputQueue.hasPendingEvents
    else { return }
    updateInputDocument(currentDocumentIdentifier())
  }

  public func commitCandidatesThenInsert(_ inputContext: String, _ text: String) {
    VoiceRuntime.shared.dismissTransientStatus()
    guard !inputContext.isEmpty, !text.isEmpty else { return }
    if enqueueInputEvent(.commitCandidatesThenInsert(inputContext, text)) { return }
    guard acceptsFcitxCommands, hasAppearedForCurrentAppearance else { return }
    commitPanelCandidatesThenInsert(inputContext, text)
    trackEngineWork(for: lastCheckedDocumentIdentifier)
  }

  private func performForwardedKey(_ key: String, _ code: String) {
    // documentContextBeforeInput could be all text or text in current line before cursor.
    // In the latter case, it will be '\n' (in Messages/Telegram) or '\r' (in 微信/Tim,
    // which mainly uses \n to trigger send).
    // if caret is at the start of a non-first line.
    // documentContextAfterInput is always nil if caret is at the end of a line.
    switch code {
    case "ArrowDown":
      guard !isArrowDownMovementInProgress else { return }
      arrowUpGeneration &+= 1
      isArrowUpMovementInProgress = false
      isChangingLines = false
      isArrowDownMovementInProgress = true
      arrowDownGeneration &+= 1
      let generation = arrowDownGeneration
      let contextAfterInput = hostTextAfter() ?? ""
      let offset = lastLine(hostTextBefore() ?? "").count
      let step = firstLine(contextAfterInput).utf16.count
      textDocumentProxy.adjustTextPosition(byCharacterOffset: step)
      // No delay is needed for subsequent adjustTextPosition.
      scheduleForCurrentDocument {
        guard self.arrowDownGeneration == generation else { return }
        // Move to the start of next line if it exists. If combined with the previous step,
        // it fails when the caret is on the last line.
        self.textDocumentProxy.adjustTextPosition(byCharacterOffset: 1)
        // Must have a delay, otherwise documentContextAfterInput won't update.
        self.scheduleForCurrentDocument(after: 0.1) {
          guard self.arrowDownGeneration == generation else { return }
          self.isChangingLines = self.isStartOfNonFirstLine()
          guard self.isChangingLines else {
            self.isArrowDownMovementInProgress = false
            return
          }
          let textAfter = self.hostTextAfter() ?? ""
          let column = min(offset, firstLine(textAfter).count)
          self.textDocumentProxy.adjustTextPosition(
            byCharacterOffset: textAfter.prefix(column).utf16.count)
          self.isChangingLines = false
          self.isArrowDownMovementInProgress = false
          self.resetUndoRedoForCurrentDocument()
        }
      }
    case "ArrowLeft":
      let textBefore = hostTextBefore() ?? ""
      let changesLine = isStartOfNonFirstLine()
      textDocumentProxy.adjustTextPosition(
        byCharacterOffset: -max(1, textBefore.suffix(1).utf16.count))
      if changesLine {
        resetUndoRedoForCurrentDocument()
      }
    case "ArrowRight":
      let textAfter = hostTextAfter() ?? ""
      textDocumentProxy.adjustTextPosition(
        byCharacterOffset: max(1, textAfter.prefix(1).utf16.count))
      scheduleForCurrentDocument(after: 0.1) {
        if self.isStartOfNonFirstLine() {
          self.resetUndoRedoForCurrentDocument()
        }
      }
    case "ArrowUp":
      guard !isArrowUpMovementInProgress else { return }
      arrowDownGeneration &+= 1
      isArrowDownMovementInProgress = false
      isChangingLines = false
      isArrowUpMovementInProgress = true
      arrowUpGeneration &+= 1
      let generation = arrowUpGeneration
      let contextBeforeInput = hostTextBefore() ?? ""
      let textBefore = lastLine(contextBeforeInput)
      let offset = textBefore.count
      textDocumentProxy.adjustTextPosition(byCharacterOffset: -textBefore.utf16.count)
      scheduleForCurrentDocument(after: 0.1) {
        guard self.arrowUpGeneration == generation else { return }
        self.isChangingLines = self.isStartOfNonFirstLine()
        // Move to the end of previous line if exists.
        self.textDocumentProxy.adjustTextPosition(byCharacterOffset: -1)
        guard self.isChangingLines else {
          self.isArrowUpMovementInProgress = false
          return
        }
        // Must have a delay, otherwise previousLineLength may always be 0.
        self.scheduleForCurrentDocument(after: 0.1) {
          guard self.arrowUpGeneration == generation else { return }
          let textBefore = lastLine(self.hostTextBefore() ?? "")
          if textBefore.count > offset {
            self.textDocumentProxy.adjustTextPosition(
              byCharacterOffset:
                -textBefore.suffix(textBefore.count - offset).utf16.count)
          }
          self.isChangingLines = false
          self.isArrowUpMovementInProgress = false
          self.resetUndoRedoForCurrentDocument()
        }
      }
    case "Backspace":
      observeCurrentDocumentState()
      textDocumentProxy.deleteBackward()
      observeCurrentDocumentState()
      recordOwnDocumentContext()
      updateTextIsEmpty()
    case "End":
      let textAfter = hostTextAfter() ?? ""
      textDocumentProxy.adjustTextPosition(byCharacterOffset: firstLine(textAfter).utf16.count)
    case "Enter":
      commitString("\n")  // \r doesn't work in Safari address bar.
    case "Home":
      let textBefore = hostTextBefore() ?? ""
      textDocumentProxy.adjustTextPosition(byCharacterOffset: -lastLine(textBefore).utf16.count)
    default:
      if !key.isEmpty {
        commitString(key)
      }
    }
  }

  public func resetInput() {
    guard acceptsFcitxCommands, !inputQueue.hasPendingEvents, !inputQueue.hasInFlightReplay else {
      return
    }
    Fcitx.resetInput(program, currentDocumentIdentifier())
  }

  /// Drops next-word suggestions only. The engine checks after every earlier key, so pinyin that is
  /// still being composed is never lost.
  public func clearPredictions() {
    guard acceptsFcitxCommands, !inputQueue.hasPendingEvents, !inputQueue.hasInFlightReplay else {
      return
    }
    Fcitx.clearPredictions(program, currentDocumentIdentifier())
  }

  public func triggerUnicode() {
    guard acceptsFcitxCommands else { return }
    Fcitx.triggerUnicode(program, currentDocumentIdentifier())
  }

  public func triggerQuickPhrase() {
    guard acceptsFcitxCommands else { return }
    Fcitx.triggerQuickPhrase(program, currentDocumentIdentifier())
  }

  public func currentDocumentInfo() -> DocumentInfo {
    let documentIdentifier = currentDocumentIdentifier()
    return DocumentInfo(
      processStartTime: currentProcessStartTime(),
      capturedAt: Date(),
      processIdentifier: ProcessInfo.processInfo.processIdentifier,
      memoryFootprint: Self.currentMemoryFootprint(),
      availableMemory: UInt64(os_proc_available_memory()),
      currentDocumentIdentifier: documentIdentifier.isEmpty ? nil : documentIdentifier,
      keyboardType: keyboardTypeDescription(knownKeyboardType(readInputTraits())),
      documentContextBeforeInput: hostTextBefore(),
      selectedText: hostTextSelected(),
      documentContextAfterInput: hostTextAfter())
  }

  private static func currentMemoryFootprint() -> UInt64? {
    var info = task_vm_info_data_t()
    var count = mach_msg_type_number_t(
      MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<natural_t>.size)
    let result = withUnsafeMutablePointer(to: &info) {
      $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
        task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count)
      }
    }
    guard result == KERN_SUCCESS else { return nil }
    return info.phys_footprint
  }

  private func keyboardTypeDescription(_ keyboardType: UIKeyboardType?) -> String {
    guard let keyboardType else { return "nil" }

    let name: String
    switch keyboardType {
    case .default:
      name = "default"
    case .asciiCapable:
      name = "asciiCapable"
    case .numbersAndPunctuation:
      name = "numbersAndPunctuation"
    case .URL:
      name = "URL"
    case .numberPad:
      name = "numberPad"
    case .phonePad:
      name = "phonePad"
    case .namePhonePad:
      name = "namePhonePad"
    case .emailAddress:
      name = "emailAddress"
    case .decimalPad:
      name = "decimalPad"
    case .twitter:
      name = "twitter"
    case .webSearch:
      name = "webSearch"
    case .asciiCapableNumberPad:
      name = "asciiCapableNumberPad"
    @unknown default:
      name = "unknown"
    }
    return "\(name) (rawValue: \(keyboardType.rawValue))"
  }

  public func terminateExtension() {
    FCITX_INFO("Terminate keyboard extension \(self.uuid)")
    fflush(nil)
    // POSIX _exit terminates immediately without running Swift/C++ teardown, which makes
    // the next keyboard activation a deterministic cold start for memory measurements.
    _exit(EXIT_SUCCESS)
  }

  public func commitString(_ commit: String) {
    guard acceptsFcitxCommands, hasAppearedForCurrentAppearance else { return }
    if !hasMarkedText {
      observeCurrentDocumentState()
    }
    textDocumentProxy.insertText(commit)
    hasMarkedText = false
    observeCurrentDocumentState()
    recordOwnDocumentContext()
    updateTextIsEmpty()
  }

  private func attachVoiceRuntime() {
    VoiceRuntime.shared.attachHost(
      ownerID: uuid,
      currentDestination: { [weak self] in
        self?.currentVoiceDestination()
      },
      commit: { [weak self] text, expectedDestination, requireSameAppearance in
        self?.commitVoiceString(
          text,
          expectedDestination: expectedDestination,
          requireSameAppearance: requireSameAppearance
        ) ?? false
      }
    )
  }

  private func currentVoiceDestination() -> VoiceDestination? {
    guard acceptsFcitxCommands, hasAppearedForCurrentAppearance else { return nil }
    let documentIdentifier = currentDocumentIdentifier()
    guard !documentIdentifier.isEmpty,
      inputQueue.allowsVoiceAction(for: documentIdentifier)
    else { return nil }
    return VoiceDestination(
      documentIdentifier: documentIdentifier,
      appearanceGeneration: appearanceGeneration
    )
  }

  private func commitVoiceString(
    _ text: String, expectedDestination: VoiceDestination?, requireSameAppearance: Bool
  ) -> Bool {
    guard acceptsFcitxCommands, hasAppearedForCurrentAppearance else { return false }
    if let expected = expectedDestination {
      guard !expected.documentIdentifier.isEmpty else { return false }
      if requireSameAppearance, appearanceGeneration != expected.appearanceGeneration {
        return false
      }
      guard currentDocumentIdentifier() == expected.documentIdentifier else { return false }
    }
    guard let destination = currentVoiceDestination() else { return false }
    let hadMarkedText = hasMarkedText
    let readFailuresBefore = TinyPYProxyReadFailures()
    let previousSelected = hostTextSelected()
    let previousBefore = hostTextBefore()
    let previousAfter = hostTextAfter()
    let previousHasText = hostHasText()
    let preReadsSucceeded = TinyPYProxyReadFailures() == readFailuresBefore
    let previousBeforeKnown =
      preReadsSucceeded && (previousBefore != nil || previousHasText == false)
    commitString(text)
    let baseBefore = previousBefore ?? ""
    let expectedBefore = baseBefore + text
    guard !text.isEmpty, !hadMarkedText, !hasMarkedText, previousBeforeKnown,
      previousSelected?.isEmpty != false,
      currentVoiceDestination() == destination,
      hostTextSelected()?.isEmpty != false,
      let before = hostTextBefore(),
      before == expectedBefore,
      before.count == baseBefore.count + text.count,
      before.hasSuffix(text)
    else { return true }
    let after = hostTextAfter()
    guard TinyPYProxyReadFailures() == readFailuresBefore, after == previousAfter else {
      return true
    }
    VoiceRuntime.shared.offerUndo { [weak self] in
      guard let self else { return }
      var current = before
      var deleted = false
      for _ in text {
        let stepReadFailures = TinyPYProxyReadFailures()
        guard self.canRunDirectProxyEdit, !self.hasMarkedText,
          self.currentVoiceDestination() == destination,
          self.hostTextSelected()?.isEmpty != false,
          self.hostTextBefore() == current,
          self.hostTextAfter() == after,
          TinyPYProxyReadFailures() == stepReadFailures,
          current != baseBefore,
          current.hasPrefix(baseBefore)
        else { break }
        self.textDocumentProxy.deleteBackward()
        deleted = true
        let postDeleteFailures = TinyPYProxyReadFailures()
        let updated = self.hostTextBefore() ?? ""
        guard TinyPYProxyReadFailures() == postDeleteFailures else { break }
        if updated == baseBefore { break }
        guard updated.hasPrefix(baseBefore),
          updated.count < current.count,
          current.hasPrefix(updated)
        else { break }
        current = updated
      }
      guard deleted else { return }
      self.observeCurrentDocumentState()
      self.recordOwnDocumentContext()
      self.updateTextIsEmpty()
    }
    return true
  }

  public func deleteSurroundingText(_ offset: Int, _ size: Int) {
    guard acceptsFcitxCommands else { return }
    guard size > 0 else { return }

    if !hasMarkedText {
      observeCurrentDocumentState()
    }
    let state = currentDocumentState()
    let before = state.contextBeforeInput ?? ""
    let selected = state.selectedText ?? ""
    let text = before + selected + (state.contextAfterInput ?? "")
    let anchor = before.unicodeScalars.count
    let cursor = anchor + selected.unicodeScalars.count
    let start = cursor + offset
    let end = start + size
    guard
      start >= 0,
      end > start,
      let startPosition = position(in: text, atUnicodeScalarOffset: start),
      let endPosition = position(in: text, atUnicodeScalarOffset: end),
      let cursorPosition = position(in: text, atUnicodeScalarOffset: cursor),
      let anchorPosition = position(in: text, atUnicodeScalarOffset: anchor)
    else {
      return
    }

    var deletionCount = endPosition.characterOffset - startPosition.characterOffset
    if selected.isEmpty {
      textDocumentProxy.adjustTextPosition(
        byCharacterOffset: endPosition.utf16Offset - cursorPosition.utf16Offset)
    } else {
      // UITextDocumentProxy can't set an arbitrary selection. We can still delete a range that
      // contains the current selection by deleting the selection first, then its two sides.
      guard start <= anchor, end >= cursor else { return }
      textDocumentProxy.deleteBackward()
      deletionCount -= cursorPosition.characterOffset - anchorPosition.characterOffset
      textDocumentProxy.adjustTextPosition(
        byCharacterOffset: endPosition.utf16Offset - cursorPosition.utf16Offset)
    }

    for _ in 0..<deletionCount {
      textDocumentProxy.deleteBackward()
    }
    if hasMarkedText {
      documentState = currentDocumentState()
    } else {
      observeCurrentDocumentState()
    }
    recordOwnDocumentContext()
    updateTextIsEmpty()
  }

  public func carriageReturn() {
    guard acceptsFcitxCommands || isAwaitingAppearance else {
      logQueuedInputDrop(QueuedInputDrop(count: 1, reason: .uncertainSensitiveKey))
      return
    }
    clearPredictions()
    forwardKey("\r", "")
  }

  public func setPreedit(_ preedit: String, _ caret: Int) {
    guard acceptsFcitxCommands else { return }
    if !preedit.isEmpty && !hasMarkedText {
      observeCurrentDocumentState()
      hasMarkedText = true
    }
    markedText = preedit
    markedCaret = caret
    textDocumentProxy.setMarkedText(preedit, selectedRange: NSRange(location: caret, length: 0))
    documentState = currentDocumentState()
    if preedit.isEmpty {
      hasMarkedText = false
      observeCurrentDocumentState()
    }
    recordOwnDocumentContext()
  }

  private func writeToClipboard(_ text: String) {
    if hasFullAccess {
      // On a real device, this fails silently if Full Access is not granted. The simulator
      // works, which is misleading.
      UIPasteboard.general.string = text
    }
    let filteredText = String(cString: filterClipboardEntryCString(text))
    KeyboardViewController.clipboardText = filteredText
    vm.addClipboardEntry(filteredText)
  }

  private func startClipboardMonitoring() {
    guard pasteboardPollingTimer == nil, hasFullAccess, isClipboardMonitoringEnabled() else {
      return
    }

    let timer = Timer(timeInterval: Self.clipboardPollingInterval, repeats: true) {
      [weak self] _ in
      MainActor.assumeIsolated {
        self?.recordCurrentPasteboardContents()
      }
    }
    RunLoop.main.add(timer, forMode: .common)
    pasteboardPollingTimer = timer
  }

  private func stopClipboardMonitoring() {
    pasteboardPollingTimer?.invalidate()
    pasteboardPollingTimer = nil
  }

  private func recordCurrentPasteboardContents() {
    let pasteboard = UIPasteboard.general
    let changeCount = pasteboard.changeCount
    guard changeCount != Self.lastPasteboardChangeCount else { return }
    Self.lastPasteboardChangeCount = changeCount
    guard let text = pasteboard.string else { return }
    let sensitive = pasteboard.types.contains(concealedPasteboardType)

    let filteredText = String(cString: filterClipboardEntryCString(text))
    KeyboardViewController.clipboardText = filteredText
    vm.addClipboardEntry(filteredText, sensitive: sensitive)
  }

  public func cut() {
    guard canRunDirectProxyEdit else { return }
    if let text = hostTextSelected() {
      observeCurrentDocumentState()
      writeToClipboard(text)
      textDocumentProxy.deleteBackward()
      observeCurrentDocumentState()
      updateTextIsEmpty()
    }
  }

  public func copy() {
    guard acceptsFcitxCommands else { return }
    if let text = hostTextSelected() {
      writeToClipboard(text)
    }
  }

  public func paste() {
    guard acceptsFcitxCommands else { return }
    clearPredictions()
    if let text = UIPasteboard.general.string {
      forwardKey(text, "")
      // No need to store it, as when user turns off full access, system restarts keyboard.
    } else if !KeyboardViewController.clipboardText.isEmpty {
      forwardKey(KeyboardViewController.clipboardText, "")
    }
  }

  private func applyUndoRedoReplacement(_ replacement: UndoRedoReplacement)
    -> UndoRedoDocumentState?
  {
    let state = currentDocumentState()
    guard let line = state.lineForUndoRedo,
      replacement.range.lowerBound >= 0,
      replacement.range.upperBound <= line.text.count,
      replacement.finalCaret >= 0,
      replacement.finalCaret <= replacement.expectedText.count
    else {
      return nil
    }

    let selectedRange = line.selectionStart..<line.selectionEnd
    if !line.selectedText.isEmpty {
      if selectedRange == replacement.range {
        if replacement.text.isEmpty {
          textDocumentProxy.deleteBackward()
        } else {
          textDocumentProxy.insertText(replacement.text)
        }
      } else {
        // Collapse an unrelated selection at its end without changing the document text, then
        // apply the undo/redo operation at its recorded range.
        textDocumentProxy.insertText(line.selectedText)
        textDocumentProxy.adjustTextPosition(
          byCharacterOffset: utf16Offset(
            in: line.text, from: line.selectionEnd, to: replacement.range.upperBound))
        for _ in replacement.range {
          textDocumentProxy.deleteBackward()
        }
        if !replacement.text.isEmpty {
          textDocumentProxy.insertText(replacement.text)
        }
      }
    } else {
      let targetEnd = replacement.range.upperBound
      textDocumentProxy.adjustTextPosition(
        byCharacterOffset: utf16Offset(in: line.text, from: line.selectionStart, to: targetEnd))
      for _ in replacement.range {
        textDocumentProxy.deleteBackward()
      }
      if !replacement.text.isEmpty {
        textDocumentProxy.insertText(replacement.text)
      }
    }

    let naturalCaret = replacement.range.lowerBound + replacement.text.count
    textDocumentProxy.adjustTextPosition(
      byCharacterOffset: utf16Offset(
        in: replacement.expectedText, from: naturalCaret, to: replacement.finalCaret))
    return currentDocumentState()
  }

  private func utf16Offset(in text: String, from start: Int, to end: Int) -> Int {
    let startIndex = text.index(text.startIndex, offsetBy: start)
    let endIndex = text.index(text.startIndex, offsetBy: end)
    if start <= end {
      return text[startIndex..<endIndex].utf16.count
    }
    return -text[endIndex..<startIndex].utf16.count
  }

  public func undo() {
    guard canRunDirectProxyEdit else { return }
    resetInput()
    let state = currentDocumentState()
    undoRedoManager.undo(from: state) { replacement in
      self.applyUndoRedoReplacement(replacement)
    }
    documentState = currentDocumentState()
    updateUndoRedoAvailability()
    updateTextIsEmpty()
  }

  public func redo() {
    guard canRunDirectProxyEdit else { return }
    resetInput()
    let state = currentDocumentState()
    undoRedoManager.redo(from: state) { replacement in
      self.applyUndoRedoReplacement(replacement)
    }
    documentState = currentDocumentState()
    updateUndoRedoAvailability()
    updateTextIsEmpty()
  }

  public func globe() {
    Fcitx.toggle()
  }

  public func setCurrentInputMethod(_ inputMethod: String) {
    Fcitx.setCurrentInputMethod(inputMethod)
  }

  public func slideBackspace(_ step: Int) {
    guard acceptsFcitxCommands else { return }
    if step == 0 {
      removedBySlide = ""
      if isSlidingBackspace {
        isSlidingBackspace = false
        observeCurrentDocumentState()
        updateTextIsEmpty()
      }
      return
    }
    guard canRunDirectProxyEdit else { return }
    if step < 0 {
      if !isSlidingBackspace {
        clearPredictions()
        observeCurrentDocumentState()
        isSlidingBackspace = true
      }
      let textBefore = hostTextBefore() ?? ""
      let newRemoval = String(textBefore.suffix(-step))
      removedBySlide = newRemoval + removedBySlide
      for _ in 0..<newRemoval.count {
        textDocumentProxy.deleteBackward()
      }
      documentState = currentDocumentState()
      updateTextIsEmpty()
    } else {
      if !isSlidingBackspace {
        clearPredictions()
        observeCurrentDocumentState()
        isSlidingBackspace = true
      }
      let refillCount = min(step, removedBySlide.count)
      let index = removedBySlide.index(removedBySlide.startIndex, offsetBy: refillCount)
      let refill = String(removedBySlide[..<index])
      removedBySlide = String(removedBySlide[index...])
      textDocumentProxy.insertText(refill)
      documentState = currentDocumentState()
      updateTextIsEmpty()
    }
  }

  public func syncConfig() {
    vm.setDisplayMode(.syncRunning)
    Task { await doSyncConfig(Self.keyboard) }
  }

  public func clipboardMonitoringEnabled() -> Bool {
    isClipboardMonitoringEnabled()
  }

  public func setClipboardMonitoring(_ enabled: Bool) {
    setClipboardMonitoringEnabled(enabled)
    if enabled && hasFullAccess {
      startClipboardMonitoring()
    } else {
      stopClipboardMonitoring()
    }
  }

  public func hasKeyboardFullAccess() -> Bool {
    hasFullAccess
  }
}
