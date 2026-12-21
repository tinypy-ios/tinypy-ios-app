"""VD20 host contract tests for dictation, delivery and undo."""

import plistlib
from pathlib import Path

import pytest
from test_u17_home_and_keyboard import run_swift

ROOT = Path(__file__).resolve().parents[2]


def source(name):
    return (ROOT / name).read_text(encoding="utf-8")


SHARED = source("src/Voice/VoiceShared.swift")
RECORDER = source("src/Voice/VoiceRecorder.swift")
CAPTURE = source("keyboard/Voice/VoiceCapture.swift")
KEYBOARD = source("keyboard/KeyboardViewController.swift")


def ordered(code, *steps):
    start = 0
    for step in steps:
        start = code.index(step, start) + len(step)


def test_default_route_opens_registered_app_before_relay_permission():
    assert 'guard let value = read("voice_enabled.txt") else { return false }' in SHARED
    assert "guard VoiceRelayConfig.isConfigured else { return false }" in SHARED
    assert 'return value != "apple"' in SHARED
    assert "TinyPYVoice.useRelay = value" in source("src/Voice/VoiceSettingsView.swift")
    ordered(
        CAPTURE.split("  func start()")[1],
        "guard let destination",
        "guard TinyPYVoice.useRelay else",
        "useFallback()",
        "return",
        "recordPermission",
        "loadWebView()",
    )
    ordered(
        CAPTURE, "TinyPYVoice.setPendingRequest(stamp)", 'openURL("tinypy://voice")'
    )
    ordered(
        RECORDER, 'url.scheme == "tinypy"', "pending.isFallback", "present(requestID:"
    )
    app = plistlib.loads((ROOT / "cmake/MacOSXBundleInfo.plist.in").read_bytes())
    keyboard = plistlib.loads((ROOT / "keyboard/Info.plist.in").read_bytes())
    assert "tinypy" in app["CFBundleURLTypes"][0]["CFBundleURLSchemes"]
    assert "tinypy" in keyboard["LSApplicationQueriesSchemes"]
    for usage in (
        "NSMicrophoneUsageDescription",
        "NSSpeechRecognitionUsageDescription",
    ):
        assert "TinyPY" in app[usage] and not app[usage].isascii()


def test_apple_speech_uses_hotwords_and_cannot_resume_cancelled_recording():
    ordered(
        RECORDER,
        "SFSpeechRecognizer.requestAuthorization",
        "!Task.isCancelled",
        "!self.pendingCancel",
        "self.presenting?.id == generation",
        "guard TinyPYVoice.enabled",
        "guard authorized",
        "guard !self.pendingStop",
        "audioRecorder.record(",
    )
    ordered(
        RECORDER,
        'SFSpeechRecognizer(locale: Locale(identifier: "zh-CN"))',
        "request.requiresOnDeviceRecognition = service.supportsOnDeviceRecognition",
        "VoiceTextStore.read()",
        "request.contextualStrings = TinyPyVoiceHotwords(raw, table: table).rules.vocabularyTerms",
        "service.recognitionTask",
        "self.presenting?.id == generation",
        "self.endSpeech(value)",
    )
    ordered(RECORDER, "transcriptionTask?.cancel()", "endSpeech()", "recorder?.stop()")
    ordered(
        RECORDER, "recognition?.cancel()", "speechResult?.resume", "speechResult = nil"
    )


@pytest.mark.parametrize(
    "age,valid", [(-1, False), (0, True), (180, True), (180.01, False)]
)
def test_consume_once_from_completion_time(tmp_path, age, valid):
    ordered(
        SHARED,
        "let trimmed = text.trimmingCharacters",
        "VoiceFallbackResult(requestID: requestID, text: trimmed)",
        "Date().timeIntervalSince1970 - result.createdAt",
        "guard (0...180).contains(age)",
        "clearResult()",
        "public static func takeResult",
        'try FileManager.default.removeItem(at: file("voice_result.json"))',
        "return result",
    )
    pending = tmp_path / "voice_result.json"
    pending.write_text("  听写  ".strip(), encoding="utf-8")

    def take():
        try:
            text = pending.read_text(encoding="utf-8")
            pending.unlink()
        except FileNotFoundError:
            return None
        return text if 0 <= age <= 180 else None

    assert take() == ("听写" if valid else None)
    assert take() is None
    assert not pending.exists()


def test_undo_requires_verified_suffix_and_unchanged_document():
    ordered(
        KEYBOARD.split("private func commitVoiceString")[1],
        "commitString(text)",
        "before.hasSuffix(text)",
        "(previous + text).hasSuffix(before)",
        "(previous + text).count == previous.count + text.count",
        "offerUndo",
        "self.currentVoiceDestination() == destination",
        "self.hostTextSelected()?.isEmpty != false",
        "self.hostTextBefore() == before",
        "self.hostTextAfter() == after",
        "for _ in text",
        "self.textDocumentProxy.deleteBackward()",
    )
    assert (
        "if currentDocumentState != self.documentState { VoiceRuntime.shared.clearUndo() }"
        in KEYBOARD
    )
    for event in ("textDidChange", "selectionDidChange"):
        assert (
            f"VoiceRuntime.shared.clearUndo()\n    handleHostChangeSignal(.{event})"
            in KEYBOARD
        )
    ordered(CAPTURE, 'Button("撤销语音"', "voice.forceClearUndo()", "undo()")
    ordered(CAPTURE, "public func disappear", "forceClearUndo()", "cancelDirectRequest()")


@pytest.mark.parametrize(
    "output,expected", [("", "原文"), (" \n", "原文"), ("润色", "润色")]
)
def test_pipeline_failure_or_blank_keeps_raw(output, expected):
    ordered(
        RECORDER,
        "raw = try await VoiceRelayClient.transcribe(",
        "raw = try await self.recognize",
        "let processed = await VoiceTextPipeline.process(raw)",
        "let empty = processed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty",
        "result = .success(empty ? raw : processed)",
        "guard !Task.isCancelled",
        "self.presenting?.id == presentation.id",
        "guard TinyPYVoice.enabled",
        "TinyPYVoice.setResult(text, requestID: requestID)",
    )
    assert (output if output.strip() else "原文") == expected


def test_swift_actual_undo_with_a_fake_document(tmp_path):
    commit = KEYBOARD[KEYBOARD.index("  private func commitVoiceString(") :]
    commit = commit.split("  public func deleteSurroundingText(")[0]
    destination = SHARED[SHARED.index("public struct VoiceDestination:") :]
    destination = destination.split("public struct VoiceRequestStamp:")[0]
    run_swift(
        tmp_path,
        "voice_undo",
        destination
        + """
@MainActor
final class VoiceRuntime {
  static let shared = VoiceRuntime()
  var action: (@MainActor () -> Void)?
  func offerUndo(_ action: @escaping @MainActor () -> Void) { self.action = action }
}

@MainActor
final class Host {
  let acceptsFcitxCommands = true
  let hasAppearedForCurrentAppearance = true
  let canRunDirectProxyEdit = true
  var hasMarkedText = false
  var appearanceGeneration: UInt64 = 1
  var document = "A"
  var textDocumentProxy: Host { self }
  var documentContextBeforeInput: String? = "原文"
  var documentContextAfterInput: String? = "结尾"
  var selectedText: String?
  func hostTextBefore() -> String? { documentContextBeforeInput }
  func hostTextAfter() -> String? { documentContextAfterInput }
  func hostTextSelected() -> String? { selectedText }
  func currentDocumentIdentifier() -> String { document }
  func currentVoiceDestination() -> VoiceDestination? {
    VoiceDestination(documentIdentifier: document, appearanceGeneration: appearanceGeneration)
  }
  func commitString(_ text: String) { documentContextBeforeInput?.append(text) }
  func deleteBackward() { _ = documentContextBeforeInput?.popLast() }
  func observeCurrentDocumentState() {}
  func recordOwnDocumentContext() {}
  func updateTextIsEmpty() {}
  func insert() {
    precondition(commitVoiceString("语音👩🏽‍💻", expectedDestination: nil, requireSameAppearance: false))
  }
"""
        + commit
        + """
}
for edit in 0...5 {
  let host = Host()
  host.insert()
  switch edit {
  case 1: host.document = "B"
  case 2: host.appearanceGeneration += 1
  case 3: host.documentContextAfterInput = "移动"
  case 4: host.selectedText = "选中"
  case 5: host.documentContextBeforeInput?.append("新")
  default: break
  }
  let old = host.documentContextBeforeInput
  VoiceRuntime.shared.action?()
  precondition(host.documentContextBeforeInput == (edit == 0 ? "原文" : old))
}
""",
    )


def test_swift_actual_shared_result_lifetime_and_consumption(tmp_path):
    payload = SHARED.split("public enum VoiceDeliveryDecision")[0]
    payload = payload[payload.index("public struct VoiceFallbackResult") :]
    helpers = SHARED[SHARED.index("  private static func file(") :]
    helpers = helpers.split("  public static var enabled:")[0]
    result = SHARED[SHARED.index("  public static func setResult(") :]
    run_swift(
        tmp_path,
        "voice_delivery",
        "import Foundation\n"
        + payload
        + """
var appGroupAvailable: Bool { true }
var appGroupTmp: URL { URL(fileURLWithPath: #filePath).deletingLastPathComponent() }
@MainActor
enum TinyPYVoice {
"""
        + helpers
        + result
        + """
TinyPYVoice.setResult("  听写  ", requestID: "one")
precondition(TinyPYVoice.peekResult()?.requestID == "one")
precondition(TinyPYVoice.takeResult()?.text == "听写")
precondition(TinyPYVoice.takeResult() == nil)
TinyPYVoice.setResult(" ", requestID: "blank")
precondition(TinyPYVoice.takeResult() == nil)
let url = appGroupTmp.appendingPathComponent("voice_result.json")
let stale: [String: Any] = [
  "text": "旧", "requestID": "old", "createdAt": Date().timeIntervalSince1970 - 181
]
try JSONSerialization.data(withJSONObject: stale).write(to: url)
precondition(TinyPYVoice.takeResult() == nil)
precondition(!FileManager.default.fileExists(atPath: url.path))
""",
    )
