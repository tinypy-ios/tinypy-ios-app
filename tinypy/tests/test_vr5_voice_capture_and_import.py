"""VR5 host tests: voice capture generation/cancellation and glossary import (m5)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from test_gloss_formatter import swift_tool
from test_r10_safe_traits import without_comments

ROOT = Path(__file__).resolve().parents[2]
VOICE_CAPTURE = ROOT / "keyboard" / "Voice" / "VoiceCapture.swift"
VOICE_RECORDER = ROOT / "src" / "Voice" / "VoiceRecorder.swift"
USER_GLOSS_IMPORT = ROOT / "src" / "UserGlossImport.swift"


def read_text(path: Path) -> str:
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


def extract_embedded_voice_js() -> str:
    source = read_text(VOICE_CAPTURE)
    match = re.search(
        r'private static let html = """\s*(.*?)\s*"""',
        source,
        flags=re.DOTALL,
    )
    assert match is not None, "Could not locate embedded VoiceCapture HTML"
    html = match.group(1)
    script_match = re.search(r"<script>(.*?)</script>", html, flags=re.DOTALL)
    assert script_match is not None, "Could not locate <script> in VoiceCapture HTML"
    return script_match.group(1)


NODE_HARNESS_PREFIX = r"""
const vm = require('vm');

function createHarness(scriptSource) {
  let now = 0;
  let nextTimerId = 1;
  const timers = new Map();
  const clearedTimers = [];
  const allScheduledTimers = [];
  const messages = [];
  const streams = [];
  const audioContexts = [];
  const pendingMedia = [];
  const pendingResumes = [];
  let mediaCallCount = 0;

  function makeDeferred() {
    let resolve, reject;
    const promise = new Promise((res, rej) => {
      resolve = res;
      reject = rej;
    });
    return { promise, resolve, reject };
  }

  function makeStream(id) {
    const track = {
      id: `track-${id}`,
      stopped: false,
      stopCount: 0,
      stop() {
        this.stopped = true;
        this.stopCount += 1;
      },
    };
    const stream = {
      id: `stream-${id}`,
      tracks: [track],
      getTracks() {
        return this.tracks;
      },
    };
    streams.push(stream);
    return stream;
  }

  class FakeAudioContext {
    constructor(options) {
      this.id = audioContexts.length + 1;
      this.options = options;
      this.sampleRate = (options && options.sampleRate) || 16000;
      this.closed = false;
      this.closeCount = 0;
      this.disconnected = 0;
      this.processor = null;
      audioContexts.push(this);
    }
    resume() {
      const deferred = makeDeferred();
      deferred.context = this;
      pendingResumes.push(deferred);
      return deferred.promise;
    }
    createMediaStreamSource(stream) {
      return {
        stream,
        connect() {},
        disconnect: () => {
          this.disconnected += 1;
        },
      };
    }
    createScriptProcessor() {
      const node = {
        onaudioprocess: null,
        connect() {},
        disconnect: () => {
          this.disconnected += 1;
        },
      };
      this.processor = node;
      return node;
    }
    createGain() {
      return {
        gain: { value: 1 },
        connect() {},
        disconnect: () => {
          this.disconnected += 1;
        },
      };
    }
    close() {
      this.closed = true;
      this.closeCount += 1;
      return Promise.resolve();
    }
  }

  const sandbox = {
    Math,
    Number,
    Array,
    Map,
    Set,
    Object,
    String,
    Error,
    Int16Array,
    Uint8Array,
    Promise,
    btoa: (str) => Buffer.from(str, 'binary').toString('base64'),
    setTimeout: (fn, delay) => {
      const id = nextTimerId++;
      const entry = { id, fn, due: now + Number(delay || 0), fired: false, cleared: false };
      timers.set(id, entry);
      allScheduledTimers.push(entry);
      return id;
    },
    clearTimeout: (id) => {
      const entry = timers.get(id);
      if (entry) {
        entry.cleared = true;
        timers.delete(id);
        clearedTimers.push(id);
      }
    },
    AudioContext: FakeAudioContext,
    navigator: {
      mediaDevices: {
        getUserMedia() {
          mediaCallCount += 1;
          const deferred = makeDeferred();
          deferred.callId = mediaCallCount;
          pendingMedia.push(deferred);
          return deferred.promise;
        },
      },
    },
    window: {
      isSecureContext: true,
      webkit: {
        messageHandlers: {
          voice: {
            postMessage(body) {
              messages.push(JSON.parse(JSON.stringify(body)));
            },
          },
        },
      },
    },
  };

  vm.createContext(sandbox);
  vm.runInContext(scriptSource, sandbox);

  async function flushMicrotasks(ticks = 6) {
    for (let i = 0; i < ticks; i += 1) {
      await Promise.resolve();
    }
  }

  function advanceTime(ms) {
    now += ms;
    const due = Array.from(timers.values())
      .filter((entry) => entry.due <= now)
      .sort((a, b) => a.due - b.due || a.id - b.id);
    for (const entry of due) {
      if (!timers.has(entry.id)) continue;
      timers.delete(entry.id);
      entry.fired = true;
      entry.fn();
    }
  }

  function activeTracks() {
    return streams.flatMap((s) => s.tracks).filter((t) => !t.stopped).length;
  }

  function openAudioContexts() {
    return audioContexts.filter((ctx) => !ctx.closed).length;
  }

  function snapshot() {
    return {
      messages,
      streamCount: streams.length,
      trackStopCounts: streams.map((s) => s.tracks[0].stopCount),
      activeTrackCount: activeTracks(),
      audioContextCount: audioContexts.length,
      openAudioContextCount: openAudioContexts(),
      pendingTimerCount: timers.size,
      clearedTimerCount: clearedTimers.length,
      scheduledTimerCount: allScheduledTimers.length,
    };
  }

  return {
    sandbox,
    messages,
    streams,
    audioContexts,
    pendingMedia,
    pendingResumes,
    timers,
    allScheduledTimers,
    makeStream,
    flushMicrotasks,
    advanceTime,
    snapshot,
  };
}
"""


def run_js_scenario(scenario_body: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.fail("node is required to run embedded VoiceCapture JavaScript tests")
    js_source = extract_embedded_voice_js()
    runner = (
        NODE_HARNESS_PREFIX
        + f"\nconst SCRIPT_SOURCE = {json.dumps(js_source)};\n"
        + "(async () => {\n"
        + "  const h = createHarness(SCRIPT_SOURCE);\n"
        + scenario_body
        + "\n  process.stdout.write(JSON.stringify(h.snapshot()));\n"
        + "})().catch((err) => { console.error(err); process.exit(1); });\n"
    )
    result = subprocess.run(
        [node, "-"],
        input=runner,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, (
        f"Node harness failed:\n{result.stderr}\n{result.stdout}"
    )
    return json.loads(result.stdout)


# ---------------------------------------------------------------------------
# 1. Voice: delayed microphone cancellation, stop, dismiss, timers, voice-off
# ---------------------------------------------------------------------------


def test_stop_during_get_user_media_releases_late_stream_and_never_starts() -> None:
    snap = run_js_scenario(
        """
        const p = h.sandbox.startCapture(1);
        h.sandbox.stopCapture(1);
        const s1 = h.makeStream(1);
        h.pendingMedia.shift().resolve(s1);
        await h.flushMicrotasks();
        while (h.pendingResumes.length) h.pendingResumes.shift().resolve();
        await p;
        await h.flushMicrotasks();
        """
    )
    assert snap["streamCount"] == 1
    assert snap["activeTrackCount"] == 0, f"Late stream left active: {snap}"
    assert snap["trackStopCounts"] == [1]
    assert snap["audioContextCount"] == 0, f"AudioContext opened after stop: {snap}"
    assert snap["pendingTimerCount"] == 0
    assert not any(m.get("event") == "started" for m in snap["messages"])


def test_stop_during_audio_resume_closes_context_and_stops_stream() -> None:
    snap = run_js_scenario(
        """
        const p = h.sandbox.startCapture(1);
        const s1 = h.makeStream(1);
        h.pendingMedia.shift().resolve(s1);
        await h.flushMicrotasks();
        // Now suspended inside await audio.resume()
        h.sandbox.stopCapture(1);
        h.pendingResumes.shift().resolve();
        await p;
        await h.flushMicrotasks();
        """
    )
    assert snap["activeTrackCount"] == 0, (
        f"Stream left active after resume stop: {snap}"
    )
    assert snap["openAudioContextCount"] == 0, f"AudioContext left open: {snap}"
    assert snap["pendingTimerCount"] == 0
    assert not any(m.get("event") == "started" for m in snap["messages"])


def test_dismiss_during_acquisition_releases_late_stream_within_one_tick() -> None:
    # Keyboard dismiss calls cancelDirectRequest() -> cancelCapture(gen).
    snap = run_js_scenario(
        """
        const p = h.sandbox.startCapture(1);
        h.sandbox.cancelCapture(1);
        const s1 = h.makeStream(1);
        h.pendingMedia.shift().resolve(s1);
        // One event-loop tick after getUserMedia resolves:
        await new Promise((resolve) => setImmediate(resolve));
        const activeAfterOneTick = h.streams.flatMap((s) => s.tracks).filter((t) => !t.stopped).length;
        while (h.pendingResumes.length) h.pendingResumes.shift().resolve();
        await p;
        if (activeAfterOneTick !== 0) {
          throw new Error(`Stream still active one tick after resolve: ${activeAfterOneTick}`);
        }
        """
    )
    assert snap["activeTrackCount"] == 0, f"Stream still active after dismiss: {snap}"
    assert snap["trackStopCounts"] == [1]
    assert snap["audioContextCount"] == 0
    assert snap["messages"] == [], (
        f"Unexpected events after dismiss: {snap['messages']}"
    )


def test_dismiss_during_audio_resume_releases_immediately_and_swallows_close_error() -> (
    None
):
    snap = run_js_scenario(
        """
        const p = h.sandbox.startCapture(1);
        h.pendingMedia.shift().resolve(h.makeStream(1));
        await h.flushMicrotasks();
        h.sandbox.cancelCapture(1);
        // Stream and context are closed right away even before resume settles.
        if (h.streams[0].tracks[0].stopCount !== 1 || !h.audioContexts[0].closed) {
          throw new Error('cancelCapture did not release resources immediately');
        }
        h.pendingResumes.shift().reject(Object.assign(new Error('closed'), { name: 'InvalidStateError' }));
        await p;
        await h.flushMicrotasks();
        """
    )
    assert snap["activeTrackCount"] == 0
    assert snap["openAudioContextCount"] == 0
    assert snap["messages"] == [], (
        f"Stale error emitted after cancel: {snap['messages']}"
    )


def test_voice_key_turned_off_during_acquisition_cancels_all_captures() -> None:
    # Turning off voice key calls releaseWebView() -> cancelCapture() with no arg.
    snap = run_js_scenario(
        """
        const p1 = h.sandbox.startCapture(1);
        h.sandbox.cancelCapture();
        h.pendingMedia.shift().resolve(h.makeStream(1));
        await h.flushMicrotasks();
        while (h.pendingResumes.length) h.pendingResumes.shift().resolve();
        await p1;
        await h.flushMicrotasks();
        """
    )
    assert snap["activeTrackCount"] == 0, (
        f"Stream left active after voice key off: {snap}"
    )
    assert snap["trackStopCounts"] == [1]
    assert snap["audioContextCount"] == 0
    assert snap["messages"] == []


def test_two_quick_recordings_first_timer_never_stops_second() -> None:
    snap = run_js_scenario(
        """
        // Start recording 1 at t=0
        const p1 = h.sandbox.startCapture(1);
        h.pendingMedia.shift().resolve(h.makeStream(1));
        await h.flushMicrotasks();
        h.pendingResumes.shift().resolve();
        await p1;
        await h.flushMicrotasks();

        // Advance 30s, cancel recording 1, start recording 2 at t=30s
        h.advanceTime(30000);
        h.sandbox.cancelCapture(1);
        const p2 = h.sandbox.startCapture(2);
        h.pendingMedia.shift().resolve(h.makeStream(2));
        await h.flushMicrotasks();
        h.pendingResumes.shift().resolve();
        await p2;
        await h.flushMicrotasks();

        // Advance another 35s (t=65s: past recording 1's 60s deadline, before recording 2's 90s)
        h.advanceTime(35000);
        // Also defensively invoke recording 1's original timer callback directly to verify
        // generation guarding even if a timer fired anyway.
        if (h.allScheduledTimers.length > 0) {
          h.allScheduledTimers[0].fn();
        }
        await h.flushMicrotasks();
        """
    )
    assert snap["clearedTimerCount"] >= 1, (
        f"Recording 1 timer was never cleared: {snap}"
    )
    assert snap["activeTrackCount"] == 1, (
        f"Recording 2 was stopped by recording 1 timer: {snap}"
    )
    assert snap["openAudioContextCount"] == 1
    assert snap["trackStopCounts"] == [1, 0]
    started = [m for m in snap["messages"] if m.get("event") == "started"]
    stopped = [m for m in snap["messages"] if m.get("event") == "stopped"]
    assert started == [
        {"event": "started", "generation": 1},
        {"event": "started", "generation": 2},
    ], f"Missing or wrong generation stamps on started: {started}"
    assert stopped == [], f"Recording 2 unexpectedly stopped: {stopped}"


def test_two_quick_recordings_late_first_stream_released_without_affecting_second() -> (
    None
):
    snap = run_js_scenario(
        """
        const p1 = h.sandbox.startCapture(1);
        // Recording 2 starts before recording 1's getUserMedia resolves.
        const p2 = h.sandbox.startCapture(2);
        // Recording 2 resolves first and starts listening.
        h.pendingMedia[1].resolve(h.makeStream(2));
        await h.flushMicrotasks();
        h.pendingResumes.shift().resolve();
        await p2;
        await h.flushMicrotasks();
        // Recording 1's getUserMedia resolves late.
        h.pendingMedia[0].resolve(h.makeStream(1));
        await p1;
        await h.flushMicrotasks();
        // Emit one audio frame on recording 2, then stop recording 2.
        h.audioContexts[0].processor.onaudioprocess({
          inputBuffer: { getChannelData: () => new Float32Array(160).fill(0.25) },
        });
        h.sandbox.stopCapture(2);
        await h.flushMicrotasks();
        """
    )
    assert snap["activeTrackCount"] == 0
    assert snap["trackStopCounts"] == [1, 1], f"Both streams must be stopped: {snap}"
    events = [(m.get("event"), m.get("generation")) for m in snap["messages"]]
    assert events == [("started", 2), ("pcm", 2), ("stopped", 2)], (
        f"Unexpected events: {events}"
    )


def test_swift_capture_generation_guards_and_delayed_listening_banner() -> None:
    capture = without_comments(read_text(VOICE_CAPTURE))

    # beginCapture must show preparing, never "正在听", and pass generation to JS.
    begin_capture = brace_block(capture, "  private func beginCapture()")
    assert 'status = "preparing"' in begin_capture
    assert 'message = "正在准备…"' in begin_capture
    assert "正在听" not in begin_capture
    assert "startCapture(\\(generation))" in begin_capture

    # "正在听" is only shown when a matching "started" event arrives from JS.
    did_receive = brace_block(capture, "  public func userContentController(")
    started_case = did_receive.split('case "started":', 1)[1].split('case "pcm":', 1)[0]
    assert "eventGeneration(from: body)" in started_case
    assert "activeCaptureGeneration == generation" in started_case
    assert "captureRunning = true" in started_case
    assert 'self.message = "正在听… 松开发送"' in started_case
    assert "cancelCapture(\\(generation))" in started_case

    # pcm and stopped events also require matching generation.
    pcm_case = did_receive.split('case "pcm":', 1)[1].split('case "stopped":', 1)[0]
    assert "eventGeneration(from: body)" in pcm_case
    assert "activeCaptureGeneration == generation" in pcm_case
    assert "captureRunning" in pcm_case

    stopped_case = did_receive.split('case "stopped":', 1)[1].split('case "error":', 1)[
        0
    ]
    assert "eventGeneration(from: body)" in stopped_case
    assert "activeCaptureGeneration == generation" in stopped_case

    # Permission callback denies if capture was cancelled, dismissed, or voice key turned off.
    permission = brace_block(
        capture,
        "  public func webView(\n    _ webView: WKWebView,\n    requestMediaCapturePermissionFor",
    )
    assert "vm.voiceKeyShown" in permission
    assert "activeCaptureGeneration != nil" in permission
    assert "!captureCancelled" in permission
    assert "activeDirectRequest != nil" in permission

    # finish() cancels during preparing (before "started") and stops with generation when running.
    finish_fn = brace_block(capture, "  func finish()")
    assert 'status == "preparing" || status == "recording"' in finish_fn
    assert "pendingStart || (routeA && !captureRunning)" in finish_fn
    assert 'showError("等出现“正在听”再说话")' in finish_fn
    assert "stopCapture(\\(generation))" in finish_fn

    # useFallback cancels any pending JS capture generation so a late stream never collides.
    fallback = brace_block(capture, "  private func useFallback()")
    assert "cancelCapture(\\(cancelledGeneration))" in fallback

    # Status view never falls back to "正在听" while preparing.
    status_view = brace_block(capture, "struct VoiceStatusView: View")
    assert 'case "preparing": return "正在准备…"' in status_view

    # App fallback recorder checks pendingCancel/pendingStop before starting AVAudioRecorder
    # and guards meter polling with a generation id.
    recorder_raw = read_text(VOICE_RECORDER)
    recorder = without_comments(recorder_raw)
    start_rec = brace_block(recorder, "  private func start(requestID: String?)")
    assert start_rec.index("!self.pendingCancel") < start_rec.index("AVAudioRecorder(")
    assert start_rec.index("!self.pendingStop") < start_rec.index("AVAudioRecorder(")
    assert "captureGeneration" in recorder
    recording_view = brace_block(recorder_raw, "struct VoiceRecordingView: View")
    assert 'case "recording": return "正在听…"' in recording_view
    assert 'default: return "正在准备…"' in recording_view


def test_recording_2_own_60s_timer_stops_recording_2_with_generation_stamp() -> None:
    snap = run_js_scenario(
        """
        const p1 = h.sandbox.startCapture(1);
        h.pendingMedia.shift().resolve(h.makeStream(1));
        await h.flushMicrotasks();
        h.pendingResumes.shift().resolve();
        await p1;
        await h.flushMicrotasks();

        h.advanceTime(15000);
        h.sandbox.stopCapture(1);
        const p2 = h.sandbox.startCapture(2);
        h.pendingMedia.shift().resolve(h.makeStream(2));
        await h.flushMicrotasks();
        h.pendingResumes.shift().resolve();
        await p2;
        await h.flushMicrotasks();

        // Advance 50s (t=65s: past recording 1's 60s, before recording 2's 75s) -> still running.
        h.advanceTime(50000);
        if (h.streams[1].tracks[0].stopped) {
          throw new Error('Recording 2 stopped before its own 60s timer');
        }
        // Advance another 10s (t=75s: recording 2 hits its own 60s limit).
        h.advanceTime(10000);
        await h.flushMicrotasks();
        """
    )
    assert snap["activeTrackCount"] == 0
    assert snap["openAudioContextCount"] == 0
    assert snap["pendingTimerCount"] == 0
    events = [(m.get("event"), m.get("generation")) for m in snap["messages"]]
    assert events == [
        ("started", 1),
        ("stopped", 1),
        ("started", 2),
        ("stopped", 2),
    ], f"Unexpected lifecycle events: {events}"


def test_vr5_owned_swift_files_follow_format_line_limits() -> None:
    for path in (VOICE_CAPTURE, VOICE_RECORDER, USER_GLOSS_IMPORT):
        for lineno, line in enumerate(read_text(path).splitlines(), start=1):
            assert len(line) <= 100, f"{path.name}:{lineno} is {len(line)} chars"
            assert not re.search(r"[ \t]+$", line), (
                f"{path.name}:{lineno} has trailing whitespace"
            )


def test_swift_bridge_permission_denial_and_stale_event_rejection() -> None:
    """Exercise VoiceRuntime's generation/permission rules against the real embedded JS."""
    snap = run_js_scenario(
        """
        // Simulate Swift VoiceRuntime state talking to the real JS capture functions.
        const runtime = {
          voiceKeyShown: true,
          captureGeneration: 0,
          activeCaptureGeneration: null,
          captureCancelled: false,
          captureRunning: false,
          routeA: false,
          stopping: false,
          status: 'idle',
          message: null,
          pcmChunks: 0,
          transcribed: 0,
          permissionDecisions: [],
          start() {
            if (!this.voiceKeyShown) return null;
            this.cancelDirectRequest();
            this.captureGeneration += 1;
            const gen = this.captureGeneration;
            this.activeCaptureGeneration = gen;
            this.captureCancelled = false;
            this.captureRunning = false;
            this.routeA = true;
            this.stopping = false;
            this.status = 'preparing';
            this.message = '正在准备…';
            return h.sandbox.startCapture(gen);
          },
          requestPermission() {
            const allow = this.voiceKeyShown
              && this.activeCaptureGeneration !== null
              && !this.captureCancelled
              && this.routeA
              && !this.stopping;
            this.permissionDecisions.push(allow ? 'grant' : 'deny');
            return allow;
          },
          cancelDirectRequest() {
            const gen = this.activeCaptureGeneration;
            this.captureCancelled = true;
            this.captureGeneration += 1;
            this.activeCaptureGeneration = null;
            this.captureRunning = false;
            this.routeA = false;
            this.stopping = false;
            if (gen !== null) h.sandbox.cancelCapture(gen);
            this.status = 'idle';
            this.message = null;
          },
          turnVoiceOff() {
            this.voiceKeyShown = false;
            this.captureCancelled = true;
            this.captureGeneration += 1;
            this.activeCaptureGeneration = null;
            this.captureRunning = false;
            h.sandbox.cancelCapture();
            this.routeA = false;
            this.stopping = false;
            this.status = 'idle';
            this.message = null;
          },
          finish() {
            if (this.status !== 'preparing' && this.status !== 'recording') return;
            if (this.routeA && !this.captureRunning) {
              this.cancelDirectRequest();
              this.status = 'error';
              this.message = '等出现“正在听”再说话';
              return;
            }
            const gen = this.activeCaptureGeneration;
            this.captureRunning = false;
            this.stopping = true;
            this.status = 'recognizing';
            this.message = '识别中…';
            h.sandbox.stopCapture(gen);
          },
          receive(body) {
            if (!this.voiceKeyShown) return;
            const gen = body.generation;
            if (body.event === 'started') {
              if (!this.routeA || this.stopping || this.captureCancelled
                  || this.activeCaptureGeneration !== gen) {
                h.sandbox.cancelCapture(gen);
                return;
              }
              this.captureRunning = true;
              this.status = 'recording';
              this.message = '正在听… 松开发送';
            } else if (body.event === 'pcm') {
              if (this.activeCaptureGeneration !== gen || !this.captureRunning
                  || this.stopping || this.captureCancelled) return;
              this.pcmChunks += 1;
            } else if (body.event === 'stopped') {
              if (this.activeCaptureGeneration !== gen || this.captureCancelled) return;
              this.stopping = false;
              this.captureRunning = false;
              this.activeCaptureGeneration = null;
              this.transcribed += 1;
            }
          },
        };

        // Case 1: start -> still preparing -> finish before started -> error, no listening.
        const p1 = runtime.start();
        if (runtime.status !== 'preparing' || (runtime.message || '').includes('正在听')) {
          throw new Error(`Listening shown before capture started: ${runtime.status} ${runtime.message}`);
        }
        runtime.finish();
        if (runtime.message !== '等出现“正在听”再说话') {
          throw new Error(`Unexpected early-release message: ${runtime.message}`);
        }
        if (runtime.requestPermission()) {
          throw new Error('Permission granted after early release');
        }
        h.pendingMedia.shift().resolve(h.makeStream(1));
        await p1;
        await h.flushMicrotasks();

        // Case 2: start -> dismiss during acquisition -> permission denied, stream stopped.
        const p2 = runtime.start();
        runtime.cancelDirectRequest();
        if (runtime.requestPermission()) {
          throw new Error('Permission granted after dismiss');
        }
        h.pendingMedia.shift().resolve(h.makeStream(2));
        await p2;
        await h.flushMicrotasks();

        // Case 3: start -> voice key off during acquisition -> permission denied, stream stopped.
        const p3 = runtime.start();
        runtime.turnVoiceOff();
        if (runtime.requestPermission()) {
          throw new Error('Permission granted after voice key turned off');
        }
        h.pendingMedia.shift().resolve(h.makeStream(3));
        await p3;
        await h.flushMicrotasks();

        // Case 4: re-enable voice, start real recording, deliver stale gen-1 events -> ignored.
        runtime.voiceKeyShown = true;
        const p4 = runtime.start();
        const activeGen = runtime.activeCaptureGeneration;
        if (!runtime.requestPermission()) {
          throw new Error('Permission denied for active uncancelled capture');
        }
        // Deliver stale events from an older generation before active capture starts.
        runtime.receive({ event: 'started', generation: activeGen - 1 });
        runtime.receive({ event: 'pcm', generation: activeGen - 1, data: 'AAAA', level: 0.5 });
        runtime.receive({ event: 'stopped', generation: activeGen - 1 });
        if (runtime.status !== 'preparing' || runtime.pcmChunks !== 0 || runtime.transcribed !== 0) {
          throw new Error('Stale generation events mutated active capture state');
        }
        // Now active capture finishes acquiring -> shows listening only now.
        h.pendingMedia.shift().resolve(h.makeStream(4));
        await h.flushMicrotasks();
        h.pendingResumes.shift().resolve();
        await p4;
        await h.flushMicrotasks();
        const startedMsg = h.messages[h.messages.length - 1];
        runtime.receive(startedMsg);
        if (runtime.status !== 'recording' || runtime.message !== '正在听… 松开发送') {
          throw new Error(`Listening not shown after started: ${runtime.status} ${runtime.message}`);
        }
        runtime.finish();
        await h.flushMicrotasks();
        runtime.receive(h.messages[h.messages.length - 1]);
        if (runtime.transcribed !== 1) {
          throw new Error(`Expected 1 transcription, got ${runtime.transcribed}`);
        }
        """
    )
    assert snap["activeTrackCount"] == 0
    assert snap["openAudioContextCount"] == 0
    assert snap["pendingTimerCount"] == 0
    assert snap["trackStopCounts"] == [1, 1, 1, 1]


# ---------------------------------------------------------------------------
# 2. Import (m5): keep merging replacements that fit; plain skip-reason message
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GlossEntry:
    word: str
    reading: str
    gloss: str
    english: bool = False

    @property
    def entry_id(self) -> bytes:
        return (
            f"en\t{self.word}" if self.english else f"{self.word}\t{self.reading}"
        ).encode("utf-8")

    @property
    def line(self) -> str:
        return (
            f"en\t{self.word}\t{self.gloss}"
            if self.english
            else f"{self.word}\t{self.reading}\t{self.gloss}"
        )


def grouped(value: int) -> str:
    return f"{value:,}"


def format_import_message(
    imported: int,
    replaced: int,
    skipped: int,
    over_limit: int = 0,
    input_truncated: bool = False,
) -> str:
    first = f"导入 {grouped(imported)} 条"
    if replaced > 0:
        first += f"，其中替换 {grouped(replaced)} 条"
    if skipped > 0:
        first += f"，跳过 {grouped(skipped)} 行（空行、注释或格式不对）"
    parts = [first]
    if over_limit > 0:
        parts.append(f"超出上限没导入 {grouped(over_limit)} 条")
    if input_truncated:
        parts.append("文件太长，后面没读完")
    return "；".join(parts)


def mirror_merge(
    existing_entries: list[GlossEntry],
    incoming_entries: list[GlossEntry],
    *,
    max_entries: int = 20_000,
    max_bytes: int = 1024 * 1024,
    source_skipped: int = 0,
    source_over_limit: int = 0,
    input_truncated: bool = False,
) -> tuple[list[GlossEntry], dict]:
    existing = {e.entry_id: len(e.line.encode("utf-8")) + 1 for e in existing_entries}
    byte_count = sum(existing.values())
    count = len(existing_entries)
    accepted: list[GlossEntry] = []
    replaced = 0
    for entry in incoming_entries:
        previous = existing.get(entry.entry_id)
        line_bytes = len(entry.line.encode("utf-8")) + 1
        next_bytes = byte_count + line_bytes - (previous or 0)
        next_count = count + (1 if previous is None else 0)
        if next_bytes > max_bytes or next_count > max_entries:
            continue
        accepted.append(entry)
        if previous is not None:
            replaced += 1
        existing[entry.entry_id] = line_bytes
        byte_count = next_bytes
        count = next_count
    merge_over_limit = len(incoming_entries) - len(accepted)
    ids = {e.entry_id for e in accepted}
    final_entries = [e for e in existing_entries if e.entry_id not in ids] + accepted
    over_limit = source_over_limit + merge_over_limit
    return final_entries, {
        "imported": len(accepted),
        "replaced": replaced,
        "skipped": source_skipped,
        "over_limit": over_limit,
        "input_truncated": input_truncated,
        "message": format_import_message(
            len(accepted), replaced, source_skipped, over_limit, input_truncated
        ),
    }


def test_import_source_continues_past_over_limit_and_reports_plain_message() -> None:
    source = without_comments(read_text(USER_GLOSS_IMPORT))
    merge_fn = brace_block(source, "  mutating func merge(_ source: Self)")
    assert "continue" in merge_fn, (
        "merge(_:) must continue past entries that do not fit"
    )
    assert "break" not in merge_fn, (
        "merge(_:) must not break at the first over-limit entry"
    )
    assert "mergeOverLimit = source.entries.count - accepted.count" in merge_fn

    msg_prop = brace_block(source, "  var message: String")
    assert "其中替换 \\(updated) 条" in msg_prop
    assert "空行、注释或格式不对" in msg_prop
    assert "超出上限没导入" in msg_prop
    assert "文件太长，后面没读完" in msg_prop


def test_import_m5_full_table_and_shrinking_replacement_scenarios() -> None:
    # 1. Full entry count: an early new entry exceeds max_entries, but a later replacement fits.
    existing = [GlossEntry(f"词{i}", "*", "old") for i in range(5)]
    incoming = [
        GlossEntry("新词", "*", "new"),
        GlossEntry("词2", "*", "updated"),
    ]
    final_entries, res = mirror_merge(existing, incoming, max_entries=5)
    assert res["imported"] == 1
    assert res["replaced"] == 1
    assert res["over_limit"] == 1
    assert res["message"] == "导入 1 条，其中替换 1 条；超出上限没导入 1 条"
    assert "\n" not in res["message"]
    assert any(e.word == "词2" and e.gloss == "updated" for e in final_entries)
    assert not any(e.word == "新词" for e in final_entries)

    # 2. Byte-full table: an oversized entry is skipped, a shrinking replacement frees bytes,
    #    and a following small entry now fits.
    long_gloss = "x" * 100
    byte_existing = [GlossEntry("大词", "*", long_gloss), GlossEntry("小词", "*", "a")]
    current_bytes = sum(len(e.line.encode("utf-8")) + 1 for e in byte_existing)
    byte_incoming = [
        GlossEntry("太大", "*", "y" * 40),
        GlossEntry("大词", "*", "short"),
        GlossEntry("后续", "*", "fits"),
    ]
    final_byte, byte_res = mirror_merge(
        byte_existing, byte_incoming, max_entries=10, max_bytes=current_bytes + 5
    )
    assert byte_res["imported"] == 2
    assert byte_res["replaced"] == 1
    assert byte_res["over_limit"] == 1
    assert any(e.word == "大词" and e.gloss == "short" for e in final_byte)
    assert any(e.word == "后续" and e.gloss == "fits" for e in final_byte)
    assert not any(e.word == "太大" for e in final_byte)

    # 3. Combined skip reasons stay on one short line with clear explanations.
    msg = format_import_message(3, 1, 2, over_limit=4, input_truncated=True)
    assert msg == (
        "导入 3 条，其中替换 1 条，跳过 2 行（空行、注释或格式不对）；"
        "超出上限没导入 4 条；文件太长，后面没读完"
    )
    assert "\n" not in msg


def test_swift_import_m5_compiled(tmp_path: Path) -> None:
    swift = swift_tool()
    swiftc = Path(swift).with_name("swiftc") if swift else None
    if swiftc is None or not swiftc.is_file():
        swiftc = shutil.which("swiftc")
    if not swiftc:
        pytest.skip("Swift compiler unavailable")

    main = tmp_path / "main.swift"
    exe = tmp_path / ("vr5_gloss_test.exe" if os.name == "nt" else "vr5_gloss_test")
    main.write_text(
        r"""
import Foundation
func check(_ ok: @autoclosure () -> Bool, _ message: String) {
  guard ok() else { print(message); exit(1) }
}

// 1. Full 20,000-entry table: new entry first (over limit), existing replacement second (fits).
var full = UserGlossTable(Data((0..<UserGlossTable.maxEntries).map {
  "词\($0)\t*\told\n"
}.joined().utf8))
let afterOverflow = UserGlossTable(
  Data("额外\t*\textra\n词0\t*\tshorter\n# comment\n".utf8),
  preservingOtherLines: false
)
let fullResult = full.merge(afterOverflow)
check(
  fullResult == UserGlossImportResult(imported: 1, replaced: 1, skipped: 1, overLimit: 1),
  "replacement after over-limit entry was dropped: \(fullResult)"
)
check(
  fullResult.message == "导入 1 条，其中替换 1 条，跳过 1 行（空行、注释或格式不对）；超出上限没导入 1 条",
  "wrong full-table message: \(fullResult.message)"
)
check(
  full.entries.first(where: { $0.word == "词0" })?.gloss == "shorter",
  "replacement gloss was not applied"
)
check(full.dataForImport != nil, "merged table exceeded import limit")

// 2. Byte-full 1 MiB table: oversized entry first, shrinking replacement second, small new third.
let baseLine = "大词\t*\t\n".utf8.count
let huge = String(repeating: "x", count: UserGlossTable.maxBytes - baseLine)
var byteFull = UserGlossTable(Data("大词\t*\t\(huge)\n".utf8))
check(byteFull.data.count == UserGlossTable.maxBytes, "bad byte-full fixture")
let shrinkSource = UserGlossTable(
  Data("溢出\t*\ttoo-big\n大词\t*\tsmall\n新词\t*\tok\n".utf8),
  preservingOtherLines: false
)
let shrinkResult = byteFull.merge(shrinkSource)
check(
  shrinkResult == UserGlossImportResult(imported: 2, replaced: 1, skipped: 0, overLimit: 1),
  "shrinking replacement did not free space for later entry: \(shrinkResult)"
)
check(
  shrinkResult.message == "导入 2 条，其中替换 1 条；超出上限没导入 1 条",
  "wrong shrinking message: \(shrinkResult.message)"
)
check(
  byteFull.entries.first(where: { $0.word == "大词" })?.gloss == "small"
    && byteFull.entries.first(where: { $0.word == "新词" })?.gloss == "ok",
  "merged entries missing shrinking replacement or subsequent entry"
)
check(byteFull.dataForImport != nil, "shrinking merge exceeded import limit")
""",
        encoding="utf-8",
    )
    compile_result = subprocess.run(
        [
            str(swiftc),
            "-swift-version",
            "6",
            str(USER_GLOSS_IMPORT),
            str(main),
            "-o",
            str(exe),
        ],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert compile_result.returncode == 0, compile_result.stderr
    run_result = subprocess.run(
        [str(exe)], cwd=tmp_path, capture_output=True, encoding="utf-8", check=False
    )
    assert run_result.returncode == 0, run_result.stdout + run_result.stderr
