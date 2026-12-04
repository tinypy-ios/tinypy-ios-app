import UIKit
import UIKit.UIGestureRecognizerSubclass
import os

private let touchTraceLogger = Logger(subsystem: "app.tinypy.ios.Rime", category: "latency")

// Seconds on the uptime clock (UITouch.timestamp, UIEvent.timestamp) as nanoseconds.
private func touchTraceNanoseconds(_ seconds: TimeInterval) -> UInt64 {
  let nanoseconds = (seconds * 1_000_000_000).rounded()
  if !nanoseconds.isFinite || nanoseconds < 0 || nanoseconds >= 1.8e19 {
    return 0
  }
  return UInt64(nanoseconds)
}

private func touchTracePoints(_ value: CGFloat) -> Int {
  if !value.isFinite {
    return 0
  }
  return Int(max(-1_000_000, min(1_000_000, value.rounded())))
}

// Diagnostic only (round 14, never released): what UIKit hands the keyboard extension for every
// touch, next to what SwiftUI's key gestures make of it. One record when a touch begins and one
// when it ends or is cancelled, with the touch's own time, the event's time and the time this
// code ran. A touch that arrives late or out of order can then be told from one the keys
// reorder or merge. The recognizer never recognizes, prevents or delays anything.
@MainActor
final class TouchTraceRecognizer: UIGestureRecognizer, UIGestureRecognizerDelegate {
  private static var nextSerial = 1

  // The touches that have begun and not ended yet. UIKit reuses UITouch objects, so a touch
  // gets a new number every time it begins.
  private var serials: [ObjectIdentifier: Int] = [:]

  static func make() -> TouchTraceRecognizer {
    let recognizer = TouchTraceRecognizer(target: nil, action: nil)
    recognizer.cancelsTouchesInView = false
    recognizer.delaysTouchesBegan = false
    recognizer.delaysTouchesEnded = false
    recognizer.delegate = recognizer
    return recognizer
  }

  private func logTouch(
    _ phase: String, _ touch: UITouch, _ event: UIEvent, serial: Int, batch: Int, now: UInt64
  ) {
    let location = touch.location(in: view)
    var message = "event=uikit_touch t_ns=\(now) phase=\(phase) serial=\(serial)"
    message += " touch_ns=\(touchTraceNanoseconds(touch.timestamp))"
    message += " uievent_ns=\(touchTraceNanoseconds(event.timestamp))"
    message += " batch=\(batch) taps=\(touch.tapCount)"
    message += " x=\(touchTracePoints(location.x)) y=\(touchTracePoints(location.y))"
    touchTraceLogger.notice("\(message, privacy: .public)")
  }

  private func finish(_ phase: String, _ touches: Set<UITouch>, _ event: UIEvent) {
    let now = DispatchTime.now().uptimeNanoseconds
    for touch in touches {
      // 0: a touch whose beginning was not seen.
      let serial = serials.removeValue(forKey: ObjectIdentifier(touch)) ?? 0
      logTouch(phase, touch, event, serial: serial, batch: touches.count, now: now)
    }
    // Failing only after the last touch lets UIKit reset the recognizer between touch sequences
    // and still deliver every touch of an overlapping one.
    if serials.isEmpty && state == .possible {
      state = .failed
    }
  }

  override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent) {
    super.touchesBegan(touches, with: event)
    let now = DispatchTime.now().uptimeNanoseconds
    for touch in touches {
      let id = ObjectIdentifier(touch)
      var serial = serials[id] ?? 0
      if serial == 0 {
        serial = TouchTraceRecognizer.nextSerial
        TouchTraceRecognizer.nextSerial += 1
        serials[id] = serial
      }
      logTouch("began", touch, event, serial: serial, batch: touches.count, now: now)
    }
  }

  override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent) {
    super.touchesEnded(touches, with: event)
    finish("ended", touches, event)
  }

  override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent) {
    super.touchesCancelled(touches, with: event)
    finish("cancelled", touches, event)
  }

  override func reset() {
    super.reset()
    serials.removeAll()
  }

  override func canPrevent(_ preventedGestureRecognizer: UIGestureRecognizer) -> Bool {
    return false
  }

  override func canBePrevented(by preventingGestureRecognizer: UIGestureRecognizer) -> Bool {
    return false
  }

  func gestureRecognizer(
    _ gestureRecognizer: UIGestureRecognizer,
    shouldRecognizeSimultaneouslyWith otherGestureRecognizer: UIGestureRecognizer
  ) -> Bool {
    return true
  }
}
