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
// handling them. It names no key and carries no text.
func logKeyTouchFinished(eventMs: Int, processingMs: Int, timerFired: Bool, outcome: String) {
  let now = DispatchTime.now().uptimeNanoseconds
  var message = "event=key_touch_finished t_ns=\(now)"
  message += " event_ms=\(eventMs) processing_ms=\(processingMs)"
  message += " timer=\(timerFired ? 1 : 0) outcome=\(outcome)"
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

// VoiceKeyColors start
enum VoiceKeyFillRole: Equatable, Sendable {
  case keyIdle
  case keyPressed
  case captureAccent
}

enum VoiceKeyForegroundRole: Equatable, Sendable {
  case keyNormal
  case captureWhite
}

struct VoiceKeyColorRoles: Equatable, Sendable {
  let background: VoiceKeyFillRole
  let pressedBackground: VoiceKeyFillRole
  let foreground: VoiceKeyForegroundRole
  let pressedForeground: VoiceKeyForegroundRole

  static func resolve(isHoldingCapture: Bool) -> VoiceKeyColorRoles {
    if isHoldingCapture {
      return VoiceKeyColorRoles(
        background: .captureAccent,
        pressedBackground: .captureAccent,
        foreground: .captureWhite,
        pressedForeground: .captureWhite
      )
    }
    return VoiceKeyColorRoles(
      background: .keyIdle,
      pressedBackground: .keyPressed,
      foreground: .keyNormal,
      pressedForeground: .keyNormal
    )
  }
}
// VoiceKeyColors end

struct VoiceKeyColors {
  let background: Color
  let pressedBackground: Color
  let foreground: Color
  let pressedForeground: Color

  init(colorScheme: ColorScheme, isHoldingCapture: Bool) {
    let roles = VoiceKeyColorRoles.resolve(isHoldingCapture: isHoldingCapture)
    background = Self.fill(roles.background, colorScheme)
    pressedBackground = Self.fill(roles.pressedBackground, colorScheme)
    foreground = Self.foreground(roles.foreground, colorScheme)
    pressedForeground = Self.foreground(roles.pressedForeground, colorScheme)
  }

  private static func fill(_ role: VoiceKeyFillRole, _ colorScheme: ColorScheme) -> Color {
    switch role {
    case .keyIdle:
      return getKeyBackground(colorScheme)
    case .keyPressed:
      return getKeyBackground(colorScheme, isPressed: true)
    case .captureAccent:
      return .accentColor
    }
  }

  private static func foreground(
    _ role: VoiceKeyForegroundRole,
    _ colorScheme: ColorScheme
  ) -> Color {
    switch role {
    case .keyNormal:
      return getNormalForeground(colorScheme)
    case .captureWhite:
      return .white
    }
  }
}

public func commitPanelCandidatesThenInsert(_ inputContext: String, _ text: String) {
  commitCandidatesThenInsert(inputContext, text)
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
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getKeyBackground(colorScheme),
        pressedBackground: getKeyBackground(colorScheme, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(
          onOrderedKeyPress: {
            return {
              activate()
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
      .accessibilityHidden(true)
      .overlay {
        KeycapAccessibility(
          x: x, y: y, width: width, height: height,
          identifier: "TinyPYKey-\(key)", label: label, activate: activate
        )
      }
  }

  private func activate() {
    logKeyTouch()
    if forward && vm.isNumberOrSymbolLayer && !vm.inputContext.isEmpty {
      client.commitCandidatesThenInsert(vm.inputContext, key)
    } else if forward {
      client.resetInput()
      client.forwardKey(key, code)
    } else {
      client.keyPressed(key, code)
    }
    vm.resetLayerIfNotLocked()
  }
}

// Lay out the accessibility element over the keycap using the same margins as KeyModifier.
private struct KeycapAccessibility: View {
  @Environment(\.modernPhoneKeycaps) private var modernPhoneKeycaps
  @Environment(\.keysReady) private var keysReady
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat
  var hMargin: CGFloat? = nil
  var vMargin: CGFloat? = nil
  let identifier: String
  let label: String
  var value = ""
  var alwaysReady = false
  let activate: @MainActor () -> Void

  var body: some View {
    let horizontalGap = hMargin ?? (modernPhoneKeycaps ? modernPhoneKeyColumnGap : columnGap)
    let verticalGap = vMargin ?? (modernPhoneKeycaps ? modernPhoneKeyRowGap : rowGap)
    Color.clear
      .frame(width: max(0, width - horizontalGap), height: max(0, height - verticalGap))
      .contentShape(Rectangle())
      .accessibilityElement(children: .ignore)
      .accessibilityIdentifier(identifier)
      .accessibilityLabel(Text(verbatim: label))
      .accessibilityValue(Text(verbatim: value))
      .accessibilityAddTraits(.isKeyboardKey)
      .accessibilityRespondsToUserInteraction(true)
      .accessibilityAction { activate() }
      .accessibilityHidden(!(alwaysReady || keysReady))
      .allowsHitTesting(false)
      .position(x: x + width / 2, y: y + height / 2)
  }
}

struct SpaceView: View {
  @Environment(\.colorScheme) var colorScheme
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  let label: String
  let forward: Bool
  @ObservedObject private var viewModel = vm

  @State private var labelOpacity: Double = 1

  var body: some View {
    Group {
      if label.contains("拼音") {
        (Text("TinyPY ").font(.system(size: 15, weight: .regular))
          + Text("拼音").font(.custom("PingFangSC-Regular", size: 15)))
      } else {
        Text(label).font(.system(size: 15, weight: .regular))
      }
    }
    .lineLimit(1)
    .minimumScaleFactor(0.5)
    .foregroundStyle(
      modernSpaceLegendColor(colorScheme).opacity(viewModel.hasPreedit ? 0 : labelOpacity)
    )
    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)
    .allowsHitTesting(false)
    .keyProperties(
      x: x, y: y, width: width, height: height,
      background: getKeyBackground(colorScheme),
      pressedBackground: getKeyBackground(colorScheme, isPressed: true),
      foreground: getNormalForeground(colorScheme),
      shadow: getShadow(colorScheme),
      action: GestureAction(
        onTap: { activate() },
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
    .accessibilityHidden(true)
    .overlay {
      KeycapAccessibility(
        x: x, y: y, width: width, height: height,
        identifier: "TinyPYKey-Space", label: "空格", value: label, activate: activate
      )
    }
    .onAppear {
      labelOpacity = 1
      withAnimation(.easeIn(duration: 0.5).delay(2.5)) {
        labelOpacity = 0.85
      }
    }
  }

  private func activate() {
    logKeyTouch()
    if forward {
      client.resetInput()
      client.forwardKey(" ", "")
    } else {
      client.keyPressed(" ", "")
    }
    vm.resetLayerIfNotLocked()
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
  @State private var didRepeatDelete = false

  func startDelete() {
    stopDelete()
    let session = UUID()
    let touchSession = vm.touchSession
    deleteSession = session
    didRepeatDelete = false
    deleteTimer = Timer.scheduledTimer(withTimeInterval: keyRepeatInterval, repeats: true) { _ in
      Task { @MainActor in
        // Ignore repeats queued before sliding, release, or a new press stopped this session.
        // A keyboard that is going away must not delete in the field of the next one.
        guard deleteSession == session, touchSession == vm.touchSession else { return }
        didRepeatDelete = true
        client.keyPressed("", "Backspace")
        vm.resetLayerIfNotLocked()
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
      .keyProperties(
        x: x, y: y, width: width, height: height,
        hMargin: hMargin, vMargin: vMargin, radius: radius,
        background: getKeyBackground(colorScheme, isFunction: true),
        pressedBackground: getKeyBackground(colorScheme, isFunction: true, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(
          onTap: { activate() },
          onLongPress: { _ in
            startDelete()
          },
          onHoldEnd: {
            // The 300 ms hold timer can beat a delayed release, but the first repeat
            // might never run. Keep that press without adding a delete after a repeat.
            if deleteSession != nil && !didRepeatDelete {
              activate()
            }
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
      .accessibilityHidden(true)
      .overlay {
        KeycapAccessibility(
          x: x, y: y, width: width, height: height, hMargin: hMargin, vMargin: vMargin,
          identifier: "TinyPYKey-Backspace", label: "删除", activate: activate
        )
      }
      .onDisappear {
        stopDelete()
      }
  }

  private func activate() {
    logKeyTouch()
    client.keyPressed("", "Backspace")
    vm.resetLayerIfNotLocked()
  }
}

/// The controller whose `handleInputModeList(from:with:)` switches keyboards; set by the
/// keyboard extension when it installs its view.
@MainActor
public weak var inputModeSwitchController: UIInputViewController?

/// A transparent button wired to iOS's own keyboard switching: a tap moves to the next
/// keyboard and a hold lists them all, the same as the system globe below Apple's keyboard.
private struct InputModeSwitchButton: UIViewRepresentable {
  let horizontalGap: CGFloat
  let verticalGap: CGFloat

  final class SwitchControl: UIButton {
    var horizontalGap: CGFloat = 0
    var verticalGap: CGFloat = 0
    private weak var wiredController: UIInputViewController?

    override var accessibilityFrame: CGRect {
      get {
        let keycap = bounds.insetBy(dx: horizontalGap / 2, dy: verticalGap / 2)
        return UIAccessibility.convertToScreenCoordinates(keycap, in: self)
      }
      set { super.accessibilityFrame = newValue }
    }

    func syncTarget(_ controller: UIInputViewController?) {
      guard wiredController !== controller else { return }
      if let previous = wiredController {
        removeTarget(
          previous, action: #selector(UIInputViewController.handleInputModeList(from:with:)),
          for: .allTouchEvents)
      }
      wiredController = controller
      if let controller {
        addTarget(
          controller, action: #selector(UIInputViewController.handleInputModeList(from:with:)),
          for: .allTouchEvents)
      }
    }

    override func accessibilityActivate() -> Bool {
      guard let controller = inputModeSwitchController else { return false }
      controller.advanceToNextInputMode()
      return true
    }
  }

  func makeUIView(context: Context) -> SwitchControl {
    let button = SwitchControl(type: .custom)
    button.isAccessibilityElement = true
    button.accessibilityLabel = "下一个输入法"
    button.accessibilityIdentifier = "TinyPYNextKeyboard"
    button.accessibilityTraits.insert(.keyboardKey)
    button.syncTarget(inputModeSwitchController)
    return button
  }

  func updateUIView(_ button: SwitchControl, context: Context) {
    button.horizontalGap = horizontalGap
    button.verticalGap = verticalGap
    button.syncTarget(inputModeSwitchController)
  }
}

/// The keyboard-switch key iOS asks for when it draws no globe of its own
/// (`needsInputModeSwitchKey`).
struct NextKeyboardView: View {
  @Environment(\.colorScheme) var colorScheme
  @Environment(\.modernPhoneKeycaps) private var modernPhoneKeycaps

  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  var body: some View {
    ZStack {
      Image(systemName: "globe")
        .resizable()
        .aspectRatio(contentMode: .fit)
        .frame(height: height * (modernPhoneKeycaps ? 0.36 : 0.45))
        .keyProperties(
          x: x, y: y, width: width, height: height,
          background: getKeyBackground(colorScheme),
          pressedBackground: getKeyBackground(colorScheme, isPressed: true),
          foreground: getNormalForeground(colorScheme),
          shadow: getShadow(colorScheme),
          action: GestureAction(),
          alwaysReady: true
        )
        .accessibilityHidden(true)
      InputModeSwitchButton(
        horizontalGap: modernPhoneKeycaps ? modernPhoneKeyColumnGap : columnGap,
        verticalGap: modernPhoneKeycaps ? modernPhoneKeyRowGap : rowGap
      )
      .frame(width: width, height: height)
      .position(x: x + width / 2, y: y + height / 2)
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
          onTap: { activate() },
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
        ),
        alwaysReady: true
      )
      .accessibilityHidden(true)
      .overlay {
        KeycapAccessibility(
          x: x, y: y, width: width, height: height,
          identifier: "TinyPYKey-Globe", label: "下一个输入法", alwaysReady: true,
          activate: activate
        )
      }
  }

  private func activate() {
    vm.showMenu = false
    logKeyTouch()
    vm.resetLayerIfNotLocked()
    client.globe()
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
    let hasReturnLongPress = !cr && !label.isEmpty && label != returnLabel
    let returnFontSize = labelFontSize(returnLabel)
    VStack {
      if cr || label == returnLabel {
        Image(systemName: label == returnLabel ? "return.left" : "return")
          .resizable()
          .aspectRatio(contentMode: .fit)
          .frame(height: modernPhoneKeycaps ? 17 : height * iconScale)
      } else {
        Text(label).font(.system(size: labelFontSize(label)))
      }
    }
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
        onTap: { activate() },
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
    .accessibilityHidden(true)
    .overlay {
      KeycapAccessibility(
        x: x, y: y, width: width, height: height, identifier: "TinyPYKey-Return",
        label: cr || label.isEmpty ? returnLabel : label, activate: activate
      )
    }
  }

  private func activate() {
    logKeyTouch()
    // WeChat can have an empty first line with sendable text below the caret.
    client.keyPressed("\r", "Enter")
    vm.resetLayerIfNotLocked()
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
  @State private var lockedByThisTouch = false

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
          lockedByThisTouch = false
          shiftPressId = vm.beginShiftPress(state: state)
        },
        onDoubleTap: {
          lockedByThisTouch = true
          vm.setLayer("shift", lock: true)
        },
        onCancel: {
          if lockedByThisTouch {
            lockedByThisTouch = false
            vm.setLayer("default", lock: false)
          }
          if let shiftPressId {
            vm.endShiftPress(shiftPressId, cancelled: true)
            self.shiftPressId = nil
          }
        },
        onRelease: {
          lockedByThisTouch = false
          if let shiftPressId {
            vm.endShiftPress(shiftPressId)
            self.shiftPressId = nil
          }
        }
      )
    )
    .accessibilityHidden(true)
    .overlay {
      KeycapAccessibility(
        x: x, y: y, width: width, height: height,
        identifier: "TinyPYKey-Shift", label: "大写",
        value: state == .capslock ? "锁定" : (state == .shift ? "开启" : ""),
        activate: activate
      )
    }
  }

  private func activate() {
    logKeyTouch()
    let id = vm.beginShiftPress(state: state)
    vm.endShiftPress(id)
  }
}

struct SymbolsKeyView: View {
  @Environment(\.colorScheme) var colorScheme
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat
  let longPressShowsBrowser: Bool

  var body: some View {
    Text("#+=")
      .font(.system(size: 16, weight: .regular))
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getKeyBackground(colorScheme, isFunction: true),
        pressedBackground: getKeyBackground(colorScheme, isFunction: true, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(
          onTap: { activate() },
          // Without the browser a held key is still a tap.
          onLongPress: longPressShowsBrowser
            ? { _ in
              vm.setDisplayMode(.symbol)
            }
            : nil
        ),
        bubbleBackground: getKeyBackground(colorScheme)
      )
      .accessibilityHidden(true)
      .overlay {
        KeycapAccessibility(
          x: x, y: y, width: width, height: height,
          identifier: "TinyPYKey-Symbols", label: "#+=", activate: activate
        )
      }
  }

  private func activate() {
    logKeyTouch()
    vm.setDisplayMode(.symbols)
  }
}

struct NumpadKeyView: View {
  @Environment(\.colorScheme) var colorScheme
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat
  let longPressShowsBrowser: Bool

  var body: some View {
    Text("123")
      .font(.system(size: 16, weight: .regular))
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getKeyBackground(colorScheme, isFunction: true),
        pressedBackground: getKeyBackground(colorScheme, isFunction: true, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(
          onTap: { activate() },
          // Without the browser a held key is still a tap.
          onLongPress: longPressShowsBrowser
            ? { _ in
              vm.setDisplayMode(.symbol)
            }
            : nil
        )
      )
      .accessibilityHidden(true)
      .overlay {
        KeycapAccessibility(
          x: x, y: y, width: width, height: height,
          identifier: "TinyPYKey-123", label: "123", activate: activate
        )
      }
  }

  private func activate() {
    logKeyTouch()
    vm.setDisplayMode(.numbers)
  }
}

struct LanguageKeyView: View {
  @Environment(\.colorScheme) var colorScheme
  @ObservedObject private var viewModel = vm
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  var body: some View {
    HStack(alignment: .firstTextBaseline, spacing: 0) {
      Text(viewModel.asciiMode ? "英" : "中").font(.system(size: 17, weight: .regular))
      Text(viewModel.asciiMode ? "/中" : "/英").font(.system(size: 11, weight: .regular))
        .foregroundStyle(getNormalForeground(colorScheme).opacity(0.6))
    }
    .keyProperties(
      x: x, y: y, width: width, height: height,
      background: getKeyBackground(colorScheme, isFunction: true),
      pressedBackground: getKeyBackground(colorScheme, isFunction: true, isPressed: true),
      foreground: getNormalForeground(colorScheme),
      shadow: getShadow(colorScheme),
      action: GestureAction(
        onTap: { activate() },
        onLongPress: { _ in vm.showLanguageMenu(x, y, width, height) })
    )
    .accessibilityHidden(true)
    .overlay {
      KeycapAccessibility(
        x: x, y: y, width: width, height: height,
        identifier: "TinyPYKey-Lang",
        label: viewModel.asciiMode ? "英文，切换到中文" : "中文，切换到英文",
        activate: activate
      )
    }
  }

  private func activate() {
    vm.showMenu = false
    logKeyTouch()
    vm.toggleAsciiMode()
  }
}

struct PinyinKeyView: View {
  @Environment(\.colorScheme) var colorScheme
  @ObservedObject private var viewModel = vm
  let x: CGFloat
  let y: CGFloat
  let width: CGFloat
  let height: CGFloat

  var body: some View {
    let english = viewModel.asciiMode
    Text(english ? "ABC" : "拼音")
      .font(english ? .system(size: 16, weight: .regular) : .custom("PingFangSC-Regular", size: 16))
      .keyProperties(
        x: x, y: y, width: width, height: height,
        background: getKeyBackground(colorScheme, isFunction: true),
        pressedBackground: getKeyBackground(colorScheme, isFunction: true, isPressed: true),
        foreground: getNormalForeground(colorScheme),
        shadow: getShadow(colorScheme),
        action: GestureAction(onTap: { activate() })
      )
      .accessibilityHidden(true)
      .overlay {
        KeycapAccessibility(
          x: x, y: y, width: width, height: height,
          identifier: "TinyPYKey-Pinyin", label: english ? "ABC" : "拼音", activate: activate
        )
      }
  }

  private func activate() {
    logKeyTouch()
    vm.returnToPinyin()
  }
}
