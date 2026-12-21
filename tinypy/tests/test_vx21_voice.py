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
# 3 & 4. Unified text pipeline, no relay hints, bounded keyboard polish, local fallback
# ---------------------------------------------------------------------------


def test_both_relay_paths_keep_hotwords_local_and_use_pipeline_with_empty_fallback() -> None:
    relay = without_comments(read(VOICE_RELAY))
    assert "keywords: [String]" not in relay
    assert '{\\"languages\\":\\"(language)\\",\\"mode\\":\\"verbatim\\",\\"keywords\\":[]}' not in relay
    assert r'"{\"languages\":\"\(language)\",\"mode\":\"verbatim\",\"keywords\":[]}"' in relay
    assert "public static func transcribe(payload: Data) async throws -> String" in relay

    recorder = without_comments(read(VOICE_RECORDER))
    assert "recognitionHints" not in recorder
    finish = brace_block(recorder, "  nonisolated func audioRecorderDidFinishRecording(")
    assert "keywords:" not in finish
    assert (
        finish.index("raw = try await VoiceRelayClient.transcribe(")
        < finish.index("raw = try await self.recognize(url, generation: presentation.id)")
        < finish.index("let processed = await VoiceTextPipeline.process(raw)")
        < finish.index("let empty = processed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty")
        < finish.index("result = .success(empty ? raw : processed)")
    )

    capture = without_comments(read(VOICE_CAPTURE))
    assert "recognitionHints" not in capture
    assert "static let keyboardPolishTimeout: TimeInterval = 3.0" in capture
    upload_fn = brace_block(capture, "  private func uploadPendingPayload()")
    assert "pendingUploadPayload = nil" in upload_fn
    assert "VoiceRelayClient.transcribe(payload: body)" in upload_fn
    transcribe = brace_block(capture, "  private func transcribe()")
    assert "keywords:" not in transcribe
    assert (
        transcribe.index("VoiceRelayClient.body(pcm16kMono: pcm)")
        < transcribe.index("pcm = Data()")
        < transcribe.index("self.uploadPendingPayload()")
        < transcribe.index("let processed = await VoiceTextPipeline.process(")
        < transcribe.index("polishTimeout: Self.keyboardPolishTimeout")
        < transcribe.index("let empty = processed.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty")
        < transcribe.index("await deliverDirectResult(empty ? raw : processed, for: request)")
    )


def test_pipeline_memory_timeout_and_local_fallback_contract() -> None:
    pipeline = without_comments(read(VOICE_PIPELINE))
    # Never pin the full char_pinyin.tsv table in a permanent static cache.
    assert "private static let table" not in pipeline
    # Hotwords are never sent to the relay as recognition hints.
    assert "recognitionHints" not in pipeline
    # Keyboard extension resolves char_pinyin.tsv from the parent app bundle too.
    assert 'appBundleUrl.appendingPathComponent("char_pinyin.tsv")' in pipeline
    assert "TinyPyVoiceHotwords.loadTable(url, for: characters)" in pipeline
    assert "public static func process(_ text: String) async -> String" in pipeline
    assert (
        "public static func process(_ text: String, polishTimeout: TimeInterval?) async -> String"
        in pipeline
    )
    assert "withThrowingTaskGroup(of: String.self)" in pipeline

    outcome_fn = brace_block(pipeline, "  public static func runWithOutcome(")
    # Polish failure, timeout, cancellation, or failed sanity check returns `local`, never raw `text`.
    after_polish = outcome_fn.split("let terms = hotwords.rules.vocabularyTerms", 1)[1]
    assert "return VoicePolishOutcome(text: local" in after_polish
    assert "return VoicePolishOutcome(text: text" not in after_polish
    sane, failed = after_polish.split("isSanePolish", 1)[1].split("} catch {", 1)
    assert re.findall(r"text: (\w+)", sane.split("return", 1)[1]) == ["local", "result"]
    assert re.findall(r"text: (\w+)", failed) == ["local", "local"]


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


# ---------------------------------------------------------------------------
# 9. VX22 regressions: Critical 2, Major 2, Major 3, Major 4, Major 7, Major 8
# ---------------------------------------------------------------------------


def test_vx22_major2_recorder_drops_duck_others_with_record_category() -> None:
    recorder = without_comments(read(VOICE_RECORDER))
    assert ".duckOthers" not in recorder
    assert "try session.setCategory(.record, mode: .measurement)" in recorder


def test_vx22_major4_shared_polish_keychain_migration_and_failure_status() -> None:
    store = without_comments(read(VOICE_STORE))
    assert "kSecAttrAccessGroup" in store
    assert "TinyPYAppGroupIdentifier" in store
    assert "kSecAttrAccount as String: url.absoluteString" in store
    assert "migrateLegacyKeyIfNeeded" in store
    assert '.hasSuffix(".appex")' in store
    assert "kSecReturnAttributes" in store
    assert "recordPolishFailure" in store
    assert "clearPolishFailure" in store
    assert "readPolishFailure" in store

    recorder = without_comments(read(VOICE_RECORDER))
    assert "VoiceTextStore.migrateLegacyKeyIfNeeded()" in recorder

    settings = without_comments(read(VOICE_TEXT_SETTINGS))
    assert "VoiceTextStore.readPolishFailure()" in settings
    assert "VoiceTextStore.clearPolishFailure()" in settings
    assert "TinyPYVoicePolishFailure" in settings

    pipeline = without_comments(read(VOICE_PIPELINE))
    assert "VoiceTextStore.recordPolishFailure(" in pipeline
    assert "VoiceTextStore.clearPolishFailure()" in pipeline


def test_vx22_major7_bounded_hotwords_relay_response_and_buffer_release() -> None:
    hotwords = without_comments(read(VOICE_HOTWORDS))
    assert "public static let maxRuleCount" in hotwords
    assert "public static let maxOutputLength" in hotwords
    assert "public static let maxExpansionFactor" in hotwords
    assert "seenDirected" in hotwords
    assert "seenPhonetic" in hotwords
    assert "seenEnglish" in hotwords

    relay = without_comments(read(VOICE_RELAY))
    assert "public static let maxResponseBytes" in relay
    send_fn = brace_block(relay, "  static func send<Response: Decodable>(")
    assert "session.bytes(for: request)" in send_fn
    assert "session.data(for: request)" not in send_fn
    assert "VoiceRelayClient.maxResponseBytes" in send_fn
    assert "expectedContentLength" in send_fn

    capture = without_comments(read(VOICE_CAPTURE))
    assert "keepingCapacity: true" not in capture
    transcribe_fn = brace_block(capture, "  private func transcribe()")
    assert "pcm = Data()" in transcribe_fn
    assert transcribe_fn.index("VoiceRelayClient.body(pcm16kMono: pcm)") < transcribe_fn.index(
        "pcm = Data()"
    )

    recorder = without_comments(read(VOICE_RECORDER))
    finish = brace_block(recorder, "  nonisolated func audioRecorderDidFinishRecording(")
    assert "VoiceRelayClient.body(audio:" in finish
    assert "VoiceRelayClient.transcribe(payload:" in finish


def test_vx22_major8_direct_transcript_waits_for_outstanding_input_and_never_drops() -> None:
    capture = without_comments(read(VOICE_CAPTURE))
    assert "static let directDeliveryWaitLimit: TimeInterval" in capture
    wait_fn = brace_block(capture, "  private func waitForDirectDestination(")
    assert "ContinuousClock.now" in wait_fn
    assert "destinationProvider?()" in wait_fn
    assert "activeDirectRequest?.requestID == request.requestID" in wait_fn

    deliver_direct = brace_block(capture, "  private func deliverDirectResult(")
    assert "await waitForDirectDestination(for: request)" in deliver_direct
    assert "deliverResult(text, for: request, currentDestination: destination)" in deliver_direct
    assert "presentPendingInsert(text)" in deliver_direct


def simulate_direct_delivery(
    *,
    request_doc: str,
    request_gen: int,
    poll_destinations: list[tuple[str, int] | None],
    cancelled_at: int | None = None,
    voice_enabled: bool = True,
    commit_succeeds: bool = True,
) -> str:
    """Reference mirror of waitForDirectDestination + deliverDirectResult + deliverResult."""
    destination = None
    for idx, candidate in enumerate(poll_destinations):
        if cancelled_at is not None and idx >= cancelled_at:
            return "cancelled"
        if not voice_enabled:
            return "cancelled"
        if candidate is not None:
            destination = candidate
            break
    if not voice_enabled:
        return "cancelled"
    if destination is None:
        return "offerInsert"
    doc_id, gen = destination
    if gen != request_gen:
        return "drop"
    if request_doc and doc_id == request_doc:
        return "inserted" if commit_succeeds else "offerInsert"
    return "offerInsert"


@pytest.mark.parametrize(
    ("polls", "cancelled_at", "voice_enabled", "commit_ok", "expected"),
    [
        # Ordinary typing finishes on poll 2 in same field -> auto-insert.
        ([None, None, ("docA", 1)], None, True, True, "inserted"),
        # Ordinary typing finishes on poll 2 in a different field -> offer insert, never auto-insert.
        ([None, ("docB", 1)], None, True, True, "offerInsert"),
        # Outstanding input stays busy past bounded wait -> offer insert, never drop.
        ([None, None, None], None, True, True, "offerInsert"),
        # Keyboard disappeared/cancelled while waiting -> cancelled (no insert/offer).
        ([None, None, ("docA", 1)], 1, True, True, "cancelled"),
        # Voice switch turned off while waiting -> cancelled.
        ([None, ("docA", 1)], None, False, True, "cancelled"),
        # Appearance generation changed -> drop.
        ([None, ("docA", 2)], None, True, True, "drop"),
        # Same field commit returns false while voice still enabled -> offer insert, never drop.
        ([("docA", 1)], None, True, False, "offerInsert"),
    ],
)
def test_vx22_major8_direct_delivery_state_machine(
    polls: list[tuple[str, int] | None],
    cancelled_at: int | None,
    voice_enabled: bool,
    commit_ok: bool,
    expected: str,
) -> None:
    assert (
        simulate_direct_delivery(
            request_doc="docA",
            request_gen=1,
            poll_destinations=polls,
            cancelled_at=cancelled_at,
            voice_enabled=voice_enabled,
            commit_succeeds=commit_ok,
        )
        == expected
    )


def simulate_undo_decision(
    *,
    previous_before: str | None,
    previous_after: str | None,
    previous_selected: str | None,
    has_text: bool,
    had_marked: bool,
    inserted: str,
    post_before: str | None,
    post_after: str | None,
    post_selected: str | None,
) -> bool:
    """Reference mirror of commitVoiceString's offer-undo guard."""
    if not inserted or had_marked:
        return False
    previous_known = previous_before is not None or not has_text
    if not previous_known:
        return False
    if previous_selected:
        return False
    if post_selected:
        return False
    if post_before is None:
        return False
    base = previous_before or ""
    expected = base + inserted
    if post_before != expected:
        return False
    if len(post_before) != len(base) + len(inserted):
        return False
    if not post_before.endswith(inserted):
        return False
    return post_after == previous_after


@pytest.mark.parametrize(
    ("prev_b", "prev_a", "prev_s", "has_t", "marked", "text", "post_b", "post_a", "post_s", "ok"),
    [
        # Refused insertion with equal suffix (好 / 好) -> NO undo.
        ("好", None, None, True, False, "好", "好", None, None, False),
        # Repeated text actually inserted (好 + 好 -> 好好) -> undo allowed.
        ("好", None, None, True, False, "好", "好好", None, None, True),
        # Delayed insertion (unchanged immediately after insertText) -> NO undo.
        ("原文", "结尾", None, True, False, "你好", "原文", "结尾", None, False),
        # Replaced selection -> NO undo.
        ("你好", None, "世界", True, False, "世界", "你好世界", None, None, False),
        # Cut-off / truncated context window -> NO undo.
        ("abcdef", None, None, True, False, "gh", "cdefgh", None, None, False),
        # Empty field insertion -> undo allowed.
        (None, None, None, False, False, "你好", "你好", None, None, True),
        # Unreadable non-empty field (previousBefore nil, hasText true) -> NO undo.
        (None, None, None, True, False, "好", "好", None, None, False),
        # Marked text present before insertion -> NO undo.
        ("原文", None, None, True, True, "你好", "原文你好", None, None, False),
        # Context after cursor changed -> NO undo.
        ("原文", "结尾", None, True, False, "你好", "原文你好", "变化", None, False),
    ],
)
def test_vx22_critical2_undo_guard_truth_table(
    prev_b: str | None,
    prev_a: str | None,
    prev_s: str | None,
    has_t: bool,
    marked: bool,
    text: str,
    post_b: str | None,
    post_a: str | None,
    post_s: str | None,
    ok: bool,
) -> None:
    assert (
        simulate_undo_decision(
            previous_before=prev_b,
            previous_after=prev_a,
            previous_selected=prev_s,
            has_text=has_t,
            had_marked=marked,
            inserted=text,
            post_before=post_b,
            post_after=post_a,
            post_selected=post_s,
        )
        is ok
    )


def simulate_bounded_hotwords(
    raw_rules: str, text: str, max_rules: int = 500, max_len: int = 32_768
) -> str:
    """Reference mirror of deduplicated + bounded directed rule application."""
    seen: set[str] = set()
    directed: list[tuple[str, str]] = []
    for row in raw_rules.splitlines():
        line = row.strip()
        if not line or line.startswith(("#", "//")) or "=" not in line:
            continue
        source, target = (p.strip() for p in line.split("=", 1))
        if not source or not target or source == target:
            continue
        key = source.lower() if source.isascii() else source
        if key in seen:
            continue
        if len(directed) >= max_rules:
            break
        seen.add(key)
        directed.append((source, target))
    directed.sort(key=lambda pair: len(pair[0]), reverse=True)

    if len(text) > max_len:
        return text
    cap = min(max_len, max(256, len(text) * 4))
    out = text
    for wrong, right in directed:
        parts: list[str] = []
        total = 0
        pos = 0
        while True:
            idx = out.find(wrong, pos)
            if idx < 0:
                tail = out[pos:]
                total += len(tail)
                if total > cap:
                    return text
                parts.append(tail)
                break
            head = out[pos:idx]
            total += len(head) + len(right)
            if total > cap:
                return text
            parts.append(head)
            parts.append(right)
            pos = idx + len(wrong)
        out = "".join(parts)
    return out


def test_vx22_major7_hotwords_exponential_and_duplicate_bounds() -> None:
    # 25 identical doubling rules are deduplicated to 1.
    dup = "\n".join(["甲=甲甲"] * 25)
    assert simulate_bounded_hotwords(dup, "甲") == "甲甲"
    # Exponential chain of distinct rules hits length cap and returns original text unchanged.
    chain = "甲=乙乙\n乙=丙丙\n丙=丁丁\n丁=戊戊\n戊=己己\n己=庚庚\n庚=辛辛\n辛=壬壬\n壬=癸癸"
    assert simulate_bounded_hotwords(chain, "甲") == "甲"
    # Single oversized replacement hits length cap without expanding and returns original text.
    giant = "甲=" + ("乙" * 400)
    assert simulate_bounded_hotwords(giant, "甲") == "甲"
