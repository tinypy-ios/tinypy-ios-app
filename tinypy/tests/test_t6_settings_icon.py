"""Host tests for the Settings TinyPY row icon pixel check (Gate 13 m4 / T6)."""

import json
from pathlib import Path
from xml.etree import ElementTree

import pytest
from PIL import Image

from appium.tinypy.screen_checks import (
    APP_ICON_PNG,
    SETTINGS_ICON_MAX_COLOR_DISTANCE,
    SETTINGS_ICON_MIN_BLUE_AND_WHITE_SHARE,
    SETTINGS_ICON_MIN_BLUE_SHARE,
    SETTINGS_ICON_MIN_WHITE_SHARE,
    check_settings_row_crop,
    settings_icon_problems,
)


def settings_fixture(
    folder: Path,
    *,
    width: int = 402,
    height: int = 874,
    row_x: int = 16,
    row_y: int = 480,
    row_w: int = 370,
    row_h: int = 53,
    name_dx: int = 14,
    scale: int = 3,
    icon_tile: Image.Image | None = None,
    row_bg: tuple[int, int, int] = (255, 255, 255),
) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    xml = ElementTree.fromstring(
        f"""<AppiumAUT>
        <XCUIElementTypeApplication name="Settings" visible="true" x="0" y="0" width="{width}" height="{height}">
          <XCUIElementTypeWindow visible="true" x="0" y="0" width="{width}" height="{height}">
            <XCUIElementTypeNavigationBar name="Apps" visible="true" x="0" y="62" width="{width}" height="54"/>
            <XCUIElementTypeCollectionView visible="true" x="0" y="0" width="{width}" height="{height}">
              <XCUIElementTypeButton name="app.tinypy.ios" label="TinyPY" visible="true"
                  x="{row_x}" y="{row_y}" width="{row_w}" height="{row_h}">
                <XCUIElementTypeStaticText name="TinyPY" label="TinyPY" value="TinyPY"
                    visible="true" x="{row_x + name_dx}" y="{row_y + 12}" width="95" height="29"/>
              </XCUIElementTypeButton>
            </XCUIElementTypeCollectionView>
          </XCUIElementTypeWindow>
        </XCUIElementTypeApplication>
        </AppiumAUT>"""
    )
    (folder / "settings-light.xml").write_text(
        ElementTree.tostring(xml, encoding="unicode"), encoding="utf-8"
    )
    screenshot = Image.new("RGB", (width * scale, height * scale), row_bg)
    if icon_tile is not None:
        size = 28 * scale
        resized = icon_tile.convert("RGB").resize((size, size), Image.Resampling.LANCZOS)
        icon_x = (row_x + name_dx) * scale
        icon_y = row_y * scale + (row_h * scale - size) // 2
        screenshot.paste(resized, (icon_x, icon_y))
    screenshot.save(folder / "settings-light.png")


@pytest.mark.parametrize(
    ("scale", "row_x", "row_w", "name_dx", "width", "height"),
    [
        (3, 16, 370, 14, 402, 874),  # iPhone 17 standard
        (3, 270, 379, 18, 669, 951),  # iPhone Duo inner split-view
        (2, 16, 358, 14, 390, 844),  # 2x scale viewport
    ],
)
def test_right_settings_icon_passes_and_records_metrics(
    tmp_path: Path,
    scale: int,
    row_x: int,
    row_w: int,
    name_dx: int,
    width: int,
    height: int,
) -> None:
    with Image.open(APP_ICON_PNG) as ref:
        settings_fixture(
            tmp_path,
            width=width,
            height=height,
            row_x=row_x,
            row_w=row_w,
            name_dx=name_dx,
            scale=scale,
            icon_tile=ref,
        )

    metadata = check_settings_row_crop(
        tmp_path, route="apps-list", search_attempts=1, scrolled_clear=0
    )

    icon = metadata["icon"]
    assert icon["passed"] is True
    assert icon["reference"] == APP_ICON_PNG.name
    assert icon["mean_color_distance"] <= SETTINGS_ICON_MAX_COLOR_DISTANCE
    assert icon["blue_share"] >= SETTINGS_ICON_MIN_BLUE_SHARE
    assert icon["white_share"] >= SETTINGS_ICON_MIN_WHITE_SHARE
    assert icon["blue_and_white_share"] >= SETTINGS_ICON_MIN_BLUE_AND_WHITE_SHARE
    saved = json.loads((tmp_path / "settings-light-row.json").read_text(encoding="utf-8"))
    assert saved["icon"] == icon


@pytest.mark.parametrize("bg", [(255, 255, 255), (242, 242, 247)])
def test_empty_settings_crop_fails_icon_check(
    tmp_path: Path, bg: tuple[int, int, int]
) -> None:
    settings_fixture(tmp_path, icon_tile=None, row_bg=bg)

    with pytest.raises(AssertionError, match="Settings icon") as error:
        check_settings_row_crop(
            tmp_path, route="apps-list", search_attempts=1, scrolled_clear=0
        )

    assert "color distance" in str(error.value)
    assert "blue share" in str(error.value)
    saved = json.loads((tmp_path / "settings-light-row.json").read_text(encoding="utf-8"))
    assert saved["icon"]["passed"] is False
    assert saved["icon"]["blue_share"] == 0.0


def test_wrong_icons_fail_check(tmp_path: Path) -> None:
    # 1. Solid red icon (wrong color and shape)
    red_dir = tmp_path / "red"
    settings_fixture(red_dir, icon_tile=Image.new("RGB", (84, 84), (210, 40, 40)))
    with pytest.raises(AssertionError, match="color distance"):
        check_settings_row_crop(
            red_dir, route="apps-list", search_attempts=1, scrolled_clear=0
        )

    # 2. Solid blue icon (has blue, lacks white and fails spatial distance)
    blue_dir = tmp_path / "blue"
    settings_fixture(blue_dir, icon_tile=Image.new("RGB", (84, 84), (10, 80, 210)))
    with pytest.raises(AssertionError, match="white share"):
        check_settings_row_crop(
            blue_dir, route="apps-list", search_attempts=1, scrolled_clear=0
        )

    # 3. Half-blue / half-white icon (right blue-and-white shares, wrong layout)
    split = Image.new("RGB", (84, 84), (10, 80, 210))
    for y in range(42, 84):
        for x in range(84):
            split.putpixel((x, y), (245, 245, 240))
    split_dir = tmp_path / "split"
    settings_fixture(split_dir, icon_tile=split)
    with pytest.raises(AssertionError, match="color distance"):
        check_settings_row_crop(
            split_dir, route="apps-list", search_attempts=1, scrolled_clear=0
        )

    # 4. Inverted reference icon (wrong colors everywhere)
    with Image.open(APP_ICON_PNG) as ref:
        inverted = Image.eval(ref.convert("RGB"), lambda channel: 255 - channel)
    inv_dir = tmp_path / "inverted"
    settings_fixture(inv_dir, icon_tile=inverted)
    with pytest.raises(AssertionError, match="Settings icon"):
        check_settings_row_crop(
            inv_dir, route="apps-list", search_attempts=1, scrolled_clear=0
        )


def test_settings_icon_problems_rejects_missing_reference(tmp_path: Path) -> None:
    row_png = tmp_path / "settings-light-row.png"
    Image.new("RGB", (1110, 159), (255, 255, 255)).save(row_png)

    details, problems = settings_icon_problems(
        row_png,
        (16, 480, 370, 53),
        (30, 492, 95, 29),
        reference_icon=tmp_path / "missing.png",
    )

    assert details["passed"] is False
    assert any("Missing reference app icon" in problem for problem in problems)
