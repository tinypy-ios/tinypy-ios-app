import SwiftUI
import SwiftUtil

private let sourceRepo = "https://github.com/washingtonshao-web/tinypy-ios-app"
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
        Text("TinyPY 作者：拼音方案、英文释义、删词与恢复规则。")
      }
      Section("开源项目") {
        Text("iOS 移植基于 Qijia Liu 开发的 fcitx5-ios（GPL-3.0）。")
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
        Text("遇到 iOS 版问题，请把构建编号和现象发给发包人。")
      }
    }
    .navigationTitle("关于 TinyPY")
  }
}
