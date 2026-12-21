import Darwin
import Fcitx
import FcitxIpc
import FcitxProtocol
import SwiftUI
import SwiftUtil
import UIKit
import UIPanel
import os

private let latencyLogger = Logger(subsystem: "app.tinypy.ios.Rime", category: "latency")

func logLatency(_ event: String, fields: String = "") {
  let time = DispatchTime.now().uptimeNanoseconds
  let suffix = fields.isEmpty ? "" : " \(fields)"
  latencyLogger.notice(
    "event=\(event, privacy: .public) t_ns=\(time, privacy: .public)\(suffix, privacy: .public)"
  )
}

private struct KeysReadyKey: EnvironmentKey {
  static let defaultValue = true
}

private struct KeysDimmedKey: EnvironmentKey {
  static let defaultValue = false
}

extension EnvironmentValues {
  var keysReady: Bool {
    get { self[KeysReadyKey.self] }
    set { self[KeysReadyKey.self] = newValue }
  }

  var keysDimmed: Bool {
    get { self[KeysDimmedKey.self] }
    set { self[KeysDimmedKey.self] = newValue }
  }
}

public enum DisplayMode {
  case initial
  case candidates
  case edit
  case clipboard
  case statusArea
  case documentInfo
  case symbol
  case numbers
  case symbols
  case numpad
  case syncPending
  case syncRunning
  case syncDone
}

@MainActor
weak var client: FcitxProtocol!

@MainActor
public func setClient(_ cli: FcitxProtocol) {
  client = cli
  let fullAccess = cli.hasKeyboardFullAccess()
  recordTinyPYFullAccess(fullAccess)
  vm.configureHaptics(fullAccess: fullAccess)
  vm.showsKeyboardToolbar = fullAccess && isTinyPYToolbarEnabled()
  setOpenURLPermissionCheck { [weak cli] in
    guard let cli else { return false }
    guard cli.hasKeyboardFullAccess() else {
      vm.showOpenURLFullAccessDialog = true
      return false
    }
    return true
  }
}

@MainActor
public let vm = ViewModel()

enum CandidateActionNotice {
  case deleted(String)
  case failed
}

@MainActor
public class ViewModel: ObservableObject {
  private struct OrderedKeyPress {
    let action: () -> Void
    var sent = false
  }

  private struct ShiftPress {
    var usedWithKey = false
  }

  // Counts the keyboard appearances. A key touch and a keyboard view belong to the one they began
  // in: a view that goes away late must not clear what its successor has registered.
  public private(set) var touchSession = 0
  private var nextTouchId = 0
  private var orderedKeyPresses = [Int: OrderedKeyPress]()
  private var orderedKeyPressOrder = [Int]()
  private var shiftPresses = [Int: ShiftPress]()

  @Published var mode: DisplayMode = .initial
  @Published var returnMode: DisplayMode = .initial  // or .candidates
  @Published var symbolLocked = false

  @Published var auxUp = ""
  @Published var preedit = ""
  @Published var caret = 0
  @Published var candidates = [CandidateEntry]()
  private(set) var candidateRevision: UInt64 = 0
  @Published var highlighted = -1
  @Published var hasClientPreedit = false
  @Published var batch = 0  // Tell candidate container to reset state
  @Published var scrollEnd = false
  @Published var hasPrev = false
  @Published var hasNext = false
  @Published var rowItemCount = [Int]()  // number of candidates in each row
  @Published var expanded = false
  // Have requested load more candidates starting from this index. -1 means not scrollable.
  @Published var pendingScroll = 0
  @Published var tabActions = [CandidateAction]()
  @Published var inputContext = ""

  @Published var actions = [StatusAreaAction]()
  @Published var documentInfo: DocumentInfo? = nil
  @Published var inputMethods = [InputMethod]()
  @Published var enterLabel = ""
  @Published private(set) var showsInputLayout = true
  @Published private(set) var asciiMode = false
  @Published var enterHighlight = false
  @Published var textIsEmpty = false
  @Published var canUndo = false
  @Published var canRedo = false
  @Published var showsKeyboardToolbar = false
  @Published var clipboardEntries = [ClipboardEntry]()
  @Published var clipboardError: String?
  @Published private(set) var clipboardSuggestionText: String?
  @Published var layer = "default"
  @Published var lock = false
  var keyPressTracker = KeyPressTracker()

  private var clipboardTask: Task<Void, Never>?
  private var clipboardOperationID: UInt64 = 0
  private var appliedClipboardOperationID: UInt64 = 0
  private var clipboardSuggestion = ClipboardSuggestionState()
  private var pendingClipboardSuggestion = false

  // XXX: In iPad floating state, switching to fcitx5 causes layout shift due to unstable width.
  @Published var totalHeight: CGFloat = getDefaultTotalHeight()
  @Published var totalWidth: CGFloat = UIScreen.main.bounds.width
  @Published var frame = CGRect()
  @Published var menuItems = [MenuItem]()
  @Published var showMenu = false
  @Published var showOpenURLFullAccessDialog = false
  @Published public var showPrivateRimeDataNotice = false
  @Published private(set) var candidateActionNotice: CandidateActionNotice?
  private var candidateActionNoticeGeneration: UInt64 = 0

  @Published var bubbleX: CGFloat = 0
  @Published var bubbleY: CGFloat = 0
  @Published var bubbleWidth: CGFloat = 0
  @Published var bubbleHeight: CGFloat = 0
  @Published var bubbleBackground: Color = .clear
  @Published var bubbleShadow: Color = .clear
  @Published var bubbleLabel: String? = nil
  @Published var bubbleItems = [BubbleItem]()
  @Published var bubbleIndex = 0
  @Published var bubbleHighlight = 0
  @Published var bubbleFontSize: CGFloat? = nil
  // Set by the controller at each appearance. Reading the weak client inside a view body
  // trapped when SwiftUI updated the keyboard while no controller was attached (e2e 47713699001).
  @Published private(set) var voiceKeyShown = false
  private var voiceSettingToken: NSObjectProtocol?
  // iOS reports whether it draws its own keyboard-switch globe below the keys. Where it does
  // not (iPad-style screens such as the unfolded iPhone Duo), the keyboard must draw one.
  @Published private(set) var nextKeyboardKeyShown = false
  @Published public private(set) var keysReady = true
  @Published public private(set) var keysDimmed = false
  // Whether a key touched while the keys are not ready would still be accepted. Read-only.
  public var canAcceptTouch: (@MainActor () -> Bool)?

  var hasPreedit: Bool { !preedit.isEmpty || hasClientPreedit }
  var spaceLabel: String { asciiMode ? "TinyPY English" : "TinyPY 拼音" }
  var isNumberOrSymbolLayer: Bool { mode == .numbers || mode == .symbols }

  public func setNextKeyboardKeyShown(_ shown: Bool) {
    if nextKeyboardKeyShown != shown {
      nextKeyboardKeyShown = shown
    }
  }

  public func setKeysReady(_ ready: Bool, dimmed: Bool = false) {
    if keysReady != ready {
      keysReady = ready
    }
    let nextDimmed = !ready && dimmed
    if keysDimmed != nextDimmed {
      keysDimmed = nextDimmed
    }
  }

  private var impact: UIImpactFeedbackGenerator?
  private var hapticsEnabled = false

  fileprivate func configureHaptics(fullAccess: Bool) {
    hapticsEnabled = fullAccess
    if fullAccess && appGroupAvailable {
      let setting = appGroup.appendingPathComponent("tinypy.hapticEnabled")
      hapticsEnabled = (try? String(contentsOf: setting, encoding: .utf8)) != "0"
    }
    if hapticsEnabled && impact == nil {
      impact = UIImpactFeedbackGenerator(style: .light)
      impact?.prepare()
    }
  }

  func keyTouchDown() {
    if hapticsEnabled { impact?.impactOccurred() }
  }

  func observeVoiceSetting() {
    guard voiceSettingToken == nil else { return }
    _ = TinyPYVoice.forwardEnabledSettingChanges
    voiceSettingToken = NotificationCenter.default.addObserver(
      forName: TinyPYVoice.enabledSettingChangedHere, object: nil, queue: .main
    ) { [weak self] _ in
      MainActor.assumeIsolated {
        guard let self, self.voiceSettingToken != nil, let client else { return }
        let wasShown = self.voiceKeyShown
        self.refreshVoiceKey(fullAccess: client.hasKeyboardFullAccess())
        if !wasShown && self.voiceKeyShown {
          VoiceRuntime.shared.appear()
        }
      }
    }
    if let client { refreshVoiceKey(fullAccess: client.hasKeyboardFullAccess()) }
  }

  func stopObservingVoiceSetting() {
    guard let token = voiceSettingToken else { return }
    voiceSettingToken = nil
    NotificationCenter.default.removeObserver(token)
  }

  public func refreshVoiceKey(fullAccess: Bool) {
    let shown = TinyPYVoice.enabled && fullAccess
    if voiceKeyShown != shown {
      voiceKeyShown = shown
    }
    if !shown {
      VoiceRuntime.shared.releaseWebView()
      VoiceRuntime.shared.clearStatus()
    }
  }

  public func setDisplayMode(_ mode: DisplayMode, resetReturnMode: Bool = false) {
    let shouldResetInput = self.mode == .candidates && mode == .numpad
    // A word picked on the 123 layer leaves suggestions nobody can see; drop them on the way back.
    let shouldClearPredictions =
      !hasPreedit
      && ((self.mode == .candidates && mode != .candidates && mode != .numpad && mode != .initial)
        || (isNumberOrSymbolLayer && mode == .initial && !candidates.isEmpty))
    if resetReturnMode || mode == .numpad {
      returnMode = .initial
    } else if self.mode == .numpad
      && (mode == .edit || mode == .clipboard || mode == .statusArea)
    {
      returnMode = .numpad
    } else if self.mode == .candidates && hasPreedit && mode == .symbol {
      returnMode = .candidates
    } else if self.mode == .numbers && mode == .symbol {
      returnMode = .numbers
    } else if self.mode == .symbols && mode == .symbol {
      returnMode = .symbols
    } else if mode == .numbers || mode == .symbols {
      returnMode = .initial
    }
    if mode == .numbers || mode == .symbols {
      expanded = false
    }
    self.mode = mode
    if shouldResetInput {
      client.resetInput()
    } else if shouldClearPredictions {
      client.clearPredictions()
    }
  }

  func popDisplayMode() {
    switch mode {
    case .numbers:
      returnToPinyin()
    case .symbols:
      setDisplayMode(.numbers)
    default:
      self.mode = returnMode
    }
    returnMode = .initial
  }

  func returnToPinyin() {
    setDisplayMode(hasPreedit ? .candidates : .initial, resetReturnMode: true)
  }

  func beginCandidateAction() -> UInt64 {
    dismissCandidateActionNotice()
    return candidateActionNoticeGeneration
  }

  public func dismissCandidateActionNotice() {
    candidateActionNoticeGeneration &+= 1
    if candidateActionNotice != nil {
      candidateActionNotice = nil
    }
  }

  func showCandidateActionNotice(_ notice: CandidateActionNotice, for generation: UInt64) {
    guard generation == candidateActionNoticeGeneration else { return }
    candidateActionNotice = notice
    let duration: TimeInterval
    switch notice {
    // Long enough to read 已删除「X」 once (1.2 s was gone before most people looked up).
    case .deleted: duration = 2
    case .failed: duration = 3
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + duration) { [weak self] in
      guard let self, generation == self.candidateActionNoticeGeneration else { return }
      self.candidateActionNotice = nil
    }
  }

  func setCandidates(
    _ inputContext: String, _ auxUp: String, _ preedit: String, _ caret: Int32,
    _ candidates: [CandidateEntry], _ revision: UInt64,
    _ highlighted: Int32, _ bulk: Bool, _ hasClientPreedit: Bool, _ tabActions: [CandidateAction],
    _ hasPrev: Bool, _ hasNext: Bool, _ endReached: Bool
  ) {
    if !auxUp.isEmpty || !preedit.isEmpty || hasClientPreedit || !candidates.isEmpty {
      if showPrivateRimeDataNotice {
        // The notice covers the candidate bar; typing dismisses it.
        showPrivateRimeDataNotice = false
      }
      if !isNumberOrSymbolLayer {
        setDisplayMode(.candidates)
      }
      if candidates.isEmpty || (preedit.isEmpty && !hasClientPreedit) {
        // Empty candidate lists cannot be expanded; collapse predictions so users can keep typing.
        expanded = false
      }
    } else if self.mode == .candidates {
      setDisplayMode(.initial)
      expanded = false
    } else if returnMode == .candidates {
      returnMode = .initial
    }
    self.auxUp = auxUp
    self.preedit = preedit
    self.caret = Int(caret)
    self.candidateRevision = revision
    self.candidates = candidates
    self.highlighted = Int(highlighted)
    self.hasClientPreedit = hasClientPreedit
    self.tabActions = tabActions
    self.inputContext = inputContext
    batch = (batch + 1) & 0xFFFF
    scrollEnd = endReached
    self.hasPrev = hasPrev
    self.hasNext = hasNext
    rowItemCount = calculateLayout(
      candidates, expandedCandidateListWidth(), maxColumns: expandedCandidateColumnCount())
    pendingScroll = bulk ? 0 : -1
    logLatency("candidates_published")
  }

  public func clearInputPanel() {
    dismissCandidateActionNotice()
    setCandidates("", "", "", 0, [], 0, -1, false, false, [], false, false, false)
  }

  func scroll(
    _ inputContext: String, _ candidates: [CandidateEntry], _ revision: UInt64, _ end: Bool
  ) {
    guard self.inputContext == inputContext, candidateRevision == revision else {
      return
    }
    self.candidates.append(contentsOf: candidates)
    rowItemCount = calculateLayout(
      self.candidates, expandedCandidateListWidth(), maxColumns: expandedCandidateColumnCount())
    // Don't update batch as we don't want to reset scroll position.
    scrollEnd = end
  }

  /// Rows of the expanded grid were laid out for the width at the time candidates arrived.
  /// Rotating while composing changes the width, so lay them out again.
  func relayoutCandidates() {
    guard !candidates.isEmpty else { return }
    rowItemCount = calculateLayout(
      candidates, expandedCandidateListWidth(), maxColumns: expandedCandidateColumnCount())
  }

  private func expandedCandidateColumnCount() -> Int {
    return tabActions.isEmpty ? 6 : 5
  }

  private func expandedCandidateListWidth() -> CGFloat {
    let expandedListWidth = totalWidth * 4 / 5
    return tabActions.isEmpty ? expandedListWidth : expandedListWidth * 5 / 6
  }

  func setStatusArea(_ inputContext: String, _ actions: [StatusAreaAction]) {
    self.inputContext = inputContext
    self.actions = actions
  }

  func showDocumentInfo() {
    refreshDocumentInfo()
    setDisplayMode(.documentInfo)
  }

  func refreshDocumentInfo() {
    documentInfo = client.currentDocumentInfo()
  }

  func setCurrentInputMethod(_ im: String, _ inputMethods: [InputMethod]) {
    self.inputMethods = inputMethods
    _ = im
  }

  func setAsciiMode(_ asciiMode: Bool) {
    if self.asciiMode != asciiMode {
      self.asciiMode = asciiMode
    }
  }

  func toggleAsciiMode() {
    resetLayerIfNotLocked()
    toggleRimeAsciiMode(inputContext)
  }

  // fcitx-rime ToggleAction reports current → target, not a check mark.
  var scriptAction: StatusAreaAction? {
    actions.first { $0.desc == "简 → 繁" || $0.desc == "繁 → 简" }
  }

  func showLanguageMenu(_ x: CGFloat, _ y: CGFloat, _ width: CGFloat, _ height: CGFloat) {
    let frame = CGRect(x: x, y: y + getBarHeight(totalHeight), width: width, height: height)
    let scriptItems =
      scriptAction.map { action in
        [
          MenuItem(
            text: action.desc == "简 → 繁" ? "切换到繁体" : "切换到简体",
            action: { [inputContext] in activateStatusAreaAction(inputContext, action.id) })
        ]
      } ?? []
    showContextMenu(
      frame,
      scriptItems + [
        MenuItem(
          text: "Unicode",
          action: {
            client.resetInput()
            client.triggerUnicode()
          }),
        MenuItem(text: "表情符号", action: { self.setDisplayMode(.symbol) }),
        MenuItem(
          text: "快速短语",
          action: {
            client.resetInput()
            client.triggerQuickPhrase()
          }),
        MenuItem(
          text: client.englishGlossEnabled() ? "关闭英文释义" : "打开英文释义",
          action: { client.setEnglishGloss(!client.englishGlossEnabled()) }),
        MenuItem(
          text: client.nextWordEnabled() ? "关闭词后联想" : "打开词后联想",
          action: { client.setNextWord(!client.nextWordEnabled()) }),
      ])
  }

  public func setTextIsEmpty(_ isEmpty: Bool) {
    textIsEmpty = isEmpty
  }

  public func setUndoRedo(_ canUndo: Bool, _ canRedo: Bool) {
    if self.canUndo != canUndo {
      self.canUndo = canUndo
    }
    if self.canRedo != canRedo {
      self.canRedo = canRedo
    }
  }

  public func addClipboardEntry(_ text: String, sensitive: Bool = false) {
    configureClipboardSuggestions()
    clipboardSuggestion.capture(text, sensitive: sensitive)
    updateClipboardSuggestionText()
    Task { await clipboardOperation { try clipboardStore.capture(text, sensitive: sensitive) } }
  }

  private func configureClipboardSuggestions() {
    clipboardSuggestion.configure(
      enabled: isClipboardSuggestionEnabled(), timeout: Int(getClipboardSuggestionTimeout()))
  }

  func refreshClipboardSuggestion() {
    configureClipboardSuggestions()
    updateClipboardSuggestionText()
  }

  private func updateClipboardSuggestionText() {
    clipboardSuggestionText = clipboardSuggestion.presentedText.map {
      clipboardDisplayText(
        $0, sensitive: clipboardSuggestion.presentedSensitive,
        maskSensitive: isClipboardMaskSensitiveEnabled(), limit: 42)
    }
  }

  public func hideClipboardSuggestion() {
    clipboardSuggestion.hide()
    clipboardSuggestionText = nil
  }

  func dismissClipboardSuggestion() {
    pendingClipboardSuggestion = false
    clipboardSuggestion.dismiss()
    clipboardSuggestionText = nil
  }

  public func takePendingClipboardSuggestion() -> Bool {
    guard pendingClipboardSuggestion else { return false }
    pendingClipboardSuggestion = false
    return true
  }

  public func completeClipboardSuggestion(inserted: Bool) {
    pendingClipboardSuggestion = false
    if inserted {
      clipboardSuggestion.dismiss()
      clipboardSuggestionText = nil
    } else {
      updateClipboardSuggestionText()
    }
  }

  func pasteClipboardSuggestion() {
    guard !showMenu, let text = clipboardSuggestion.presentedText else { return }
    pendingClipboardSuggestion = true
    clipboardSuggestionText = nil
    client.clearPredictions()
    client.forwardKey(text, "")
  }

  func toggleClipboardEntryPin(_ id: UUID) {
    Task { await clipboardOperation { try clipboardStore.togglePin(id) } }
  }

  func deleteClipboardEntry(_ id: UUID) async -> ClipboardEntry? {
    await clipboardOperation { try clipboardStore.delete(id) }?.first
  }

  func clearClipboard(includePinned: Bool) async -> [ClipboardEntry] {
    await clipboardOperation { try clipboardStore.clear(includePinned: includePinned) } ?? []
  }

  func restoreClipboardEntries(_ deletedEntries: [ClipboardEntry]) async {
    await clipboardOperation(animation: .easeOut(duration: 0.15)) {
      try clipboardStore.restore(deletedEntries)
    }
  }

  public func refreshClipboard() async {
    await clipboardOperation {}
  }

  func resetClipboard() async -> Bool {
    await clipboardOperation { try clipboardStore.reset() } != nil
  }

  @discardableResult
  private func clipboardOperation<T: Sendable>(
    animation: Animation? = nil,
    _ operation: @escaping @Sendable () throws -> T
  ) async -> T? {
    let previous = clipboardTask
    clipboardOperationID &+= 1
    let operationID = clipboardOperationID
    let task = Task.detached {
      await previous?.value
      let value = try operation()
      return (value, try clipboardStore.entries().filter { !$0.record.deleted })
    }
    clipboardTask = Task { _ = try? await task.value }
    do {
      let (value, entries) = try await task.value
      if operationID > appliedClipboardOperationID {
        appliedClipboardOperationID = operationID
        if entries != clipboardEntries {
          // Animation must wrap the main-actor update, not the asynchronous database work.
          if let animation {
            withAnimation(animation) { clipboardEntries = entries }
          } else {
            clipboardEntries = entries
          }
        }
      }
      return value
    } catch {
      FCITX_ERROR("Clipboard operation failed: \(error)")
      clipboardError = error.localizedDescription
      return nil
    }
  }

  public func setInputLayoutShown(_ shown: Bool) {
    if showsInputLayout != shown {
      showsInputLayout = shown
    }
  }

  public func setNeutralReturnKey() {
    enterLabel = ""
    enterHighlight = false
  }

  public func setReturnKeyType(_ type: UIReturnKeyType?) {
    enterHighlight = true
    switch type {
    case .done:
      enterLabel = "完成"
    case .go:
      enterLabel = "前往"
    case .next:
      enterLabel = "下一项"
    case .continue:
      enterLabel = "继续"
    case .join:
      enterLabel = "加入"
    case .route:
      enterLabel = "路线"
    case .search:
      enterLabel = "搜索"
    case .send:
      enterLabel = "发送"
    default:
      enterLabel = "换行"
      enterHighlight = false
    }
  }

  func setLayer(_ layer: String, lock: Bool = false) {
    self.layer = layer
    self.lock = lock
  }

  func resetLayerIfNotLocked() {
    if !lock && shiftPresses.isEmpty {
      self.layer = "default"
    }
  }

  private func allocateTouchId() -> Int {
    let id = nextTouchId
    nextTouchId = (nextTouchId + 1) & 0xFFFF
    return id
  }

  func beginOrderedKeyPress(_ action: @escaping () -> Void) -> Int {
    for id in Array(shiftPresses.keys) {
      shiftPresses[id]?.usedWithKey = true
    }
    let id = allocateTouchId()
    orderedKeyPresses[id] = OrderedKeyPress(action: action)
    orderedKeyPressOrder.append(id)
    return id
  }

  func orderedKeyPressWasSent(_ id: Int) -> Bool {
    return orderedKeyPresses[id]?.sent ?? false
  }

  func releaseOrderedKeyPress(_ id: Int) {
    sendOrderedKeyPress(id)
    removeOrderedKeyPress(id)
  }

  func flushOrderedKeyPresses() {
    for id in orderedKeyPressOrder {
      sendOrderedKeyPress(id)
    }
  }

  private func sendOrderedKeyPress(_ id: Int) {
    guard var press = orderedKeyPresses[id], !press.sent else {
      return
    }
    press.action()
    press.sent = true
    orderedKeyPresses[id] = press
  }

  func removeOrderedKeyPress(_ id: Int) {
    orderedKeyPresses.removeValue(forKey: id)
    orderedKeyPressOrder.removeAll { $0 == id }
  }

  func beginShiftPress(state: ShiftState) -> Int {
    let id = allocateTouchId()
    shiftPresses[id] = ShiftPress()
    switch state {
    case .normal:
      setLayer("shift")
    case .shift, .capslock:
      setLayer("default")
    }
    return id
  }

  func endShiftPress(_ id: Int, cancelled: Bool = false) {
    // Already cleared: the layer now belongs to whatever came after this press.
    guard let press = shiftPresses.removeValue(forKey: id) else { return }
    let usedWithKey = press.usedWithKey
    if (cancelled || usedWithKey) && !lock && shiftPresses.isEmpty {
      setLayer("default")
    }
  }

  public func beginTouchSession() {
    touchSession += 1
    clearActiveTouches()
  }

  func endTouchSession(_ session: Int) {
    guard session == touchSession else { return }
    clearActiveTouches()
  }

  public func clearActiveTouches() {
    let hadShiftPress = !shiftPresses.isEmpty
    orderedKeyPresses.removeAll()
    orderedKeyPressOrder.removeAll()
    shiftPresses.removeAll()
    if hadShiftPress && !lock {
      layer = "default"
    }
    setBubble(0, 0, 0, 0, .clear, .light, .clear, nil, [], 0, 0, nil)
  }

  func showContextMenu(_ frame: CGRect, _ items: [MenuItem]) {
    self.frame = frame
    menuItems = items
    showMenu = true
  }

  func slideBackspace(_ step: Int) {
    if hasPreedit {
      if step == 0 {
        client.resetInput()
        client.slideBackspace(step)
      }
      return
    }
    client.slideBackspace(step)
  }

  func setBubble(
    _ x: CGFloat, _ y: CGFloat, _ width: CGFloat, _ height: CGFloat, _ background: Color,
    _ colorScheme: ColorScheme, _ shadow: Color, _ label: String?, _ items: [BubbleItem],
    _ index: Int, _ highlight: Int, _ fontSize: CGFloat?
  ) {
    bubbleX = x
    bubbleY = y
    bubbleWidth = width
    bubbleHeight = height
    // This only guarantees same color with key when system background is pure
    // white/dark or key is opaque. In Spotlight, color discrepancy is expected.
    bubbleBackground = background.blend(with: getBackground(colorScheme))
    bubbleShadow = shadow
    bubbleLabel = label
    bubbleItems = items
    bubbleIndex = index
    bubbleHighlight = highlight
    bubbleFontSize = fontSize
  }

  // Sync config
  @Published var syncProgress = 0
  @Published var syncTotal = 0
  @Published public var fileInSync = ""
  @Published public var keyboardDisplayName = ""

  public func setSyncProgress(_ progress: Int, _ total: Int) {
    syncProgress = progress
    syncTotal = total
    fileInSync = ""
  }
}

public struct VirtualKeyboardView: View {
  @Environment(\.colorScheme) private var colorScheme
  @ObservedObject var viewModel = vm
  @State private var loggedFirstFrame = false
  private let touchSession: Int

  public init(touchSession: Int) {
    self.touchSession = touchSession
  }

  public var body: some View {
    GeometryReader { geometry in
      ZStack {
        if viewModel.voiceKeyShown {
          VoiceWebView()
            .frame(width: 0, height: 0)
            .allowsHitTesting(false)
            .accessibilityHidden(true)
        }
        let width = geometry.size.width
        if viewModel.mode == .syncPending {
          SyncPendingView()
        } else if viewModel.mode == .syncRunning {
          SyncRunningView()
        } else if viewModel.mode == .syncDone {
          SyncDoneView()
        } else {
          VStack(spacing: 0) {
            let hasBar =
              viewModel.mode == .initial || viewModel.mode == .candidates
              || viewModel.isNumberOrSymbolLayer
            VoiceBarSlot(hasBar: hasBar && viewModel.voiceKeyShown) {
              if viewModel.mode == .initial {
                ToolbarView(width: width)
              } else if viewModel.mode == .candidates
                || (viewModel.isNumberOrSymbolLayer && viewModel.hasPreedit)
              {
                CandidateBarView(
                  width: width, auxUp: viewModel.auxUp, preedit: viewModel.preedit,
                  caret: viewModel.caret, candidates: viewModel.candidates,
                  inputContext: viewModel.inputContext, revision: viewModel.candidateRevision,
                  highlighted: viewModel.highlighted,
                  rowItemCount: viewModel.rowItemCount,
                  tabActions: viewModel.tabActions,
                  batch: viewModel.batch, scrollEnd: viewModel.scrollEnd,
                  hasPrev: viewModel.hasPrev, hasNext: viewModel.hasNext,
                  enterLabel: viewModel.enterLabel,
                  enterHighlight: viewModel.enterHighlight,
                  hasPreedit: viewModel.hasPreedit,
                  showsLayerBackButton: viewModel.isNumberOrSymbolLayer,
                  expanded: $viewModel.expanded,
                  pendingScroll: $viewModel.pendingScroll)
              } else if viewModel.isNumberOrSymbolLayer {
                ToolbarView(width: width, showsBackButton: true)
              }
            }
            .overlay(alignment: .top) {
              if hasBar, case .deleted(let word)? = viewModel.candidateActionNotice {
                Text("已删除「\(word)」")
                  .font(.system(size: candidateFontSize))
                  .lineLimit(1)
                  .padding(.horizontal, 12)
                  .frame(maxWidth: .infinity, alignment: .leading)
                  .frame(height: getBarHeight(viewModel.totalHeight))
                  .background(getBackground(colorScheme))
                  .accessibilityIdentifier("TinyPYDeleteConfirmation")
                  .allowsHitTesting(false)
              }
            }
            .opacity(viewModel.keysDimmed ? 0.45 : 1)
            .allowsHitTesting(viewModel.keysReady)
            .accessibilityHidden(!viewModel.keysReady)
            Group {
              if viewModel.mode == .statusArea {
                StatusAreaView(
                  width: width, inputContext: viewModel.inputContext, actions: $viewModel.actions)
              } else if viewModel.mode == .documentInfo {
                DocumentInfoView(width: width, info: viewModel.documentInfo)
              } else if viewModel.mode == .edit {
                EditView(totalWidth: width)
              } else if viewModel.mode == .clipboard {
                ClipboardView(width: width)
              } else if viewModel.mode == .symbol {
                SymbolView(width: width)
              } else if viewModel.mode == .numpad {
                NumpadView(width: width)
              }
            }
            .opacity(viewModel.keysDimmed ? 0.45 : 1)
            .allowsHitTesting(viewModel.keysReady)
            .accessibilityHidden(!viewModel.keysReady)
            KeyboardView(
              width: width,
              layer: viewModel.mode == .numbers
                ? "numpad" : (viewModel.mode == .symbols ? "symbol" : viewModel.layer),
              lock: viewModel.lock,
              spaceLabel: viewModel.spaceLabel,
              enterLabel: viewModel.enterLabel,
              textIsEmpty: viewModel.textIsEmpty,
              enterHighlight: viewModel.enterHighlight,
              hasPreedit: viewModel.hasPreedit,
              voiceKeyShown: viewModel.voiceKeyShown,
              nextKeyboardKeyShown: viewModel.nextKeyboardKeyShown,
              bubbleX: viewModel.bubbleX,
              bubbleY: viewModel.bubbleY,
              bubbleWidth: viewModel.bubbleWidth,
              bubbleHeight: viewModel.bubbleHeight,
              bubbleBackground: viewModel.bubbleBackground,
              bubbleShadow: viewModel.bubbleShadow,
              bubbleLabel: viewModel.bubbleLabel,
              bubbleItems: viewModel.bubbleItems,
              bubbleIndex: viewModel.bubbleIndex,
              bubbleHighlight: viewModel.bubbleHighlight,
              bubbleFontSize: viewModel.bubbleFontSize
            ).opacity(
              viewModel.mode == .initial || (viewModel.mode == .candidates && !viewModel.expanded)
                || viewModel.mode == .numbers || viewModel.mode == .symbols
                ? 1 : 0)
          }.background(transparent)  // .clear will make gaps between candidates not scrollable.
        }
        if viewModel.showMenu {
          ContextMenuOverlay(
            items: viewModel.menuItems,
            frame: viewModel.frame,
            containerSize: CGSize(width: width, height: viewModel.totalHeight),
            onDismiss: { viewModel.showMenu = false }
          )
        }
      }.onDisappear {
        // Otherwise switch to another IM and switch back, it's still there.
        viewModel.endTouchSession(touchSession)
        viewModel.showMenu = false
        viewModel.showOpenURLFullAccessDialog = false
        viewModel.dismissCandidateActionNotice()
        viewModel.stopObservingVoiceSetting()
        if touchSession == viewModel.touchSession {
          VoiceRuntime.shared.disappear()
        }
      }.onAppear {
        if !loggedFirstFrame {
          loggedFirstFrame = true
          logLatency("keyboard_view_first_frame")
        }
        updateSize(geometry.size.width)
        viewModel.observeVoiceSetting()
        VoiceRuntime.shared.appear()
      }.onChange(of: geometry.size.width) { newWidth in
        // Floating has variable width before stable.
        updateSize(newWidth)
      }
    }.frame(height: viewModel.totalHeight)
      .padding(.top, keyboardTopGap)
      .overlay {
        if viewModel.showOpenURLFullAccessDialog {
          FullAccessDialogView(
            width: viewModel.totalWidth, height: viewModel.totalHeight,
            message: NSLocalizedString(
              "Full access is required to open the main app.", comment: ""),
            onDismiss: { viewModel.showOpenURLFullAccessDialog = false })
        } else if case .failed? = viewModel.candidateActionNotice {
          ToastView(message: "没删掉，请再长按一次", actionTitle: nil, action: {})
            .frame(maxHeight: .infinity, alignment: .top)
            .allowsHitTesting(false)
        } else if viewModel.showPrivateRimeDataNotice {
          ToastView(message: "完全访问已关闭，使用本地词库和删词记录。", actionTitle: "知道了") {
            viewModel.showPrivateRimeDataNotice = false
          }
          .frame(maxHeight: .infinity, alignment: .top)
        }
      }
      .environment(\.totalHeight, viewModel.totalHeight)
      .environment(\.keysReady, viewModel.keysReady)
      .environment(\.keysDimmed, viewModel.keysDimmed)
      .hidesScrollEdgeEffects()
      .opacity(viewModel.showsInputLayout ? 1 : 0)
      .allowsHitTesting(viewModel.showsInputLayout)
      .accessibilityHidden(!viewModel.showsInputLayout)
  }

  private func updateSize(_ width: CGFloat) {
    if width == 0 {  // Unstable.
      return
    }
    setFloating(width)
    let widthChanged = viewModel.totalWidth != width
    viewModel.totalWidth = width
    viewModel.totalHeight = getDefaultTotalHeight()
    if widthChanged {
      viewModel.relayoutCandidates()
    }
  }
}
