import SwiftUI
import SwiftUtil

private let sourceRepo = "https://github.com/tinypy-ios/tinypy-ios-app"
private let baseRepo = "https://github.com/fcitx-contrib/fcitx5-ios"

private func getDate() -> String {
  let dateFormatter = DateFormatter()
  dateFormatter.dateStyle = .medium
  dateFormatter.timeStyle = .medium
  dateFormatter.locale = Locale.current
  return dateFormatter.string(from: Date(timeIntervalSince1970: TimeInterval(unixTime)))
}

struct AboutView: View {
  var body: some View {
    List {
      Section("TinyPY 输入方案") {
        Text("拼音方案、英文释义和删词恢复规则都来自 TinyPY 的原作者。")
      }
      Section("隐私") {
        Text("打字内容和英文释义都在本机处理，不会发往任何外部服务器。")
        Text(
          "开启多设备同步后，用户词库、删词与恢复记录、自定义短语和语音热词会同步到你自己的局域网"
            + "或 Tailscale 服务器；不开同步则只留在手机本机。"
        )
        Text(
          "仅在你主动使用语音输入时：选 Google 云端识别，录音和每台设备的匿名安装凭证会经中继服务器"
            + "发给 Google 转文字；选苹果听写时支持离线普通话在本机识别，否则可能发给苹果。"
        )
        Text(
          "语音热词只留在手机本机，仅在开启 AI 润色或多设备同步时发往你自己的局域网或 Tailscale "
            + "服务器（AI 润色同时发送听写文字），不会随 Google 语音识别发送。"
        )
      }
      Section("开源项目") {
        Text("iOS 版本基于 Qijia Liu 开发的 fcitx5-ios（GPL-3.0）。")
        Link("fcitx5-ios 源码", destination: URL(string: baseRepo)!)
        Link("RIME 输入引擎（librime）", destination: URL(string: "https://github.com/rime/librime")!)
        Link("雾凇拼音（rime-ice）", destination: URL(string: "https://github.com/iDvel/rime-ice")!)
        Link("第三方致谢", destination: URL(string: sourceRepo + "/blob/tinypy/CREDITS.md")!)
      }
      Section("iOS 构建") {
        Link(
          "构建提交 · \(commit.prefix(7))",
          destination: URL(string: sourceRepo + "/commit/" + commit)!)
        Text(getDate())
        Text(appGroupAvailable ? "共享存储可用" : "共享存储不可用")
        Link("GPL-3.0 许可", destination: URL(string: sourceRepo + "/blob/tinypy/LICENSE")!)
        Text("遇到 iOS 版问题，请把构建提交和具体现象发给给你链接的人。")
      }
    }
    .frame(maxWidth: UIDevice.current.userInterfaceIdiom == .pad ? 720 : .infinity)
    .frame(maxWidth: .infinity)
    .background(Color(uiColor: .systemGroupedBackground))
    .navigationTitle("关于 TinyPY")
  }
}
