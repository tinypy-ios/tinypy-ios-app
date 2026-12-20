import Foundation

enum VoiceTextPipeline {
  #if os(iOS)
    private static let table = Result {
      guard let url = Bundle.main.url(forResource: "char_pinyin", withExtension: "tsv") else {
        throw CocoaError(.fileNoSuchFile)
      }
      return try TinyPyVoiceHotwords.loadTable(url)
    }

    static func process(_ text: String) async -> String {
      guard !text.isEmpty else { return text }
      do {
        let raw = try VoiceTextStore.read()
        let hotwords = try TinyPyVoiceHotwords(raw, table: raw.isEmpty ? [:] : table.get())
        let defaults = VoiceTextStore.defaults
        let clean = defaults.object(forKey: VoiceTextStore.clean) as? Bool ?? true
        let enabled = defaults.bool(forKey: VoiceTextStore.enabled)
        let address = defaults.string(forKey: VoiceTextStore.address) ?? ""
        let model = defaults.string(forKey: VoiceTextStore.model) ?? ""
        return await run(
          text, hotwords: hotwords, clean: clean, enabled: enabled
        ) { local, terms in
          guard let url = PrivatePolish.endpoint(address) else { throw URLError(.badURL) }
          let client = try PrivatePolish(url: url, model: model, key: VoiceTextStore.key(for: url))
          return try await client.send(local, vocabulary: terms)
        }
      } catch {
        return text
      }
    }
  #endif

  static func run(
    _ text: String, hotwords: TinyPyVoiceHotwords, clean: Bool, enabled: Bool,
    polish: @Sendable (String, [String]) async throws -> String
  ) async -> String {
    do {
      let corrected = try hotwords.apply(text)
      let local = clean ? TinyPyVoicePolish.cleanSpokenFillers(corrected) : corrected
      guard !local.isEmpty, !Task.isCancelled else { return text }
      guard enabled, local.count >= TinyPyVoicePolish.minPolishChars else { return local }
      let result = try await polish(local, hotwords.rules.vocabularyTerms)
      guard !Task.isCancelled, TinyPyVoicePolish.isSanePolish(rawText: local, polishedText: result)
      else { return text }
      return result
    } catch {
      return text
    }
  }
}
