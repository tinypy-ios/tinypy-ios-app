import Foundation

public struct TinyPyVoiceHotwords: Sendable {
  public static let fileName = "voice_hotwords.txt"

  public struct DirectedRule: Equatable, Sendable {
    public let wrong: String
    public let right: String
  }

  public struct CjkPhoneticRule: Equatable, Sendable {
    public let source: String
    public let target: String
    public let sourceSyllables: [[String]]
    public let fromDirected: Bool
  }

  public struct EnglishHotword: Equatable, Sendable {
    public let target: String
    public let lower: String
  }

  public struct CompiledRules: Equatable, Sendable {
    public var directed: [DirectedRule] = []
    public var cjkPhonetic: [CjkPhoneticRule] = []
    public var english: [EnglishHotword] = []

    public var vocabularyTerms: [String] {
      var seen = Set<String>()
      let terms = english.map(\.target) + cjkPhonetic.map(\.target) + directed.map(\.right)
      return Array(
        terms.filter { (2...64).contains($0.count) && seen.insert($0.lowercased()).inserted }
          .prefix(50)
      )
    }
  }

  public typealias Table = [Character: [String]]
  public let table: Table
  public let rules: CompiledRules

  public static func loadTable(_ url: URL) throws -> Table {
    try loadTable(url, for: nil)
  }

  public static func loadTable(_ url: URL, for characters: Set<Character>?) throws -> Table {
    var result: Table = [:]
    let data = try String(contentsOf: url, encoding: .utf8)
    var hasEntries = false
    for row in data.split(whereSeparator: \.isNewline) {
      let fields = row.split(separator: "\t")
      guard fields.count >= 2, let ch = fields[0].first else { continue }
      hasEntries = true
      if let characters, !characters.contains(ch) { continue }
      result[ch] = fields[1].lowercased().split { ", /".contains($0) }.map(String.init)
    }
    guard hasEntries else { throw CocoaError(.fileReadCorruptFile) }
    return result
  }

  public static func normalizeLines(_ text: String) -> String {
    var lines = text.split(omittingEmptySubsequences: false, whereSeparator: \.isNewline)
    while lines.last?.isEmpty == true { lines.removeLast() }
    return lines.isEmpty ? "" : lines.joined(separator: "\n") + "\n"
  }

  public static func isChinese(_ ch: Character) -> Bool {
    guard ch.unicodeScalars.count == 1, let code = ch.unicodeScalars.first?.value else {
      return false
    }
    return (0x3400...0x4DBF).contains(code) || (0x4E00...0x9FFF).contains(code)
  }

  public init(_ raw: String, table: Table) {
    self.table = table
    var parsed = CompiledRules()
    for row in raw.split(whereSeparator: \.isNewline) {
      let line = row.trimmingCharacters(in: .whitespaces)
      if line.isEmpty || line.hasPrefix("#") || line.hasPrefix("//") { continue }
      let parts = line.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
      let source = parts[0].trimmingCharacters(in: .whitespaces)
      let directed = parts.count == 2
      let target = directed ? parts[1].trimmingCharacters(in: .whitespaces) : source
      if directed {
        guard !source.isEmpty, !target.isEmpty, source != target else { continue }
        parsed.directed.append(DirectedRule(wrong: source, right: target))
      }
      if source.count >= 2 && source.allSatisfy(Self.isChinese) {
        let syllables = source.compactMap { table[$0] }
        guard syllables.count == source.count else { continue }
        parsed.cjkPhonetic.append(
          CjkPhoneticRule(
            source: source, target: target, sourceSyllables: syllables, fromDirected: directed
          )
        )
      } else if !directed && source.count >= 4 && source.allSatisfy(\.isASCII)
        && source.filter(\.isLetter).count >= 3
      {
        parsed.english.append(EnglishHotword(target: source, lower: source.lowercased()))
      }
    }
    parsed.directed.sort { $0.wrong.count > $1.wrong.count }
    parsed.cjkPhonetic.sort { $0.source.count > $1.source.count }
    parsed.english.sort { $0.target.count > $1.target.count }
    rules = parsed
  }

  private func canonical(_ syllable: String, loose: Bool) -> String {
    var s = syllable
    if ["zh", "ch", "sh"].contains(where: { s.hasPrefix($0) }) {
      s.remove(at: s.index(after: s.startIndex))
    }
    if loose && s.hasPrefix("l") { s = "n" + s.dropFirst() }
    if s.hasSuffix("eng") || s.hasSuffix("ing") || (loose && s.hasSuffix("ang")) {
      s.removeLast()
    }
    return s
  }

  private func phonetic(_ text: String) -> String {
    let chars = Array(text)
    var index = 0
    var result = ""
    while index < chars.count {
      let match = rules.cjkPhonetic.first { rule in
        let count = rule.sourceSyllables.count
        guard index + count <= chars.count else { return false }
        let span = chars[index..<(index + count)]
        guard span.allSatisfy(Self.isChinese) else { return false }
        if span.elementsEqual(rule.target) { return true }
        return zip(span, rule.sourceSyllables).allSatisfy { ch, expected in
          guard let actual = table[ch] else { return false }
          return actual.contains { sound in
            let key = canonical(sound, loose: count >= 3)
            return expected.contains { canonical($0, loose: count >= 3) == key }
          }
        }
      }
      result += match?.target ?? String(chars[index])
      index += match?.sourceSyllables.count ?? 1
    }
    return result
  }

  public func apply(_ text: String) throws -> String {
    var output = text
    func replaceWord(_ pattern: String, with target: String) throws {
      let regex = try NSRegularExpression(
        pattern: "(?<![A-Za-z0-9])\(pattern)(?![A-Za-z0-9])", options: .caseInsensitive
      )
      output = regex.stringByReplacingMatches(
        in: output, range: NSRange(output.startIndex..., in: output),
        withTemplate: NSRegularExpression.escapedTemplate(for: target)
      )
    }
    let escape = NSRegularExpression.escapedPattern(for:)
    for rule in rules.directed {
      if rule.wrong.allSatisfy(\.isASCII) {
        try replaceWord(escape(rule.wrong), with: rule.right)
      } else {
        output = output.replacingOccurrences(of: rule.wrong, with: rule.right)
      }
    }
    if !rules.cjkPhonetic.isEmpty { output = phonetic(output) }
    for word in rules.english {
      try replaceWord(escape(word.target), with: word.target)
      let chars = Array(word.lower)
      guard chars.count >= 6 else { continue }
      for split in 3...(chars.count - 3) {
        let left = escape(String(chars[..<split]))
        let right = escape(String(chars[split...]))
        try replaceWord(left + #"\s+"# + right, with: word.target)
      }
    }
    return output
  }
}
