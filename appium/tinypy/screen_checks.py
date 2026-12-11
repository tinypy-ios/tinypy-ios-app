import json
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

from PIL import Image

from tinypy.screen_geometry import (
    Frame,
    extension_offset,
    frame,
    parents_of,
    screen_size,
    shown,
)

KEY_IDS = ("TinyPYKey-Space", "TinyPYKey-Return", "TinyPYKey-Backspace")
GLOBE_IDS = ("TinyPYNextKeyboard", "TinyPYKey-Globe")
TOLERANCE_PT = 2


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
