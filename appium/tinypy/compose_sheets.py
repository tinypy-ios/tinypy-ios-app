import argparse
import csv
import re
from pathlib import Path
from string import ascii_lowercase
from xml.etree import ElementTree

from PIL import Image, ImageDraw, ImageFont

try:
    from .screen_geometry import (
        FRAME_FIELDS,
        NUMBERS,
        Frame,
        apple_state_verified,
        extension_offset,
        frame,
        keyboard_viewport,
        named,
        native_key,
        shown,
        tiny_anchor,
    )
except ImportError:
    from screen_geometry import (
        FRAME_FIELDS,
        NUMBERS,
        Frame,
        apple_state_verified,
        extension_offset,
        frame,
        keyboard_viewport,
        named,
        native_key,
        shown,
        tiny_anchor,
    )

STATES = {
    "idle": "Idle letters",
    "composing": "Composing pingguo",
    "123": "123 layer",
    "symbols": "#+= layer",
    "expanded": "Expanded candidates",
}
PORTRAIT_STATES = ("idle", "composing", "123", "symbols")
# test_screens turns the light pass sideways into <device>/landscape/.
LANDSCAPE = "landscape"
LANDSCAPE_STATES = ("idle", "composing", "expanded")
APPEARANCES = {"light", "dark", LANDSCAPE}
KEYS = [(key, (key,), f"TinyPYKey-{key}") for key in ascii_lowercase] + [
    ("123", NUMBERS, "TinyPYKey-123"),
    ("emoji / language slot", ("Emoji",), "TinyPYKey-Lang"),
    ("space", ("space", "Space bar", "空格", "空白"), "TinyPYKey-Space"),
    ("return", ("Return", "换行", "换行键"), "TinyPYKey-Return"),
    ("system globe", ("Next keyboard",), "Next keyboard"),
    ("system dictation", ("dictation", "Dictate"), "dictation"),
]
SYSTEM_KEYS = {"system globe", "system dictation"}
INK = "#272827"
MUTED = "#545d66"
RULE = "#dce1e5"
ACCENT = "#b4531f"
PADDING = 24
GAP = 20
CAPTURE_NAMES = {
    f"{keyboard}-{state}.png" for keyboard in ("apple", "tinypy") for state in STATES
}
ATTEMPT_DIR = re.compile(r"^(?P<base>.+)-attempt-(?P<attempt>[1-9][0-9]*)$")


def latest_attempt_roots(root: Path) -> list[Path]:
    """When downloaded artifacts include reruns (`*-attempt-N`), keep only the latest per role."""
    children = [child for child in root.iterdir() if child.is_dir()]
    if not any(ATTEMPT_DIR.fullmatch(child.name) for child in children):
        return [root]
    chosen: dict[str, tuple[int, Path]] = {}
    for child in children:
        match = ATTEMPT_DIR.fullmatch(child.name)
        if match:
            base, attempt = match["base"], int(match["attempt"])
        else:
            base, attempt = child.name, 0
        previous = chosen.get(base)
        if previous is None or attempt > previous[0]:
            chosen[base] = (attempt, child)
    return [path for _, path in sorted(chosen.values(), key=lambda item: str(item[1]))]


def capture_folders(root: Path) -> list[Path]:
    roots = latest_attempt_roots(root)
    return sorted(
        {
            path.parent
            for branch in roots
            for path in branch.rglob("*.png")
            if path.name in CAPTURE_NAMES and path.parent.name in APPEARANCES
        },
        key=lambda folder: (folder.parent.name, folder.name != "light", str(folder)),
    )


def source_for(image: Path) -> ElementTree.Element | None:
    path = image.with_suffix(".xml")
    try:
        return ElementTree.parse(path).getroot() if path.is_file() else None
    except (OSError, ElementTree.ParseError):
        return None


def crop(path: Path, keyboard: str, width: int) -> tuple[Image.Image | None, str]:
    if not path.is_file():
        return None, "Not captured"
    try:
        source = source_for(path)
        assert source is not None, "No page source"
        points_wide, points_high, top = keyboard_viewport(source, keyboard)
        with Image.open(path) as original:
            assert (
                abs(original.width / points_wide - original.height / points_high) < 0.02
            ), "Source and screenshot have different aspect ratios"
            pixels = round(top * original.height / points_high)
            assert 0 < pixels < original.height, "Crop is outside the screenshot"
            region = original.crop(
                (0, pixels, original.width, original.height)
            ).convert("RGB")
        status = ""
        if keyboard == "apple":
            state = path.stem.removeprefix("apple-")
            verified = apple_state_verified(source, state)
            if verified and state in ("123", "symbols"):
                idle = source_for(path.with_name("apple-idle.png"))
                verified = idle is not None and apple_state_verified(idle, "idle")
            if not verified:
                status = "Unverified"
        return region.resize(
            (width, round(region.height * width / region.width)),
            Image.Resampling.LANCZOS,
        ), status
    except (AssertionError, OSError, ElementTree.ParseError, StopIteration) as error:
        return None, str(error) or "No application frame"


def text(
    draw: ImageDraw.ImageDraw,
    point: tuple[int, int],
    label: str,
    *,
    size: int = 15,
    color: str = INK,
) -> None:
    draw.text(point, label, font=ImageFont.load_default(size=size), fill=color)


def render(
    folders: list[Path],
    output: Path,
    *,
    title: str,
    states: tuple[str, ...],
    width: int,
    apple_title: str,
) -> None:
    rows = []
    used = set()
    for folder in folders:
        identity = (folder.parent.name, folder.name)
        if identity in used:
            raise ValueError(f"Multiple artifact folders for {identity!r}")
        used.add(identity)
        for state in states:
            captures = [
                crop(folder / f"{keyboard}-{state}.png", keyboard, width)
                for keyboard in ("apple", "tinypy")
            ]
            height = max([76, *(image.height for image, _ in captures if image)])
            rows.append((identity, state, captures, height))
    canvas_width = PADDING * 2 + width * 2 + GAP
    canvas_height = 103 + sum(height + 50 for _, _, _, height in rows) + PADDING
    canvas = Image.new("RGB", (canvas_width, canvas_height), "white")
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((PADDING, 19, PADDING + 37, 22), fill=ACCENT)
    text(draw, (PADDING, 30), title, size=25)
    text(draw, (PADDING, 66), apple_title, size=17)
    text(draw, (PADDING + width + GAP, 66), "TinyPY", size=17)
    top = 96
    for (device, appearance), state, captures, height in rows:
        draw.line((PADDING, top, canvas_width - PADDING, top), fill=RULE)
        label = STATES[state]
        if output.name == "overview.png":
            label = f"{device} / {appearance.title()}  |  {label}"
        text(draw, (PADDING, top + 9), label, color=MUTED)
        bottom = top + 34 + height
        for index, (image, status) in enumerate(captures):
            left = PADDING + index * (width + GAP)
            if image is not None:
                canvas.paste(image, (left, bottom - image.height))
                if status:
                    label_width = draw.textlength(
                        status, font=ImageFont.load_default(size=13)
                    )
                    text(
                        draw,
                        (round(left + width - label_width), top + 10),
                        status,
                        size=13,
                        color=MUTED,
                    )
            else:
                draw.rectangle(
                    (left, top + 34, left + width - 1, bottom - 1), fill="#f4f5f7"
                )
                text(draw, (left + 12, top + 51), "No usable capture", color=MUTED)
                text(draw, (left + 12, top + 72), status[:48], size=13, color=MUTED)
        top = bottom + 16
    canvas.save(output)


def system_node(
    source: ElementTree.Element, *aliases: str
) -> ElementTree.Element | None:
    matches = [
        node
        for node in source.iter("XCUIElementTypeButton")
        if shown(node) and named(node, *aliases)
    ]
    return matches[0] if len({frame(node) for node in matches}) == 1 else None


def measure(
    source: ElementTree.Element | None,
    keyboard: str,
    key: str,
    aliases: tuple[str, ...],
    identifier: str,
) -> tuple[Frame | None, str, str]:
    if source is None:
        return None, "missing source", ""
    if key in SYSTEM_KEYS:
        node = system_node(source, *aliases)
        kind = "system button"
    elif keyboard == "apple":
        node = native_key(source, *aliases)
        kind = "native accessibility key"
    else:
        matches = [
            node
            for node in source.iter()
            if node.get("name") == identifier and shown(node)
        ]
        node = matches[0] if len(matches) == 1 else None
        kind = (
            "extension label"
            if node is not None and node.tag == "XCUIElementTypeStaticText"
            else "extension accessibility element"
        )
    if node is None:
        return None, "not exposed or ambiguous", ""
    bounds = frame(node)
    if keyboard == "tinypy" and key not in SYSTEM_KEYS and bounds:
        anchor = tiny_anchor(source)
        offset = extension_offset(source, anchor) if anchor is not None else None
        if offset is None:
            return None, "screen origin not exposed", node.get("name", "")
        horizontal, vertical, width, height = bounds
        bounds = (horizontal + offset[0], vertical + offset[1], width, height)
    return bounds, kind, node.get("name", "")


def parity(folders: list[Path], output: Path) -> None:
    columns = ["device", "appearance", "key"]
    for keyboard in ("apple", "tinypy"):
        columns.extend([f"{keyboard}_name", f"{keyboard}_frame_kind"])
        columns.extend(f"{keyboard}_{field}" for field in FRAME_FIELDS)
    columns.extend(f"delta_{field}" for field in FRAME_FIELDS)
    lines = []
    with (output / "parity.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        for folder in folders:
            apple_source = source_for(folder / "apple-idle.png")
            tiny_source = source_for(folder / "tinypy-idle.png")
            deltas: dict[str, list[tuple[int, str]]] = {
                field: [] for field in FRAME_FIELDS
            }
            missing = {"apple": 0, "tinypy": 0}
            for key, aliases, identifier in KEYS:
                apple, apple_kind, apple_name = measure(
                    apple_source, "apple", key, aliases, identifier
                )
                tiny, tiny_kind, tiny_name = measure(
                    tiny_source, "tinypy", key, aliases, identifier
                )
                missing["apple"] += apple is None
                missing["tinypy"] += tiny is None
                diff = (
                    [new - base for base, new in zip(apple, tiny, strict=True)]
                    if apple and tiny
                    else [None] * 4
                )
                for field, delta in zip(FRAME_FIELDS, diff, strict=True):
                    if delta is not None:
                        deltas[field].append((delta, key))
                writer.writerow(
                    [
                        folder.parent.name,
                        folder.name,
                        key,
                        apple_name,
                        apple_kind,
                        *(apple or [None] * 4),
                        tiny_name,
                        tiny_kind,
                        *(tiny or [None] * 4),
                        *diff,
                    ]
                )
            extremes = []
            for field, values in deltas.items():
                if values:
                    delta, key = max(values, key=lambda item: abs(item[0]))
                    extremes.append(f"{field} {delta:+d} pt ({key})")
            result = ", ".join(extremes) if extremes else "no paired frames"
            lines.append(
                f"**{folder.parent.name}, {folder.name}:** {result}; "
                f"missing {missing['apple']} Apple and {missing['tinypy']} TinyPY frames."
            )
    (output / "parity.md").write_text(
        "# Keyboard accessibility frames\n\n"
        "Largest absolute deltas (signed TinyPY minus Apple) for idle QWERTY, in screen points. "
        + " ".join(lines)
        + " Apple often exposes key frames while TinyPY exposes label frames; these deltas compare accessibility rectangles, not visible keycaps or touch areas. "
        "The emoji and language controls share a slot but have different functions. No missing frames are estimated.\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compose TinyPY screenshot evidence and idle keyboard frame parity."
    )
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--overview-only", action="store_true")
    parser.add_argument("--apple-title", default="Apple Simplified Pinyin")
    args = parser.parse_args()
    folders = capture_folders(args.root)
    if not folders:
        parser.error(f"No keyboard screenshots under {args.root}")
    args.output.mkdir(parents=True, exist_ok=True)
    if not args.overview_only:
        for folder in folders:
            device, appearance = folder.parent.name, folder.name
            render(
                [folder],
                args.output / f"{device}-{appearance}.png",
                title=f"{device} / {appearance.title()}",
                states=LANDSCAPE_STATES if appearance == LANDSCAPE else PORTRAIT_STATES,
                width=720,
                apple_title=args.apple_title,
            )
    render(
        folders,
        args.output / "overview.png",
        title="Keyboard comparison",
        states=("idle", "composing"),
        width=500,
        apple_title=args.apple_title,
    )
    parity(folders, args.output)


if __name__ == "__main__":
    main()
