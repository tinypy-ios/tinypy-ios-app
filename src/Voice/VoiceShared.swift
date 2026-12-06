import Foundation

#if TINYPY_VOICE_RELAY
  public enum VoiceRelayConfig {
    public static let isConfigured = true
    public static let url: String? = EmbeddedVoiceRelay.url
    public static func secret() -> String? { EmbeddedVoiceRelay.secret() }
  }
#else
  public enum VoiceRelayConfig {
    public static let isConfigured = false
    public static let url: String? = nil
    public static func secret() -> String? { nil }
  }
#endif

public enum TinyPYVoice {
  public static let enabledKey = "tinypy.voice.enabled"
  public static let stateChanged = Notification.Name("TinyPYVoiceStateChanged")

  public static var defaults: UserDefaults? {
    guard
      let identifier = Bundle.main.object(forInfoDictionaryKey: "TinyPYAppGroupIdentifier")
        as? String
    else { return nil }
    return UserDefaults(suiteName: identifier)
  }

  public static var enabled: Bool {
    defaults?.object(forKey: enabledKey) as? Bool ?? true
  }

  public static func setEnabled(_ enabled: Bool) {
    defaults?.set(enabled, forKey: enabledKey)
    defaults?.synchronize()
  }

  public static func writeState(_ status: String, message: String? = nil, level: Float = 0) {
    var state: [String: Any] = ["status": status, "level": level]
    if let message { state["message"] = message }
    defaults?.set(state, forKey: "tinypy.voice.state")
    defaults?.synchronize()
    NotificationCenter.default.post(name: stateChanged, object: nil)
  }

  public static func state() -> (status: String, message: String?, level: Float) {
    let value = defaults?.dictionary(forKey: "tinypy.voice.state") ?? [:]
    return (
      value["status"] as? String ?? "idle",
      value["message"] as? String,
      value["level"] as? Float ?? (value["level"] as? NSNumber)?.floatValue ?? 0
    )
  }
}
