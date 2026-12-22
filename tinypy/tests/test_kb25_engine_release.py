"""KB25: iOS must not suspend the keyboard while the engine still holds the word store.

Phone evidence (2026-12-22, build 6503 and before): 7 crash records with 0xDEAD10CC after the host
app was force-closed, every one inside RimeDestroySession on the engine's thread.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from test_gloss_formatter import swift_tool

ROOT = Path(__file__).resolve().parents[2]

HARNESS = r"""
import Foundation

/// Plays iOS: runs the activity on another thread and can take the time back.
final class FakeSystem: @unchecked Sendable {
  private let lock = NSLock()
  private var activities: [EngineRelease.Activity] = []
  private var running = 0
  let gives: Bool
  init(gives: Bool = true) { self.gives = gives }

  func request(_ activity: @escaping EngineRelease.Activity) {
    lock.withLock { activities.append(activity); running += 1 }
    Thread.detachNewThread { [self] in
      activity(!gives)
      lock.withLock { running -= 1 }
    }
  }
  func expire() { for activity in lock.withLock({ activities }) { activity(true) } }
  func forget() { lock.withLock { activities = [] } }
  var held: Int { lock.withLock { running } }
  func waitUntilFree(_ seconds: Double) -> Bool {
    let end = Date(timeIntervalSinceNow: seconds)
    while Date() < end { if held == 0 { return true }; usleep(2_000) }
    return held == 0
  }
}

func check(_ condition: Bool, _ name: String) {
  if !condition { print("FAILED: \(name)"); exit(1) }
}

nonisolated(unsafe) var pending: [() -> Void] = []

@main struct Main {
  static func main() {
    var system = FakeSystem()
    var release: EngineRelease? = EngineRelease(request: system.request)
    let start = Date()
    release!.hold(atMost: 30)
    release!.hold(atMost: 30)
    check(Date().timeIntervalSince(start) < 1, "hold never blocks the caller")
    usleep(100_000)
    check(system.held == 2, "both holds last while the engine works")
    release!.destroyInputContext(using: { done, context in pending.append { done(context) } })
    weak var watched = release
    release = nil
    usleep(100_000)
    check(system.held == 2, "asking for the teardown is not the end of it")
    check(pending.count == 1, "one engine job")
    watched!.cancel()
    usleep(100_000)
    check(system.held == 2, "a keyboard that comes back does not cut a running teardown short")
    pending.removeFirst()()
    check(system.waitUntilFree(2), "every hold ends when the engine is done")
    system.forget()
    system = FakeSystem()
    check(watched == nil, "nothing keeps the object after the last hold")

    let late = EngineRelease(request: system.request)
    late.hold(atMost: 30)
    usleep(100_000)
    check(system.held == 1, "a hidden keyboard is held")
    late.cancel()
    check(system.waitUntilFree(2), "the hold ends when the keyboard comes back")
    late.hold(atMost: 30)
    check(system.waitUntilFree(2), "a hold after the end returns at once")

    let taken = FakeSystem()
    let expiring = EngineRelease(request: taken.request)
    expiring.hold(atMost: 30)
    usleep(100_000)
    taken.expire()
    check(taken.waitUntilFree(2), "a hold ends when iOS takes the time back")

    let refusing = FakeSystem(gives: false)
    let refused = EngineRelease(request: refusing.request)
    refused.hold(atMost: 30)
    check(refusing.waitUntilFree(2), "no time given: nothing waits")

    let stuck = FakeSystem()
    let engineStuck = EngineRelease(request: stuck.request)
    engineStuck.hold(atMost: 0.3)
    check(stuck.waitUntilFree(3), "a stuck engine is not waited for beyond the limit")

    let closing = FakeSystem()
    let closed = EngineRelease(request: closing.request)
    closed.hold(atMost: 30)
    nonisolated(unsafe) var heldAtTheEnd = -1
    closed.destroyInputContext(
      using: { done, context in done(context) }, then: { heldAtTheEnd = closing.held })
    usleep(100_000)
    check(closing.held == 1, "the last step still has its time")
    RunLoop.main.run(until: Date(timeIntervalSinceNow: 0.3))
    check(heldAtTheEnd == 1, "the last step runs on the main thread before the hold ends")
    check(closing.waitUntilFree(2), "and then the hold ends")
    print("EngineRelease: all checks passed")
  }
}
"""


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def body(source: str, start: str, end: str) -> str:
    return source.split(start, 1)[1].split(end, 1)[0]


def test_engine_release_runs(tmp_path: Path) -> None:
    swift = swift_tool()
    swiftc = Path(swift).with_name("swiftc") if swift else None
    if swiftc is None or not swiftc.is_file():
        swiftc = shutil.which("swiftc")
    if not swiftc:
        pytest.skip("Swift compiler unavailable")
    harness = tmp_path / "harness.swift"
    harness.write_text(HARNESS, encoding="utf-8")
    exe = tmp_path / "engine_release_test"
    source = ROOT / "keyboard" / "EngineRelease.swift"
    compiled = subprocess.run(
        [str(swiftc), "-swift-version", "6", "-parse-as-library", source, harness, "-o", exe],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert compiled.returncode == 0, compiled.stderr
    result = subprocess.run(
        [str(exe)], capture_output=True, encoding="utf-8", check=False, timeout=60
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "EngineRelease: all checks passed" in result.stdout


def test_teardown_asks_for_time_before_it_starts() -> None:
    controller = read("keyboard/KeyboardViewController.swift")
    teardown = body(controller, "\n  deinit {", "\n  }\n")
    # A teardown of its own: the one of the hidden keyboard may have ended already.
    fresh = teardown.index("engineRelease = EngineRelease()")
    hold = teardown.index("engineRelease.hold(atMost: 5)")
    assert fresh < hold < teardown.index("releaseEngine {")
    assert controller.count("Fcitx.destroyInputContext(uuid, done, context)") == 1
    runtime = read("common/runtime_keyboard.cpp")
    job = body(runtime, "void destroyInputContext(", "\n}\n")
    assert job.index("frontend->destroyInputContext(program);") < job.index("done(context);")


def test_a_hidden_keyboard_lets_go_of_the_store_unless_it_comes_back() -> None:
    controller = read("keyboard/KeyboardViewController.swift")
    disappear = body(controller, "override func viewWillDisappear(", "\n  }\n")
    hold = disappear.index("engineRelease.hold(atMost: 5)")
    guard = disappear.index("self.appearanceGeneration == hiddenGeneration")
    assert hold < guard < disappear.index("self.releaseEngine()")
    assert disappear.index("appearanceGeneration &+= 1") < disappear.index(
        "let hiddenGeneration = appearanceGeneration"
    )
    assert "hiddenSessionDelay: TimeInterval = 1\n" in controller
    appear = body(controller, "override func viewWillAppear(", "\n  }\n")
    assert appear.index("engineRelease.cancel()") < appear.index("engineRelease = EngineRelease()")


def test_a_heavy_process_ends_only_when_no_keyboard_exists_and_the_store_is_closed() -> None:
    controller = read("keyboard/KeyboardViewController.swift")
    assert controller.count("restartIfHeavy(closed: closed)") == 1
    assert "releaseEngine { Self.restartIfHeavy(closed: closed) }" in body(
        controller, "\n  deinit {", "\n  }\n"
    )
    restart = body(controller, "private static func restartIfHeavy(", "\n  }\n")
    leave = restart.index("_exit(EXIT_SUCCESS)")
    for condition in (
        "liveControllerCount == 0",
        "ContinuousClock.now - closed < .seconds(1)",
        "footprint > restartFootprint",
    ):
        assert restart.index(condition) < restart.index("else { return }") < leave
    assert "restartFootprint: UInt64 = 80 << 20" in controller


def test_the_file_is_part_of_the_keyboard_and_of_ci() -> None:
    assert "keyboard/EngineRelease.swift" in read("keyboard/CMakeLists.txt")
    assert "tinypy/tests/test_kb25_engine_release.py" in read(".github/workflows/ci.yml")


def test_switch_key_globe_is_as_large_as_apples_on_modern_keycaps() -> None:
    # iPhone Duo light sheet of e2e 50962366063: Apple 60 px, TinyPY 75 px at 0.45.
    keys = read("uipanel/Key.swift")
    view = body(keys, "struct NextKeyboardView: View", "struct GlobeView: View")
    assert ".frame(height: height * (modernPhoneKeycaps ? 0.36 : 0.45))" in view
