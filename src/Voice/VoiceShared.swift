import CoreFoundation
import Foundation

#if TINYPY_VOICE_RELAY
  public enum VoiceRelayConfig {
    public static let isConfigured = true
    public static let url: String? = EmbeddedVoiceRelay.url
  }
#else
  public enum VoiceRelayConfig {
    public static let isConfigured = false
    public static let url: String? = nil
  }
#endif

public struct VoiceDestination: Equatable, Sendable, Codable {
  public let documentIdentifier: String
  public let appearanceGeneration: UInt64

  public init(documentIdentifier: String, appearanceGeneration: UInt64) {
    self.documentIdentifier = documentIdentifier
    self.appearanceGeneration = appearanceGeneration
  }
}

public struct VoiceRequestStamp: Equatable, Sendable, Codable {
  public let requestID: String
  public let documentIdentifier: String
  public let appearanceGeneration: UInt64
  public let isFallback: Bool

  public init(
    requestID: String,
    documentIdentifier: String,
    appearanceGeneration: UInt64,
    isFallback: Bool = false
  ) {
    self.requestID = requestID
    self.documentIdentifier = documentIdentifier
    self.appearanceGeneration = appearanceGeneration
    self.isFallback = isFallback
  }

  public var destination: VoiceDestination {
    VoiceDestination(
      documentIdentifier: documentIdentifier,
      appearanceGeneration: appearanceGeneration
    )
  }
}

public struct VoiceFallbackResult: Equatable, Sendable, Codable {
  public let requestID: String
  public let text: String

  public let createdAt: TimeInterval

  public init(requestID: String, text: String) {
    createdAt = Date().timeIntervalSince1970
    self.requestID = requestID
    self.text = text
  }
}

public enum VoiceDeliveryDecision: Equatable, Sendable {
  case insert
  case offerInsert
  case drop
}

public enum VoiceDestinationPolicy {
  public static func decide(
    request: VoiceRequestStamp,
    currentRequestID: String?,
    currentDestination: VoiceDestination?,
    voiceEnabled: Bool
  ) -> VoiceDeliveryDecision {
    guard voiceEnabled, let currentRequestID, request.requestID == currentRequestID else {
      return .drop
    }
    guard let current = currentDestination else {
      return .drop
    }
    if !request.isFallback && current.appearanceGeneration != request.appearanceGeneration {
      return .drop
    }
    if !request.documentIdentifier.isEmpty
      && current.documentIdentifier == request.documentIdentifier
    {
      return .insert
    }
    return .offerInsert
  }
}

// The app and the keyboard pass voice settings, state and the recognised text through small
// files in the app group, like the other TinyPY settings. Shared UserDefaults were read stale
// by the keyboard: switching the key off in the app left it on screen (e2e 47753523376).
public enum TinyPYVoice {
  private struct PendingRequestRecord: Codable {
    let stamp: VoiceRequestStamp
    let createdAt: TimeInterval
  }

  private static let pendingRequestLifetime: TimeInterval = 600
  public static let stateChanged = Notification.Name("TinyPYVoiceStateChanged")
  public static let enabledSettingChanged = "app.tinypy.ios.voice-enabled"
  /// Posted in this process when the app changes the voice switch (a Darwin notification from
  /// the app is forwarded here once `forwardEnabledSettingChanges` has been touched).
  public static let enabledSettingChangedHere = Notification.Name("TinyPYVoiceEnabledChanged")

  private final class DarwinObserver: Sendable {}
  private static let darwinObserver = DarwinObserver()

  /// Starts forwarding the app's Darwin notification to `enabledSettingChangedHere`; touching it
  /// more than once does nothing (a static let runs its initializer once).
  public static let forwardEnabledSettingChanges: Void = {
    CFNotificationCenterAddObserver(
      CFNotificationCenterGetDarwinNotifyCenter(),
      Unmanaged.passUnretained(darwinObserver).toOpaque(),
      { _, _, _, _, _ in
        NotificationCenter.default.post(name: TinyPYVoice.enabledSettingChangedHere, object: nil)
      },
      enabledSettingChanged as CFString,
      nil,
      .deliverImmediately
    )
  }()

  private static func file(_ name: String) -> URL {
    appGroupTmp.appendingPathComponent(name)
  }

  private static func read(_ name: String) -> String? {
    guard appGroupAvailable else { return nil }
    return try? String(contentsOf: file(name), encoding: .utf8)
  }

  private static func write(_ text: String, _ name: String) {
    guard appGroupAvailable else { return }
    try? FileManager.default.createDirectory(at: appGroupTmp, withIntermediateDirectories: true)
    try? Data(text.utf8).write(to: file(name), options: .atomic)
  }

  public static var enabled: Bool {
    guard let value = read("voice_enabled.txt") else { return false }
    return value.trimmingCharacters(in: .whitespacesAndNewlines) == "1"
  }

  public static var useRelay: Bool {
    get {
      guard VoiceRelayConfig.isConfigured else { return false }
      guard
        let value = read("voice_route.txt")?.trimmingCharacters(in: .whitespacesAndNewlines),
        !value.isEmpty
      else { return true }
      return value != "apple"
    }
    set { write(newValue ? "relay" : "apple", "voice_route.txt") }
  }

  public static func setEnabled(_ enabled: Bool) {
    write(enabled ? "1\n" : "0\n", "voice_enabled.txt")
    CFNotificationCenterPostNotification(
      CFNotificationCenterGetDarwinNotifyCenter(),
      CFNotificationName(enabledSettingChanged as CFString),
      nil,
      nil,
      true
    )
  }

  public static func requestID(from url: URL) -> String? {
    guard let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems,
      let value = items.first(where: { $0.name == "request" })?.value,
      !value.isEmpty
    else { return nil }
    return value
  }

  public static func writeState(
    _ status: String, message: String? = nil, level: Float = 0, requestID: String? = nil
  ) {
    var state: [String: Any] = ["status": status, "level": level]
    if let message { state["message"] = message }
    if let requestID { state["request_id"] = requestID }
    if let data = try? JSONSerialization.data(withJSONObject: state),
      let text = String(data: data, encoding: .utf8)
    {
      write(text, "voice_state.json")
    }
    NotificationCenter.default.post(name: stateChanged, object: nil)
  }

  public static func state() -> (
    status: String, message: String?, level: Float, requestID: String?
  ) {
    var value: [String: Any] = [:]
    if let text = read("voice_state.json"),
      let object = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any]
    {
      value = object
    }
    return (
      value["status"] as? String ?? "idle",
      value["message"] as? String,
      (value["level"] as? NSNumber)?.floatValue ?? 0,
      value["request_id"] as? String
    )
  }

  public static func setPendingRequest(_ stamp: VoiceRequestStamp) {
    let record = PendingRequestRecord(stamp: stamp, createdAt: Date().timeIntervalSince1970)
    guard let data = try? JSONEncoder().encode(record),
      let text = String(data: data, encoding: .utf8)
    else { return }
    write(text, "voice_request.json")
  }

  public static func pendingRequest() -> VoiceRequestStamp? {
    guard let text = read("voice_request.json"),
      let record = try? JSONDecoder().decode(PendingRequestRecord.self, from: Data(text.utf8))
    else { return nil }
    let age = Date().timeIntervalSince1970 - record.createdAt
    if age > pendingRequestLifetime || age < -60 {
      clearPendingRequest()
      clearResult()
      return nil
    }
    return record.stamp
  }

  public static func clearPendingRequest() {
    guard appGroupAvailable else { return }
    try? FileManager.default.removeItem(at: file("voice_request.json"))
  }

  public static func setResult(_ text: String, requestID: String) {
    let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !trimmed.isEmpty else { return }
    let payload = VoiceFallbackResult(requestID: requestID, text: trimmed)
    guard let data = try? JSONEncoder().encode(payload),
      let encoded = String(data: data, encoding: .utf8)
    else { return }
    write(encoded, "voice_result.json")
    try? FileManager.default.removeItem(at: file("voice_result.txt"))
  }

  public static func peekResult() -> VoiceFallbackResult? {
    guard let text = read("voice_result.json"),
      let result = try? JSONDecoder().decode(VoiceFallbackResult.self, from: Data(text.utf8)),
      !result.text.isEmpty, !result.requestID.isEmpty
    else { return nil }
    let age = Date().timeIntervalSince1970 - result.createdAt
    guard (0...180).contains(age) else {
      clearResult()
      return nil
    }
    return result
  }

  public static func takeResult() -> VoiceFallbackResult? {
    guard let result = peekResult() else { return nil }
    // Only the reader that successfully unlinks the hand-off may insert it.
    do {
      try FileManager.default.removeItem(at: file("voice_result.json"))
      return result
    } catch {
      return nil
    }
  }

  public static func clearResult() {
    guard appGroupAvailable else { return }
    try? FileManager.default.removeItem(at: file("voice_result.json"))
    try? FileManager.default.removeItem(at: file("voice_result.txt"))
  }
}

public enum AppleSpeechError: Error, Equatable, Sendable {
  case permissionDenied
  case serviceUnavailable
  case nothingHeard
  case recognitionFailed(domain: String, code: Int, description: String)

  public static func category(for error: Error) -> AppleSpeechErrorCategory {
    AppleSpeechErrorCategory.classify(error)
  }

  public static func errorMessage(for error: Error) -> String {
    category(for: error).message
  }
}

public enum AppleSpeechErrorCategory: String, Equatable, Sendable {
  case permissionDenied
  case serviceUnavailable
  case nothingHeard
  case other

  public var message: String {
    switch self {
    case .permissionDenied:
      return "请在 iPhone 设置中允许 TinyPY 使用语音识别"
    case .serviceUnavailable:
      return "苹果语音识别暂时不可用，请检查网络或稍后再试"
    case .nothingHeard:
      return "没有听到说话内容，请重试"
    case .other:
      return "语音识别失败，请稍后再试"
    }
  }

  public static func classify(_ error: Error) -> AppleSpeechErrorCategory {
    if let speechError = error as? AppleSpeechError {
      switch speechError {
      case .permissionDenied:
        return .permissionDenied
      case .serviceUnavailable:
        return .serviceUnavailable
      case .nothingHeard:
        return .nothingHeard
      case .recognitionFailed(let domain, let code, let description):
        return classify(domain: domain, code: code, description: description)
      }
    }
    let nsError = error as NSError
    return classify(
      domain: nsError.domain, code: nsError.code, description: nsError.localizedDescription
    )
  }

  public static func classify(
    domain: String, code: Int, description: String
  ) -> AppleSpeechErrorCategory {
    let lower = description.lowercased()
    if domain == NSURLErrorDomain {
      return .serviceUnavailable
    }
    if domain == "kAFAssistantErrorDomain" {
      switch code {
      case 201, 1700:
        return .permissionDenied
      case 1110:
        return .nothingHeard
      case 4, 7, 209, 1100, 1101, 1107:
        return .serviceUnavailable
      default:
        break
      }
    }
    if lower.contains("no speech") {
      return .nothingHeard
    }
    if lower.contains("denied") || lower.contains("not authorized")
      || lower.contains("restricted") || lower.contains("dictation is disabled")
    {
      return .permissionDenied
    }
    if lower.contains("network") || lower.contains("internet") || lower.contains("offline")
      || lower.contains("unavailable") || lower.contains("connection")
      || lower.contains("service") || lower.contains("timed out")
    {
      return .serviceUnavailable
    }
    return .other
  }
}
