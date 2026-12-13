import AVFoundation
import Combine
import Foundation
import SwiftUI
import SwiftUtil

@MainActor
final class VoiceRecorder: NSObject, ObservableObject, AVAudioRecorderDelegate {
  static let shared = VoiceRecorder()
  @Published var presenting = false
  private var recorder: AVAudioRecorder?
  private var recordingURL: URL?
  private var activeRequestID: String?
  private var captureGeneration: UInt64 = 0
  private var startTask: Task<Void, Never>?
  private var transcriptionTask: Task<Void, Never>?
  private var pendingStop = false
  private var pendingCancel = false
  private var discarding = false

  private override init() {}

  func handle(_ url: URL) {
    let requestID = TinyPYVoice.requestID(from: url)
    switch url.host {
    case "voice" where url.path == "/record": start(requestID: requestID)
    case "voice" where url.path == "/stop": stop(requestID: requestID)
    case "voice" where url.path == "/cancel": cancel(requestID: requestID)
    default: break
    }
  }

  func requestPermission() async -> Bool {
    await withCheckedContinuation { continuation in
      if #available(iOS 17, *) {
        AVAudioApplication.requestRecordPermission { @Sendable allowed in
          continuation.resume(returning: allowed)
        }
      } else {
        AVAudioSession.sharedInstance().requestRecordPermission { @Sendable allowed in
          continuation.resume(returning: allowed)
        }
      }
    }
  }

  private func start(requestID: String?) {
    startTask?.cancel()
    startTask = nil
    transcriptionTask?.cancel()
    transcriptionTask = nil
    recorder?.delegate = nil
    recorder?.stop()
    recorder = nil
    if let oldURL = recordingURL {
      try? FileManager.default.removeItem(at: oldURL)
      recordingURL = nil
    }
    captureGeneration &+= 1
    let generation = captureGeneration
    let resolvedRequestID =
      requestID ?? TinyPYVoice.pendingRequest()?.requestID ?? UUID().uuidString
    activeRequestID = resolvedRequestID
    TinyPYVoice.clearResult()
    guard VoiceRelayConfig.isConfigured else {
      TinyPYVoice.writeState(
        "error",
        message: VoiceRelayClient.errorMessage(for: VoiceRelayError.unavailable),
        requestID: resolvedRequestID
      )
      return
    }
    pendingStop = false
    pendingCancel = false
    discarding = false
    TinyPYVoice.writeState("preparing", message: "正在准备…", requestID: resolvedRequestID)
    presenting = true
    startTask = Task { [weak self] in
      guard let self else { return }
      defer {
        if self.captureGeneration == generation {
          self.startTask = nil
        }
      }
      guard await requestPermission() else {
        guard !Task.isCancelled, self.captureGeneration == generation,
          self.activeRequestID == resolvedRequestID
        else { return }
        TinyPYVoice.writeState(
          "error",
          message: "麦克风权限被拒绝，请在设置中允许 TinyPY 使用麦克风",
          requestID: resolvedRequestID
        )
        self.presenting = false
        return
      }
      guard !Task.isCancelled, self.captureGeneration == generation,
        self.activeRequestID == resolvedRequestID
      else { return }
      guard !self.pendingCancel else {
        self.presenting = false
        TinyPYVoice.writeState("idle", requestID: resolvedRequestID)
        return
      }
      guard !self.pendingStop else {
        self.activeRequestID = nil
        self.presenting = false
        TinyPYVoice.writeState("error", message: "等出现“正在听”再说话", requestID: resolvedRequestID)
        return
      }
      let url = appGroupTmp.appendingPathComponent("tinypy-voice-\(resolvedRequestID).wav")
      self.recordingURL = url
      do {
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.record, mode: .measurement, options: [.duckOthers])
        try session.setPreferredSampleRate(16_000)
        try session.setActive(true, options: .notifyOthersOnDeactivation)
        let settings: [String: Any] = [
          AVFormatIDKey: kAudioFormatLinearPCM,
          AVSampleRateKey: 16_000,
          AVNumberOfChannelsKey: 1,
          AVLinearPCMBitDepthKey: 16,
          AVLinearPCMIsFloatKey: false,
          AVLinearPCMIsBigEndianKey: false,
        ]
        let audioRecorder = try AVAudioRecorder(url: url, settings: settings)
        audioRecorder.delegate = self
        audioRecorder.isMeteringEnabled = true
        guard !Task.isCancelled, self.captureGeneration == generation,
          !self.pendingCancel, !self.pendingStop
        else {
          try? FileManager.default.removeItem(at: url)
          if self.captureGeneration == generation {
            self.recordingURL = nil
            try? session.setActive(false, options: .notifyOthersOnDeactivation)
            self.presenting = false
          }
          return
        }
        guard audioRecorder.record(forDuration: 60) else {
          throw VoiceRelayError.unavailable
        }
        self.recorder = audioRecorder
        TinyPYVoice.writeState("recording", message: "正在听…", requestID: resolvedRequestID)
        self.pollMeter(generation: generation)
      } catch {
        try? FileManager.default.removeItem(at: url)
        guard !Task.isCancelled, self.captureGeneration == generation,
          self.activeRequestID == resolvedRequestID
        else { return }
        self.recordingURL = nil
        try? AVAudioSession.sharedInstance().setActive(
          false, options: .notifyOthersOnDeactivation)
        TinyPYVoice.writeState("error", message: "无法打开麦克风", requestID: resolvedRequestID)
        self.presenting = false
      }
    }
  }

  private func pollMeter(generation: UInt64) {
    guard generation == captureGeneration, let recorder, recorder.isRecording else { return }
    recorder.updateMeters()
    let power = max(0, min(1, (recorder.averagePower(forChannel: 0) + 60) / 60))
    TinyPYVoice.writeState(
      "recording", message: "正在听…", level: power, requestID: activeRequestID
    )
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { [weak self] in
      Task { @MainActor in self?.pollMeter(generation: generation) }
    }
  }

  private func stop(requestID: String?) {
    if let requestID, let activeRequestID, requestID != activeRequestID { return }
    guard let recorder, recorder.isRecording else {
      pendingStop = true
      return
    }
    pendingStop = false
    discarding = false
    recorder.stop()
    TinyPYVoice.writeState("recognizing", requestID: activeRequestID)
  }

  private func cancel(requestID: String?) {
    if let requestID, let activeRequestID, requestID != activeRequestID { return }
    let cancelledID = activeRequestID ?? requestID
    captureGeneration &+= 1
    pendingCancel = true
    pendingStop = false
    discarding = true
    startTask?.cancel()
    startTask = nil
    transcriptionTask?.cancel()
    transcriptionTask = nil
    recorder?.delegate = nil
    recorder?.stop()
    recorder = nil
    if let oldURL = recordingURL {
      try? FileManager.default.removeItem(at: oldURL)
      recordingURL = nil
    }
    activeRequestID = nil
    try? FileManager.default.removeItem(at: appGroupTmp.appendingPathComponent("tinypy-voice.wav"))
    TinyPYVoice.clearResult()
    TinyPYVoice.writeState("idle", requestID: cancelledID)
    presenting = false
    try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
  }

  nonisolated func audioRecorderDidFinishRecording(
    _ recorder: AVAudioRecorder, successfully flag: Bool
  ) {
    let url = recorder.url
    Task { @MainActor in
      if self.discarding || self.recordingURL != url {
        try? FileManager.default.removeItem(at: url)
        if self.recordingURL == url {
          self.discarding = false
          self.recorder = nil
          self.recordingURL = nil
          self.presenting = false
          try? AVAudioSession.sharedInstance().setActive(
            false, options: .notifyOthersOnDeactivation)
        }
        return
      }
      guard let requestID = self.activeRequestID ?? TinyPYVoice.pendingRequest()?.requestID else {
        try? FileManager.default.removeItem(at: url)
        self.recorder = nil
        self.recordingURL = nil
        self.presenting = false
        try? AVAudioSession.sharedInstance().setActive(
          false, options: .notifyOthersOnDeactivation)
        return
      }
      guard flag else {
        try? FileManager.default.removeItem(at: url)
        TinyPYVoice.writeState("error", message: "没有录到声音", requestID: requestID)
        self.recorder = nil
        self.recordingURL = nil
        self.presenting = false
        try? AVAudioSession.sharedInstance().setActive(
          false, options: .notifyOthersOnDeactivation)
        return
      }
      TinyPYVoice.writeState("recognizing", requestID: requestID)
      self.transcriptionTask?.cancel()
      self.transcriptionTask = Task { @MainActor [weak self] in
        guard let self else { return }
        defer {
          try? FileManager.default.removeItem(at: url)
          if self.activeRequestID == requestID {
            self.recorder = nil
            self.recordingURL = nil
            self.presenting = false
            self.transcriptionTask = nil
            try? AVAudioSession.sharedInstance().setActive(
              false, options: .notifyOthersOnDeactivation)
          }
        }
        do {
          let text = try await VoiceRelayClient.transcribe(audio: Data(contentsOf: url))
          guard !Task.isCancelled, self.activeRequestID == requestID else { return }
          TinyPYVoice.setResult(text, requestID: requestID)
          TinyPYVoice.writeState("done", requestID: requestID)
        } catch {
          guard !Task.isCancelled, self.activeRequestID == requestID else { return }
          TinyPYVoice.writeState(
            "error",
            message: VoiceRelayClient.errorMessage(for: error),
            requestID: requestID
          )
        }
      }
    }
  }
}

struct VoiceRecordingView: View {
  @ObservedObject var recorder: VoiceRecorder
  @State private var status = "idle"
  @State private var message: String?
  @State private var level: Float = 0

  private func refresh() {
    let state = TinyPYVoice.state()
    status = state.status
    message = state.message
    level = state.level
  }

  private var fallbackMessage: String {
    switch status {
    case "recognizing": return "识别中…"
    case "recording": return "正在听…"
    default: return "正在准备…"
    }
  }

  var body: some View {
    VStack(spacing: 20) {
      Text("语音输入").font(.title2.bold())
      Text(message ?? fallbackMessage)
      ProgressView(value: Double(level))
        .tint(status == "recording" ? .accentColor : .secondary)
        .padding(.horizontal)
      HStack {
        Button("取消") { recorder.handle(URL(string: "fcitx://voice/cancel")!) }
        Button("完成并插入") { recorder.handle(URL(string: "fcitx://voice/stop")!) }
          .buttonStyle(.borderedProminent)
          .disabled(status != "recording")
      }
    }
    .padding(32)
    .presentationDetents([.height(220)])
    .onAppear { refresh() }
    .onReceive(NotificationCenter.default.publisher(for: TinyPYVoice.stateChanged)) { _ in
      refresh()
    }
  }
}
