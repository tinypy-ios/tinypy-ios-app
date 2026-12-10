import CoreFoundation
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

// The app and the keyboard pass voice settings, state and the recognised text through small
// files in the app group, like the other TinyPY settings. Shared UserDefaults were read stale
// by the keyboard: switching the key off in the app left it on screen (e2e 47753523376).
public enum TinyPYVoice {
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
    read("voice_enabled.txt")?.trimmingCharacters(in: .whitespacesAndNewlines) != "0"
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

  public static func writeState(_ status: String, message: String? = nil, level: Float = 0) {
    var state: [String: Any] = ["status": status, "level": level]
    if let message { state["message"] = message }
    if let data = try? JSONSerialization.data(withJSONObject: state),
      let text = String(data: data, encoding: .utf8)
    {
      write(text, "voice_state.json")
    }
    NotificationCenter.default.post(name: stateChanged, object: nil)
  }

  public static func state() -> (status: String, message: String?, level: Float) {
    var value: [String: Any] = [:]
    if let text = read("voice_state.json"),
      let object = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any]
    {
      value = object
    }
    return (
      value["status"] as? String ?? "idle",
      value["message"] as? String,
      (value["level"] as? NSNumber)?.floatValue ?? 0
    )
  }

  public static func setResult(_ text: String) {
    write(text, "voice_result.txt")
  }

  public static func takeResult() -> String? {
    guard let text = read("voice_result.txt"), !text.isEmpty else { return nil }
    try? FileManager.default.removeItem(at: file("voice_result.txt"))
    return text
  }
}
