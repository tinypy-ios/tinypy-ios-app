import AVFoundation
import Combine
import Foundation
import Speech
import SwiftUI
import SwiftUtil

@MainActor
final class VoiceRecorder: NSObject, ObservableObject, AVAudioRecorderDelegate {
  static let shared = VoiceRecorder()
  struct Presentation: Identifiable {
    let id: UInt64
    let requestID: String
    let relay = TinyPYVoice.useRelay
  }

  @Published private(set) var presenting: Presentation?
  private var recorder: AVAudioRecorder?
  private var recordingURL: URL?
  private var activeRequestID: String? { presenting?.requestID }
  private var captureGeneration: UInt64 = 0
  private var startTask: Task<Void, Never>?
  private var transcriptionTask: Task<Void, Never>?
  private var pendingStop = false
  private var pendingCancel = false
  private var submitted = false
  private var recognizer: SFSpeechRecognizer?
  private var recognition: SFSpeechRecognitionTask?
  private var speechResult: CheckedContinuation<Result<String, Error>, Never>?

  private func endSpeech(_ outcome: Result<String, Error>? = nil) {
    if outcome == nil { recognition?.cancel() }
    recognition = nil
    recognizer = nil
    speechResult?.resume(returning: outcome ?? .failure(CancellationError()))
    speechResult = nil
  }

  private func recognize(_ url: URL, generation: UInt64) async throws -> String {
    guard SFSpeechRecognizer.authorizationStatus() == .authorized else {
      throw AppleSpeechError.permissionDenied
    }
    guard let service = SFSpeechRecognizer(locale: Locale(identifier: "zh-CN")),
      service.isAvailable
    else { throw AppleSpeechError.serviceUnavailable }
    recognizer = service
    let request = SFSpeechURLRecognitionRequest(url: url)
    request.shouldReportPartialResults = false
    request.addsPunctuation = true
    request.requiresOnDeviceRecognition = service.supportsOnDeviceRecognition
    if let raw = try? VoiceTextStore.read(), !raw.isEmpty {
      let url = Bundle.main.url(forResource: "char_pinyin", withExtension: "tsv")
      let table = url.flatMap { try? TinyPyVoiceHotwords.loadTable($0) } ?? [:]
      request.contextualStrings = TinyPyVoiceHotwords(raw, table: table).rules.vocabularyTerms
    }
    let outcome: Result<String, Error> = await withCheckedContinuation { continuation in
      speechResult = continuation
      recognition = service.recognitionTask(with: request) { @Sendable [weak self] result, error in
        guard error != nil || result?.isFinal == true else { return }
        let value: Result<String, Error>
        if let result, result.isFinal,
          !result.bestTranscription.formattedString
            .trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        {
          value = .success(result.bestTranscription.formattedString)
        } else if let error {
          let nsError = error as NSError
          value = .failure(
            AppleSpeechError.recognitionFailed(
              domain: nsError.domain,
              code: nsError.code,
              description: nsError.localizedDescription
            )
          )
        } else {
          value = .failure(AppleSpeechError.nothingHeard)
        }
        Task { @MainActor [weak self] in
          guard let self, self.presenting?.id == generation else { return }
          self.endSpeech(value)
        }
      }
      DispatchQueue.main.asyncAfter(deadline: .now() + 75) { [weak self] in
        guard let self, self.presenting?.id == generation else { return }
        self.recognition?.cancel()
        self.endSpeech(.failure(AppleSpeechError.serviceUnavailable))
      }
    }
    let transcript = try outcome.get()
    guard !transcript.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    else { throw AppleSpeechError.nothingHeard }
    return transcript
  }

  private override init() {
    super.init()
    _ = TinyPYVoice.forwardEnabledSettingChanges
  }

  // SwiftUI writes nil on a swipe. Bind that write to the original sheet, even if the
  // same request URL is opened again before its dismissal animation finishes.
  var sheet: Binding<Presentation?> {
    let original = presenting
    return Binding(
      get: { self.presenting },
      set: { value in
        if value == nil, let original { self.dismiss(original) }
      }
    )
  }

  func dismiss(_ presentation: Presentation) {
    guard presenting?.id == presentation.id else { return }
    cancel(requestID: presentation.requestID)
  }

  func enterBackground() {
    // Returning to the keyboard after tapping Done should still deliver the transcript.
    if !submitted, let presenting { dismiss(presenting) }
  }

  func checkEnabled() {
    if !TinyPYVoice.enabled, let presenting { dismiss(presenting) }
  }

  func handle(_ url: URL) {
    let requestID = TinyPYVoice.requestID(from: url)
    switch url.host {
    case "voice" where url.scheme == "tinypy" && url.path.isEmpty:
      guard let pending = TinyPYVoice.pendingRequest(), pending.isFallback,
        TinyPYVoice.state().status == "fallback", !TinyPYVoice.useRelay
      else { return }
      present(requestID: pending.requestID)
    case "voice" where url.path == "/record":
      guard TinyPYVoice.useRelay, let requestID,
        TinyPYVoice.pendingRequest()?.requestID == requestID
      else { return }
      present(requestID: requestID)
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

  private func present(requestID: String?) {
    if let presenting { dismiss(presenting) }
    guard TinyPYVoice.enabled else { return }
    captureGeneration &+= 1
    let resolvedRequestID =
      requestID ?? TinyPYVoice.pendingRequest()?.requestID ?? UUID().uuidString
    TinyPYVoice.clearResult()
    pendingStop = false
    pendingCancel = false
    submitted = false
    TinyPYVoice.writeState("preparing", message: "正在准备…", requestID: resolvedRequestID)
    presenting = Presentation(id: captureGeneration, requestID: resolvedRequestID)
  }

  func begin(_ presentation: Presentation) {
    guard presenting?.id == presentation.id, startTask == nil, recorder == nil, !submitted else {
      return
    }
    start(requestID: presentation.requestID)
  }

  private func start(requestID: String?) {
    guard let resolvedRequestID = requestID else { return }
    let generation = captureGeneration
    startTask = Task { [weak self] in
      guard let self, !Task.isCancelled, self.presenting?.id == generation else { return }
      defer {
        if self.captureGeneration == generation {
          self.startTask = nil
        }
      }
      let allowed = await requestPermission()
      guard !Task.isCancelled, !self.pendingCancel, self.presenting?.id == generation,
        self.activeRequestID == resolvedRequestID
      else { return }
      guard TinyPYVoice.enabled else {
        self.cancel(requestID: resolvedRequestID)
        return
      }
      guard allowed else {
        TinyPYVoice.writeState(
          "error",
          message: "麦克风权限被拒绝，请在设置中允许 TinyPY 使用麦克风",
          requestID: resolvedRequestID
        )
        self.presenting = nil
        return
      }
      if self.presenting?.relay == false {
        let authorized = await withCheckedContinuation { continuation in
          SFSpeechRecognizer.requestAuthorization { @Sendable status in
            continuation.resume(returning: status == .authorized)
          }
        }
        guard !Task.isCancelled, !self.pendingCancel, self.presenting?.id == generation,
          self.activeRequestID == resolvedRequestID
        else { return }
        guard TinyPYVoice.enabled else {
          self.cancel(requestID: resolvedRequestID)
          return
        }
        guard authorized else {
          TinyPYVoice.writeState(
            "error", message: "请在 iPhone 设置中允许 TinyPY 使用语音识别", requestID: resolvedRequestID
          )
          self.presenting = nil
          return
        }
      }
      guard !self.pendingStop else {
        self.presenting = nil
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
            self.presenting = nil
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
        self.presenting = nil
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

  func finish(_ presentation: Presentation) {
    guard presenting?.id == presentation.id else { return }
    stop(requestID: presentation.requestID)
  }

  private func stop(requestID: String?) {
    guard presenting != nil else { return }
    if let requestID, let activeRequestID, requestID != activeRequestID { return }
    guard let recorder, recorder.isRecording else {
      pendingStop = true
      return
    }
    pendingStop = false
    submitted = true
    recorder.stop()
    TinyPYVoice.writeState("recognizing", requestID: activeRequestID)
  }

  private func cancel(requestID: String?) {
    guard let cancelledID = presenting?.requestID,
      requestID == nil || requestID == cancelledID
    else { return }
    captureGeneration &+= 1
    pendingCancel = true
    pendingStop = false
    startTask?.cancel()
    startTask = nil
    transcriptionTask?.cancel()
    endSpeech()
    transcriptionTask = nil
    recorder?.delegate = nil
    recorder?.stop()
    recorder = nil
    if let oldURL = recordingURL {
      try? FileManager.default.removeItem(at: oldURL)
      recordingURL = nil
    }
    try? FileManager.default.removeItem(at: appGroupTmp.appendingPathComponent("tinypy-voice.wav"))
    TinyPYVoice.clearResult()
    TinyPYVoice.writeState("idle", requestID: cancelledID)
    presenting = nil
    try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
  }

  nonisolated func audioRecorderDidFinishRecording(
    _ recorder: AVAudioRecorder, successfully flag: Bool
  ) {
    let url = recorder.url
    let source = ObjectIdentifier(recorder)
    Task { @MainActor in
      guard let current = self.recorder, ObjectIdentifier(current) == source,
        let presentation = self.presenting, self.recordingURL == url
      else { return }
      let requestID = presentation.requestID
      self.recorder = nil
      try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
      guard TinyPYVoice.enabled else {
        self.dismiss(presentation)
        return
      }
      guard flag else {
        try? FileManager.default.removeItem(at: url)
        TinyPYVoice.writeState("error", message: "没有录到声音", requestID: requestID)
        self.recordingURL = nil
        self.presenting = nil
        return
      }
      self.submitted = true
      TinyPYVoice.writeState("recognizing", requestID: requestID)
      self.transcriptionTask = Task { @MainActor [weak self] in
        guard let self, !Task.isCancelled, self.presenting?.id == presentation.id else { return }
        defer {
          if self.presenting?.id == presentation.id {
            try? FileManager.default.removeItem(at: url)
            self.recordingURL = nil
            self.presenting = nil
            self.transcriptionTask = nil
          }
        }
        let result: Result<String, Error>
        do {
          let raw: String
          if presentation.relay {
            let hints = VoiceTextPipeline.recognitionHints()
            raw = try await VoiceRelayClient.transcribe(
              audio: Data(contentsOf: url), keywords: hints
            )
          } else {
            raw = try await self.recognize(url, generation: presentation.id)
          }
          guard !Task.isCancelled, self.presenting?.id == presentation.id else { return }
          let processed = await VoiceTextPipeline.process(raw)
          let empty = processed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
          result = .success(empty ? raw : processed)
        } catch {
          result = .failure(error)
        }
        guard !Task.isCancelled, self.activeRequestID == requestID,
          self.presenting?.id == presentation.id
        else { return }
        guard TinyPYVoice.enabled else {
          self.dismiss(presentation)
          return
        }
        switch result {
        case .success(let text):
          TinyPYVoice.setResult(text, requestID: requestID)
          TinyPYVoice.writeState("done", requestID: requestID)
        case .failure(let error):
          TinyPYVoice.writeState(
            "error",
            message: presentation.relay
              ? VoiceRelayClient.errorMessage(for: error)
              : AppleSpeechError.errorMessage(for: error),
            requestID: requestID
          )
        }
      }
    }
  }
}

struct VoiceRecordingView: View {
  @ObservedObject var recorder: VoiceRecorder
  let presentation: VoiceRecorder.Presentation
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
        Button("取消") { recorder.dismiss(presentation) }
        Button("完成并插入") { recorder.finish(presentation) }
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
