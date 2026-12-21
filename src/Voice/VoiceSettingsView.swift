import SwiftUI
import SwiftUtil

struct VoiceSettingsView: View {
  @State private var relay = TinyPYVoice.useRelay

  var body: some View {
    Form {
      Section {
        Picker("识别方式", selection: $relay) {
          if VoiceRelayConfig.isConfigured {
            Text("Google 云端识别").tag(true)
          }
          Text("苹果听写").tag(false)
        }
        .pickerStyle(.inline)
        .onChange(of: relay) { value in TinyPYVoice.useRelay = value }
      } footer: {
        if relay {
          Text("按住语音键说话，松开后录音会经 Falconshire 服务器发送给 Google。")
        } else {
          Text("轻点语音键打开 TinyPY。说完后点“完成并插入”，再返回原来的输入框。支持离线普通话时在本机识别，否则可能发送给苹果。")
        }
      }
    }
    .navigationTitle("语音识别")
    .onAppear { relay = TinyPYVoice.useRelay }
  }
}
