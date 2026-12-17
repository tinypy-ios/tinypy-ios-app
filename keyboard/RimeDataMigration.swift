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
  private let userGloss = "user_english_gloss.tsv"
  private let userGlossIndex = "user_english_gloss.idx"
  private let englishHintsOverride = "english_hints_override.txt"
  private let nextWordOverride = "next_word_override.txt"
  private let transactionMarker = "ready"
  private let failureMarker = ".tinypy-migration-failure.json"
  private enum FaultPoint: String {
    case afterStaging = "after-staging"
    case afterReadyMarker = "after-ready-marker"
    case betweenSwapAndBackupMove = "between-swap-and-backup-move"
    case beforeMarkerRemoval = "before-marker-removal"
    case forcedWriteFailure = "forced-write-failure"

    var markerName: String { ".tinypy-migration-fault-\(rawValue)" }
  }

  private enum MigrationFault: Error {
    case forcedWriteFailure
  }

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
        try mirrorFile(englishHintsOverride, from: privateRime, to: groupRime, removeMissing: false)
        try mirrorFile(nextWordOverride, from: privateRime, to: groupRime, removeMissing: false)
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
        try? mirrorUserGloss(removingMissing: false)
        try synchronizeBlacklistToPrivate()
        try mirrorFile(englishHintsOverride, from: groupRime, to: privateRime, removeMissing: false)
        try mirrorFile(nextWordOverride, from: groupRime, to: privateRime, removeMissing: false)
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
    let gloss = Result { try mirrorUserGloss(removingMissing: !preservingPrivateEdits) }
    let override = Result {
      try mirrorFile(
        englishHintsOverride, from: groupRime, to: privateRime,
        removeMissing: !preservingPrivateEdits)
    }
    let nextWord = Result {
      try mirrorFile(
        nextWordOverride, from: groupRime, to: privateRime,
        removeMissing: !preservingPrivateEdits)
    }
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
    try gloss.get()
    try override.get()
    try nextWord.get()
  }

  private func mirrorFile(
    _ name: String, from sourceRoot: URL, to destinationRoot: URL, removeMissing: Bool
  ) throws {
    let source = sourceRoot.appendingPathComponent(name)
    let destination = destinationRoot.appendingPathComponent(name)
    guard let data = try readIfPresent(source) else {
      if removeMissing, files.fileExists(atPath: destination.path) {
        try files.removeItem(at: destination)
      }
      return
    }
    try files.createDirectory(at: destinationRoot, withIntermediateDirectories: true)
    if data != (try readIfPresent(destination)) {
      try data.write(to: destination, options: .atomic)
    }
  }

  // The app edits the personal gloss table (TinyPY 2.1.4's user_english_gloss.tsv) only in
  // the App Group, which is the keyboard's RIME directory while it has Full Access. Keep a
  // private copy so the same glosses apply after Full Access is turned off; only the app
  // edits the table, so the group copy always wins. Without Full Access the group may be
  // unreadable or look empty, so a missing group file removes the copy only with access.
  private func mirrorUserGloss(removingMissing: Bool) throws {
    let sourceTable = groupRime.appendingPathComponent(userGloss)
    guard let source = try openUserGloss(at: sourceTable) else {
      if removingMissing, files.fileExists(atPath: groupRime.path) {
        for name in [userGloss, userGlossIndex] {
          let file = privateRime.appendingPathComponent(name)
          if files.fileExists(atPath: file.path) { try files.removeItem(at: file) }
        }
      }
      return
    }
    defer { try? source.close() }
    // Match the app's publication order. If the generations disagree, Lua uses the TSV.
    let sourceIndex = groupRime.appendingPathComponent(userGlossIndex)
    if let index = try openUserGloss(at: sourceIndex) {
      defer { try? index.close() }
      try mirrorUserGlossFile(sourceIndex, reading: index)
    }
    try mirrorUserGlossFile(sourceTable, reading: source)
  }

  private func openUserGloss(at url: URL) throws -> FileHandle? {
    do {
      return try FileHandle(forReadingFrom: url)
    } catch let error as CocoaError
      where error.code == .fileReadNoSuchFile || error.code == .fileNoSuchFile
    {
      return nil
    }
  }

  private func mirrorUserGlossFile(_ source: URL, reading input: FileHandle) throws {
    let destination = privateRime.appendingPathComponent(source.lastPathComponent)
    if let existing = try openUserGloss(at: destination) {
      defer { try? existing.close() }
      let prefix = Data("# TinyPY-Gloss-v1 ".utf8)
      let header = try input.read(upToCount: prefix.count + 39)
      let oldHeader = try existing.read(upToCount: prefix.count + 39)
      if header == oldHeader {
        if let header, header.count == prefix.count + 39, header.starts(with: prefix) { return }
        // Legacy TSV without a generation. Compare in fixed blocks, keeping the table off heap.
        while true {
          let chunk = try input.read(upToCount: 32 * 1024)
          let oldChunk = try existing.read(upToCount: 32 * 1024)
          if chunk != oldChunk { break }
          if chunk == nil || chunk?.isEmpty == true { return }
        }
      }
    }
    try files.createDirectory(at: privateRime, withIntermediateDirectories: true)
    let temporary = privateRime.appendingPathComponent(".tiny-gloss-\(UUID().uuidString).tmp")
    defer { try? files.removeItem(at: temporary) }
    try files.copyItem(at: source, to: temporary)
    if Darwin.rename(temporary.path, destination.path) != 0 {
      throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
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
    try injectFaultIfArmed(.afterStaging, in: state)
    let stagedDigest = try storeDigest(staged)
    try writeMarker(stagedDigest, to: marker)
    try injectFaultIfArmed(.afterReadyMarker, in: state)
    if files.fileExists(atPath: destination.path) {
      try removeIfPresent(state.appendingPathComponent("previous"))
      try swapStores(staged, destination)
      try injectFaultIfArmed(.betweenSwapAndBackupMove, in: state)
      try copyStoreAside(staged, at: state)
    } else {
      try files.moveItem(at: staged, to: destination)
    }
    try injectFaultIfArmed(.beforeMarkerRemoval, in: state)
    try files.removeItem(at: marker)
  }

  // Simulator-only fault seam: device builds compile an empty body. simctl may create one
  // named marker in the keyboard's private Documents/data/rime directory. A hit disarms the
  // marker and leaves a .hit record (process ID, store, transaction state entries), so the
  // test can prove which launch reached which point. Kill points then _exit(0); the write
  // point throws to model low disk space.
  private func injectFaultIfArmed(_ point: FaultPoint, in state: URL) throws {
    #if targetEnvironment(simulator)
      let marker = privateRime.appendingPathComponent(point.markerName)
      guard files.fileExists(atPath: marker.path) else { return }
      FCITX_ERROR("Injected TinyPY migration fault: \(point.rawValue)")
      let entries = (try? files.contentsOfDirectory(atPath: state.path))?.sorted() ?? []
      let store = state.path == migrationState(at: groupRime).path ? "group" : "private"
      let hit = ["pid=\(getpid())", "store=\(store)", "state=\(entries.joined(separator: ","))"]
      try Data((hit.joined(separator: "\n") + "\n").utf8).write(
        to: privateRime.appendingPathComponent("\(point.markerName).hit"), options: .atomic)
      try files.removeItem(at: marker)
      if point == .forcedWriteFailure {
        throw MigrationFault.forcedWriteFailure
      }
      _exit(EXIT_SUCCESS)
    #endif
  }

  private func writeMarker(_ data: Data, to marker: URL) throws {
    try injectFaultIfArmed(.forcedWriteFailure, in: marker.deletingLastPathComponent())
    try data.write(to: marker, options: .atomic)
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
      var traversalError: Error?
      let iterator = files.enumerator(
        at: url, includingPropertiesForKeys: [.isRegularFileKey],
        errorHandler: { _, error in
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
