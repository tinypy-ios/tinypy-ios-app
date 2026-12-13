import Foundation

// The editable source and its derived index live in the RIME user directory:
//   word<TAB>reading or *<TAB>gloss         Chinese word, English gloss
//   en<TAB>English word<TAB>Chinese gloss   English word, Chinese gloss
// A gloss of "-", "NONE" or nothing hides the word's gloss.
let userGlossFile = "user_english_gloss.tsv"
let userGlossIndexFile = "user_english_gloss.idx"

struct UserGlossEntry: Identifiable, Equatable, Sendable {
  var word: String
  var reading: String
  var gloss: String
  var english: Bool

  // Lua compares the original UTF-8 bytes, including case for the English exact lookup.
  var id: Data { Data((english ? "en\t\(word)" : "\(word)\t\(reading)").utf8) }
  var hidesGloss: Bool { gloss.isEmpty || gloss == "-" || gloss == "NONE" }
  var line: String { english ? "en\t\(word)\t\(gloss)" : "\(word)\t\(reading)\t\(gloss)" }

  // english_hints.lua only glosses melt_eng candidates of this shape.
  static func isEnglishWord(_ word: String) -> Bool {
    word.range(of: "^[A-Za-z][A-Za-z0-9._+-]*$", options: .regularExpression) != nil
  }

  // A field may not hold a tab or a line break, and Lua trims the rest.
  static func clean(_ text: String) -> String {
    text.components(separatedBy: CharacterSet(charactersIn: "\t\r\n"))
      .joined(separator: " ")
      .trimmingCharacters(in: .whitespacesAndNewlines)
  }
}

struct UserGlossImportResult: Equatable, Sendable {
  let imported: Int
  let replaced: Int
  let skipped: Int
  var overLimit = 0
  var inputTruncated = false

  var limited: Bool { overLimit > 0 || inputTruncated }

  var message: String {
    let kept = Self.grouped(imported)
    let updated = Self.grouped(replaced)
    let bad = Self.grouped(skipped)
    var first = "导入 \(kept) 条"
    if replaced > 0 { first += "，其中替换 \(updated) 条" }
    if skipped > 0 { first += "，跳过 \(bad) 行（空行、注释或格式不对）" }
    var parts = [first]
    if overLimit > 0 {
      parts.append("超出上限没导入 \(Self.grouped(overLimit)) 条")
    }
    if inputTruncated {
      parts.append("文件太长，后面没读完")
    }
    return parts.joined(separator: "；")
  }

  private static func grouped(_ value: Int) -> String {
    let digits = String(value)
    guard digits.count > 3 else { return digits }
    var result = ""
    for (offset, char) in digits.enumerated() {
      if offset > 0 && (digits.count - offset) % 3 == 0 { result.append(",") }
      result.append(char)
    }
    return result
  }
}

struct UserGlossTable: Sendable {
  static let maxEntries = 20_000
  static let maxBytes = 1024 * 1024
  // Allow room for CRLF, comments and duplicate rows in incoming files.
  static let maxInputBytes = 2 * maxBytes

  var entries: [UserGlossEntry] = []
  private(set) var skipped = 0
  private(set) var overLimit = 0
  private(set) var inputTruncated = false
  private(set) var invalidUTF8 = false
  private(set) var limited = false
  private var otherLines: [String] = []

  private static let blanks = CharacterSet(charactersIn: " \t\r\n\u{0B}\u{0C}")

  init(_ data: Data = Data(), preservingOtherLines: Bool = true) {
    let header = UserGlossIndex.header(in: data)
    let start = header.map { $0.count } ?? 0
    limited = preservingOtherLines && header?.dropLast().last == UInt8(ascii: "1")
    let available = data.count - start
    var source = data.dropFirst(start).prefix(Self.maxInputBytes)
    if available > Self.maxInputBytes {
      limited = true
      inputTruncated = true
      // The last line in the prefix may end inside a field or a UTF-8 scalar.
      source = source.prefix(upTo: source.lastIndex(of: UInt8(ascii: "\n")) ?? source.startIndex)
    }
    let bom: [UInt8] = [0xef, 0xbb, 0xbf]
    var lines = source.starts(with: bom) ? source.dropFirst(bom.count) : source[...]
    var latest: [Data: (line: Int, entry: UserGlossEntry)] = [:]
    var overflowIDs = Set<Data>()
    var lineNumber = 0
    while !lines.isEmpty {
      let end = lines.firstIndex(of: UInt8(ascii: "\n")) ?? lines.endIndex
      var bytes = lines[..<end]
      lines = end == lines.endIndex ? lines[end...] : lines[lines.index(after: end)...]
      if bytes.last == UInt8(ascii: "\r") { bytes = bytes.dropLast() }
      lineNumber += 1
      guard let line = String(bytes: bytes, encoding: .utf8) else {
        invalidUTF8 = true
        skipped += 1
        continue
      }
      if let entry = Self.entry(line) {
        let id = entry.id
        if latest.count < Self.maxEntries || latest[id] != nil {
          latest[id] = (lineNumber, entry)
        } else {
          limited = true
          overflowIDs.insert(id)
        }
      } else {
        skipped += 1
        if preservingOtherLines, !line.trimmingCharacters(in: Self.blanks).isEmpty {
          otherLines.append(line)
        }
      }
    }
    overLimit = overflowIDs.count
    entries = latest.values.sorted { $0.line < $1.line }.map(\.entry)
    if preservingOtherLines { fitStoredPrefix() }
  }

  static func readImport(at url: URL) throws -> Self {
    try Self(readPrefix(at: url), preservingOtherLines: false)
  }

  static func readStored(at url: URL) throws -> Self {
    do {
      let table = try Self(readPrefix(at: url))
      guard !table.invalidUTF8 else { throw CocoaError(.fileReadInapplicableStringEncoding) }
      return table
    } catch let error as CocoaError
      where error.code == .fileReadNoSuchFile || error.code == .fileNoSuchFile
    {
      // The read error can also mean a broken symlink. Check the item itself before
      // allowing a write to replace it, and propagate permission or other I/O failures.
      do {
        _ = try FileManager.default.attributesOfItem(atPath: url.path)
      } catch let missing as CocoaError
        where missing.code == .fileNoSuchFile || missing.code == .fileReadNoSuchFile
      {
        return Self()
      }
      throw error
    }
  }

  private static func readPrefix(at url: URL) throws -> Data {
    let handle = try FileHandle(forReadingFrom: url)
    defer { try? handle.close() }
    let limit = Self.maxInputBytes + UserGlossIndex.headerSize + 1
    var data = Data()
    while data.count < limit {
      guard let chunk = try handle.read(upToCount: min(64 * 1024, limit - data.count)),
        !chunk.isEmpty
      else { break }
      data.append(chunk)
    }
    return data
  }

  var data: Data {
    let lines = otherLines + entries.map(\.line)
    return lines.isEmpty ? Data() : Data((lines.joined(separator: "\n") + "\n").utf8)
  }

  var dataForImport: Data? {
    guard entries.count <= Self.maxEntries else { return nil }
    let encoded = data
    return encoded.count <= Self.maxBytes ? encoded : nil
  }

  mutating func merge(_ source: Self) -> UserGlossImportResult {
    var existing = Dictionary(uniqueKeysWithValues: entries.map { ($0.id, $0.line.utf8.count + 1) })
    var byteCount = existing.values.reduce(0, +) + otherLines.reduce(0) { $0 + $1.utf8.count + 1 }
    var count = entries.count
    var accepted: [UserGlossEntry] = []
    var replaced = 0
    var importLimited = source.limited
    for entry in source.entries {
      let previous = existing[entry.id]
      let lineBytes = entry.line.utf8.count + 1
      let nextBytes = byteCount + lineBytes - (previous ?? 0)
      let nextCount = count + (previous == nil ? 1 : 0)
      guard nextBytes <= Self.maxBytes, nextCount <= Self.maxEntries else {
        importLimited = true
        continue
      }
      accepted.append(entry)
      if previous != nil { replaced += 1 }
      existing[entry.id] = lineBytes
      byteCount = nextBytes
      count = nextCount
    }
    let mergeOverLimit = source.entries.count - accepted.count
    let ids = Set(accepted.map(\.id))
    entries.removeAll { ids.contains($0.id) }
    // Keep the last occurrence order for Lua's lowercase English aliases.
    entries.append(contentsOf: accepted)
    limited = limited || importLimited
    return UserGlossImportResult(
      imported: accepted.count,
      replaced: replaced,
      skipped: source.skipped,
      overLimit: source.overLimit + mergeOverLimit,
      inputTruncated: source.inputTruncated
    )
  }

  private mutating func fitStoredPrefix() {
    var remaining = Self.maxBytes
    let kept = entries.prefix { entry in
      remaining -= entry.line.utf8.count + 1
      return remaining >= 0
    }
    if kept.count < entries.count {
      let dropped = entries.count - kept.count
      remaining += entries[kept.count].line.utf8.count + 1
      entries = Array(kept)
      limited = true
      overLimit += dropped
    }
    let comments = otherLines.filter { line in
      let bytes = line.utf8.count + 1
      guard bytes <= remaining else {
        return false
      }
      remaining -= bytes
      return true
    }
    limited = limited || comments.count < otherLines.count
    otherLines = comments
  }

  private static func entry(_ line: String) -> UserGlossEntry? {
    guard line.utf8.first != UInt8(ascii: "#") else { return nil }
    let parts = line.utf8.split(
      separator: UInt8(ascii: "\t"), maxSplits: 3, omittingEmptySubsequences: false)
    guard parts.count == 3 else { return nil }
    let fields = parts.map { String(decoding: $0, as: UTF8.self).trimmingCharacters(in: blanks) }
    let (first, second, gloss) = (fields[0], fields[1], fields[2])
    guard !first.isEmpty, !second.isEmpty else { return nil }
    if first.lowercased() == "en" {
      return UserGlossEntry(word: second, reading: "*", gloss: gloss, english: true)
    }
    return UserGlossEntry(word: first, reading: readingKey(second), gloss: gloss, english: false)
  }

  // Lua lower-cases A-Z only and joins syllables with "_" ("PING GUO" -> "ping_guo").
  private static func readingKey(_ reading: String) -> String {
    var lowered = ""
    for scalar in reading.unicodeScalars {
      if (65...90).contains(scalar.value) {
        lowered.unicodeScalars.append(Unicode.Scalar(UInt8(scalar.value + 32)))
      } else {
        lowered.unicodeScalars.append(scalar)
      }
    }
    return lowered.components(separatedBy: blanks).filter { !$0.isEmpty }.joined(separator: "_")
  }

  static func editorReading(_ input: String) -> String? {
    let key = readingKey(input)
    if key.isEmpty || key == "*" { return "*" }
    let syllables = key.split(separator: "_", omittingEmptySubsequences: false)
    guard syllables.allSatisfy({ pinyinSyllables.contains($0) }) else { return nil }
    return key
  }

  // Use TinyPY's toneless keyboard spellings (including lv/nv), from english_gloss.tsv.
  // "xx" in that table is a placeholder, not a reading.
  private static let pinyinSyllables = Set(
    """
    a ai an ang ao ba bai ban bang bao bei ben beng bi bia biang bian biao bie bin bing bo bu
    ca cai can cang cao ce cen ceng cha chai chan chang chao che chen cheng chi chong chou chu
    chua chuai chuan chuang chui chun chuo ci cong cou cu cuan cui cun cuo da dai dan dang dao
    de dei den deng di dia dian diao die ding diu dong dou du duan dui dun duo e ei en eng er
    fa fan fang fei fen feng fiao fo fou fu ga gai gan gang gao ge gei gen geng gong gou gu
    gua guai guan guang gui gun guo ha hai han hang hao he hei hen heng hm hng hong hou hu
    hua huai huan huang hui hun huo ji jia jian jiang jiao jie jin jing jiong jiu ju juan jue
    jun ka kai kan kang kao ke kei ken keng kong kou ku kua kuai kuan kuang kui kun kuo la
    lai lan lang lao le lei leng li lia lian liang liao lie lin ling liu lo long lou lu luan
    lun luo lv lve m ma mai man mang mao me mei men meng mi mian miao mie min ming miu mo mou
    mu n na nai nan nang nao ne nei nen neng ng ni nian niang niao nie nin ning niu nong nou
    nu nuan nun nuo nv nve o ou pa pai pan pang pao pei pen peng pi pian piao pie pin ping po
    pou pu qi qia qian qiang qiao qie qin qing qiong qiu qu quan que qun r ran rang rao re ren
    reng ri rong rou ru rua ruan rui run ruo sa sai san sang sao se sei sen seng sha shai
    shan shang shao she shei shen sheng shi shou shu shua shuai shuan shuang shui shun shuo
    si song sou su suan sui sun suo ta tai tan tang tao te tei teng ti tian tiao tie ting
    tong tou tu tuan tui tun tuo wa wai wan wang wei wen weng wo wu xi xia xian xiang xiao
    xie xin xing xiong xiu xu xuan xue xun ya yan yang yao ye yi yin ying yo yong you yu yuan
    yue yun za zai zan zang zao ze zei zen zeng zha zhai zhan zhang zhao zhe zhei zhen zheng
    zhi zhong zhou zhu zhua zhuai zhuan zhuang zhui zhun zhuo zi zong zou zu zuan zui zun zuo
    """.split(whereSeparator: \.isWhitespace))
}

enum UserGlossIndex {
  // Both files start with the same generation comment. Publish the index first, so a failure
  // to publish the TSV leaves the previous table as the source of truth.
  private static let prefix = Data("# TinyPY-Gloss-v1 ".utf8)
  static let headerSize = prefix.count + 39  // UUID, space, limit flag, LF
  private static let bucketCount = 4096
  private static let recordSize = 16

  private struct Record {
    let key: Data
    let gloss: String
    let hash: UInt32
    var bucket: Int { Int(hash % UInt32(bucketCount)) }
  }

  static func header(in data: Data) -> Data? {
    let header = data.prefix(headerSize)
    guard header.count == headerSize, header.starts(with: prefix),
      let generation = String(data: header.dropFirst(prefix.count).prefix(36), encoding: .utf8),
      UUID(uuidString: generation) != nil,
      header.suffix(3) == Data(" 0\n".utf8) || header.suffix(3) == Data(" 1\n".utf8)
    else { return nil }
    return Data(header)
  }

  /// Called under the App Group write lock, after any Documents-to-App-Group copy.
  @discardableResult
  static func prepare(at source: URL) throws -> Bool {
    let index = source.deletingLastPathComponent().appendingPathComponent(userGlossIndexFile)
    let rawHeader: Data
    do {
      rawHeader = try leadingBytes(at: source)
    } catch let error as CocoaError
      where error.code == .fileReadNoSuchFile || error.code == .fileNoSuchFile
    {
      return false
    }
    if let generation = header(in: rawHeader), (try? leadingBytes(at: index)) == generation {
      return false
    }
    let table = try UserGlossTable.readStored(at: source)
    if header(in: rawHeader) == nil, table.limited {
      // Preserve the original, including any tail outside the new limit, without reading it in.
      let backup = source.deletingLastPathComponent()
        .appendingPathComponent(".user_english_gloss.untrimmed-\(UUID().uuidString).tsv")
      try FileManager.default.linkItem(at: source, to: backup)
    }
    try save(table, to: source)
    return true
  }

  static func save(_ table: UserGlossTable, to source: URL) throws {
    let directory = source.deletingLastPathComponent()
    let index = directory.appendingPathComponent(userGlossIndexFile)
    var generation = prefix
    generation.append(contentsOf: "\(UUID().uuidString) \(table.limited ? 1 : 0)\n".utf8)
    var data = generation
    data.append(table.data)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    try encode(table.entries, header: generation).write(to: index, options: .atomic)
    try data.write(to: source, options: .atomic)
  }

  private static func leadingBytes(at url: URL) throws -> Data {
    let handle = try FileHandle(forReadingFrom: url)
    defer { try? handle.close() }
    return try handle.read(upToCount: headerSize) ?? Data()
  }

  private static func encode(_ entries: [UserGlossEntry], header: Data) -> Data {
    var glosses: [Data: String] = [:]
    var aliases: [Data: String] = [:]
    for entry in entries {
      if entry.english {
        glosses[Data("e\(entry.word)".utf8)] = entry.gloss
        let lower = "e\(entry.word)".utf8.map { (65...90).contains($0) ? $0 + 32 : $0 }
        aliases[Data(lower)] = entry.gloss
      } else {
        // Use the same key as Lua's legacy table, including its separator.
        glosses[Data("z\(entry.word)|\(entry.reading)".utf8)] = entry.gloss
      }
    }
    // An exact lowercase spelling always wins over an alias from a different spelling.
    for (key, gloss) in aliases where glosses[key] == nil { glosses[key] = gloss }
    let records = glosses.map { key, gloss in
      let hash = key.reduce(UInt32(2_166_136_261)) { ($0 ^ UInt32($1)) &* 16_777_619 }
      return Record(key: key, gloss: gloss, hash: hash)
    }.sorted { left, right in
      if left.bucket != right.bucket { return left.bucket < right.bucket }
      if left.hash != right.hash { return left.hash < right.hash }
      return left.key.lexicographicallyPrecedes(right.key)
    }

    // Little-endian uint32 bucket starts, then (hash, payload offset, key size, gloss size).
    // Each payload is the original UTF-8 key followed by the gloss. Offsets are absolute.
    var encoded = header
    var index = 0
    for bucket in 0...bucketCount {
      while index < records.count, records[index].bucket < bucket { index += 1 }
      append(index, to: &encoded)
    }
    var offset = encoded.count + recordSize * records.count
    for record in records {
      let glossSize = record.gloss.utf8.count
      append(Int(record.hash), to: &encoded)
      append(offset, to: &encoded)
      append(record.key.count, to: &encoded)
      append(glossSize, to: &encoded)
      offset += record.key.count + glossSize
    }
    for record in records {
      encoded.append(record.key)
      encoded.append(contentsOf: record.gloss.utf8)
    }
    return encoded
  }

  private static func append(_ value: Int, to data: inout Data) {
    withUnsafeBytes(of: UInt32(value).littleEndian) { data.append(contentsOf: $0) }
  }
}
