import CoreFoundation
import Foundation
import Security

public enum VoiceRelayError: Error, Equatable, Sendable {
  case unavailable
  case network
  case refused(String, Int, String?)
  case installCredentialRejected
  case invalidResponse
  case emptyTranscript
}

public enum VoiceRelayErrorCategory: String, Equatable, Sendable {
  case network
  case temporaryRefusal
  case dailyQuota
  case credentialRejected
  case other

  public var message: String {
    switch self {
    case .network:
      return "没有网络"
    case .temporaryRefusal:
      return "语音暂时不可用，请稍后再试"
    case .dailyQuota:
      return "每日语音额度已用完"
    case .credentialRejected:
      return "语音授权失效，请稍后再试"
    case .other:
      return "语音识别没有成功"
    }
  }

  public static func classify(_ error: Error) -> VoiceRelayErrorCategory {
    guard let relayError = error as? VoiceRelayError else {
      return .other
    }
    switch relayError {
    case .network:
      return .network
    case .installCredentialRejected:
      return .credentialRejected
    case .refused(let reason, let status, let limit):
      let normalizedLimit = limit?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
      if status == 429 {
        if normalizedLimit == "daily" {
          return .dailyQuota
        }
        if normalizedLimit == nil {
          let lower = reason.lowercased()
          if lower.contains("daily") || lower.contains("quota") || lower.contains("allowance")
            || lower.contains("额度")
          {
            return .dailyQuota
          }
        }
        return .temporaryRefusal
      }
      if status == 401 || status == 403 {
        return .credentialRejected
      }
      if status == 408 || status == 502 || status == 503 || status == 504 {
        return .temporaryRefusal
      }
      return .other
    case .unavailable, .invalidResponse, .emptyTranscript:
      return .other
    }
  }
}

public enum VoiceRelayClient {
  public static let maxResponseBytes = 256 * 1024

  public static func errorCategory(for error: Error) -> VoiceRelayErrorCategory {
    VoiceRelayErrorCategory.classify(error)
  }

  public static func errorMessage(for error: Error) -> String {
    errorCategory(for: error).message
  }

  private static func bodyPrefix(languages: String, audioByteCount: Int) -> Data {
    let language = ["en", "zh", "auto"].contains(languages) ? languages : "zh+en"
    let json = Data("{\"languages\":\"\(language)\",\"mode\":\"verbatim\",\"keywords\":[]}".utf8)
    var length = UInt32(json.count).littleEndian
    var result = Data(capacity: 4 + json.count + audioByteCount)
    result.append(Data(bytes: &length, count: 4))
    result.append(json)
    return result
  }

  public static func body(audio: Data, languages: String = "zh+en") -> Data {
    var result = bodyPrefix(languages: languages, audioByteCount: audio.count)
    result.append(audio)
    return result
  }

  public static func body(pcm16kMono pcm: Data, languages: String = "zh+en") -> Data {
    var result = bodyPrefix(languages: languages, audioByteCount: 44 + pcm.count)
    result.append(contentsOf: Data("RIFF".utf8))
    result.append(contentsOf: UInt32(36 + pcm.count).littleEndianBytes)
    result.append(contentsOf: Data("WAVEfmt ".utf8))
    result.append(contentsOf: UInt32(16).littleEndianBytes)
    result.append(contentsOf: UInt16(1).littleEndianBytes)
    result.append(contentsOf: UInt16(1).littleEndianBytes)
    result.append(contentsOf: UInt32(16_000).littleEndianBytes)
    result.append(contentsOf: UInt32(32_000).littleEndianBytes)
    result.append(contentsOf: UInt16(2).littleEndianBytes)
    result.append(contentsOf: UInt16(16).littleEndianBytes)
    result.append(contentsOf: Data("data".utf8))
    result.append(contentsOf: UInt32(pcm.count).littleEndianBytes)
    result.append(pcm)
    return result
  }

  public static func transcribe(payload: Data) async throws -> String {
    guard VoiceRelayConfig.isConfigured else { throw VoiceRelayError.unavailable }
    try Task.checkCancellation()
    let token = try await VoiceRelaySession.shared.token()
    do {
      return try await upload(payload, token: token)
    } catch VoiceRelayError.refused(_, 401, _) {
      let retry = try await VoiceRelaySession.shared.token()
      do {
        return try await upload(payload, token: retry)
      } catch VoiceRelayError.refused(_, 401, _) {
        await VoiceRelaySession.shared.invalidate(retry)
        VoiceRelayStore.clearCredentials()
        throw VoiceRelayError.installCredentialRejected
      }
    }
  }

  public static func transcribe(audio: Data) async throws -> String {
    let payload = body(audio: audio)
    return try await transcribe(payload: payload)
  }

  private struct Transcript: Decodable {
    let text: String
  }

  private static func upload(_ payload: Data, token: String) async throws -> String {
    try Task.checkCancellation()
    var request = try VoiceRelayTransport.request("transcribe", timeout: 125)
    request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
    request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
    request.httpBody = payload
    do {
      let transcript: Transcript = try await VoiceRelayTransport.send(request)
      guard !transcript.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
        throw VoiceRelayError.emptyTranscript
      }
      return transcript.text
    } catch VoiceRelayError.refused(let reason, 401, let limit) {
      await VoiceRelaySession.shared.invalidate(token)
      throw VoiceRelayError.refused(reason, 401, limit)
    }
  }
}

private struct VoiceRelayInstall: Codable, Sendable {
  let installID: String
  let refreshKey: String

  enum CodingKeys: String, CodingKey {
    case installID = "install_id"
    case refreshKey = "refresh_key"
  }
}

private struct VoiceRelayRegistration: Encodable {
  let registrationKey: String

  enum CodingKeys: String, CodingKey {
    case registrationKey = "registration_key"
  }
}

private enum VoiceRelayStore: Sendable {
  case keychain(String)
  case appGroup(URL)

  private enum StorageError: Error {
    case keychainGroupUnavailable
  }

  static func credentials() async throws -> VoiceRelayInstall {
    let identifier = Bundle.main.object(forInfoDictionaryKey: "TinyPYAppGroupIdentifier")
    if let group = identifier as? String {
      do {
        return try await VoiceRelayStore.keychain(group).install()
      } catch StorageError.keychainGroupUnavailable {
        // Some signing configurations support the shared container without Keychain access.
      }
    }
    return try await VoiceRelayStore.appGroup(fallbackDirectory()).install()
  }

  static func clearCredentials() {
    let identifier = Bundle.main.object(forInfoDictionaryKey: "TinyPYAppGroupIdentifier")
    if let group = identifier as? String {
      try? VoiceRelayStore.keychain(group).clear()
    }
    if let directory = existingFallbackDirectory() {
      try? VoiceRelayStore.appGroup(directory).clear()
    }
  }

  private func install() async throws -> VoiceRelayInstall {
    if let data = try read("install") {
      if let decoded = try? JSONDecoder().decode(VoiceRelayInstall.self, from: data) {
        return decoded
      }
      try clear()
    }
    let existingRegistration = try read("registration")
    let registrationKey: Data
    if let existingRegistration {
      registrationKey = existingRegistration
    } else {
      registrationKey = try insert(Self.makeRegistrationKey(), for: "registration")
    }
    do {
      return try await registerAndStore(registrationKey: registrationKey)
    } catch VoiceRelayError.refused(_, 401, _) {
      try clear()
      guard existingRegistration != nil else {
        throw VoiceRelayError.installCredentialRejected
      }
      let freshKey = try insert(Self.makeRegistrationKey(), for: "registration")
      do {
        return try await registerAndStore(registrationKey: freshKey)
      } catch VoiceRelayError.refused(_, 401, _) {
        try clear()
        throw VoiceRelayError.installCredentialRejected
      }
    }
  }

  private static func makeRegistrationKey() -> Data {
    let key = "\(UUID())\(UUID())".replacingOccurrences(of: "-", with: "").lowercased()
    return Data(key.utf8)
  }

  private func registerAndStore(registrationKey: Data) async throws -> VoiceRelayInstall {
    let registration = VoiceRelayRegistration(
      registrationKey: String(decoding: registrationKey, as: UTF8.self)
    )
    let install: VoiceRelayInstall = try await VoiceRelayTransport.post(
      "register", payload: registration
    )
    let data = try insert(JSONEncoder().encode(install), for: "install")
    guard let decoded = try? JSONDecoder().decode(VoiceRelayInstall.self, from: data) else {
      throw VoiceRelayError.invalidResponse
    }
    return decoded
  }

  private static func existingFallbackDirectory() -> URL? {
    guard appGroupAvailable else { return nil }
    let directory = SwiftUtil.appGroup.appendingPathComponent("voice-relay-auth", isDirectory: true)
    return FileManager.default.fileExists(atPath: directory.path) ? directory : nil
  }

  private static func fallbackDirectory() throws -> URL {
    guard appGroupAvailable else { throw VoiceRelayError.unavailable }
    // `appGroup` alone would name the VoiceRelayStore case here.
    let root = SwiftUtil.appGroup
    var directory = root.appendingPathComponent("voice-relay-auth", isDirectory: true)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    var values = URLResourceValues()
    values.isExcludedFromBackup = true
    try directory.setResourceValues(values)
    return directory
  }

  private static func readFile(_ url: URL) throws -> Data? {
    do {
      return try Data(contentsOf: url)
    } catch let error as CocoaError
      where error.code == .fileReadNoSuchFile || error.code == .fileNoSuchFile
    {
      return nil
    }
  }

  private static func keychainQuery(group: String, record: String) -> [String: Any] {
    [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: "app.tinypy.ios.voice-relay",
      kSecAttrAccount as String: record,
      kSecAttrAccessGroup as String: group,
    ]
  }

  private func read(_ record: String) throws -> Data? {
    switch self {
    case .keychain(let group):
      var query = Self.keychainQuery(group: group, record: record)
      query[kSecReturnData as String] = true
      var item: CFTypeRef?
      switch SecItemCopyMatching(query as CFDictionary, &item) {
      case errSecSuccess: return item as? Data
      case errSecItemNotFound: return nil
      case errSecMissingEntitlement: throw StorageError.keychainGroupUnavailable
      default: throw VoiceRelayError.unavailable
      }
    case .appGroup(let directory):
      return try Self.readFile(directory.appendingPathComponent(record))
    }
  }

  // Keep the first value if the app and keyboard register at the same time.
  private func insert(_ data: Data, for record: String) throws -> Data {
    switch self {
    case .keychain(let group):
      var query = Self.keychainQuery(group: group, record: record)
      query[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
      query[kSecValueData as String] = data
      switch SecItemAdd(query as CFDictionary, nil) {
      case errSecSuccess: return data
      case errSecDuplicateItem:
        guard let existing = try read(record) else { throw VoiceRelayError.unavailable }
        return existing
      case errSecMissingEntitlement: throw StorageError.keychainGroupUnavailable
      default: throw VoiceRelayError.unavailable
      }
    case .appGroup(let directory):
      let url = directory.appendingPathComponent(record)
      let temporary = directory.appendingPathComponent(UUID().uuidString)
      try data.write(to: temporary, options: [.atomic, .completeFileProtection])
      defer { try? FileManager.default.removeItem(at: temporary) }
      do {
        try FileManager.default.linkItem(at: temporary, to: url)
        return data
      } catch let linkError {
        guard let existing = try read(record) else { throw linkError }
        return existing
      }
    }
  }

  private func clear() throws {
    try remove("install")
    try remove("registration")
  }

  private func remove(_ record: String) throws {
    switch self {
    case .keychain(let group):
      let query = Self.keychainQuery(group: group, record: record)
      switch SecItemDelete(query as CFDictionary) {
      case errSecSuccess, errSecItemNotFound:
        return
      case errSecMissingEntitlement:
        throw StorageError.keychainGroupUnavailable
      default:
        throw VoiceRelayError.unavailable
      }
    case .appGroup(let directory):
      do {
        try FileManager.default.removeItem(at: directory.appendingPathComponent(record))
      } catch let error as CocoaError
        where error.code == .fileNoSuchFile || error.code == .fileReadNoSuchFile
      {
        return
      }
    }
  }
}

private actor VoiceRelaySession {
  static let shared = VoiceRelaySession()

  private struct Access: Sendable {
    let value: String
    let reuseUntil: ContinuousClock.Instant
  }

  private struct TokenResponse: Decodable {
    let accessToken: String
    let expiresIn: Int

    enum CodingKeys: String, CodingKey {
      case accessToken = "access_token"
      case expiresIn = "expires_in"
    }
  }

  private var access: Access?
  private var pending: Task<Access, Error>?

  func token() async throws -> String {
    if let access, ContinuousClock.now < access.reuseUntil { return access.value }
    if let pending { return try await pending.value.value }
    let task = Task { try await Self.fetch() }
    pending = task
    defer { pending = nil }
    let fresh = try await task.value
    access = fresh
    return fresh.value
  }

  func invalidate(_ token: String) {
    if access?.value == token { access = nil }
  }

  private static func fetch() async throws -> Access {
    let install = try await VoiceRelayStore.credentials()
    do {
      return try await requestToken(with: install)
    } catch VoiceRelayError.refused(_, 401, _) {
      // Stored install credential was rejected: clear and re-register once automatically.
      VoiceRelayStore.clearCredentials()
      let refreshed = try await VoiceRelayStore.credentials()
      do {
        return try await requestToken(with: refreshed)
      } catch VoiceRelayError.refused(_, 401, _) {
        VoiceRelayStore.clearCredentials()
        throw VoiceRelayError.installCredentialRejected
      }
    }
  }

  private static func requestToken(with install: VoiceRelayInstall) async throws -> Access {
    let started = ContinuousClock.now
    let response: TokenResponse = try await VoiceRelayTransport.post("token", payload: install)
    guard (1...3600).contains(response.expiresIn), !response.accessToken.isEmpty else {
      throw VoiceRelayError.invalidResponse
    }
    return Access(
      value: response.accessToken,
      reuseUntil: started.advanced(by: .seconds(max(0, response.expiresIn - 30)))
    )
  }
}

private final class VoiceRelayRedirectDelegate: NSObject, URLSessionTaskDelegate {
  func urlSession(
    _ session: URLSession,
    task: URLSessionTask,
    willPerformHTTPRedirection response: HTTPURLResponse,
    newRequest request: URLRequest,
    completionHandler: @escaping @Sendable (URLRequest?) -> Void
  ) {
    completionHandler(nil)
  }
}

private enum VoiceRelayTransport {
  private static let session = URLSession(
    configuration: .ephemeral, delegate: VoiceRelayRedirectDelegate(), delegateQueue: nil
  )

  static func request(_ endpoint: String, timeout: TimeInterval) throws -> URLRequest {
    guard let urlString = VoiceRelayConfig.url, var components = URLComponents(string: urlString),
      components.scheme == "https", components.host != nil
    else { throw VoiceRelayError.unavailable }
    components.path = "/tinypy/\(endpoint)"
    guard let url = components.url else { throw VoiceRelayError.unavailable }
    var request = URLRequest(url: url, timeoutInterval: timeout)
    request.httpMethod = "POST"
    return request
  }

  static func post<Payload: Encodable, Response: Decodable>(
    _ endpoint: String, payload: Payload
  ) async throws -> Response {
    var request = try self.request(endpoint, timeout: 12)
    request.setValue("application/json", forHTTPHeaderField: "Content-Type")
    request.httpBody = try JSONEncoder().encode(payload)
    return try await send(request)
  }

  static func send<Response: Decodable>(_ request: URLRequest) async throws -> Response {
    let bytes: URLSession.AsyncBytes
    let response: URLResponse
    do {
      (bytes, response) = try await session.bytes(for: request)
    } catch {
      try Task.checkCancellation()
      throw VoiceRelayError.network
    }
    guard let http = response as? HTTPURLResponse else { throw VoiceRelayError.invalidResponse }
    if http.expectedContentLength > Int64(VoiceRelayClient.maxResponseBytes) {
      throw VoiceRelayError.invalidResponse
    }
    var data = Data()
    do {
      for try await byte in bytes {
        guard data.count < VoiceRelayClient.maxResponseBytes else {
          throw VoiceRelayError.invalidResponse
        }
        data.append(byte)
      }
    } catch let error as VoiceRelayError {
      throw error
    } catch {
      try Task.checkCancellation()
      throw VoiceRelayError.network
    }
    if http.statusCode != 200 {
      let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
      let error = object?["error"] as? String ?? "HTTP \(http.statusCode)"
      let limit: String?
      if let value = object?["limit"] as? String {
        limit = value
      } else if let flag = object?["limit"] as? Bool, flag {
        limit = "daily"
      } else {
        limit = nil
      }
      throw VoiceRelayError.refused(error, http.statusCode, limit)
    }
    guard let value = try? JSONDecoder().decode(Response.self, from: data) else {
      throw VoiceRelayError.invalidResponse
    }
    return value
  }
}

extension FixedWidthInteger {
  fileprivate var littleEndianBytes: [UInt8] { withUnsafeBytes(of: littleEndian) { Array($0) } }
}
