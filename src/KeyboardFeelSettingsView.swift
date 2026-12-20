import SwiftUI
import SwiftUtil

struct KeyboardFeelSettingsView: View {
  @State private var enabled = true
  @State private var saveFailed = false

  private var setting: URL { appGroup.appendingPathComponent("tinypy.hapticEnabled") }

  var body: some View {
    Form {
      Section {
        Toggle("按键振动", isOn: Binding(get: { enabled }, set: save))
          .disabled(!appGroupAvailable)
      } footer: {
        Text("在系统设置中为 TinyPY 键盘开启“允许完全访问”后，按键时才会轻微振动。")
      }
    }
    .navigationTitle("键盘手感")
    .onAppear {
      guard appGroupAvailable else { return }
      enabled = (try? String(contentsOf: setting, encoding: .utf8)) != "0"
    }
    .alert("未能保存按键振动设置", isPresented: $saveFailed) {
      Button("好", role: .cancel) {}
    }
  }

  private func save(_ value: Bool) {
    do {
      try (value ? "1" : "0").write(to: setting, atomically: true, encoding: .utf8)
      enabled = value
    } catch {
      saveFailed = true
    }
  }
}
