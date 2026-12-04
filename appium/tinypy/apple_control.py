"""Apple's own keyboard as the control for the fast-typing record.

fast_typing.measure records what TinyPY composes when a whole word is one request, every
tap a touch source of its own. On the simulator some words come out wrong, the same way
every time (`zhongguo` as `zhonguo`, `shijian` as `hsijian`). Here the same requests go
to Apple's English keyboard in the same editor field. If Apple's keyboard shows the same
wrong letters, the simulator's touch injection lost or reordered the taps before any
keyboard saw them.

The result goes to fast-typing.json under `apple_control`. It is a record, never a check:
`measure` never raises, and it brings TinyPY's keyboard back before it returns.

Standard library only, so the host tests can import this module without Appium.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from pathlib import Path
from xml.etree import ElementTree
from xml.etree.ElementTree import Element

try:
    from . import fast_typing
    from .retries import announce, describe
    from .screen_geometry import frame, named, native_key, native_keyboard, shown
except ImportError:
    import fast_typing
    from retries import announce, describe
    from screen_geometry import frame, named, native_key, native_keyboard, shown

Point = tuple[int, int]
Row = tuple[str, Point]

KEY = "apple_control"
# Where the record goes if fast-typing.json is there but cannot be read: never over it.
SEPARATE_FILE = "fast-typing-apple-control.json"
# Seconds for the whole control. The last RESTORE_SECONDS of them are kept for the way
# back to TinyPY: no word is started once only that much is left.
BUDGET_SECONDS = 240
RESTORE_SECONDS = 25
GLOBE = "Next keyboard"
SWITCHER = "InputSwitcherTable"
TINYPY_KEY = "tinypykey-"
# Seconds Apple's keys may take to show in the tree once the list's row is tapped.
KEYS_SECONDS = 8
DELETE = "delete"
# Keys whose label tells Apple's keyboards apart: "delete", "numbers" and "return" on the
# English one. While TinyPY's process is not up yet iOS draws a keyboard of its own in
# its place, with the same letter keys and these three labelled in Chinese (the page
# source of a typing job, 2026-12-03); that one must not pass for the control.
FUNCTION_KEYS = (DELETE, "more", "Return")
HAN = re.compile(r"[㐀-鿿]")
# The slow way that types cleanly: one request per tap (test_typing.TAP_PROFILES).
SINGLE_PROFILE = ("single-80-200", 0.08, 0.20)
# The share of the typing time the one-request-per-tap baseline may take. It only has
# to show that the field and the key centres are right, and a page source alone costs
# about 5 s on the CI runner, so most of the time goes to the fast profiles.
SINGLE_SHARE = 1 / 6
COUNTS = ("compared", "same_as_tinypy", "apple_wrong", "tinypy_wrong", "same_wrong")


class Skipped(Exception):
    """The control cannot run here; the reason goes into the record."""


def parse(source: str) -> Element:
    return ElementTree.fromstring(source.encode("utf-8"))


def middle(node: Element) -> Point | None:
    bounds = frame(node)
    if bounds is None:
        return None
    horizontal, vertical, width, height = bounds
    return round(horizontal + width / 2), round(vertical + height / 2)


def globe(root: Element) -> tuple[Point | None, str | None]:
    """Centre of the visible globe key and its value: the keyboard a tap on it brings."""
    for node in root.iter():
        if node.get("name") == GLOBE and shown(node):
            return middle(node), node.get("value")
    return None, None


def switcher_rows(root: Element) -> list[Row]:
    """Label and centre of every row of the keyboard list a held globe key opens."""
    tables = [
        node
        for node in root.iter("XCUIElementTypeTable")
        if shown(node) and named(node, SWITCHER)
    ]
    rows = [
        (node.get("label") or node.get("name") or "", middle(node))
        for node in (tables[0] if tables else root).iter("XCUIElementTypeCell")
        if shown(node)
    ]
    # Without the table's name, cells are the keyboard list only if TinyPY is among them.
    if not tables and not any("tinypy" in label.casefold() for label, _ in rows):
        return []
    return rows


def english_row(rows: Sequence[Row]) -> Row | None:
    """The row of Apple's English keyboard, English (US) before any other English."""
    english = [
        row
        for row in rows
        if "english" in row[0].casefold() and "tinypy" not in row[0].casefold()
    ]
    american = [row for row in english if "US" in row[0] or "United States" in row[0]]
    return next(iter(american or english), None)


def key_labels(root: Element) -> dict[str, str]:
    """The labels of the visible delete, numbers and return keys of Apple's keyboard."""
    keyboard = native_keyboard(root)
    return {
        node.get("name"): node.get("label") or ""
        for node in (keyboard.iter() if keyboard is not None else ())
        if node.get("name") in FUNCTION_KEYS and shown(node)
    }


def apple_keys(root: Element, letters: Iterable[str]) -> dict[str, Point]:
    """Screen centres of Apple's keys for `letters`, and of its delete key as "delete".

    Taken from the key elements of Apple's keyboard in the accessibility tree, which
    are named by their letter. Raises Skipped, saying what is missing, unless the tree
    shows a keyboard of Apple's that is not a Chinese one, and nothing of TinyPY's.
    """
    for node in root.iter():
        if (node.get("name") or "").casefold().startswith(TINYPY_KEY):
            raise Skipped("TinyPY's keys are still in the accessibility tree")
    if any(shown(node) and named(node, SWITCHER) for node in root.iter()):
        raise Skipped("the keyboard list is still open")
    keyboard = native_keyboard(root)
    if keyboard is None:
        raise Skipped("the accessibility tree shows no keyboard of Apple's")
    chinese = [label for label in key_labels(root).values() if HAN.search(label)]
    if chinese:
        raise Skipped(
            "the keyboard in front is a Chinese one of Apple's, not its English one: "
            f"it has keys labelled {', '.join(chinese)}"
        )
    centres: dict[str, Point] = {}
    missing = []
    for name in (*sorted(set(letters)), DELETE):
        key = native_key(root, name)
        point = middle(key) if key is not None else None
        if point is None:
            missing.append(name)
        else:
            centres[name] = point
    if missing:
        listed = sorted(
            {node.get("name") or "" for node in keyboard.iter() if shown(node)}
        )
        raise Skipped(
            f"Apple's keyboard lists no single visible key for: {', '.join(missing)}; "
            f"it lists: {', '.join(filter(None, listed))[:300]}"
        )
    return centres


def continue_button(root: Element) -> Point | None:
    """The Continue button of the introduction Apple's keyboard shows on first use."""
    keyboard = native_keyboard(root)
    for node in keyboard.iter() if keyboard is not None else ():
        if shown(node) and named(node, "Continue"):
            return middle(node)
    return None


def note_text(item: dict, raw: str) -> None:
    """Record the field's text for a word: in lower case as `typed`, as shown if it differs.

    Spaces and apostrophes are left out of `typed`, as fast_typing.measure leaves them out.
    """
    item["typed"] = raw.lower().replace("'", "").replace(" ", "")
    item["equal"] = item["typed"] == item["expected"]
    note_shown(item, raw)


def note_shown(item: dict, raw: str) -> None:
    if raw != item["typed"]:
        item["shown"] = raw
    if raw[:1] != raw[:1].lower():
        # Apple's keyboard began the field with a capital; the letters are compared
        # in lower case.
        item["capitalised"] = True


def compare(profiles: Sequence[dict], tinypy: object) -> dict:
    """Put TinyPY's letters next to Apple's for every word, and count the agreement.

    `profiles` are Apple's, `tinypy` is the fast-typing record of TinyPY. A word is
    compared with the word at the same place of TinyPY's profile of the same name: it
    gets `tinypy_typed` and `same_as_tinypy` (None where either side typed nothing).
    Every profile gets the counts as `comparison`; their sums are returned.
    `same_wrong` counts the words both keyboards got wrong with the same letters.
    """
    theirs: dict = {}
    if isinstance(tinypy, dict) and isinstance(tinypy.get("profiles"), list):
        for entry in tinypy["profiles"]:
            if isinstance(entry, dict) and isinstance(entry.get("words"), list):
                theirs[entry.get("profile")] = entry["words"]
    totals = dict.fromkeys(COUNTS, 0)
    for entry in profiles:
        counts = dict.fromkeys(COUNTS, 0)
        others = theirs.get(entry["profile"], [])
        for index, word in enumerate(entry["words"]):
            other = others[index] if index < len(others) else None
            typed = None
            if isinstance(other, dict) and other.get("expected") == word["expected"]:
                typed = other.get("typed")
            word["tinypy_typed"] = typed
            word["same_as_tinypy"] = None
            if typed is None or word["typed"] is None:
                continue
            same = word["typed"] == typed
            wrong = typed != word["expected"]
            word["same_as_tinypy"] = same
            counts["compared"] += 1
            counts["same_as_tinypy"] += int(same)
            counts["apple_wrong"] += int(not word["equal"])
            counts["tinypy_wrong"] += int(wrong)
            counts["same_wrong"] += int(same and wrong)
        entry["comparison"] = counts
        for name in COUNTS:
            totals[name] += counts[name]
    return totals


def summary(record: dict) -> str:
    if "skipped" in record:
        return f"skipped: {record['skipped']}"
    counts = record.get("comparison")
    if not counts:
        return f"nothing typed fast: {record.get('error', 'no reason recorded')}"
    single = record.get("single") or {"clean": 0, "words": []}
    return (
        f"Apple's keyboard typed the same wrong letters as TinyPY in "
        f"{counts['same_wrong']} of the {counts['tinypy_wrong']} words TinyPY got wrong "
        f"({counts['compared']} compared, {counts['apple_wrong']} wrong on Apple's "
        f"keyboard, {counts['same_as_tinypy']} the same on both); one request per tap "
        f"typed {single['clean']} of {len(single['words'])} words cleanly"
    )


def measure(
    driver,
    artifacts: Path,
    words: Sequence[str],
    *,
    look: Callable[[], str],
    press: Callable[[Callable[[], Point], Callable[[], bool]], object],
    single: Callable[[Sequence[Point]], object],
    read: Callable[[], str],
    restore: Callable[[], object],
    prepare: Callable[[], object] | None = None,
    evidence: Callable[[str, str | None], object] | None = None,
    keyboard_pid: Callable[[], int] | None = None,
    profiles: Sequence[tuple[str, float, float]] = fast_typing.FAST_PROFILES,
    budget: float = BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
    now: Callable[[], float] = time.time,
    emit: Callable[[str], None] = announce,
) -> dict:
    """Type `words` on Apple's English keyboard as fast_typing.measure typed them on TinyPY.

    `prepare()` opens an empty editor with TinyPY's keyboard. `look()` returns the page
    source. `press(locate, appeared)` long-presses the screen point `locate()` returns
    until `appeared()` is true, with the longer holds of test_typing.long_press after a
    miss, and raises when the last one misses. `single(points)` taps points with one
    request each, `read()` returns the field's text. `restore()` makes TinyPY the
    keyboard again and returns whether its keys are visible.

    The globe key is held, the English row of the list is tapped, and the switch counts
    only when the tree shows Apple's keys for every letter, no Chinese label on its
    delete, numbers and return keys, and none of TinyPY's keys; without that the record
    is `{"skipped": reason}` and nothing is typed. Then every word is typed with one
    request per tap (`single`, the baseline that shows the field works) and, through
    fast_typing.measure itself, with one request per word under each of `profiles`.
    The field is read right after the last tap, before any space or return, so
    autocorrection has changed nothing yet; it is emptied with Apple's delete key.

    Nothing here fails the scenario: every error is recorded. No word is started once
    `budget` seconds, less the RESTORE_SECONDS kept for the way back, have passed.
    `restored` says whether TinyPY's keys were visible again at the end.
    """
    record: dict = {
        "method": (
            "the fast-typing requests sent to Apple's keyboard in the same editor "
            "field; `typed` is the field's text in lower case, read before any space"
        ),
        "budget_seconds": budget,
        "keyboard": None,
    }
    started = clock()
    deadline = started + max(0.0, budget - RESTORE_SECONDS)
    state: dict = {"left": False, "whole": {}, "target": None}

    def load() -> None:
        # TinyPY's record, to compare with and to write back around this one.
        state["target"] = artifacts / fast_typing.RESULT_FILE
        try:
            found = json.loads(state["target"].read_text(encoding="utf-8"))
        except FileNotFoundError:
            record["tinypy_record"] = f"no {fast_typing.RESULT_FILE}"
            return
        except (OSError, ValueError) as error:
            found = describe(error)
        if isinstance(found, dict):
            state["whole"] = found
        else:
            record["tinypy_record"] = f"not readable: {found!r}"[:300]
            state["target"] = artifacts / SEPARATE_FILE

    def save() -> None:
        record["seconds"] = round(clock() - started, 1)
        with suppress(OSError, TypeError, ValueError, AttributeError):
            artifacts.mkdir(parents=True, exist_ok=True)
            (state["target"] or artifacts / SEPARATE_FILE).write_text(
                json.dumps(
                    {**state["whole"], KEY: record}, indent=2, ensure_ascii=False
                )
                + "\n",
                encoding="utf-8",
            )

    def show(name: str, source: str | None) -> None:
        if evidence is not None:
            with suppress(Exception):
                evidence(name, source)

    def switch() -> dict[str, Point]:
        letters = sorted(set("".join(words)))
        seen: dict = {"by": None, "globe_values": [], "rows": []}
        record["switch"] = seen
        found: dict = {"rows": [], "source": None, "arrived": False}

        def locate() -> Point:
            # Before every hold: the globe of the keyboard that is in front now.
            if clock() >= deadline:
                raise Skipped("no time was left to switch keyboards")
            source = look()
            point, value = globe(parse(source))
            if point is None:
                show("apple-control-not-switched", source)
                raise Skipped(f"no visible {GLOBE!r} key in the accessibility tree")
            seen["globe_values"].append(value)
            return point

        def appeared() -> bool:
            source = look()
            root = parse(source)
            rows = switcher_rows(root)
            if rows:
                found.update(rows=rows, source=source)
                return True
            # No list: a hold read as a tap moves on to the keyboard the globe named.
            # That one is taken if it is Apple's English and its keys are there.
            if "english" in (seen["globe_values"][-1] or "").casefold():
                with suppress(Skipped):
                    found["arrived"] = bool(apple_keys(root, letters))
            return found["arrived"]

        try:
            press(locate, appeared)
        except Skipped:
            raise
        except Exception as error:  # noqa: BLE001
            # No list after the last hold. Whether Apple's keys are in front all the
            # same is read from the tree below.
            seen["press_error"] = describe(error)
        name = next(iter(seen["globe_values"][-1:]), None)
        if found["rows"]:
            seen["rows"] = [label for label, _ in found["rows"]]
            show("apple-control-list", found["source"])
            row = english_row(found["rows"])
            if row is None:
                raise Skipped(
                    "the keyboard list has no English row: " + ", ".join(seen["rows"])
                )
            single([row[1]])
            name = row[0]
            seen["by"] = "keyboard list"
        limit = clock() + KEYS_SECONDS
        introduced = False
        while True:
            source = look()
            root = parse(source)
            try:
                centres = apple_keys(root, letters)
                break
            except Skipped:
                if clock() >= limit:
                    show("apple-control-not-switched", source)
                    raise
            button = continue_button(root)
            if button is not None and not introduced:
                introduced = seen["introduction_dismissed"] = True
                single([button])
            sleep(1)
        show("apple-control-keyboard", source)
        seen["by"] = seen["by"] or "globe tap"
        record["keyboard"] = name
        record["key_labels"] = key_labels(root)
        record["keys"] = {key: list(point) for key, point in centres.items()}
        return centres

    def baseline(centres: dict[str, Point]) -> None:
        name, held, gap = SINGLE_PROFILE
        entry: dict = {
            "profile": name,
            "hold_ms": round(held * 1000),
            "interval_ms": round(gap * 1000),
            "words": [],
            "clean": 0,
        }
        record["single"] = entry
        limit = clock() + (deadline - clock()) * SINGLE_SHARE
        for word in words:
            if clock() >= limit:
                entry["stopped"] = "time"
                break
            item: dict = {
                "expected": word,
                "typed": None,
                "equal": False,
                "taps": len(word),
            }
            try:
                single([centres[letter] for letter in word])
                note_text(item, fast_typing.settled_text(read, len(word), clock, sleep))
            except Exception as error:  # noqa: BLE001
                item["error"] = describe(error)
            entry["words"].append(item)
            entry["clean"] += item["equal"]
            save()
            fast_typing.empty_field(driver, centres[DELETE], read, sleep)
        save()

    def fast(centres: dict[str, Point]) -> None:
        last = {"raw": ""}
        noted: set[int] = set()

        def lowered() -> str:
            last["raw"] = read()
            return last["raw"].lower()

        def publish(result: dict) -> None:
            record["delay"] = result["delay"]
            record["profiles"] = result["profiles"]
            record["comparison"] = compare(result["profiles"], state["whole"])
            save()

        def keep(result: dict) -> None:
            # Called after every word, with the field still showing it.
            for entry in result["profiles"][-1:]:
                for word in entry["words"][-1:]:
                    if word["typed"] is not None and id(word) not in noted:
                        noted.add(id(word))
                        note_shown(word, last["raw"])
            publish(result)

        result = fast_typing.measure(
            driver,
            artifacts,
            words,
            centres,
            backspace=lambda: centres[DELETE],
            read=lowered,
            profiles=profiles,
            budget=max(0.0, deadline - clock()),
            clock=clock,
            sleep=sleep,
            now=now,
            emit=lambda line: emit(line.replace("FAST_TYPING", "APPLE_CONTROL", 1)),
            store=keep,
        )
        publish(result)
        for name, kept in (
            ("error", "error"),
            ("pause_error", "pause_error"),
            ("restored", "field_emptied"),
            ("restore_error", "field_error"),
        ):
            if name in result:
                record[kept] = result[name]

    def run() -> None:
        load()
        if keyboard_pid is not None:
            with suppress(Exception):
                record["keyboard_pid"] = keyboard_pid()
        if prepare is not None:
            prepare()
        found = read()
        if found:
            raise RuntimeError(f"the field is not empty: it shows {found!r}")
        # From here on another keyboard may be in front.
        state["left"] = True
        try:
            centres = switch()
        except Skipped as reason:
            record["skipped"] = str(reason)
            return
        save()
        baseline(centres)
        fast(centres)

    def back() -> None:
        if not restore():
            raise RuntimeError("TinyPY's keys are not visible after the switch back")

    error = fast_typing.attempt(run)
    if error:
        record["error"] = error
    if state["left"]:
        error = fast_typing.attempt(back)
        record["restored"] = error is None
        if error:
            record["restore_error"] = error
    if keyboard_pid is not None and "keyboard_pid" in record:
        with suppress(Exception):
            record["keyboard_restarted"] = keyboard_pid() != record["keyboard_pid"]
    with suppress(Exception):
        entries = [record.get("single") or {}, *record.get("profiles", [])]
        record["auto_capitalised"] = any(
            word.get("capitalised")
            for entry in entries
            for word in entry.get("words", [])
        )
        record["summary"] = summary(record)
    save()
    show("apple-control-after", None)
    with suppress(Exception):
        emit(f"APPLE_CONTROL keyboard={record['keyboard']} {record.get('summary')}")
        if "error" in record:
            emit(f"APPLE_CONTROL error={record['error']}")
        if record.get("restored") is False:
            emit(f"APPLE_CONTROL TinyPY not restored: {record['restore_error']}")
    return record
