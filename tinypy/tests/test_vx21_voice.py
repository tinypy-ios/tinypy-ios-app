"""VX21 host tests: Google relay default, unified text pipeline, ATS, undo, Apple errors."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from test_r10_safe_traits import without_comments
from test_vr4_voice_destination_and_errors import brace_block

ROOT = Path(__file__).resolve().parents[2]
VOICE_SHARED = ROOT / "src" / "Voice" / "VoiceShared.swift"
VOICE_RELAY = ROOT / "src" / "Voice" / "VoiceRelayClient.swift"
VOICE_RECORDER = ROOT / "src" / "Voice" / "VoiceRecorder.swift"
VOICE_SETTINGS = ROOT / "src" / "Voice" / "VoiceSettingsView.swift"
VOICE_CAPTURE = ROOT / "keyboard" / "Voice" / "VoiceCapture.swift"
VOICE_PIPELINE = ROOT / "src" / "VoiceText" / "VoiceTextPipeline.swift"
VOICE_HOTWORDS = ROOT / "src" / "VoiceText" / "TinyPyVoiceHotwords.swift"
VOICE_POLISH = ROOT / "src" / "VoiceText" / "TinyPyVoicePolish.swift"
VOICE_STORE = ROOT / "src" / "VoiceText" / "VoiceTextStore.swift"
PRIVATE_POLISH = ROOT / "src" / "VoiceText" / "PrivatePolish.swift"
VOICE_TEXT_SETTINGS = ROOT / "src" / "VoiceTextSettingsView.swift"
TEST_SCREENS = ROOT / "appium" / "tinypy" / "test_screens.py"


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1 & 2. Defaults: useRelay defaults to relay when configured; enabled defaults off
# ---------------------------------------------------------------------------


def mirror_use_relay(relay_configured: bool, saved: str | None) -> bool:
    if not relay_configured:
        return False
    value = saved.strip() if saved is not None else ""
    if not value:
        return True
    return value != "apple"


def mirror_enabled(saved: str | None) -> bool:
    if saved is None:
        return False
    return saved.strip() == "1"


@pytest.mark.parametrize(
    ("relay_configured", "saved", "expected"),
    [
        (True, None, True),
        (True, "", True),
        (True, "  \n", True),
        (True, "relay", True),
        (True, "relay\n", True),
        (True, "apple", False),
        (True, "apple\n", False),
        (False, None, False),
        (False, "relay", False),
        (False, "apple", False),
    ],
)
def test_use_relay_default_and_override_truth_table(
    relay_configured: bool, saved: str | None, expected: bool
) -> None:
    assert mirror_use_relay(relay_configured, saved) is expected


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        (None, False),
        ("", False),
        ("0\n", False),
        ("1\n", True),
        ("1", True),
    ],
)
def test_voice_enabled_default_off_and_keeps_choice(
    saved: str | None, expected: bool
) -> None:
    assert mirror_enabled(saved) is expected


def test_defaults_and_settings_swift_contract() -> None:
    shared = without_comments(read(VOICE_SHARED))
    enabled_block = brace_block(shared, "  public static var enabled: Bool")
    assert 'guard let value = read("voice_enabled.txt") else { return false }' in enabled_block
    assert "appGroupAvailable" not in enabled_block

    use_relay_block = brace_block(shared, "  public static var useRelay: Bool")
    assert "guard VoiceRelayConfig.isConfigured else { return false }" in use_relay_block
    assert 'read("voice_route.txt")?.trimmingCharacters(in: .whitespacesAndNewlines)' in use_relay_block
    assert "else { return true }" in use_relay_block
    assert 'return value != "apple"' in use_relay_block

    settings = read(VOICE_SETTINGS)
    assert settings.index("Google 云端识别") < settings.index("苹果听写")
    assert ".onAppear { relay = TinyPYVoice.useRelay }" in settings

    screens = read(TEST_SCREENS)
    assert 'assert not typing.by_id(self.driver, "TinyPYKey-Voice")' in screens
    assert "Voice key should be hidden by default" in screens


# ---------------------------------------------------------------------------
# 3 & 4. Unified text pipeline, relay hints, bounded keyboard polish, local fallback
# ---------------------------------------------------------------------------


def test_both_relay_paths_use_pipeline_hints_and_empty_fallback() -> None:
    relay = without_comments(read(VOICE_RELAY))
    assert (
        "public static func transcribe(audio: Data, keywords: [String] = []) async throws -> String"
        in relay
    )
    assert "let payload = body(audio: audio, keywords: keywords)" in relay

    recorder = without_comments(read(VOICE_RECORDER))
    finish = brace_block(recorder, "  nonisolated func audioRecorderDidFinishRecording(")
    assert (
        finish.index("let hints = VoiceTextPipeline.recognitionHints()")
        < finish.index("raw = try await VoiceRelayClient.transcribe(")
        < finish.index("keywords: hints")
        < finish.index("raw = try await self.recognize(url, generation: presentation.id)")
        < finish.index("let processed = await VoiceTextPipeline.process(raw)")
        < finish.index("let empty = processed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty")
        < finish.index("result = .success(empty ? raw : processed)")
    )

    capture = without_comments(read(VOICE_CAPTURE))
    assert "static let keyboardPolishTimeout: TimeInterval = 3.0" in capture
    transcribe = brace_block(capture, "  private func transcribe()")
    assert (
        transcribe.index("let hints = VoiceTextPipeline.recognitionHints()")
        < transcribe.index("let raw = try await VoiceRelayClient.transcribe(audio: audio, keywords: hints)")
        < transcribe.index("let processed = await VoiceTextPipeline.process(")
        < transcribe.index("polishTimeout: Self.keyboardPolishTimeout")
        < transcribe.index("let empty = processed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty")
        < transcribe.index("deliverResult(empty ? raw : processed, for: request)")
    )


def test_pipeline_memory_timeout_and_local_fallback_contract() -> None:
    pipeline = without_comments(read(VOICE_PIPELINE))
    # Never pin the full char_pinyin.tsv table in a permanent static cache.
    assert "private static let table" not in pipeline
    # Keyboard extension resolves char_pinyin.tsv from the parent app bundle too.
    assert 'appBundleUrl.appendingPathComponent("char_pinyin.tsv")' in pipeline
    assert "TinyPyVoiceHotwords.loadTable(url, for: characters)" in pipeline
    assert "public static func recognitionHints() -> [String]" in pipeline
    assert "public static func process(_ text: String) async -> String" in pipeline
    assert (
        "public static func process(_ text: String, polishTimeout: TimeInterval?) async -> String"
        in pipeline
    )
    assert "withThrowingTaskGroup(of: String.self)" in pipeline

    run_fn = brace_block(pipeline, "  public static func run(")
    # Polish failure, timeout, cancellation, or failed sanity check returns `local`, never raw `text`.
    after_polish = run_fn.split("let terms = hotwords.rules.vocabularyTerms", 1)[1]
    assert "else { return local }" in after_polish
    assert "catch {\n      return local\n    }" in after_polish
    assert "return text" not in after_polish


# ---------------------------------------------------------------------------
# 5. PrivatePolish .ts.net requires https:// with clear settings message
# ---------------------------------------------------------------------------


def mirror_ts_net_policy(raw_input: str) -> tuple[bool, bool]:
    """Return (accepted, needs_https) for .ts.net rules in PrivatePolish."""
    value = raw_input.strip()
    if not value:
        return False, False
    with_scheme = value if "://" in value else f"http://{value}"
    parts = urlsplit(with_scheme)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme not in ("http", "https") or not host:
        return False, False
    if host.endswith(".ts.net") and host != ".ts.net" and len(host.split(".")) >= 3:
        if scheme == "https":
            return True, False
        return False, True
    return True, False


@pytest.mark.parametrize(
    ("address", "accepted", "needs_https"),
    [
        ("https://box.tail.ts.net", True, False),
        ("https://box.tail.ts.net:8443/v1/", True, False),
        ("http://box.tail.ts.net", False, True),
        ("http://box.tail.ts.net:8080", False, True),
        ("box.tail.ts.net", False, True),
        ("box.tail.ts.net:8080", False, True),
        ("192.168.1.8:8080", True, False),
        ("100.64.0.2:8080", True, False),
        ("mac.local:8080", True, False),
    ],
)
def test_private_polish_ts_net_https_policy(
    address: str, accepted: bool, needs_https: bool
) -> None:
    assert mirror_ts_net_policy(address) == (accepted, needs_https)


def test_private_polish_and_settings_ts_net_contract() -> None:
    client = without_comments(read(PRIVATE_POLISH))
    assert '!(lowerHost.hasSuffix(".ts.net") && scheme != "https")' in client
    assert "public static func needsHTTPS(_ input: String) -> Bool" in client
    assert "public init(url: URL, model: String, key: String)" in client

    settings = read(VOICE_TEXT_SETTINGS)
    assert "import SwiftUtil" in settings
    assert "PrivatePolish.needsHTTPS(address)" in settings
    assert ".ts.net 地址需使用 https://" in settings


# ---------------------------------------------------------------------------
# 6. Voice undo survives self-triggered callbacks and clears on real edits
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UndoSnapshot:
    doc_id: str
    gen: int
    before: str
    after: str | None
    inserted: str


def should_preserve_undo(
    snapshot: UndoSnapshot,
    current_doc: tuple[str, int] | None,
    current_before: str | None,
    current_after: str | None,
    current_selected: str | None,
) -> bool:
    if current_doc != (snapshot.doc_id, snapshot.gen):
        return False
    if current_selected:
        return False
    if current_before is None or current_before != snapshot.before:
        return False
    if snapshot.inserted and not current_before.endswith(snapshot.inserted):
        return False
    return current_after == snapshot.after


@pytest.mark.parametrize(
    ("doc", "before", "after", "selected", "preserve"),
    [
        # Self-triggered textDidChange/selectionDidChange right after insertion -> keep undo.
        (("docA", 1), "原文你好世界", "结尾", None, True),
        (("docA", 1), "原文你好世界", "结尾", "", True),
        # User typed another character -> clear undo.
        (("docA", 1), "原文你好世界！", "结尾", None, False),
        # User deleted part of dictated text -> clear undo.
        (("docA", 1), "原文你好", "结尾", None, False),
        # User moved cursor backward inside text -> clear undo.
        (("docA", 1), "原文你", "好世界结尾", None, False),
        # Host text after cursor changed -> clear undo.
        (("docA", 1), "原文你好世界", "改动", None, False),
        # User selected text -> clear undo.
        (("docA", 1), "原文你好世界", "结尾", "世界", False),
        # User switched field -> clear undo.
        (("docB", 1), "原文你好世界", "结尾", None, False),
        # Keyboard reappeared (new appearance generation) -> clear undo.
        (("docA", 2), "原文你好世界", "结尾", None, False),
        # No active host -> clear undo.
        (None, "原文你好世界", "结尾", None, False),
    ],
)
def test_voice_undo_preservation_truth_table(
    doc: tuple[str, int] | None,
    before: str | None,
    after: str | None,
    selected: str | None,
    preserve: bool,
) -> None:
    snap = UndoSnapshot("docA", 1, "原文你好世界", "结尾", "你好世界")
    assert should_preserve_undo(snap, doc, before, after, selected) is preserve


def test_voice_undo_swift_contract() -> None:
    capture = without_comments(read(VOICE_CAPTURE))
    assert "import FcitxProtocol" in capture
    assert "struct VoiceUndoSnapshot: Equatable, Sendable" in capture
    assert "static func shouldPreserveUndo(" in capture
    clear_fn = brace_block(capture, "  public func clearUndo()")
    assert "Self.shouldPreserveUndo(" in clear_fn
    assert "client?.currentDocumentInfo()" in clear_fn
    assert "forceClearUndo()" in clear_fn

    offer_fn = brace_block(capture, "  public func offerUndo(")
    assert "client?.currentDocumentInfo()" in offer_fn
    assert "before.hasSuffix(inserted)" in offer_fn

    # Explicit user actions still force-clear undo unconditionally.
    for fn in (
        "  public func dismissTransientStatus()",
        "  public func clearStatus()",
        "  public func disappear(",
        "  func start()",
    ):
        assert "forceClearUndo()" in brace_block(capture, fn)


# ---------------------------------------------------------------------------
# 7. Apple speech recognition error separation
# ---------------------------------------------------------------------------


APPLE_MESSAGES = {
    "permissionDenied": "请在 iPhone 设置中允许 TinyPY 使用语音识别",
    "serviceUnavailable": "苹果语音识别暂时不可用，请检查网络或稍后再试",
    "nothingHeard": "没有听到说话内容，请重试",
    "other": "语音识别失败，请稍后再试",
}


def classify_apple_error(domain: str, code: int, description: str) -> str:
    lower = description.lower()
    if domain == "NSURLErrorDomain":
        return "serviceUnavailable"
    if domain == "kAFAssistantErrorDomain":
        if code in (201, 1700):
            return "permissionDenied"
        if code == 1110:
            return "nothingHeard"
        if code in (4, 7, 209, 1100, 1101, 1107):
            return "serviceUnavailable"
    if "no speech" in lower:
        return "nothingHeard"
    if any(
        tok in lower
        for tok in ("denied", "not authorized", "restricted", "dictation is disabled")
    ):
        return "permissionDenied"
    if any(
        tok in lower
        for tok in (
            "network",
            "internet",
            "offline",
            "unavailable",
            "connection",
            "service",
            "timed out",
        )
    ):
        return "serviceUnavailable"
    return "other"


@pytest.mark.parametrize(
    ("domain", "code", "description", "expected"),
    [
        ("kAFAssistantErrorDomain", 1700, "User denied access", "permissionDenied"),
        ("kAFAssistantErrorDomain", 201, "Siri and Dictation are disabled", "permissionDenied"),
        ("kLSRErrorDomain", 1, "Speech recognition not authorized", "permissionDenied"),
        ("kAFAssistantErrorDomain", 1110, "No speech detected", "nothingHeard"),
        ("CustomDomain", 0, "No speech was heard", "nothingHeard"),
        ("NSURLErrorDomain", -1009, "The Internet connection appears to be offline.", "serviceUnavailable"),
        ("kAFAssistantErrorDomain", 1101, "Local speech recognition service error", "serviceUnavailable"),
        ("kAFAssistantErrorDomain", 1107, "Connection interrupted", "serviceUnavailable"),
        ("kAFAssistantErrorDomain", 4, "Network failure", "serviceUnavailable"),
        ("kAFAssistantErrorDomain", 203, "Retry", "other"),
    ],
)
def test_apple_speech_error_classification_truth_table(
    domain: str, code: int, description: str, expected: str
) -> None:
    assert classify_apple_error(domain, code, description) == expected


def test_apple_speech_error_swift_contract() -> None:
    shared = without_comments(read(VOICE_SHARED))
    for case_name, message in APPLE_MESSAGES.items():
        assert f'case .{case_name}:\n      return "{message}"' in shared

    recorder = without_comments(read(VOICE_RECORDER))
    assert "请检查语音识别设置" not in recorder
    recognize = brace_block(recorder, "  private func recognize(")
    assert "SFSpeechRecognizer.authorizationStatus() == .authorized" in recognize
    assert "throw AppleSpeechError.permissionDenied" in recognize
    assert "throw AppleSpeechError.serviceUnavailable" in recognize
    assert "AppleSpeechError.recognitionFailed(" in recognize
    assert "AppleSpeechError.nothingHeard" in recognize
    finish = brace_block(recorder, "  nonisolated func audioRecorderDidFinishRecording(")
    assert "AppleSpeechError.errorMessage(for: error)" in finish


# ---------------------------------------------------------------------------
# 8. Formatting & SwiftUtil export checks for all modified Swift files
# ---------------------------------------------------------------------------


def test_vx21_swift_files_format_and_public_exports() -> None:
    swift_files = [
        VOICE_SHARED,
        VOICE_RELAY,
        VOICE_RECORDER,
        VOICE_SETTINGS,
        VOICE_CAPTURE,
        VOICE_PIPELINE,
        VOICE_HOTWORDS,
        VOICE_POLISH,
        VOICE_STORE,
        PRIVATE_POLISH,
        VOICE_TEXT_SETTINGS,
    ]
    for path in swift_files:
        for lineno, line in enumerate(read(path).splitlines(), start=1):
            assert len(line) <= 100, f"{path.name}:{lineno} is {len(line)} chars"
            assert not re.search(r"[ \t]+$", line), (
                f"{path.name}:{lineno} has trailing whitespace"
            )

    # VoiceText files must be public for SwiftUtil sharing with KeyboardUI, and VoiceTextStore
    # must not self-import SwiftUtil once compiled into SwiftUtil.
    assert "public enum VoiceTextPipeline" in read(VOICE_PIPELINE)
    assert "public struct TinyPyVoiceHotwords" in read(VOICE_HOTWORDS)
    assert "public enum TinyPyVoicePolish" in read(VOICE_POLISH)
    assert "public struct PrivatePolish" in read(PRIVATE_POLISH)
    store = read(VOICE_STORE)
    assert "public enum VoiceTextStore" in store
    assert "import SwiftUtil" not in store
