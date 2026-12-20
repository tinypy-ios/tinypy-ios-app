import Foundation
import SwiftUtil

struct SyncFiles {
  let root = appGroupData.appendingPathComponent("rime", isDirectory: true)
  let inbox = "deleted_phrases.tsv.incoming"
  let queue = ".tinypy-sync"

  // Match RimeDataMigration.withDataLock. Never hold this across an HTTP await.
  func coordinated<T>(_ work: @escaping () throws -> T) throws -> T {
    guard appGroupAvailable else { throw SyncFailure.unavailable }
    var error: NSError?
    var result: Result<T, Error>?
    let accessor: (URL) -> Void = { _ in result = Result { try work() } }
    NSFileCoordinator(filePresenter: nil).coordinate(
      writingItemAt: appGroup, options: [], error: &error, byAccessor: accessor
    )
    if let error { throw error }
    guard let result else { throw SyncFailure.unavailable }
    return try result.get()
  }

  func read(_ name: String, limit: Int = SyncProtocol.textLimit) throws -> String? {
    let url = root.appendingPathComponent(name)
    do {
      let data = try Data(contentsOf: url, options: .mappedIfSafe)
      guard data.count <= limit, !data.contains(0), let text = String(data: data, encoding: .utf8)
      else { throw SyncFailure.invalidData }
      return text
    } catch CocoaError.fileReadNoSuchFile {
      return nil
    }
  }

  func write(_ text: String, to name: String, limit: Int = SyncProtocol.textLimit) throws {
    guard text.utf8.count <= limit else { throw SyncFailure.invalidData }
    let url = root.appendingPathComponent(name)
    try FileManager.default.createDirectory(
      at: url.deletingLastPathComponent(), withIntermediateDirectories: true
    )
    try text.write(to: url, atomically: true, encoding: .utf8)
  }

  func blacklist() throws -> SyncBlacklist {
    var list = SyncBlacklist()
    try list.merge(read("deleted_phrases.tsv") ?? "")
    let events = try read(".tinypy-blacklist-events.tsv", limit: 2 * SyncProtocol.textLimit)
    try list.merge(events ?? "", events: true)
    // Read the unclaimed name first. A concurrent rename can give us the same
    // content twice, which is harmless, but must never hide a pending recovery.
    try list.merge(read(inbox) ?? "")
    try list.merge(read(inbox + ".claimed") ?? "")
    for name in ["deleted_phrases.restore", "deleted_phrases.restore.claimed"] {
      let url = root.appendingPathComponent(name)
      if let text = try read(name) {
        let values = try url.resourceValues(forKeys: [.contentModificationDateKey])
        guard let date = values.contentModificationDate else { throw SyncFailure.invalidData }
        try list.merge(text, restoring: Int64(date.timeIntervalSince1970))
      }
    }
    return list
  }
}
