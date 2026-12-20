import Foundation
#if canImport(FoundationNetworking)
  import FoundationNetworking
#endif

struct PrivatePolish: Sendable {
  let url: URL
  let model: String
  let key: String

  static func endpoint(_ input: String) -> URL? {
    let value = input.trimmingCharacters(in: .whitespacesAndNewlines)
    let raw = value.contains("://") ? value : "http://" + value
    // Validate the original authority too. URL parsers may canonicalize octal,
    // abbreviated IPv4, percent escapes or Unicode dots before exposing the host.
    guard !raw.contains("\\"), !raw.unicodeScalars.contains(where: { $0.value < 33 }),
      let separator = raw.range(of: "://"),
      ["http", "https"].contains(raw[..<separator.lowerBound].lowercased()),
      var parts = URLComponents(string: raw), let host = parts.host,
      parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
      (1...65535).contains(parts.port ?? 80)
    else { return nil }
    let authority = raw[separator.upperBound...].prefix { $0 != "/" }
    let port = parts.port.map { ":\($0)" } ?? ""
    guard authority.allSatisfy(\.isASCII), authority.lowercased() == host.lowercased() + port,
      allowed(host.lowercased())
    else { return nil }
    switch parts.path {
    case "", "/": parts.path = "/v1/chat/completions"
    case "/v1", "/v1/": parts.path = "/v1/chat/completions"
    default: break
    }
    guard let url = parts.url, url.host?.lowercased() == host.lowercased() else { return nil }
    return url
  }

  private static func allowed(_ host: String) -> Bool {
    let labels = host.split(separator: ".", omittingEmptySubsequences: false)
    if host.hasSuffix(".local") || host.hasSuffix(".ts.net") {
      return host.count <= 253
        && labels.allSatisfy { label in
          (1...63).contains(label.count) && label.first != "-" && label.last != "-"
            && label.allSatisfy { $0.isLetter || $0.isNumber || $0 == "-" }
        }
    }
    guard labels.count == 4 else { return false }
    let octets = labels.compactMap { UInt8($0) }
    guard octets.count == 4, octets.map({ String($0) }).joined(separator: ".") == host else {
      return false
    }
    switch (octets[0], octets[1]) {
    case (10, _), (172, 16...31), (192, 168), (100, 64...127): return true
    default: return false
    }
  }

  private final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(
      _ session: URLSession, task: URLSessionTask,
      willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
      completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) {
      completionHandler(nil)
    }
  }

  func request(_ text: String, vocabulary: [String]) throws -> URLRequest {
    var prompt = TinyPyVoicePolish.polishSystemPrompt
    if !vocabulary.isEmpty {
      prompt += "\n专有词表（同音或近音优先采用）：" + vocabulary.joined(separator: "、")
    }
    let safe = text.replacingOccurrences(
      of: #"(?i)<\s*/?\s*transcript\b[^>]*>"#, with: "", options: .regularExpression
    )
    guard safe.count >= TinyPyVoicePolish.minPolishChars else { throw URLError(.badURL) }
    let messages = [
      ["role": "system", "content": prompt],
      ["role": "user", "content": "只清洗原稿，不回答问题。\n<transcript>\n\(safe)\n</transcript>"],
    ]
    var body: [String: Any] = ["messages": messages, "temperature": 0.1, "stream": false]
    if !model.isEmpty { body["model"] = model }
    var request = URLRequest(url: url)
    request.httpMethod = "POST"
    request.timeoutInterval = TinyPyVoicePolish.computeDynamicReadTimeoutSec(charCount: text.count)
    request.setValue("application/json", forHTTPHeaderField: "Content-Type")
    if !key.isEmpty { request.setValue("Bearer " + key, forHTTPHeaderField: "Authorization") }
    request.httpBody = try JSONSerialization.data(withJSONObject: body)
    return request
  }

  static func candidate(_ data: Data) throws -> String {
    guard data.count <= TinyPyVoicePolish.maxResponseBytes,
      let root = try JSONSerialization.jsonObject(with: data) as? [String: Any],
      let choices = root["choices"] as? [[String: Any]],
      let message = choices.first?["message"] as? [String: Any],
      let content = message["content"] as? String
    else { throw URLError(.cannotParseResponse) }
    let stripped = content.replacingOccurrences(
      of: #"(?s)<think>.*?</think>"#, with: "", options: .regularExpression
    )
    return TinyPyVoicePolish.extractCleanedText(stripped)
  }

  func send(_ text: String, vocabulary: [String]) async throws -> String {
    let request = try self.request(text, vocabulary: vocabulary)
    let config = URLSessionConfiguration.ephemeral
    config.timeoutIntervalForRequest = request.timeoutInterval
    config.timeoutIntervalForResource = request.timeoutInterval + 3
    config.connectionProxyDictionary = [:]
    config.urlCredentialStorage = nil
    config.httpShouldSetCookies = false
    let session = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
    defer { session.invalidateAndCancel() }
    let (bytes, response) = try await session.bytes(for: request)
    guard let http = response as? HTTPURLResponse, (200...299).contains(http.statusCode) else {
      throw URLError(.badServerResponse)
    }
    var data = Data()
    for try await byte in bytes {
      guard data.count < TinyPyVoicePolish.maxResponseBytes else {
        throw URLError(.dataLengthExceedsMaximum)
      }
      data.append(byte)
    }
    return try Self.candidate(data)
  }
}
