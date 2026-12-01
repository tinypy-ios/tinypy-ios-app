import CryptoKit
import Foundation
import SwiftUtil

@_silgen_name("tinypy_rime_merge_user_data")
private func tinypyRimeMergeUserData(
  _ sharedDataDir: UnsafePointer<CChar>,
  _ sourceUserDataDir: UnsafePointer<CChar>,
  _ destinationUserDataDir: UnsafePointer<CChar>,
  _ workDir: UnsafePointer<CChar>
) -> Bool

struct RimeDataMigration {
  let privateRime: URL
  let groupRime: URL
  let sharedData: URL

  private let files = FileManager.default
  private let blacklist = "deleted_phrases.tsv"
  private let events = ".tinypy-blacklist-events.tsv"
  private let userdb = "rime_ice.userdb"
  private var snapshot: URL { privateRime.appendingPathComponent(".tinypy-blacklist-sync") }
  private var baseline: URL {
    privateRime.appendingPathComponent(".tinypy-blacklist-baseline.tsv")
  }
  private var userdbSnapshot: URL {
    privateRime.appendingPathComponent(".tinypy-userdb-sync")
  }
  var hasSharedSnapshot: Bool { files.fileExists(atPath: snapshot.path) }

  func migrateToGroup() throws {
    try files.createDirectory(at: groupRime, withIntermediateDirectories: true)
    try migrateUserDatabaseToGroup()
    try migrateBlacklistToGroup()
    FCITX_INFO("Checked TinyPY RIME data migration to App Group")
  }

  func migrateToPrivate() throws {
    try files.createDirectory(at: privateRime, withIntermediateDirectories: true)
    try migrateUserDatabaseToPrivate()
    try synchronizeBlacklistToPrivate()
  }

  func mirrorFromGroup(preservingPrivateEdits: Bool) throws {
    let privateFile = privateRime.appendingPathComponent(blacklist)
    var privateChanged = false
    if preservingPrivateEdits {
      privateChanged = try readIfPresent(privateFile) != readIfPresent(baseline)
    }
    let groupFile = groupRime.appendingPathComponent(blacklist)
    if !privateChanged, let groupData = try readIfPresent(groupFile) {
      try storePrivateSnapshot(groupData)
      try groupData.write(to: baseline, options: .atomic)
      try compactEvents(at: privateRime, baseline: groupData)
    }
  }

  private func migrateBlacklistToGroup() throws {
    let groupFile = groupRime.appendingPathComponent(blacklist)
    let groupData = try readIfPresent(groupFile)
    let privateData = try readIfPresent(privateRime.appendingPathComponent(blacklist))
    let merged = try mergeBlacklist(
      group: groupData,
      local: privateData,
      baseline: try readBaseline(),
      groupEvents: try readEvents(at: groupRime),
      privateEvents: try readEvents(at: privateRime))
    if merged != groupData {
      try merged.write(to: groupFile, options: .atomic)
    }
    try finishBlacklistSync(merged)
  }

  // Without Full Access the keyboard may at most read the App Group, so this path never
  // writes there. It folds the group's state into the private copy and keeps the baseline
  // and both event logs untouched: migrateToGroup merges them when Full Access returns.
  private func synchronizeBlacklistToPrivate() throws {
    let privateFile = privateRime.appendingPathComponent(blacklist)
    let privateData = try readIfPresent(privateFile)
    let groupData: Data?
    let groupEvents: [Event]
    do {
      groupData = try readIfPresent(groupRime.appendingPathComponent(blacklist))
      groupEvents = try readEvents(at: groupRime)
    } catch {
      FCITX_INFO("App Group not readable without Full Access; keeping private blacklist")
      return
    }
    let merged = try mergeBlacklist(
      group: groupData,
      local: privateData,
      baseline: try readBaseline(),
      groupEvents: groupEvents,
      privateEvents: try readEvents(at: privateRime))
    if merged != privateData {
      try merged.write(to: privateFile, options: .atomic)
    }
  }

  private func finishBlacklistSync(_ data: Data) throws {
    try storePrivateSnapshot(data)
    try data.write(to: baseline, options: .atomic)
    try compactEvents(at: groupRime, baseline: data)
    try compactEvents(at: privateRime, baseline: data)
  }

  private func migrateUserDatabaseToGroup() throws {
    let privateStore = privateRime.appendingPathComponent(userdb)
    let groupStore = groupRime.appendingPathComponent(userdb)
    let privateExists = files.fileExists(atPath: privateStore.path)
    let groupExists = files.fileExists(atPath: groupStore.path)
    if privateExists && !groupExists {
      try replaceStore(from: privateStore, to: groupStore)
    } else if privateExists && groupExists {
      try mergeUserDatabases(
        source: privateStore, destination: groupStore, mirrorSource: true)
    }
    if files.fileExists(atPath: groupStore.path) {
      try replaceStore(from: groupStore, to: privateStore)
      try storeDigest(privateStore).write(to: userdbSnapshot, options: .atomic)
    }
  }

  // Read-only on the App Group (see synchronizeBlacklistToPrivate): seed a missing private
  // store from the group; otherwise private learning continues and is reconciled by
  // migrateUserDatabaseToGroup when Full Access returns.
  private func migrateUserDatabaseToPrivate() throws {
    let privateStore = privateRime.appendingPathComponent(userdb)
    let groupStore = groupRime.appendingPathComponent(userdb)
    let privateExists = files.fileExists(atPath: privateStore.path)
    let groupExists = files.isReadableFile(atPath: groupStore.path)
    if !privateExists && groupExists {
      try replaceStore(from: groupStore, to: privateStore)
      try storeDigest(privateStore).write(to: userdbSnapshot, options: .atomic)
    } else if privateExists && groupExists {
      try mergeUserDatabases(
        source: groupStore, destination: privateStore, mirrorSource: false)
      try storeDigest(privateStore).write(to: userdbSnapshot, options: .atomic)
    }
  }

  private func mergeUserDatabases(
    source: URL, destination: URL, mirrorSource: Bool
  ) throws {
    let sourceInfo = try storeInfo(source)
    let destinationInfo = try storeInfo(destination)
    guard sourceInfo.digest != destinationInfo.digest else { return }

    let sourceBackup = try copyStoreAside(source)
    let destinationBackup = try copyStoreAside(destination)
    let workDir = privateRime.appendingPathComponent(".tinypy-userdb-merge")
    let merged = sharedData.path.withCString { sharedPath in
      source.path.withCString { sourcePath in
        destination.path.withCString { destinationPath in
          workDir.path.withCString { workPath in
            tinypyRimeMergeUserData(
              sharedPath, sourcePath, destinationPath, workPath)
          }
        }
      }
    }
    guard merged else {
      try? restoreStore(from: sourceBackup, to: source)
      try? restoreStore(from: destinationBackup, to: destination)
      FCITX_ERROR("librime userdb merge failed; original stores were restored")
      throw CocoaError(.fileReadCorruptFile)
    }
    do {
      if mirrorSource {
        try replaceStore(from: destination, to: source)
      }
    } catch {
      try? restoreStore(from: sourceBackup, to: source)
      try? restoreStore(from: destinationBackup, to: destination)
      FCITX_ERROR("Could not finish librime userdb merge; original stores were restored")
      throw error
    }
  }

  private func replaceStore(from source: URL, to destination: URL) throws {
    try files.createDirectory(
      at: destination.deletingLastPathComponent(), withIntermediateDirectories: true)
    let staged = destination.deletingLastPathComponent()
      .appendingPathComponent(".tinypy-store-\(UUID().uuidString)")
    defer { try? files.removeItem(at: staged) }
    try files.copyItem(at: source, to: staged)
    if files.fileExists(atPath: destination.path) {
      try files.removeItem(at: destination)
    }
    try files.moveItem(at: staged, to: destination)
  }

  private func copyStoreAside(_ store: URL) throws -> URL {
    let stamp = Int(Date().timeIntervalSince1970)
    let name = "\(store.lastPathComponent).backup-\(stamp)-\(UUID().uuidString)"
    let backup = store.deletingLastPathComponent().appendingPathComponent(name)
    try files.copyItem(at: store, to: backup)
    return backup
  }

  private func restoreStore(from backup: URL, to destination: URL) throws {
    if files.fileExists(atPath: destination.path) {
      try files.removeItem(at: destination)
    }
    try files.copyItem(at: backup, to: destination)
  }

  private func storePrivateSnapshot(_ data: Data) throws {
    try files.createDirectory(at: privateRime, withIntermediateDirectories: true)
    let file = privateRime.appendingPathComponent(blacklist)
    if data != (try readIfPresent(file)) {
      try data.write(to: file, options: .atomic)
    }
    let checksum = digest(data)
    if checksum != (try readIfPresent(snapshot)) {
      try checksum.write(to: snapshot, options: .atomic)
    }
  }

  private func readBaseline() throws -> Data? {
    guard let data = try readIfPresent(baseline),
      String(data: data, encoding: .utf8) != nil
    else { return nil }
    return data
  }

  private func compactEvents(at root: URL, baseline: Data) throws {
    let file = root.appendingPathComponent(events)
    guard files.fileExists(atPath: file.path) else { return }
    let rows = try parseRows(baseline)
    let latest = try readEvents(at: root).reduce(into: [String: Event]()) { result, event in
      result[event.key] = event
    }
    let retained = latest.values.filter { event in
      rows[event.key] != event.row
    }.sorted {
      if $0.timestamp != $1.timestamp { return $0.timestamp < $1.timestamp }
      return $0.order < $1.order
    }
    if retained.isEmpty {
      try files.removeItem(at: file)
      return
    }
    let lines = retained.compactMap { event -> String? in
      let fields = event.key.split(separator: "\t", maxSplits: 1)
      guard fields.count == 2 else { return nil }
      let operation = event.row == nil ? "R" : "D"
      let hits: String
      if let row = event.row {
        let rowFields = row.split(separator: "\t", omittingEmptySubsequences: false)
        hits = rowFields.count == 3 ? String(rowFields[2]) : "0"
      } else {
        hits = "0"
      }
      return "\(event.timestamp)\t\(operation)\t\(fields[0])\t\(fields[1])\t\(hits)"
    }
    try Data((lines.joined(separator: "\n") + "\n").utf8).write(to: file, options: .atomic)
  }

  private func digest(_ data: Data) -> Data { Data(SHA256.hash(data: data)) }

  private func storeDigest(_ url: URL) throws -> Data {
    var hash = SHA256()
    guard files.fileExists(atPath: url.path) else { return Data() }
    let values = try url.resourceValues(forKeys: [.isDirectoryKey])
    if values.isDirectory == true {
      let urls =
        files.enumerator(at: url, includingPropertiesForKeys: [.isRegularFileKey])?
        .compactMap { $0 as? URL }
        .filter { (try? $0.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true }
        .sorted { $0.path < $1.path } ?? []
      for item in urls {
        hash.update(data: Data(item.path.replacingOccurrences(of: url.path, with: "").utf8))
        hash.update(data: try Data(contentsOf: item))
      }
    } else {
      hash.update(data: try Data(contentsOf: url))
    }
    return Data(hash.finalize())
  }

  private func storeInfo(_ url: URL) throws -> (bytes: Int64, modified: Date, digest: Data) {
    var bytes: Int64 = 0
    var modified = Date.distantPast
    let values = try url.resourceValues(forKeys: [
      .isDirectoryKey, .fileSizeKey, .contentModificationDateKey,
    ])
    if values.isDirectory == true {
      let urls =
        files.enumerator(
          at: url,
          includingPropertiesForKeys: [
            .isRegularFileKey, .fileSizeKey, .contentModificationDateKey,
          ])?.compactMap { $0 as? URL } ?? []
      for item in urls {
        let itemValues = try item.resourceValues(forKeys: [
          .isRegularFileKey, .fileSizeKey, .contentModificationDateKey,
        ])
        if itemValues.isRegularFile == true {
          bytes += Int64(itemValues.fileSize ?? 0)
          modified = max(modified, itemValues.contentModificationDate ?? .distantPast)
        }
      }
    } else {
      bytes = Int64(values.fileSize ?? 0)
      modified = values.contentModificationDate ?? .distantPast
    }
    return (bytes, modified, try storeDigest(url))
  }

  private struct Event {
    let timestamp: Int64
    let order: Int
    let sourceDate: Date
    let key: String
    let row: String?
  }

  private func readEvents(at root: URL) throws -> [Event] {
    let file = root.appendingPathComponent(events)
    guard let data = try readIfPresent(file), let text = String(data: data, encoding: .utf8)
    else { return [] }
    let sourceDate =
      try file.resourceValues(forKeys: [.contentModificationDateKey])
      .contentModificationDate ?? .distantPast
    return text.split(whereSeparator: \.isNewline).enumerated().compactMap { index, line in
      let fields = line.split(separator: "\t", omittingEmptySubsequences: false)
      guard fields.count >= 5, let timestamp = Int64(fields[0]),
        fields[1] == "D" || fields[1] == "R", !fields[2].isEmpty, !fields[3].isEmpty
      else { return nil }
      let code = normalizeCode(String(fields[2]))
      let word = String(fields[3])
      guard !code.isEmpty else { return nil }
      let key = code + "\t" + word
      if fields[1] == "R" {
        return Event(
          timestamp: timestamp, order: index, sourceDate: sourceDate, key: key, row: nil)
      }
      let hits = Int(fields[4]) ?? 0
      let row = hits > 0 ? "\(code)\t\(word)\t\(hits)" : "\(code)\t\(word)"
      return Event(timestamp: timestamp, order: index, sourceDate: sourceDate, key: key, row: row)
    }
  }

  private func mergeBlacklist(
    group: Data?,
    local: Data?,
    baseline: Data?,
    groupEvents: [Event],
    privateEvents: [Event]
  ) throws -> Data {
    let groupRows = try parseRows(group)
    let privateRows = try parseRows(local)
    let baselineRows = try parseRows(baseline)
    let events = (groupEvents + privateEvents).sorted {
      if $0.timestamp != $1.timestamp { return $0.timestamp < $1.timestamp }
      if $0.sourceDate != $1.sourceDate { return $0.sourceDate < $1.sourceDate }
      return $0.order < $1.order
    }
    var latest = [String: String?]()
    for event in events { latest[event.key] = event.row }

    if baseline == nil {
      var merged = groupRows
      for (key, row) in privateRows { merged[key] = merged[key] ?? row }
      for (key, row) in latest {
        if let row { merged[key] = row } else { merged.removeValue(forKey: key) }
      }
      return rowsData(merged)
    }

    var keys = Set(baselineRows.keys)
    keys.formUnion(groupRows.keys)
    keys.formUnion(privateRows.keys)
    keys.formUnion(latest.keys)
    var merged = [String: String]()
    for key in keys.sorted() {
      if let decision = latest[key] {
        if let row = decision { merged[key] = row }
        continue
      }
      let base = baselineRows[key]
      let groupRow = groupRows[key]
      let privateRow = privateRows[key]
      if groupRow == privateRow {
        if let row = groupRow { merged[key] = row }
      } else if groupRow == base {
        if let row = privateRow { merged[key] = row }
      } else if privateRow == base {
        if let row = groupRow { merged[key] = row }
      } else if let row = groupRow ?? privateRow {
        merged[key] = row
      }
    }
    return rowsData(merged)
  }

  private func rowsData(_ rows: [String: String]) -> Data {
    let lines = ["# RimeInput-DeletedPhrases-v1"] + rows.values.sorted()
    return Data((lines.joined(separator: "\n") + "\n").utf8)
  }

  private func parseRows(_ data: Data?) throws -> [String: String] {
    guard let data else { return [:] }
    guard let text = String(data: data, encoding: .utf8) else {
      throw CocoaError(.fileReadInapplicableStringEncoding)
    }
    var rows = [String: String]()
    for line in text.split(whereSeparator: \.isNewline) where !line.hasPrefix("#") {
      let fields = line.split(separator: "\t", omittingEmptySubsequences: false)
      guard (2...3).contains(fields.count), !fields[0].isEmpty, !fields[1].isEmpty else {
        continue
      }
      let code = normalizeCode(String(fields[0]))
      guard !code.isEmpty else { continue }
      let hits = fields.count == 3 ? (Int(fields[2]) ?? 0) : 0
      let word = String(fields[1])
      let key = code + "\t" + word
      rows[key] = hits > 0 ? "\(code)\t\(word)\t\(hits)" : "\(code)\t\(word)"
    }
    return rows
  }

  private func normalizeCode(_ code: String) -> String {
    code.lowercased().filter { $0 >= "a" && $0 <= "z" }
  }

  private func readIfPresent(_ url: URL) throws -> Data? {
    do {
      return try Data(contentsOf: url)
    } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
      return nil
    }
  }
}
