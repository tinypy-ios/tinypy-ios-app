import AVFoundation
import FcitxIpc
import SwiftUI
import SwiftUtil
import UIKit

private struct DeletedPhrase: Identifiable, Equatable {
  let code: String
  let word: String

  var id: String { "\(code)\t\(word)" }
}

@MainActor
private final class TinyPYHomeModel: ObservableObject {
  @Published private(set) var keyboardEnabled = false
  @Published private(set) var fullAccess: Bool?
  @Published private(set) var glossEnabled = true
  @Published private(set) var partOfSpeechEnabled = true
  @Published private(set) var showsKeyboardToolbar = false
  @Published private(set) var voiceEnabled = true
  @Published private(set) var microphonePermission: AVAudioSession.RecordPermission = .undetermined
  @Published private(set) var deletedPhrases: [DeletedPhrase] = []
  @Published private(set) var pendingRestoreIDs = Set<String>()
  @Published private(set) var restorePending = false
  @Published var showingWriteError = false

  private let directory = appGroupData.appendingPathComponent("rime", isDirectory: true)
  private let keyboardIdentifier = Bundle(
    url: appBundleUrl.appendingPathComponent(
      "PlugIns/Rime.appex"))?.bundleIdentifier
  private var fullAccessCheckStarted = Date()

  var canEditSharedData: Bool {
    appGroupAvailable && keyboardEnabled && fullAccess == true
  }

  func invalidateFullAccess() {
    fullAccessCheckStarted = Date()
    fullAccess = nil
  }

  func refreshFullAccess() {
    guard keyboardEnabled, fullAccess == nil,
      tinyPYFullAccessSeen(since: fullAccessCheckStarted)
    else { return }
    fullAccess = true
  }

  func setFullAccess(_ allowed: Bool) {
    if !allowed { recordTinyPYFullAccess(false) }
    fullAccess = allowed
  }

  func refresh() {
    keyboardEnabled =
      keyboardIdentifier.map { identifier in
        UITextInputMode.activeInputModes.contains { mode in
          guard mode.responds(to: NSSelectorFromString("identifier")),
            let modeID = mode.value(forKey: "identifier") as? String
          else { return false }
          return modeID == identifier || modeID.hasPrefix(identifier + ".")
        }
      } ?? false
    if !keyboardEnabled {
      fullAccess = nil
    }
    refreshFullAccess()
    if appGroupAvailable {
      refreshGlossSettings()
      showsKeyboardToolbar = isTinyPYToolbarEnabled()
      refreshDeletedPhrases()
      voiceEnabled = TinyPYVoice.enabled
      microphonePermission = AVAudioSession.sharedInstance().recordPermission
    }
  }

  func setVoiceEnabled(_ enabled: Bool) {
    TinyPYVoice.setEnabled(enabled)
    voiceEnabled = enabled
  }

  func requestMicrophone() {
    Task {
      _ = await VoiceRecorder.shared.requestPermission()
      microphonePermission = AVAudioSession.sharedInstance().recordPermission
    }
  }

  private func lines(in file: String) -> [Substring] {
    let url = directory.appendingPathComponent(file)
    return (try? String(contentsOf: url, encoding: .utf8))?
      .split(whereSeparator: \.isNewline) ?? []
  }

  private func refreshGlossSettings() {
    var hints = true
    var pos = true
    for line in lines(in: "english_hints_override.txt") {
      switch line.filter({ !$0.isWhitespace }) {
      case "0", "hints=0": hints = false
      case "1", "hints=1": hints = true
      case "pos=0": pos = false
      case "pos=1": pos = true
      default: break
      }
    }
    glossEnabled = hints
    partOfSpeechEnabled = pos
  }

  func setGloss(hints: Bool, pos: Bool) {
    let text = "hints=\(hints ? 1 : 0)\npos=\(pos ? 1 : 0)\n"
    if write(text, to: "english_hints_override.txt") {
      glossEnabled = hints
      partOfSpeechEnabled = pos
    }
  }

  func setKeyboardToolbar(_ enabled: Bool) {
    if write(enabled ? "1\n" : "0\n", to: tinyPYToolbarOverrideFile) {
      showsKeyboardToolbar = enabled
    }
  }

  func refreshDeletedPhrases() {
    guard appGroupAvailable else { return }
    let rows = lines(in: "deleted_phrases.tsv")
    let phrases = parseDeletedPhrases(rows).reversed().reduce(into: [DeletedPhrase]()) {
      result, phrase in
      if !result.contains(where: { $0.id == phrase.id }) { result.append(phrase) }
    }
    if deletedPhrases != phrases { deletedPhrases = phrases }
    let pendingIDs = restoreRequests()
    if pendingRestoreIDs != pendingIDs { pendingRestoreIDs = pendingIDs }
    let pending = !pendingIDs.isEmpty
    if restorePending != pending { restorePending = pending }
  }

  func restore(_ phrases: [DeletedPhrase]) {
    refreshDeletedPhrases()
    guard canEditSharedData, !phrases.isEmpty else { return }
    var requests = restoreRequests()
    requests.formUnion(phrases.map(\.id))
    let text =
      (["# RimeInput-RestoreRequests-v1"] + requests.sorted()).joined(separator: "\n")
      + "\n"
    guard write(text, to: "deleted_phrases.restore") else { return }
    requestReload()
    refreshDeletedPhrases()
  }

  private func parseDeletedPhrases(_ rows: [Substring]) -> [DeletedPhrase] {
    rows.compactMap { line in
      guard !line.hasPrefix("#") else { return nil }
      let fields = line.split(separator: "\t", omittingEmptySubsequences: false)
      guard (2...3).contains(fields.count), !fields[0].isEmpty, !fields[1].isEmpty else {
        return nil
      }
      return DeletedPhrase(code: String(fields[0]), word: String(fields[1]))
    }
  }

  private func restoreRequests() -> Set<String> {
    ["deleted_phrases.restore", "deleted_phrases.restore.claimed"].reduce(into: Set<String>()) {
      result, file in
      for line in lines(in: file) where !line.hasPrefix("#") && line.contains("\t") {
        result.insert(String(line))
      }
    }
  }

  func isRestorePending(_ phrase: DeletedPhrase) -> Bool {
    pendingRestoreIDs.contains(phrase.id)
  }

  private func write(_ text: String, to file: String) -> Bool {
    guard canEditSharedData else { return false }
    do {
      try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
      try Data(text.utf8).write(to: directory.appendingPathComponent(file), options: .atomic)
      return true
    } catch {
      FCITX_ERROR("Failed to save TinyPY home data: \(error)")
      showingWriteError = true
      return false
    }
  }
}

struct TinyPYHomeView: View {
  @StateObject private var model = TinyPYHomeModel()
  @State private var trialText = ""
  @State private var showingAccessCheck = false
  @State private var restoreAllSnapshot: [DeletedPhrase] = []
  @State private var showingRestoreAll = false

  var body: some View {
    let canEditPartOfSpeech = model.canEditSharedData && model.glossEnabled
    List {
      setupSection
      Section("试一试") {
        VStack(alignment: .leading, spacing: 6) {
          TextField("在这里试打：pingguo", text: $trialText)
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .accessibilityIdentifier("TinyPYHome-TrialField")
          if model.keyboardEnabled {
            Text("长按地球键，选「TinyPY 拼音」。")
              .font(.footnote)
              .foregroundStyle(.secondary)
          }
        }
      }
      Section("英文释义") {
        Toggle(
          "显示英文释义",
          isOn: Binding(
            get: { model.glossEnabled },
            set: { model.setGloss(hints: $0, pos: model.partOfSpeechEnabled) })
        )
        .tint(model.canEditSharedData ? nil : Color(uiColor: .systemGray))
        .disabled(!model.canEditSharedData)
        .accessibilityIdentifier("TinyPYHome-GlossToggle")
        Toggle(
          "显示词性（n. / v.）",
          isOn: Binding(
            get: { model.partOfSpeechEnabled },
            set: { model.setGloss(hints: model.glossEnabled, pos: $0) })
        )
        .tint(canEditPartOfSpeech ? nil : Color(uiColor: .systemGray))
        .disabled(!canEditPartOfSpeech)
        .accessibilityIdentifier("TinyPYHome-PartOfSpeechToggle")
        if model.canEditSharedData && !model.glossEnabled {
          Text("先打开「显示英文释义」。")
            .font(.footnote)
            .foregroundStyle(.secondary)
        }
        sharedControlNote
        NavigationLink {
          UserGlossView(canEdit: model.canEditSharedData, fullAccess: model.fullAccess)
        } label: {
          Text("自定义释义")
        }
        .accessibilityIdentifier("TinyPYHome-UserGloss")
      }
      voiceSection
      deletedPhrasesSection
      moreSection
    }
    .listStyle(.insetGrouped)
    .navigationTitle(Text(verbatim: "TinyPY"))
    .navigationBarTitleDisplayMode(.large)
    .onAppear { model.refresh() }
    .task(id: model.fullAccess) {
      guard appGroupAvailable else { return }
      while model.fullAccess == nil && !Task.isCancelled {
        model.refreshFullAccess()
        try? await Task.sleep(nanoseconds: 1_000_000_000)
      }
    }
    .onReceive(
      NotificationCenter.default.publisher(for: UIApplication.willEnterForegroundNotification)
    ) { _ in
      model.invalidateFullAccess()
      model.refresh()
      showingRestoreAll = false
    }
    .onReceive(
      NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)
    ) { _ in
      model.refresh()
    }
    .task {
      while !Task.isCancelled {
        model.refreshDeletedPhrases()
        try? await Task.sleep(nanoseconds: 750_000_000)
      }
    }
    .sheet(isPresented: $showingAccessCheck) {
      TinyPYAccessCheckView(
        onResult: { allowed in
          model.setFullAccess(allowed)
          showingAccessCheck = false
        })
    }
    .alert("恢复全部已删除的词？", isPresented: $showingRestoreAll) {
      Button("取消", role: .cancel) {}
      Button("全部恢复", role: .destructive) { model.restore(restoreAllSnapshot) }
        .disabled(!model.canEditSharedData)
        .accessibilityIdentifier("TinyPYHome-ConfirmRestoreAll")
    } message: {
      Text("这些词会在你下次用 TinyPY 打字时回来。")
    }
    .alert("未能保存，请重试。", isPresented: $model.showingWriteError) {
      Button("好", role: .cancel) {}
    }
  }

  private var setupSection: some View {
    let fullAccessTitle: String
    let fullAccessHint: String
    switch model.fullAccess {
    case true?:
      fullAccessTitle = "完全访问已开启"
      fullAccessHint = ""
    case false?:
      fullAccessTitle = "完全访问未开启"
      // 「打开设置」opens TinyPY's own Settings page; its 键盘 row holds both switches.
      fullAccessHint = "点「打开设置」→ 键盘，打开「允许完全访问」"
    case nil:
      if model.keyboardEnabled {
        fullAccessTitle = "完全访问 · 等键盘回应"
        fullAccessHint = "点下面的「试一试」，再选「TinyPY 拼音」。"
      } else {
        fullAccessTitle = "完全访问 · 等待添加键盘"
        fullAccessHint = "先添加 TinyPY 键盘。"
      }
    }
    return Section("启用键盘") {
      setupStep(
        model.keyboardEnabled ? "键盘已启用" : "添加 TinyPY 键盘",
        path: model.keyboardEnabled ? "" : "点「打开设置」→ 键盘，打开「TinyPY 拼音」",
        complete: model.keyboardEnabled,
        identifier: model.keyboardEnabled
          ? "TinyPYHome-KeyboardEnabled" : "TinyPYHome-KeyboardStep")
      setupStep(
        fullAccessTitle,
        path: fullAccessHint,
        complete: model.fullAccess,
        identifier: "TinyPYHome-FullAccessStep")
      if model.fullAccess == false {
        Text("不开完全访问也能打字。键盘会用自己的词库和删词记录。")
          .font(.footnote)
          .foregroundStyle(.secondary)
      }
      if !model.keyboardEnabled || model.fullAccess != true {
        Button("打开设置") {
          if let url = URL(string: UIApplication.openSettingsURLString) {
            UIApplication.shared.open(url)
          }
        }
        .accessibilityIdentifier("TinyPYHome-OpenSettings")
      }
      Button("检查完全访问") { showingAccessCheck = true }
        .accessibilityIdentifier("TinyPYHome-CheckFullAccess")
    }
  }

  private func setupStepIcon(_ complete: Bool?) -> String {
    guard let complete else { return "ellipsis.circle" }
    return complete ? "checkmark.circle.fill" : "circle"
  }

  private func setupStep(
    _ title: String,
    path: String,
    complete: Bool?,
    identifier: String
  ) -> some View {
    HStack(alignment: .firstTextBaseline, spacing: 12) {
      Image(systemName: setupStepIcon(complete))
        .foregroundStyle(complete == true ? Color.green : Color.secondary)
        .accessibilityHidden(true)
      VStack(alignment: .leading, spacing: 4) {
        Text(title)
        if !path.isEmpty {
          Text(path).font(.footnote).foregroundStyle(.secondary)
        }
      }
    }
    .accessibilityElement(children: .combine)
    .accessibilityValue(complete.map { $0 ? "已完成" : "未启用" } ?? title)
    .accessibilityIdentifier(identifier)
  }

  private var deletedPhrasesSection: some View {
    Section("共享删词记录") {
      if !appGroupAvailable {
        Text("这个版本里，应用和键盘各存各的数据。")
          .foregroundStyle(.secondary)
          .accessibilityIdentifier("TinyPYHome-SharedDataUnavailable")
      } else {
        if !model.canEditSharedData {
          Text("没开完全访问时，键盘用自己的删词记录。")
            .font(.footnote)
            .foregroundStyle(.secondary)
          sharedControlNote
        }
        Text("在键盘上逐字打两遍就能恢复：用 `ping` 选「苹」，8 秒内再用 `guo` 选「果」。两遍之间不用赶。")
          .font(.footnote)
          .foregroundStyle(.secondary)
        if model.deletedPhrases.isEmpty {
          Text("还没有共享的删词记录。")
            .foregroundStyle(.secondary)
            .accessibilityIdentifier("TinyPYHome-DeletedEmpty")
        } else {
          ForEach(model.deletedPhrases) { phrase in
            HStack {
              VStack(alignment: .leading, spacing: 2) {
                Text(phrase.word)
                Text(phrase.code).font(.footnote).foregroundStyle(.secondary)
                if model.isRestorePending(phrase) {
                  Text("待恢复").font(.footnote).foregroundStyle(.secondary)
                }
              }
              Spacer()
              Button(model.isRestorePending(phrase) ? "待恢复" : "恢复") {
                model.restore([phrase])
              }
              .buttonStyle(.borderless)
              .disabled(!model.canEditSharedData)
              .accessibilityLabel("恢复\(phrase.word)，\(phrase.code)")
              .accessibilityIdentifier("TinyPYHome-Restore-\(phrase.code)-\(phrase.word)")
            }
          }
          Button(model.restorePending ? "待恢复" : "全部恢复", role: .destructive) {
            restoreAllSnapshot = model.deletedPhrases
            showingRestoreAll = true
          }
          .disabled(!model.canEditSharedData)
          .accessibilityIdentifier("TinyPYHome-RestoreAll")
          if model.restorePending && model.canEditSharedData {
            Text("下次用 TinyPY 打字时，这些词就能用了。")
              .font(.footnote)
              .foregroundStyle(.secondary)
              .accessibilityIdentifier("TinyPYHome-RestorePending")
          }
        }
      }
    }
  }

  private var sharedControlNote: some View {
    TinyPYSharedControlNote(fullAccess: model.fullAccess, canEdit: model.canEditSharedData)
  }

  private var voiceSection: some View {
    Section("语音输入") {
      Toggle(
        "显示语音键",
        isOn: Binding(
          get: { model.voiceEnabled },
          set: { model.setVoiceEnabled($0) }))
        .disabled(!appGroupAvailable || !VoiceRelayConfig.isConfigured)
        .accessibilityIdentifier("TinyPYHome-VoiceToggle")
      Text("按住键盘上的麦克风说话，松开出字；声音发到 Falconshire 服务器用 Google 识别，不保存。")
        .font(.footnote)
        .foregroundStyle(.secondary)
      HStack {
        Text(model.microphonePermission == .granted ? "麦克风已允许" : "麦克风未允许")
        Spacer()
        if model.microphonePermission != .granted {
          Button("允许麦克风") { model.requestMicrophone() }
            .buttonStyle(.borderless)
            .accessibilityIdentifier("TinyPYHome-RequestMicrophone")
        }
        if model.microphonePermission == .denied || model.microphonePermission == .restricted {
          Button("打开设置") {
            guard let url = URL(string: UIApplication.openSettingsURLString) else { return }
            UIApplication.shared.open(url)
          }
            .buttonStyle(.borderless)
            .accessibilityIdentifier("TinyPYHome-OpenMicrophoneSettings")
        }
      }
    }
  }

  private var moreSection: some View {
    Section("更多") {
      Toggle(
        "键盘上方显示工具栏",
        isOn: Binding(
          get: { model.showsKeyboardToolbar },
          set: { model.setKeyboardToolbar($0) })
      )
      .tint(model.canEditSharedData ? nil : Color(uiColor: .systemGray))
      .disabled(!model.canEditSharedData)
      .accessibilityIdentifier("TinyPYHome-KeyboardToolbarToggle")
      sharedControlNote
      ConfigLinkView(title: "剪贴板", uri: "fcitx://config/addon/iosfrontend/Clipboard")
        .accessibilityIdentifier("TinyPYHome-More-Clipboard")
      NavigationLink("数据管理", destination: DataManagerView())
        .accessibilityIdentifier("TinyPYHome-More-DataManager")
      NavigationLink("同步配置", destination: SyncConfigView())
        .accessibilityIdentifier("TinyPYHome-More-SyncConfig")
      NavigationLink("关于", destination: AboutView())
        .accessibilityIdentifier("TinyPYHome-More-About")
      ConfigLinkView(title: "高级设置", uri: globalConfigUri)
        .accessibilityIdentifier("TinyPYHome-More-AdvancedSettings")
    }
  }
}

private struct TinyPYAccessCheckView: View {
  let onResult: (Bool) -> Void
  @Environment(\.dismiss) private var dismiss
  @FocusState private var focused: Bool
  @State private var probe: TinyPYFullAccessProbe
  @State private var probeText: String

  init(onResult: @escaping (Bool) -> Void) {
    self.onResult = onResult
    let probe = TinyPYFullAccessProbe()
    _probe = State(initialValue: probe)
    _probeText = State(initialValue: probe.text)
  }

  var body: some View {
    NavigationStack {
      Form {
        HStack(spacing: 12) {
          ProgressView()
            .accessibilityHidden(true)
          VStack(alignment: .leading, spacing: 4) {
            Text("正在等键盘回答…")
            Text("键盘不是 TinyPY 的话，长按地球键，选「TinyPY 拼音」。")
              .font(.footnote)
              .foregroundStyle(.secondary)
          }
        }
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("TinyPYAccessWaiting")
        .overlay {
          TextField("检查完全访问", text: $probeText)
            .focused($focused)
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .opacity(0)
            .accessibilityHidden(true)
            .onChange(of: probeText) { value in
              if let allowed = probe.result(in: value) {
                onResult(allowed)
              } else if value != probe.text {
                let newProbe = TinyPYFullAccessProbe()
                probe = newProbe
                probeText = newProbe.text
              }
            }
        }
      }
      .navigationTitle("检查完全访问")
      .navigationBarTitleDisplayMode(.inline)
      .toolbar {
        ToolbarItem(placement: .cancellationAction) {
          Button("取消") { dismiss() }
            .accessibilityIdentifier("TinyPYHome-CancelAccessCheck")
        }
      }
    }
    .task { focused = true }
  }
}
