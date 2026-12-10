import Foundation

// english_hints.lua reads this file in the RIME user directory before the built-in glosses:
//   word<TAB>reading or *<TAB>gloss         Chinese word, English gloss
//   en<TAB>English word<TAB>Chinese gloss   English word, Chinese gloss
// A gloss of "-", "NONE" or nothing hides the word's gloss.
let userGlossFile = "user_english_gloss.tsv"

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

struct UserGlossImportResult: Equatable {
  let imported: Int
  let replaced: Int
  let skipped: Int
}

struct UserGlossTable: Sendable {
  // A 17,000-row increase cost 5.4 MiB. Keep a 5,000-row table near 1.6 MiB
  // on that estimate, and cap the bytes separately for unusually long glosses.
  static let maxEntries = 5_000
  static let maxBytes = 256 * 1024

  var entries: [UserGlossEntry] = []
  private(set) var skipped = 0
  private(set) var invalidUTF8 = false
  let sourceByteCount: Int
  private var otherLines: [String] = []

  private static let blanks = CharacterSet(charactersIn: " \t\r\n\u{0B}\u{0C}")

  init(_ data: Data = Data(), preservingOtherLines: Bool = true) {
    sourceByteCount = data.count
    let bom: [UInt8] = [0xef, 0xbb, 0xbf]
    var lines = data.starts(with: bom) ? data.dropFirst(bom.count) : data[...]
    var latest: [Data: (line: Int, entry: UserGlossEntry)] = [:]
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
        latest[entry.id] = (lineNumber, entry)
      } else {
        skipped += 1
        if preservingOtherLines, !line.trimmingCharacters(in: Self.blanks).isEmpty {
          otherLines.append(line)
        }
      }
    }
    entries = latest.values.sorted { $0.line < $1.line }.map(\.entry)
  }

  static func readStored(at url: URL) throws -> Self {
    do {
      let table = try Self(Data(contentsOf: url))
      guard !table.invalidUTF8 else { throw CocoaError(.fileReadInapplicableStringEncoding) }
      return table
    } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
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
    let ids = Set(source.entries.map(\.id))
    let originalCount = entries.count
    entries.removeAll { ids.contains($0.id) }
    let replaced = originalCount - entries.count
    // Keep the last occurrence order for Lua's lowercase English aliases.
    entries.append(contentsOf: source.entries)
    return UserGlossImportResult(
      imported: source.entries.count, replaced: replaced,
      skipped: source.skipped)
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
