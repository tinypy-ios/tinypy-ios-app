import CryptoKit
import Foundation

struct TinyPyRimeSyncClient {
  let transport: SyncTransport
  let files = SyncFiles()

  private struct Baseline: Codable {
    let origin: String
    let tag: String
    let hash: String
  }

  private struct Receipt: Decodable {
    let etag: String
  }

  private func digest(_ text: String) -> String {
    SHA256.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined()
  }

  private func baseline(_ key: String) -> Baseline? {
    guard let data = UserDefaults.standard.data(forKey: "tinypy.rimesync." + key),
      let saved = try? JSONDecoder().decode(Baseline.self, from: data),
      saved.origin == transport.origin.absoluteString
    else { return nil }
    return saved
  }

  private func remember(_ key: String, tag: String, hash: String) throws {
    let saved = Baseline(origin: transport.origin.absoluteString, tag: tag, hash: hash)
    UserDefaults.standard.set(
      try JSONEncoder().encode(saved), forKey: "tinypy.rimesync." + key
    )
  }

  static func run(_ input: String) async -> String {
    do {
      let transport = try SyncTransport(SyncProtocol.origin(input))
      defer { transport.session.finishTasksAndInvalidate() }
      return await Self(transport: transport).exchange()
    } catch SyncFailure.address {
      return "请填写局域网或 Tailscale 私网地址。"
    } catch {
      return "无法连接服务器，请检查网络和地址。"
    }
  }

  private func exchange() async -> String {
    var failed = [String]()
    var details = ""
    do {
      try await syncDeleted()
    } catch {
      failed.append("删词")
    }
    do {
      try await syncText(
        file: "custom_phrase.txt", get: SyncProtocol.custom, post: SyncProtocol.custom,
        limit: SyncProtocol.textLimit
      )
    } catch {
      failed.append("自定义短语")
    }
    do {
      try await syncText(
        file: SyncProtocol.wordsFile, get: "/" + SyncProtocol.wordsFile,
        post: SyncProtocol.hotwords, limit: SyncProtocol.wordsLimit
      )
    } catch {
      failed.append("语音热词")
    }
    do {
      details = try await syncDictionary()
    } catch {
      failed.append("用户词库")
    }
    let status =
      failed.isEmpty ? "已同步删词、短语和热词。" : "未能同步\(failed.joined(separator: "、"))，请检查服务器后重试。"
    return status + details
  }

  private func syncDeleted() async throws {
    let key = SyncProtocol.deleted
    let local = try files.coordinated { try files.blacklist().text }
    guard local.utf8.count <= SyncProtocol.textLimit else { throw SyncFailure.invalidData }
    let saved = baseline(key)
    let clean = saved?.hash == digest(local)
    let response = try await transport.send(
      key, body: clean ? nil : local, tag: clean ? saved?.tag : nil
    )
    if response.status == 304 && clean { return }
    guard response.status == 200 else { throw SyncFailure.unavailable }
    var remote = SyncBlacklist()
    try remote.merge(response.body)
    let canonical = remote.text
    try files.coordinated {
      var current = try files.blacklist()
      let before = current.text
      try current.merge(canonical)
      if current.text != before { try files.write(current.text, to: files.inbox) }
    }
    // A newer local edit is deliberately dirty until the next successful POST.
    if let tag = response.tag { try remember(key, tag: tag, hash: digest(canonical)) }
  }

  private func upload(_ path: String, text: String, matching tag: String) async throws -> String? {
    let response = try await transport.send(path, body: text, tag: tag, json: true, limit: 8192)
    if response.status == 409 { return nil }
    guard response.status == 200 else { throw SyncFailure.unavailable }
    let receipt = try JSONDecoder().decode(Receipt.self, from: Data(response.body.utf8))
    guard !receipt.etag.isEmpty else { throw SyncFailure.invalidData }
    return receipt.etag
  }

  private func syncText(file: String, get: String, post: String, limit: Int) async throws {
    let raw = try files.coordinated { try files.read(file, limit: limit) }
    let local = SyncProtocol.normalize(raw ?? "")
    guard local.utf8.count <= limit else { throw SyncFailure.invalidData }
    let hash = digest(local)
    let saved = baseline(file)
    let changed = raw != nil && saved?.hash != hash
    if let saved, changed, let tag = try await upload(post, text: local, matching: saved.tag) {
      try remember(file, tag: tag, hash: hash)
      return
    }
    let condition = raw != nil && !changed ? saved?.tag : nil
    let response = try await transport.send(get, tag: condition, limit: limit)
    if response.status == 304 && condition != nil { return }
    if response.status == 404 && saved == nil && local.isEmpty { return }
    guard response.status == 200 || (response.status == 404 && saved == nil) else {
      throw SyncFailure.unavailable
    }
    let missing = response.status == 404
    let remote = missing ? "" : SyncProtocol.normalize(response.body)
    guard var tag = missing ? "\"\(digest(""))\"" : response.tag, !tag.isEmpty else {
      throw SyncFailure.invalidData
    }
    let merged = changed && !local.isEmpty ? SyncProtocol.union(remote, local) : remote
    guard merged.utf8.count <= limit else { throw SyncFailure.invalidData }
    if merged != remote {
      guard let newTag = try await upload(post, text: merged, matching: tag) else {
        throw SyncFailure.conflict
      }
      tag = newTag
    }
    try files.coordinated {
      guard try files.read(file, limit: limit) == raw else { throw SyncFailure.conflict }
      if local != merged { try files.write(merged, to: file, limit: limit) }
    }
    try remember(file, tag: tag, hash: digest(merged))
  }

  private struct Peer: Decodable {
    let id: String
    let etag: String?
  }

  private struct Inventory: Decodable {
    let items: [Peer]?
    let devices: [Peer]?
  }

  private func inventory() async throws -> [Peer] {
    let response = try await transport.send(SyncProtocol.dictionary, json: true, limit: 65536)
    guard response.status == 200 else { throw SyncFailure.unavailable }
    let data = Data(response.body.utf8)
    let decoder = JSONDecoder()
    if let list = try? decoder.decode([Peer].self, from: data) { return list }
    let wrapper = try decoder.decode(Inventory.self, from: data)
    guard let list = wrapper.devices ?? wrapper.items else { throw SyncFailure.invalidData }
    return list
  }

  private enum LocalUploadError {
    case tooLarge, failed
  }

  private func snapshot(
    _ raw: String, limit: Int = SyncProtocol.dictionaryLimit
  ) throws -> String {
    let text = SyncProtocol.normalize(raw)
    guard text.utf8.count <= limit else { throw SyncFailure.tooLarge }
    let names = text.split(separator: "\n").filter { $0.hasPrefix("#") && $0.contains("db_name") }
    guard text.hasPrefix("# Rime user dictionary\n"), names == ["#@/db_name\trime_ice"]
    else { throw SyncFailure.invalidData }
    return text
  }

  private func recordPeerOutcome(_ peerID: String, status: String) {
    try? files.coordinated {
      var results = (try? files.readPeerResults()) ?? [:]
      results[peerID] = status
      try files.writePeerResults(results)
    }
  }

  private func syncDictionary() async throws -> String {
    let file = SyncProtocol.snapshot
    let localLimit = SyncProtocol.localDictionaryLimit
    let incomingLimit = SyncProtocol.dictionaryLimit
    let path = SyncProtocol.dictionary
    let (device, local, localReadError) = try files.coordinated {
      () -> (String?, String?, LocalUploadError?) in
      let id = try files.read(files.queue + "/device", limit: 64)
      try files.write("1\n", to: files.queue + "/requested")
      guard let id, SyncProtocol.device(id) else { return (nil, nil, nil) }
      do {
        return (id, try files.read("sync/\(id)/\(file)", limit: localLimit), nil)
      } catch SyncFailure.tooLarge {
        return (id, nil, .tooLarge)
      } catch {
        return (id, nil, .failed)
      }
    }
    var uploaded = false
    var uploadError = localReadError
    if let device, let local {
      do {
        let text = try snapshot(local, limit: localLimit)
        let key = "\(path)/\(device)/\(file)"
        let hash = digest(text)
        if baseline(key)?.hash != hash {
          let result = try await transport.send(key, body: text, json: true, limit: 8192)
          guard result.status == 200 else { throw SyncFailure.unavailable }
          try remember(key, tag: "", hash: hash)
          uploaded = true
        }
      } catch SyncFailure.tooLarge {
        uploadError = .tooLarge
      } catch {
        uploadError = .failed
      }
    }
    var staged = 0
    var downloadErrors = 0
    let peers = try await inventory()
    guard peers.count <= 64 else { throw SyncFailure.invalidData }
    for peer in peers {
      guard SyncProtocol.device(peer.id) else {
        downloadErrors += 1
        continue
      }
      if peer.id.lowercased() == device?.lowercased() { continue }
      let key = "\(path)/\(peer.id)/\(file)"
      let saved = baseline(key)
      if let saved, saved.tag == peer.etag && !saved.tag.isEmpty { continue }
      let tag = saved?.tag.isEmpty == false ? saved?.tag : nil
      do {
        let result = try await transport.send(key, tag: tag, limit: incomingLimit)
        if result.status == 304 && tag != nil { continue }
        guard result.status == 200 else { throw SyncFailure.unavailable }
        let text = try snapshot(result.body, limit: incomingLimit)
        let hash = digest(text)
        let unchangedQuarantined = try files.coordinated { () -> Bool in
          var results = (try? files.readPeerResults()) ?? [:]
          let status = results[peer.id]
          let hasQuarantine = files.exists("\(files.queue)/quarantine/\(peer.id)/\(file)")
          let quarantined = hasQuarantine || status == "failed" || status == "oversized"
          if saved?.hash == hash && quarantined {
            return true
          }
          files.clearPeerQuarantine(peer.id)
          if results.removeValue(forKey: peer.id) != nil {
            try files.writePeerResults(results)
          }
          let target = "\(files.queue)/pending/\(peer.id)/\(file)"
          try files.write(text, to: target, limit: incomingLimit)
          try files.write("1\n", to: files.queue + "/requested")
          return false
        }
        try remember(key, tag: result.tag ?? peer.etag ?? "", hash: hash)
        if !unchangedQuarantined { staged += 1 }
      } catch SyncFailure.tooLarge {
        recordPeerOutcome(peer.id, status: "oversized")
        if let etag = peer.etag, !etag.isEmpty {
          try? remember(key, tag: etag, hash: "")
        }
      } catch SyncFailure.invalidData {
        recordPeerOutcome(peer.id, status: "failed")
        if let etag = peer.etag, !etag.isEmpty {
          try? remember(key, tag: etag, hash: "")
        }
      } catch {
        downloadErrors += 1
      }
    }
    let upload: String
    if uploaded {
      upload = "已上传本机词库快照。"
    } else if uploadError == .tooLarge {
      upload = "本机词库快照超过 8 MB，未上传。"
    } else if uploadError != nil {
      upload = "本机词库快照上传失败。"
    } else {
      upload = ""
    }
    let download = staged > 0 ? "已下载 \(staged) 台设备的词库。" : ""
    let (failed, mergeResult, peerResults) = try files.coordinated {
      (
        try files.read(files.queue + "/failed") != nil,
        try files.read(files.queue + "/merge_result")?
          .trimmingCharacters(in: .whitespacesAndNewlines),
        (try? files.readPeerResults()) ?? [:]
      )
    }
    let oversizedPeers = peerResults.values.filter { $0 == "oversized" }.count
    let failedPeers = peerResults.values.filter { $0 == "failed" }.count
    var notes = [String]()
    if downloadErrors > 0 {
      notes.append("有 \(downloadErrors) 台设备的词库未能下载。")
    }
    if oversizedPeers > 0 || failedPeers > 0 {
      var parts = [String]()
      if oversizedPeers > 0 { parts.append("\(oversizedPeers) 台超过 4 MB") }
      if failedPeers > 0 { parts.append("\(failedPeers) 台合并失败") }
      notes.append("有\(parts.joined(separator: "、"))的词库已单独搁置，不影响其他设备。")
    }
    if !notes.isEmpty {
      let tail: String
      if staged > 0 || mergeResult == "partial" {
        tail = "键盘下次启动时会合并其余词库。"
      } else {
        tail = "其他设备换新文件后会重新尝试。"
      }
      return upload + download + notes.joined() + tail
    }
    if mergeResult == "aborted" {
      return upload + download + "上次合并词库连续 2 次未完成，已停止重试，文件已保留。"
    }
    if mergeResult == "oversized" {
      return upload + download + "待合并词库超过单次限制，已跳过，文件已保留。"
    }
    if failed { return upload + download + "上次合并词库失败，键盘下次启动时会重试。" }
    return upload + download + "键盘下次启动时会合并词库。之后再同步，就能上传最新词库。"
  }
}
