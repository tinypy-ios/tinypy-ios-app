import CoreFoundation
import Foundation
import Security

public enum VoiceRelayError: Error {
  case unavailable
  case network
  case refused(String, Int, Bool)
  case invalidResponse
}

public enum VoiceRelayClient {
  public static func body(
    audio: Data, languages: String = "zh+en", keywords: [String] = []
  ) -> Data {
    let language = ["en", "zh", "auto"].contains(languages) ? languages : "zh+en"
    let keywordJSON =
      (try? JSONSerialization.data(withJSONObject: keywords))
      .flatMap { String(data: $0, encoding: .utf8) } ?? "[]"
    let json = Data(
      "{\"languages\":\"\(language)\",\"mode\":\"verbatim\",\"keywords\":\(keywordJSON)}".utf8)
    var length = UInt32(json.count).littleEndian
    var result = Data(bytes: &length, count: 4)
    result.append(json)
    result.append(audio)
    return result
  }

  public static func transcribe(audio: Data) async throws -> String {
    guard VoiceRelayConfig.isConfigured else { throw VoiceRelayError.unavailable }
    try Task.checkCancellation()
    let token = try await VoiceRelaySession.shared.token()
    let payload = body(audio: audio)
    do {
      return try await upload(payload, token: token)
    } catch VoiceRelayError.refused(_, 401, _) {
      let retry = try await VoiceRelaySession.shared.token()
      return try await upload(payload, token: retry)
    }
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
      return transcript.text
    } catch VoiceRelayError.refused(let reason, 401, let hasLimit) {
      await VoiceRelaySession.shared.invalidate(token)
      throw VoiceRelayError.refused(reason, 401, hasLimit)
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

  private func install() async throws -> VoiceRelayInstall {
    if let data = try read("install") {
      return try JSONDecoder().decode(VoiceRelayInstall.self, from: data)
    }
    let key = "\(UUID())\(UUID())".replacingOccurrences(of: "-", with: "").lowercased()
    let registrationKey = try read("registration") ?? insert(Data(key.utf8), for: "registration")
    let registration = VoiceRelayRegistration(
      registrationKey: String(decoding: registrationKey, as: UTF8.self)
    )
    let install: VoiceRelayInstall = try await VoiceRelayTransport.post(
      "register", payload: registration
    )
    let data = try insert(JSONEncoder().encode(install), for: "install")
    return try JSONDecoder().decode(VoiceRelayInstall.self, from: data)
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
    let (data, response): (Data, URLResponse)
    do { (data, response) = try await session.data(for: request) } catch {
      try Task.checkCancellation()
      throw VoiceRelayError.network
    }
    guard let http = response as? HTTPURLResponse else { throw VoiceRelayError.invalidResponse }
    if http.statusCode != 200 {
      let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
      let error = object?["error"] as? String ?? "HTTP \(http.statusCode)"
      throw VoiceRelayError.refused(error, http.statusCode, object?["limit"] != nil)
    }
    guard let value = try? JSONDecoder().decode(Response.self, from: data) else {
      throw VoiceRelayError.invalidResponse
    }
    return value
  }
}
