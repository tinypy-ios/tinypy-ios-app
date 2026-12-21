import SwiftUI
import SwiftUtil

struct VoiceTextSettingsView: View {
  @Environment(\.dismiss) private var dismiss
  @State private var rules = ""
  @State private var original: String?
  @State private var clean = true
  @State private var enabled = false
  @State private var address = ""
  @State private var model = ""
  @State private var key = ""
  @State private var savedURL: URL?
  @State private var polishFailure: VoicePolishStatus?
  @State private var error = ""
  @State private var showError = false

  private var endpoint: URL? { PrivatePolish.endpoint(address) }

  var body: some View {
    Form {
      Section {
        TextEditor(text: $rules)
          .frame(minHeight: 140)
          .accessibilityLabel("语音热词")
          .textInputAutocapitalization(.never)
          .autocorrectionDisabled()
      } header: {
        Text("语音热词")
      } footer: {
        Text("每行一个词，例如「极空间」或「FishTank」。要固定替换，写成「放了科=放疗科」。")
      }
      Section {
        Toggle("清理口头禅", isOn: $clean)
      } footer: {
        Text("在本机去掉多余的「呃」「嗯」和重复的词。")
      }
      Section {
        Toggle("AI 润色", isOn: $enabled)
        if enabled {
          TextField("服务地址，例如 192.168.1.8:8080", text: $address)
            .keyboardType(.URL)
            .onChange(of: address) { _ in
              guard endpoint != savedURL else { return }
              savedURL = nil
              key = ""
            }
          if !address.isEmpty && endpoint == nil {
            Text(
              PrivatePolish.needsHTTPS(address)
                ? ".ts.net 地址需使用 https://；若服务为 HTTP，请改填 Tailscale IP。"
                : "请输入内网 IP、.local 或 https://…ts.net 地址。"
            )
            .foregroundStyle(.red)
          }
          TextField("模型名称（可选）", text: $model)
          SecureField("API 密钥（可选）", text: $key)
          if let failure = polishFailure {
            Label(failure.reason, systemImage: "exclamationmark.triangle")
              .font(.footnote)
              .foregroundStyle(.orange)
              .accessibilityIdentifier("TinyPYVoicePolishFailure")
          }
        }
      } footer: {
        if enabled {
          Text("听写文字和最多 50 个热词会发给你指定的服务。HTTP 明文传输，建议使用 HTTPS。密钥仅存于本机钥匙串。")
        } else {
          Text("开启后可用局域网或 Tailscale 上的 OpenAI 兼容服务补标点、整理语句。")
        }
      }
      .textInputAutocapitalization(.never)
      .autocorrectionDisabled()
    }
    .navigationTitle("语音纠错与润色")
    .navigationBarTitleDisplayMode(.inline)
    .toolbar {
      ToolbarItem(placement: .confirmationAction) {
        Button("保存", action: save)
          .disabled(original == nil || (enabled && endpoint == nil))
      }
    }
    .onAppear(perform: load)
    .alert("语音设置", isPresented: $showError) {
      Button("好", role: .cancel) {}
    } message: {
      Text(error)
    }
  }

  private func load() {
    polishFailure = VoiceTextStore.readPolishFailure()
    guard original == nil else { return }
    let defaults = VoiceTextStore.defaults
    clean = defaults.object(forKey: VoiceTextStore.clean) as? Bool ?? true
    enabled = defaults.bool(forKey: VoiceTextStore.enabled)
    address = defaults.string(forKey: VoiceTextStore.address) ?? ""
    model = defaults.string(forKey: VoiceTextStore.model) ?? ""
    savedURL = endpoint
    do {
      if let savedURL { key = try VoiceTextStore.key(for: savedURL) }
      rules = try VoiceTextStore.read()
      original = rules
    } catch {
      self.error = "无法读取热词或密钥，请稍后再试。"
      showError = true
    }
  }

  private func save() {
    do {
      guard let original else { return }
      if rules != original {
        let normalized = TinyPyVoiceHotwords.normalizeLines(rules)
        guard normalized.utf8.count <= VoiceTextStore.wordsLimit, !normalized.contains("\0") else {
          error = "请删除空字符，并将热词表控制在 64 KB 以内。"
          showError = true
          return
        }
        guard try VoiceTextStore.save(normalized, replacing: original) else {
          error = "热词已在别处更新。请先复制你的修改，再重新打开语音设置。"
          showError = true
          return
        }
        self.original = normalized
      }
      if enabled, let endpoint, endpoint == savedURL || !key.isEmpty {
        try VoiceTextStore.saveKey(
          key.trimmingCharacters(in: .whitespacesAndNewlines), for: endpoint
        )
      }
      let defaults = VoiceTextStore.defaults
      defaults.set(clean, forKey: VoiceTextStore.clean)
      if enabled {
        let trimmed = address.trimmingCharacters(in: .whitespacesAndNewlines)
        defaults.set(trimmed, forKey: VoiceTextStore.address)
        defaults.set(
          model.trimmingCharacters(in: .whitespacesAndNewlines), forKey: VoiceTextStore.model
        )
      }
      defaults.set(enabled, forKey: VoiceTextStore.enabled)
      VoiceTextStore.clearPolishFailure()
      polishFailure = nil
      dismiss()
    } catch {
      self.error = "无法保存热词或密钥，请稍后再试。"
      showError = true
    }
  }
}
