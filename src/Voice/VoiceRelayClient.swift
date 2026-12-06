import Foundation

public enum VoiceRelayError: Error {
  case unavailable
  case network
  case refused(String, Int, Bool)
  case invalidResponse
}

public enum VoiceRelayClient {
  public static func body(audio: Data, languages: String = "zh+en", keywords: [String] = []) -> Data
  {
    let language = ["en", "zh", "auto"].contains(languages) ? languages : "zh+en"
    let keywordJSON =
      (try? JSONSerialization.data(withJSONObject: keywords))
      .flatMap { String(data: $0, encoding: .utf8) } ?? "[]"
    let json = Data(
      "{\"languages\":\"\(language)\",\"mode\":\"verbatim\",\"keywords\":\(keywordJSON)}".utf8)
    var length = UInt32(json.count).littleEndian
    var result = Data(bytes: &length, count: 4)
    result.append(json)
    result.append(audio)
    return result
  }

  public static func transcribe(audio: Data) async throws -> String {
    guard VoiceRelayConfig.isConfigured, let urlString = VoiceRelayConfig.url,
      let url = URL(string: urlString), let secret = VoiceRelayConfig.secret()
    else { throw VoiceRelayError.unavailable }
    var request = URLRequest(url: url, timeoutInterval: 125)
    request.httpMethod = "POST"
    request.setValue("Bearer \(secret)", forHTTPHeaderField: "Authorization")
    request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
    request.httpBody = body(audio: audio)
    let (data, response): (Data, URLResponse)
    do { (data, response) = try await URLSession.shared.data(for: request) } catch {
      throw VoiceRelayError.network
    }
    guard let http = response as? HTTPURLResponse else { throw VoiceRelayError.invalidResponse }
    let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    if http.statusCode != 200 {
      let error = object?["error"] as? String ?? "HTTP \(http.statusCode)"
      throw VoiceRelayError.refused(error, http.statusCode, object?["limit"] != nil)
    }
    guard let text = object?["text"] as? String else { throw VoiceRelayError.invalidResponse }
    return text
  }
}
