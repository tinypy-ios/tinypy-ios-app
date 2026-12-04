import SwiftUI
import SwiftUtil
import UIPanel
import os

let keyRepeatInterval = 0.08

private let latencyLogger = Logger(subsystem: "app.tinypy.ios.Rime", category: "latency")

private func logKeyTouch() {
  latencyLogger.notice(
    "event=key_touch_received t_ns=\(DispatchTime.now().uptimeNanoseconds, privacy: .public)"
  )
}

// One record per finished touch, for the question "was the finger slow, or the main thread?".
// eventMs is the time between the touch-down and release events, processingMs the time between
// handling them. It carries no text. Diagnostic build (round 14, never released): it also gives
// the release event's time on the uptime clock, the centre of the key (kx, ky), which names the
// key by position, and when the release was handled. New fields go at the end of the line.
func logKeyTouchFinished(
  eventMs: Int, processingMs: Int, timerFired: Bool, outcome: String,
  eventTime: Date, handledNs: UInt64, kx: Int, ky: Int
) {
  let now = DispatchTime.now().uptimeNanoseconds
  let eventNs = keyTouchEventUptime(eventTime)
  var message = "event=key_touch_finished t_ns=\(now)"
  message += " event_ms=\(eventMs) processing_ms=\(processingMs)"
  message += " timer=\(timerFired ? 1 : 0) outcome=\(outcome)"
  message += " event_ns=\(eventNs) kx=\(kx) ky=\(ky) handled_ns=\(handledNs)"
  latencyLogger.notice("\(message, privacy: .public)")
}

// The time a gesture value carries (a wall-clock Date) on the uptime clock of the other records.
// Approximate: the two clocks are read one after the other, and the wall clock can be set.
func keyTouchEventUptime(_ eventTime: Date) -> UInt64 {
  let now = DispatchTime.now().uptimeNanoseconds
  let age = (Date().timeIntervalSince(eventTime) * 1_000_000_000).rounded()
  // More than an hour either way is no touch of this session.
  if !age.isFinite || abs(age) > 3.6e12 {
    return 0
  }
  if age < 0 {
    return now + UInt64(-age)
  }
  let elapsed = UInt64(age)
  return now > elapsed ? now - elapsed : 0
}

// A key's centre in whole points, for the trace.
func keyTracePoint(_ value: CGFloat) -> Int {
  if !value.isFinite {
    return 0
  }
  return Int(max(-1_000_000, min(1_000_000, value)))
}

// Diagnostic records of round 14 (never released): key_touch_started, key_touch_end_orphan and
// key_touch_restart_while_pressed. handledNs is when the gesture callback ran, kx and ky the
// centre of the key. No text.
func logKeyTouchTrace(_ event: String, handledNs: UInt64, eventTime: Date, kx: Int, ky: Int) {
  var message = "event=\(event) t_ns=\(handledNs)"
  message += " event_ns=\(keyTouchEventUptime(eventTime)) kx=\(kx) ky=\(ky)"
  latencyLogger.notice("\(message, privacy: .public)")
}

func getNormalBackground(_ colorScheme: ColorScheme) -> Color {
  return colorScheme == .dark ? darkNormalBackground : lightNormalBackground
}

func getFunctionBackground(_ colorScheme: ColorScheme) -> Color {
  return colorScheme == .dark ? darkFunctionBackground : lightFunctionBackground
}

func getNormalForeground(_ colorScheme: ColorScheme) -> Color {
  return colorScheme == .dark ? Color.white : Color.black
}

func getShadow(_ colorScheme: ColorScheme) -> Color {
  return colorScheme == .dark ? darkShadow : lightShadow
}

func adjustFontSize(_ text: String, _ fontSize: CGFloat, _ widthLimit: CGFloat) -> CGFloat {
  let textWidth = getTextWidth(text, fontSize)
  return textWidth <= widthLimit ? fontSize : fontSize * widthLimit / textWidth
}

struct LongPressCell {
  let type: String?
  let label: String?
  let actions: [[String: String]]

  var bubbleItem: BubbleItem {
    BubbleItem(label: label, type: type)
  }

  @MainActor
  func perform() {
    switch type {
    case "unicode":
      client.resetInput()
      client.triggerUnicode()
    case "quickphrase":
      client.resetInput()
      client.triggerQuickPhrase()
    case nil:
      executeActions(actions)
    default:
      FCITX_ERROR("Unknown long press cell type: \(type ?? "")")
    }
  }
}

private func parseLongPressCells(_ longPress: [String: Any]?) -> [LongPressCell] {
  guard let cells = longPress?["cells"] as? [[String: Any]] else {
    return []
  }
  return cells.map { cell in
    LongPressCell(
      type: cell["type"] as? String,
      label: cell["label"] as? String,
      actions: cell["actions"] as? [[String: String]] ?? [])
  }
}

struct KeyView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.modernPhoneKeycaps) private var modernPhoneKeycaps
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  let label: String
  let key: String
  let code: String
  let forward: Bool
  let subLabel: [String: String]?
  let swipeUp: [String: Any]?
  let longPress: [String: Any]?
  var modernNumeric = false

  private var fontSize: CGFloat {
    modernNumeric ? 22 : getKeyLabelFontSize(height)
  }

  var body: some View {
    let longPressCells = parseLongPressCells(longPress)
    Text(label)
      .font(.system(size: fontSize, weight: .regular))
      .offset(y: modernPhoneKeycaps ? -2 : 0)
      .accessibilityIdentifier("TinyPYKey-\(key)")
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getKeyBackground(colorScheme),
        pressedBackground: getKeyBackground(colorScheme, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(
          onOrderedKeyPress: {
            return {
              logKeyTouch()
              vm.resetLayerIfNotLocked()
              if forward && vm.isNumberOrSymbolLayer {
                commitCandidatesThenInsert(vm.inputContext, key)
              } else if forward {
                client.resetInput()
                client.forwardKey(key, code)
              } else {
                client.keyPressed(key, code)
              }
            }
          },
          // No cells (most keys of the number and symbol layers): nil, so a held key still
          // types. A closure that finds no cell would cancel the key and do nothing.
          onLongPress: !longPressCells.isEmpty
            ? { (highlight: Int) in
              if highlight >= 0, highlight < longPressCells.count {
                longPressCells[highlight].perform()
              }
            }
            : nil,
          onSwipe: { direction in
            if direction == .up, let swipeUp = swipeUp,
              let actions = swipeUp["actions"] as? [[String: String]]
            {
              executeActions(actions)
            }
          }
        ),
        topRight: subLabel?["topRight"] as? String,
        bubbleLabel: label,
        swipeUpLabel: swipeUp?["label"] as? String,
        longPressItems: longPressCells.map { $0.bubbleItem },
        longPressIndex: longPress?["index"] as? Int
      )
  }
}

struct SpaceView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.modernPhoneKeycaps) private var modernPhoneKeycaps
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  let label: String
  let forward: Bool

  var body: some View {
    Text(label)
      .font(.system(size: modernPhoneKeycaps ? 13 : 11))
      .condition(modernPhoneKeycaps) { $0.foregroundStyle(modernSpaceLegendColor(colorScheme)) }
      .condition(!modernPhoneKeycaps) { $0.foregroundStyle(.secondary) }
      .padding(.trailing, modernPhoneKeycaps && !usesWidePhoneLayout ? 6 : 5)
      .padding(.bottom, 3)
      .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottomTrailing)
      .accessibilityIdentifier("TinyPYKey-Space")
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getKeyBackground(colorScheme),
        pressedBackground: getKeyBackground(colorScheme, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(
          onTap: {
            logKeyTouch()
            vm.resetLayerIfNotLocked()
            if forward {
              client.resetInput()
              client.forwardKey(" ", "")
            } else {
              client.keyPressed(" ", "")
            }
          },
          onSlide: { step in
            if step > 0 {
              for _ in 0..<step {
                client.keyPressed("", "ArrowRight")
              }
            } else {
              for _ in 0..<(-step) {
                client.keyPressed("", "ArrowLeft")
              }
            }
          }
        )
      )
  }
}

struct BackspaceView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.functionKeyIconScale) private var iconScale
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat
  var hMargin: CGFloat? = nil
  var vMargin: CGFloat? = nil
  var radius: CGFloat? = nil

  @State private var deleteTimer: Timer? = nil
  @State private var deleteSession: UUID? = nil

  func startDelete() {
    stopDelete()
    let session = UUID()
    deleteSession = session
    deleteTimer = Timer.scheduledTimer(withTimeInterval: keyRepeatInterval, repeats: true) { _ in
      Task { @MainActor in
        // Ignore repeats queued before sliding, release, or a new press stopped this session.
        guard deleteSession == session else { return }
        vm.resetLayerIfNotLocked()
        client.keyPressed("", "Backspace")
      }
    }
  }

  func stopDelete() {
    deleteSession = nil
    deleteTimer?.invalidate()
    deleteTimer = nil
  }

  var body: some View {
    Image(systemName: "delete.left")
      .resizable()
      .aspectRatio(contentMode: .fit)
      .frame(height: height * iconScale)
      .accessibilityLabel(Text("退格"))
      .accessibilityIdentifier("TinyPYKey-Backspace")
      .keyProperties(
        x: x, y: y, width: width, height: height,
        hMargin: hMargin, vMargin: vMargin, radius: radius,
        background: getKeyBackground(colorScheme, isFunction: true),
        pressedBackground: getKeyBackground(colorScheme, isFunction: true, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(
          onTap: {
            logKeyTouch()
            vm.resetLayerIfNotLocked()
            client.keyPressed("", "Backspace")
          },
          onLongPress: { _ in
            startDelete()
          },
          onSlideStart: {
            stopDelete()
          },
          onSlide: { step in
            vm.slideBackspace(step)
          },
          onRelease: {
            stopDelete()
          }
        ),
        pressedView: Image(systemName: "delete.left.fill")
          .resizable()
          .aspectRatio(contentMode: .fit)
          .frame(height: height * iconScale)
      )
      .onDisappear {
        stopDelete()
      }
  }
}

struct GlobeView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.totalHeight) var totalHeight

  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  var body: some View {
    Image(systemName: "globe")
      .resizable()
      .aspectRatio(contentMode: .fit)
      .frame(height: height * 0.45)
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getKeyBackground(colorScheme),
        pressedBackground: getKeyBackground(colorScheme, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(
          onTap: {
            logKeyTouch()
            vm.resetLayerIfNotLocked()
            client.globe()
          },
          onLongPress: { _ in
            let items = vm.inputMethods.map { inputMethod in
              MenuItem(
                text: inputMethod.displayName,
                action: {
                  vm.resetLayerIfNotLocked()
                  client.setCurrentInputMethod(inputMethod.name)
                })
            }
            if !items.isEmpty {
              let frame = CGRect(
                x: x, y: y + getBarHeight(totalHeight), width: width, height: height)
              vm.showContextMenu(frame, items)
            }
          }
        )
      )
  }
}

struct EnterView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.functionKeyIconScale) private var iconScale
  @Environment(\.modernPhoneKeycaps) private var modernPhoneKeycaps
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  let label: String
  let cr: Bool
  let disable: Bool
  let highlight: Bool

  var body: some View {
    let returnLabel = "换行"
    let hasReturnLongPress = !cr && label != returnLabel
    let returnFontSize = labelFontSize(returnLabel)
    VStack {
      if cr || label == returnLabel {
        Image(systemName: label == returnLabel ? "return.left" : "return")
          .resizable()
          .aspectRatio(contentMode: .fit)
          .frame(height: modernPhoneKeycaps ? 17 : height * iconScale)
          .accessibilityLabel(Text(verbatim: returnLabel))
      } else {
        Text(label).font(.system(size: labelFontSize(label)))
      }
    }
    .accessibilityIdentifier("TinyPYKey-Return")
    .keyProperties(
      x: x, y: y, width: width, height: height,
      background: !cr && !disable && highlight
        ? highlightBackground : getKeyBackground(colorScheme, isFunction: true),
      pressedBackground: getKeyBackground(
        colorScheme, isFunction: true, isPressed: cr || !disable),
      foreground: !cr && disable
        ? disabledForeground
        : (!cr && highlight ? highlightForeground : getNormalForeground(colorScheme)),
      shadow: getShadow(colorScheme),
      action: GestureAction(
        onTap: {
          logKeyTouch()
          // When !cr && disable, still allow key press, because text empty detection is not
          // reliable. For example, WeChat can have an empty first line with text below it,
          // it says text is empty but should be sendable.
          vm.resetLayerIfNotLocked()
          client.keyPressed("\r", "Enter")
        },
        // WeChat has send type (\n) but supports newline, so provide a way to input \r.
        onLongPress: hasReturnLongPress
          ? { _ in
            vm.resetLayerIfNotLocked()
            client.carriageReturn()
          }
          : nil
      ),
      pressedForeground: !cr && !disable && highlight ? getNormalForeground(colorScheme) : nil,
      longPressItems: hasReturnLongPress
        ? [BubbleItem.text(returnLabel)]
        : [],
      bubbleBackground: hasReturnLongPress ? getKeyBackground(colorScheme) : nil,
      bubbleFontSize: hasReturnLongPress ? returnFontSize : nil
    )
  }

  private func labelFontSize(_ text: String) -> CGFloat {
    adjustFontSize(text, height * 0.32, (width - columnGap) * 0.95)
  }
}

enum ShiftState {
  case normal
  case shift
  case capslock
}

struct ShiftView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.functionKeyIconScale) private var iconScale
  @State private var shiftPressId: Int?

  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  let state: ShiftState

  var body: some View {
    Image(
      systemName: state == .normal ? "shift" : state == .shift ? "shift.fill" : "capslock.fill"
    )
    .resizable()
    .aspectRatio(contentMode: .fit)
    .frame(height: height * iconScale)
    .keyProperties(
      x: x, y: y, width: width, height: height,
      background: getKeyBackground(colorScheme, isFunction: true),
      pressedBackground: getKeyBackground(colorScheme, isFunction: true, isPressed: true),
      foreground: getNormalForeground(colorScheme),
      shadow: getShadow(colorScheme),
      action: GestureAction(
        onPress: {
          shiftPressId = vm.beginShiftPress(state: state)
        },
        onDoubleTap: {
          vm.setLayer("shift", lock: true)
        },
        onRelease: {
          if let shiftPressId {
            vm.endShiftPress(shiftPressId)
            self.shiftPressId = nil
          }
        }
      )
    )
  }
}

struct SymbolsKeyView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.modernPhoneKeycaps) private var modernPhoneKeycaps
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat
  let longPressShowsBrowser: Bool

  var body: some View {
    Text("#+=")
      .font(modernPhoneKeycaps ? .system(size: 13.5) : nil)
      .accessibilityIdentifier("TinyPYKey-Symbols")
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getKeyBackground(colorScheme, isFunction: true),
        pressedBackground: getKeyBackground(colorScheme, isFunction: true, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(
          onTap: {
            logKeyTouch()
            vm.setDisplayMode(.symbols)
          },
          // Without the browser a held key is still a tap.
          onLongPress: longPressShowsBrowser
            ? { _ in
              vm.setDisplayMode(.symbol)
            }
            : nil
        ),
        bubbleBackground: getKeyBackground(colorScheme))
  }
}

struct NumpadKeyView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.modernPhoneKeycaps) private var modernPhoneKeycaps
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat
  let longPressShowsBrowser: Bool

  var body: some View {
    Text("123")
      .font(modernPhoneKeycaps ? .system(size: longPressShowsBrowser ? 14 : 18) : nil)
      .accessibilityIdentifier("TinyPYKey-123")
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getKeyBackground(colorScheme, isFunction: true),
        pressedBackground: getKeyBackground(colorScheme, isFunction: true, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(
          onTap: {
            logKeyTouch()
            vm.setDisplayMode(.numbers)
          },
          // Without the browser a held key is still a tap.
          onLongPress: longPressShowsBrowser
            ? { _ in
              vm.setDisplayMode(.symbol)
            }
            : nil
        ))
  }
}

struct LanguageKeyView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.modernPhoneKeycaps) private var modernPhoneKeycaps
  @ObservedObject private var viewModel = vm
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  var body: some View {
    Text(viewModel.asciiMode ? "英" : "中")
      .font(modernPhoneKeycaps ? .system(size: 20) : nil)
      .accessibilityIdentifier("TinyPYKey-Lang")
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getKeyBackground(colorScheme, isFunction: true),
        pressedBackground: getKeyBackground(colorScheme, isFunction: true, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(
          onTap: {
            logKeyTouch()
            vm.toggleAsciiMode()
          },
          onLongPress: { _ in vm.showLanguageMenu(x, y, width, height) }))
  }
}

struct PinyinKeyView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.modernPhoneKeycaps) private var modernPhoneKeycaps
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  var body: some View {
    Text("拼音")
      .font(modernPhoneKeycaps ? .system(size: 14) : nil)
      .accessibilityIdentifier("TinyPYKey-Pinyin")
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getKeyBackground(colorScheme, isFunction: true),
        pressedBackground: getKeyBackground(colorScheme, isFunction: true, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(onTap: {
          logKeyTouch()
          vm.returnToPinyin()
        }))
  }
}
