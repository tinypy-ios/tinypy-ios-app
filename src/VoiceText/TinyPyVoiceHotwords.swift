import Foundation

public struct TinyPyVoiceHotwords: Sendable {
  public static let fileName = "voice_hotwords.txt"
  public static let maxRuleCount = 500
  public static let maxOutputLength = 32_768
  public static let maxOutputBytes = 128 * 1024
  public static let maxExpansionFactor = 4
  public static let minExpansionAllowance = 256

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
    var seenDirected = Set<String>()
    var seenPhonetic = Set<String>()
    var seenEnglish = Set<String>()
    var ruleCount = 0
    for row in raw.split(whereSeparator: \.isNewline) {
      if ruleCount >= Self.maxRuleCount { break }
      let line = row.trimmingCharacters(in: .whitespaces)
      if line.isEmpty || line.hasPrefix("#") || line.hasPrefix("//") { continue }
      let parts = line.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
      let source = parts[0].trimmingCharacters(in: .whitespaces)
      let directed = parts.count == 2
      let target = directed ? parts[1].trimmingCharacters(in: .whitespaces) : source
      var added = false
      if directed {
        guard !source.isEmpty, !target.isEmpty, source != target else { continue }
        let key = source.allSatisfy(\.isASCII) ? source.lowercased() : source
        if seenDirected.insert(key).inserted {
          parsed.directed.append(DirectedRule(wrong: source, right: target))
          added = true
        }
      }
      if source.count >= 2 && source.allSatisfy(Self.isChinese) {
        let syllables = source.compactMap { table[$0] }
        if syllables.count == source.count, seenPhonetic.insert(source).inserted {
          parsed.cjkPhonetic.append(
            CjkPhoneticRule(
              source: source, target: target, sourceSyllables: syllables, fromDirected: directed
            )
          )
          added = true
        }
      } else if !directed && source.count >= 4 && source.allSatisfy(\.isASCII)
        && source.filter(\.isLetter).count >= 3
      {
        let lower = source.lowercased()
        if seenEnglish.insert(lower).inserted {
          parsed.english.append(EnglishHotword(target: source, lower: lower))
          added = true
        }
      }
      if added { ruleCount += 1 }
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

  private func phonetic(_ text: String, limit: Int) -> String? {
    let chars = Array(text)
    var index = 0
    var result = ""
    var count = 0
    while index < chars.count {
      let match = rules.cjkPhonetic.first { rule in
        let spanCount = rule.sourceSyllables.count
        guard index + spanCount <= chars.count else { return false }
        let span = chars[index..<(index + spanCount)]
        guard span.allSatisfy(Self.isChinese) else { return false }
        if span.elementsEqual(rule.target) { return true }
        return zip(span, rule.sourceSyllables).allSatisfy { ch, expected in
          guard let actual = table[ch] else { return false }
          return actual.contains { sound in
            let key = canonical(sound, loose: spanCount >= 3)
            return expected.contains { canonical($0, loose: spanCount >= 3) == key }
          }
        }
      }
      if let match {
        count += match.target.count
        guard count <= limit, result.utf8.count + match.target.utf8.count <= Self.maxOutputBytes
        else { return nil }
        result.append(contentsOf: match.target)
        index += match.sourceSyllables.count
      } else {
        let ch = chars[index]
        count += 1
        guard count <= limit, result.utf8.count + ch.utf8.count <= Self.maxOutputBytes else {
          return nil
        }
        result.append(ch)
        index += 1
      }
    }
    return result
  }

  private static func replaceLiteral(
    in text: String, target: String, with replacement: String, limit: Int
  ) -> String? {
    guard text.range(of: target) != nil else { return text }
    var result = ""
    var count = 0
    var cursor = text.startIndex
    let replacementCount = replacement.count
    let replacementBytes = replacement.utf8.count
    while let range = text.range(of: target, range: cursor..<text.endIndex) {
      let prefix = text[cursor..<range.lowerBound]
      count += prefix.count + replacementCount
      guard count <= limit,
        result.utf8.count + prefix.utf8.count + replacementBytes <= Self.maxOutputBytes
      else { return nil }
      result.append(contentsOf: prefix)
      result.append(contentsOf: replacement)
      cursor = range.upperBound
    }
    let tail = text[cursor..<text.endIndex]
    count += tail.count
    guard count <= limit, result.utf8.count + tail.utf8.count <= Self.maxOutputBytes else {
      return nil
    }
    result.append(contentsOf: tail)
    return result
  }

  private static func replaceWord(
    in text: String, pattern: String, with replacement: String, limit: Int
  ) throws -> String? {
    let regex = try NSRegularExpression(
      pattern: "(?<![A-Za-z0-9])\(pattern)(?![A-Za-z0-9])", options: .caseInsensitive
    )
    let matches = regex.matches(in: text, range: NSRange(text.startIndex..., in: text))
    guard !matches.isEmpty else { return text }
    var result = ""
    var count = 0
    var cursor = text.startIndex
    let replacementCount = replacement.count
    let replacementBytes = replacement.utf8.count
    for match in matches {
      guard let range = Range(match.range, in: text) else { continue }
      let prefix = text[cursor..<range.lowerBound]
      count += prefix.count + replacementCount
      guard count <= limit,
        result.utf8.count + prefix.utf8.count + replacementBytes <= Self.maxOutputBytes
      else { return nil }
      result.append(contentsOf: prefix)
      result.append(contentsOf: replacement)
      cursor = range.upperBound
    }
    let tail = text[cursor..<text.endIndex]
    count += tail.count
    guard count <= limit, result.utf8.count + tail.utf8.count <= Self.maxOutputBytes else {
      return nil
    }
    result.append(contentsOf: tail)
    return result
  }

  public func apply(_ text: String) throws -> String {
    guard text.count <= Self.maxOutputLength, text.utf8.count <= Self.maxOutputBytes else {
      return text
    }
    let limit = min(
      Self.maxOutputLength,
      max(Self.minExpansionAllowance, text.count * Self.maxExpansionFactor)
    )
    var output = text
    let escape = NSRegularExpression.escapedPattern(for:)
    for rule in rules.directed {
      if rule.wrong.allSatisfy(\.isASCII) {
        let next = try Self.replaceWord(
          in: output, pattern: escape(rule.wrong), with: rule.right, limit: limit
        )
        guard let next else { return text }
        output = next
      } else {
        let next = Self.replaceLiteral(
          in: output, target: rule.wrong, with: rule.right, limit: limit
        )
        guard let next else { return text }
        output = next
      }
    }
    if !rules.cjkPhonetic.isEmpty {
      guard let next = phonetic(output, limit: limit) else { return text }
      output = next
    }
    for word in rules.english {
      let next = try Self.replaceWord(
        in: output, pattern: escape(word.target), with: word.target, limit: limit
      )
      guard let next else { return text }
      output = next
      let chars = Array(word.lower)
      guard chars.count >= 6 else { continue }
      for split in 3...(chars.count - 3) {
        let left = escape(String(chars[..<split]))
        let right = escape(String(chars[split...]))
        let joined = try Self.replaceWord(
          in: output, pattern: left + #"\s+"# + right, with: word.target, limit: limit
        )
        guard let joined else { return text }
        output = joined
      }
    }
    return output
  }
}
