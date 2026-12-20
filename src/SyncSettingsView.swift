import SwiftUI
import SwiftUtil

@MainActor
final class TinyPYSync: ObservableObject {
  static let shared = TinyPYSync()
  static let serverKey = "tinypy.syncServerUrl"
  static let automaticKey = "tinypy.rimesync.automatic"
  static let resultKey = "tinypy.rimesync.result"

  @Published private(set) var running = false

  func appOpened() {
    let defaults = UserDefaults.standard
    guard defaults.bool(forKey: Self.automaticKey),
      let address = defaults.string(forKey: Self.serverKey), !address.isEmpty
    else { return }
    start(address)
  }

  func start(_ address: String) {
    guard !running, appGroupAvailable else { return }
    running = true
    Task {
      let result = await TinyPyRimeSyncClient.run(address)
      let time = Date().formatted(date: .abbreviated, time: .shortened)
      UserDefaults.standard.set("\(time)\n\(result)", forKey: Self.resultKey)
      running = false
    }
  }
}

struct SyncSettingsView: View {
  @ObservedObject private var sync = TinyPYSync.shared
  @AppStorage(TinyPYSync.serverKey) private var saved = ""
  @AppStorage(TinyPYSync.automaticKey) private var automatic = false
  @AppStorage(TinyPYSync.resultKey) private var result = ""
  @State private var address = ""

  private var valid: Bool { (try? SyncProtocol.origin(address)) != nil }

  var body: some View {
    Form {
      Section {
        TextField("例如 192.168.1.8:18794", text: $address)
          .keyboardType(.URL)
          .textInputAutocapitalization(.never)
          .autocorrectionDisabled()
          .accessibilityLabel("服务器地址")
        Toggle("打开 TinyPY 时自动同步", isOn: $automatic)
          .disabled(saved.isEmpty || saved != address)
        Button {
          if saved != address { result = "" }
          saved = address
          sync.start(address)
        } label: {
          HStack {
            Text(saved == address ? "立即同步" : "保存并同步")
            if sync.running { ProgressView() }
          }
        }
        .disabled(!valid || sync.running || !appGroupAvailable)
      } header: {
        Text("TinyPY 同步服务器")
      } footer: {
        if !appGroupAvailable {
          Text("当前安装无法访问键盘的共享目录。")
        } else if !address.isEmpty && !valid {
          Text("请输入局域网或 Tailscale 地址，可带端口号。")
        } else {
          Text("请使用自己的局域网或 Tailscale 服务器。未填写协议时使用 HTTP。")
        }
      }
      if !result.isEmpty {
        Section("上次同步") {
          Text(result)
        }
      }
      Section("同步内容") {
        Label("删词与恢复记录", systemImage: "arrow.uturn.backward")
        Label("自定义短语", systemImage: "text.quote")
        Label("用户词库", systemImage: "book")
        Label("语音热词", systemImage: "mic")
      }
      Section {
        Text("请先为 TinyPY 键盘开启完全访问。删词记录会在打字时更新，自定义短语和用户词库在键盘重新启动后生效。")
          .font(.footnote)
          .foregroundStyle(.secondary)
      }
    }
    .navigationTitle("多设备同步")
    .navigationBarTitleDisplayMode(.inline)
    .onAppear { address = saved }
  }
}
