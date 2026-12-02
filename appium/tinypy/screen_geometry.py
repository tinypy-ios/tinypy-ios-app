from xml.etree.ElementTree import Element

FRAME_FIELDS = ("x", "y", "width", "height")
Frame = tuple[int, int, int, int]

NUMBERS = ("more", "numbers", "123", "数字")
SYMBOLS = ("#+=", "more symbols", "symbols", "shift")
LETTERS = ("letters", "ABC", "拼音", "字母", "更多字母", "more")


def frame(node: Element) -> Frame | None:
    try:
        horizontal, vertical, width, height = (
            int(node.attrib[field]) for field in FRAME_FIELDS
        )
    except (KeyError, ValueError):
        return None
    return (horizontal, vertical, width, height) if width > 0 and height > 0 else None


def shown(node: Element) -> bool:
    return node.get("visible") == "true" and frame(node) is not None


def names(node: Element) -> set[str]:
    return {node.get(field, "").casefold() for field in ("name", "label", "value")}


def named(node: Element, *aliases: str) -> bool:
    return bool(names(node).intersection(alias.casefold() for alias in aliases))


def native_keyboard(source: Element) -> Element | None:
    return next(
        (
            node
            for node in source.iter("XCUIElementTypeKeyboard")
            if shown(node) or any(shown(child) for child in native_keys(node))
        ),
        None,
    )


def native_keys(keyboard: Element):
    return (
        node
        for node in keyboard.iter()
        if node.tag in ("XCUIElementTypeKey", "XCUIElementTypeButton")
    )


def native_key(source: Element, *aliases: str) -> Element | None:
    keyboard = native_keyboard(source)
    if keyboard is None:
        return None
    for alias in aliases:
        matches = [
            node for node in native_keys(keyboard) if shown(node) and named(node, alias)
        ]
        if len(matches) == 1:
            return matches[0]
    return None


def apple_keyboard(source: Element) -> Element | None:
    if any(
        value.startswith("tinypykey-")
        for node in source.iter()
        for value in names(node)
    ):
        return None
    if any(shown(node) and named(node, "InputSwitcherTable") for node in source.iter()):
        return None
    return native_keyboard(source)


def apple_state_verified(source: Element, state: str) -> bool:
    if apple_keyboard(source) is None:
        return False
    if state == "123":
        return all(native_key(source, digit) is not None for digit in ("1", "0"))
    if state == "symbols":
        return (
            native_key(source, "q") is None
            and native_key(source, "1") is None
            and native_key(source, "[", "［", "【", "{", "｛", "#", "%") is not None
        )
    editor = next(
        (node for node in source.iter() if node.get("name") == "ClipboardEditText"),
        None,
    )
    if editor is None or not shown(editor):
        return False
    value = editor.get("value", "").translate(str.maketrans("", "", "'’ "))
    if state == "idle":
        return not value and all(
            native_key(source, key) is not None for key in ("q", "p", "数字")
        )
    if state == "composing":
        _, _, top = keyboard_viewport(source, "apple")
        return value == "pingguo" and any(
            shown(node) and named(node, "苹果") and int(node.get("y", "0")) >= top
            for node in source.iter()
        )
    raise ValueError(f"Unknown Apple capture state {state!r}")


def native_point(source: Element, aliases: tuple[str, ...]) -> tuple[int, int]:
    keyboard = apple_keyboard(source)
    assert keyboard is not None, "No unobstructed Apple keyboard for a coordinate tap"
    key = native_key(source, *aliases)
    bounds = frame(key) if key is not None else None
    if bounds is not None:
        x, y, width, height = bounds
        return round(x + width / 2), round(y + height / 2)

    bounds = frame(keyboard)
    assert bounds is not None, "Apple keyboard has no frame for a coordinate tap"
    x, y, width, height = bounds
    # The native Keyboard frame contains only the four key rows. The candidate
    # strip and globe sit outside it on all three recorded screen sizes.
    if aliases in (NUMBERS, LETTERS, SYMBOLS):
        return round(x + width * 0.07), round(
            y + height * (0.625 if aliases == SYMBOLS else 0.875)
        )
    for index, letters in enumerate(("qwertyuiop", "asdfghjkl", "zxcvbnm")):
        if len(aliases) == 1 and len(aliases[0]) == 1 and aliases[0] in letters:
            column = letters.index(aliases[0]) - (len(letters) - 1) / 2
            return round(x + width * (0.5 + column * 0.098)), round(
                y + height * (index + 0.5) / 4
            )
    raise AssertionError(f"No Apple key frame or QWERTY position for {aliases!r}")


def parents_of(source: Element, target: Element):
    parents = {child: parent for parent in source.iter() for child in parent}
    node = parents.get(target)
    while node is not None:
        yield node
        node = parents.get(node)


def tiny_anchor(source: Element) -> Element | None:
    for identifier in ("TinyPYKey-q", "TinyPYKey-Pinyin", "TinyPYExpandCandidates"):
        for node in source.iter():
            if node.get("name") == identifier and shown(node):
                return node
    return None


def extension_offset(source: Element, anchor: Element) -> tuple[int, int] | None:
    relative = False
    for parent in parents_of(source, anchor):
        if parent.tag == "XCUIElementTypeWindow":
            break
        bounds = frame(parent)
        if bounds is None:
            continue
        horizontal, vertical, _, _ = bounds
        if (horizontal, vertical) == (0, 0):
            relative = True
        else:
            return (horizontal, vertical) if relative else (0, 0)
    return None


def screen_size(source: Element) -> tuple[int, int] | None:
    """Width and height of the full-screen host window, in its current orientation."""
    for node in source.iter("XCUIElementTypeWindow"):
        bounds = frame(node)
        if bounds is not None and bounds[:2] == (0, 0):
            return bounds[2], bounds[3]
    return None


def screen_orientation(source: Element) -> str | None:
    size = screen_size(source)
    if size is None:
        return None
    width, height = size
    return "LANDSCAPE" if width > height else "PORTRAIT"


def tiny_key_frames(source: Element) -> dict[str, Frame]:
    """Screen frames of the visible TinyPY keys, by accessibility identifier."""
    anchor = tiny_anchor(source)
    offset = extension_offset(source, anchor) if anchor is not None else None
    if offset is None:
        return {}
    frames = {}
    for node in source.iter():
        name = node.get("name", "")
        bounds = frame(node)
        if name.startswith("TinyPYKey-") and shown(node) and bounds is not None:
            horizontal, vertical, width, height = bounds
            frames[name] = (horizontal + offset[0], vertical + offset[1], width, height)
    return frames


def overlap(first: Frame, second: Frame, tolerance: int = 1) -> bool:
    x1, y1, w1, h1 = first
    x2, y2, w2, h2 = second
    across = min(x1 + w1, x2 + w2) - max(x1, x2)
    down = min(y1 + h1, y2 + h2) - max(y1, y2)
    return across > tolerance and down > tolerance


def layout_problems(
    frames: dict[str, Frame], width: int, height: int, tolerance: int = 1
) -> list[str]:
    """Keys outside the screen or on top of another key; empty for a sound layout."""
    problems = []
    for name, (x, y, w, h) in sorted(frames.items()):
        if (
            x < -tolerance
            or y < -tolerance
            or x + w > width + tolerance
            or y + h > height + tolerance
        ):
            problems.append(
                f"{name} at {x},{y} {w}x{h} leaves the {width}x{height} screen"
            )
    items = sorted(frames.items())
    for index, (name, bounds) in enumerate(items):
        for other, other_bounds in items[index + 1 :]:
            if overlap(bounds, other_bounds, tolerance):
                problems.append(f"{name} {bounds} overlaps {other} {other_bounds}")
    return problems


def keyboard_viewport(source: Element, keyboard: str) -> tuple[int, int, int]:
    anchor = tiny_anchor(source) if keyboard == "tinypy" else native_keyboard(source)
    assert anchor is not None, f"No visible {keyboard} keyboard in source"
    parents = list(parents_of(source, anchor))
    window_index = next(
        (
            index
            for index, node in enumerate(parents)
            if node.tag == "XCUIElementTypeWindow"
        ),
        None,
    )
    assert window_index is not None, f"No {keyboard} keyboard window in source"
    bounds = frame(parents[window_index])
    assert bounds is not None and bounds[:2] == (0, 0), (
        f"No full-screen {keyboard} keyboard window: {bounds!r}"
    )
    _, _, screen_width, screen_height = bounds
    lineage = (anchor, *parents[:window_index])
    candidates = []
    for node in (*lineage, *(child for parent in lineage[1:] for child in parent)):
        bounds = frame(node)
        if bounds is None:
            continue
        horizontal, top, width, height = bounds
        if (
            horizontal == 0
            and top > 0
            and width == screen_width
            and abs(top + height - screen_height) <= 2
        ):
            candidates.append(top)
    if not candidates:
        for node in lineage:
            bounds = frame(node)
            if (
                bounds is not None
                and bounds[0] == 0
                and 0 < bounds[1] < screen_height
                and bounds[2] == screen_width
            ):
                candidates.append(bounds[1])
    assert candidates, f"No screen-relative {keyboard} keyboard viewport in source"
    return screen_width, screen_height, min(candidates)
