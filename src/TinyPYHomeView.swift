import AVFoundation
import FcitxIpc
import SwiftUI
import SwiftUtil
import UIKit

// TinyPYHomeSwitchState start
enum TinyPYHomeSettingDisplay: Equatable, Sendable {
  case editable
  case savedWithNote(String, interactive: Bool)
  case unreadable(String)
}

enum TinyPYHomeSwitchState {
  static func gloss(
    appGroupAvailable: Bool,
    keyboardEnabled: Bool,
    fullAccess: Bool?
  ) -> TinyPYHomeSettingDisplay {
    if appGroupAvailable && keyboardEnabled && fullAccess == true {
      return .editable
    }
    if !keyboardEnabled {
      return .unreadable("先启用键盘")
    }
    return .unreadable("在键盘里查看或更改")
  }

  static func partOfSpeech(
    appGroupAvailable: Bool,
    keyboardEnabled: Bool,
    fullAccess: Bool?,
    glossEnabled: Bool,
    partOfSpeechEnabled: Bool
  ) -> TinyPYHomeSettingDisplay {
    if appGroupAvailable && keyboardEnabled && fullAccess == true {
      if glossEnabled {
        return .editable
      }
      return .savedWithNote(
        partOfSpeechEnabled
          ? "已打开 · 需先打开「显示英文释义」才会显示"
          : "已关闭 · 需先打开「显示英文释义」才能改",
        interactive: false
      )
    }
    if !keyboardEnabled {
      return .unreadable("先启用键盘")
    }
    if !appGroupAvailable {
      return .unreadable("这个版本里无法更改")
    }
    if fullAccess == false {
      return .unreadable("需完全访问才能查看或更改")
    }
    return .unreadable("确认完全访问后才能查看或更改")
  }

  static func toolbar(
    appGroupAvailable: Bool,
    keyboardEnabled: Bool,
    fullAccess: Bool?,
    showsKeyboardToolbar: Bool
  ) -> TinyPYHomeSettingDisplay {
    if appGroupAvailable && keyboardEnabled && fullAccess == true {
      return .editable
    }
    if !appGroupAvailable {
      return .unreadable("这个版本里无法使用")
    }
    if !keyboardEnabled {
      return .unreadable("先启用键盘")
    }
    if fullAccess == false {
      return .savedWithNote(
        showsKeyboardToolbar
          ? "已打开 · 需完全访问才会出现"
          : "已关闭 · 需完全访问才能改",
        interactive: false
      )
    }
    return .savedWithNote(
      showsKeyboardToolbar
        ? "已打开 · 需确认完全访问"
        : "已关闭 · 确认完全访问后才能改",
      interactive: false
    )
  }

  static func voice(
    appGroupAvailable: Bool,
    relayConfigured: Bool,
    keyboardEnabled: Bool,
    fullAccess: Bool?,
    voiceEnabled: Bool,
    microphoneGranted: Bool
  ) -> TinyPYHomeSettingDisplay {
    if !appGroupAvailable {
      return .savedWithNote("这个版本里不可用", interactive: false)
    }
    if !relayConfigured {
      return .savedWithNote("当前安装包未开启语音服务", interactive: false)
    }
    if !voiceEnabled {
      return .editable
    }
    if !keyboardEnabled {
      return .savedWithNote(
        microphoneGranted
          ? "已打开 · 需先启用键盘并开启完全访问"
          : "已打开 · 需先启用键盘并开启完全访问，录音还需麦克风",
        interactive: true
      )
    }
    if fullAccess == false {
      return .savedWithNote(
        microphoneGranted
          ? "已打开 · 需完全访问才会出现"
          : "已打开 · 需完全访问才会出现，录音还需麦克风",
        interactive: true
      )
    }
    if fullAccess == nil {
      return .savedWithNote(
        microphoneGranted
          ? "已打开 · 需确认完全访问"
          : "已打开 · 需确认完全访问，录音还需麦克风",
        interactive: true
      )
    }
    if !microphoneGranted {
      return .savedWithNote("已打开 · 需允许麦克风才能录音", interactive: true)
    }
    return .editable
  }
}
// TinyPYHomeSwitchState end

// TinyPYHomeSetupState start
enum TinyPYSetupRowTone: Equatable, Sendable {
  case ok
  case attention
  case neutral
  case error
}

enum TinyPYSetupAction: Equatable, Sendable {
  case openSettings
  case checkFullAccess
}

struct TinyPYSetupRow: Equatable, Sendable {
  let title: String
  let detail: String
  let symbol: String
  let tone: TinyPYSetupRowTone
  let accessibilityValue: String
}

enum TinyPYHomeSetupState {
  private static let optionalSummary =
    "可选。不开也能打字、看英文释义和删词。"
    + "语音输入、多设备同步、按键振动、工具栏，以及在 App 里编辑自定义释义和改设置才需要开。"
  private static let disabledDetail =
    "可选。不开也能打字、看英文释义和删词。"
    + "要用语音输入、多设备同步、按键振动、工具栏，或在 App 里编辑自定义释义和改设置，点下面「打开设置」→ 键盘。"

  static func keyboard(enabled: Bool) -> TinyPYSetupRow {
    if enabled {
      return TinyPYSetupRow(
        title: "键盘已启用",
        detail: "",
        symbol: "checkmark.circle.fill",
        tone: .ok,
        accessibilityValue: "已完成"
      )
    }
    return TinyPYSetupRow(
      title: "添加 TinyPY 键盘",
      detail: "点「打开设置」→ 键盘，打开「TinyPY 拼音」",
      symbol: "exclamationmark.circle.fill",
      tone: .attention,
      accessibilityValue: "未启用"
    )
  }

  static func fullAccess(keyboardEnabled: Bool, fullAccess: Bool?) -> TinyPYSetupRow {
    if fullAccess == true {
      return TinyPYSetupRow(
        title: "完全访问已开启",
        detail: "",
        symbol: "checkmark.circle.fill",
        tone: .ok,
        accessibilityValue: "已完成"
      )
    }
    if !keyboardEnabled {
      return TinyPYSetupRow(
        title: "完全访问：未确认",
        detail: optionalSummary,
        symbol: "info.circle",
        tone: .neutral,
        accessibilityValue: "完全访问：未确认"
      )
    }
    if fullAccess == false {
      return TinyPYSetupRow(
        title: "完全访问未开启",
        detail: disabledDetail,
        symbol: "info.circle",
        tone: .neutral,
        accessibilityValue: "未启用"
      )
    }
    return TinyPYSetupRow(
      title: "完全访问：未确认",
      detail: optionalSummary,
      symbol: "info.circle",
      tone: .neutral,
      accessibilityValue: "完全访问：未确认"
    )
  }

  static func primaryAction(keyboardEnabled: Bool, fullAccess: Bool?) -> TinyPYSetupAction {
    if !keyboardEnabled || fullAccess == false {
      return .openSettings
    }
    return .checkFullAccess
  }
}
// TinyPYHomeSetupState end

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
  @Published private(set) var nextWordEnabled = true
  @Published private(set) var showsKeyboardToolbar = false
  @Published private(set) var voiceEnabled = false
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
    var nextWord = true
    for line in lines(in: "next_word_override.txt") {
      let v = line.filter { !$0.isWhitespace }
      if v == "0" || v == "next_word=0" { nextWord = false }
      if v == "1" || v == "next_word=1" { nextWord = true }
    }
    nextWordEnabled = nextWord
  }

  func setGloss(hints: Bool, pos: Bool) {
    let text = "hints=\(hints ? 1 : 0)\npos=\(pos ? 1 : 0)\n"
    if write(text, to: "english_hints_override.txt") {
      glossEnabled = hints
      partOfSpeechEnabled = pos
    }
  }

  func setNextWord(_ enabled: Bool) {
    if write(enabled ? "1\n" : "0\n", to: "next_word_override.txt") {
      nextWordEnabled = enabled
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

private struct TinyPYHeaderBottom: PreferenceKey {
  static let defaultValue: CGFloat = -.infinity

  static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
    value = nextValue()
  }
}

private struct FullAccessPoll: Equatable {
  let inForeground: Bool
  let fullAccess: Bool?
}

struct TinyPYHomeView: View {
  @Environment(\.colorScheme) private var colorScheme
  @StateObject private var model = TinyPYHomeModel()
  @State private var trialText = ""
  @State private var headerScrolledOut = false
  @State private var showingAccessCheck = false
  @State private var restoreAllSnapshot: [DeletedPhrase] = []
  @State private var showingRestoreAll = false
  // The polling loops below stop while the app is in the background: a backgrounded app that
  // keeps changing its views asks the system for scene updates, and on a busy device those can
  // run past the 10-second watchdog. Returning to the foreground refreshes everything anyway.
  @State private var inForeground = UIApplication.shared.applicationState != .background

  var body: some View {
    let glossDisplay = TinyPYHomeSwitchState.gloss(
      appGroupAvailable: appGroupAvailable,
      keyboardEnabled: model.keyboardEnabled,
      fullAccess: model.fullAccess
    )
    let partOfSpeechDisplay = TinyPYHomeSwitchState.partOfSpeech(
      appGroupAvailable: appGroupAvailable,
      keyboardEnabled: model.keyboardEnabled,
      fullAccess: model.fullAccess,
      glossEnabled: model.glossEnabled,
      partOfSpeechEnabled: model.partOfSpeechEnabled
    )
    let setupAction = TinyPYHomeSetupState.primaryAction(
      keyboardEnabled: model.keyboardEnabled,
      fullAccess: model.fullAccess
    )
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
      Section {
        settingRow(
          "显示英文释义",
          display: glossDisplay,
          isOn: Binding(
            get: { model.glossEnabled },
            set: { model.setGloss(hints: $0, pos: model.partOfSpeechEnabled) }
          ),
          identifier: "TinyPYHome-GlossToggle"
        )
        settingRow(
          "显示词性（n. / v.）",
          display: partOfSpeechDisplay,
          isOn: Binding(
            get: { model.partOfSpeechEnabled },
            set: { model.setGloss(hints: model.glossEnabled, pos: $0) }
          ),
          identifier: "TinyPYHome-PartOfSpeechToggle"
        )
        NavigationLink {
          UserGlossView(canEdit: model.canEditSharedData, fullAccess: model.fullAccess)
        } label: {
          Text("自定义释义")
        }
        .accessibilityIdentifier("TinyPYHome-UserGloss")
        settingRow(
          "词后联想",
          display: glossDisplay,
          isOn: Binding(
            get: { model.nextWordEnabled },
            set: { model.setNextWord($0) }
          ),
          identifier: "TinyPYHome-NextWordToggle"
        )
      } header: {
        Text("候选与释义")
      } footer: {
        if !model.canEditSharedData {
          HStack(alignment: .firstTextBaseline, spacing: 8) {
            Label("需要完全访问才能在这里改。", systemImage: "lock.fill")
              .foregroundStyle(.secondary)
            if setupAction == .openSettings {
              Button("打开设置 ›") { openAppSettings() }
                .foregroundStyle(.tint)
                .fixedSize()
            } else {
              Button("去确认 ›") { showingAccessCheck = true }
                .foregroundStyle(.tint)
                .fixedSize()
            }
          }
        }
      }
      voiceSection
      Section {
        NavigationLink("多设备同步", destination: SyncSettingsView())
      }
      deletedPhrasesSection
      moreSection
    }
    .listStyle(.insetGrouped)
    .frame(maxWidth: UIDevice.current.userInterfaceIdiom == .pad ? 720 : .infinity)
    .frame(maxWidth: .infinity)
    .background(Color(uiColor: .systemGroupedBackground))
    .coordinateSpace(name: "TinyPYHomeList")
    .onPreferenceChange(TinyPYHeaderBottom.self) { [scrolled = $headerScrolledOut] bottom in
      scrolled.wrappedValue = bottom <= 0
    }
    .navigationTitle(Text(verbatim: "TinyPY"))
    .navigationBarTitleDisplayMode(.inline)
    .toolbar {
      ToolbarItem(placement: .principal) {
        if headerScrolledOut {
          Text(verbatim: "TinyPY").font(.headline)
        } else {
          Color.clear.frame(width: 1, height: 1).accessibilityHidden(true)
        }
      }
    }
    .onAppear { model.refresh() }
    .task(id: FullAccessPoll(inForeground: inForeground, fullAccess: model.fullAccess)) {
      guard appGroupAvailable, inForeground else { return }
      while model.fullAccess == nil && !Task.isCancelled {
        model.refreshFullAccess()
        try? await Task.sleep(nanoseconds: 1_000_000_000)
      }
    }
    .onReceive(
      NotificationCenter.default.publisher(for: UIApplication.willEnterForegroundNotification)
    ) { _ in
      inForeground = true
      model.invalidateFullAccess()
      model.refresh()
      showingRestoreAll = false
    }
    .onReceive(
      NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)
    ) { _ in
      model.refresh()
    }
    .onReceive(
      NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)
    ) { _ in
      inForeground = false
    }
    .task(id: inForeground) {
      guard inForeground else { return }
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

  private var brandHeader: some View {
    HStack(alignment: .center, spacing: 12) {
      // Loose PNGs (TinyPYSeal@2x/@3x) in the bundle: SwiftUI's Image(_:) only reads asset
      // catalogs and drew nothing; UIImage(named:) finds them. Placed inside a Section header
      // rather than a grouped row so iOS 26+'s insetGrouped cell corner clip never slices its
      // leading edge, and clipped to the 22.3% continuous squircle matching the Home Screen icon.
      Image(uiImage: UIImage(named: "TinyPYSeal") ?? UIImage()).resizable()
        .frame(width: 56, height: 56)
        .clipShape(RoundedRectangle(cornerRadius: 12.5, style: .continuous))
        .accessibilityHidden(true)
      VStack(alignment: .leading, spacing: 2) {
        Text(verbatim: "TinyPY").font(.largeTitle.bold())
          .foregroundStyle(.primary)
          .accessibilityAddTraits(.isHeader)
        Text("带英文释义的拼音键盘").font(.subheadline)
          .foregroundStyle(.secondary)
      }
    }
    .textCase(nil)
    .padding(.top, 4)
    .background {
      GeometryReader { geometry in
        Color.clear.preference(
          key: TinyPYHeaderBottom.self,
          value: geometry.frame(in: .named("TinyPYHomeList")).maxY)
      }
    }
  }

  @ViewBuilder
  private func settingRow(
    _ title: String,
    display: TinyPYHomeSettingDisplay,
    isOn: Binding<Bool>,
    identifier: String
  ) -> some View {
    switch display {
    case .editable:
      Toggle(title, isOn: isOn)
        .accessibilityIdentifier(identifier)
    case .savedWithNote(let note, let interactive):
      Toggle(isOn: isOn) {
        VStack(alignment: .leading, spacing: 2) {
          Text(title)
          Text(note)
            .font(.footnote)
            .foregroundStyle(.secondary)
        }
      }
      .tint(Color(uiColor: .systemGray))
      .disabled(!interactive)
      .accessibilityIdentifier(identifier)
    case .unreadable(let note):
      VStack(alignment: .leading, spacing: 2) {
        Text(title)
        Text(note)
          .font(.footnote)
          .foregroundStyle(.secondary)
      }
      .accessibilityElement(children: .combine)
      .accessibilityValue(note)
      .accessibilityIdentifier(identifier)
    }
  }

  private var setupSection: some View {
    let confirmed = model.fullAccess == true
    let keyboardRow = TinyPYHomeSetupState.keyboard(enabled: model.keyboardEnabled)
    let fullAccessRow = TinyPYHomeSetupState.fullAccess(
      keyboardEnabled: model.keyboardEnabled,
      fullAccess: model.fullAccess
    )
    let fullAccessTitle =
      confirmed ? "完全访问已开启" : (model.fullAccess == false ? "完全访问未开启" : "完全访问：未确认")
    return Section {
      setupStep(
        keyboardRow.title,
        path: keyboardRow.detail,
        symbol: keyboardRow.symbol,
        tone: keyboardRow.tone,
        accessibilityValue: keyboardRow.accessibilityValue,
        identifier: model.keyboardEnabled
          ? "TinyPYHome-KeyboardEnabled" : "TinyPYHome-KeyboardStep")
      setupStep(
        fullAccessTitle,
        path: fullAccessRow.detail,
        symbol: fullAccessRow.symbol,
        tone: fullAccessRow.tone,
        accessibilityValue: fullAccessRow.accessibilityValue,
        identifier: "TinyPYHome-FullAccessStep")
      if !model.keyboardEnabled || model.fullAccess == false {
        Button("打开设置") { openAppSettings() }
          .accessibilityIdentifier("TinyPYHome-OpenSettings")
      } else {
        Button(confirmed ? "检查完全访问" : "去确认") { showingAccessCheck = true }
          .accessibilityIdentifier("TinyPYHome-CheckFullAccess")
      }
    } header: {
      VStack(alignment: .leading, spacing: 20) {
        brandHeader
        Text("启用键盘")
      }
    }
  }

  private func openAppSettings() {
    if let url = URL(string: UIApplication.openSettingsURLString) {
      UIApplication.shared.open(url)
    }
  }

  private func setupStep(
    _ title: String,
    path: String,
    symbol: String,
    tone: TinyPYSetupRowTone,
    accessibilityValue: String,
    identifier: String
  ) -> some View {
    let secondary =
      colorScheme == .dark
      ? Color(red: 152 / 255, green: 152 / 255, blue: 159 / 255)
      : Color(red: 108 / 255, green: 108 / 255, blue: 112 / 255)
    let symbolColor: Color
    switch tone {
    case .ok:
      symbolColor = .green
    case .attention:
      symbolColor =
        colorScheme == .dark
        ? Color(red: 1, green: 159 / 255, blue: 10 / 255)
        : Color(red: 178 / 255, green: 80 / 255, blue: 0)
    case .neutral:
      symbolColor = secondary
    case .error:
      symbolColor = .red
    }
    return HStack(alignment: .firstTextBaseline, spacing: 12) {
      Image(systemName: symbol)
        .foregroundStyle(symbolColor)
        .accessibilityHidden(true)
      VStack(alignment: .leading, spacing: 4) {
        Text(title)
        if !path.isEmpty {
          Text(path).font(.subheadline).foregroundStyle(secondary)
        }
      }
    }
    .accessibilityElement(children: .combine)
    .accessibilityValue(accessibilityValue)
    .accessibilityIdentifier(identifier)
  }

  private var deletedPhrasesSection: some View {
    Section {
      if !appGroupAvailable {
        Text("这个版本里，应用和键盘各存各的数据。")
          .foregroundStyle(.secondary)
          .accessibilityIdentifier("TinyPYHome-SharedDataUnavailable")
      } else {
        if model.deletedPhrases.isEmpty {
          Text("还没有删掉的词。")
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
    } header: {
      Text("删掉的词")
    } footer: {
      Text(
        model.fullAccess == true
          ? "在键盘上把这个词逐字再打两遍，就会恢复。"
          : "在键盘上把这个词逐字再打两遍，就会恢复。没开完全访问时，键盘用自己的记录。"
      )
    }
  }

  private var voiceSection: some View {
    let voiceAvailable = appGroupAvailable
    let voiceDisplay = TinyPYHomeSwitchState.voice(
      appGroupAvailable: appGroupAvailable,
      relayConfigured: true,
      keyboardEnabled: model.keyboardEnabled,
      fullAccess: model.fullAccess,
      voiceEnabled: model.voiceEnabled,
      microphoneGranted: model.microphonePermission == .granted
    )
    return Section("语音输入") {
      settingRow(
        "显示语音键",
        display: voiceDisplay,
        isOn: Binding(
          get: { voiceAvailable ? model.voiceEnabled : false },
          set: { model.setVoiceEnabled($0) }
        ),
        identifier: "TinyPYHome-VoiceToggle"
      )
      NavigationLink("语音识别") { VoiceSettingsView() }
      NavigationLink("语音纠错与润色", destination: VoiceTextSettingsView())
      Text("空格键左边是 TinyPY 的语音键。开启完全访问后可用。右下角是苹果听写。")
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
        if model.microphonePermission == .denied {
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
    let toolbarDisplay = TinyPYHomeSwitchState.toolbar(
      appGroupAvailable: appGroupAvailable,
      keyboardEnabled: model.keyboardEnabled,
      fullAccess: model.fullAccess,
      showsKeyboardToolbar: model.showsKeyboardToolbar
    )
    return Section("更多") {
      settingRow(
        "键盘上方显示工具栏",
        display: toolbarDisplay,
        isOn: Binding(
          get: { model.showsKeyboardToolbar },
          set: { model.setKeyboardToolbar($0) }
        ),
        identifier: "TinyPYHome-KeyboardToolbarToggle"
      )
      NavigationLink("键盘手感", destination: KeyboardFeelSettingsView())
      ConfigLinkView(title: "剪贴板", uri: "fcitx://config/addon/iosfrontend/Clipboard")
        .accessibilityIdentifier("TinyPYHome-More-Clipboard")
      NavigationLink("数据管理", destination: DataManagerView())
        .accessibilityIdentifier("TinyPYHome-More-DataManager")
      NavigationLink("向键盘传输配置", destination: SyncConfigView())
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
