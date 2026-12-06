import SwiftUI

func getKeyBackground(
  _ colorScheme: ColorScheme, isFunction: Bool = false, isPressed: Bool = false
) -> Color {
  if usesModernKeyColors {
    if colorScheme == .dark {
      return Color(.sRGB, white: (isPressed ? 101 : 70) / 255.0)
    }
    return isPressed
      ? Color(.sRGB, red: 199 / 255.0, green: 202 / 255.0, blue: 210 / 255.0, opacity: 1)
      : lightNormalBackground
  }
  return isFunction != isPressed
    ? getFunctionBackground(colorScheme) : getNormalBackground(colorScheme)
}

func candidateRowDividerColor(_ colorScheme: ColorScheme) -> Color {
  if colorScheme == .dark {
    return Color(.sRGB, red: 56 / 255.0, green: 56 / 255.0, blue: 58 / 255.0, opacity: 1)
  }
  return Color(.sRGB, red: 198 / 255.0, green: 198 / 255.0, blue: 200 / 255.0, opacity: 1)
}

func modernSpaceLegendColor(_ colorScheme: ColorScheme) -> Color {
  if colorScheme == .dark {
    return Color(.sRGB, red: 174 / 255.0, green: 174 / 255.0, blue: 178 / 255.0, opacity: 1)
  }
  return Color(.sRGB, red: 110 / 255.0, green: 110 / 255.0, blue: 115 / 255.0, opacity: 1)
}

func candidateGlossColor(_ colorScheme: ColorScheme) -> Color {
  if colorScheme == .dark {
    return Color(.sRGB, red: 52 / 255.0, green: 179 / 255.0, blue: 106 / 255.0, opacity: 1)
  }
  return Color(.sRGB, red: 14 / 255.0, green: 104 / 255.0, blue: 48 / 255.0, opacity: 1)
}

func candidatePartOfSpeechColor(_ colorScheme: ColorScheme) -> Color {
  if colorScheme == .dark {
    return Color(.sRGB, red: 176 / 255.0, green: 176 / 255.0, blue: 181 / 255.0, opacity: 1)
  }
  return Color(.sRGB, red: 88 / 255.0, green: 88 / 255.0, blue: 94 / 255.0, opacity: 1)
}

extension Color {
  private func toRGBA() -> (r: CGFloat, g: CGFloat, b: CGFloat, a: CGFloat)? {
    let nativeColor = UIColor(self)
    var r: CGFloat = 0
    var g: CGFloat = 0
    var b: CGFloat = 0
    var a: CGFloat = 0
    guard nativeColor.getRed(&r, green: &g, blue: &b, alpha: &a) else {
      return nil
    }
    return (r, g, b, a)
  }

  func blend(with background: Color) -> Color {
    guard let fg = self.toRGBA(),
      let bg = background.toRGBA()
    else {
      return self
    }

    let r = (fg.r * fg.a + bg.r * (1 - fg.a))
    let g = (fg.g * fg.a + bg.g * (1 - fg.a))
    let b = (fg.b * fg.a + bg.b * (1 - fg.a))

    return Color(.sRGB, red: r, green: g, blue: b, opacity: 1)
  }
}
