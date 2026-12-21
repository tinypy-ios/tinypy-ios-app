import Foundation

public enum VoiceTextPipeline {
  #if os(iOS)
    private static func tableURL() -> URL? {
      if let url = Bundle.main.url(forResource: "char_pinyin", withExtension: "tsv") {
        return url
      }
      let shared = appBundleUrl.appendingPathComponent("char_pinyin.tsv")
      return FileManager.default.fileExists(atPath: shared.path) ? shared : nil
    }

    // Load only the characters needed for this call so the keyboard extension retains no table.
    private static func loadTable(for characters: Set<Character>) -> TinyPyVoiceHotwords.Table {
      guard characters.contains(where: TinyPyVoiceHotwords.isChinese),
        let url = tableURL()
      else { return [:] }
      return (try? TinyPyVoiceHotwords.loadTable(url, for: characters)) ?? [:]
    }

    public static func recognitionHints() -> [String] {
      guard let raw = try? VoiceTextStore.read(), !raw.isEmpty else { return [] }
      let table = loadTable(for: Set(raw))
      return TinyPyVoiceHotwords(raw, table: table).rules.vocabularyTerms
    }

    public static func process(_ text: String) async -> String {
      await process(text, polishTimeout: nil)
    }

    public static func process(_ text: String, polishTimeout: TimeInterval?) async -> String {
      guard !text.isEmpty else { return text }
      let raw = (try? VoiceTextStore.read()) ?? ""
      let table = raw.isEmpty ? [:] : loadTable(for: Set(raw).union(text))
      let hotwords = TinyPyVoiceHotwords(raw, table: table)
      let defaults = VoiceTextStore.defaults
      let clean = defaults.object(forKey: VoiceTextStore.clean) as? Bool ?? true
      let enabled = defaults.bool(forKey: VoiceTextStore.enabled)
      let address = defaults.string(forKey: VoiceTextStore.address) ?? ""
      let model = defaults.string(forKey: VoiceTextStore.model) ?? ""
      return await run(
        text, hotwords: hotwords, clean: clean, enabled: enabled, polishTimeout: polishTimeout
      ) { local, terms in
        guard let url = PrivatePolish.endpoint(address) else { throw URLError(.badURL) }
        let client = try PrivatePolish(url: url, model: model, key: VoiceTextStore.key(for: url))
        return try await client.send(local, vocabulary: terms, maxTimeout: polishTimeout)
      }
    }
  #endif

  private static func runWithTimeout(
    _ timeout: TimeInterval,
    operation: @escaping @Sendable () async throws -> String
  ) async throws -> String {
    let nanoseconds = UInt64(max(0.05, timeout) * 1_000_000_000)
    return try await withThrowingTaskGroup(of: String.self) { group in
      group.addTask { try await operation() }
      group.addTask {
        try await Task.sleep(nanoseconds: nanoseconds)
        throw URLError(.timedOut)
      }
      guard let first = try await group.next() else {
        throw URLError(.timedOut)
      }
      group.cancelAll()
      return first
    }
  }

  public static func run(
    _ text: String, hotwords: TinyPyVoiceHotwords, clean: Bool, enabled: Bool,
    polishTimeout: TimeInterval? = nil,
    polish: @escaping @Sendable (String, [String]) async throws -> String
  ) async -> String {
    let local: String
    do {
      let corrected = try hotwords.apply(text)
      local = clean ? TinyPyVoicePolish.cleanSpokenFillers(corrected) : corrected
    } catch {
      return text
    }
    guard !local.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return text }
    guard !Task.isCancelled else { return local }
    guard enabled, local.count >= TinyPyVoicePolish.minPolishChars else { return local }
    let terms = hotwords.rules.vocabularyTerms
    do {
      let result: String
      if let polishTimeout {
        result = try await runWithTimeout(polishTimeout) { try await polish(local, terms) }
      } else {
        result = try await polish(local, terms)
      }
      guard !Task.isCancelled, TinyPyVoicePolish.isSanePolish(rawText: local, polishedText: result)
      else { return local }
      return result
    } catch {
      return local
    }
  }
}
