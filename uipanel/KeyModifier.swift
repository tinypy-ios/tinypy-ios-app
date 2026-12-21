import SwiftUI
import SwiftUtil

struct GestureAction {
  var onOrderedKeyPress: (() -> (() -> Void))? = nil
  var onPress: (() -> Void)? = nil
  var onTap: (() -> Void)? = nil
  var onDoubleTap: (() -> Void)? = nil
  var onLongPress: ((Int) -> Void)? = nil
  var onHoldEnd: (() -> Void)? = nil
  var onSwipe: ((SwipeDirection) -> Void)? = nil
  var onSlideStart: (() -> Void)? = nil
  var onSlide: ((Int) -> Void)? = nil
  var onCancel: (() -> Void)? = nil
  var onRelease: (() -> Void)? = nil
}

enum SwipeDirection {
  case up, down, left, right
}

private func getSwipeDirection(_ dx: CGFloat, _ dy: CGFloat) -> SwipeDirection {
  if abs(dx) > abs(dy) {
    return dx > 0 ? .right : .left
  }
  return dy > 0 ? .down : .up
}

private func getNStep(_ start: CGFloat, _ end: CGFloat, _ step: CGFloat) -> Int {
  return (start < end ? 1 : -1) * Int(floor(abs(end - start) / step))
}

@MainActor
private func clearBubble() {
  vm.setBubble(0, 0, 0, 0, .clear, .light, .clear, nil, [], 0, 0, nil)
}

private func getMilliseconds(_ seconds: Double) -> Int {
  if !seconds.isFinite {
    return 0
  }
  let limit = 3_600_000.0
  return Int(max(-limit, min(limit, (seconds * 1000).rounded())))
}

struct KeyModifier: ViewModifier {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.modernPhoneKeycaps) private var modernPhoneKeycaps
  @Environment(\.modernPhoneKeycapStyle) private var modernPhoneKeycapStyle
  @Environment(\.keysReady) private var keysReady
  @Environment(\.keysDimmed) private var keysDimmed

  let threshold: CGFloat = 30
  let stepSize: CGFloat = 15
  let moveSize: CGFloat = 30
  // Seconds a key is held before it counts as a long press.
  let longPressDelay = 0.3

  @State private var touchId = 0
  @State private var keyId = UUID()
  @State private var isPressed = false
  @State private var isTouchAccepted = false
  @State private var isTouchStarted = false
  @State private var touchSession = 0
  @State private var startLocation: CGPoint?
  @State private var lastLocation: CGFloat?
  @State private var didTriggerLongPress = false
  @State private var didMoveFarEnough = false
  @State private var slideActivated = false
  @State private var bubbleHighlight = 0
  @State private var orderedKeyPressId: Int?
  // Times the touch events carry (when the finger moved), not when they were handled.
  @State private var touchDownEventTime: Date?
  @State private var lastTouchEventTime: Date?
  @State private var touchStartUptime: UInt64 = 0
  @State private var timerFiredDuringTouch = false
  @GestureState private var isDragGestureActive = false

  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat
  let hMargin: CGFloat?
  let vMargin: CGFloat?
  let radius: CGFloat?
  let background: Color
  let bubbleBackground: Color?
  let bubbleFontSize: CGFloat?
  let pressedBackground: Color
  let foreground: Color
  let pressedForeground: Color
  let shadow: Color
  let action: GestureAction
  let disable: Bool
  let alwaysReady: Bool
  let pressedView: (any View)?
  let topRight: String?
  let bubbleLabel: String?
  let swipeUpLabel: String?
  let swipeUpItem: BubbleItem?
  let longPressItems: [BubbleItem]
  let longPressIndex: Int
  var bubbleX: CGFloat { x + width / 2 }
  var bubbleY: CGFloat { y + height / 2 }
  private var horizontalGap: CGFloat {
    hMargin ?? (modernPhoneKeycaps ? modernPhoneKeyColumnGap : columnGap)
  }
  private var verticalGap: CGFloat {
    vMargin ?? (modernPhoneKeycaps ? modernPhoneKeyRowGap : rowGap)
  }
  var bubbleWidth: CGFloat { max(0, width - horizontalGap) }
  var bubbleHeight: CGFloat { max(0, height - verticalGap) }
  private var isReady: Bool { alwaysReady || keysReady }
  private var isDimmed: Bool { !alwaysReady && keysDimmed }
  // False once another keyboard appearance has begun: the bubble, the layer and the field then
  // belong to it.
  private var ownsTouch: Bool { touchSession == vm.touchSession }

  private func cancelOrderedKeyPress() {
    if let id = orderedKeyPressId {
      vm.removeOrderedKeyPress(id)
      orderedKeyPressId = nil
    }
  }

  private func processedByAnotherKeyPress() -> Bool {
    if let id = orderedKeyPressId, vm.orderedKeyPressWasSent(id) {
      return true
    }
    return false
  }

  private func onTimer(_ currentTouchId: Int) {
    if touchId != currentTouchId {
      // Called from a previous touch.
      return
    }
    if isPressed {
      timerFiredDuringTouch = true
    }
    if processedByAnotherKeyPress() {
      return
    }
    // A key with nothing to do on a long press keeps its tap: a slow press of the candidate
    // page arrows did nothing at all, and so did a short tap whenever the main thread was busy
    // for 0.3 s (lifecycle job of e2e 47019766083, twice). The space bar stays as it was: a
    // held space that never slides types nothing.
    if longPressItems.isEmpty && action.onLongPress == nil && action.onSlide == nil {
      return
    }
    if isPressed && !didTriggerLongPress && !didMoveFarEnough && !slideActivated {
      cancelOrderedKeyPress()
      didTriggerLongPress = true
      if longPressIndex >= 0 && longPressIndex < longPressItems.count {
        bubbleHighlight = longPressIndex
        vm.setBubble(
          bubbleX, bubbleY, bubbleWidth, bubbleHeight,
          bubbleBackground ?? background, colorScheme, shadow, nil, longPressItems, longPressIndex,
          bubbleHighlight, bubbleFontSize)
      } else {
        clearBubble()
        action.onLongPress?(0)
      }
    }
  }

  private func onTouchStart(_ location: CGPoint, _ eventTime: Date) {
    if isTouchStarted {
      return
    }
    isTouchStarted = true
    touchSession = vm.touchSession
    touchDownEventTime = eventTime
    lastTouchEventTime = eventTime
    touchStartUptime = DispatchTime.now().uptimeNanoseconds
    timerFiredDuringTouch = false
    if disable {
      isTouchAccepted = false
      return
    }
    if !isReady && !(vm.canAcceptTouch?() ?? false) {
      isTouchAccepted = false
      return
    }
    isTouchAccepted = true
    vm.keyTouchDown()
    let touchTime = Date()
    touchId = (touchId + 1) & 0xFFFF
    let currentTouchId = touchId
    isPressed = true
    startLocation = location
    lastLocation = location.x

    vm.setBubble(
      bubbleX, bubbleY, bubbleWidth, bubbleHeight,
      bubbleBackground ?? background, colorScheme, shadow,
      bubbleLabel, [], 0, 0, bubbleFontSize)

    vm.flushOrderedKeyPresses()
    if vm.keyPressTracker.press(
      keyId, at: touchTime, supportsDoubleTap: action.onDoubleTap != nil)
    {
      action.onDoubleTap?()
    } else {  // Single tap
      if let onOrderedKeyPress = action.onOrderedKeyPress {  // Normal keys
        orderedKeyPressId = vm.beginOrderedKeyPress(onOrderedKeyPress())
      } else {  // Shift
        action.onPress?()
      }
    }

    // Schedule long press that can be interrupted by move.
    DispatchQueue.main.asyncAfter(deadline: .now() + longPressDelay) {
      onTimer(currentTouchId)
    }
  }

  private func onTouchMove(_ location: CGPoint) {
    if disable {
      return
    }
    if processedByAnotherKeyPress() {
      return
    }

    let dx = location.x - (startLocation?.x ?? 0)
    let dy = location.y - (startLocation?.y ?? 0)

    if !didTriggerLongPress {
      if !didMoveFarEnough && (abs(dx) > threshold || abs(dy) > threshold) {
        didMoveFarEnough = true
        cancelOrderedKeyPress()
      }
      if didMoveFarEnough {
        if getSwipeDirection(dx, dy) == .up {
          vm.setBubble(
            bubbleX, bubbleY, bubbleWidth, bubbleHeight, bubbleBackground ?? background,
            colorScheme, shadow, swipeUpLabel,
            [swipeUpItem].compactMap { $0 }, 0, 0, bubbleFontSize)
        } else {
          clearBubble()
        }
      }
    }
    // Process slide and long press + move.
    if let onSlide = action.onSlide {
      if !slideActivated {
        if abs(dx) >= threshold, let start = startLocation {
          slideActivated = true
          lastLocation = start.x + (dx > 0 ? threshold : -threshold)
          // Sliding takes over immediately, even before the first nonzero step.
          action.onSlideStart?()
        }
      }
      if slideActivated {
        if let start = startLocation, let last = lastLocation {
          let totalPast = getNStep(start.x, last, stepSize)
          let totalNow = getNStep(start.x, location.x, stepSize)
          let delta = totalNow - totalPast
          if delta != 0 {
            onSlide(delta)
          }
          lastLocation = location.x
        }
      }
    } else if didTriggerLongPress && longPressItems.count > 1, let last = lastLocation {
      let delta = getNStep(last, location.x, moveSize)
      if delta != 0 {
        bubbleHighlight = max(
          0, min(bubbleHighlight + delta, longPressItems.count - 1))
        vm.setBubble(
          bubbleX, bubbleY, bubbleWidth, bubbleHeight,
          bubbleBackground ?? background, colorScheme, shadow, nil, longPressItems, longPressIndex,
          bubbleHighlight, bubbleFontSize)
        lastLocation = last + CGFloat(delta) * moveSize
      }
    }
  }

  // The touch events' own times tell a late quick tap from a real hold when the main thread
  // stalled past longPressDelay.
  private func isShortTouch(_ dx: CGFloat, _ dy: CGFloat, _ releaseEventTime: Date) -> Bool {
    guard let downEventTime = touchDownEventTime, let lastEventTime = lastTouchEventTime else {
      return false
    }
    if didMoveFarEnough || slideActivated {
      return false
    }
    if abs(dx) > threshold || abs(dy) > threshold {
      return false
    }
    // The release must carry a time of its own. If it repeated the time of the last event
    // before it, every hold would look short; such a touch stays a long press.
    if releaseEventTime <= lastEventTime {
      return false
    }
    let eventSeconds = releaseEventTime.timeIntervalSince(downEventTime)
    return eventSeconds >= 0 && eventSeconds < longPressDelay
  }

  // A short tap can reach this code late: the main thread was busy, the long-press timer ran
  // before the release was handled, cancelled the letter and showed the cells, and the release
  // then typed the default cell instead (a tap on o typed 9, which leaves the pinyin without
  // its o). The events' own times tell a late tap from a real hold.
  private func isLateTap(_ dx: CGFloat, _ dy: CGFloat, _ releaseEventTime: Date) -> Bool {
    if longPressIndex < 0 || longPressIndex >= longPressItems.count {
      return false
    }
    if bubbleHighlight != longPressIndex {
      return false
    }
    return isShortTouch(dx, dy, releaseEventTime)
  }

  private func onTouchEnd(_ location: CGPoint, _ eventTime: Date) {
    let endUptime = DispatchTime.now().uptimeNanoseconds
    let startUptime = touchStartUptime
    let downEventTime = touchDownEventTime
    let timerFired = timerFiredDuringTouch
    let outcome = finishTouch(location, eventTime)
    if let downEventTime = downEventTime {
      let processingNanoseconds = endUptime >= startUptime ? endUptime - startUptime : 0
      logKeyTouchFinished(
        eventMs: getMilliseconds(eventTime.timeIntervalSince(downEventTime)),
        processingMs: getMilliseconds(Double(processingNanoseconds) / 1_000_000_000),
        timerFired: timerFired, outcome: outcome)
    }
  }

  // Performs the release and returns how the touch was read: tap, hold, slide, swipe, late-tap
  // or none.
  private func finishTouch(_ location: CGPoint, _ eventTime: Date) -> String {
    if ownsTouch {
      clearBubble()
    }
    defer {
      resetTouch()
    }

    if !isTouchAccepted {
      return "none"
    }
    if !ownsTouch {
      return "none"
    }

    if processedByAnotherKeyPress() {
      // Another key's touch start already sent this key's press.
      return "tap"
    }

    let dx = location.x - (startLocation?.x ?? 0)
    let dy = location.y - (startLocation?.y ?? 0)

    if slideActivated {
      if let onSlide = action.onSlide {
        onSlide(0)
        return "slide"
      }
    }

    if didTriggerLongPress && bubbleHighlight >= 0
      && bubbleHighlight < longPressItems.count
    {
      if isLateTap(dx, dy, eventTime) {
        // The timer cancelled the ordered key press, so send the ordinary press now. Presses
        // other keys queued since then stay queued behind it: this touch began first.
        if let onOrderedKeyPress = action.onOrderedKeyPress {
          let press = onOrderedKeyPress()
          press()
        } else {
          action.onTap?()
        }
        return "late-tap"
      }
      action.onLongPress?(bubbleHighlight)
      return "hold"
    }

    if didMoveFarEnough {
      if !didTriggerLongPress {
        action.onSwipe?(getSwipeDirection(dx, dy))
        return action.onSwipe != nil ? "swipe" : "none"
      }
    } else {
      if !didTriggerLongPress {
        if let id = orderedKeyPressId {
          vm.releaseOrderedKeyPress(id)
          return "tap"
        }
        action.onTap?()
        // Shift acts on press and release.
        return action.onTap != nil || action.onPress != nil ? "tap" : "none"
      }
    }
    // Space has no bubble cells and no immediate onLongPress action, so onTimer fired when the
    // main thread stalled past longPressDelay without having performed anything yet. If the real
    // touch was a quick tap without a slide, keep its tap; keys whose onLongPress already ran
    // in onTimer must not also fire onTap (one touch, one action).
    if didTriggerLongPress && !didMoveFarEnough && !slideActivated
      && action.onLongPress == nil && action.onHoldEnd == nil && action.onTap != nil
      && isShortTouch(dx, dy, eventTime)
    {
      action.onTap?()
      return "late-tap"
    }
    // Only a completed hold reaches here. Cancellation and slides still run onRelease.
    action.onHoldEnd?()
    return action.onLongPress != nil ? "hold" : "none"
  }

  // Leaves the key ready for its next touch: nothing of this one stays queued or pressed.
  private func resetTouch() {
    cancelOrderedKeyPress()
    if isTouchAccepted {
      action.onRelease?()
    }
    isTouchAccepted = false
    isTouchStarted = false
    isPressed = false
    startLocation = nil
    lastLocation = nil
    didTriggerLongPress = false
    didMoveFarEnough = false
    slideActivated = false
    bubbleHighlight = 0
    touchDownEventTime = nil
    lastTouchEventTime = nil
    timerFiredDuringTouch = false
  }

  // The system took the touch away (a system gesture, the keyboard going away). The key goes
  // back to rest and types nothing. onCancel runs first (e.g. Shift drops the pending capital),
  // and onRelease still runs for an accepted touch (e.g. stops a repeating backspace).
  private func onTouchCancel() {
    if ownsTouch {
      clearBubble()
      if isTouchAccepted {
        action.onCancel?()
      }
    }
    resetTouch()
  }

  // On iOS 18 and later the key takes its touch from UIKit: DragGesture reports the touch-down
  // late on iOS 27 (93 ms at the median of our trace), which swapped or dropped fast taps.
  // Earlier systems cannot host a gesture recognizer here and keep DragGesture.
  @ViewBuilder
  private func touchGesture<Target: View>(on target: Target) -> some View {
    if #available(iOS 18.0, *) {
      target.gesture(
        KeyTouchGesture(
          onStart: { location, eventTime in
            onTouchStart(location, eventTime)
          },
          onMove: { location, eventTime in
            // As with DragGesture: a key that refused the touch is not moved.
            if isPressed {
              lastTouchEventTime = eventTime
              onTouchMove(location)
            }
          },
          onEnd: { location, eventTime in
            onTouchEnd(location, eventTime)
          },
          onCancel: { _ in
            onTouchCancel()
          }
        )
      )
    } else {
      target.gesture(
        DragGesture(minimumDistance: 0)
          .updating($isDragGestureActive) { _, state, _ in
            state = true
          }
          .onChanged { value in
            if !isPressed {
              onTouchStart(value.startLocation, value.time)
            } else {
              lastTouchEventTime = value.time
              onTouchMove(value.location)
            }
          }
          .onEnded { value in
            onTouchEnd(value.location, value.time)
          }
      )
      .onChange(of: isDragGestureActive) { active in
        if !active && isTouchStarted {
          onTouchCancel()
        }
      }
    }
  }

  func body(content: Content) -> some View {
    // Landscape phones keep the portrait keycap style: iOS 26 keys have no drop shadow.
    let flatKeycaps = modernPhoneKeycaps || modernPhoneKeycapStyle
    let cornerRadius = radius ?? (flatKeycaps ? modernPhoneCornerRadius() : keyCornerRadius)
    let key = VStack {
      if isPressed, let pressedView = pressedView {
        AnyView(pressedView)
      } else {
        content
      }
    }.frame(width: bubbleWidth, height: bubbleHeight)
      .background(isPressed ? pressedBackground : background)
      .cornerRadius(cornerRadius)
      .foregroundColor(isPressed ? pressedForeground : foreground)
      .overlay {
        if !flatKeycaps {
          ShadowView(width: bubbleWidth, height: 1, radius: cornerRadius, color: shadow)
            .offset(y: (bubbleHeight - cornerRadius + 1) / 2)
        }
      }
      .condition(topRight != nil) {
        $0.overlay(
          // padding right so that / doesn't overflow
          Text(topRight ?? "").font(.system(size: height * 0.25)).padding(.trailing, 1),
          alignment: .topTrailing
        )
      }
      .frame(width: width, height: height)
    return touchGesture(on: key).position(x: x + width / 2, y: y + height / 2)
      .opacity(isDimmed ? 0.45 : 1)
      .accessibilityHidden(!isReady)
      .onDisappear {
        if isTouchStarted {
          onTouchCancel()
        }
      }
  }
}

extension View {
  @ViewBuilder
  func condition<Content: View>(
    _ isActive: Bool,
    transform: (Self) -> Content
  ) -> some View {
    if isActive {
      transform(self)
    } else {
      self
    }
  }

  func keyProperties(
    x: CGFloat = 0, y: CGFloat = 0,
    width: CGFloat, height: CGFloat, hMargin: CGFloat? = nil, vMargin: CGFloat? = nil,
    radius: CGFloat? = nil, background: Color, pressedBackground: Color,
    foreground: Color, shadow: Color, action: GestureAction, pressedForeground: Color? = nil,
    pressedView: (any View)? = nil, topRight: String? = nil, bubbleLabel: String? = nil,
    swipeUpLabel: String? = nil, swipeUpItem: BubbleItem? = nil,
    longPressItems: [BubbleItem]? = nil, longPressIndex: Int? = nil,
    bubbleBackground: Color? = nil, bubbleFontSize: CGFloat? = nil, disable: Bool = false,
    alwaysReady: Bool = false
  ) -> some View {
    self.modifier(
      KeyModifier(
        x: x, y: y, width: width, height: height, hMargin: hMargin, vMargin: vMargin,
        radius: radius,
        background: background, bubbleBackground: bubbleBackground,
        bubbleFontSize: bubbleFontSize, pressedBackground: pressedBackground,
        foreground: foreground, pressedForeground: pressedForeground ?? foreground,
        shadow: shadow, action: action, disable: disable, alwaysReady: alwaysReady,
        pressedView: pressedView,
        topRight: topRight,
        bubbleLabel: bubbleLabel, swipeUpLabel: swipeUpLabel,
        swipeUpItem: swipeUpItem,
        longPressItems: longPressItems ?? [],
        longPressIndex: longPressIndex ?? 0
      )
    )
  }
}

@MainActor
func executeActions(_ actions: [[String: String]]) {
  for action in actions {
    if let type = action["type"] {
      switch type {
      case "key":
        let key = action["key"] ?? ""
        let code = action["code"] ?? ""
        client.keyPressed(key, code)
      default:
        FCITX_ERROR("Unknown action type: \(type)")
      }
    }
  }
}
