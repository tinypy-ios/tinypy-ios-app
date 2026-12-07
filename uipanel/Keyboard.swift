import SwiftUI
import SwiftUtil

private func getFlexes(_ keys: [[String: Any]]) -> [CGFloat] {
  return keys.map({ key in
    if let flex = key["flex"] as? String,
      let value = Double(flex)
    {
      return CGFloat(value)
    }
    return 1
  })
}

extension Array where Element == CGFloat {
  func partialSums() -> [CGFloat] {
    var result: [CGFloat] = [0]
    result.reserveCapacity(self.count)

    var running: CGFloat = 0
    for x in self.dropLast() {
      running += x
      result.append(running)
    }
    return result
  }
}

struct KeyboardView: View {
  @Environment(\.totalHeight) var totalHeight

  let width: CGFloat
  let layer: String
  let lock: Bool
  let spaceLabel: String
  let enterLabel: String
  let textIsEmpty: Bool
  let enterHighlight: Bool
  let hasPreedit: Bool
  let voiceKeyShown: Bool
  let nextKeyboardKeyShown: Bool

  let bubbleX: CGFloat
  let bubbleY: CGFloat
  let bubbleWidth: CGFloat
  let bubbleHeight: CGFloat
  let bubbleBackground: Color
  let bubbleShadow: Color
  let bubbleLabel: String?
  let bubbleItems: [BubbleItem]
  let bubbleIndex: Int
  let bubbleHighlight: Int
  let bubbleFontSize: CGFloat?

  @State private var rowsByLayer = [String: [[String: Any]]]()

  var body: some View {
    let rows = rowsByLayer[layer] ?? []
    let keyboardHeight = getKeyboardHeight(totalHeight)
    let height = getKeyRowHeight(totalHeight, rowCount: rows.count)
    // Put the first visible cap directly below the candidate band.
    let topOffset = usesModernPhoneLayout ? modernPhoneKeyRowGap / 2 : 0

    ZStack {
      ForEach(Array(rows.enumerated()), id: \.offset) { index, row in
        renderRow(row, index, CGFloat(index) * height - topOffset, width, height)
      }
      if bubbleLabel != nil || !bubbleItems.isEmpty {
        // The bubble only shows: a touch on it belongs to the key underneath.
        BubbleView(
          x: bubbleX, y: bubbleY, width: bubbleWidth, height: bubbleHeight,
          keyboardWidth: width, background: bubbleBackground, shadow: bubbleShadow,
          label: bubbleLabel, items: bubbleItems, index: bubbleIndex,
          highlight: bubbleHighlight, fontSize: bubbleFontSize
        )
        .allowsHitTesting(false)
      }
    }
    .frame(height: keyboardHeight)
    .environment(\.modernPhoneKeycaps, usesModernPhoneLayout)
    .environment(\.modernPhoneKeycapStyle, usesModernPhoneKeycapStyle)
    .onAppear {
      setLayout()
    }
  }

  func setLayout() {
    let layoutUrl = appBundleUrl.appendingPathComponent("share/layout/qwerty.json")
    guard let content = readJSON(layoutUrl) as? [String: Any],
      let layers = content["layers"] as? [[String: Any]]
    else {
      return
    }
    var parsedRows = [String: [[String: Any]]]()
    for layer in layers {
      guard let id = layer["id"] as? String,
        let rows = layer["rows"] as? [[String: Any]]
      else {
        continue
      }
      parsedRows[id] = rows
    }
    rowsByLayer = parsedRows
  }

  private func renderRow(
    _ row: [String: Any], _ rowIndex: Int, _ y: CGFloat, _ width: CGFloat, _ height: CGFloat
  ) -> some View {
    let landscapePhone = usesModernPhoneLandscapeLayout
    let landscapeInset = landscapePhone ? phoneLandscapeKeySideInset : 0
    let sideInset = usesModernPhoneLayout ? modernPhoneKeySideInset : landscapeInset
    let rowWidth = width - 2 * sideInset
    guard rowWidth > 0, var keys = row["keys"] as? [[String: Any]], !keys.isEmpty else {
      return AnyView(EmptyView())
    }
    let numericLayer = layer == "numpad" || layer == "symbol"
    // Portrait-only label size; the row proportions below apply in landscape too.
    let modernNumeric = usesModernPhoneLayout && numericLayer
    // qwerty.json gives every key of these rows flex 1, so in landscape the 拼音, space and
    // return keys were each a third of the row. Apple's 123 rows keep the letters' bottom row.
    let phoneNumericRows = usesModernPhoneKeycapStyle && numericLayer
    let numericPunctuation = phoneNumericRows && rowIndex == 2 && keys.count == 8
    var flexes: [CGFloat]
    if phoneNumericRows && rowIndex == 3
      && keys.compactMap({ $0["type"] as? String }) == ["pinyin", "space", "enter"]
    {
      keys.insert(["type": "lang"], at: 1)
      flexes = [1.25, 1.25, 5, 2.5]
    } else if numericPunctuation {
      flexes = [1.4, 1.2, 1.2, 1.2, 1.2, 1.2, 1.2, 1.4]
    } else {
      flexes = getFlexes(keys)
    }
    if nextKeyboardKeyShown,
      let space = keys.firstIndex(where: { $0["type"] as? String == "space" }), space > 0
    {
      // The keyboard-switch globe goes beside the first key of the bottom row, as on iPad,
      // and as wide as it; a wide space bar gives up that width, a narrow one keeps its own.
      let globe = flexes[0]
      if flexes[space] >= 3 * globe {
        flexes[space] -= globe
      }
      keys.insert(["type": "nextKeyboard"], at: 1)
      flexes.insert(globe, at: 1)
    }
    let flexSums = flexes.partialSums()
    let unit = rowWidth / flexes.reduce(0, +)
    // Apple's shift and delete keys are 1.3 letter keys wide on a phone in both orientations.
    let letterLayer = layer == "default" || layer == "shift"
    let hasNarrowEndKeys = (usesModernPhoneLayout || landscapePhone) && letterLayer
    return AnyView(
      ForEach(Array(keys.enumerated()), id: \.offset) { index, key in
        if let type = key["type"] as? String {
          let slotWidth = flexes[index] * unit
          let narrowEndKey =
            (hasNarrowEndKeys && (type == "shift" || type == "backspace"))
            || (numericPunctuation && (index == 0 || index == keys.count - 1))
          let keyWidth = narrowEndKey ? 1.3 * unit : slotWidth
          let edgeOffset = type == "backspace" ? slotWidth - keyWidth : 0
          let x = sideInset + flexSums[index] * unit + edgeOffset
          switch type {
          case "key":
            if let label = key["label"] as? String,
              let k = key["key"] as? String
            {
              let subLabel = key["subLabel"] as? [String: String]
              let swipeUp = key["swipeUp"] as? [String: Any]
              let longPress = key["longPress"] as? [String: Any]
              KeyView(
                x: x, y: y, width: keyWidth, height: height,
                label: label, key: k, code: key["code"] as? String ?? "",
                forward: key["forward"] as? Bool ?? false, subLabel: subLabel,
                swipeUp: swipeUp, longPress: longPress, modernNumeric: modernNumeric)
            }
          case "space":
            let showVoice = voiceKeyShown && layer == "default"
            let voiceWidth = showVoice ? min(keyWidth * 0.25, 44) : 0
            if showVoice {
              VoiceKeyView(x: x, y: y, width: voiceWidth, height: height)
              SpaceView(
                x: x + voiceWidth, y: y, width: keyWidth - voiceWidth, height: height,
                label: spaceLabel, forward: false)
            } else {
              SpaceView(
                x: x, y: y, width: keyWidth, height: height, label: spaceLabel, forward: false)
            }
          case "backspace":
            BackspaceView(x: x, y: y, width: keyWidth, height: height)
          case "globe":
            GlobeView(x: x, y: y, width: keyWidth, height: height)
          case "nextKeyboard":
            NextKeyboardView(x: x, y: y, width: keyWidth, height: height)
          case "enter":
            EnterView(
              x: x, y: y, width: keyWidth, height: height,
              label: enterLabel, cr: hasPreedit,
              disable: textIsEmpty && enterHighlight, highlight: enterHighlight)
          case "shift":
            ShiftView(
              x: x, y: y, width: keyWidth, height: height,
              state: layer == "shift" ? (lock ? .capslock : .shift) : .normal)
          case "symbols":
            SymbolsKeyView(
              x: x, y: y, width: keyWidth, height: height,
              longPressShowsBrowser: layer == "numpad")
          case "numpad":
            NumpadKeyView(
              x: x, y: y, width: keyWidth, height: height,
              longPressShowsBrowser: layer == "symbol")
          case "lang":
            LanguageKeyView(x: x, y: y, width: keyWidth, height: height)
          case "pinyin":
            PinyinKeyView(x: x, y: y, width: keyWidth, height: height)
          default:
            EmptyView()
          }
        }
      }
    )
  }
}
