import CryptoKit
import Darwin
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
  private let transactionMarker = "ready"
  private let failureMarker = ".tinypy-migration-failure.json"
  private var snapshot: URL { privateRime.appendingPathComponent(".tinypy-blacklist-sync") }
  private var baseline: URL {
    privateRime.appendingPathComponent(".tinypy-blacklist-baseline.tsv")
  }
  var hasSharedSnapshot: Bool { files.fileExists(atPath: snapshot.path) }

  func migrateToGroup() throws {
    try withDataLock(writing: true) { [self] in
      try reconcile(mode: "group") {
        try recoverReplacement(at: groupRime)
        try recoverReplacement(at: privateRime)
        try migrateUserDatabaseToGroup()
      } blacklistWork: {
        try files.createDirectory(at: groupRime, withIntermediateDirectories: true)
        try migrateBlacklistToGroup()
      }
      FCITX_INFO("Checked TinyPY RIME data migration to App Group")
    }
  }

  func migrateToPrivate(readGroup: Bool) throws {
    guard readGroup else {
      try runDictionaryMigration(mode: "private-local") {
        try recoverReplacement(at: privateRime)
      }
      return
    }
    try files.createDirectory(at: privateRime, withIntermediateDirectories: true)
    try withDataLock(writing: false) { [self] in
      try reconcile(mode: "private") {
        try recoverReplacement(at: privateRime)
        try migrateUserDatabaseToPrivate()
      } blacklistWork: {
        try synchronizeBlacklistToPrivate()
      }
    }
  }

  private func reconcile(
    mode: String, dictionaryWork: () throws -> Void, blacklistWork: () throws -> Void
  ) throws {
    let dictionary = Result { try runDictionaryMigration(mode: mode, dictionaryWork) }
    let blacklist = Result { try blacklistWork() }
    try dictionary.get()
    try blacklist.get()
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
    try mergeUserDatabases(sourceRoot: privateRime, destinationRoot: groupRime, mirrorSource: true)
  }

  private func migrateUserDatabaseToPrivate() throws {
    try mergeUserDatabases(
      sourceRoot: groupRime, destinationRoot: privateRime, mirrorSource: false)
  }

  private func mergeUserDatabases(
    sourceRoot: URL, destinationRoot: URL, mirrorSource: Bool
  ) throws {
    let source = sourceRoot.appendingPathComponent(userdb)
    let destination = destinationRoot.appendingPathComponent(userdb)
    let sourceExists = files.fileExists(atPath: source.path)
    let destinationExists = files.fileExists(atPath: destination.path)
    guard sourceExists || (mirrorSource && destinationExists) else { return }
    let workspace = migrationState(at: privateRime).appendingPathComponent("work")
    try removeIfPresent(workspace)
    defer { try? files.removeItem(at: workspace) }
    let stagedSource = workspace.appendingPathComponent("source")
    let stagedDestination = workspace.appendingPathComponent("destination")
    try files.createDirectory(at: stagedSource, withIntermediateDirectories: true)
    try files.createDirectory(at: stagedDestination, withIntermediateDirectories: true)
    let mergedStore = stagedDestination.appendingPathComponent(userdb)
    if sourceExists {
      try files.copyItem(at: source, to: stagedSource.appendingPathComponent(userdb))
    }
    if destinationExists {
      try files.copyItem(at: destination, to: mergedStore)
    }
    let exports = workspace.appendingPathComponent("exports")
    let merged = sharedData.path.withCString { sharedPath in
      stagedSource.path.withCString { sourcePath in
        stagedDestination.path.withCString { destinationPath in
          exports.path.withCString { workPath in
            tinypyRimeMergeUserData(sharedPath, sourcePath, destinationPath, workPath)
          }
        }
      }
    }
    guard merged else { throw CocoaError(.fileReadCorruptFile) }
    if sourceExists {
      try replaceStore(from: mergedStore, at: destinationRoot)
    }
    if mirrorSource {
      try replaceStore(from: mergedStore, at: sourceRoot)
    }
  }

  private func migrationState(at root: URL) -> URL {
    root.deletingLastPathComponent().deletingLastPathComponent()
      .appendingPathComponent(".tinypy-rime-migration")
  }

  private func replaceStore(from source: URL, at root: URL) throws {
    let destination = root.appendingPathComponent(userdb)
    let state = migrationState(at: root)
    let staged = state.appendingPathComponent("incoming")
    let marker = state.appendingPathComponent(transactionMarker)
    try files.createDirectory(at: root, withIntermediateDirectories: true)
    try pruneLegacyBackups(at: root)
    try files.createDirectory(at: state, withIntermediateDirectories: true)
    try files.copyItem(at: source, to: staged)
    let stagedDigest = try storeDigest(staged)
    try stagedDigest.write(to: marker, options: .atomic)
    if files.fileExists(atPath: destination.path) {
      try removeIfPresent(state.appendingPathComponent("previous"))
      try swapStores(staged, destination)
      try copyStoreAside(staged, at: state)
    } else {
      try files.moveItem(at: staged, to: destination)
    }
    try files.removeItem(at: marker)
  }

  private func swapStores(_ staged: URL, _ destination: URL) throws {
    let result = staged.path.withCString { stagedPath in
      destination.path.withCString { destinationPath in
        renamex_np(stagedPath, destinationPath, UInt32(RENAME_SWAP))
      }
    }
    guard result == 0 else { throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO) }
  }

  private func copyStoreAside(_ previous: URL, at state: URL) throws {
    let backup = state.appendingPathComponent("previous")
    try removeIfPresent(backup)
    try files.moveItem(at: previous, to: backup)
  }

  private func restoreStore(from staged: URL, to destination: URL, expected: Data) throws {
    guard try storeDigest(staged) == expected else { throw CocoaError(.fileReadCorruptFile) }
    try files.moveItem(at: staged, to: destination)
    guard try storeDigest(destination) == expected else { throw CocoaError(.fileReadCorruptFile) }
  }

  private func recoverReplacement(at root: URL) throws {
    let state = migrationState(at: root)
    let staged = state.appendingPathComponent("incoming")
    let marker = state.appendingPathComponent(transactionMarker)
    let destination = root.appendingPathComponent(userdb)
    if let expected = try readIfPresent(marker) {
      if files.fileExists(atPath: staged.path) {
        if !files.fileExists(atPath: destination.path) {
          try restoreStore(from: staged, to: destination, expected: expected)
        } else if try storeDigest(staged) == expected {
          try files.removeItem(at: staged)
        } else {
          try copyStoreAside(staged, at: state)
        }
      } else if !files.fileExists(atPath: destination.path) {
        throw CocoaError(.fileNoSuchFile)
      }
      try files.removeItem(at: marker)
    } else {
      try removeIfPresent(staged)
    }
  }

  private func removeIfPresent(_ url: URL) throws {
    do {
      try files.removeItem(at: url)
    } catch let error as CocoaError
      where error.code == .fileNoSuchFile || error.code == .fileReadNoSuchFile
    {
      return
    }
  }

  private func pruneLegacyBackups(at root: URL) throws {
    let backups = try files.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)
      .filter { $0.lastPathComponent.hasPrefix("\(userdb).backup-") }
      .sorted { $0.lastPathComponent > $1.lastPathComponent }
    for backup in backups.dropFirst() {
      try files.removeItem(at: backup)
    }
  }

  private struct MigrationFailure: Codable {
    let attempts: Int
    let retryAt: Date
  }

  private enum MigrationError: Error {
    case backedOff(until: Date)
  }

  private func withDataLock<T>(writing: Bool, _ body: @escaping () throws -> T) throws -> T {
    var coordinationError: NSError?
    var result: Result<T, Error>?
    let coordinator = NSFileCoordinator(filePresenter: nil)
    let accessor: (URL) -> Void = { _ in result = Result { try body() } }
    let root = groupRime.deletingLastPathComponent().deletingLastPathComponent()
    if writing {
      coordinator.coordinate(
        writingItemAt: root, options: [], error: &coordinationError, byAccessor: accessor)
    } else {
      coordinator.coordinate(
        readingItemAt: root, options: [], error: &coordinationError, byAccessor: accessor)
    }
    if let coordinationError { throw coordinationError }
    guard let result else { throw CocoaError(.fileReadUnknown) }
    return try result.get()
  }

  private func runDictionaryMigration(mode: String, _ body: () throws -> Void) throws {
    let state = migrationState(at: privateRime)
    let marker = state.appendingPathComponent("\(failureMarker)-\(mode)")
    let previous = (try readIfPresent(marker)).flatMap {
      try? JSONDecoder().decode(MigrationFailure.self, from: $0)
    }
    if let previous, previous.retryAt > Date() {
      throw MigrationError.backedOff(until: previous.retryAt)
    }
    do {
      try body()
      try removeIfPresent(state.appendingPathComponent("work"))
      try removeIfPresent(marker)
    } catch {
      let attempts = min(previous?.attempts ?? 0, 6) + 1
      let delay = min(3600, 60 * pow(2, Double(attempts - 1)))
      let failure = MigrationFailure(attempts: attempts, retryAt: Date().addingTimeInterval(delay))
      do {
        try files.createDirectory(at: state, withIntermediateDirectories: true)
        try JSONEncoder().encode(failure).write(to: marker, options: .atomic)
      } catch {
        FCITX_ERROR("Could not record TinyPY migration failure: \(error)")
      }
      throw error
    }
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
      var traversalError: Error?
      let iterator = files.enumerator(
        at: url, includingPropertiesForKeys: [.isRegularFileKey], errorHandler: { _, error in
          traversalError = error
          return false
        })
      guard let iterator else { throw CocoaError(.fileReadUnknown) }
      let urls = iterator.compactMap { $0 as? URL }.sorted { $0.path < $1.path }
      if let traversalError { throw traversalError }
      for item in urls {
        guard try item.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile == true
        else { continue }
        let relative = item.path.dropFirst(url.path.count)
        hash.update(data: Data(relative.utf8))
        hash.update(data: try fileDigest(item))
      }
    } else {
      hash.update(data: try fileDigest(url))
    }
    return Data(hash.finalize())
  }

  private func fileDigest(_ url: URL) throws -> Data {
    let handle = try FileHandle(forReadingFrom: url)
    defer { try? handle.close() }
    var hash = SHA256()
    while let chunk = try handle.read(upToCount: 256 * 1024), !chunk.isEmpty {
      hash.update(data: chunk)
    }
    return Data(hash.finalize())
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
