import SwiftUI

struct TotalHeightKey: EnvironmentKey {
  static let defaultValue: CGFloat = 0
}

extension EnvironmentValues {
  var totalHeight: CGFloat {
    get { self[TotalHeightKey.self] }
    set { self[TotalHeightKey.self] = newValue }
  }
}

enum KeyboardState {
  case portrait
  case landscape
  case floating
}

@MainActor
private var isFloating: Bool {
  let shortSide = min(screenBounds.width, screenBounds.height)
  return UIDevice.current.userInterfaceIdiom == .pad && keyboardWidth > 0
    && keyboardWidth < shortSide - 1
}

/// Bounds of the screen the keyboard is shown on, from the keyboard's own window. `UIScreen.main`
/// is the device's built-in screen; on the foldable iPhone Duo it need not be the screen in use,
/// and a keyboard on the inner screen measured against the cover screen was taken for a phone
/// on its side.
@MainActor
private var keyboardScreenBounds: CGRect = .zero

@MainActor
public func setKeyboardScreenBounds(_ bounds: CGRect?) {
  keyboardScreenBounds = bounds ?? .zero
}

@MainActor
var screenBounds: CGRect {
  keyboardScreenBounds.width > 0 ? keyboardScreenBounds : UIScreen.main.bounds
}

/// Width of the keyboard view at its last layout; 0 before the first one.
@MainActor
private var keyboardWidth: CGFloat = 0

@MainActor
func setFloating(_ width: CGFloat) {
  keyboardWidth = width
}

@MainActor
func getKeyboardState() -> KeyboardState {
  if isFloating {
    return .floating
  }
  let screen = screenBounds
  // On the iOS 27 simulators the keyboard extension's screen bounds stayed portrait after the
  // phone turned: the landscape keyboard was drawn with the portrait bar and rows (247 pt on
  // iPhone 17 and 17e, 256 pt on 18 Pro Max, beside Apple's 204 pt). The keyboard view's own
  // width did follow the turn (694 to 724 pt wide, against a 390 to 440 pt portrait screen),
  // so a phone is on its side when the keyboard is wider than the screen's short side.
  if UIDevice.current.userInterfaceIdiom == .phone && keyboardWidth > 0 {
    return keyboardWidth > min(screen.width, screen.height) + 1 ? .landscape : .portrait
  }
  // A resized iPad window can be portrait-width on a landscape display. Use the
  // tall landscape rows only at the full long edge, allowing for pixel rounding.
  if UIDevice.current.userInterfaceIdiom == .pad && keyboardWidth > 0 {
    return keyboardWidth >= max(screen.width, screen.height) - 1 ? .landscape : .portrait
  }
  if screen.width < screen.height {
    return .portrait
  }
  return .landscape
}

private let modernPhoneBarHeight: CGFloat = 36

/// The device's model identifier ("iPhone19,4"); a simulator reports the model it simulates.
private let deviceModel: String = {
  if let simulated = ProcessInfo.processInfo.environment["SIMULATOR_MODEL_IDENTIFIER"] {
    return simulated
  }
  var info = utsname()
  uname(&info)
  return withUnsafeBytes(of: &info.machine) { raw in
    String(decoding: raw.prefix(while: { $0 != 0 }), as: UTF8.self)
  }
}()

/// On the iPhone Duo (iPhone19,4) the top of a keyboard extension takes no touches: on the
/// owner's Duo with iOS 27.2.1, taps 1 to 16 pt below the top of a candidate failed every time
/// and taps from 20 pt down worked (probe_edge, 2026-12-20), so a finger on a candidate's
/// characters missed. There the keyboard is this much taller and its content starts below it.
let duoTopGapHeight: CGFloat = 18

@MainActor
var keyboardTopGap: CGFloat {
  deviceModel == "iPhone19,4" ? duoTopGapHeight : 0
}

// Apple's iOS 27 Simplified Pinyin keyboard on a phone on its side, measured on iPhone 17e, 17
// and 18 Pro Max (the same on all three): the keyboard view is 204 pt tall, the keycaps are
// 32 pt tall and 40 pt apart, the first cap starts 50 pt below the top and the last one ends
// 2 pt above the bottom. With the 8 pt `rowGap` that is a 46 pt strip, four 40 pt rows and
// 2 pt of the last row's lower margin left outside the view. A candidate with its gloss line
// is laid out for a 36 pt strip, so the strip needs nothing beyond Apple's 46 pt.
private let phoneLandscapeBarHeight: CGFloat = 46
private let phoneLandscapeRowHeight: CGFloat = 40
private let phoneLandscapeBottomTrim: CGFloat = 2

@MainActor
var usesModernPhoneLayout: Bool {
  usesModernKeyColors && UIDevice.current.userInterfaceIdiom == .phone
    && getKeyboardState() == .portrait
}

/// iOS 26 keycaps (no drop shadow, the larger corner radius) on a phone in either orientation.
/// Apple keeps one keycap style when the phone turns; only the row height, gaps and side
/// inset of `usesModernPhoneLayout` are portrait measurements.
@MainActor
var usesModernPhoneKeycapStyle: Bool {
  usesModernKeyColors && UIDevice.current.userInterfaceIdiom == .phone
}

/// A phone on its side with the iOS 26 keyboard: Apple's landscape strip and row heights with
/// the gaps of the older layout (`rowGap`, `columnGap`), which are close to Apple's there.
@MainActor
var usesModernPhoneLandscapeLayout: Bool {
  usesModernPhoneKeycapStyle && getKeyboardState() == .landscape
}

/// Classified by the portrait width so a phone keeps its size class when it turns sideways.
@MainActor
var usesWidePhoneLayout: Bool {
  min(screenBounds.width, screenBounds.height) >= 414
}

@MainActor
private var modernPhoneRowHeight: CGFloat { usesWidePhoneLayout ? 56 : 54 }

@MainActor
func getDefaultTotalHeight() -> CGFloat {
  let screen = screenBounds
  let isPad = UIDevice.current.userInterfaceIdiom == .pad
  let longSide = max(screen.width, screen.height)
  let shortSide = min(screen.width, screen.height)
  switch getKeyboardState() {
  case .portrait:
    let height = isPad ? longSide : screen.height
    if usesModernPhoneLayout {
      let bottomTrim: CGFloat = usesWidePhoneLayout ? 4 : 5
      return modernPhoneBarHeight + 4 * modernPhoneRowHeight - bottomTrim
    }
    if height < 1000 {
      // The 414 × 896 phones share the larger keyboard with Plus and Pro Max models.
      return screenBounds.width >= 414 ? 270 : 260
    } else if height < 1150 {
      return 260
    } else if height < 1200 {
      // Older 11-inch Pros are shorter than 1200 pt but keep the Pro keyboard size.
      return (isPad ? shortSide : screen.width) >= 834 ? 260 : 255
    } else if height < 1300 {
      return 260
    }
    return 325
  case .landscape:
    if usesModernPhoneKeycapStyle {
      return phoneLandscapeBarHeight + 4 * phoneLandscapeRowHeight - phoneLandscapeBottomTrim
    }
    let height = isPad ? longSide : screen.width
    let width = isPad ? shortSide : screen.height
    if height < 1000 {
      return 198
    } else if height < 1150 {
      // The 10.5-inch Air uses the compact landscape keyboard.
      return width >= 834 ? 342 : 348
    } else if height < 1200 {
      return width >= 834 ? 348 : 342
    } else if height < 1300 {
      return 348
    }
    return 420
  case .floating:
    return 255
  }
}

@MainActor
func getKeyLabelFontSize(_ rowHeight: CGFloat) -> CGFloat {
  let isPad = UIDevice.current.userInterfaceIdiom == .pad
  let maximumFontSize: CGFloat
  switch getKeyboardState() {
  case .portrait:
    maximumFontSize = isPad ? 22 : 24.5
  case .landscape:
    maximumFontSize = isPad ? 27 : 21.5
  case .floating:
    maximumFontSize = 24.5
  }
  // Native landscape labels are larger than half a short phone row.
  // Only unusually short custom rows need to shrink below the measured size.
  return min(rowHeight * 0.7, maximumFontSize)
}

@MainActor
func getKeyboardHeight(_ totalHeight: CGFloat) -> CGFloat {
  return totalHeight - getBarHeight(totalHeight)
}

@MainActor
func getKeyRowHeight(_ totalHeight: CGFloat, rowCount: Int) -> CGFloat {
  guard rowCount > 0 else { return 0 }
  if usesModernPhoneLayout && rowCount == 4 {
    return modernPhoneRowHeight
  }
  if usesModernPhoneLandscapeLayout && rowCount == 4 {
    return phoneLandscapeRowHeight
  }
  return getKeyboardHeight(totalHeight) / CGFloat(rowCount)
}

@MainActor
func getBarHeight(_ totalHeight: CGFloat) -> CGFloat {
  if usesModernPhoneLayout {
    return modernPhoneBarHeight
  }
  if usesModernPhoneLandscapeLayout {
    return phoneLandscapeBarHeight
  }
  return totalHeight * 0.2
}
