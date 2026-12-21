import Foundation
import Security

public enum VoiceTextStore {
  public static let clean = "tinypy.voice.fillerCleanEnabled"
  public static let enabled = "tinypy.voice.privatePolishEnabled"
  public static let address = "tinypy.voice.privatePolishUrl"
  public static let model = "tinypy.voice.privatePolishModel"

  public static var defaults: UserDefaults {
    guard appGroupAvailable,
      let group = Bundle.main.object(forInfoDictionaryKey: "TinyPYAppGroupIdentifier") as? String
    else { return .standard }
    return UserDefaults(suiteName: group) ?? .standard
  }

  public static let rulesFile = appGroupData.appendingPathComponent("rime", isDirectory: true)
    .appendingPathComponent(TinyPyVoiceHotwords.fileName)

  public static func read() throws -> String {
    do {
      return try String(contentsOf: rulesFile, encoding: .utf8)
    } catch CocoaError.fileReadNoSuchFile {
      return ""
    }
  }

  public static let wordsLimit = 64 * 1024

  // Sync coordinates its updates on the group root as well.
  public static func save(_ normalized: String, replacing original: String) throws -> Bool {
    var coordinationError: NSError?
    var result: Result<Bool, Error>?
    let write: (URL) -> Void = { _ in
      result = Result {
        guard try read() == original else { return false }
        try FileManager.default.createDirectory(
          at: rulesFile.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        try normalized.write(to: rulesFile, atomically: true, encoding: .utf8)
        return true
      }
    }
    NSFileCoordinator(filePresenter: nil).coordinate(
      writingItemAt: appGroup, options: [], error: &coordinationError, byAccessor: write
    )
    if let coordinationError { throw coordinationError }
    guard let result else { throw CocoaError(.fileWriteUnknown) }
    return try result.get()
  }

  // Bind credentials to the saved URL so editing the host cannot forward an old key.
  private static func query(_ url: URL) -> [String: Any] {
    [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: "tinypy.voice.privatePolish",
      kSecAttrAccount as String: url.absoluteString,
    ]
  }

  public static func key(for url: URL) throws -> String {
    var lookup = query(url)
    lookup[kSecReturnData as String] = true
    var item: CFTypeRef?
    let status = SecItemCopyMatching(lookup as CFDictionary, &item)
    if status == errSecItemNotFound { return "" }
    guard status == errSecSuccess, let data = item as? Data,
      let value = String(data: data, encoding: .utf8)
    else { throw CocoaError(.fileReadUnknown) }
    return value
  }

  public static func saveKey(_ value: String, for url: URL) throws {
    var lookup = query(url)
    if value.isEmpty {
      let status = SecItemDelete(lookup as CFDictionary)
      guard status == errSecSuccess || status == errSecItemNotFound else {
        throw CocoaError(.fileWriteUnknown)
      }
      return
    }
    let attributes: [String: Any] = [
      kSecValueData as String: Data(value.utf8),
      kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
    ]
    var status = SecItemUpdate(lookup as CFDictionary, attributes as CFDictionary)
    if status == errSecItemNotFound {
      lookup.merge(attributes) { _, new in new }
      status = SecItemAdd(lookup as CFDictionary, nil)
    }
    guard status == errSecSuccess else { throw CocoaError(.fileWriteUnknown) }
  }
}
