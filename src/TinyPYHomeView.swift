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

private struct TinyPYHeaderBottom: PreferenceKey {
  static let defaultValue: CGFloat = -.infinity

  static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) {
    value = nextValue()
  }
}

struct TinyPYHomeView: View {
  @Environment(\.colorScheme) private var colorScheme
  @StateObject private var model = TinyPYHomeModel()
  @State private var trialText = ""
  @State private var headerScrolledOut = false
  @State private var showingAccessCheck = false
  @State private var restoreAllSnapshot: [DeletedPhrase] = []
  @State private var showingRestoreAll = false

  var body: some View {
    let canEditPartOfSpeech = model.canEditSharedData && model.glossEnabled
    let posLockedNote = model.canEditSharedData ? "先开释义" : "需完全访问"
    List {
      brandHeader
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
        glossToggle(
          "显示英文释义", enabled: model.canEditSharedData,
          isOn: Binding(
            get: { model.glossEnabled },
            set: { model.setGloss(hints: $0, pos: model.partOfSpeechEnabled) })
        )
        .accessibilityIdentifier("TinyPYHome-GlossToggle")
        glossToggle(
          "显示词性（n. / v.）", enabled: canEditPartOfSpeech, lockedNote: posLockedNote,
          isOn: Binding(
            get: { model.partOfSpeechEnabled },
            set: { model.setGloss(hints: model.glossEnabled, pos: $0) })
        )
        .accessibilityIdentifier("TinyPYHome-PartOfSpeechToggle")
        if model.canEditSharedData && !model.glossEnabled {
          Text("先打开「显示英文释义」。")
            .font(.footnote)
            .foregroundStyle(.secondary)
        }
        NavigationLink {
          UserGlossView(canEdit: model.canEditSharedData, fullAccess: model.fullAccess)
        } label: {
          Text("自定义释义")
        }
        .accessibilityIdentifier("TinyPYHome-UserGloss")
      } header: {
        Text("英文释义")
      } footer: {
        if !model.canEditSharedData {
          HStack(alignment: .firstTextBaseline, spacing: 8) {
            Label("需要完全访问才能改。", systemImage: "lock.fill")
              .foregroundStyle(.secondary)
            Button("去确认 ›") { showingAccessCheck = true }
              .foregroundStyle(.tint)
              .fixedSize()
          }
        }
      }
      voiceSection
      deletedPhrasesSection
      moreSection
    }
    .listStyle(.insetGrouped)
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

  private var brandHeader: some View {
    HStack(alignment: .center, spacing: 12) {
      // Loose PNGs (TinyPYSeal@2x/@3x) in the bundle: SwiftUI's Image(_:) only reads asset
      // catalogs and drew nothing; UIImage(named:) finds them.
      Image(uiImage: UIImage(named: "TinyPYSeal") ?? UIImage()).resizable()
        .frame(width: 56, height: 56)
        .accessibilityHidden(true)
      VStack(alignment: .leading, spacing: 2) {
        Text(verbatim: "TinyPY").font(.largeTitle.bold())
          .accessibilityAddTraits(.isHeader)
        Text("带英文释义的拼音键盘").font(.subheadline)
          .foregroundStyle(.secondary)
      }
    }
    .listRowBackground(Color.clear)
    .listRowSeparator(.hidden)
    .listRowInsets(EdgeInsets())
    .background {
      GeometryReader { geometry in
        Color.clear.preference(
          key: TinyPYHeaderBottom.self,
          value: geometry.frame(in: .named("TinyPYHomeList")).maxY)
      }
    }
  }

  private func toggleStateText(_ on: Bool, enabled: Bool, lockedNote: String) -> String {
    let state = on ? "开" : "关"
    return enabled ? state : state + " · " + lockedNote
  }

  private func glossToggle(
    _ title: String, enabled: Bool, lockedNote: String = "在键盘里改", isOn: Binding<Bool>
  ) -> some View {
    Toggle(isOn: isOn) {
      HStack(spacing: 8) {
        Text(title)
        Spacer(minLength: 0)
        // Greyed without Full Access: say where it can still be changed, so "开" is not
        // read as permission already granted.
        Text(toggleStateText(isOn.wrappedValue, enabled: enabled, lockedNote: lockedNote))
          .font(.body)
          .foregroundStyle(.secondary)
          .accessibilityHidden(true)
      }
    }
    .tint(enabled ? nil : Color(uiColor: .systemGray))
    .disabled(!enabled)
  }

  private var setupSection: some View {
    let confirmed = model.fullAccess == true
    let fullAccessHint: String
    if confirmed {
      fullAccessHint = ""
    } else if !model.keyboardEnabled {
      fullAccessHint = "先添加 TinyPY 键盘。"
    } else if model.fullAccess == false {
      fullAccessHint = "在系统设置的「键盘」里打开「允许完全访问」，再点「去确认」。"
    } else {
      fullAccessHint = "点下面的「去确认」，在键盘里打一个字就行。"
    }
    return Section("启用键盘") {
      setupStep(
        model.keyboardEnabled ? "键盘已启用" : "添加 TinyPY 键盘",
        path: model.keyboardEnabled ? "" : "点「打开设置」→ 键盘，打开「TinyPY 拼音」",
        complete: model.keyboardEnabled,
        identifier: model.keyboardEnabled
          ? "TinyPYHome-KeyboardEnabled" : "TinyPYHome-KeyboardStep")
      setupStep(
        confirmed ? "完全访问已开启" : (model.fullAccess == false ? "完全访问未开启" : "完全访问：未确认"),
        path: fullAccessHint,
        complete: model.fullAccess,
        identifier: "TinyPYHome-FullAccessStep")
      if !model.keyboardEnabled {
        Button("打开设置") {
          if let url = URL(string: UIApplication.openSettingsURLString) {
            UIApplication.shared.open(url)
          }
        }
        .accessibilityIdentifier("TinyPYHome-OpenSettings")
      } else {
        Button(confirmed ? "检查完全访问" : "去确认") { showingAccessCheck = true }
          .accessibilityIdentifier("TinyPYHome-CheckFullAccess")
      }
    }
  }

  private func setupStep(
    _ title: String,
    path: String,
    complete: Bool?,
    identifier: String
  ) -> some View {
    let warning =
      colorScheme == .dark
      ? Color(red: 1, green: 159 / 255, blue: 10 / 255)
      : Color(red: 201 / 255, green: 52 / 255, blue: 0)
    let secondary =
      colorScheme == .dark
      ? Color(red: 152 / 255, green: 152 / 255, blue: 159 / 255)
      : Color(red: 108 / 255, green: 108 / 255, blue: 112 / 255)
    return HStack(alignment: .firstTextBaseline, spacing: 12) {
      Image(systemName: complete == true ? "checkmark.circle.fill" : "exclamationmark.circle.fill")
        .foregroundStyle(complete == true ? Color.green : warning)
        .accessibilityHidden(true)
      VStack(alignment: .leading, spacing: 4) {
        Text(title)
        if !path.isEmpty {
          Text(path).font(.subheadline).foregroundStyle(secondary)
        }
      }
    }
    .accessibilityElement(children: .combine)
    .accessibilityValue(complete.map { $0 ? "已完成" : "未启用" } ?? title)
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

  private var sharedControlNote: some View {
    TinyPYSharedControlNote(fullAccess: model.fullAccess, canEdit: model.canEditSharedData)
  }

  private var voiceSection: some View {
    Section("语音输入") {
      Toggle(
        "显示语音键",
        isOn: Binding(
          get: { model.voiceEnabled },
          set: { model.setVoiceEnabled($0) })
      )
      .disabled(!appGroupAvailable || !VoiceRelayConfig.isConfigured)
      .accessibilityIdentifier("TinyPYHome-VoiceToggle")
      Text("空格键左边是 TinyPY 的麦克风，右下角是苹果听写。")
        .font(.footnote)
        .foregroundStyle(.secondary)
      Text("按住语音键说话，松开后由 Google 识别。录音经 Falconshire 服务器发送。")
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
