import Foundation

enum SyncFailure: Error {
  case address, invalidData, tooLarge, conflict, unavailable
}

enum SyncProtocol {
  static let textLimit = 512 * 1024
  static let wordsLimit = 64 * 1024
  static let dictionaryLimit = 4 * 1024 * 1024
  static let localDictionaryLimit = 8 * 1024 * 1024
  static let deleted = "/api/rime/deleted-phrases"
  static let custom = "/api/rime/custom-phrase"
  static let dictionary = "/api/rime/userdb"
  static let hotwords = "/api/hotwords"
  static let wordsFile = "voice_hotwords.txt"
  static let snapshot = "rime_ice.userdb.txt"

  static func privateIP(_ host: String) -> Bool {
    if host == "[::1]" || host == "::1" { return true }
    let parts = host.split(separator: ".", omittingEmptySubsequences: false)
    let numbers = parts.compactMap { UInt8($0) }
    guard numbers.count == 4, numbers.map({ String($0) }).joined(separator: ".") == host else {
      return false
    }
    let a = numbers[0]
    let b = numbers[1]
    return a == 127 || a == 10 || (a == 192 && b == 168)
      || (a == 172 && (16...31).contains(b)) || (a == 100 && (64...127).contains(b))
  }

  static func origin(_ input: String) throws -> URL {
    let raw = input.trimmingCharacters(in: .whitespacesAndNewlines)
    let value = raw.contains("://") ? raw : "http://" + raw
    guard !value.contains("%"), !value.contains("\\"),
      let parts = URLComponents(string: value), let scheme = parts.scheme?.lowercased(),
      scheme == "http" || scheme == "https", parts.user == nil, parts.password == nil,
      let host = parts.host?.lowercased(), (1...65535).contains(parts.port ?? 80)
    else { throw SyncFailure.address }
    let named = host == "localhost" || host.hasSuffix(".local") || host.hasSuffix(".ts.net")
    guard privateIP(host) || (named && !host.hasPrefix(".") && !host.contains("..")) else {
      throw SyncFailure.address
    }
    let port = parts.port.map { ":\($0)" } ?? ""
    let name = host == "::1" ? "[::1]" : host
    guard let url = URL(string: "\(scheme)://\(name)\(port)") else { throw SyncFailure.address }
    return url
  }

  static func device(_ id: String) -> Bool {
    id.range(of: #"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\z"#, options: .regularExpression) != nil
  }

  static func request(
    _ origin: URL, path: String, body: String? = nil, tag: String? = nil, json: Bool = false
  ) throws -> URLRequest {
    guard let url = URL(string: origin.absoluteString + path), path.hasPrefix("/"),
      url.host == origin.host, url.port == origin.port, url.scheme == origin.scheme
    else { throw SyncFailure.address }
    var request = URLRequest(url: url)
    request.httpMethod = body == nil ? "GET" : "POST"
    request.setValue(json ? "application/json" : "text/plain", forHTTPHeaderField: "Accept")
    if let body {
      request.httpBody = Data(body.utf8)
      request.setValue("text/plain; charset=utf-8", forHTTPHeaderField: "Content-Type")
      request.setValue("1", forHTTPHeaderField: "X-TinyPY-Hotwords")
    }
    if let tag {
      guard !tag.isEmpty, tag.utf8.count <= 256, tag.utf8.allSatisfy({ (32...126).contains($0) })
      else { throw SyncFailure.invalidData }
      request.setValue(tag, forHTTPHeaderField: body == nil ? "If-None-Match" : "If-Match")
    }
    return request
  }

  static func normalize(_ raw: String) -> String {
    var text = raw.replacingOccurrences(of: "\r\n", with: "\n")
      .replacingOccurrences(of: "\r", with: "\n")
    while text.last == "\n" { text.removeLast() }
    return text.isEmpty ? "" : text + "\n"
  }

  static func union(_ remote: String, _ local: String) -> String {
    var seen = Set<Substring>()
    return normalize(
      (normalize(remote) + normalize(local)).split(separator: "\n")
        .filter { seen.insert($0).inserted }.joined(separator: "\n")
    )
  }
}

struct SyncBlacklist {
  private struct Entry {
    let hits: Int
    let time: Int64
  }

  private var entries = [String: Entry]()

  mutating func merge(_ text: String, events: Bool = false, restoring: Int64? = nil) throws {
    for row in SyncProtocol.normalize(text).split(separator: "\n") where !row.hasPrefix("#") {
      let fields = row.split(separator: "\t", omittingEmptySubsequences: false)
      let index = events ? 2 : 0
      guard (index + 2...index + 4).contains(fields.count), !fields[index + 1].isEmpty,
        !events || (fields.count >= 5 && (fields[1] == "D" || fields[1] == "R"))
      else { throw SyncFailure.invalidData }
      let code = fields[index].lowercased().filter { $0.isASCII && $0.isLetter }
      guard !code.isEmpty, fields[index + 1].unicodeScalars.count > 1 else { continue }
      let key = code + "\t" + String(fields[index + 1])
      let hits = fields.count > index + 2 ? Int(fields[index + 2]) : 0
      let stamp = events ? Int64(fields[0]) : (fields.count == 4 ? Int64(fields[3]) : 0)
      guard let hits, hits >= -1, let stamp, (0...9_223_372_036_853).contains(stamp) else {
        throw SyncFailure.invalidData
      }
      let value = restoring != nil || (events && fields[1] == "R") ? -1 : hits
      let time = restoring ?? stamp
      if let old = entries[key] {
        if old.time > time { continue }
        if old.time == time && (old.hits == -1 || (value >= 0 && old.hits >= value)) {
          continue
        }
      }
      entries[key] = Entry(hits: value, time: time)
    }
  }

  var text: String {
    var result = "# RimeInput-DeletedPhrases-v2\n"
    for key in entries.keys.sorted() {
      if let entry = entries[key] { result += "\(key)\t\(entry.hits)\t\(entry.time)\n" }
    }
    return result
  }
}
