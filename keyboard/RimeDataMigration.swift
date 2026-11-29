import CryptoKit
import Foundation
import SwiftUtil

struct RimeDataMigration {
  let privateRime: URL
  let groupRime: URL

  private let files = FileManager.default
  private let blacklist = "deleted_phrases.tsv"
  private var snapshot: URL { privateRime.appendingPathComponent(".tinypy-blacklist-sync") }
  var hasSharedSnapshot: Bool { files.fileExists(atPath: snapshot.path) }

  func migrateToGroup() {
    do {
      try copyUserDatabaseIfMissing()
    } catch {
      FCITX_ERROR("Failed to migrate private RIME userdb: \(error)")
    }
    do {
      let privateData = try readIfPresent(privateRime.appendingPathComponent(blacklist))
      let groupFile = groupRime.appendingPathComponent(blacklist)
      var groupData = try readIfPresent(groupFile)
      let syncedDigest = try readIfPresent(snapshot)
      if let privateData, !privateData.isEmpty, digest(privateData) != syncedDigest {
        let merged = try Self.unionRows(groupData ?? Data(), privateData)
        if merged != groupData {
          try merged.write(to: groupFile, options: .atomic)
          groupData = merged
        }
      }
      try storePrivateSnapshot(groupData ?? Data())
      FCITX_INFO("Checked TinyPY RIME data migration to App Group")
    } catch {
      FCITX_ERROR("Failed to migrate private RIME blacklist: \(error)")
    }
  }

  func mirrorFromGroup(preservingPrivateEdits: Bool) throws {
    let groupFile = groupRime.appendingPathComponent(blacklist)
    guard let groupData = try readIfPresent(groupFile) else { return }
    if preservingPrivateEdits,
      let privateData = try readIfPresent(privateRime.appendingPathComponent(blacklist)),
      digest(privateData) != (try readIfPresent(snapshot))
    {
      return
    }
    try storePrivateSnapshot(groupData)
  }

  private func copyUserDatabaseIfMissing() throws {
    let source = privateRime.appendingPathComponent("rime_ice.userdb")
    let destination = groupRime.appendingPathComponent("rime_ice.userdb")
    try files.createDirectory(at: groupRime, withIntermediateDirectories: true)
    guard files.fileExists(atPath: source.path), !files.fileExists(atPath: destination.path)
    else { return }

    let staged = groupRime.appendingPathComponent(".tinypy-userdb-\(UUID().uuidString)")
    defer { try? files.removeItem(at: staged) }
    try files.copyItem(at: source, to: staged)
    do {
      try files.moveItem(at: staged, to: destination)
    } catch let error as CocoaError where error.code == .fileWriteFileExists {
      return
    }
  }

  private func storePrivateSnapshot(_ data: Data) throws {
    try files.createDirectory(at: privateRime, withIntermediateDirectories: true)
    let file = privateRime.appendingPathComponent(blacklist)
    let checksum = digest(data)
    if data != (try readIfPresent(file)) {
      try data.write(to: file, options: .atomic)
    }
    if checksum != (try readIfPresent(snapshot)) {
      try checksum.write(to: snapshot, options: .atomic)
    }
  }

  private func digest(_ data: Data) -> Data { Data(SHA256.hash(data: data)) }

  private func readIfPresent(_ url: URL) throws -> Data? {
    do {
      return try Data(contentsOf: url)
    } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
      return nil
    }
  }

  static func unionRows(_ group: Data, _ local: Data) throws -> Data {
    var rows = Set<String>()
    for data in [group, local] {
      guard let text = String(data: data, encoding: .utf8) else {
        throw CocoaError(.fileReadInapplicableStringEncoding)
      }
      let dataRows = text.split(whereSeparator: \.isNewline).filter { !$0.hasPrefix("#") }
      rows.formUnion(dataRows.map(String.init))
    }
    let lines = ["# RimeInput-DeletedPhrases-v1"] + rows.sorted()
    return Data((lines.joined(separator: "\n") + "\n").utf8)
  }
}
