import AVFoundation
import FcitxIpc
import Foundation
import SwiftUI
import SwiftUtil
import WebKit

@MainActor
public final class VoiceRuntime: NSObject, ObservableObject, WKNavigationDelegate, WKUIDelegate,
  WKScriptMessageHandler
{
  public static let shared = VoiceRuntime()
  @Published private(set) var status = "idle"
  @Published private(set) var message: String?
  @Published private(set) var pendingInsertText: String?
  @Published private(set) var level: Float = 0

  // Built on the first hold of the mic key, never while the key is off: a WKWebView made at
  // every keyboard appearance cost about 5 MiB before any typing (e2e 47731383621).
  @Published private(set) var webView: WKWebView?
  private var loaded = false
  private var pendingStart = false
  private var routeA = false
  private var pcm = Data()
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
    guard let webView else { return }
    webView.evaluateJavaScript("cancelCapture()")
    webView.stopLoading()
    webView.configuration.userContentController.removeScriptMessageHandler(forName: "voice")
    self.webView = nil
    loaded = false
    pendingStart = false
  }

  var statusShown: Bool { status != "idle" && status != "done" }

  public func dismissTransientStatus() {
    if status == "error" || status == "pendingInsert" {
      reset()
    } else if status == "fallback", TinyPYVoice.state().status == "fallback" {
      clearFallbackRequest()
      reset()
    }
  }

  // A setting change can arrive while recognition or an app fallback is in flight.
  public func clearStatus() {
    fallbackTimer?.invalidate()
    fallbackTimer = nil
    cancelDirectRequest()
    clearFallbackRequest()
    reset()
  }

  public func appear() {
    fallbackTimer?.invalidate()
    fallbackTimer = nil
    if status == "error" || status == "pendingInsert" { reset() }
    guard vm.voiceKeyShown else {
      releaseWebView()
      clearStatus()
      return
    }
    if pendingFallbackRequest == nil, let stored = TinyPYVoice.pendingRequest() {
      pendingFallbackRequest = stored
      let state = TinyPYVoice.state()
      if state.requestID == nil || state.requestID == stored.requestID {
        if state.status == "fallback" || state.status == "recording"
          || state.status == "recognizing"
        {
          status = state.status
          message = state.message
          level = state.level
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
    fallbackTimer?.invalidate()
    fallbackTimer = nil
    cancelDirectRequest()
    if status == "pendingInsert" || status == "error" {
      reset()
    }
  }

  private func cancelDirectRequest() {
    let hadDirect =
      activeDirectRequest != nil || recognitionTask != nil || pendingStart || routeA || stopping
    recognitionTask?.cancel()
    recognitionTask = nil
    if routeA || stopping {
      webView?.evaluateJavaScript("cancelCapture()")
    }
    activeDirectRequest = nil
    pendingStart = false
    routeA = false
    stopping = false
    startedAt = nil
    pcm.removeAll(keepingCapacity: true)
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
    guard AVAudioSession.sharedInstance().recordPermission == .granted else {
      showError("先在 TinyPY App 里允许麦克风")
      return
    }
    cancelDirectRequest()
    clearFallbackRequest()
    pendingInsertText = nil
    let destination = destinationProvider?()
    let stamp = VoiceRequestStamp(
      requestID: UUID().uuidString,
      documentIdentifier: destination?.documentIdentifier ?? "",
      appearanceGeneration: destination?.appearanceGeneration ?? 0,
      isFallback: false
    )
    activeDirectRequest = stamp
    guard loaded else {
      // First hold in this keyboard session: build the page, start when it reports ready.
      pendingStart = true
      let holdStartedAt = Date()
      startedAt = holdStartedAt
      status = "recording"
      message = "正在准备…"
      level = 0
      loadWebView()
      Task { @MainActor [weak self] in
        try? await Task.sleep(nanoseconds: 3_000_000_000)
        guard let self, self.startedAt == holdStartedAt, self.pendingStart,
          self.activeDirectRequest?.requestID == stamp.requestID
        else { return }
        self.pendingStart = false
        self.useFallback()
      }
      return
    }
    beginCapture()
  }

  private func beginCapture() {
    guard let stamp = activeDirectRequest else { return }
    guard let webView else {
      useFallback()
      return
    }
    pcm.removeAll(keepingCapacity: true)
    routeA = true
    stopping = false
    let holdStartedAt = Date()
    startedAt = holdStartedAt
    status = "recording"
    message = "正在听… 松开发送"
    level = 0
    webView.evaluateJavaScript("startCapture(); true") { [weak self] _, error in
      guard let self, error != nil else { return }
      Task { @MainActor in
        guard self.startedAt == holdStartedAt,
          self.activeDirectRequest?.requestID == stamp.requestID
        else { return }
        self.useFallback()
      }
    }
    Task { @MainActor [weak self] in
      try? await Task.sleep(nanoseconds: 2_000_000_000)
      guard let self, self.startedAt == holdStartedAt, self.routeA, self.pcm.isEmpty,
        self.status == "recording", self.activeDirectRequest?.requestID == stamp.requestID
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
    guard status == "recording" else { return }
    if pendingStart {
      cancelDirectRequest()
      showError("等出现“正在听”再说话")
      return
    }
    if let startedAt, Date().timeIntervalSince(startedAt) < 0.3 {
      cancel()
      return
    }
    if routeA {
      stopping = true
      status = "recognizing"
      message = "识别中…"
      webView?.evaluateJavaScript("stopCapture()")
    } else if let pending = pendingFallbackRequest {
      openURL("fcitx://voice/stop?request=\(pending.requestID)")
    } else {
      openURL("fcitx://voice/stop")
    }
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
      if pendingStart && activeDirectRequest != nil {
        pendingStart = false
        beginCapture()
      }
    case "started":
      guard activeDirectRequest != nil else { return }
      routeA = true
      status = "recording"
      self.message = "正在听… 松开发送"
    case "pcm":
      guard activeDirectRequest != nil,
        let encoded = body["data"] as? String,
        let bytes = Data(base64Encoded: encoded)
      else {
        return
      }
      pcm.append(bytes)
      level = max(0, min(1, (body["level"] as? NSNumber)?.floatValue ?? 0))
      if let startedAt, Date().timeIntervalSince(startedAt) >= 60 { finish() }
    case "stopped":
      guard stopping else { return }
      stopping = false
      transcribe()
    case "error":
      guard activeDirectRequest != nil else { return }
      let error = body["name"] as? String ?? "NotSupportedError"
      if ["NotAllowedError", "NotSupportedError", "SecurityError", "TypeError", "WebViewError"]
        .contains(error)
      {
        useFallback()
      } else {
        activeDirectRequest = nil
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
    guard AVAudioSession.sharedInstance().recordPermission == .granted else {
      decisionHandler(.deny)
      return
    }
    decisionHandler(type == .microphone ? .grant : .deny)
  }

  public func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
    webView.evaluateJavaScript(
      "window.isSecureContext ? window.webkit.messageHandlers.voice.postMessage({event:'ready'}) : window.webkit.messageHandlers.voice.postMessage({event:'error',name:'WebViewError'})"
    )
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
    let audio = Self.wav(pcm)
    recognitionTask?.cancel()
    recognitionTask = Task {
      defer {
        if !Task.isCancelled { recognitionTask = nil }
      }
      do {
        let text = try await VoiceRelayClient.transcribe(audio: audio)
        guard !Task.isCancelled else { return }
        deliverResult(text, for: request)
      } catch {
        guard !Task.isCancelled, vm.voiceKeyShown,
          activeDirectRequest?.requestID == request.requestID
        else { return }
        activeDirectRequest = nil
        showError(VoiceRelayClient.errorMessage(for: error))
      }
    }
  }

  private func deliverResult(_ text: String, for request: VoiceRequestStamp) {
    let currentRequestID =
      request.isFallback ? pendingFallbackRequest?.requestID : activeDirectRequest?.requestID
    let currentDestination = destinationProvider?()
    let decision = VoiceDestinationPolicy.decide(
      request: request,
      currentRequestID: currentRequestID,
      currentDestination: currentDestination,
      voiceEnabled: vm.voiceKeyShown
    )
    if request.isFallback {
      clearFallbackRequest()
    } else if activeDirectRequest?.requestID == request.requestID {
      activeDirectRequest = nil
    }
    switch decision {
    case .insert:
      let inserted = voiceCommitter?(text, request.destination, !request.isFallback) ?? false
      if inserted {
        reset()
      } else if vm.voiceKeyShown, destinationProvider?() != nil {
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
    routeA = false
    stopping = false
    pcm.removeAll(keepingCapacity: true)
    status = "fallback"
    message = "录完后从左上角返回原来的 App"
    TinyPYVoice.clearResult()
    TinyPYVoice.setPendingRequest(stamp)
    TinyPYVoice.writeState("fallback", message: message, requestID: stamp.requestID)
    openURL("fcitx://voice/record?request=\(stamp.requestID)")
  }

  private func refreshFallbackState() {
    guard vm.voiceKeyShown, !routeA else { return }
    guard let pending = pendingFallbackRequest else {
      if TinyPYVoice.peekResult() != nil {
        TinyPYVoice.clearResult()
      }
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
    if state.status == "error" {
      clearFallbackRequest()
      showError(state.message ?? VoiceRelayErrorCategory.other.message)
    } else if state.status == "idle" {
      // The app's recorder was cancelled: nothing will come back.
      clearFallbackRequest()
      reset()
    } else if state.status == "recognizing" || state.status == "recording" {
      status = state.status
      message = state.message ?? (state.status == "recording" ? "正在听…" : "识别中…")
      level = state.level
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
    pcm.removeAll(keepingCapacity: true)
    errorGeneration &+= 1
    pendingInsertText = text
    status = "pendingInsert"
    message = "插入：\(text)"
    level = 0
  }

  func insertPendingResult() {
    guard status == "pendingInsert", let text = pendingInsertText else { return }
    let inserted = voiceCommitter?(text, nil, false) ?? false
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
    stopping = false
    startedAt = nil
    pcm.removeAll(keepingCapacity: true)
    pendingInsertText = nil
    status = "idle"
    message = nil
    level = 0
  }

  private static func wav(_ pcm: Data) -> Data {
    var output = Data("RIFF".utf8)
    output.append(contentsOf: UInt32(36 + pcm.count).littleEndianBytes)
    output.append(contentsOf: Data("WAVEfmt ".utf8))
    output.append(contentsOf: UInt32(16).littleEndianBytes)
    output.append(contentsOf: UInt16(1).littleEndianBytes)
    output.append(contentsOf: UInt16(1).littleEndianBytes)
    output.append(contentsOf: UInt32(16_000).littleEndianBytes)
    output.append(contentsOf: UInt32(32_000).littleEndianBytes)
    output.append(contentsOf: UInt16(2).littleEndianBytes)
    output.append(contentsOf: UInt16(16).littleEndianBytes)
    output.append(contentsOf: Data("data".utf8))
    output.append(contentsOf: UInt32(pcm.count).littleEndianBytes)
    output.append(pcm)
    return output
  }

  private static let html = """
    <!doctype html><meta charset="utf-8"><script>
    let stream, audio, source, processor, silent, active = false;
    const send = (body) => window.webkit.messageHandlers.voice.postMessage(body);
    const b64 = (bytes) => { let text = ''; for (let i = 0; i < bytes.length; i += 8192) text += String.fromCharCode(...bytes.subarray(i, i + 8192)); return btoa(text); };
    async function startCapture() {
      try {
        stream = await navigator.mediaDevices.getUserMedia({audio: true});
        audio = new AudioContext({sampleRate: 16000}); await audio.resume();
        source = audio.createMediaStreamSource(stream); processor = audio.createScriptProcessor(4096, 1, 1);
        silent = audio.createGain(); silent.gain.value = 0; source.connect(processor); processor.connect(silent); silent.connect(audio.destination); active = true; send({event:'started'});
        processor.onaudioprocess = (event) => { if (!active) return; const input = event.inputBuffer.getChannelData(0); const ratio = audio.sampleRate / 16000; const count = Math.max(1, Math.floor(input.length / ratio)); const pcm = new Int16Array(count); let sum = 0; for (let i = 0; i < count; i++) { const sample = Math.max(-1, Math.min(1, input[Math.floor(i * ratio)])); pcm[i] = sample < 0 ? sample * 32768 : sample * 32767; sum += sample * sample; } send({event:'pcm', data:b64(new Uint8Array(pcm.buffer)), level:Math.min(1, Math.sqrt(sum / count) * 4)}); };
        setTimeout(() => { if (active) stopCapture(); }, 60000);
      } catch (error) { send({event:'error', name:error && error.name ? error.name : 'WebViewError'}); }
    }
    function stopCapture() { if (!active) return; active = false; if (processor) { processor.onaudioprocess = null; processor.disconnect(); } if (source) source.disconnect(); if (silent) silent.disconnect(); if (audio) audio.close(); if (stream) stream.getTracks().forEach((track) => track.stop()); stream = null; send({event:'stopped'}); }
    function cancelCapture() { if (!active) return; active = false; if (stream) stream.getTracks().forEach((track) => track.stop()); if (processor) processor.disconnect(); if (source) source.disconnect(); if (silent) silent.disconnect(); if (audio) audio.close(); stream = null; }
    </script>
    """
}

extension FixedWidthInteger {
  fileprivate var littleEndianBytes: [UInt8] { withUnsafeBytes(of: littleEndian) { Array($0) } }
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
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  var body: some View {
    Image(systemName: voice.status == "recording" ? "mic.fill" : "mic")
      .resizable().aspectRatio(contentMode: .fit).frame(height: height * 0.4)
      .accessibilityLabel("语音输入")
      .accessibilityIdentifier("TinyPYKey-Voice")
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getFunctionBackground(colorScheme),
        pressedBackground: voice.status == "recording"
          ? .accentColor : getNormalBackground(colorScheme),
        foreground: getNormalForeground(colorScheme), shadow: getShadow(colorScheme),
        action: GestureAction(
          onPress: { voice.start() },
          onSwipe: { direction in if direction == .up { voice.cancel() } },
          onRelease: { voice.finish() }
        ),
        pressedForeground: .white)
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
    } else {
      bar
    }
  }
}

struct VoiceStatusView: View {
  @Environment(\.colorScheme) private var colorScheme
  @ObservedObject private var voice = VoiceRuntime.shared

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
          Text(voice.message ?? (voice.status == "recording" ? "正在听… 松开发送" : "识别中…"))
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
