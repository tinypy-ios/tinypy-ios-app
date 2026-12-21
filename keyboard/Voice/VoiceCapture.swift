import AVFoundation
import FcitxIpc
import FcitxProtocol
import Foundation
import SwiftUI
import SwiftUtil
import WebKit

struct VoiceUndoSnapshot: Equatable, Sendable {
  let destination: VoiceDestination
  let before: String
  let after: String?
  let insertedText: String
}

@MainActor
public final class VoiceRuntime: NSObject, ObservableObject, WKNavigationDelegate, WKUIDelegate,
  WKScriptMessageHandler
{
  public static let shared = VoiceRuntime()
  // Keep keyboard-extension AI polish bounded so a slow server never stalls insertion.
  static let keyboardPolishTimeout: TimeInterval = 3.0
  // Wait briefly for in-flight ordinary typing before deciding where a finished transcript goes.
  static let directDeliveryWaitLimit: TimeInterval = 2.0
  static let directDeliveryPollInterval: UInt64 = 50_000_000
  @Published private(set) var status = "idle"
  @Published private(set) var message: String?
  @Published private(set) var pendingInsertText: String?
  @Published private(set) var level: Float = 0

  // Built on the first hold of the mic key, never while the key is off: a WKWebView made at
  // every keyboard appearance cost about 5 MiB before any typing (e2e 47731383621).
  @Published private(set) var webView: WKWebView?
  @Published fileprivate var undoInsertion: (@MainActor () -> Void)?
  private var undoSnapshot: VoiceUndoSnapshot?
  private var committingVoiceText: String?

  static func shouldPreserveUndo(
    snapshot: VoiceUndoSnapshot,
    currentDestination: VoiceDestination?,
    currentBefore: String?,
    currentAfter: String?,
    currentSelected: String?
  ) -> Bool {
    guard let currentDestination, currentDestination == snapshot.destination else {
      return false
    }
    guard currentSelected?.isEmpty != false else { return false }
    guard let currentBefore, currentBefore == snapshot.before else { return false }
    if !snapshot.insertedText.isEmpty && !currentBefore.hasSuffix(snapshot.insertedText) {
      return false
    }
    guard currentAfter == snapshot.after else { return false }
    return true
  }

  public func offerUndo(_ action: @escaping @MainActor () -> Void) {
    undoInsertion = action
    if let destination = destinationProvider?(),
      let info = client?.currentDocumentInfo(),
      let before = info.documentContextBeforeInput,
      info.selectedText?.isEmpty != false
    {
      let inserted = committingVoiceText ?? ""
      if inserted.isEmpty || before.hasSuffix(inserted) {
        undoSnapshot = VoiceUndoSnapshot(
          destination: destination,
          before: before,
          after: info.documentContextAfterInput,
          insertedText: inserted
        )
      } else {
        undoSnapshot = nil
      }
    } else {
      undoSnapshot = nil
    }
  }

  // Host textDidChange/selectionDidChange callbacks also fire for our own voice insertion.
  // Keep undo while the host document still matches the exact post-insertion snapshot.
  public func clearUndo() {
    guard undoInsertion != nil else { return }
    if let snapshot = undoSnapshot,
      let info = client?.currentDocumentInfo(),
      Self.shouldPreserveUndo(
        snapshot: snapshot,
        currentDestination: destinationProvider?(),
        currentBefore: info.documentContextBeforeInput,
        currentAfter: info.documentContextAfterInput,
        currentSelected: info.selectedText
      )
    {
      return
    }
    forceClearUndo()
  }

  func forceClearUndo() {
    undoSnapshot = nil
    if undoInsertion != nil { undoInsertion = nil }
  }

  private var loaded = false
  private var pendingStart = false
  private var routeA = false
  private var captureRunning = false
  private var captureCancelled = false
  private var captureGeneration: UInt64 = 0
  private var activeCaptureGeneration: UInt64?
  private var pcm = Data()
  private var pendingUploadPayload: Data?
  private var startedAt: Date?
  private var stopping = false
  private var fallbackTimer: Timer?
  private var recognitionTask: Task<Void, Never>?
  private var activeDirectRequest: VoiceRequestStamp?
  private var pendingFallbackRequest: VoiceRequestStamp?
  private var errorGeneration: UInt64 = 0
  private var activeHostID: String?
  private var destinationProvider: (@MainActor () -> VoiceDestination?)?
  private var voiceCommitter: (@MainActor (String, VoiceDestination?, Bool) -> Bool)?

  private override init() {
    super.init()
  }

  public func attachHost(
    ownerID: String,
    currentDestination: @escaping @MainActor () -> VoiceDestination?,
    commit: @escaping @MainActor (String, VoiceDestination?, Bool) -> Bool
  ) {
    if activeHostID != ownerID { forceClearUndo() }
    activeHostID = ownerID
    destinationProvider = currentDestination
    voiceCommitter = commit
  }

  private func loadWebView() {
    if let webView {
      if !loaded {
        webView.loadHTMLString(Self.html, baseURL: URL(string: "https://tinypy.local/"))
      }
      return
    }
    let controller = WKUserContentController()
    let configuration = WKWebViewConfiguration()
    configuration.userContentController = controller
    let view = WKWebView(frame: .zero, configuration: configuration)
    controller.add(self, name: "voice")
    view.navigationDelegate = self
    view.uiDelegate = self
    view.isOpaque = false
    view.backgroundColor = .clear
    webView = view
    view.loadHTMLString(Self.html, baseURL: URL(string: "https://tinypy.local/"))
  }

  func releaseWebView() {
    captureCancelled = true
    captureGeneration &+= 1
    activeCaptureGeneration = nil
    captureRunning = false
    guard let webView else {
      loaded = false
      pendingStart = false
      return
    }
    webView.evaluateJavaScript("cancelCapture()")
    webView.stopLoading()
    webView.configuration.userContentController.removeScriptMessageHandler(forName: "voice")
    self.webView = nil
    loaded = false
    pendingStart = false
  }

  var statusShown: Bool { status != "idle" && status != "done" }

  public func dismissTransientStatus() {
    forceClearUndo()
    if status == "error" {
      reset()
    } else if status == "fallback", TinyPYVoice.state().status == "fallback" {
      clearFallbackRequest()
      reset()
    }
  }

  // A setting change can arrive while recognition or an app fallback is in flight.
  public func clearStatus() {
    forceClearUndo()
    fallbackTimer?.invalidate()
    fallbackTimer = nil
    cancelDirectRequest()
    clearFallbackRequest()
    reset()
  }

  public func appear() {
    fallbackTimer?.invalidate()
    fallbackTimer = nil
    if status == "error" { reset() }
    guard vm.voiceKeyShown else {
      releaseWebView()
      clearStatus()
      return
    }
    if pendingFallbackRequest == nil, let stored = TinyPYVoice.pendingRequest() {
      pendingFallbackRequest = stored
      let state = TinyPYVoice.state()
      if state.requestID == nil || state.requestID == stored.requestID {
        if state.status == "fallback" || state.status == "preparing" || state.status == "recording"
          || state.status == "recognizing"
        {
          status = state.status
          message = state.message
          level = state.status == "recording" ? state.level : 0
        }
      }
    }
    refreshFallbackState()
    fallbackTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in
      Task { @MainActor in self?.refreshFallbackState() }
    }
  }

  public func disappear(ownerID: String? = nil) {
    if let ownerID, let activeHostID, ownerID != activeHostID { return }
    forceClearUndo()
    fallbackTimer?.invalidate()
    fallbackTimer = nil
    cancelDirectRequest()
    if status == "pendingInsert" || status == "error" {
      reset()
    }
  }

  private func cancelDirectRequest() {
    let cancelledGeneration = activeCaptureGeneration
    let hadDirect =
      activeDirectRequest != nil || recognitionTask != nil || pendingStart || routeA
      || captureRunning || stopping || cancelledGeneration != nil
    captureCancelled = true
    captureGeneration &+= 1
    activeCaptureGeneration = nil
    captureRunning = false
    recognitionTask?.cancel()
    recognitionTask = nil
    if let cancelledGeneration {
      webView?.evaluateJavaScript("cancelCapture(\(cancelledGeneration))")
    } else if routeA || stopping {
      webView?.evaluateJavaScript("cancelCapture()")
    }
    activeDirectRequest = nil
    pendingStart = false
    routeA = false
    stopping = false
    startedAt = nil
    pcm = Data()
    pendingUploadPayload = nil
    if hadDirect && pendingFallbackRequest == nil {
      reset()
    }
  }

  private func clearFallbackRequest() {
    pendingFallbackRequest = nil
    TinyPYVoice.clearPendingRequest()
    TinyPYVoice.clearResult()
  }

  func start() {
    guard vm.voiceKeyShown else { return }
    guard let destination = destinationProvider?(), !destination.documentIdentifier.isEmpty else {
      showError("输入框还没准备好，请稍后再试")
      return
    }
    forceClearUndo()
    cancelDirectRequest()
    clearFallbackRequest()
    pendingInsertText = nil
    guard TinyPYVoice.useRelay else {
      useFallback()
      return
    }
    guard AVAudioSession.sharedInstance().recordPermission == .granted else {
      showError("先在 TinyPY App 里允许麦克风")
      return
    }
    let stamp = VoiceRequestStamp(
      requestID: UUID().uuidString,
      documentIdentifier: destination.documentIdentifier,
      appearanceGeneration: destination.appearanceGeneration,
      isFallback: false
    )
    captureGeneration &+= 1
    let generation = captureGeneration
    activeCaptureGeneration = generation
    captureCancelled = false
    captureRunning = false
    activeDirectRequest = stamp
    guard loaded else {
      // First hold in this keyboard session: build the page, start when it reports ready.
      pendingStart = true
      startedAt = nil
      status = "preparing"
      message = "正在准备…"
      level = 0
      loadWebView()
      Task { @MainActor [weak self] in
        try? await Task.sleep(nanoseconds: 3_000_000_000)
        guard let self, self.pendingStart, self.activeCaptureGeneration == generation,
          !self.captureCancelled, self.activeDirectRequest?.requestID == stamp.requestID
        else { return }
        self.pendingStart = false
        self.useFallback()
      }
      return
    }
    beginCapture()
  }

  private func beginCapture() {
    guard vm.voiceKeyShown, let stamp = activeDirectRequest,
      let generation = activeCaptureGeneration, !captureCancelled
    else { return }
    guard let webView else {
      useFallback()
      return
    }
    pcm = Data()
    pendingUploadPayload = nil
    routeA = true
    captureRunning = false
    stopping = false
    startedAt = nil
    status = "preparing"
    message = "正在准备…"
    level = 0
    webView.evaluateJavaScript("startCapture(\(generation)); true") { [weak self] _, error in
      guard let self, error != nil else { return }
      Task { @MainActor in
        guard self.activeCaptureGeneration == generation, !self.captureCancelled,
          self.activeDirectRequest?.requestID == stamp.requestID
        else { return }
        self.useFallback()
      }
    }
    Task { @MainActor [weak self] in
      try? await Task.sleep(nanoseconds: 2_000_000_000)
      guard let self, self.routeA, self.pcm.isEmpty,
        self.status == "preparing" || self.status == "recording",
        self.activeCaptureGeneration == generation, !self.captureCancelled,
        self.activeDirectRequest?.requestID == stamp.requestID
      else { return }
      self.useFallback()
    }
  }

  func cancel() {
    if pendingStart || routeA || activeDirectRequest != nil {
      cancelDirectRequest()
      reset()
      return
    }
    if let pending = pendingFallbackRequest {
      clearFallbackRequest()
      openURL("fcitx://voice/cancel?request=\(pending.requestID)")
    }
    reset()
  }

  func finish() {
    guard status == "preparing" || status == "recording" else { return }
    if pendingStart || (routeA && !captureRunning) {
      cancelDirectRequest()
      showError("等出现“正在听”再说话")
      return
    }
    if let startedAt, Date().timeIntervalSince(startedAt) < 0.3 {
      cancel()
      return
    }
    if routeA {
      guard let generation = activeCaptureGeneration, let webView else {
        cancelDirectRequest()
        showError("没有录到声音")
        return
      }
      captureRunning = false
      stopping = true
      status = "recognizing"
      message = "识别中…"
      webView.evaluateJavaScript("stopCapture(\(generation))") { [weak self] _, error in
        guard let self, error != nil else { return }
        Task { @MainActor in
          guard self.activeCaptureGeneration == generation, self.stopping else { return }
          self.cancelDirectRequest()
          self.showError("没有录到声音")
        }
      }
    } else if let pending = pendingFallbackRequest {
      openURL("fcitx://voice/stop?request=\(pending.requestID)")
    } else {
      openURL("fcitx://voice/stop")
    }
  }

  private func eventGeneration(from body: [String: Any]) -> UInt64? {
    guard let number = body["generation"] as? NSNumber else { return nil }
    let raw = number.int64Value
    guard raw > 0, Double(raw) == number.doubleValue else { return nil }
    return UInt64(raw)
  }

  public func userContentController(
    _ userContentController: WKUserContentController, didReceive message: WKScriptMessage
  ) {
    guard vm.voiceKeyShown, let webView,
      userContentController === webView.configuration.userContentController,
      let body = message.body as? [String: Any], let event = body["event"] as? String
    else { return }
    switch event {
    case "ready":
      loaded = true
      if pendingStart, activeDirectRequest != nil, activeCaptureGeneration != nil,
        !captureCancelled
      {
        pendingStart = false
        beginCapture()
      }
    case "started":
      guard let generation = eventGeneration(from: body) else { return }
      guard activeDirectRequest != nil, routeA, !stopping, !captureCancelled,
        activeCaptureGeneration == generation
      else {
        webView.evaluateJavaScript("cancelCapture(\(generation))")
        return
      }
      captureRunning = true
      startedAt = Date()
      status = "recording"
      self.message = "正在听… 松开发送"
    case "pcm":
      guard let generation = eventGeneration(from: body),
        activeCaptureGeneration == generation, activeDirectRequest != nil, routeA,
        captureRunning, !stopping, !captureCancelled,
        let encoded = body["data"] as? String, let bytes = Data(base64Encoded: encoded)
      else { return }
      pcm.append(bytes)
      level = max(0, min(1, (body["level"] as? NSNumber)?.floatValue ?? 0))
      if let startedAt, Date().timeIntervalSince(startedAt) >= 60 { finish() }
    case "stopped":
      guard let generation = eventGeneration(from: body),
        activeCaptureGeneration == generation, !captureCancelled
      else { return }
      if stopping {
        stopping = false
        captureRunning = false
        activeCaptureGeneration = nil
        transcribe()
      } else if routeA && captureRunning {
        captureRunning = false
        activeCaptureGeneration = nil
        status = "recognizing"
        self.message = "识别中…"
        transcribe()
      }
    case "error":
      let error = body["name"] as? String ?? "NotSupportedError"
      if let generation = eventGeneration(from: body) {
        guard activeCaptureGeneration == generation, !captureCancelled,
          activeDirectRequest != nil
        else { return }
      } else {
        guard pendingStart, error == "WebViewError", !captureCancelled,
          activeDirectRequest != nil
        else { return }
        pendingStart = false
      }
      if ["NotAllowedError", "NotSupportedError", "SecurityError", "TypeError", "WebViewError"]
        .contains(error)
      {
        useFallback()
      } else {
        cancelDirectRequest()
        showError("无法打开麦克风")
      }
    default: break
    }
  }

  public func webView(
    _ webView: WKWebView,
    requestMediaCapturePermissionFor origin: WKSecurityOrigin,
    initiatedByFrame frame: WKFrameInfo,
    type: WKMediaCaptureType,
    decisionHandler: @escaping @MainActor @Sendable (WKPermissionDecision) -> Void
  ) {
    guard type == .microphone, vm.voiceKeyShown, webView === self.webView,
      activeDirectRequest != nil, activeCaptureGeneration != nil, !captureCancelled,
      routeA, !stopping, AVAudioSession.sharedInstance().recordPermission == .granted
    else {
      decisionHandler(.deny)
      return
    }
    decisionHandler(.grant)
  }

  public func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
    let script =
      "window.isSecureContext"
      + " ? window.webkit.messageHandlers.voice.postMessage({event:'ready'})"
      + " : window.webkit.messageHandlers.voice.postMessage("
      + "{event:'error',name:'WebViewError'})"
    webView.evaluateJavaScript(script)
  }

  public func webView(
    _ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error
  ) {
    loaded = false
    failPending()
  }

  private func failPending() {
    guard pendingStart else { return }
    pendingStart = false
    useFallback()
  }

  public func webView(
    _ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
    withError error: Error
  ) {
    loaded = false
    failPending()
  }

  private func uploadPendingPayload() async throws -> String {
    guard let body = pendingUploadPayload else {
      throw VoiceRelayError.unavailable
    }
    pendingUploadPayload = nil
    return try await VoiceRelayClient.transcribe(payload: body)
  }

  private func transcribe() {
    guard let request = activeDirectRequest else {
      reset()
      return
    }
    guard !pcm.isEmpty else {
      activeDirectRequest = nil
      showError("没有录到声音")
      return
    }
    pendingUploadPayload = VoiceRelayClient.body(pcm16kMono: pcm)
    pcm = Data()
    recognitionTask?.cancel()
    recognitionTask = Task {
      defer {
        if !Task.isCancelled { recognitionTask = nil }
      }
      do {
        guard !Task.isCancelled else { return }
        let raw = try await self.uploadPendingPayload()
        guard !Task.isCancelled else { return }
        let processed = await VoiceTextPipeline.process(
          raw, polishTimeout: Self.keyboardPolishTimeout
        )
        guard !Task.isCancelled else { return }
        let empty = processed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        await deliverDirectResult(empty ? raw : processed, for: request)
      } catch {
        guard !Task.isCancelled, vm.voiceKeyShown,
          activeDirectRequest?.requestID == request.requestID
        else { return }
        activeDirectRequest = nil
        showError(VoiceRelayClient.errorMessage(for: error))
      }
    }
  }

  private func waitForDirectDestination(
    for request: VoiceRequestStamp
  ) async -> VoiceDestination? {
    let deadline = ContinuousClock.now.advanced(
      by: .milliseconds(Int(Self.directDeliveryWaitLimit * 1000))
    )
    while !Task.isCancelled, vm.voiceKeyShown,
      activeDirectRequest?.requestID == request.requestID
    {
      if let destination = destinationProvider?() {
        return destination
      }
      if ContinuousClock.now >= deadline { return nil }
      try? await Task.sleep(nanoseconds: Self.directDeliveryPollInterval)
    }
    return nil
  }

  private func deliverDirectResult(_ text: String, for request: VoiceRequestStamp) async {
    guard !Task.isCancelled, vm.voiceKeyShown,
      activeDirectRequest?.requestID == request.requestID
    else { return }
    if let destination = await waitForDirectDestination(for: request) {
      guard !Task.isCancelled, vm.voiceKeyShown,
        activeDirectRequest?.requestID == request.requestID
      else { return }
      deliverResult(text, for: request, currentDestination: destination)
      return
    }
    guard !Task.isCancelled, vm.voiceKeyShown,
      activeDirectRequest?.requestID == request.requestID
    else { return }
    activeDirectRequest = nil
    presentPendingInsert(text)
  }

  private func deliverResult(
    _ text: String, for request: VoiceRequestStamp,
    currentDestination: VoiceDestination? = nil
  ) {
    let currentRequestID =
      request.isFallback ? pendingFallbackRequest?.requestID : activeDirectRequest?.requestID
    let destination = currentDestination ?? destinationProvider?()
    let decision = VoiceDestinationPolicy.decide(
      request: request,
      currentRequestID: currentRequestID,
      currentDestination: destination,
      voiceEnabled: vm.voiceKeyShown
    )
    if request.isFallback {
      clearFallbackRequest()
    } else if activeDirectRequest?.requestID == request.requestID {
      activeDirectRequest = nil
    }
    switch decision {
    case .insert:
      committingVoiceText = text
      let inserted = voiceCommitter?(text, request.destination, !request.isFallback) ?? false
      committingVoiceText = nil
      if inserted {
        reset()
      } else if vm.voiceKeyShown {
        presentPendingInsert(text)
      } else {
        reset()
      }
    case .offerInsert:
      presentPendingInsert(text)
    case .drop:
      reset()
    }
  }

  private func useFallback() {
    guard vm.voiceKeyShown else { return }
    let cancelledGeneration = activeCaptureGeneration
    captureCancelled = true
    captureGeneration &+= 1
    activeCaptureGeneration = nil
    captureRunning = false
    if let cancelledGeneration {
      webView?.evaluateJavaScript("cancelCapture(\(cancelledGeneration))")
    }
    let origin = activeDirectRequest
    let fallbackDestination = destinationProvider?()
    let stamp = VoiceRequestStamp(
      requestID: origin?.requestID ?? UUID().uuidString,
      documentIdentifier: origin?.documentIdentifier
        ?? fallbackDestination?.documentIdentifier ?? "",
      appearanceGeneration: origin?.appearanceGeneration
        ?? fallbackDestination?.appearanceGeneration ?? 0,
      isFallback: true
    )
    activeDirectRequest = nil
    pendingFallbackRequest = stamp
    pendingStart = false
    routeA = false
    stopping = false
    startedAt = nil
    pcm = Data()
    pendingUploadPayload = nil
    status = "fallback"
    message = "录完后从左上角返回原来的 App"
    TinyPYVoice.clearResult()
    TinyPYVoice.setPendingRequest(stamp)
    TinyPYVoice.writeState("fallback", message: message, requestID: stamp.requestID)
    if TinyPYVoice.useRelay {
      openURL("fcitx://voice/record?request=\(stamp.requestID)")
    } else {
      openURL("tinypy://voice")
    }
  }

  private func refreshFallbackState() {
    guard vm.voiceKeyShown, !routeA else { return }
    guard let pending = pendingFallbackRequest else { return }
    guard let stored = TinyPYVoice.pendingRequest() else {
      pendingFallbackRequest = nil
      reset()
      return
    }
    guard stored.requestID == pending.requestID else {
      pendingFallbackRequest = stored
      return
    }
    if let peeked = TinyPYVoice.peekResult() {
      guard peeked.requestID == pending.requestID else {
        TinyPYVoice.clearResult()
        return
      }
      guard destinationProvider?() != nil else { return }
      guard let result = TinyPYVoice.takeResult(), result.requestID == pending.requestID else {
        return
      }
      deliverResult(result.text, for: pending)
      return
    }
    let state = TinyPYVoice.state()
    if let stateRequestID = state.requestID, stateRequestID != pending.requestID {
      return
    }
    if state.status == "done" {
      // The result may have arrived between reading the file and reading the state.
      if TinyPYVoice.peekResult() == nil {
        clearFallbackRequest()
        reset()
      }
    } else if state.status == "error" {
      clearFallbackRequest()
      showError(state.message ?? VoiceRelayErrorCategory.other.message)
    } else if state.status == "idle" {
      // The app's recorder was cancelled: nothing will come back.
      clearFallbackRequest()
      reset()
    } else if state.status == "recognizing" || state.status == "recording"
      || state.status == "preparing"
    {
      status = state.status
      let fallbackText =
        state.status == "preparing"
        ? "正在准备…" : (state.status == "recording" ? "正在听…" : "识别中…")
      message = state.message ?? fallbackText
      level = state.status == "recording" ? state.level : 0
    }
  }

  private func presentPendingInsert(_ text: String) {
    guard vm.voiceKeyShown else {
      reset()
      return
    }
    routeA = false
    stopping = false
    startedAt = nil
    pcm = Data()
    pendingUploadPayload = nil
    errorGeneration &+= 1
    pendingInsertText = text
    status = "pendingInsert"
    message = "插入：\(text)"
    level = 0
  }

  func insertPendingResult() {
    guard status == "pendingInsert", let text = pendingInsertText else { return }
    committingVoiceText = text
    let inserted = voiceCommitter?(text, nil, false) ?? false
    committingVoiceText = nil
    if inserted {
      reset()
    }
  }

  func dismissPendingResult() {
    guard status == "pendingInsert" else { return }
    reset()
  }

  private func showError(_ text: String) {
    guard vm.voiceKeyShown else { return }
    routeA = false
    stopping = false
    pendingInsertText = nil
    status = "error"
    message = text
    level = 0
    errorGeneration &+= 1
    let generation = errorGeneration
    // An error stays readable for 5 s unless the next key press dismisses it sooner.
    Task { @MainActor [weak self] in
      try? await Task.sleep(nanoseconds: 5_000_000_000)
      guard let self, self.status == "error", self.errorGeneration == generation else { return }
      self.reset()
    }
  }

  private func reset() {
    errorGeneration &+= 1
    routeA = false
    captureRunning = false
    stopping = false
    startedAt = nil
    pcm = Data()
    pendingUploadPayload = nil
    pendingInsertText = nil
    status = "idle"
    message = nil
    level = 0
  }

  private static let html = """
    <!doctype html><meta charset="utf-8"><script>
    let currentGeneration = 0;
    const captures = new Map();
    const send = (body) => window.webkit.messageHandlers.voice.postMessage(body);
    const b64 = (bytes) => {
      let text = '';
      for (let i = 0; i < bytes.length; i += 8192) {
        text += String.fromCharCode(...bytes.subarray(i, i + 8192));
      }
      return btoa(text);
    };
    function isLive(capture) {
      return !capture.cancelled && !capture.stopped
        && capture.generation === currentGeneration;
    }
    function releaseCapture(capture) {
      if (!capture) return;
      capture.active = false;
      if (capture.timer !== null) {
        clearTimeout(capture.timer);
        capture.timer = null;
      }
      if (capture.processor) {
        try { capture.processor.onaudioprocess = null; } catch (_) {}
        try { capture.processor.disconnect(); } catch (_) {}
        capture.processor = null;
      }
      if (capture.source) {
        try { capture.source.disconnect(); } catch (_) {}
        capture.source = null;
      }
      if (capture.silent) {
        try { capture.silent.disconnect(); } catch (_) {}
        capture.silent = null;
      }
      if (capture.audio) {
        const ctx = capture.audio;
        capture.audio = null;
        try { ctx.close(); } catch (_) {}
      }
      if (capture.stream) {
        const s = capture.stream;
        capture.stream = null;
        try { s.getTracks().forEach((track) => track.stop()); } catch (_) {}
      }
      captures.delete(capture.generation);
    }
    function cancelOlderCaptures(maxGeneration) {
      for (const [gen, cap] of Array.from(captures.entries())) {
        if (maxGeneration < 0 || gen <= maxGeneration) {
          cap.cancelled = true;
          releaseCapture(cap);
        }
      }
    }
    async function startCapture(generation) {
      const gen = Number.isInteger(generation) && generation > 0
        ? generation : currentGeneration + 1;
      if (gen <= currentGeneration) return;
      currentGeneration = gen;
      cancelOlderCaptures(gen - 1);
      const capture = {
        generation: gen,
        stream: null,
        audio: null,
        source: null,
        processor: null,
        silent: null,
        timer: null,
        active: false,
        cancelled: false,
        stopped: false,
      };
      captures.set(gen, capture);
      try {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
          throw Object.assign(new Error('No mediaDevices'), { name: 'NotSupportedError' });
        }
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        capture.stream = stream;
        if (!isLive(capture)) {
          releaseCapture(capture);
          return;
        }
        const audio = new AudioContext({ sampleRate: 16000 });
        capture.audio = audio;
        await audio.resume();
        if (!isLive(capture)) {
          releaseCapture(capture);
          return;
        }
        const source = audio.createMediaStreamSource(stream);
        capture.source = source;
        const processor = audio.createScriptProcessor(4096, 1, 1);
        capture.processor = processor;
        const silent = audio.createGain();
        capture.silent = silent;
        silent.gain.value = 0;
        source.connect(processor);
        processor.connect(silent);
        silent.connect(audio.destination);
        if (!isLive(capture)) {
          releaseCapture(capture);
          return;
        }
        capture.active = true;
        processor.onaudioprocess = (event) => {
          if (!capture.active || !isLive(capture)) return;
          const input = event.inputBuffer.getChannelData(0);
          const ratio = audio.sampleRate / 16000;
          const count = Math.max(1, Math.floor(input.length / ratio));
          const pcm = new Int16Array(count);
          let sum = 0;
          for (let i = 0; i < count; i++) {
            const sample = Math.max(-1, Math.min(1, input[Math.floor(i * ratio)]));
            pcm[i] = sample < 0 ? sample * 32768 : sample * 32767;
            sum += sample * sample;
          }
          send({
            event: 'pcm',
            generation: gen,
            data: b64(new Uint8Array(pcm.buffer)),
            level: Math.min(1, Math.sqrt(sum / count) * 4),
          });
        };
        capture.timer = setTimeout(() => {
          capture.timer = null;
          if (capture.active && isLive(capture)) stopCapture(gen);
        }, 60000);
        send({ event: 'started', generation: gen });
      } catch (error) {
        const shouldReport = isLive(capture);
        releaseCapture(capture);
        if (shouldReport) {
          send({
            event: 'error',
            generation: gen,
            name: error && error.name ? error.name : 'WebViewError',
          });
        }
      }
    }
    function stopCapture(generation) {
      const gen = Number.isInteger(generation) && generation > 0
        ? generation : currentGeneration;
      const capture = captures.get(gen);
      if (!capture || capture.cancelled || capture.stopped) return;
      capture.stopped = true;
      const wasActive = capture.active;
      releaseCapture(capture);
      if (wasActive && gen === currentGeneration) {
        send({ event: 'stopped', generation: gen });
      }
    }
    function cancelCapture(generation) {
      if (Number.isInteger(generation) && generation > 0) {
        if (generation > currentGeneration) currentGeneration = generation;
        cancelOlderCaptures(generation);
        return;
      }
      currentGeneration += 1;
      cancelOlderCaptures(-1);
    }
    </script>
    """
}

struct VoiceWebView: View {
  @ObservedObject private var voice = VoiceRuntime.shared

  var body: some View {
    if let webView = voice.webView {
      VoiceWebViewHost(webView: webView)
    }
  }
}

private struct VoiceWebViewHost: UIViewRepresentable {
  let webView: WKWebView
  func makeUIView(context: Context) -> WKWebView { webView }
  func updateUIView(_ webView: WKWebView, context: Context) {}
}

struct VoiceKeyView: View {
  @Environment(\.colorScheme) private var colorScheme
  @ObservedObject private var voice = VoiceRuntime.shared
  // The keyboard appearance the finger went down in: a late release must not end a recording
  // the next keyboard has begun.
  @State private var pressSession = -1
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  private var isHoldingCapture: Bool {
    voice.status == "preparing" || voice.status == "recording"
  }

  var body: some View {
    let colors = VoiceKeyColors(colorScheme: colorScheme, isHoldingCapture: isHoldingCapture)
    return Image(systemName: isHoldingCapture ? "mic.fill" : "mic")
      .resizable().aspectRatio(contentMode: .fit).frame(height: height * 0.4)
      .accessibilityLabel("语音输入")
      .accessibilityIdentifier("TinyPYKey-Voice")
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: colors.background,
        pressedBackground: colors.pressedBackground,
        foreground: colors.foreground, shadow: getShadow(colorScheme),
        action: GestureAction(
          onPress: {
            pressSession = vm.touchSession
            voice.start()
          },
          onSwipe: { direction in if direction == .up { voice.cancel() } },
          onRelease: {
            if TinyPYVoice.useRelay, pressSession == vm.touchSession { voice.finish() }
          }
        ),
        pressedForeground: colors.pressedForeground)
  }
}

// The voice status takes the place of the toolbar or candidate bar at the bar's own height, so
// the keys never move down (e2e 47779623421: a status stacked above the bar pushed the bottom
// row off the keyboard).
struct VoiceBarSlot<Bar: View>: View {
  @ObservedObject private var voice = VoiceRuntime.shared
  @Environment(\.totalHeight) private var totalHeight
  let hasBar: Bool
  let bar: Bar

  init(hasBar: Bool, @ViewBuilder bar: () -> Bar) {
    self.hasBar = hasBar
    self.bar = bar()
  }

  var body: some View {
    if hasBar, voice.statusShown {
      VoiceStatusView()
        .frame(maxWidth: .infinity)
        .frame(height: getBarHeight(totalHeight))
    } else if hasBar, let undo = voice.undoInsertion {
      HStack {
        Button("撤销语音", role: .destructive) {
          voice.forceClearUndo()
          undo()
        }
        .accessibilityIdentifier("TinyPYVoiceUndo")
        Spacer()
        Button("保留") { voice.forceClearUndo() }
      }
      .padding(.horizontal, 16)
      .frame(height: getBarHeight(totalHeight))
    } else {
      bar
    }
  }
}

struct VoiceStatusView: View {
  @Environment(\.colorScheme) private var colorScheme
  @ObservedObject private var voice = VoiceRuntime.shared

  private var fallbackMessage: String {
    switch voice.status {
    case "preparing": return "正在准备…"
    case "recording": return "正在听… 松开发送"
    default: return "识别中…"
    }
  }

  var body: some View {
    if voice.statusShown {
      if voice.status == "pendingInsert", let text = voice.pendingInsertText {
        HStack(spacing: 4) {
          Button {
            voice.insertPendingResult()
          } label: {
            Text("插入：\(text)")
              .font(.system(size: candidateFontSize))
              .lineLimit(1)
              .truncationMode(.tail)
              .foregroundStyle(getNormalForeground(colorScheme))
              .padding(.horizontal, 12)
              .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
          }
          .accessibilityLabel("插入：\(text)")
          .accessibilityIdentifier("TinyPYVoicePendingInsert")
          Button {
            voice.dismissPendingResult()
          } label: {
            Image(systemName: "xmark")
              .font(.footnote)
              .foregroundStyle(Color.secondary)
              .frame(width: 36, height: 36)
          }
          .accessibilityLabel("关闭语音结果")
          .accessibilityIdentifier("TinyPYVoiceDismissPending")
        }
        .frame(maxWidth: .infinity, minHeight: 28)
        .accessibilityIdentifier("TinyPYVoiceStatus")
      } else {
        HStack(spacing: 8) {
          Text(voice.message ?? fallbackMessage)
            .lineLimit(1)
            .truncationMode(.tail)
          if voice.status == "recording" {
            ProgressView(value: Double(voice.level)).frame(width: 80)
          }
        }
        .font(.footnote)
        .padding(.horizontal, 12)
        .frame(maxWidth: .infinity, minHeight: 28)
        .foregroundStyle(voice.status == "error" ? Color.red : Color.secondary)
        .accessibilityIdentifier("TinyPYVoiceStatus")
      }
    }
  }
}
