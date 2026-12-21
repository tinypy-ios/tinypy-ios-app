import Foundation

public struct VoicePolishOutcome: Equatable, Sendable {
  public let text: String
  public let attemptedPolish: Bool
  public let failureReason: String?

  public init(text: String, attemptedPolish: Bool = false, failureReason: String? = nil) {
    self.text = text
    self.attemptedPolish = attemptedPolish
    self.failureReason = failureReason
  }
}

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
      let outcome = await runWithOutcome(
        text, hotwords: hotwords, clean: clean, enabled: enabled, polishTimeout: polishTimeout
      ) { local, terms in
        guard let url = PrivatePolish.endpoint(address) else { throw URLError(.badURL) }
        let client = try PrivatePolish(url: url, model: model, key: VoiceTextStore.key(for: url))
        return try await client.send(local, vocabulary: terms, maxTimeout: polishTimeout)
      }
      if outcome.attemptedPolish {
        if let reason = outcome.failureReason {
          VoiceTextStore.recordPolishFailure(reason)
        } else {
          VoiceTextStore.clearPolishFailure()
        }
      }
      return outcome.text
    }
  #endif

  public static func failureReason(for error: Error) -> String {
    if let urlError = error as? URLError {
      switch urlError.code {
      case .userAuthenticationRequired:
        return "上次 AI 润色认证失败，请检查 API 密钥，已改用本机纠错。"
      case .badURL:
        return "上次 AI 润色地址无效，请检查服务地址，已改用本机纠错。"
      case .timedOut:
        return "上次 AI 润色超时，已改用本机纠错。"
      case .notConnectedToInternet, .cannotConnectToHost, .cannotFindHost,
        .networkConnectionLost, .dnsLookupFailed, .secureConnectionFailed,
        .serverCertificateUntrusted, .serverCertificateHasBadDate,
        .serverCertificateHasUnknownRoot, .serverCertificateNotYetValid:
        return "上次 AI 润色无法连接服务，已改用本机纠错。"
      case .dataLengthExceedsMaximum, .cannotParseResponse, .badServerResponse:
        return "上次 AI 润色服务返回异常，已改用本机纠错。"
      default:
        return "上次 AI 润色失败，已改用本机纠错。"
      }
    }
    if error is CocoaError {
      return "上次 AI 润色无法读取 API 密钥，请重新保存，已改用本机纠错。"
    }
    return "上次 AI 润色失败，已改用本机纠错。"
  }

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

  public static func runWithOutcome(
    _ text: String, hotwords: TinyPyVoiceHotwords, clean: Bool, enabled: Bool,
    polishTimeout: TimeInterval? = nil,
    polish: @escaping @Sendable (String, [String]) async throws -> String
  ) async -> VoicePolishOutcome {
    let local: String
    do {
      let corrected = try hotwords.apply(text)
      local = clean ? TinyPyVoicePolish.cleanSpokenFillers(corrected) : corrected
    } catch {
      return VoicePolishOutcome(text: text)
    }
    guard !local.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
      return VoicePolishOutcome(text: text)
    }
    guard !Task.isCancelled else { return VoicePolishOutcome(text: local) }
    guard enabled, local.count >= TinyPyVoicePolish.minPolishChars else {
      return VoicePolishOutcome(text: local)
    }
    let terms = hotwords.rules.vocabularyTerms
    do {
      let result: String
      if let polishTimeout {
        result = try await runWithTimeout(polishTimeout) { try await polish(local, terms) }
      } else {
        result = try await polish(local, terms)
      }
      guard !Task.isCancelled else { return VoicePolishOutcome(text: local) }
      guard TinyPyVoicePolish.isSanePolish(rawText: local, polishedText: result) else {
        return VoicePolishOutcome(
          text: local, attemptedPolish: true,
          failureReason: "上次 AI 润色结果未通过安全检查，已改用本机纠错。"
        )
      }
      return VoicePolishOutcome(text: result, attemptedPolish: true)
    } catch {
      if Task.isCancelled { return VoicePolishOutcome(text: local) }
      return VoicePolishOutcome(
        text: local, attemptedPolish: true, failureReason: failureReason(for: error)
      )
    }
  }

  public static func run(
    _ text: String, hotwords: TinyPyVoiceHotwords, clean: Bool, enabled: Bool,
    polishTimeout: TimeInterval? = nil,
    polish: @escaping @Sendable (String, [String]) async throws -> String
  ) async -> String {
    await runWithOutcome(
      text, hotwords: hotwords, clean: clean, enabled: enabled,
      polishTimeout: polishTimeout, polish: polish
    ).text
  }
}
