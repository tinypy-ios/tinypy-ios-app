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
  private struct InputTraitsState: Equatable {
    let documentIdentifier: String
    let keyboardType: UIKeyboardType?
    // False when UIKit failed to give the traits; keyboardType is then nil.
    let wasRead: Bool
  }

  private enum QueuedInputEvent {
    case keyPressed(String, String, UInt32)
    case forwardKey(String, String)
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
  private static var lastPasteboardChangeCount: Int?
  nonisolated(unsafe) private static var liveControllerCount = 0

  nonisolated let uuid = UUID().uuidString
  nonisolated(unsafe) private var countedAsLive = false
  private var hostingController: UIHostingController<VirtualKeyboardView>?
  private var hostingConstraints = [NSLayoutConstraint]()
  var removedBySlide = ""
  // Reject queued C++ callbacks after the controller stops accepting input. Its program and
  // documentIdentifier may remain unchanged between viewWillDisappear and deinit. This also stays
  // false for the config-sync document, where Fcitx must not modify the proxy.
  private var acceptsFcitxCommands = false
  private var hasAppearedForCurrentAppearance = false
  private var queuedInputEvents = [QueuedInputEvent]()
  private var viewWillAppearUptimeNanoseconds: UInt64 = 0
  private var documentState: UndoRedoDocumentState?
  private var inputTraitsState: InputTraitsState?
  private var cachedReturnKeyType: UIReturnKeyType?
  private var hasCachedReturnKeyType = false
  private var cachedKeyboardType: UIKeyboardType?
  private var hasCachedKeyboardType = false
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
  static private var returnKeyTypeShown = false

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

  public func isCurrentDocument(_ program: String, _ documentIdentifier: String) -> Bool {
    isCurrentProgram(program) && currentDocumentIdentifier() == documentIdentifier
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

  private func hostTextBefore() -> String? {
    hostRead(TinyPYSafeTextBefore(textDocumentProxy))
  }

  private func hostTextSelected() -> String? {
    hostRead(TinyPYSafeTextSelected(textDocumentProxy))
  }

  private func hostTextAfter() -> String? {
    hostRead(TinyPYSafeTextAfter(textDocumentProxy))
  }

  // UIKit may also return nil here while the host switches between text inputs, even though
  // Swift imports documentIdentifier as a non-optional UUID. "" stands for both.
  private func currentDocumentIdentifier() -> String {
    hostRead(TinyPYSafeDocumentIdentifier(textDocumentProxy)) ?? ""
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
    let execute: @MainActor @Sendable () -> Void = {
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
    undoRedoManager.update(to: state)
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

  private func surroundingTextForInputEvent() -> (SurroundingText, String, Bool) {
    let currentDocumentState = currentDocumentState()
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
    documentState = currentDocumentState()
    undoRedoManager.reset(to: documentState)
    updateUndoRedoAvailability()
    guard documentPollingTimer == nil else { return }

    let timer = Timer(timeInterval: Self.documentPollingInterval, repeats: true) {
      [weak self] _ in
      MainActor.assumeIsolated {
        guard let self else { return }
        let currentDocumentState = self.currentDocumentState()
        if self.answerFullAccessProbe(currentDocumentState.contextBeforeInput) { return }
        if self.hasFullAccess { self.mirrorRimeBlacklist() }
        if currentDocumentState.identifier != self.documentState?.identifier {
          self.cancelVerticalMovements()
          self.isSlidingBackspace = false
          self.hasMarkedText = false
          self.undoRedoManager.reset(to: currentDocumentState)
          self.documentState = currentDocumentState
          self.updateUndoRedoAvailability()
          vm.clearInputPanel()
          self.updateDisplayModeForInputTraits(self.readInputTraits())
          Fcitx.focusIn(self.program, currentDocumentState.identifier)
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
  // nil: the read failed. Callers keep what they have; viewDidAppear and textDidChange read again.
  private func readInputTraits() -> TinyPYInputTraits? {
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

  private func applyReturnKeyType(_ traits: TinyPYInputTraits?) {
    guard let traits else {
      // A failed read keeps the return key already shown. A new process shows none yet (the
      // label starts empty), so it gets the default one.
      if !Self.returnKeyTypeShown {
        Self.returnKeyTypeShown = true
        vm.setReturnKeyType(UIReturnKeyType.default)
      }
      return
    }
    Self.returnKeyTypeShown = true
    vm.setReturnKeyType(traits.hasReturnKeyType ? traits.returnKeyType : nil)
  }

  private func refreshInputTraits() {
    let traits = readInputTraits()
    if let traits {
      cachedReturnKeyType = traits.hasReturnKeyType ? traits.returnKeyType : nil
      hasCachedReturnKeyType = true
      cachedKeyboardType = traits.hasKeyboardType ? traits.keyboardType : nil
      hasCachedKeyboardType = true
    }
    applyReturnKeyType(traits)
    updateDisplayModeForInputTraits(traits)
  }

  private func applyCachedInputTraits() {
    if hasCachedReturnKeyType {
      Self.returnKeyTypeShown = true
      vm.setReturnKeyType(cachedReturnKeyType)
    } else {
      applyReturnKeyType(nil)
    }
    let keyboardType = hasCachedKeyboardType ? cachedKeyboardType : nil
    vm.setDisplayMode(
      keyboardType == .numbersAndPunctuation ? .numpad : .initial, resetReturnMode: true)
  }

  private func updateDisplayModeForInputTraits(_ traits: TinyPYInputTraits?) {
    guard acceptsFcitxCommands else { return }
    let documentIdentifier = currentDocumentIdentifier()
    let previous = inputTraitsState
    let sameDocument = previous?.documentIdentifier == documentIdentifier
    // A failed read keeps what is known about this document. For a new document it counts as
    // no keyboard type (not numbers) until a later read corrects it.
    if traits == nil && sameDocument { return }
    let state = InputTraitsState(
      documentIdentifier: documentIdentifier,
      keyboardType: knownKeyboardType(traits),
      wasRead: traits != nil)
    guard state != previous else { return }
    inputTraitsState = state
    // The correction of a failed read must not reset a mode the user has chosen meanwhile.
    let correctsFailedRead = sameDocument && previous?.wasRead == false
    if correctsFailedRead && state.keyboardType != .numbersAndPunctuation { return }
    // System forces builtin numpad for .numberPad, .decimalPad, .asciiCapableNumberPad.
    vm.setDisplayMode(
      state.keyboardType == .numbersAndPunctuation ? .numpad : .initial, resetReturnMode: true)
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
    let hostingController = UIHostingController(rootView: VirtualKeyboardView())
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
    guard let textBefore, let probe = TinyPYFullAccessProbe(text: textBefore),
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

  private func replayQueuedInputEvents() {
    let events = queuedInputEvents
    queuedInputEvents.removeAll()
    for event in events {
      switch event {
      case .keyPressed(let key, let code, let modifiers):
        keyPressed(key, code, modifiers)
      case .forwardKey(let key, let code):
        forwardKey(key, code)
      }
    }
  }

  override func viewWillAppear(_ animated: Bool) {
    viewWillAppearUptimeNanoseconds = DispatchTime.now().uptimeNanoseconds
    hasAppearedForCurrentAppearance = false
    queuedInputEvents.removeAll()
    lastFullAccessProbeAnswer = nil
    logLatency("view_will_appear")
    FCITX_INFO("viewWillAppear \(self.uuid)")
    acceptsFcitxCommands = false
    SwiftFrontend.setClient(self)
    KeyboardUI.setClient(self)
    vm.refreshVoiceKey(fullAccess: hasFullAccess)

    // If setting the hosted view in viewDidLoad instead, it causes a large layout shift.
    installHostingController()

    noteStorageModeChange()

    Task { await vm.refreshClipboard() }
    super.viewWillAppear(animated)
    // The host's traits are not read here. In the crash reports of 2026-12-03 and 2026-12-04
    // (iOS 27 simulator) the read in this method threw twice and twice touched freed memory
    // inside UIKit, which @try cannot catch. viewDidAppear reads them (refreshInputTraits) and
    // textDidChange reads again while a read is outstanding. Until then this appearance counts
    // as a read that failed: the letters layout, and the return key shown last.
    applyCachedInputTraits()
    vm.clearInputPanel()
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
    hasAppearedForCurrentAppearance = true
    refreshNextKeyboardKey()
    let now = DispatchTime.now().uptimeNanoseconds
    let delayMilliseconds =
      Double(now - viewWillAppearUptimeNanoseconds) / 1_000_000.0
    // OSLogMessage cannot be joined with +: build the line first, log it as one public value.
    let gapLine = "event=view_did_appear_gap_ms t_ns=\(now) delay_ms=\(delayMilliseconds)"
    latencyLogger.notice("\(gapLine, privacy: .public)")
    logLatency("view_did_appear")
    let documentIdentifier = currentDocumentIdentifier()
    let textBefore = hostTextBefore()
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
    } else {
      acceptsFcitxCommands = true
      // Read again once the keyboard is on screen: this corrects a cached value or a failed read.
      refreshInputTraits()
      Fcitx.focusIn(program, documentIdentifier)
      Fcitx.resetInput(program, documentIdentifier)  // Avoid old context carried over.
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
    answerFullAccessProbe(hostTextBefore())
    // Not in viewWillAppear: with Full Access on it waits for the engine's thread, on the main
    // thread, in the longest stretch of a cold start (viewWillAppear to the first frame, a
    // median of 0.42 s on the simulators of 2026-12-04).
    if acceptsFcitxCommands {
      startClipboardMonitoring()
    }
    replayQueuedInputEvents()
  }

  override func viewWillDisappear(_ animated: Bool) {
    FCITX_INFO("viewWillDisappear \(self.uuid)")
    hasAppearedForCurrentAppearance = false
    queuedInputEvents.removeAll()
    super.viewWillDisappear(animated)
    acceptsFcitxCommands = false
    vm.showPrivateRimeDataNotice = false
    if hasFullAccess { mirrorRimeBlacklist(force: true) }
    inputTraitsReadFailed = false
    Fcitx.focusOut(program, currentDocumentIdentifier())
    stopDocumentPolling()
    stopClipboardMonitoring()
    vm.hideClipboardSuggestion()
    uninstallHostingController()
  }

  deinit {
    if countedAsLive {
      Fcitx.destroyInputContext(uuid)
      Self.liveControllerCount -= 1
      FCITX_INFO("deinit \(self.uuid) liveControllers=\(Self.liveControllerCount)")
    }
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
    guard hasAppearedForCurrentAppearance, hostingController != nil else { return }
    inputModeSwitchController = self
    vm.setNextKeyboardKeyShown(needsInputModeSwitchKey)
  }

  override func textWillChange(_ textInput: UITextInput?) {
    guard hasAppearedForCurrentAppearance else { return }
    // The app is about to change the document's contents. Perform any preparation here.
  }

  override func textDidChange(_ textInput: UITextInput?) {
    guard hasAppearedForCurrentAppearance else { return }
    if hostingController != nil,
      answerFullAccessProbe(hostTextBefore())
    {
      return
    }
    // Input traits that could not be read are read again here, while the keyboard is shown.
    if hostingController != nil, inputTraitsReadFailed || inputTraitsState?.wasRead == false {
      refreshInputTraits()
    }
    // The app has just changed the document's contents, the document context has been updated.
    updateTextIsEmpty()
  }

  public func keyPressed(_ key: String, _ code: String, _ modifiers: UInt32 = 0) {
    guard hasAppearedForCurrentAppearance else {
      queuedInputEvents.append(.keyPressed(key, code, modifiers))
      return
    }
    vm.dismissCandidateActionNotice()
    let (surroundingText, documentIdentifier, shouldReset) = surroundingTextForInputEvent()
    // After the comparison above, which asks about the key press before this one.
    lastKeyPressUptime = DispatchTime.now().uptimeNanoseconds
    Fcitx.processKey(
      program, documentIdentifier, key, code, modifiers, surroundingText.text,
      surroundingText.cursor,
      surroundingText.anchor, shouldReset)
  }

  public func forwardKey(_ key: String, _ code: String) {
    guard hasAppearedForCurrentAppearance else {
      queuedInputEvents.append(.forwardKey(key, code))
      return
    }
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
    Fcitx.resetInput(program, currentDocumentIdentifier())
  }

  public func triggerUnicode() {
    Fcitx.triggerUnicode(program, currentDocumentIdentifier())
  }

  public func triggerQuickPhrase() {
    Fcitx.triggerQuickPhrase(program, currentDocumentIdentifier())
  }

  public func currentDocumentInfo() -> DocumentInfo {
    let documentIdentifier = currentDocumentIdentifier()
    return DocumentInfo(
      processStartTime: currentProcessStartTime(),
      capturedAt: Date(),
      processIdentifier: ProcessInfo.processInfo.processIdentifier,
      memoryFootprint: currentMemoryFootprint(),
      availableMemory: UInt64(os_proc_available_memory()),
      currentDocumentIdentifier: documentIdentifier.isEmpty ? nil : documentIdentifier,
      keyboardType: keyboardTypeDescription(knownKeyboardType(readInputTraits())),
      documentContextBeforeInput: hostTextBefore(),
      selectedText: hostTextSelected(),
      documentContextAfterInput: hostTextAfter())
  }

  private func currentMemoryFootprint() -> UInt64? {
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
    if !hasMarkedText {
      observeCurrentDocumentState()
    }
    textDocumentProxy.insertText(commit)
    hasMarkedText = false
    observeCurrentDocumentState()
    updateTextIsEmpty()
  }

  public func deleteSurroundingText(_ offset: Int, _ size: Int) {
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
    updateTextIsEmpty()
  }

  public func carriageReturn() {
    commitString("\r")
  }

  public func setPreedit(_ preedit: String, _ caret: Int) {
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
  }

  private func writeToClipboard(_ text: String) {
    if hasFullAccess {
      // On a real device, this fails silently if Full Access is not granted. The simulator
      // works, which is misleading.
      UIPasteboard.general.string = text
    }
    let filteredText = String(filterClipboardEntry(text))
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

    let filteredText = String(filterClipboardEntry(text))
    KeyboardViewController.clipboardText = filteredText
    vm.addClipboardEntry(filteredText, sensitive: sensitive)
  }

  public func cut() {
    if let text = hostTextSelected() {
      observeCurrentDocumentState()
      writeToClipboard(text)
      textDocumentProxy.deleteBackward()
      observeCurrentDocumentState()
      updateTextIsEmpty()
    }
  }

  public func copy() {
    if let text = hostTextSelected() {
      writeToClipboard(text)
    }
  }

  public func paste() {
    if let text = UIPasteboard.general.string {
      commitString(text)
      // No need to store it, as when user turns off full access, system restarts keyboard.
    } else if !KeyboardViewController.clipboardText.isEmpty {
      commitString(KeyboardViewController.clipboardText)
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
    if step == 0 {
      removedBySlide = ""
      if isSlidingBackspace {
        isSlidingBackspace = false
        observeCurrentDocumentState()
        updateTextIsEmpty()
      }
    } else if step < 0 {
      if !isSlidingBackspace {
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
