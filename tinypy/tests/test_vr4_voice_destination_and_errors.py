"""VR4 host tests: voice destination ownership, cancellation, and unified error mapping."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from test_r10_safe_traits import swift_function, without_comments

ROOT = Path(__file__).resolve().parents[2]
VOICE_SHARED = ROOT / "src" / "Voice" / "VoiceShared.swift"
VOICE_RELAY = ROOT / "src" / "Voice" / "VoiceRelayClient.swift"
VOICE_RECORDER = ROOT / "src" / "Voice" / "VoiceRecorder.swift"
VOICE_CAPTURE = ROOT / "keyboard" / "Voice" / "VoiceCapture.swift"
CONTROLLER = ROOT / "keyboard" / "KeyboardViewController.swift"


def read_swift(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def brace_block(source: str, signature: str) -> str:
    start = source.index(signature)
    open_brace = source.index("{", start)
    depth = 0
    for idx in range(open_brace, len(source)):
        char = source[idx]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[start : idx + 1]
    raise AssertionError(f"Unclosed block for {signature!r}")


@dataclass(frozen=True)
class Destination:
    document_identifier: str
    appearance_generation: int


@dataclass(frozen=True)
class RequestStamp:
    request_id: str
    document_identifier: str
    appearance_generation: int
    is_fallback: bool = False


def decide_delivery(
    request: RequestStamp,
    current_request_id: str | None,
    current_destination: Destination | None,
    voice_enabled: bool,
) -> str:
    """Reference mirror of VoiceDestinationPolicy.decide in VoiceShared.swift."""
    if (
        not voice_enabled
        or current_request_id is None
        or request.request_id != current_request_id
    ):
        return "drop"
    if current_destination is None:
        return "drop"
    if (
        not request.is_fallback
        and current_destination.appearance_generation != request.appearance_generation
    ):
        return "drop"
    if (
        request.document_identifier
        and current_destination.document_identifier == request.document_identifier
    ):
        return "insert"
    return "offerInsert"


MESSAGES = {
    "network": "没有网络",
    "temporaryRefusal": "语音暂时不可用，请稍后再试",
    "dailyQuota": "每日语音额度已用完",
    "credentialRejected": "语音授权失效，请稍后再试",
    "other": "语音识别没有成功",
}


def classify_error(
    kind: str,
    *,
    reason: str = "",
    status: int = 0,
    limit: str | None = None,
) -> tuple[str, str]:
    """Reference mirror of VoiceRelayErrorCategory.classify in VoiceRelayClient.swift."""
    if kind == "network":
        category = "network"
    elif kind == "installCredentialRejected":
        category = "credentialRejected"
    elif kind == "refused":
        normalized_limit = limit.strip().lower() if limit is not None else None
        if status == 429:
            if (
                normalized_limit == "daily"
                or normalized_limit is None
                and any(
                    token in reason.lower()
                    for token in ("daily", "quota", "allowance", "额度")
                )
            ):
                category = "dailyQuota"
            else:
                category = "temporaryRefusal"
        elif status in (401, 403):
            category = "credentialRejected"
        elif status in (408, 502, 503, 504):
            category = "temporaryRefusal"
        else:
            category = "other"
    else:
        category = "other"
    return category, MESSAGES[category]


# ---------------------------------------------------------------------------
# 1. Destination policy truth table & Swift source verification
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("request_stamp", "current_id", "current_dest", "voice_enabled", "expected"),
    [
        # Direct recognition: exact same doc + same appearance + active request -> auto-insert
        (
            RequestStamp("r1", "doc-A", 5, False),
            "r1",
            Destination("doc-A", 5),
            True,
            "insert",
        ),
        # Direct recognition: field switched in same appearance -> tappable candidate-strip item
        (
            RequestStamp("r1", "doc-A", 5, False),
            "r1",
            Destination("doc-B", 5),
            True,
            "offerInsert",
        ),
        # Direct recognition: origin doc unreadable/empty in same appearance -> never auto-insert
        (
            RequestStamp("r1", "", 5, False),
            "r1",
            Destination("doc-A", 5),
            True,
            "offerInsert",
        ),
        # Direct recognition: keyboard disappeared and reappeared (new generation) -> drop
        (
            RequestStamp("r1", "doc-A", 5, False),
            "r1",
            Destination("doc-A", 7),
            True,
            "drop",
        ),
        # Direct recognition: superseded by newer request or cancelled -> drop
        (
            RequestStamp("r1", "doc-A", 5, False),
            "r2",
            Destination("doc-A", 5),
            True,
            "drop",
        ),
        (
            RequestStamp("r1", "doc-A", 5, False),
            None,
            Destination("doc-A", 5),
            True,
            "drop",
        ),
        # Direct recognition: voice key switched off mid-request -> drop
        (
            RequestStamp("r1", "doc-A", 5, False),
            "r1",
            Destination("doc-A", 5),
            False,
            "drop",
        ),
        # Direct recognition: no active host field -> drop
        (RequestStamp("r1", "doc-A", 5, False), "r1", None, True, "drop"),
        # App fallback: returned to the same field (appearanceGeneration advanced) -> auto-insert
        (
            RequestStamp("r1", "doc-A", 5, True),
            "r1",
            Destination("doc-A", 7),
            True,
            "insert",
        ),
        # App fallback: returned to a different field or recipient -> tappable insert item
        (
            RequestStamp("r1", "doc-A", 5, True),
            "r1",
            Destination("doc-B", 7),
            True,
            "offerInsert",
        ),
        # App fallback: origin doc was empty -> tappable insert item (never blind auto-insert)
        (
            RequestStamp("r1", "", 5, True),
            "r1",
            Destination("doc-A", 7),
            True,
            "offerInsert",
        ),
        # App fallback: stale result from an earlier request -> drop
        (
            RequestStamp("r1", "doc-A", 5, True),
            "r2",
            Destination("doc-A", 7),
            True,
            "drop",
        ),
        # App fallback: voice key turned off while away -> drop
        (
            RequestStamp("r1", "doc-A", 5, True),
            "r1",
            Destination("doc-A", 7),
            False,
            "drop",
        ),
    ],
)
def test_destination_policy_truth_table(
    request_stamp: RequestStamp,
    current_id: str | None,
    current_dest: Destination | None,
    voice_enabled: bool,
    expected: str,
) -> None:
    assert (
        decide_delivery(request_stamp, current_id, current_dest, voice_enabled)
        == expected
    )


def test_swift_destination_policy_and_stamping_contract() -> None:
    shared = without_comments(read_swift(VOICE_SHARED))
    decide = brace_block(shared, "  public static func decide(")
    assert (
        decide.index(
            "guard voiceEnabled, let currentRequestID, request.requestID == currentRequestID"
        )
        < decide.index("guard let current = currentDestination")
        < decide.index(
            "!request.isFallback && current.appearanceGeneration != request.appearanceGeneration"
        )
        < decide.index("!request.documentIdentifier.isEmpty")
        < decide.index("current.documentIdentifier == request.documentIdentifier")
        < decide.index("return .insert")
        < decide.index("return .offerInsert")
    )

    capture = without_comments(read_swift(VOICE_CAPTURE))
    # No bare client.commitString remains in VoiceCapture.swift.
    assert "client.commitString(" not in capture

    start = brace_block(capture, "  func start()")
    assert (
        start.index("let destination = destinationProvider?()")
        < start.index("let stamp = VoiceRequestStamp(")
        < start.index("activeDirectRequest = stamp")
        < start.index("guard loaded else")
    )

    fallback = brace_block(capture, "  private func useFallback()")
    assert "let origin = activeDirectRequest" in fallback
    assert "isFallback: true" in fallback
    assert "TinyPYVoice.setPendingRequest(stamp)" in fallback
    assert 'openURL("fcitx://voice/record?request=\\(stamp.requestID)")' in brace_block(
        read_swift(VOICE_CAPTURE), "  private func useFallback()"
    )

    deliver = brace_block(capture, "  private func deliverResult(")
    assert "VoiceDestinationPolicy.decide(" in deliver
    assert "case .insert:" in deliver
    assert "voiceCommitter?(text, request.destination, !request.isFallback)" in deliver
    assert "case .offerInsert:" in deliver
    assert "presentPendingInsert(text)" in deliver
    assert "case .drop:" in deliver

    refresh = brace_block(capture, "  private func refreshFallbackState()")
    assert (
        refresh.index("if let peeked = TinyPYVoice.peekResult()")
        < refresh.index("guard peeked.requestID == pending.requestID else")
        < refresh.index("guard destinationProvider?() != nil else { return }")
        < refresh.index("TinyPYVoice.takeResult()")
        < refresh.index("deliverResult(result.text, for: pending)")
    )

    # Tappable candidate-strip insert item and dismiss button.
    status_view = brace_block(capture, "struct VoiceStatusView: View")
    assert 'Text("插入：\\(text)")' in status_view
    assert 'accessibilityIdentifier("TinyPYVoicePendingInsert")' in status_view
    assert "voice.insertPendingResult()" in status_view
    assert "voice.dismissPendingResult()" in status_view

    # KeyboardViewController re-checks document and appearance generation right before insert.
    controller = without_comments(read_swift(CONTROLLER))
    commit_voice = swift_function(controller, "  private func commitVoiceString(")
    assert (
        commit_voice.index(
            "guard acceptsFcitxCommands, hasAppearedForCurrentAppearance"
        )
        < commit_voice.index("guard !expected.documentIdentifier.isEmpty")
        < commit_voice.index(
            "if requireSameAppearance, appearanceGeneration != expected.appearanceGeneration"
        )
        < commit_voice.index(
            "guard currentDocumentIdentifier() == expected.documentIdentifier"
        )
        < commit_voice.index("commitString(text)")
    )
    current_dest = swift_function(controller, "  private func currentVoiceDestination(")
    assert current_dest.index(
        "guard acceptsFcitxCommands, hasAppearedForCurrentAppearance"
    ) < current_dest.index("currentDocumentIdentifier()")

    # App fallback recorder preserves and validates requestID end to end.
    recorder = without_comments(read_swift(VOICE_RECORDER))
    assert "TinyPYVoice.requestID(from: url)" in recorder
    assert "TinyPYVoice.setResult(text, requestID: requestID)" in recorder
    assert "self.activeRequestID == requestID" in recorder
    assert "tinypy-voice-\\(resolvedRequestID).wav" in recorder


# ---------------------------------------------------------------------------
# 2. Cancellation on keyboard disappear, voice-key off, and key press
# ---------------------------------------------------------------------------


def test_cancellation_on_disappear_and_voice_switch_off() -> None:
    capture = without_comments(read_swift(VOICE_CAPTURE))
    disappear = brace_block(capture, "  public func disappear(")
    assert (
        "if let ownerID, let activeHostID, ownerID != activeHostID { return }"
        in disappear
    )
    assert "fallbackTimer?.invalidate()" in disappear
    assert "cancelDirectRequest()" in disappear
    assert 'status == "pendingInsert" || status == "error"' in disappear

    cancel_direct = brace_block(capture, "  private func cancelDirectRequest()")
    assert "recognitionTask?.cancel()" in cancel_direct
    assert 'webView?.evaluateJavaScript("cancelCapture()")' in cancel_direct
    assert "activeDirectRequest = nil" in cancel_direct
    assert "if hadDirect && pendingFallbackRequest == nil" in cancel_direct

    clear_status = brace_block(capture, "  public func clearStatus()")
    assert "cancelDirectRequest()" in clear_status
    assert "clearFallbackRequest()" in clear_status
    assert "reset()" in clear_status

    release_wv = brace_block(capture, "  func releaseWebView()")
    assert release_wv.index(
        'webView.evaluateJavaScript("cancelCapture()")'
    ) < release_wv.index("webView.stopLoading()")

    controller = without_comments(read_swift(CONTROLLER))
    will_appear = swift_function(controller, "  override func viewWillAppear(")
    assert "attachVoiceRuntime()" in will_appear
    will_disappear = swift_function(controller, "  override func viewWillDisappear(")
    assert "VoiceRuntime.shared.disappear(ownerID: uuid)" in will_disappear


def test_error_and_pending_status_clear_on_next_key_press() -> None:
    capture = without_comments(read_swift(VOICE_CAPTURE))
    dismiss = brace_block(capture, "  public func dismissTransientStatus()")
    assert 'status == "error"' in dismiss
    assert "pendingInsert" not in dismiss
    assert "reset()" in dismiss

    show_error = brace_block(capture, "  private func showError(")
    assert "errorGeneration &+= 1" in show_error
    assert "self.errorGeneration == generation" in show_error

    controller = without_comments(read_swift(CONTROLLER))
    key_pressed = swift_function(controller, "  public func keyPressed(")
    forward_key = swift_function(controller, "  public func forwardKey(")
    assert key_pressed.index(
        "VoiceRuntime.shared.dismissTransientStatus()"
    ) < key_pressed.index("enqueueInputEvent(")
    assert forward_key.index(
        "VoiceRuntime.shared.dismissTransientStatus()"
    ) < forward_key.index("enqueueInputEvent(")


# ---------------------------------------------------------------------------
# 3. Unified error mapping & single automatic re-registration on 401
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "reason", "status", "limit", "expected_cat", "expected_msg"),
    [
        ("network", "", 0, None, "network", "没有网络"),
        (
            "refused",
            "今天的共享语音额度用完了",
            429,
            "daily",
            "dailyQuota",
            "每日语音额度已用完",
        ),
        (
            "refused",
            "daily quota exceeded",
            429,
            None,
            "dailyQuota",
            "每日语音额度已用完",
        ),
        (
            "refused",
            "今天的共享语音额度用完了",
            429,
            None,
            "dailyQuota",
            "每日语音额度已用完",
        ),
        (
            "refused",
            "今天的共享语音额度用完了",
            429,
            "registration",
            "temporaryRefusal",
            "语音暂时不可用，请稍后再试",
        ),
        (
            "refused",
            "rate limit",
            429,
            "rate",
            "temporaryRefusal",
            "语音暂时不可用，请稍后再试",
        ),
        (
            "refused",
            "HTTP 429",
            429,
            None,
            "temporaryRefusal",
            "语音暂时不可用，请稍后再试",
        ),
        (
            "refused",
            "request timeout",
            408,
            None,
            "temporaryRefusal",
            "语音暂时不可用，请稍后再试",
        ),
        (
            "refused",
            "transcription refused",
            502,
            None,
            "temporaryRefusal",
            "语音暂时不可用，请稍后再试",
        ),
        (
            "refused",
            "TinyPY relay unavailable",
            503,
            None,
            "temporaryRefusal",
            "语音暂时不可用，请稍后再试",
        ),
        (
            "refused",
            "gateway timeout",
            504,
            None,
            "temporaryRefusal",
            "语音暂时不可用，请稍后再试",
        ),
        (
            "installCredentialRejected",
            "",
            0,
            None,
            "credentialRejected",
            "语音授权失效，请稍后再试",
        ),
        (
            "refused",
            "unauthorized",
            401,
            None,
            "credentialRejected",
            "语音授权失效，请稍后再试",
        ),
        (
            "refused",
            "forbidden",
            403,
            None,
            "credentialRejected",
            "语音授权失效，请稍后再试",
        ),
        (
            "refused",
            "invalid TinyPY WAV recording",
            400,
            None,
            "other",
            "语音识别没有成功",
        ),
        (
            "refused",
            "request too large or empty",
            413,
            None,
            "other",
            "语音识别没有成功",
        ),
        ("refused", "internal error", 500, None, "other", "语音识别没有成功"),
        ("unavailable", "", 0, None, "other", "语音识别没有成功"),
        ("invalidResponse", "", 0, None, "other", "语音识别没有成功"),
        ("emptyTranscript", "", 0, None, "other", "语音识别没有成功"),
        ("unknown", "", 0, None, "other", "语音识别没有成功"),
    ],
)
def test_unified_error_mapping_truth_table(
    kind: str,
    reason: str,
    status: int,
    limit: str | None,
    expected_cat: str,
    expected_msg: str,
) -> None:
    assert classify_error(kind, reason=reason, status=status, limit=limit) == (
        expected_cat,
        expected_msg,
    )


def test_both_paths_share_one_error_mapper_and_recover_from_rejected_install_credential() -> (
    None
):
    relay = without_comments(read_swift(VOICE_RELAY))
    capture = without_comments(read_swift(VOICE_CAPTURE))
    recorder = without_comments(read_swift(VOICE_RECORDER))

    # Every category message in Swift matches MESSAGES exactly.
    for case_name, message in MESSAGES.items():
        assert f'case .{case_name}:\n      return "{message}"' in relay

    # Both direct and fallback paths delegate to VoiceRelayClient.errorMessage(for:).
    transcribe_capture = brace_block(capture, "  private func transcribe()")
    assert "VoiceRelayClient.errorMessage(for: error)" in transcribe_capture
    assert "switch error as? VoiceRelayError" not in transcribe_capture

    finish_recorder = brace_block(
        recorder, "  nonisolated func audioRecorderDidFinishRecording("
    )
    assert "VoiceRelayClient.errorMessage(for: error)" in finish_recorder
    assert "catch VoiceRelayError.refused" not in finish_recorder
    assert "catch VoiceRelayError.network" not in finish_recorder

    # Token renewal clears credentials and re-registers once automatically on 401.
    fetch = brace_block(relay, "  private static func fetch()")
    assert (
        fetch.index("let install = try await VoiceRelayStore.credentials()")
        < fetch.index("return try await requestToken(with: install)")
        < fetch.index("catch VoiceRelayError.refused(_, 401, _)")
        < fetch.index("VoiceRelayStore.clearCredentials()")
        < fetch.index("let refreshed = try await VoiceRelayStore.credentials()")
        < fetch.index("return try await requestToken(with: refreshed)")
        < fetch.index("throw VoiceRelayError.installCredentialRejected")
    )

    # Clear removes both stored records from keychain and app group.
    clear_fn = brace_block(relay, "  private func clear()")
    assert 'try remove("install")' in clear_fn
    assert 'try remove("registration")' in clear_fn
    remove_fn = brace_block(relay, "  private func remove(")
    assert "SecItemDelete(" in remove_fn
    assert "FileManager.default.removeItem(" in remove_fn

    # Transcribe retry still rejected with 401 clears credentials and classifies as rejected.
    transcribe_relay = brace_block(relay, "  public static func transcribe(")
    assert (
        transcribe_relay.index("let retry = try await VoiceRelaySession.shared.token()")
        < transcribe_relay.index("await VoiceRelaySession.shared.invalidate(retry)")
        < transcribe_relay.index("VoiceRelayStore.clearCredentials()")
        < transcribe_relay.index("throw VoiceRelayError.installCredentialRejected")
    )

    # Transport preserves the string limit kind ("daily" vs "registration").
    send_fn = brace_block(relay, "  static func send<Response: Decodable>(")
    assert 'object?["limit"] as? String' in send_fn
    assert "throw VoiceRelayError.refused(error, http.statusCode, limit)" in send_fn


def test_swift6_public_delegates_and_line_limits() -> None:
    capture = read_swift(VOICE_CAPTURE)
    assert "public final class VoiceRuntime:" in capture
    for signature in (
        "public func userContentController(",
        "public func webView(\n    _ webView: WKWebView,\n    requestMediaCapturePermissionFor",
        "public func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!)",
        "public func webView(\n    _ webView: WKWebView, didFail navigation: WKNavigation!",
        "public func webView(\n    _ webView: WKWebView, didFailProvisionalNavigation",
    ):
        assert signature in capture, signature

    for path in (VOICE_SHARED, VOICE_RELAY, VOICE_RECORDER, CONTROLLER):
        for lineno, line in enumerate(
            path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            assert len(line) <= 100, f"{path.name}:{lineno} is {len(line)} chars"
            assert not re.search(r"[ \t]+$", line), (
                f"{path.name}:{lineno} has trailing whitespace"
            )
