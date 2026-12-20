import Fcitx
import FcitxProtocol
import SwiftUI
import SwiftUtil
import UIPanel

// Keyboard-private so this also survives a restart without Full Access.
public func savedTraditionalization() -> Int32 {
  guard let value = UserDefaults.standard.object(forKey: "tinypy.traditionalization") as? Bool
  else { return -1 }
  return value ? 1 : 0
}

public func saveTraditionalization(_ enabled: Bool) {
  UserDefaults.standard.set(enabled, forKey: "tinypy.traditionalization")
}

public func logLatinModeToggle(_ inputContext: String, _ before: Bool, _ after: Bool) {
  FCITX_INFO("Latin toggle token=\(inputContext) before=\(before) after=\(after)")
}

public struct CandidateEntry: Sendable {
  let text: String
  let comment: String

  public init(_ text: String, _ comment: String) {
    self.text = text
    self.comment = comment
  }
}

public func setCandidatesAsync(
  _ program: String, _ inputContext: String, _ auxUp: String, _ preedit: String,
  _ caret: Int32, _ candidates: [CandidateEntry], _ revision: UInt64,
  _ highlighted: Int32, _ bulk: Bool, _ hasClientPreedit: Bool, _ tabActionsJSON: String,
  _ hasPrev: Bool, _ hasNext: Bool, _ endReached: Bool, _ asciiMode: Bool
) {
  DispatchQueue.main.async {
    guard let client, client.isCurrentProgram(program), inputContextIsFocused(inputContext) else {
      return
    }
    vm.setAsciiMode(asciiMode)
    vm.setCandidates(
      inputContext, auxUp, preedit, caret, candidates, revision, highlighted, bulk,
      hasClientPreedit,
      deserialize([CandidateAction].self, tabActionsJSON), hasPrev, hasNext, endReached)
  }
}

public func scrollAsync(
  _ program: String, _ inputContext: String, _ candidates: [CandidateEntry], _ revision: UInt64,
  _ end: Bool
) {
  DispatchQueue.main.async {
    guard let client, client.isCurrentProgram(program), inputContextIsFocused(inputContext) else {
      return
    }
    vm.scroll(inputContext, candidates, revision, end)
  }
}

public struct StatusAreaAction: Identifiable, Sendable {
  public let id: Int32
  let desc: String
  let icon: String
  let checked: Bool
  let separator: Bool
  let children: [StatusAreaAction]

  public init(
    id: Int32, desc: String, icon: String, checked: Bool, separator: Bool,
    children: [StatusAreaAction]
  ) {
    self.id = id
    self.desc = desc
    self.icon = icon
    self.separator = separator
    self.checked = checked
    self.children = children
  }
}

public func setStatusAreaAsync(
  _ program: String, _ inputContext: String, _ actions: [StatusAreaAction], _ asciiMode: Bool
) {
  DispatchQueue.main.async {
    guard let client, client.isCurrentProgram(program), inputContextIsFocused(inputContext) else {
      return
    }
    vm.setAsciiMode(asciiMode)
    vm.setStatusArea(inputContext, actions)
  }
}

public func setCurrentInputMethodAsync(
  _ program: String, _ inputContext: String, _ im: String
) {
  DispatchQueue.main.async {
    guard let client, client.isCurrentProgram(program), inputContextIsFocused(inputContext) else {
      return
    }
    vm.setCurrentInputMethod(
      im, deserialize([InputMethod].self, String(getInputMethods())))
  }
}
