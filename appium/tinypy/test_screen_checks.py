"""Host unit tests for Settings row obstruction detection and crop verification."""

import json
from pathlib import Path
from xml.etree import ElementTree

import pytest
from PIL import Image

from tinypy.screen_checks import (
    APP_ICON_PNG,
    check_settings_row_crop,
    settings_row_problems,
    settings_row_safe_band,
    settings_scroll_column,
)


def settings_xml(
    *,
    width: int = 402,
    height: int = 874,
    row_y: int = 480,
    row_x: int = 16,
    row_w: int = 370,
    row_h: int = 53,
    name_y: int | None = None,
    name_visible: bool = True,
    search_y: int | None = 808,
    pill_y: int | None = 798,
    nav_y: int = 62,
    nav_h: int = 54,
    keyboard_y: int | None = None,
    sidebar_w: int | None = None,
    include_row: bool = True,
) -> ElementTree.Element:
    label_y = row_y + 12 if name_y is None else name_y
    row_xml = (
        f"""
        <XCUIElementTypeButton name="app.tinypy.ios" label="TinyPY" visible="true"
            x="{row_x}" y="{row_y}" width="{row_w}" height="{row_h}">
          <XCUIElementTypeStaticText name="TinyPY" label="TinyPY" value="TinyPY"
              visible="{str(name_visible).lower()}"
              x="{row_x + 14}" y="{label_y}" width="95" height="29"/>
        </XCUIElementTypeButton>
        """
        if include_row
        else ""
    )
    search_xml = ""
    if search_y is not None:
        outer_y = search_y - 10 if pill_y is None else pill_y
        search_xml = f"""
        <XCUIElementTypeToolbar name="Toolbar" visible="true" x="0" y="0" width="{width}" height="{height}">
          <XCUIElementTypeOther visible="true" x="28" y="{outer_y}" width="{width - 56}" height="48">
            <XCUIElementTypeOther visible="true" x="28" y="{search_y}" width="{width - 56}" height="28">
              <XCUIElementTypeSearchField name="Search Apps" label="Search Apps" value="Search Apps"
                  visible="true" x="28" y="{search_y}" width="{width - 56}" height="28"/>
            </XCUIElementTypeOther>
          </XCUIElementTypeOther>
        </XCUIElementTypeToolbar>
        """
    keyboard_xml = (
        f'<XCUIElementTypeKeyboard visible="true" x="0" y="{keyboard_y}" '
        f'width="{width}" height="{height - keyboard_y}"/>'
        if keyboard_y is not None
        else ""
    )
    sidebar_xml = (
        f'<XCUIElementTypeCollectionView name="com.apple.settings.sidebar.collectionView" '
        f'label="Sidebar" visible="true" x="0" y="0" width="{sidebar_w}" height="{height}"/>'
        if sidebar_w is not None
        else ""
    )
    return ElementTree.fromstring(
        f"""<AppiumAUT>
        <XCUIElementTypeApplication name="Settings" visible="true" x="0" y="0" width="{width}" height="{height}">
          <XCUIElementTypeWindow visible="true" x="0" y="0" width="{width}" height="{height}">
            <XCUIElementTypeNavigationBar name="Apps" visible="true" x="0" y="{nav_y}" width="{width}" height="{nav_h}"/>
            {sidebar_xml}
            <XCUIElementTypeCollectionView visible="true" x="0" y="0" width="{width}" height="{height}">
              {row_xml}
            </XCUIElementTypeCollectionView>
            {search_xml}
            {keyboard_xml}
          </XCUIElementTypeWindow>
        </XCUIElementTypeApplication>
        </AppiumAUT>"""
    )


def write_fixture(
    folder: Path,
    xml: ElementTree.Element,
    *,
    scale: int = 3,
    icon_image: Image.Image | None = None,
    include_icon: bool = True,
) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings-light.xml").write_text(
        ElementTree.tostring(xml, encoding="unicode"), encoding="utf-8"
    )
    window = xml.find(".//XCUIElementTypeWindow")
    assert window is not None
    w, h = int(window.attrib["width"]), int(window.attrib["height"])
    screenshot = Image.new("RGB", (w * scale, h * scale), (255, 255, 255))
    row = xml.find('.//XCUIElementTypeButton[@name="app.tinypy.ios"]')
    if include_icon and row is not None:
        size = 28 * scale
        if icon_image is None:
            with Image.open(APP_ICON_PNG) as ref:
                tile = ref.convert("RGB").resize((size, size), Image.Resampling.LANCZOS)
        else:
            tile = icon_image.convert("RGB").resize(
                (size, size), Image.Resampling.LANCZOS
            )
        row_x = int(row.attrib["x"])
        row_y = int(row.attrib["y"])
        row_h = int(row.attrib["height"])
        icon_x = (row_x + 14) * scale
        icon_y = row_y * scale + (row_h * scale - size) // 2
        screenshot.paste(tile, (icon_x, icon_y))
    screenshot.save(folder / "settings-light.png")


def test_rejects_round12_standard_search_apps_overlap(tmp_path: Path) -> None:
    # Exact round-12 iPhone 17 geometry where floating Search Apps covered TinyPY.
    xml = settings_xml(row_y=805, name_y=818, name_visible=False, search_y=808)
    details, problems = settings_row_problems(xml)
    assert details["row_pt"] == (16, 805, 370, 53)
    assert details["search_field_frames_pt"] == [(28, 808, 346, 28)]
    assert any("SearchField" in problem for problem in problems)
    assert any("floating search control" in problem for problem in problems)
    assert any("not visible" in problem for problem in problems)

    write_fixture(tmp_path, xml)
    stale_crop = tmp_path / "settings-light-row.png"
    stale_crop.write_bytes(b"stale")
    with pytest.raises(AssertionError, match="SearchField"):
        check_settings_row_crop(
            tmp_path, route="apps-list", search_attempts=3, scrolled_clear=0
        )
    assert not stale_crop.exists()


def test_accepts_scrolled_clear_row_and_writes_metadata(tmp_path: Path) -> None:
    xml = settings_xml(row_y=480, name_visible=True, search_y=808)
    write_fixture(tmp_path, xml, scale=3)
    metadata = check_settings_row_crop(
        tmp_path, route="apps-list", search_attempts=3, scrolled_clear=1
    )
    assert metadata["route"] == "apps-list"
    assert metadata["search_attempts"] == 3
    assert metadata["scrolled_clear"] == 1
    assert metadata["row_pt"] == (16, 480, 370, 53)
    assert metadata["name_pt"] == (30, 492, 95, 29)
    assert metadata["name_visible"] is True
    assert metadata["search_field_frames_pt"] == [(28, 808, 346, 28)]
    assert metadata["search_control_frames_pt"] == [(28, 798, 346, 48)]
    saved = json.loads(
        (tmp_path / "settings-light-row.json").read_text(encoding="utf-8")
    )
    assert saved["row_pt"] == [16, 480, 370, 53]
    assert saved["name_pt"] == [30, 492, 95, 29]
    assert saved["icon"]["passed"] is True
    assert saved["icon"]["mean_color_distance"] <= 50.0
    with Image.open(tmp_path / "settings-light-row.png") as crop:
        assert crop.size == (370 * 3, 53 * 3)


def test_rejects_empty_and_wrong_settings_icon(tmp_path: Path) -> None:
    xml = settings_xml(row_y=480, name_visible=True, search_y=808)

    empty_dir = tmp_path / "empty"
    write_fixture(empty_dir, xml, include_icon=False)
    with pytest.raises(AssertionError, match="Settings icon"):
        check_settings_row_crop(
            empty_dir, route="apps-list", search_attempts=1, scrolled_clear=0
        )

    wrong_dir = tmp_path / "wrong"
    write_fixture(
        wrong_dir,
        xml,
        icon_image=Image.new("RGB", (84, 84), (210, 40, 40)),
    )
    with pytest.raises(AssertionError, match="Settings icon"):
        check_settings_row_crop(
            wrong_dir, route="apps-list", search_attempts=1, scrolled_clear=0
        )


def test_rejects_nav_bar_keyboard_and_misplaced_name() -> None:
    _, nav_problems = settings_row_problems(settings_xml(row_y=90))
    assert any("navigation bar" in problem for problem in nav_problems)

    _, kb_problems = settings_row_problems(
        settings_xml(row_y=640, search_y=594, pill_y=584, keyboard_y=645)
    )
    assert any("keyboard" in problem for problem in kb_problems)

    _, name_problems = settings_row_problems(settings_xml(row_y=480, name_y=600))
    assert any("outside row crop" in problem for problem in name_problems)


def test_safe_band_and_split_view_sidebar_column() -> None:
    xml = settings_xml(
        width=669,
        height=951,
        nav_y=24,
        nav_h=58,
        search_y=594,
        pill_y=584,
        keyboard_y=645,
        sidebar_w=251,
        include_row=False,
    )
    assert settings_row_safe_band(xml) == (90, 576, (669, 951))
    assert settings_scroll_column(xml) == (0, 251)
