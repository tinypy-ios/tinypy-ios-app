from xml.etree.ElementTree import Element

FRAME_FIELDS = ("x", "y", "width", "height")
Frame = tuple[int, int, int, int]

NUMBERS = ("more", "numbers", "123")
SYMBOLS = ("#+=", "more symbols", "symbols", "shift")
LETTERS = ("letters", "ABC", "拼音", "字母", "more")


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
            # The Keyboard container itself is reported as not visible; its keys are.
            if any(shown(child) for child in native_keys(node))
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
