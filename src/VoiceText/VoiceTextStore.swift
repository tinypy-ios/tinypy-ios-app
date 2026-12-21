import Foundation
import Security

public struct VoicePolishStatus: Codable, Equatable, Sendable {
  public let failed: Bool
  public let reason: String
  public let recordedAt: TimeInterval

  public init(
    failed: Bool, reason: String, recordedAt: TimeInterval = Date().timeIntervalSince1970
  ) {
    self.failed = failed
    self.reason = reason
    self.recordedAt = recordedAt
  }
}

public enum VoiceTextStore {
  public static let clean = "tinypy.voice.fillerCleanEnabled"
  public static let enabled = "tinypy.voice.privatePolishEnabled"
  public static let address = "tinypy.voice.privatePolishUrl"
  public static let model = "tinypy.voice.privatePolishModel"
  private static let legacyKeyMigratedKey = "tinypy.voice.privatePolishKeyMigrated"

  private static var isAppExtension: Bool {
    Bundle.main.bundlePath.hasSuffix(".appex")
  }

  public static var sharedAccessGroup: String? {
    guard appGroupAvailable,
      let group = Bundle.main.object(forInfoDictionaryKey: "TinyPYAppGroupIdentifier") as? String,
      !group.isEmpty
    else { return nil }
    return group
  }

  public static var defaults: UserDefaults {
    guard appGroupAvailable,
      let group = Bundle.main.object(forInfoDictionaryKey: "TinyPYAppGroupIdentifier") as? String
    else { return .standard }
    return UserDefaults(suiteName: group) ?? .standard
  }

  public static let rulesFile = appGroupData.appendingPathComponent("rime", isDirectory: true)
    .appendingPathComponent(TinyPyVoiceHotwords.fileName)

  private static var polishStatusFile: URL {
    appGroupTmp.appendingPathComponent("voice_polish_status.json")
  }

  public static func recordPolishFailure(_ reason: String) {
    guard appGroupAvailable, !reason.isEmpty else { return }
    let status = VoicePolishStatus(failed: true, reason: reason)
    guard let data = try? JSONEncoder().encode(status) else { return }
    try? FileManager.default.createDirectory(at: appGroupTmp, withIntermediateDirectories: true)
    try? data.write(to: polishStatusFile, options: .atomic)
  }

  public static func clearPolishFailure() {
    guard appGroupAvailable else { return }
    try? FileManager.default.removeItem(at: polishStatusFile)
  }

  public static func readPolishFailure() -> VoicePolishStatus? {
    guard appGroupAvailable,
      let data = try? Data(contentsOf: polishStatusFile),
      let status = try? JSONDecoder().decode(VoicePolishStatus.self, from: data),
      status.failed, !status.reason.isEmpty
    else { return nil }
    return status
  }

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
  private static func query(
    _ url: URL, accessGroup: String? = sharedAccessGroup
  ) -> [String: Any] {
    var result: [String: Any] = [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: "tinypy.voice.privatePolish",
      kSecAttrAccount as String: url.absoluteString,
    ]
    if let accessGroup, !accessGroup.isEmpty {
      result[kSecAttrAccessGroup as String] = accessGroup
    }
    return result
  }

  public static func migrateLegacyKeyIfNeeded() {
    guard !isAppExtension, sharedAccessGroup != nil else { return }
    guard !UserDefaults.standard.bool(forKey: legacyKeyMigratedKey) else { return }
    let savedAddress = defaults.string(forKey: Self.address) ?? ""
    guard let url = PrivatePolish.endpoint(savedAddress) else {
      UserDefaults.standard.set(true, forKey: legacyKeyMigratedKey)
      return
    }
    if (try? migrateLegacyKeyIfNeeded(for: url)) != nil {
      UserDefaults.standard.set(true, forKey: legacyKeyMigratedKey)
    }
  }

  @discardableResult
  public static func migrateLegacyKeyIfNeeded(for url: URL) throws -> String? {
    guard !isAppExtension, let sharedGroup = sharedAccessGroup else { return nil }
    var sharedLookup = query(url, accessGroup: sharedGroup)
    sharedLookup[kSecReturnData as String] = true
    var existing: CFTypeRef?
    let existingStatus = SecItemCopyMatching(sharedLookup as CFDictionary, &existing)
    if existingStatus == errSecSuccess {
      guard let data = existing as? Data, let value = String(data: data, encoding: .utf8) else {
        throw CocoaError(.fileReadUnknown)
      }
      return value
    }
    guard existingStatus == errSecItemNotFound else {
      throw CocoaError(.fileReadUnknown)
    }
    var legacyLookup = query(url, accessGroup: nil)
    legacyLookup[kSecReturnData as String] = true
    legacyLookup[kSecReturnAttributes as String] = true
    var legacyItem: CFTypeRef?
    let legacyStatus = SecItemCopyMatching(legacyLookup as CFDictionary, &legacyItem)
    if legacyStatus == errSecItemNotFound { return "" }
    guard legacyStatus == errSecSuccess,
      let dict = legacyItem as? [String: Any],
      let data = dict[kSecValueData as String] as? Data,
      let value = String(data: data, encoding: .utf8)
    else { throw CocoaError(.fileReadUnknown) }
    try saveKeyToGroup(value, for: url, accessGroup: sharedGroup)
    if let legacyGroup = dict[kSecAttrAccessGroup as String] as? String,
      legacyGroup != sharedGroup
    {
      let deleteLegacy = query(url, accessGroup: legacyGroup)
      _ = SecItemDelete(deleteLegacy as CFDictionary)
    }
    return value
  }

  public static func key(for url: URL) throws -> String {
    var lookup = query(url)
    lookup[kSecReturnData as String] = true
    var item: CFTypeRef?
    let status = SecItemCopyMatching(lookup as CFDictionary, &item)
    if status == errSecItemNotFound {
      if !isAppExtension, sharedAccessGroup != nil,
        let migrated = try migrateLegacyKeyIfNeeded(for: url)
      {
        return migrated
      }
      return ""
    }
    guard status == errSecSuccess, let data = item as? Data,
      let value = String(data: data, encoding: .utf8)
    else { throw CocoaError(.fileReadUnknown) }
    return value
  }

  private static func saveKeyToGroup(
    _ value: String, for url: URL, accessGroup: String?
  ) throws {
    var lookup = query(url, accessGroup: accessGroup)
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

  private static func removeLegacyDuplicate(for url: URL, excluding sharedGroup: String) {
    var lookup = query(url, accessGroup: nil)
    lookup[kSecMatchLimit as String] = kSecMatchLimitAll
    lookup[kSecReturnAttributes as String] = true
    var items: CFTypeRef?
    guard SecItemCopyMatching(lookup as CFDictionary, &items) == errSecSuccess,
      let records = items as? [[String: Any]]
    else { return }
    for record in records {
      if let group = record[kSecAttrAccessGroup as String] as? String, group != sharedGroup {
        let deleteLegacy = query(url, accessGroup: group)
        _ = SecItemDelete(deleteLegacy as CFDictionary)
      }
    }
  }

  public static func saveKey(_ value: String, for url: URL) throws {
    try saveKeyToGroup(value, for: url, accessGroup: sharedAccessGroup)
    if !isAppExtension, let sharedGroup = sharedAccessGroup {
      removeLegacyDuplicate(for: url, excluding: sharedGroup)
    }
  }
}
