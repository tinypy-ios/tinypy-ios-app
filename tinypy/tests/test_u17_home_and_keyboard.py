"""Host tests for U17: home header icon, optional Full Access, Duo width, voice key, gloss."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image
from test_gloss_formatter import swift_tool

ROOT = Path(__file__).resolve().parents[2]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def swift_compiler() -> str | None:
    swift = swift_tool()
    swiftc = Path(swift).with_name("swiftc") if swift else None
    if swiftc is not None and swiftc.is_file():
        return str(swiftc)
    return shutil.which("swiftc")


def run_swift(tmp_path: Path, name: str, source: str) -> None:
    swiftc = swift_compiler()
    if not swiftc:
        pytest.skip("Swift compiler unavailable")
    driver = tmp_path / f"{name}.swift"
    exe = tmp_path / (f"{name}.exe" if os.name == "nt" else name)
    driver.write_text(source, encoding="utf-8")
    compile_result = subprocess.run(
        [swiftc, "-swift-version", "6", str(driver), "-o", str(exe)],
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert compile_result.returncode == 0, compile_result.stderr
    run_result = subprocess.run(
        [str(exe)], capture_output=True, encoding="utf-8", check=False
    )
    assert run_result.returncode == 0, run_result.stdout + run_result.stderr


# --- 1. Header icon (TinyPYHomeView.swift + TinyPYSeal PNGs) ---


def test_brand_header_lives_in_section_header_with_symmetric_continuous_mask() -> None:
    home = read("src/TinyPYHomeView.swift")
    list_body = home.split("List {", 1)[1].split(".listStyle(.insetGrouped)", 1)[0]
    assert "brandHeader" not in list_body, (
        "brandHeader as a grouped List row gets its leading corners sliced by iOS 26+ cell clip"
    )
    setup = home.split("private var setupSection:", 1)[1].split(
        "private func openAppSettings(", 1
    )[0]
    assert "} header: {" in setup
    assert "brandHeader" in setup.split("} header: {", 1)[1]

    header = home.split("private var brandHeader:", 1)[1].split(
        "private func settingRow(", 1
    )[0]
    assert ".frame(width: 56, height: 56)" in header
    assert (
        ".clipShape(RoundedRectangle(cornerRadius: 12.5, style: .continuous))" in header
    )
    assert ".listRowInsets(" not in header
    assert ".textCase(nil)" in header
    assert ".foregroundStyle(.primary)" in header


@pytest.mark.parametrize(
    "filename", ["tinypy-seal-88pt@2x.png", "tinypy-seal-88pt@3x.png"]
)
def test_header_seal_assets_are_symmetric_and_keep_glyph_inside_squircle(
    filename: str,
) -> None:
    path = ROOT / "tinypy" / "branding" / filename
    with Image.open(path) as raw:
        image = raw.convert("RGBA")
        width, height = image.size
        assert width == height
        px = image.load()
        assert px is not None
        # All four corners of the raw PNG must have matching transparent diagonal insets.
        diags = []
        for cx, cy, dx, dy in (
            (0, 0, 1, 1),
            (width - 1, 0, -1, 1),
            (0, height - 1, 1, -1),
            (width - 1, height - 1, -1, -1),
        ):
            dist = 0
            while dist < width // 2 and px[cx + dist * dx, cy + dist * dy][3] <= 128:
                dist += 1
            diags.append(dist)
        assert max(diags) - min(diags) <= 2, (
            f"{filename} asymmetric raw corners: {diags}"
        )
        # The 12.5/56 continuous squircle clip must not clip any cream glyph pixels.
        radius = width * (12.5 / 56.0)
        for y in range(height):
            for x in range(width):
                r, g, _, a = px[x, y]
                if a > 128 and r > 180 and g > 180:
                    dx = max(0.0, radius - x, x - (width - 1 - radius))
                    dy = max(0.0, radius - y, y - (height - 1 - radius))
                    assert dx * dx + dy * dy <= radius * radius, (filename, x, y)


# --- 2. Optional Full Access status-to-row mapping ---


def test_full_access_optional_uses_neutral_symbol_and_honest_chinese_copy() -> None:
    home = read("src/TinyPYHomeView.swift")
    logic = home.split("// TinyPYHomeSetupState start", 1)[1].split(
        "// TinyPYHomeSetupState end", 1
    )[0]
    assert 'symbol: "info.circle"' in logic
    assert "tone: .neutral" in logic
    assert "打字、看英文释义和删词" in logic
    for section in ("optionalSummary", "disabledDetail"):
        part = logic.split(f"private static let {section}", 1)[1].split("static func", 1)[0]
        if section == "optionalSummary":
            part = part.split("private static let disabledDetail", 1)[0]
        for feature in ("语音输入", "多设备同步", "按键振动", "工具栏", "自定义释义"):
            assert feature in part, f"{section} missing {feature}"
    assert "return .openSettings" in logic
    assert "return .checkFullAccess" in logic

    step = home.split("private func setupStep(", 1)[1].split(
        "private var deletedPhrasesSection:", 1
    )[0]
    assert "case .neutral:\n      symbolColor = secondary" in step
    assert "case .error:\n      symbolColor = .red" in step
    assert "exclamationmark.circle.fill" not in step


def test_swift_home_setup_state_matrix(tmp_path: Path) -> None:
    home = read("src/TinyPYHomeView.swift")
    logic = home.split("// TinyPYHomeSetupState start", 1)[1].split(
        "// TinyPYHomeSetupState end", 1
    )[0]
    run_swift(
        tmp_path,
        "home_setup_test",
        "import Foundation\n"
        + logic
        + r"""
func check(_ ok: @autoclosure () -> Bool, _ message: String) {
  guard ok() else { print(message); exit(1) }
}

let kbOff = TinyPYHomeSetupState.keyboard(enabled: false)
check(kbOff.tone == .attention && kbOff.symbol == "exclamationmark.circle.fill", "kb off")
check(kbOff.accessibilityValue == "未启用", "kb off a11y")

let kbOn = TinyPYHomeSetupState.keyboard(enabled: true)
check(kbOn.tone == .ok && kbOn.symbol == "checkmark.circle.fill", "kb on")
check(kbOn.detail.isEmpty && kbOn.accessibilityValue == "已完成", "kb on detail")

let faOn = TinyPYHomeSetupState.fullAccess(keyboardEnabled: true, fullAccess: true)
check(faOn.tone == .ok && faOn.symbol == "checkmark.circle.fill", "fa on")
check(faOn.title == "完全访问已开启" && faOn.detail.isEmpty, "fa on title")

let faOff = TinyPYHomeSetupState.fullAccess(keyboardEnabled: true, fullAccess: false)
check(faOff.tone == .neutral && faOff.symbol == "info.circle", "fa off must be neutral")
check(faOff.title == "完全访问未开启" && faOff.accessibilityValue == "未启用", "fa off title")
check(faOff.detail.contains("打字") && faOff.detail.contains("语音"), "fa off detail")

let faUnknown = TinyPYHomeSetupState.fullAccess(keyboardEnabled: true, fullAccess: nil)
check(faUnknown.tone == .neutral && faUnknown.symbol == "info.circle", "fa nil neutral")
check(faUnknown.title == "完全访问：未确认", "fa nil title")

let faBeforeKb = TinyPYHomeSetupState.fullAccess(keyboardEnabled: false, fullAccess: nil)
check(faBeforeKb.tone == .neutral && faBeforeKb.symbol == "info.circle", "fa before kb neutral")

check(
  TinyPYHomeSetupState.primaryAction(keyboardEnabled: false, fullAccess: nil) == .openSettings,
  "keyboard disabled opens settings"
)
check(
  TinyPYHomeSetupState.primaryAction(keyboardEnabled: true, fullAccess: false) == .openSettings,
  "full access off opens settings"
)
check(
  TinyPYHomeSetupState.primaryAction(keyboardEnabled: true, fullAccess: nil) == .checkFullAccess,
  "full access unknown checks status"
)
check(
  TinyPYHomeSetupState.primaryAction(keyboardEnabled: true, fullAccess: true) == .checkFullAccess,
  "full access on checks status"
)
""",
    )


# --- 3. iPhone Duo cover & inner safe width ---


def test_home_view_uses_system_safe_area_and_caps_width_only_on_ipad() -> None:
    home = read("src/TinyPYHomeView.swift")
    assert ".listStyle(.insetGrouped)" in home
    assert "ignoresSafeArea" not in home
    widths = [line.strip() for line in home.splitlines() if "maxWidth:" in line]
    assert widths == [
        ".frame(maxWidth: UIDevice.current.userInterfaceIdiom == .pad ? 720 : .infinity)",
        ".frame(maxWidth: .infinity)",
    ]


# --- 4. Voice key colours per state ---


def test_voice_key_colors_helper_matches_letter_keys_when_idle_and_accent_when_recording() -> (
    None
):
    keys = read("uipanel/Key.swift")
    roles = keys.split("// VoiceKeyColors start", 1)[1].split(
        "// VoiceKeyColors end", 1
    )[0]
    assert "background: .keyIdle" in roles
    assert "pressedBackground: .keyPressed" in roles
    assert "foreground: .keyNormal" in roles
    assert "pressedForeground: .keyNormal" in roles
    assert "background: .captureAccent" in roles
    assert "pressedBackground: .captureAccent" in roles
    assert "foreground: .captureWhite" in roles
    assert "pressedForeground: .captureWhite" in roles

    palette = keys.split("struct VoiceKeyColors {", 1)[1].split(
        "public func commitPanelCandidates", 1
    )[0]
    assert "case .keyIdle:\n      return getKeyBackground(colorScheme)" in palette
    assert (
        "case .keyPressed:\n      return getKeyBackground(colorScheme, isPressed: true)"
        in palette
    )
    assert "case .captureAccent:\n      return .accentColor" in palette
    assert "case .keyNormal:\n      return getNormalForeground(colorScheme)" in palette
    assert "case .captureWhite:\n      return .white" in palette
    assert "getFunctionBackground" not in palette

    # Off by default until recording is proved on a real iPhone.
    home = read("src/TinyPYHomeView.swift")
    assert "@Published private(set) var voiceEnabled = false" in home


def test_swift_voice_key_color_roles(tmp_path: Path) -> None:
    keys = read("uipanel/Key.swift")
    logic = keys.split("// VoiceKeyColors start", 1)[1].split(
        "// VoiceKeyColors end", 1
    )[0]
    run_swift(
        tmp_path,
        "voice_key_colors_test",
        "import Foundation\n"
        + logic
        + r"""
func check(_ ok: @autoclosure () -> Bool, _ message: String) {
  guard ok() else { print(message); exit(1) }
}

let idle = VoiceKeyColorRoles.resolve(isHoldingCapture: false)
check(idle.background == .keyIdle, "idle background must match letter/space key")
check(idle.pressedBackground == .keyPressed, "idle pressed background must match key press")
check(idle.foreground == .keyNormal, "idle foreground must match normal key foreground")
check(idle.pressedForeground == .keyNormal, "idle pressed foreground must remain legible")

let recording = VoiceKeyColorRoles.resolve(isHoldingCapture: true)
check(recording.background == .captureAccent, "recording background must stand out")
check(recording.pressedBackground == .captureAccent, "recording pressed background must stand out")
check(recording.foreground == .captureWhite, "recording foreground must be white on accent")
check(recording.pressedForeground == .captureWhite, "recording pressed foreground must be white")
check(recording.background != idle.background, "recording fill must differ from idle fill")
""",
    )


# --- 5. Expanded candidate gloss truncation ---


def _py_truncate_expanded_gloss(raw: str, width: float, char_width: float = 5.5) -> str:
    """Reference mirror of truncateExpandedGloss for Windows host verification."""
    if not raw or width <= 0:
        return ""

    def measure(text: str) -> float:
        return len(text) * char_width

    senses = raw.split(" / ")[:2]
    dual = " / ".join(senses)
    if measure(dual) <= width:
        return dual
    first = senses[0] if senses else ""
    if measure(first) <= width:
        return first
    prefix = ""
    word_count = 0
    for match in re.finditer(r"\w+", first):
        candidate = first[: match.end()]
        if measure(candidate + "…") <= width:
            prefix = candidate
            word_count += 1
        else:
            break
    trimmed = prefix.strip()
    if trimmed and (word_count > 1 or not first.startswith(trimmed + ".")):
        return trimmed + "…"
    clipped = ""
    for ch in first:
        candidate = clipped + ch
        if measure(candidate + "…") <= width:
            clipped = candidate
        else:
            break
    clipped_trimmed = clipped.strip()
    return f"{clipped_trimmed}…" if clipped_trimmed else ""


def test_expanded_gloss_budget_and_truncation_cases() -> None:
    bar = read("uipanel/CandidateBar.swift")
    assert "let expandedCandidateLeadingPadding: CGFloat = 12" in bar
    assert "let expandedCandidateTrailingPadding: CGFloat = 8" in bar
    assert (
        "max(0, cellWidth - expandedCandidateLeadingPadding - expandedCandidateTrailingPadding)"
        in bar
    )

    # 96 pt expanded cell (iPhone 17 Pro Max, 4 columns) -> 76 pt budget after 12 leading + 8 trailing.
    budget = max(0.0, 96.0 - 12.0 - 8.0)
    assert budget == 76.0

    # "v. gallop / assist" (18 chars * 5.5 = 99 pt > 76 pt) drops the overflowing second sense.
    assert _py_truncate_expanded_gloss("v. gallop / assist", budget) == "v. gallop"
    # Single-sense multi-word glosses truncate at a word boundary with an ellipsis inside the cell.
    assert _py_truncate_expanded_gloss("n. splashing water", budget) == "n. splashing…"
    assert _py_truncate_expanded_gloss("n. oyster mushroom", budget) == "n. oyster…"
    # Single overlong word after a POS tag truncates characters instead of collapsing to "n…".
    overlong = _py_truncate_expanded_gloss("n. electroencephalogram", budget)
    assert overlong.startswith("n. electro") and overlong.endswith("…")
    assert len(overlong) * 5.5 <= budget
    # Short dual gloss still fits whole.
    assert _py_truncate_expanded_gloss("n. art / way", budget) == "n. art / way"
    assert _py_truncate_expanded_gloss("n. apple", 0.0) == ""


def test_swift_expanded_gloss_truncation(tmp_path: Path) -> None:
    bar = read("uipanel/CandidateBar.swift")
    logic = bar.split("// ExpandedGlossTruncation start", 1)[1].split(
        "// ExpandedGlossTruncation end", 1
    )[0]
    run_swift(
        tmp_path,
        "expanded_gloss_test",
        "import Foundation\n"
        + logic
        + r"""
func check(_ ok: @autoclosure () -> Bool, _ message: String) {
  guard ok() else { print(message); exit(1) }
}

func fixedMeasure(_ text: String) -> CGFloat {
  CGFloat(text.count) * 5.5
}

let budget = expandedCandidateGlossBudget(96)
check(budget == 76, "96 pt cell with 12 leading + 8 trailing gives 76 pt budget")
check(expandedCandidateGlossBudget(10) == 0, "tiny cell clamps to 0")

let gallop = truncateExpandedGloss("v. gallop / assist", width: budget, measure: fixedMeasure)
check(gallop == "v. gallop", "long dual gloss must not overflow last column: \(gallop)")
check(fixedMeasure(gallop) <= budget, "gallop fits inside budget")

let splash = truncateExpandedGloss("n. splashing water", width: budget, measure: fixedMeasure)
check(splash == "n. splashing…", "multi-word gloss truncates with ellipsis: \(splash)")
check(fixedMeasure(splash) <= budget, "splash fits inside budget")

let longWord = truncateExpandedGloss(
  "n. electroencephalogram", width: budget, measure: fixedMeasure
)
check(longWord.hasPrefix("n. electro") && longWord.hasSuffix("…"), "long word: \(longWord)")
check(fixedMeasure(longWord) <= budget, "long word fits inside budget")

check(
  truncateExpandedGloss("n. apple", width: 0, measure: fixedMeasure) == "",
  "zero width returns empty"
)
""",
    )


def test_edited_swift_files_stay_within_100_columns() -> None:
    for rel in (
        "src/TinyPYHomeView.swift",
        "uipanel/Key.swift",
        "uipanel/CandidateBar.swift",
    ):
        lines = read(rel).splitlines()
        too_long = [
            (i + 1, len(line), line) for i, line in enumerate(lines) if len(line) > 100
        ]
        assert not too_long, f"Lines over 100 columns in {rel}: {too_long[:5]}"
