import AlertToast
import Combine
import Fcitx
import FcitxIpc
import NotifySwift
import SwiftUI
import SwiftUtil
import UIKit

private class ViewModel: ObservableObject {
  @Published var url: URL?
  @Published var inputMethods = [InputMethod]()
  @Published var clipboardShare: ClipboardShareRequest?
  @Published var clipboardEdit: ClipboardEditRequest?

  func refresh() {
    inputMethods = deserialize([InputMethod].self, String(getInputMethods()))
  }

  func removeInputMethods(at offsets: IndexSet) {
    inputMethods.remove(atOffsets: offsets)
    save()
  }

  func orderInputMethods(at offsets: IndexSet, to destination: Int) {
    inputMethods.move(fromOffsets: offsets, toOffset: destination)
    save()
  }

  private func save() {
    setInputMethods(
      String(data: try! JSONEncoder().encode(inputMethods.map { $0.name }), encoding: .utf8)!)
    requestReload()
  }
}

private struct ClipboardEditSheetView: View {
  // Observe requests inside the sheet; its presentation closure can retain the first item.
  @ObservedObject var viewModel: ViewModel
  let onSaved: () -> Void

  var body: some View {
    if let request = viewModel.clipboardEdit {
      NavigationStack {
        ClipboardEditView(request: request, onSaved: onSaved)
      }
    }
  }
}

struct ContentView: View {
  @ObservedObject private var viewModel = ViewModel()
  @ObservedObject private var voiceRecorder = VoiceRecorder.shared
  // AlertToast fields
  @State private var showLoadingToast = false
  @State private var showToast = false
  @State private var duration = 3.0
  @State private var message = ""
  @State private var icon = "info"
  @State private var showClipboardSync = false

  func handleURL(_ url: URL) {
    if url.host == "voice" {
      VoiceRecorder.shared.handle(url)
      return
    }
    if url.host == "clipboard", url.path == "/edit" {
      viewModel.clipboardEdit = ClipboardEditRequest(url: url)
      return
    }
    if url.host == "clipboard", url.path == "/share" {
      viewModel.clipboardShare = ClipboardShareRequest(url: url)
      return
    }
    viewModel.url = url
    setConfig(url.absoluteString, "{}")
  }

  var body: some View {
    NavigationStack {
      TinyPYHomeView()
        .navigationDestination(isPresented: $showClipboardSync) {
          SyncConfigView()
        }
    }
    .sheet(item: $viewModel.clipboardShare) { request in
      ActivityView(activityItems: [request.text]) { _ in
        viewModel.clipboardShare = nil
      }
    }
    .sheet(item: $viewModel.clipboardEdit) { _ in
      ClipboardEditSheetView(viewModel: viewModel) {
        viewModel.clipboardEdit = nil
        showClipboardSync = !appGroupAvailable
      }
    }
    .sheet(item: voiceRecorder.sheet) { presentation in
      VoiceRecordingView(recorder: voiceRecorder, presentation: presentation)
        .onAppear { voiceRecorder.begin(presentation) }
        .onDisappear { voiceRecorder.dismiss(presentation) }
    }
    .onReceive(
      NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)
    ) { _ in
      voiceRecorder.enterBackground()
    }
    .onReceive(
      NotificationCenter.default.publisher(for: TinyPYVoice.enabledSettingChangedHere)
        .receive(on: DispatchQueue.main)
    ) { _ in
      voiceRecorder.checkEnabled()
    }
    .onReceive(NotificationCenter.default.publisher(for: TinyPYVoice.stateChanged)) { _ in
      let state = TinyPYVoice.state()
      guard state.status == "done" || state.status == "error" else { return }
      icon = state.status == "done" ? "success" : "error"
      message = state.message ?? "返回原来的输入框，TinyPY 会自动插入文字"
      duration = 4
      showToast = true
    }
    .toast(isPresenting: $showToast, duration: duration) {
      AlertToast(
        displayMode: .alert,
        type: icon == "error"
          ? .error(Color.red) : icon == "success" ? .complete(Color.green) : .regular,
        subTitle: message,
        style: AlertToast.AlertStyle.style(
          subTitleFont: Font.system(size: 20)
        ))
    }
    // Need a separate one because .loading disables auto-disappear and changing type
    // won''t affect it.
    .toast(isPresenting: $showLoadingToast) {
      AlertToast(
        displayMode: .alert,
        type: .loading,
        subTitle: message,
        style: AlertToast.AlertStyle.style(
          subTitleFont: Font.system(size: 20)
        ))
    }
    .onAppear {
      // The stupid iOS doesn't show empty directory in Files.app.
      try? "".write(
        to: documents.appendingPathComponent("placeholder"), atomically: true, encoding: .utf8)
      setShowToastCallback({ icon, message, duration in
        self.duration = Double(duration) / 1000.0
        self.message = message
        self.icon = icon
        if icon == "running" {
          self.showLoadingToast = true
        } else {
          self.showLoadingToast = false
          self.showToast = true
        }
      })
      viewModel.refresh()
    }
  }
}
