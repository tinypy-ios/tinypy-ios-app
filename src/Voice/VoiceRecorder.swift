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
  private var pendingStop = false
  private var pendingCancel = false
  private var discarding = false

  private override init() {}

  func handle(_ url: URL) {
    switch url.host {
    case "voice" where url.path == "/record": start()
    case "voice" where url.path == "/stop": stop()
    case "voice" where url.path == "/cancel": cancel()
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

  private func start() {
    guard VoiceRelayConfig.isConfigured else {
      TinyPYVoice.writeState("error", message: "语音中继未配置")
      return
    }
    pendingStop = false
    pendingCancel = false
    discarding = false
    presenting = true
    Task {
      guard await requestPermission() else {
        TinyPYVoice.writeState("error", message: "麦克风权限被拒绝，请在设置中允许 TinyPY 使用麦克风")
        presenting = false
        return
      }
      guard !pendingCancel else {
        presenting = false
        TinyPYVoice.writeState("idle")
        return
      }
      let url = appGroupTmp.appendingPathComponent("tinypy-voice.wav")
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
        recorder = try AVAudioRecorder(url: url, settings: settings)
        recorder?.delegate = self
        recorder?.isMeteringEnabled = true
        recorder?.record(forDuration: 60)
        TinyPYVoice.writeState("recording")
        pollMeter()
        if pendingCancel {
          cancel()
        } else if pendingStop {
          stop()
        }
      } catch {
        try? FileManager.default.removeItem(at: url)
        TinyPYVoice.writeState("error", message: "无法打开麦克风")
        presenting = false
      }
    }
  }

  private func pollMeter() {
    guard let recorder, recorder.isRecording else { return }
    recorder.updateMeters()
    let power = max(0, min(1, (recorder.averagePower(forChannel: 0) + 60) / 60))
    TinyPYVoice.writeState("recording", level: power)
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) { self.pollMeter() }
  }

  private func stop() {
    guard let recorder, recorder.isRecording else {
      pendingStop = true
      return
    }
    pendingStop = false
    discarding = false
    recorder.stop()
    TinyPYVoice.writeState("recognizing")
  }

  private func cancel() {
    pendingCancel = true
    pendingStop = false
    discarding = true
    recorder?.stop()
    recorder = nil
    try? FileManager.default.removeItem(at: appGroupTmp.appendingPathComponent("tinypy-voice.wav"))
    TinyPYVoice.writeState("idle")
    presenting = false
  }

  nonisolated func audioRecorderDidFinishRecording(
    _ recorder: AVAudioRecorder, successfully flag: Bool
  ) {
    let url = recorder.url
    Task { @MainActor in
      if self.discarding {
        self.discarding = false
        self.recorder = nil
        self.presenting = false
        try? FileManager.default.removeItem(at: url)
        try? AVAudioSession.sharedInstance().setActive(
          false, options: .notifyOthersOnDeactivation)
        return
      }
      guard flag else {
        try? FileManager.default.removeItem(at: url)
        TinyPYVoice.writeState("error", message: "没有录到声音")
        self.recorder = nil
        self.presenting = false
        try? AVAudioSession.sharedInstance().setActive(
          false, options: .notifyOthersOnDeactivation)
        return
      }
      TinyPYVoice.writeState("recognizing")
      do {
        let text = try await VoiceRelayClient.transcribe(audio: Data(contentsOf: url))
        TinyPYVoice.setResult(text)
        TinyPYVoice.writeState("done")
      } catch VoiceRelayError.network {
        TinyPYVoice.writeState("error", message: "没有网络")
      } catch VoiceRelayError.refused(let reason, let status, let hasLimit) {
        let lower = reason.lowercased()
        let quota =
          status == 429
          && (hasLimit || lower.contains("limit") || lower.contains("quota")
            || lower.contains("allowance"))
        TinyPYVoice.writeState("error", message: quota ? "每日语音额度已用完" : "语音中继拒绝了请求")
      } catch {
        TinyPYVoice.writeState("error", message: "语音识别没有成功")
      }
      try? FileManager.default.removeItem(at: url)
      self.recorder = nil
      self.presenting = false
      try? AVAudioSession.sharedInstance().setActive(
        false, options: .notifyOthersOnDeactivation)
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

  var body: some View {
    VStack(spacing: 20) {
      Text("语音输入").font(.title2.bold())
      Text(message ?? (status == "recognizing" ? "识别中…" : "正在听…"))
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
