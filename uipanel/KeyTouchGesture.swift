import SwiftUI
import UIKit
import UIKit.UIGestureRecognizerSubclass

// The touch of one key, taken from UIKit. DragGesture(minimumDistance: 0) reports a touch-down
// late on iOS 27 (93 ms at the median of our trace), so a second touch inside that delay was
// typed before the first one or dropped. This recognizer begins in touchesBegan itself. It
// follows the first touch that lands on its key and ignores any other until that touch is over.
// It never prevents, delays or waits for another recognizer, so two keys held together each get
// their own touch at once.
@MainActor
final class KeyTouchRecognizer: UIGestureRecognizer, UIGestureRecognizerDelegate {
  private var trackedTouch: UITouch?

  // UITouch.timestamp of the tracked touch's latest event: seconds on the uptime clock. It is
  // kept after reset(), which UIKit calls once the touch is over.
  private(set) var touchTimestamp: TimeInterval = 0

  static func make() -> KeyTouchRecognizer {
    let recognizer = KeyTouchRecognizer(target: nil, action: nil)
    recognizer.cancelsTouchesInView = false
    recognizer.delaysTouchesBegan = false
    recognizer.delaysTouchesEnded = false
    recognizer.delegate = recognizer
    return recognizer
  }

  // When the tracked touch last changed, as the wall-clock time the key handlers compare.
  var touchEventTime: Date {
    let age = ProcessInfo.processInfo.systemUptime - touchTimestamp
    return Date(timeIntervalSinceNow: -age)
  }

  // Moves, ends or cancels the gesture with the tracked touch. Touches this recognizer ignored
  // never arrive here, and any other touch changes nothing.
  private func follow(_ touches: Set<UITouch>, to next: UIGestureRecognizer.State) {
    guard let touch = trackedTouch, touches.contains(touch) else {
      return
    }
    if state != .began && state != .changed {
      return
    }
    touchTimestamp = touch.timestamp
    state = next
  }

  override func touchesBegan(_ touches: Set<UITouch>, with event: UIEvent) {
    super.touchesBegan(touches, with: event)
    for touch in touches {
      if trackedTouch == nil && state == .possible {
        // The touch-down is the gesture: no distance to cover and nothing to wait for.
        trackedTouch = touch
        touchTimestamp = touch.timestamp
        state = .began
      } else if touch !== trackedTouch {
        ignore(touch, for: event)
      }
    }
  }

  override func touchesMoved(_ touches: Set<UITouch>, with event: UIEvent) {
    super.touchesMoved(touches, with: event)
    follow(touches, to: .changed)
  }

  override func touchesEnded(_ touches: Set<UITouch>, with event: UIEvent) {
    super.touchesEnded(touches, with: event)
    follow(touches, to: .ended)
  }

  override func touchesCancelled(_ touches: Set<UITouch>, with event: UIEvent) {
    super.touchesCancelled(touches, with: event)
    follow(touches, to: .cancelled)
  }

  override func reset() {
    super.reset()
    trackedTouch = nil
  }

  // The tracked touch's own position, also in the action UIKit sends when the touch has lifted.
  override func location(in view: UIView?) -> CGPoint {
    guard let touch = trackedTouch else {
      return super.location(in: view)
    }
    return touch.location(in: view)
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

// Puts a KeyTouchRecognizer on a key. Locations are in the key's own coordinate space, as
// DragGesture gives them, and the times are those of the touch events.
@available(iOS 18.0, *)
struct KeyTouchGesture: UIGestureRecognizerRepresentable {
  let onStart: (CGPoint, Date) -> Void
  let onMove: (CGPoint, Date) -> Void
  let onEnd: (CGPoint, Date) -> Void
  // The system took the touch away: the key must not act on it.
  let onCancel: (Date) -> Void

  func makeUIGestureRecognizer(context: Context) -> KeyTouchRecognizer {
    return KeyTouchRecognizer.make()
  }

  func handleUIGestureRecognizerAction(_ recognizer: KeyTouchRecognizer, context: Context) {
    let eventTime = recognizer.touchEventTime
    switch recognizer.state {
    case .began:
      onStart(context.converter.localLocation, eventTime)
    case .changed:
      onMove(context.converter.localLocation, eventTime)
    case .ended:
      onEnd(context.converter.localLocation, eventTime)
    case .cancelled, .failed:
      onCancel(eventTime)
    default:
      break
    }
  }
}
