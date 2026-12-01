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
    let decisions = try latestEvents(readEvents(at: groupRime) + readEvents(at: privateRime))
    let merged = try mergeBlacklist(
      group: groupData,
      local: privateData,
      baseline: try readBaseline(),
      decisions: decisions)
    if merged != groupData {
      try merged.write(to: groupFile, options: .atomic)
    }
    try finishBlacklistSync(merged, decisions: decisions)
  }

  // Without Full Access the keyboard may at most read the App Group, so this path never
  // writes there. It folds the group's state into the private copy and keeps the baseline
  // and the group event log untouched: migrateToGroup merges again when Full Access returns.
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
    let decisions = try latestEvents(groupEvents + readEvents(at: privateRime))
    let merged = try mergeBlacklist(
      group: groupData,
      local: privateData,
      baseline: try readBaseline(),
      decisions: decisions)
    if merged != privateData {
      try merged.write(to: privateFile, options: .atomic)
    }
    try compactEvents(at: privateRime, decisions: decisions)
  }

  private func finishBlacklistSync(_ data: Data, decisions: [String: Event]) throws {
    try storePrivateSnapshot(data)
    try data.write(to: baseline, options: .atomic)
    try compactEvents(at: groupRime, decisions: decisions)
    try compactEvents(at: privateRime, decisions: decisions)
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

  private func compactEvents(at root: URL, baseline _: Data) throws {
    try compactEvents(at: root, decisions: latestEvents(readEvents(at: groupRime)))
  }

  private func compactEvents(at root: URL, decisions: [String: Event]) throws {
    let file = root.appendingPathComponent(events)
    let previous = try readIfPresent(file)
    if decisions.isEmpty {
      if previous != nil { try files.removeItem(at: file) }
      return
    }
    let lines = decisions.values.sorted { $0.key < $1.key }.map { event in
      let operation = event.restored ? "R" : "D"
      let identity = event.decision.map { "\t\($0)" } ?? ""
      return "\(event.timestamp)\t\(operation)\t\(event.key)\t\(event.hits)\(identity)"
    }
    let data = Data((lines.joined(separator: "\n") + "\n").utf8)
    if data != previous { try data.write(to: file, options: .atomic) }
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
    let key: String
    let hits: Int
    let restored: Bool
    let decision: Int64?

    private var clock: Int64 { decision ?? timestamp * 1_000_000 }

    func preferred(over other: Event) -> Bool {
      if clock != other.clock { return clock > other.clock }
      if decision == nil && other.decision == nil { return order >= other.order }
      if restored != other.restored { return restored }
      if hits != other.hits { return hits > other.hits }
      if (decision != nil) != (other.decision != nil) { return decision != nil }
      return timestamp >= other.timestamp
    }
  }

  private func readEvents(at root: URL) throws -> [Event] {
    let file = root.appendingPathComponent(events)
    guard let data = try readIfPresent(file), let text = String(data: data, encoding: .utf8)
    else { return [] }
    return text.split(whereSeparator: \.isNewline).enumerated().compactMap { index, line in
      let fields = line.split(separator: "\t", omittingEmptySubsequences: false)
      guard (5...6).contains(fields.count), let timestamp = Int64(fields[0]),
        (0...(Int64.max / 1_000_000)).contains(timestamp),
        fields[1] == "D" || fields[1] == "R", !fields[2].isEmpty, !fields[3].isEmpty,
        let hits = Int(fields[4]), hits >= 0
      else { return nil }
      let code = normalizeCode(String(fields[2]))
      guard !code.isEmpty else { return nil }
      let decision = fields.count == 6 ? Int64(fields[5]) : nil
      if fields.count == 6, (decision ?? -1) < 0 { return nil }
      return Event(
        timestamp: timestamp, order: index, key: "\(code)\t\(fields[3])",
        hits: hits, restored: fields[1] == "R", decision: decision)
    }
  }

  private func latestEvents(_ events: [Event]) -> [String: Event] {
    events.reduce(into: [:]) { latest, event in
      if let existing = latest[event.key], !event.preferred(over: existing) { return }
      latest[event.key] = event
    }
  }

  private func mergeBlacklist(
    group: Data?,
    local: Data?,
    baseline: Data?,
    decisions: [String: Event]
  ) throws -> Data {
    let groupRows = try parseRows(group)
    let privateRows = try parseRows(local)
    let baselineRows = try parseRows(baseline)
    var keys = Set(groupRows.keys)
    keys.formUnion(privateRows.keys)
    keys.formUnion(decisions.keys)
    var merged = [String: Int]()
    for key in keys {
      let groupHits = groupRows[key]
      let privateHits = privateRows[key]
      if let event = decisions[key] {
        if !event.restored {
          merged[key] =
            event.decision == nil || event.decision == 0
            ? max(event.hits, groupHits ?? 0, privateHits ?? 0) : event.hits
        }
        continue
      }
      let base = baselineRows[key]
      if let groupHits, let privateHits {
        merged[key] = max(groupHits, privateHits)
      } else if baseline == nil {
        merged[key] = groupHits ?? privateHits
      } else if groupHits == base {
        merged[key] = privateHits
      } else if privateHits == base {
        merged[key] = groupHits
      } else {
        merged[key] = groupHits ?? privateHits
      }
    }
    return rowsData(merged)
  }

  private func rowsData(_ rows: [String: Int]) -> Data {
    let lines =
      ["# RimeInput-DeletedPhrases-v1"]
      + rows.keys.sorted().map { key in
        let hits = rows[key, default: 0]
        return hits > 0 ? "\(key)\t\(hits)" : key
      }
    return Data((lines.joined(separator: "\n") + "\n").utf8)
  }

  private func parseRows(_ data: Data?) throws -> [String: Int] {
    guard let data else { return [:] }
    guard let text = String(data: data, encoding: .utf8) else {
      throw CocoaError(.fileReadInapplicableStringEncoding)
    }
    var rows = [String: Int]()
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
      rows[key] = max(rows[key, default: 0], hits)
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
