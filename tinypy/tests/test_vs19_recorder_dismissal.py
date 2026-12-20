"""Host contracts for the app recorder. Hardware and SwiftUI gestures need an iPhone."""

from test_vr4_voice_destination_and_errors import (
    ROOT,
    VOICE_CAPTURE,
    VOICE_RECORDER,
    VOICE_SHARED,
    brace_block,
    read_swift,
    without_comments,
)

RECORDER = without_comments(read_swift(VOICE_RECORDER))
CONTENT = without_comments(read_swift(ROOT / "src" / "ContentView.swift"))
CANCEL = brace_block(RECORDER, "private func cancel(")
FINISH = brace_block(RECORDER, "nonisolated func audioRecorderDidFinishRecording(")


def ordered(source: str, *steps: str) -> None:
    offset = 0
    for step in steps:
        offset = source.index(step, offset) + len(step)


def test_swipe_and_cancel_target_only_the_original_sheet():
    ordered(
        CONTENT,
        ".sheet(item: voiceRecorder.sheet) { presentation in",
        ".onAppear { voiceRecorder.begin(presentation) }",
        ".onDisappear { voiceRecorder.dismiss(presentation) }",
    )
    ordered(
        brace_block(RECORDER, "var sheet:"),
        "let original = presenting",
        "if value == nil, let original { self.dismiss(original) }",
    )
    assert 'Button("取消") { recorder.dismiss(presentation) }' in RECORDER
    ordered(
        brace_block(RECORDER, "private func present("),
        "dismiss(presenting)",
        "captureGeneration &+= 1",
        "presenting = Presentation(id: captureGeneration, requestID: resolvedRequestID)",
    )
    ordered(
        brace_block(RECORDER, "func dismiss("),
        "guard presenting?.id == presentation.id else { return }",
        "cancel(requestID: presentation.requestID)",
    )
    ordered(
        CANCEL,
        "requestID == cancelledID",
        "captureGeneration &+= 1",
        "presenting = nil",
    )


def test_dismiss_before_permission_returns_cannot_start_microphone():
    ordered(CANCEL, "pendingCancel = true", "startTask?.cancel()", "presenting = nil")
    ordered(
        brace_block(RECORDER, "private func start("),
        "await requestPermission()",
        "!Task.isCancelled",
        "!self.pendingCancel",
        "self.presenting?.id == generation",
        "self.activeRequestID == resolvedRequestID",
        "else { return }",
        "guard TinyPYVoice.enabled",
        "guard allowed",
        "session.setActive(true",
        "audioRecorder.record(",
    )


def test_dismiss_during_recording_stops_audio_and_ignores_late_delegate():
    ordered(
        CANCEL,
        "recorder?.delegate = nil",
        "recorder?.stop()",
        "recorder = nil",
        "removeItem(at: oldURL)",
        "TinyPYVoice.clearResult()",
        'TinyPYVoice.writeState("idle", requestID: cancelledID)',
        "setActive(false",
    )
    ordered(
        FINISH,
        "ObjectIdentifier(current) == source",
        "let presentation = self.presenting",
        "self.recordingURL == url",
        "else { return }",
        "setActive(false",
        "VoiceRelayClient.transcribe",
    )


def test_dismiss_during_recognition_suppresses_result_error_and_stale_cleanup():
    ordered(CANCEL, "transcriptionTask?.cancel()", "presenting = nil")
    ordered(
        FINISH,
        "guard let self, !Task.isCancelled, self.presenting?.id == presentation.id",
        "defer {",
        "if self.presenting?.id == presentation.id",
        "removeItem(at: url)",
        "self.presenting = nil",
        "await VoiceRelayClient.transcribe",
        "guard !Task.isCancelled, self.activeRequestID == requestID",
        "self.presenting?.id == presentation.id",
        "else { return }",
        "guard TinyPYVoice.enabled",
        "switch result",
        "TinyPYVoice.setResult(",
        'TinyPYVoice.writeState("done"',
        "case .failure",
        "VoiceRelayClient.errorMessage",
    )


def test_background_cancels_preparation_and_live_capture():
    ordered(
        CONTENT,
        "UIApplication.didEnterBackgroundNotification",
        "voiceRecorder.enterBackground()",
    )
    assert "if !submitted, let presenting { dismiss(presenting) }" in brace_block(
        RECORDER, "func enterBackground("
    )
    ordered(
        brace_block(RECORDER, "private func present("),
        "submitted = false",
        "presenting =",
    )
    assert "submitted = true" not in brace_block(RECORDER, "private func start(")


def test_return_to_original_app_preserves_submitted_result_and_clears_cancelled_request():
    ordered(
        brace_block(RECORDER, "private func stop("),
        "submitted = true",
        "recorder.stop()",
    )
    ordered(
        FINISH,
        "self.submitted = true",
        "self.presenting = nil",
        "TinyPYVoice.setResult",
    )
    refresh = brace_block(
        without_comments(read_swift(VOICE_CAPTURE)),
        "private func refreshFallbackState(",
    )
    ordered(
        refresh,
        "result.requestID == pending.requestID",
        "deliverResult(result.text, for: pending)",
        'state.status == "idle"',
        "clearFallbackRequest()",
        "reset()",
    )


def test_switch_off_cancels_live_recording_and_voice_defaults_off():
    shared = without_comments(read_swift(VOICE_SHARED))
    assert '== "1"' in brace_block(shared, "public static var enabled:")
    ordered(
        shared,
        "public static func setEnabled(",
        "CFNotificationCenterPostNotification",
        "enabledSettingChanged",
    )
    assert "_ = TinyPYVoice.forwardEnabledSettingChanges" in RECORDER
    ordered(
        CONTENT, "TinyPYVoice.enabledSettingChangedHere", "voiceRecorder.checkEnabled()"
    )
    assert "if !TinyPYVoice.enabled, let presenting { dismiss(presenting) }" in RECORDER
    ordered(
        brace_block(RECORDER, "private func present("),
        "guard TinyPYVoice.enabled else { return }",
        "presenting = Presentation(",
    )
