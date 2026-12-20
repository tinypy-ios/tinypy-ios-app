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
    guard let value = read("voice_enabled.txt") else { return appGroupAvailable }
    return value.trimmingCharacters(in: .whitespacesAndNewlines) == "1"
  }

  public static var useRelay: Bool {
    get { VoiceRelayConfig.isConfigured && read("voice_route.txt") == "relay" }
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
