public struct TinyPYFullAccessProbe {
  private static let prefix = "TinyPY Full Access: "
  private static let alphabet = Array("0123456789ABCDEFGHJKMNPQRSTVWXYZ".utf8)
  private static let randomLength = 8

  public let token: String

  public init() {
    let random = (0..<Self.randomLength).map { _ in Self.alphabet.randomElement()! }
    token = String(decoding: random + [Self.checkByte(for: random)!], as: UTF8.self)
  }

  public init?(text: String) {
    let prefix = Self.prefix.utf8
    let bytes = text.utf8
    guard bytes.count == prefix.count + Self.randomLength + 1, bytes.starts(with: prefix)
    else { return nil }
    let token = bytes.dropFirst(prefix.count)
    guard let check = token.last, Self.checkByte(for: token.dropLast()) == check
    else { return nil }
    self.token = String(decoding: token, as: UTF8.self)
  }

  private static func checkByte(for bytes: some Collection<UInt8>) -> UInt8? {
    var check = 0
    for byte in bytes {
      guard let value = alphabet.firstIndex(of: byte) else { return nil }
      check = (3 * check + value) % alphabet.count
    }
    return alphabet[check]
  }

  public var text: String { Self.prefix + token }

  public func answer(fullAccess: Bool) -> String {
    ":\(token):\(fullAccess ? 1 : 0)"
  }

  public func result(in text: String) -> Bool? {
    if text.utf8.elementsEqual((self.text + answer(fullAccess: true)).utf8) { return true }
    if text.utf8.elementsEqual((self.text + answer(fullAccess: false)).utf8) { return false }
    return nil
  }
}
