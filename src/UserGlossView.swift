import SwiftUI
import SwiftUtil
import UIKit

// TinyPY 2.1.4's personal gloss table. english_hints.lua reads it from the RIME user
// directory before the built-in glosses, on Windows and Android as here:
//   word<TAB>reading or *<TAB>gloss         Chinese word, English gloss
//   en<TAB>English word<TAB>Chinese gloss   English word, Chinese gloss
// A gloss of "-", "NONE" or nothing hides the word's gloss. With Full Access the keyboard
// reads this App Group file itself; RimeDataMigration keeps a private copy for when it is off.
private let userGlossFile = "user_english_gloss.tsv"

struct UserGlossEntry: Identifiable, Equatable {
  var word: String
  var reading: String
  var gloss: String
  var english: Bool

  var id: String { english ? "en\t\(word)" : "\(word)\t\(reading)" }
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

// Parses the file the way english_hints.lua does: three tab-separated columns, trimmed;
// blank lines, "#" comments and other lines are kept verbatim but are not entries; a later
// line for the same word replaces an earlier one.
private struct UserGlossTable {
  var entries: [UserGlossEntry] = []
  var otherLines: [String] = []

  private static let blanks = CharacterSet(charactersIn: " \t\r\n\u{0B}\u{0C}")

  init(_ text: String) {
    for bytes in text.utf8.split(separator: UInt8(ascii: "\n")) {
      var line = String(decoding: bytes, as: UTF8.self)
      if line.utf8.last == UInt8(ascii: "\r") { line.removeLast() }
      if line.isEmpty || line.hasPrefix("#") {
        if !line.isEmpty { otherLines.append(line) }
        continue
      }
      guard let entry = Self.entry(line) else {
        if !line.trimmingCharacters(in: Self.blanks).isEmpty { otherLines.append(line) }
        continue
      }
      entries.removeAll { $0.id == entry.id }
      entries.append(entry)
    }
  }

  private static func entry(_ line: String) -> UserGlossEntry? {
    let parts = line.utf8.split(separator: UInt8(ascii: "\t"), omittingEmptySubsequences: false)
    let fields = parts.map { String(decoding: $0, as: UTF8.self) }
    guard fields.count == 3, !fields[0].isEmpty, !fields[1].isEmpty else { return nil }
    let first = fields[0].trimmingCharacters(in: blanks)
    let second = fields[1].trimmingCharacters(in: blanks)
    let gloss = fields[2].trimmingCharacters(in: blanks)
    guard !first.isEmpty, !second.isEmpty else { return nil }
    if first.lowercased() == "en" {
      return UserGlossEntry(word: second, reading: "*", gloss: gloss, english: true)
    }
    return UserGlossEntry(word: first, reading: readingKey(second), gloss: gloss, english: false)
  }

  // Lua lower-cases A-Z only and joins syllables with "_" ("PING GUO" -> "ping_guo").
  private static func readingKey(_ reading: String) -> String {
    guard reading != "*" else { return reading }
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
}

@MainActor
private final class UserGlossModel: ObservableObject {
  @Published private(set) var entries: [UserGlossEntry] = []
  @Published var showingWriteError = false
  private var otherLines: [String] = []
  private var readFailed = false
  private let file = appGroupData.appendingPathComponent("rime", isDirectory: true)
    .appendingPathComponent(userGlossFile)

  func refresh() {
    guard appGroupAvailable else { return }
    // Only a missing file is an empty table. Any other read error keeps the list as shown
    // and blocks saving, so the next edit cannot replace a table that could not be read.
    var data = Data()
    if FileManager.default.fileExists(atPath: file.path) {
      do {
        data = try Data(contentsOf: file)
      } catch {
        FCITX_ERROR("Failed to read TinyPY personal glosses: \(error)")
        readFailed = true
        return
      }
    }
    readFailed = false
    // Decode leniently: a table copied from elsewhere must not be wiped by the next save.
    let table = UserGlossTable(String(decoding: data, as: UTF8.self))
    if entries != table.entries { entries = table.entries }
    otherLines = table.otherLines
  }

  func save(_ entry: UserGlossEntry, replacing original: UserGlossEntry?, allowed: Bool) -> Bool {
    refresh()
    var updated: [UserGlossEntry] = []
    var placed = false
    for current in entries {
      if let original, current.id == original.id {
        updated.append(entry)
        placed = true
      } else if current.id != entry.id {
        updated.append(current)
      }
    }
    if !placed { updated.insert(entry, at: 0) }
    return write(updated, allowed: allowed)
  }

  func delete(_ removed: [UserGlossEntry], allowed: Bool) {
    refresh()
    let ids = Set(removed.map(\.id))
    write(entries.filter { !ids.contains($0.id) }, allowed: allowed)
  }

  @discardableResult
  private func write(_ updated: [UserGlossEntry], allowed: Bool) -> Bool {
    guard allowed, appGroupAvailable else { return false }
    guard !readFailed else {
      showingWriteError = true
      return false
    }
    let lines = otherLines + updated.map(\.line)
    do {
      if lines.isEmpty {
        if FileManager.default.fileExists(atPath: file.path) {
          try FileManager.default.removeItem(at: file)
        }
      } else {
        try FileManager.default.createDirectory(
          at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data((lines.joined(separator: "\n") + "\n").utf8).write(to: file, options: .atomic)
      }
      entries = updated
      return true
    } catch {
      FCITX_ERROR("Failed to save TinyPY personal glosses: \(error)")
      showingWriteError = true
      return false
    }
  }
}

// Shared by the home screen and the gloss list: why a control that writes the App Group
// is disabled.
struct TinyPYSharedControlNote: View {
  let fullAccess: Bool?
  let canEdit: Bool

  var body: some View {
    if !appGroupAvailable {
      Text("此安装无法与键盘共享数据。")
        .font(.footnote).foregroundStyle(.secondary)
    } else if fullAccess == false {
      Text("开启完全访问后才能改。")
        .font(.footnote).foregroundStyle(.secondary)
    } else if !canEdit {
      Text("确认完全访问后才能改。")
        .font(.footnote).foregroundStyle(.secondary)
    }
  }
}

private struct UserGlossEditRequest: Identifiable {
  let id = UUID()
  let entry: UserGlossEntry?
}

struct UserGlossView: View {
  let canEdit: Bool
  let fullAccess: Bool?
  @StateObject private var model = UserGlossModel()
  @State private var editing: UserGlossEditRequest?

  var body: some View {
    List {
      Section {
        Button {
          editing = UserGlossEditRequest(entry: nil)
        } label: {
          Label("添加一个词", systemImage: "plus")
        }
        .disabled(!canEdit)
        .accessibilityIdentifier("TinyPYUserGloss-Add")
        if !canEdit {
          TinyPYSharedControlNote(fullAccess: fullAccess, canEdit: canEdit)
        }
        if fullAccess == false && appGroupAvailable {
          Text("没开完全访问时，键盘用上次开着时存下的释义。")
            .font(.footnote).foregroundStyle(.secondary)
        }
      } footer: {
        Text("打字时先用这里的释义。选「隐藏释义」，这个词就不显示释义。")
      }
      Section("我的释义") {
        if model.entries.isEmpty {
          Text("还没有自定义释义。")
            .foregroundStyle(.secondary)
            .accessibilityIdentifier("TinyPYUserGloss-Empty")
        } else {
          ForEach(model.entries) { entry in
            Button {
              editing = UserGlossEditRequest(entry: entry)
            } label: {
              UserGlossRow(entry: entry)
            }
            .disabled(!canEdit)
            .accessibilityIdentifier("TinyPYUserGloss-Row-\(entry.word)")
          }
          .onDelete { offsets in
            model.delete(offsets.map { model.entries[$0] }, allowed: canEdit)
          }
          .deleteDisabled(!canEdit)
        }
      }
    }
    .listStyle(.insetGrouped)
    .navigationTitle("自定义释义")
    .navigationBarTitleDisplayMode(.inline)
    .onAppear { model.refresh() }
    .onReceive(
      NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)
    ) { _ in
      model.refresh()
    }
    .sheet(item: $editing) { request in
      UserGlossEditor(original: request.entry, canEdit: canEdit) { entry in
        model.save(entry, replacing: request.entry, allowed: canEdit)
      } onDelete: {
        if let entry = request.entry { model.delete([entry], allowed: canEdit) }
      }
    }
    .alert("未能保存，请重试。", isPresented: $model.showingWriteError) {
      Button("好", role: .cancel) {}
    }
  }
}

private struct UserGlossRow: View {
  let entry: UserGlossEntry

  var body: some View {
    VStack(alignment: .leading, spacing: 2) {
      Text(entry.word).foregroundStyle(.primary)
      Text(entry.hidesGloss ? "隐藏释义" : entry.gloss)
        .font(.footnote)
        .foregroundStyle(.secondary)
      if entry.reading != "*" {
        Text("只用于读音 \(entry.reading.replacingOccurrences(of: "_", with: " "))")
          .font(.footnote)
          .foregroundStyle(.secondary)
      }
    }
    .accessibilityElement(children: .combine)
  }
}

private struct UserGlossEditor: View {
  let original: UserGlossEntry?
  let canEdit: Bool
  let onSave: (UserGlossEntry) -> Bool
  let onDelete: () -> Void
  @Environment(\.dismiss) private var dismiss
  @State private var word: String
  @State private var gloss: String
  @State private var hidden: Bool

  init(
    original: UserGlossEntry?,
    canEdit: Bool,
    onSave: @escaping (UserGlossEntry) -> Bool,
    onDelete: @escaping () -> Void
  ) {
    self.original = original
    self.canEdit = canEdit
    self.onSave = onSave
    self.onDelete = onDelete
    _word = State(initialValue: original?.word ?? "")
    _hidden = State(initialValue: original?.hidesGloss ?? false)
    _gloss = State(initialValue: original.map { $0.hidesGloss ? "" : $0.gloss } ?? "")
  }

  private var draft: UserGlossEntry? {
    let cleanWord = UserGlossEntry.clean(word)
    let cleanGloss = hidden ? "-" : UserGlossEntry.clean(gloss)
    guard !cleanWord.isEmpty, !cleanWord.hasPrefix("#"), !cleanGloss.isEmpty else { return nil }
    let english = UserGlossEntry.isEnglishWord(cleanWord)
    // An entry from a copied Windows table may name one reading; keep it while the word
    // stays the same.
    let reading = !english && cleanWord == original?.word ? original?.reading ?? "*" : "*"
    return UserGlossEntry(word: cleanWord, reading: reading, gloss: cleanGloss, english: english)
  }

  var body: some View {
    NavigationStack {
      Form {
        Section {
          TextField("词，如 苹果 或 apple", text: $word)
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .accessibilityIdentifier("TinyPYUserGloss-Word")
          Toggle("隐藏释义", isOn: $hidden)
            .accessibilityIdentifier("TinyPYUserGloss-Hide")
          if !hidden {
            TextField("释义，如 my apple", text: $gloss)
              .textInputAutocapitalization(.never)
              .autocorrectionDisabled()
              .accessibilityIdentifier("TinyPYUserGloss-Gloss")
          }
        } footer: {
          Text("中文词写英文释义，英文词写中文释义。显示词性时可以写成「n. apple」。")
        }
        if let original, original.reading != "*" {
          Section {
            Text("只用于读音 \(original.reading.replacingOccurrences(of: "_", with: " "))")
              .foregroundStyle(.secondary)
          }
        }
        if original != nil {
          Section {
            Button("删除", role: .destructive) {
              onDelete()
              dismiss()
            }
            .disabled(!canEdit)
            .accessibilityIdentifier("TinyPYUserGloss-Delete")
          }
        }
      }
      .navigationTitle(original == nil ? "添加释义" : "修改释义")
      .navigationBarTitleDisplayMode(.inline)
      .toolbar {
        ToolbarItem(placement: .cancellationAction) {
          Button("取消") { dismiss() }
            .accessibilityIdentifier("TinyPYUserGloss-Cancel")
        }
        ToolbarItem(placement: .confirmationAction) {
          Button("保存") {
            if let draft, onSave(draft) { dismiss() }
          }
          .disabled(!canEdit || draft == nil)
          .accessibilityIdentifier("TinyPYUserGloss-Save")
        }
      }
    }
  }
}
