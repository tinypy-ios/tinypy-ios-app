import SwiftUI

let keyCornerRadius: CGFloat = 5
let rowGap: CGFloat = 8
let columnGap: CGFloat = 5

let modernPhoneKeySideInset: CGFloat = 3.5
let modernPhoneKeyColumnGap: CGFloat = 6
let modernPhoneKeyRowGap: CGFloat = 11
// Apple's landscape keycaps start 4.33 pt inside the keyboard view on iPhone 17e, 17 and
// 18 Pro Max; half a `columnGap` of that is the key's own margin.
let phoneLandscapeKeySideInset: CGFloat = 1.83
@MainActor
func modernPhoneCornerRadius() -> CGFloat { usesWidePhoneLayout ? 8.5 : 7.75 }

var usesModernKeyColors: Bool {
  if #available(iOS 26, *) {
    return true
  }
  return false
}

extension View {
  /// Built with the iOS 26 SDK or later, every scroll view gets a soft edge effect that blurs its
  /// top row, so the candidate strip and the first row of the expanded grid looked out of focus
  /// (e2e 46757068785, iPhone 17e). The system keyboard's candidate bar has no such effect.
  @ViewBuilder
  func hidesScrollEdgeEffects() -> some View {
    if #available(iOS 26.0, *) {
      scrollEdgeEffectHidden(true, for: .all)
    } else {
      self
    }
  }
}

private struct ModernPhoneKeycapsKey: EnvironmentKey {
  static let defaultValue = false
}

private struct ModernPhoneKeycapStyleKey: EnvironmentKey {
  static let defaultValue = false
}

extension EnvironmentValues {
  var modernPhoneKeycaps: Bool {
    get { self[ModernPhoneKeycapsKey.self] }
    set { self[ModernPhoneKeycapsKey.self] = newValue }
  }

  /// The iOS 26 keycap look without the portrait-only metrics of `modernPhoneKeycaps`.
  var modernPhoneKeycapStyle: Bool {
    get { self[ModernPhoneKeycapStyleKey.self] }
    set { self[ModernPhoneKeycapStyleKey.self] = newValue }
  }

  var functionKeyIconScale: CGFloat { modernPhoneKeycaps ? 0.32 : 0.4 }
}

let preeditFontSize: CGFloat = 14
let candidateFontSize: CGFloat = 20
let candidateHorizontalPadding: CGFloat = 10
let candidateVerticalPadding: CGFloat = 4
let candidateGap: CGFloat = 4

let transparent = Color.black.opacity(0.001)

let lightBackground = Color(
  .sRGB, red: 210 / 255.0, green: 212 / 255.0, blue: 218 / 255.0, opacity: 1)
let lightNormalBackground = Color.white
let lightFunctionBackground = Color(
  .sRGB, red: 171 / 255.0, green: 177 / 255.0, blue: 186 / 255.0, opacity: 1)
let lightShadow = Color.gray
let lightHighlightBackground = Color(
  .sRGB, red: 247 / 255.0, green: 248 / 255.0, blue: 250 / 255.0, opacity: 1)

let darkBackground = Color(
  .sRGB, red: 43 / 255.0, green: 43 / 255.0, blue: 43 / 255.0, opacity: 1)
// Get 107, 107, 107 when blending with darkBackground.
let darkNormalBackground = Color(
  .sRGB, red: 1.0, green: 1.0, blue: 1.0, opacity: 0.3)
// Get 70, 70, 70 when blending with darkBackground.
let darkFunctionBackground = Color(
  .sRGB, red: 133 / 255.0, green: 133 / 255.0, blue: 133 / 255.0, opacity: 0.3)
let darkShadow = Color(.sRGB, red: 16 / 255.0, green: 13 / 255.0, blue: 14 / 255.0, opacity: 0.3)
// Get 67, 67, 70 when blending with darkBackground.
let darkHighlightBackground = Color(
  .sRGB, red: 123 / 255.0, green: 123 / 255.0, blue: 133 / 255.0, opacity: 0.3)

let disabledForeground = Color.gray
let highlightForeground = Color.white
let highlightBackground = Color(
  .sRGB, red: 0, green: 122 / 255.0, blue: 1, opacity: 1)
