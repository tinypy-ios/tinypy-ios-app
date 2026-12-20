"""IP20 universal bundle metadata, keyboard geometry and opt-in screen coverage."""

import plistlib
import shutil
import subprocess
from pathlib import Path

import pytest
from test_gloss_formatter import swift_tool

ROOT = Path(__file__).resolve().parents[2]


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def test_universal_bundles_and_ipad_multitasking():
    app = plistlib.loads(read("cmake/MacOSXBundleInfo.plist.in").encode())
    keyboard = plistlib.loads(read("keyboard/Info.plist.in").encode())
    for folder, info in (("src", app), ("keyboard", keyboard)):
        assert info["UIDeviceFamily"] == [1, 2]  # Ninja uses the template directly.
        assert 'XCODE_ATTRIBUTE_TARGETED_DEVICE_FAMILY "1,2"' in read(
            f"{folder}/CMakeLists.txt"
        )
    assert app["UIRequiresFullScreen"] is False
    assert isinstance(app["UILaunchScreen"], dict)
    assert sorted(app["UISupportedInterfaceOrientations~ipad"]) == [
        "UIInterfaceOrientationLandscapeLeft",
        "UIInterfaceOrientationLandscapeRight",
        "UIInterfaceOrientationPortrait",
        "UIInterfaceOrientationPortraitUpsideDown",
    ]
    assert "UISupportedInterfaceOrientations~ipad" not in keyboard


def test_candidate_width_follows_window_and_gap_is_duo_only():
    panel = read("uipanel/VirtualKeyboard.swift")
    assert "let width = geometry.size.width" in panel
    assert "CandidateBarView(\n                  width: width," in panel
    assert "let expandedListWidth = totalWidth * 4 / 5" in panel
    update = panel.split("private func updateSize(", 1)[1]
    assert update.index("viewModel.totalWidth = width") < update.index(
        "viewModel.relayoutCandidates()"
    )
    height = read("uipanel/height.swift")
    assert 'deviceModel == "iPhone19,4" ? duoTopGapHeight : 0' in height
    assert "keyboardWidth < shortSide - 1" in height
    assert "keyboardWidth >= max(screen.width, screen.height) - 1" in height


def test_ipad_role_is_opt_in():
    workflow = read(".github/workflows/e2e.yml")
    assert """screens_roles || '["standard", "duo"]'""" in workflow
    assert 'if [ "$ROLE" = ipad ]; then' in workflow
    assert 'screen_device.DEVICES["ipad"]' in workflow
    assert 'screen_device.run("ipad", "build/e2e/download")' in workflow


def test_ipad_height_table(tmp_path):
    swift = swift_tool()
    compiler = Path(swift).with_name("swiftc") if swift else None
    if not compiler or not compiler.is_file():
        compiler = shutil.which("swiftc")
    if not compiler:
        pytest.skip("Swift compiler unavailable")

    # Compile the actual functions with a pad idiom and injected screen bounds.
    height = read("uipanel/height.swift")
    source = height[height.index("enum KeyboardState") :]
    source = (
        source[: source.index("/// The device's model identifier")]
        + source[source.index("private let phoneLandscapeBarHeight:") :]
    )
    driver = tmp_path / "Pad.swift"
    driver.write_text(
        """
import CoreGraphics
import Foundation
enum Idiom { case phone, pad }
struct UIDevice {
  @MainActor static let current = UIDevice()
  let userInterfaceIdiom = Idiom.pad
}
struct UIScreen {
  @MainActor static let main = UIScreen()
  let bounds = CGRect.zero
}
let usesModernKeyColors = true
"""
        + source
        + """
@main
struct Check {
  @MainActor
  static func main() {
    // docs/size.md, including older 11-inch Pros and the compact 10.5-inch Air.
    let sizes: [(CGFloat, CGFloat, CGFloat, CGFloat)] = [
      (744, 1133, 260, 348), (768, 1024, 260, 348), (810, 1080, 260, 348),
      (820, 1180, 255, 342), (834, 1112, 260, 342), (834, 1194, 260, 348),
      (834, 1210, 260, 348), (1024, 1366, 325, 420), (1032, 1376, 325, 420)
    ]
    for (w, h, portrait, landscape) in sizes {
      for (x, y) in [(w, h), (h, w)] {
        setKeyboardScreenBounds(CGRect(x: 0, y: 0, width: x, height: y))
        setFloating(0)
        precondition(getDefaultTotalHeight() == (x < y ? portrait : landscape))
        let cases: [(CGFloat, CGFloat, CGFloat)] = [
          (w, portrait, 22.0), (h, landscape, 27.0), (h - 0.5, landscape, 27.0),
          ((w + h) / 2, portrait, 22.0), (w / 2, 255, 24.5), (320, 255, 24.5),
          (w - 0.5, portrait, 22.0)
        ]
        for (width, expected, font) in cases {
          setFloating(width)
          let total = getDefaultTotalHeight()
          precondition(total == expected)
          let row = getKeyRowHeight(total, rowCount: 4)
          precondition(abs(getBarHeight(total) - expected / 5) < 0.001 && abs(row - expected / 5) < 0.001)
          precondition(abs(getKeyLabelFontSize(row) - font) < 0.01)
        }
      }
    }
  }
}
""",
        encoding="utf-8",
    )
    exe = tmp_path / "pad"
    subprocess.run(
        [compiler, "-swift-version", "6", "-parse-as-library", driver, "-o", exe],
        check=True,
    )
    subprocess.run([exe], check=True)
