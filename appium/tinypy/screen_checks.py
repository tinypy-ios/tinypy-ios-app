import json
import math
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

from PIL import Image

from .screen_geometry import (
    Frame,
    extension_offset,
    frame,
    overlap,
    parents_of,
    screen_size,
    shown,
)

KEY_IDS = ("TinyPYKey-Space", "TinyPYKey-Return", "TinyPYKey-Backspace")
GLOBE_IDS = ("TinyPYNextKeyboard", "TinyPYKey-Globe")
TOLERANCE_PT = 2
SETTINGS_ROW_TAGS = ("XCUIElementTypeButton", "XCUIElementTypeCell")
SETTINGS_SEARCH_PILL_PAD_PT = 10
SETTINGS_CLEARANCE_PT = 8
SETTINGS_ROW_MIN_WIDTH_PT = 100
SETTINGS_ROW_MIN_HEIGHT_PT = 24
SETTINGS_SIDEBAR_ID = "com.apple.settings.sidebar.collectionView"
APP_ICON_PNG = (
    Path(__file__).resolve().parents[2] / "tinypy" / "branding" / "tinypy-icon-1024.png"
)
SETTINGS_ICON_SIZE_PX = 16
SETTINGS_ICON_MAX_COLOR_DISTANCE = 50.0
SETTINGS_ICON_MIN_BLUE_SHARE = 0.25
SETTINGS_ICON_MIN_WHITE_SHARE = 0.30
SETTINGS_ICON_MIN_BLUE_AND_WHITE_SHARE = 0.75


def edges(bounds: Frame) -> tuple[int, int, int, int]:
    x, y, width, height = bounds
    return x, y, x + width, y + height


def inside(bounds: Frame, outer: Frame) -> bool:
    left, top, right, bottom = edges(bounds)
    outer_left, outer_top, outer_right, outer_bottom = edges(outer)
    return (
        outer_left <= left < right <= outer_right
        and outer_top <= top < bottom <= outer_bottom
    )


def point_scale(image: Image.Image, screen: tuple[int, int]) -> float:
    scale = image.width / screen[0]
    assert abs(image.height - screen[1] * scale) <= 2, (
        f"Screenshot and AX window have different viewports: {image.size} px vs {screen} pt"
    )
    return scale


def crop_points(
    screenshot: Path, target: Path, bounds: Frame, screen: tuple[int, int]
) -> None:
    assert inside(bounds, (0, 0, *screen)), f"Crop {bounds} leaves {screen}"
    with Image.open(screenshot) as image:
        scale = point_scale(image, screen)
        image.crop(tuple(round(point * scale) for point in edges(bounds))).save(target)


def span(matches: list[bool], center: int, max_hole: int) -> tuple[int, int]:
    """Find the filled segment around the key center, bridging gaps in the legend."""
    points = [index for index, hit in enumerate(matches) if hit]
    runs: list[tuple[int, int]] = []
    for point in points:
        if runs and point - runs[-1][1] <= max_hole:
            runs[-1] = (runs[-1][0], point + 1)
        else:
            runs.append((point, point + 1))
    candidates = [(lo, hi) for lo, hi in runs if lo <= center < hi]
    assert len(candidates) == 1, f"No key face at pixel {center}"
    return candidates[0]


def keycap_edges(
    image: Image.Image, ax: Frame, scale: float
) -> tuple[tuple[float, float, float, float], tuple[int, ...]]:
    """Measure the painted key face independently of the size of its AX element."""
    x, y, width, height = ax
    cx, cy = round((x + width / 2) * scale), round((y + height / 2) * scale)
    radius = round(7 * scale)
    pixels = image.load()
    outer = round(13 * scale)
    inner = round(10 * scale)
    assert 0 <= cx - outer < cx + outer < image.width, ax
    assert 0 <= cy - outer < cy + outer < image.height, ax
    # Sample diagonally away from the center so the globe glyph does not read as fill.
    offsets = [*range(-outer, -inner), *range(inner, outer)]
    colors = Counter(pixels[cx + dx, cy + dy] for dx in offsets for dy in offsets)
    color = colors.most_common(1)[0][0]
    scan_rows = range(cy - radius, cy + radius + 1, max(1, round(scale)))
    scan_cols = range(cx - radius, cx + radius + 1, max(1, round(scale)))
    left, right = span(
        [
            any(pixels[col, row] == color for row in scan_rows)
            for col in range(image.width)
        ],
        cx,
        round(2 * scale),
    )
    top, bottom = span(
        [
            any(pixels[col, row] == color for col in scan_cols)
            for row in range(image.height)
        ],
        cy,
        round(2 * scale),
    )
    assert right - left >= 20 * scale and bottom - top >= 20 * scale, (ax, color)
    return tuple(round(point / scale, 2) for point in (left, top, right, bottom)), color


def check_key_frames(
    folder: Path,
    state: str,
    *,
    frame_visibility: bool,
    expected_pixels: tuple[int, int] | None = None,
) -> None:
    stem = f"tinypy-{state}"
    source = ElementTree.parse(folder / f"{stem}.xml").getroot()
    screen = screen_size(source)
    anchor = next(
        (node for node in source.iter() if node.get("name") == "TinyPYKey-q"), None
    )
    offset = extension_offset(source, anchor) if anchor is not None else None
    assert screen is not None and offset is not None, (
        f"{stem}: missing keyboard viewport"
    )

    def ax_nodes(identifier: str) -> list[ElementTree.Element]:
        return [
            node
            for node in source.iter()
            if node.get("name") == identifier
            and node.get("accessible") == "true"
            and frame(node) is not None
            and (frame_visibility or shown(node))
        ]

    own_globes = [identifier for identifier in GLOBE_IDS if ax_nodes(identifier)]
    system_globe = any(
        node.get("label") == "Next keyboard"
        and node.get("name") not in GLOBE_IDS
        and shown(node)
        for node in source.iter()
    )
    rows = {}
    failures = []
    try:
        assert own_globes or system_globe, (
            "Multiple keyboards enabled, but no switch globe was found"
        )
        with Image.open(folder / f"{stem}.png") as shot:
            if expected_pixels is not None:
                assert all(
                    abs(actual - wanted) <= 2
                    for actual, wanted in zip(shot.size, expected_pixels, strict=True)
                ), f"{stem}: expected selected panel {expected_pixels}, got {shot.size}"
            image = shot.convert("RGB")
            scale = point_scale(image, screen)
            for identifier in (*KEY_IDS, *own_globes):
                row = rows[identifier] = {}
                try:
                    nodes = ax_nodes(identifier)
                    assert len(nodes) == 1, (
                        f"Expected one accessible element, found {len(nodes)}"
                    )
                    reported = frame(nodes[0])
                    assert reported is not None
                    ax = (
                        reported[0] + offset[0],
                        reported[1] + offset[1],
                        *reported[2:],
                    )
                    row.update(
                        ax_frame_pt=ax,
                        ax_edges_pt=edges(ax),
                        label=nodes[0].get("label"),
                    )
                    visible, color = keycap_edges(image, ax, scale)
                    delta = [
                        round(a - b, 2) for a, b in zip(edges(ax), visible, strict=True)
                    ]
                    row.update(
                        visible_edges_pt=visible, fill_rgb=color, delta_edges_pt=delta
                    )
                    assert max(map(abs, delta)) <= TOLERANCE_PT, (
                        f"edge deltas {delta} pt"
                    )
                except AssertionError as error:
                    row["error"] = str(error)
                    failures.append(f"{identifier}: {error}")
    finally:
        (folder / f"key-frames-{state}.json").write_text(
            json.dumps(
                {
                    "png": f"{stem}.png",
                    "xml": f"{stem}.xml",
                    "screen_pt": screen,
                    "expected_panel_pixels": expected_pixels,
                    "keyboard_offset_pt": offset,
                    "tolerance_pt": TOLERANCE_PT,
                    "system_globe": system_globe,
                    "tinypy_globes": own_globes,
                    "keys": rows,
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
    assert not failures, f"{stem}: " + "; ".join(failures)


def check_grid_last_row(folder: Path, first_overflow: int | None) -> None:
    assert first_overflow is not None, "Missing the first expanded candidate index"
    source = ElementTree.parse(folder / "tinypy-expanded.xml").getroot()
    first = next(
        (
            node
            for node in source.iter()
            if node.get("name") == f"TinyPYCandidate-{first_overflow}"
        ),
        None,
    )
    assert first is not None, f"Missing expanded candidate {first_overflow}"
    grid = next(
        (
            parent
            for parent in parents_of(source, first)
            if parent.tag == "XCUIElementTypeScrollView"
        ),
        None,
    )
    assert grid is not None, "Missing expanded candidate scroll view"
    viewport = frame(grid)
    assert viewport is not None, "Missing expanded candidate viewport"
    _, top, _, bottom = edges(viewport)
    cells = []
    for node in grid.iter():
        if not node.get("name", "").startswith("TinyPYCandidate-") or not shown(node):
            continue
        cell = frame(node)
        assert cell is not None
        if cell[1] >= bottom or cell[1] + cell[3] <= top:
            continue
        for text in node.iter("XCUIElementTypeStaticText"):
            label = text.get("label")
            label_frame = frame(text)
            if label and label != node.get("label") and label_frame is not None:
                cells.append(
                    {
                        "cell_id": node.get("name"),
                        "cell_frame_pt": cell,
                        "gloss": label,
                        "gloss_frame_pt": label_frame,
                    }
                )
    assert cells, "The expanded candidate grid contains no measurable gloss"
    lowest_y = max(row["cell_frame_pt"][1] for row in cells)
    lowest = [row for row in cells if row["cell_frame_pt"][1] == lowest_y]
    (folder / "grid-last-row.json").write_text(
        json.dumps(
            {
                "png": "tinypy-expanded.png",
                "grid_viewport_pt": viewport,
                "lowest_row": lowest,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    for row in lowest:
        cell = row["cell_frame_pt"]
        assert inside(row["gloss_frame_pt"], cell), f"Gloss leaves its cell: {row}"
        assert top <= cell[1] and cell[1] + cell[3] <= bottom, (
            f"Last visible row is clipped: {row}; viewport {viewport}"
        )


def _node_present(node: ElementTree.Element, *, frame_visibility: bool) -> bool:
    return frame(node) is not None and (frame_visibility or shown(node))


def _union_frames(first: Frame, second: Frame) -> Frame:
    left = min(first[0], second[0])
    top = min(first[1], second[1])
    right = max(first[0] + first[2], second[0] + second[2])
    bottom = max(first[1] + first[3], second[1] + second[3])
    return (left, top, right - left, bottom - top)


def settings_search_frames(
    source: ElementTree.Element, *, frame_visibility: bool = False
) -> tuple[list[Frame], list[Frame]]:
    """Return raw SearchField frames and padded floating search-control frames."""
    viewport = screen_size(source)
    search_fields: list[Frame] = []
    search_controls: list[Frame] = []
    for node in source.iter("XCUIElementTypeSearchField"):
        if not _node_present(node, frame_visibility=frame_visibility):
            continue
        field = frame(node)
        assert field is not None
        search_fields.append(field)
        padded_top = max(0, field[1] - SETTINGS_SEARCH_PILL_PAD_PT)
        padded_bottom = field[1] + field[3] + SETTINGS_SEARCH_PILL_PAD_PT
        if viewport is not None:
            padded_bottom = min(viewport[1], padded_bottom)
        control: Frame = (field[0], padded_top, field[2], padded_bottom - padded_top)
        for parent in parents_of(source, node):
            if parent.tag in (
                "XCUIElementTypeToolbar",
                "XCUIElementTypeWindow",
                "XCUIElementTypeApplication",
            ):
                break
            if parent.tag != "XCUIElementTypeOther":
                continue
            parent_bounds = frame(parent)
            if (
                parent_bounds is not None
                and parent_bounds[3] <= 80
                and inside(field, parent_bounds)
            ):
                control = _union_frames(control, parent_bounds)
        search_controls.append(control)

    for node in source.iter("XCUIElementTypeButton"):
        if node.get("name") != "Search" or node.get("label") != "Search":
            continue
        if not _node_present(node, frame_visibility=frame_visibility):
            continue
        if not any(
            parent.tag == "XCUIElementTypeToolbar"
            for parent in parents_of(source, node)
        ):
            continue
        bounds = frame(node)
        if bounds is not None:
            search_controls.append(bounds)
    return search_fields, search_controls


def settings_obstruction_frames(
    source: ElementTree.Element, *, frame_visibility: bool = False
) -> dict[str, list[Frame]]:
    """Frames of floating controls, bars and keyboards that can cover a Settings row."""
    search_fields, search_controls = settings_search_frames(
        source, frame_visibility=frame_visibility
    )
    navigation_bars = [
        bounds
        for node in source.iter("XCUIElementTypeNavigationBar")
        if _node_present(node, frame_visibility=frame_visibility)
        and (bounds := frame(node)) is not None
    ]
    keyboards = [
        bounds
        for node in source.iter("XCUIElementTypeKeyboard")
        if shown(node) and (bounds := frame(node)) is not None
    ]
    return {
        "search_fields": search_fields,
        "search_controls": search_controls,
        "navigation_bars": navigation_bars,
        "keyboards": keyboards,
    }


def _tinypy_name_node(
    row: ElementTree.Element,
) -> tuple[Frame | None, bool, bool]:
    best: tuple[tuple[int, int], Frame, bool, bool] | None = None
    for text in row.iter("XCUIElementTypeStaticText"):
        exact = any(text.get(attr) == "TinyPY" for attr in ("name", "label", "value"))
        prefix = any(
            (text.get(attr) or "").startswith("TinyPY") for attr in ("label", "value")
        )
        if not (exact or prefix):
            continue
        bounds = frame(text)
        if bounds is None:
            continue
        visible = shown(text)
        rank = (int(exact), int(visible))
        if best is None or rank > best[0]:
            best = (rank, bounds, visible, exact)
    if best is None:
        return None, False, False
    return best[1], best[2], best[3]


def settings_tinypy_row(
    source: ElementTree.Element, *, frame_visibility: bool = False
) -> tuple[Frame, Frame | None, bool] | None:
    """Locate the TinyPY row in Settings and its inner TinyPY StaticText frame."""
    candidates: list[
        tuple[tuple[int, int, int, int, int], Frame, Frame | None, bool]
    ] = []
    for node in source.iter():
        if node.tag not in SETTINGS_ROW_TAGS:
            continue
        if not _node_present(node, frame_visibility=frame_visibility):
            continue
        name = node.get("name") or ""
        label = node.get("label") or ""
        if not (
            name in ("app.tinypy.ios", "TinyPY")
            or label == "TinyPY"
            or label.startswith("TinyPY,")
        ):
            continue
        bounds = frame(node)
        if (
            bounds is None
            or bounds[2] < SETTINGS_ROW_MIN_WIDTH_PT
            or bounds[3] < SETTINGS_ROW_MIN_HEIGHT_PT
        ):
            continue
        name_bounds, name_visible, name_exact = _tinypy_name_node(node)
        name_inside = name_bounds is not None and inside(name_bounds, bounds)
        rank = (
            int(name == "app.tinypy.ios"),
            int(name_inside and name_visible),
            int(name_inside),
            int(name_exact),
            int(label == "TinyPY"),
        )
        candidates.append((rank, bounds, name_bounds, name_visible))
    if not candidates:
        return None
    _, row_bounds, name_bounds, name_visible = max(candidates, key=lambda item: item[0])
    return row_bounds, name_bounds, name_visible


def settings_row_safe_band(
    source: ElementTree.Element, *, frame_visibility: bool = False
) -> tuple[int, int, tuple[int, int]]:
    """Vertical interval in Settings clear of the navigation bar, search bar and keyboard."""
    viewport = screen_size(source)
    assert viewport is not None, "Missing Settings viewport"
    _, screen_height = viewport
    obstructions = settings_obstruction_frames(
        source, frame_visibility=frame_visibility
    )
    safe_top = 0
    for nav in obstructions["navigation_bars"]:
        if nav[1] < screen_height / 2:
            safe_top = max(safe_top, nav[1] + nav[3] + SETTINGS_CLEARANCE_PT)
    safe_top = min(safe_top, screen_height // 2 - 40)

    safe_bottom = screen_height
    for blocker in (*obstructions["search_controls"], *obstructions["keyboards"]):
        if blocker[1] + blocker[3] > screen_height / 2:
            safe_bottom = min(safe_bottom, blocker[1] - SETTINGS_CLEARANCE_PT)
    safe_bottom = max(safe_bottom, safe_top + 60)
    return safe_top, safe_bottom, viewport


def settings_scroll_column(
    source: ElementTree.Element, row_frame: Frame | None = None
) -> tuple[int, int]:
    """Horizontal span (x, width) of the Settings list to drag (sidebar in split view)."""
    if row_frame is not None:
        return row_frame[0], row_frame[2]
    for node in source.iter("XCUIElementTypeCollectionView"):
        if node.get("name") == SETTINGS_SIDEBAR_ID:
            bounds = frame(node)
            if bounds is not None:
                return bounds[0], bounds[2]
    viewport = screen_size(source)
    assert viewport is not None, "Missing Settings viewport"
    return 0, viewport[0]


def settings_row_problems(
    source: ElementTree.Element, *, frame_visibility: bool = False
) -> tuple[dict, list[str]]:
    """Verify the Settings TinyPY row and its name are inside the crop and unobstructed."""
    viewport = screen_size(source)
    obstructions = settings_obstruction_frames(
        source, frame_visibility=frame_visibility
    )
    details: dict = {
        "row_pt": None,
        "name_pt": None,
        "name_visible": False,
        "viewport_pt": viewport,
        "search_field_frames_pt": obstructions["search_fields"],
        "search_control_frames_pt": obstructions["search_controls"],
        "obstruction_frames_pt": obstructions,
    }
    problems: list[str] = []
    if viewport is None:
        problems.append("Missing Settings viewport")
        return details, problems
    found = settings_tinypy_row(source, frame_visibility=frame_visibility)
    if found is None:
        problems.append("Missing TinyPY row in Settings page source")
        return details, problems
    row_pt, name_pt, name_visible = found
    details.update(row_pt=row_pt, name_pt=name_pt, name_visible=name_visible)
    if not inside(row_pt, (0, 0, *viewport)):
        problems.append(f"TinyPY row {row_pt} leaves viewport {viewport}")
    if name_pt is None:
        problems.append(f"Missing TinyPY StaticText inside row {row_pt}")
    else:
        if not inside(name_pt, row_pt):
            problems.append(
                f"TinyPY name AX frame {name_pt} is outside row crop {row_pt}"
            )
        if not frame_visibility and not name_visible:
            problems.append(
                f"TinyPY name StaticText {name_pt} is not visible in Settings"
            )
    for field in obstructions["search_fields"]:
        if overlap(row_pt, field, tolerance=0) or (
            name_pt is not None and overlap(name_pt, field, tolerance=0)
        ):
            problems.append(f"TinyPY row {row_pt} overlaps SearchField {field}")
    for control in obstructions["search_controls"]:
        if overlap(row_pt, control, tolerance=0) or (
            name_pt is not None and overlap(name_pt, control, tolerance=0)
        ):
            problems.append(
                f"TinyPY row {row_pt} overlaps floating search control {control}"
            )
    for nav in obstructions["navigation_bars"]:
        if overlap(row_pt, nav, tolerance=0):
            problems.append(f"TinyPY row {row_pt} overlaps navigation bar {nav}")
    for keyboard in obstructions["keyboards"]:
        if overlap(row_pt, keyboard, tolerance=0):
            problems.append(f"TinyPY row {row_pt} overlaps keyboard {keyboard}")
    return details, problems


def _rgb_pixels_16(image: Image.Image) -> list[tuple[int, int, int]]:
    small = image.convert("RGB").resize(
        (SETTINGS_ICON_SIZE_PX, SETTINGS_ICON_SIZE_PX),
        Image.Resampling.LANCZOS,
    )
    raw = small.tobytes()
    return [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw), 3)]


def _icon_metrics(
    tile: Image.Image, reference_pixels: list[tuple[int, int, int]]
) -> dict:
    pixels = _rgb_pixels_16(tile)
    mean_distance = sum(
        math.dist(actual, expected)
        for actual, expected in zip(pixels, reference_pixels, strict=True)
    ) / len(pixels)
    blue_share = sum(
        1 for r, g, b in pixels if b >= 110 and b - r >= 60 and b - g >= 30
    ) / len(pixels)
    white_share = sum(
        1
        for r, g, b in pixels
        if min(r, g, b) >= 185 and max(r, g, b) - min(r, g, b) <= 45
    ) / len(pixels)
    return {
        "mean_color_distance": round(mean_distance, 2),
        "blue_share": round(blue_share, 3),
        "white_share": round(white_share, 3),
        "blue_and_white_share": round(blue_share + white_share, 3),
    }


def settings_icon_problems(
    row_png: Path,
    row_pt: Frame,
    name_pt: Frame | None = None,
    *,
    reference_icon: Path = APP_ICON_PNG,
) -> tuple[dict, list[str]]:
    """Compare the icon tile in a Settings row crop against the app icon PNG."""
    problems: list[str] = []
    if not reference_icon.is_file():
        problems.append(f"Missing reference app icon {reference_icon}")
        return {"reference": str(reference_icon), "passed": False}, problems
    if not row_png.is_file():
        problems.append(f"Missing Settings row crop {row_png}")
        return {"reference": reference_icon.name, "passed": False}, problems

    with Image.open(reference_icon) as ref_image:
        reference_pixels = _rgb_pixels_16(ref_image)

    with Image.open(row_png) as row_image:
        rgb = row_image.convert("RGB")
        width, height = rgb.size
        scale = width / row_pt[2]
        if name_pt is not None and 0 <= name_pt[0] - row_pt[0] <= 24:
            base_x = (name_pt[0] - row_pt[0]) * scale
            base_size_pt = min(name_pt[3], row_pt[3])
            search_pt = 2
        else:
            base_x = 16 * scale
            base_size_pt = min(29, row_pt[3])
            search_pt = 3

        sizes = sorted(
            {
                max(16, min(height, width, round(size_pt * scale)))
                for size_pt in (28, 29, round(base_size_pt))
            }
        )
        step = max(1, round(scale))
        best_box: tuple[int, int, int, int] | None = None
        best_metrics: dict | None = None
        for size in sizes:
            center_x = round(base_x)
            center_y = round((height - size) / 2)
            for dx in range(-search_pt * step, (search_pt + 1) * step, step):
                for dy in range(-search_pt * step, (search_pt + 1) * step, step):
                    x0 = max(0, min(width - size, center_x + dx))
                    y0 = max(0, min(height - size, center_y + dy))
                    box = (x0, y0, x0 + size, y0 + size)
                    metrics = _icon_metrics(rgb.crop(box), reference_pixels)
                    if (
                        best_metrics is None
                        or metrics["mean_color_distance"]
                        < best_metrics["mean_color_distance"]
                    ):
                        best_box = box
                        best_metrics = metrics

    assert best_box is not None and best_metrics is not None
    if best_metrics["mean_color_distance"] > SETTINGS_ICON_MAX_COLOR_DISTANCE:
        problems.append(
            f"Settings icon color distance {best_metrics['mean_color_distance']:.2f} "
            f"exceeds {SETTINGS_ICON_MAX_COLOR_DISTANCE:.1f}"
        )
    if best_metrics["blue_share"] < SETTINGS_ICON_MIN_BLUE_SHARE:
        problems.append(
            f"Settings icon blue share {best_metrics['blue_share']:.3f} "
            f"is below {SETTINGS_ICON_MIN_BLUE_SHARE:.2f}"
        )
    if best_metrics["white_share"] < SETTINGS_ICON_MIN_WHITE_SHARE:
        problems.append(
            f"Settings icon white share {best_metrics['white_share']:.3f} "
            f"is below {SETTINGS_ICON_MIN_WHITE_SHARE:.2f}"
        )
    if best_metrics["blue_and_white_share"] < SETTINGS_ICON_MIN_BLUE_AND_WHITE_SHARE:
        problems.append(
            "Settings icon blue-and-white share "
            f"{best_metrics['blue_and_white_share']:.3f} "
            f"is below {SETTINGS_ICON_MIN_BLUE_AND_WHITE_SHARE:.2f}"
        )

    details = {
        "reference": reference_icon.name,
        "box_px": list(best_box),
        **best_metrics,
        "passed": not problems,
    }
    return details, problems


def check_settings_row_crop(
    folder: Path,
    *,
    route: str,
    search_attempts: int,
    scrolled_clear: int,
    frame_visibility: bool = False,
    reference_icon: Path = APP_ICON_PNG,
) -> dict:
    """Verify Settings XML has an unobstructed TinyPY row and matching app icon."""
    source = ElementTree.parse(folder / "settings-light.xml").getroot()
    details, problems = settings_row_problems(source, frame_visibility=frame_visibility)
    row_png = folder / "settings-light-row.png"
    if problems:
        if row_png.exists():
            row_png.unlink()
        raise AssertionError("; ".join(problems))
    row_pt = details["row_pt"]
    viewport = details["viewport_pt"]
    assert row_pt is not None and viewport is not None
    crop_points(folder / "settings-light.png", row_png, row_pt, viewport)
    assert row_png.is_file(), f"Missing {row_png}"
    icon_details, icon_problems = settings_icon_problems(
        row_png, row_pt, details["name_pt"], reference_icon=reference_icon
    )
    metadata = {
        "route": route,
        "search_attempts": search_attempts,
        "scrolled_clear": scrolled_clear,
        "row_pt": row_pt,
        "name_pt": details["name_pt"],
        "name_visible": details["name_visible"],
        "search_field_frames_pt": details["search_field_frames_pt"],
        "search_control_frames_pt": details["search_control_frames_pt"],
        "viewport_pt": viewport,
        "screenshot": "settings-light-row.png",
        "icon": icon_details,
    }
    (folder / "settings-light-row.json").write_text(
        json.dumps(metadata, indent=2) + "\n",
        encoding="utf-8",
    )
    if icon_problems:
        raise AssertionError("; ".join(icon_problems))
    return metadata
