import Darwin
import Foundation
import Security

typealias ChallengeCompletion =
  @Sendable (URLSession.AuthChallengeDisposition, URLCredential?) -> Void

private final class SyncPolicy: NSObject, URLSessionTaskDelegate {
  let name: String?

  init(name: String?) {
    self.name = name
  }

  func urlSession(
    _ session: URLSession, task: URLSessionTask,
    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
    completionHandler: @escaping @Sendable (URLRequest?) -> Void
  ) {
    completionHandler(nil)
  }

  // Named servers are dialed by private IP. Validate TLS against the original name.
  func urlSession(
    _ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
    completionHandler: @escaping ChallengeCompletion
  ) {
    guard let name,
      challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
      let trust = challenge.protectionSpace.serverTrust
    else {
      completionHandler(.performDefaultHandling, nil)
      return
    }
    let policy = SecPolicyCreateSSL(true, name as CFString)
    guard SecTrustSetPolicies(trust, policy) == errSecSuccess,
      SecTrustEvaluateWithError(trust, nil)
    else {
      completionHandler(.cancelAuthenticationChallenge, nil)
      return
    }
    completionHandler(.useCredential, URLCredential(trust: trust))
  }
}

struct SyncResponse {
  let status: Int
  let body: String
  let tag: String?
}

struct SyncTransport {
  let origin: URL
  let session: URLSession
  private let endpoint: URL

  init(_ origin: URL) throws {
    self.origin = origin
    guard let host = origin.host else { throw SyncFailure.address }
    let numeric = SyncProtocol.privateIP(host)
    if numeric {
      endpoint = origin
    } else {
      var parts = URLComponents(url: origin, resolvingAgainstBaseURL: false)
      parts?.host = try Self.resolve(host)
      guard let url = parts?.url else { throw SyncFailure.address }
      endpoint = url
    }
    let config = URLSessionConfiguration.ephemeral
    config.timeoutIntervalForRequest = 6
    config.timeoutIntervalForResource = 12
    config.connectionProxyDictionary = [:]
    config.urlCache = nil
    config.urlCredentialStorage = nil
    config.httpCookieStorage = nil
    session = URLSession(
      configuration: config, delegate: SyncPolicy(name: numeric ? nil : host), delegateQueue: nil
    )
  }

  // Resolve once, before connecting. A name suffix alone cannot enforce LAN-only delivery.
  private static func resolve(_ host: String) throws -> String {
    var result: UnsafeMutablePointer<addrinfo>?
    guard getaddrinfo(host, nil, nil, &result) == 0, let first = result else {
      throw SyncFailure.unavailable
    }
    defer { freeaddrinfo(first) }
    var cursor = result
    while let node = cursor {
      let item = node.pointee
      cursor = item.ai_next
      guard item.ai_family == AF_INET else { continue }
      var bytes = [CChar](repeating: 0, count: Int(NI_MAXHOST))
      guard
        getnameinfo(
          item.ai_addr, item.ai_addrlen, &bytes, socklen_t(NI_MAXHOST), nil, 0, NI_NUMERICHOST
        ) == 0
      else { continue }
      let octets = bytes.prefix { $0 != 0 }.map { UInt8(bitPattern: $0) }
      let address = String(decoding: octets, as: UTF8.self)
      if SyncProtocol.privateIP(address) { return address }
    }
    throw SyncFailure.address
  }

  func send(
    _ path: String, body: String? = nil, tag: String? = nil, json: Bool = false,
    limit: Int = SyncProtocol.textLimit
  ) async throws -> SyncResponse {
    var request = try SyncProtocol.request(endpoint, path: path, body: body, tag: tag, json: json)
    if origin != endpoint, let host = origin.host {
      request.setValue(host + (origin.port.map { ":\($0)" } ?? ""), forHTTPHeaderField: "Host")
    }
    let (bytes, response) = try await session.bytes(for: request)
    guard let http = response as? HTTPURLResponse, [200, 304, 404, 409].contains(http.statusCode)
    else { throw SyncFailure.unavailable }
    guard response.expectedContentLength <= Int64(limit) else { throw SyncFailure.tooLarge }
    var data = Data()
    for try await byte in bytes {
      guard data.count < limit else { throw SyncFailure.tooLarge }
      guard byte != 0 else { throw SyncFailure.invalidData }
      data.append(byte)
    }
    guard let text = String(data: data, encoding: .utf8) else { throw SyncFailure.invalidData }
    return SyncResponse(
      status: http.statusCode, body: text, tag: http.value(forHTTPHeaderField: "ETag")
    )
  }
}
