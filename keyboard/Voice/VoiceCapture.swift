import AVFoundation
import FcitxIpc
import Foundation
import SwiftUI
import SwiftUtil
import WebKit

@MainActor
final class VoiceRuntime: NSObject, ObservableObject, WKNavigationDelegate, WKUIDelegate,
  WKScriptMessageHandler
{
  static let shared = VoiceRuntime()
  @Published private(set) var status = "idle"
  @Published private(set) var message: String?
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

  private override init() {
    super.init()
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
    webView.stopLoading()
    webView.configuration.userContentController.removeScriptMessageHandler(forName: "voice")
    self.webView = nil
    loaded = false
    pendingStart = false
  }

  var statusShown: Bool { status != "idle" && status != "done" }

  // A setting change can arrive while recognition or an app fallback is in flight.
  func clearStatus() {
    disappear()
    recognitionTask?.cancel()
    recognitionTask = nil
    pendingStart = false
    reset()
  }

  func appear() {
    fallbackTimer?.invalidate()
    fallbackTimer = nil
    if status == "error" { reset() }
    guard vm.voiceKeyShown else {
      releaseWebView()
      clearStatus()
      return
    }
    fallbackTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in
      Task { @MainActor in self?.refreshFallbackState() }
    }
  }

  func disappear() {
    fallbackTimer?.invalidate()
    fallbackTimer = nil
  }

  func start() {
    guard vm.voiceKeyShown else { return }
    guard AVAudioSession.sharedInstance().recordPermission == .granted else {
      showError("先在 TinyPY App 里允许麦克风")
      return
    }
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
        guard let self, self.startedAt == holdStartedAt, self.pendingStart else { return }
        self.pendingStart = false
        self.useFallback()
      }
      return
    }
    beginCapture()
  }

  private func beginCapture() {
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
        guard self.startedAt == holdStartedAt else { return }
        self.useFallback()
      }
    }
    Task { @MainActor [weak self] in
      try? await Task.sleep(nanoseconds: 2_000_000_000)
      guard let self, self.startedAt == holdStartedAt, self.routeA, self.pcm.isEmpty,
        self.status == "recording"
      else { return }
      self.useFallback()
    }
  }

  func cancel() {
    if pendingStart {
      pendingStart = false
      reset()
      return
    }
    if routeA {
      webView?.evaluateJavaScript("cancelCapture()")
    } else {
      openURL("fcitx://voice/cancel")
    }
    reset()
  }

  func finish() {
    guard status == "recording" else { return }
    if pendingStart {
      pendingStart = false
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
    } else {
      openURL("fcitx://voice/stop")
    }
  }

  func userContentController(
    _ userContentController: WKUserContentController, didReceive message: WKScriptMessage
  ) {
    guard vm.voiceKeyShown, let webView,
      userContentController === webView.configuration.userContentController,
      let body = message.body as? [String: Any], let event = body["event"] as? String
    else { return }
    switch event {
    case "ready":
      loaded = true
      if pendingStart {
        pendingStart = false
        beginCapture()
      }
    case "started":
      routeA = true
      status = "recording"
      self.message = "正在听… 松开发送"
    case "pcm":
      guard let encoded = body["data"] as? String, let bytes = Data(base64Encoded: encoded) else {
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
      let error = body["name"] as? String ?? "NotSupportedError"
      if ["NotAllowedError", "NotSupportedError", "SecurityError", "TypeError", "WebViewError"]
        .contains(error)
      {
        useFallback()
      } else {
        showError("无法打开麦克风")
      }
    default: break
    }
  }

  func webView(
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

  func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
    webView.evaluateJavaScript(
      "window.isSecureContext ? window.webkit.messageHandlers.voice.postMessage({event:'ready'}) : window.webkit.messageHandlers.voice.postMessage({event:'error',name:'WebViewError'})"
    )
  }

  func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
    loaded = false
    failPending()
  }

  private func failPending() {
    guard pendingStart else { return }
    pendingStart = false
    useFallback()
  }

  func webView(
    _ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
    withError error: Error
  ) {
    loaded = false
    failPending()
  }

  private func transcribe() {
    guard !pcm.isEmpty else {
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
        guard !Task.isCancelled, vm.voiceKeyShown else { return }
        guard !text.isEmpty else { throw VoiceRelayError.invalidResponse }
        client.commitString(text)
        reset()
      } catch {
        guard !Task.isCancelled, vm.voiceKeyShown else { return }
        switch error as? VoiceRelayError {
        case .network?:
          showError("没有网络")
        case .refused(_, let status, let hasLimit)?:
          showError(status == 429 || hasLimit ? "每日语音额度已用完" : "语音中继拒绝了请求")
        default:
          showError("语音识别没有成功")
        }
      }
    }
  }

  private func useFallback() {
    guard vm.voiceKeyShown else { return }
    routeA = false
    status = "fallback"
    message = "录完后从左上角返回原来的 App"
    _ = TinyPYVoice.takeResult()
    TinyPYVoice.writeState("fallback", message: message)
    openURL("fcitx://voice/record")
  }

  private func refreshFallbackState() {
    guard vm.voiceKeyShown, !routeA, status == "fallback" || status == "recognizing" else {
      return
    }
    let state = TinyPYVoice.state()
    if state.status == "error" {
      showError(state.message ?? "语音识别没有成功")
    } else if state.status == "idle" {
      // The app's recorder was cancelled: nothing will come back.
      reset()
      return
    } else if state.status == "recognizing" || state.status == "recording" {
      status = state.status
      message = state.message ?? (state.status == "recording" ? "正在听…" : "识别中…")
      level = state.level
    }
    guard let result = TinyPYVoice.takeResult() else { return }
    client.commitString(result)
    reset()
  }

  private func showError(_ text: String) {
    guard vm.voiceKeyShown else { return }
    routeA = false
    status = "error"
    message = text
    level = 0
    // An error stays readable for 5 s, then the bar comes back.
    Task { @MainActor [weak self] in
      try? await Task.sleep(nanoseconds: 5_000_000_000)
      guard let self, self.status == "error", self.message == text else { return }
      self.reset()
    }
  }

  private func reset() {
    routeA = false
    stopping = false
    startedAt = nil
    pcm.removeAll(keepingCapacity: true)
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
  @ObservedObject private var voice = VoiceRuntime.shared

  var body: some View {
    if voice.statusShown {
      HStack(spacing: 8) {
        Text(voice.message ?? (voice.status == "recording" ? "正在听… 松开发送" : "识别中…"))
        if voice.status == "recording" {
          ProgressView(value: Double(voice.level)).frame(width: 80)
        }
      }
      .font(.footnote)
      .frame(maxWidth: .infinity, minHeight: 28)
      .foregroundStyle(voice.status == "error" ? Color.red : Color.secondary)
      .accessibilityIdentifier("TinyPYVoiceStatus")
    }
  }
}
