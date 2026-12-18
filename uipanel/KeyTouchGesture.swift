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

// A tap that a finger can make on the iPhone Duo. On the Duo, candidates, symbols and the
// candidate tab actions (SwiftUI onTapGesture next to onLongPressGesture, inside a ScrollView) did
// not respond to a finger, while the keys, which take their touch from KeyTouchRecognizer, typed
// (owner, 2026-12-19). This modifier takes the touch from the same recognizer: a touch that stays
// within fingerTapSlop of where it landed acts when it lifts; one held for menuDelay calls
// onLongPress instead (when given); one that moves further is a scroll and does nothing. The
// ScrollView still scrolls, since the recognizer never prevents another one. iOS 16-17 keep the
// SwiftUI gestures.
let fingerTapSlop: CGFloat = 12

struct FingerTapModifier: ViewModifier {
  let menuDelay: TimeInterval
  let onTap: () -> Void
  let onPressingChanged: ((Bool) -> Void)?
  let onLongPress: (() -> Void)?

  @State private var start: CGPoint?
  @State private var moved = false
  @State private var longPressed = false
  @State private var pressing = false
  // Counts touches, so the hold timer of an earlier touch does nothing (as KeyModifier's timer).
  @State private var touchId = 0

  private func setPressing(_ value: Bool) {
    if pressing != value {
      pressing = value
      onPressingChanged?(value)
    }
  }

  private func beyondSlop(_ location: CGPoint) -> Bool {
    guard let start else { return true }
    return hypot(location.x - start.x, location.y - start.y) > fingerTapSlop
  }

  private func begin(_ location: CGPoint) {
    touchId += 1
    let currentTouchId = touchId
    start = location
    moved = false
    longPressed = false
    setPressing(true)
    if onLongPress != nil {
      DispatchQueue.main.asyncAfter(deadline: .now() + menuDelay) {
        onHoldTimer(currentTouchId)
      }
    }
  }

  private func onHoldTimer(_ id: Int) {
    guard id == touchId, start != nil, !moved, !longPressed else { return }
    longPressed = true
    setPressing(false)
    onLongPress?()
  }

  private func move(_ location: CGPoint) {
    if !moved && beyondSlop(location) {
      moved = true
      setPressing(false)
    }
  }

  private func finish() {
    touchId += 1
    start = nil
    setPressing(false)
  }

  private func end(_ location: CGPoint) {
    let taps = start != nil && !moved && !longPressed && !beyondSlop(location)
    finish()
    if taps {
      onTap()
    }
  }

  func body(content: Content) -> some View {
    if #available(iOS 18.0, *) {
      content
        .gesture(
          KeyTouchGesture(
            onStart: { location, _ in begin(location) },
            onMove: { location, _ in move(location) },
            onEnd: { location, _ in end(location) },
            onCancel: { _ in finish() }
          )
        )
        .accessibilityAction { onTap() }
    } else {
      swiftUIGestures(content)
    }
  }

  @ViewBuilder
  private func swiftUIGestures(_ content: Content) -> some View {
    if let onLongPress {
      content
        .onTapGesture(perform: onTap)
        .onLongPressGesture(
          minimumDuration: menuDelay, perform: onLongPress,
          onPressingChanged: onPressingChanged)
    } else {
      content
        .onTapGesture(perform: onTap)
        .onLongPressGesture(
          minimumDuration: .infinity,
          pressing: { onPressingChanged?($0) }, perform: {})
    }
  }
}

extension View {
  func onFingerTap(
    menuDelay: TimeInterval = 0.5, onPressingChanged: ((Bool) -> Void)? = nil,
    onLongPress: (() -> Void)? = nil, perform onTap: @escaping () -> Void
  ) -> some View {
    modifier(
      FingerTapModifier(
        menuDelay: menuDelay, onTap: onTap, onPressingChanged: onPressingChanged,
        onLongPress: onLongPress))
  }
}
