import Darwin
import SwiftUI
import SwiftUtil
import UIKit
import UniformTypeIdentifiers

// Shared by the home screen and the gloss list: why a control that writes the App Group
// is disabled.

@MainActor
private final class UserGlossModel: ObservableObject {
  enum StoreError: Error, Equatable {
    case readFailed
    case writeFailed
    case importLimit

    var message: String {
      switch self {
      case .readFailed: "读不到释义表，稍后再试"
      case .writeFailed: "没存好，再试一次"
      case .importLimit: "释义表最多 5,000 条、256 KiB。这次没有保存。"
      }
    }
  }

  @Published private(set) var entries: [UserGlossEntry] = []
  @Published private(set) var storeError: StoreError?
  @Published private(set) var storedLimitExceeded = false
  @Published private(set) var importMessage: String?
  @Published private(set) var inboxCount: Int?
  @Published private(set) var inboxRenameFailed = false
  private let inbox = documents.appendingPathComponent(userGlossFile)

  func refresh() {
    refreshInbox()
    guard appGroupAvailable else { return }
    do {
      let table = try Self.coordinated(appGroup, writing: false) { root in
        try self.readTable(at: self.tableURL(in: root))
      }
      if entries != table.entries { entries = table.entries }
      storedLimitExceeded =
        table.entries.count > UserGlossTable.maxEntries
        || table.sourceByteCount > UserGlossTable.maxBytes
      storeError = nil
    } catch {
      FCITX_ERROR("Failed to read TinyPY personal glosses: \(error)")
      storeError = .readFailed
    }
  }

  func save(_ entry: UserGlossEntry, replacing original: UserGlossEntry?, allowed: Bool) -> Bool {
    guard allowed, appGroupAvailable else { return false }
    return update { table in
      let originalID = original?.id
      let newID = entry.id
      var updated: [UserGlossEntry] = []
      var placed = false
      for current in table.entries {
        if current.id == originalID {
          updated.append(entry)
          placed = true
        } else if current.id != newID {
          updated.append(current)
        }
      }
      if !placed { updated.insert(entry, at: 0) }
      table.entries = updated
      return true
    } ?? false
  }

  @discardableResult
  func delete(_ removed: [UserGlossEntry], allowed: Bool) -> Bool {
    guard allowed, appGroupAvailable else { return false }
    let ids = Set(removed.map(\.id))
    return update(enforcingLimit: false) { table in
      table.entries.removeAll { ids.contains($0.id) }
      return true
    } ?? false
  }

  func importFile(_ result: Result<URL, Error>, allowed: Bool) async {
    guard allowed, appGroupAvailable, !Task.isCancelled else { return }
    do {
      let url = try result.get()
      if url.standardizedFileURL == inbox.standardizedFileURL {
        importInbox(allowed: allowed)
        return
      }
      clearImportMessage()
      // An iCloud or other File Provider read can wait for a download.
      let source = try await Task.detached(priority: .userInitiated) {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        return try Self.coordinated(url, writing: false) { try Self.readImport(at: $0) }
      }.value
      guard !Task.isCancelled else { return }
      merge(source)
    } catch let error as CocoaError where error.code == .userCancelled {
      return
    } catch {
      if !Task.isCancelled { importReadFailed(error) }
    }
  }

  func importInbox(allowed: Bool) {
    guard allowed, appGroupAvailable else { return }
    clearImportMessage()
    let coordinator = NSFileCoordinator(filePresenter: nil)
    do {
      try Self.coordinated(inbox, writing: true, coordinator: coordinator) { url in
        guard self.merge(try Self.readImport(at: url)) else { return }
        let archive = url.deletingLastPathComponent()
          .appendingPathComponent("user_english_gloss.imported.tsv")
        // Replace an earlier archive atomically. The inbox stays put if renaming fails.
        coordinator.item(at: url, willMoveTo: archive)
        if Darwin.rename(url.path, archive.path) != 0 {
          FCITX_ERROR("Failed to rename TinyPY gloss import: errno \(errno)")
          self.inboxRenameFailed = true
        } else {
          coordinator.item(at: url, didMoveTo: archive)
        }
      }
    } catch {
      importReadFailed(error)
    }
    refreshInbox()
  }

  private func refreshInbox() {
    do {
      inboxCount = try Self.readImport(at: inbox).entries.count
    } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
      inboxCount = nil
    } catch {
      inboxCount = nil
      importReadFailed(error)
    }
  }

  private func clearImportMessage() {
    importMessage = nil
    inboxRenameFailed = false
  }

  private func importReadFailed(_ error: Error) {
    FCITX_ERROR("Failed to open TinyPY gloss import: \(error)")
    importMessage = "读不到导入文件，稍后再试"
  }

  nonisolated private static func readImport(at url: URL) throws -> UserGlossTable {
    let data = try Data(contentsOf: url, options: .mappedIfSafe)
    return UserGlossTable(data, preservingOtherLines: false)
  }

  @discardableResult
  private func merge(_ source: UserGlossTable) -> Bool {
    let result: UserGlossImportResult
    if source.entries.isEmpty {
      result = UserGlossImportResult(imported: 0, replaced: 0, skipped: source.skipped)
    } else {
      guard let merged = update(change: { $0.merge(source) }) else { return false }
      result = merged
    }
    importMessage = "导入 \(result.imported) 条，替换 \(result.replaced) 条，跳过 \(result.skipped) 行"
    return true
  }

  private func tableURL(in root: URL) -> URL {
    root.appendingPathComponent("data/rime", isDirectory: true)
      .appendingPathComponent(userGlossFile)
  }

  private func readTable(at file: URL) throws -> UserGlossTable {
    do {
      return try UserGlossTable.readStored(at: file)
    } catch {
      FCITX_ERROR("Failed to read TinyPY personal glosses: \(error)")
      throw StoreError.readFailed
    }
  }

  private func update<T>(
    enforcingLimit: Bool = true, change: @escaping (inout UserGlossTable) -> T
  ) -> T? {
    do {
      // Data Manager and keyboard migration coordinate on the App Group root as well.
      let (updated, byteCount, value) = try Self.coordinated(appGroup, writing: true) { root in
        let file = self.tableURL(in: root)
        var table = try self.readTable(at: file)
        let value = change(&table)
        let data: Data
        if enforcingLimit {
          guard let accepted = table.dataForImport else { throw StoreError.importLimit }
          data = accepted
        } else {
          data = table.data
        }
        if data.isEmpty {
          do {
            try FileManager.default.removeItem(at: file)
          } catch let error as CocoaError
            where error.code == .fileNoSuchFile || error.code == .fileReadNoSuchFile
          {
            // The table has never been written.
          }
        } else {
          try FileManager.default.createDirectory(
            at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
          try data.write(to: file, options: .atomic)
        }
        return (table.entries, data.count, value)
      }
      entries = updated
      storedLimitExceeded =
        updated.count > UserGlossTable.maxEntries || byteCount > UserGlossTable.maxBytes
      storeError = nil
      return value
    } catch let error as StoreError {
      storeError = error
    } catch {
      FCITX_ERROR("Failed to save TinyPY personal glosses: \(error)")
      storeError = .writeFailed
    }
    return nil
  }

  nonisolated private static func coordinated<T>(
    _ url: URL,
    writing: Bool,
    coordinator: NSFileCoordinator = NSFileCoordinator(filePresenter: nil),
    _ access: @escaping (URL) throws -> T
  ) throws -> T {
    var error: NSError?
    var result: Result<T, Error>?
    let accessor: (URL) -> Void = { url in result = Result { try access(url) } }
    if writing {
      coordinator.coordinate(writingItemAt: url, options: [], error: &error, byAccessor: accessor)
    } else {
      coordinator.coordinate(readingItemAt: url, options: [], error: &error, byAccessor: accessor)
    }
    if let error { throw error }
    guard let result else { throw CocoaError(.fileReadUnknown) }
    return try result.get()
  }
}
struct TinyPYSharedControlNote: View {
  let fullAccess: Bool?
  let canEdit: Bool

  var body: some View {
    if !appGroupAvailable {
      Text("这个版本里，应用和键盘各存各的数据。")
        .font(.footnote).foregroundStyle(.secondary)
    } else if fullAccess == false {
      Text("开启完全访问后才能改。")
        .font(.footnote).foregroundStyle(.secondary)
    } else if !canEdit {
      Text("先检查完全访问，确认开了再改。")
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
  @State private var showingImporter = false
  @State private var importTask: Task<Void, Never>?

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
        Button {
          showingImporter = true
        } label: {
          Label("从文件导入", systemImage: "square.and.arrow.down")
        }
        .disabled(!canEdit || importTask != nil)
        .accessibilityIdentifier("TinyPYGlossImportFile")
        if let count = model.inboxCount {
          Button {
            model.importInbox(allowed: canEdit)
          } label: {
            HStack {
              Text("发现 user_english_gloss.tsv（\(count) 条）").foregroundStyle(.primary)
              Spacer()
              Text("导入")
            }
          }
          .disabled(!canEdit || importTask != nil)
          .accessibilityIdentifier("TinyPYGlossImportInbox")
        }
        if let message = model.importMessage {
          Text(message)
            .font(.footnote).foregroundStyle(.secondary)
            .accessibilityIdentifier("TinyPYGlossImportResult")
        }
        if model.inboxRenameFailed {
          Text("释义已导入，文件没改名").font(.footnote).foregroundStyle(.secondary)
        }
        if let error = model.storeError {
          Text(error.message).font(.footnote).foregroundStyle(.secondary)
        }
        if model.storedLimitExceeded {
          Text("这份表超过上限，键盘暂时只用内置释义。删到 5,000 条、256 KiB 以内就能再用。")
            .font(.footnote).foregroundStyle(.secondary)
        }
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
      if model.storeError != .readFailed || !model.entries.isEmpty {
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
    .onChange(of: canEdit) { allowed in
      if !allowed { importTask?.cancel() }
    }
    .onDisappear { importTask?.cancel() }
    .fileImporter(
      isPresented: $showingImporter,
      allowedContentTypes: [.tabSeparatedText, .plainText, .data]
    ) { result in
      importTask = Task { @MainActor in
        defer { importTask = nil }
        await model.importFile(result, allowed: canEdit)
      }
    }
    .sheet(item: $editing) { request in
      UserGlossEditor(original: request.entry, canEdit: canEdit, model: model)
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
  @ObservedObject var model: UserGlossModel
  @Environment(\.dismiss) private var dismiss
  @State private var word: String
  @State private var gloss: String
  @State private var hidden: Bool
  @State private var reading: String
  @State private var invalidReading = false

  init(
    original: UserGlossEntry?,
    canEdit: Bool,
    model: UserGlossModel
  ) {
    self.original = original
    self.canEdit = canEdit
    self.model = model
    _word = State(initialValue: original?.word ?? "")
    _hidden = State(initialValue: original?.hidesGloss ?? false)
    _gloss = State(initialValue: original.map { $0.hidesGloss ? "" : $0.gloss } ?? "")
    let originalReading = original?.reading ?? "*"
    _reading = State(
      initialValue: originalReading == "*"
        ? ""
        : originalReading.replacingOccurrences(
          of: "_", with: " "))
  }

  private var cleanWord: String { UserGlossEntry.clean(word) }
  private var isEnglish: Bool { UserGlossEntry.isEnglishWord(cleanWord) }

  private var draft: UserGlossEntry? {
    let cleanGloss = hidden ? "-" : UserGlossEntry.clean(gloss)
    guard !cleanWord.isEmpty, !cleanWord.hasPrefix("#"), !cleanGloss.isEmpty else { return nil }
    return UserGlossEntry(word: cleanWord, reading: "*", gloss: cleanGloss, english: isEnglish)
  }

  private func save() {
    guard var entry = draft else { return }
    if !entry.english {
      guard let key = UserGlossTable.editorReading(reading) else {
        invalidReading = true
        return
      }
      entry.reading = key
    }
    if model.save(entry, replacing: original, allowed: canEdit) { dismiss() }
  }

  var body: some View {
    NavigationStack {
      Form {
        Section {
          TextField("词，如 苹果 或 apple", text: $word)
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .accessibilityIdentifier("TinyPYUserGloss-Word")
          if !cleanWord.isEmpty, !isEnglish {
            VStack(alignment: .leading, spacing: 4) {
              Text("读音（可不填）").font(.footnote).foregroundStyle(.secondary)
                .accessibilityHidden(true)
              TextField("读音（可不填）", text: $reading, prompt: Text("如 xing 或 chong qing"))
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .accessibilityIdentifier("TinyPYGlossReading")
                .onChange(of: reading) { _ in invalidReading = false }
            }
            if invalidReading {
              Text("请填不带声调的拼音").font(.footnote).foregroundStyle(.secondary)
            }
          }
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
        if let error = model.storeError, error != .importLimit {
          Section {
            Text(error.message).font(.footnote).foregroundStyle(.secondary)
          }
        }
        if let original {
          Section {
            Button("删除", role: .destructive) {
              if model.delete([original], allowed: canEdit) { dismiss() }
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
          Button("保存", action: save)
            .disabled(!canEdit || draft == nil)
            .accessibilityIdentifier("TinyPYUserGloss-Save")
        }
      }
    }
  }
}
