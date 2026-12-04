"""Fast typing with clean synthesized touches, and a recorded measurement of it.

WebDriverAgent turns every W3C pointer source into touches of its own, timed by that
source's own durations (FBW3CActionsSynthesizer.m). On one source, a pointerMove that
follows a pointerUp is added to the touch that has already lifted, and the pointerDown
after it opens another touch. That is how the chained profiles of test_typing.TAP_PROFILES
reached the keyboard as two touches per tap (one of 0 ms, one lasting hold + gap). Here
each tap is a source of its own with one down and one up and nothing after the up, and
one request types a whole word.

The measurement is a record, never a check: `measure` and `record_touches` never raise.

Standard library only, so the host tests can import this module without Appium.
"""

from __future__ import annotations

import json
import statistics
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path

try:
    from .latency import parse_ndjson, touches_between
    from .retries import announce, describe
except ImportError:
    from latency import parse_ndjson, touches_between
    from retries import announce, describe

Point = tuple[int, int]

# The command selenium's ActionBuilder.perform sends (Command.W3C_ACTIONS).
W3C_ACTIONS = "actions"
RESULT_FILE = "fast-typing.json"

# (name, seconds held, seconds from one touch-down to the next)
FAST_PROFILES = (
    ("steady-60-150", 0.06, 0.15),
    ("very-fast-50-100", 0.05, 0.10),
    # Rollover, like two thumbs: the next finger goes down 40 ms before the previous one
    # lifts. At most two touches are down together.
    ("rollover-120-80", 0.12, 0.08),
)
# A key tapped twice in a row is pressed again this long after it lifted. One finger
# cannot be on a key twice, so those two taps never overlap, whatever the profile.
REPRESS_GAP = 0.04
# Seconds the whole measurement may take; no word is started after that.
BUDGET_SECONDS = 240
# The keyboard repeats a held backspace every 0.08 s after 0.3 s. One touch held for
# 0.5 s plus 0.1 s per character shown deletes them all with time to spare.
CLEAR_HOLD = (0.5, 0.1)
CLEAR_HOLD_LIMITS = (1.0, 3.0)
# Single backspace taps for whatever the held one left.
CLEAR_TAPS = 24
# A release can be logged a moment after its request has returned.
TRACE_MARGIN = 0.5


def finger_starts(points: Sequence[Point], hold: float, interval: float) -> list[float]:
    """Seconds from the start of the request to each touch-down.

    Tap i goes down at i * interval. Only a tap on the key of the tap before it waits
    until that one has lifted, and the taps after it move back by the same time.
    """
    starts: list[float] = []
    shift = 0.0
    for index, point in enumerate(points):
        start = index * interval + shift
        if index and point == points[index - 1]:
            earliest = starts[-1] + hold + REPRESS_GAP
            if start < earliest:
                shift += earliest - start
                start = earliest
        starts.append(start)
    return starts


def finger_actions(
    points: Sequence[Point], hold: float, interval: float, delay: str = "pause"
) -> dict:
    """The W3C actions payload that taps `points` in order, one touch source per tap.

    Source i: pause until its start, move to its point, down, pause(hold), up. WebDriverAgent
    places each source's touch by the durations of that source alone, so the sources need
    no equal number of ticks (selenium's ActionBuilder does not pad them either).

    WebDriverAgent accepts a pause before the first move since September 2026; 17.2.0,
    which a simulator job installed on 2026-12-03, does. With delay="move" the wait is the
    duration of the first move instead, which older builds read the same way: the touch
    starts where and when that move ends.

    An iPhone tracks at most 5 touches at once. The profiles here have at most 2 down
    together, but a word of more than 5 letters still puts more than 5 sources into one
    request. Whether XCTest takes that is not known; whole words are sent all the same.
    """
    sources = []
    starts = finger_starts(points, hold, interval)
    for index, ((horizontal, vertical), start) in enumerate(
        zip(points, starts, strict=True), 1
    ):
        wait = round(start * 1000)
        move = {
            "type": "pointerMove",
            "duration": 0 if delay == "pause" else wait,
            "x": int(horizontal),
            "y": int(vertical),
            "origin": "viewport",
        }
        # The XCUITest driver drops pauses of 0 ms; none is sent.
        before = (
            [{"type": "pause", "duration": wait}] if wait and delay == "pause" else []
        )
        sources.append(
            {
                "type": "pointer",
                "parameters": {"pointerType": "touch"},
                "id": f"finger{index}",
                "actions": [
                    *before,
                    move,
                    {"type": "pointerDown", "duration": 0, "button": 0},
                    {"type": "pause", "duration": round(hold * 1000)},
                    {"type": "pointerUp", "duration": 0, "button": 0},
                ],
            }
        )
    return {"actions": sources}


def tap_points_fingers(
    driver,
    points: Sequence[Point],
    hold: float,
    interval: float,
    delay: str = "pause",
) -> None:
    """Tap screen points in one request, each tap with a touch source of its own.

    `points` are screen points, as test_typing.center returns them (KEYBOARD_ORIGIN added).
    """
    driver.execute(W3C_ACTIONS, finger_actions(points, hold, interval, delay))


def attempt(action: Callable[[], object]) -> str | None:
    """Run `action`; return what went wrong instead of raising it.

    pytest.fail raises a BaseException, and the helpers of test_typing call it.
    """
    try:
        action()
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as error:  # noqa: BLE001
        return describe(error)
    return None


def empty_field(
    driver,
    backspace: Point,
    read: Callable[[], str],
    sleep: Callable[[float], object] = time.sleep,
    shown: str | None = None,
) -> None:
    """Delete all the field shows with the backspace key at the screen point `backspace`.

    One held backspace, then single taps as calibrate_typing uses them. `shown` is the
    field's text if the caller has just read it. Raises if text is left after that.
    """
    for press in range(CLEAR_TAPS + 1):
        left = read() if press or shown is None else shown
        if not left:
            return
        hold = 0.1
        if not press:
            low, high = CLEAR_HOLD_LIMITS
            hold = min(high, max(low, CLEAR_HOLD[0] + CLEAR_HOLD[1] * len(left)))
        tap_points_fingers(driver, [backspace], hold, 0)
        sleep(0.2)
    left = read()
    if left:
        raise RuntimeError(f"the field still shows {left!r} after the backspaces")


def settled_text(
    read: Callable[[], str],
    length: int,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
) -> str:
    """What `read()` returns once `length` characters are there and two reads agree.

    Waits 3 s at most for the length. A doubled letter may still be on its way after
    that, so the text is read until two reads in a row are the same.
    """
    text = read()
    limit = clock() + 3
    while len(text) < length and clock() < limit:
        sleep(0.25)
        text = read()
    for _ in range(4):
        sleep(0.2)
        again = read()
        if again == text:
            break
        text = again
    return text


def _profile_line(entry: dict) -> str:
    words = entry["words"]
    wrong = [
        f"{word['expected']}>{word['typed']}"
        for word in words
        if not word["equal"] and "error" not in word
    ]
    line = (
        f"FAST_TYPING profile={entry['profile']} hold_ms={entry['hold_ms']} "
        f"interval_ms={entry['interval_ms']} clean={entry['clean']}/{len(words)} "
        f"errors={sum('error' in word for word in words)}"
    )
    if wrong:
        line += f" mistyped={','.join(wrong[:4])}"
    if "stopped" in entry:
        line += f" stopped={entry['stopped']}"
    return line


def measure(
    driver,
    artifacts: Path,
    words: Sequence[str],
    key_centers: Mapping[str, Point],
    *,
    backspace: Callable[[], Point],
    read: Callable[[], str],
    prepare: Callable[[], object] | None = None,
    composing: Callable[[], bool] | None = None,
    keyboard_pid: Callable[[], int] | None = None,
    profiles: Sequence[tuple[str, float, float]] = FAST_PROFILES,
    budget: float = BUDGET_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], object] = time.sleep,
    now: Callable[[], float] = time.time,
    emit: Callable[[str], None] = announce,
    store: Callable[[dict], object] | None = None,
) -> dict:
    """Type `words` under each profile and record what the keyboard composed.

    `prepare()` opens an empty field, `read()` returns its text, `backspace()` the screen
    point of the backspace key. Each word is one request (tap_points_fingers); what the
    field then shows, without RIME's spaces and apostrophes, is compared with the word,
    and the field is emptied again. The result goes to fast-typing.json after every word
    and one line per profile starting `FAST_TYPING` is printed.

    Nothing here fails the scenario: an error ends the measurement and is recorded. No
    word is started after `budget` seconds, of which every profile gets an equal share of
    what is left. A request that never returns is bounded only by the driver's own timeout.
    The field is left empty; `restored` says whether that worked.

    With `store`, fast-typing.json is not written: `store(result)` is called instead,
    after every word, and keeps the result where the caller wants it (apple_control.py).
    """
    result: dict = {
        "method": (
            "one request per word; every tap is a touch source of its own "
            "(pause, move, down, pause, up)"
        ),
        "budget_seconds": budget,
        "delay": "pause",
        "profiles": [],
    }
    started = clock()
    state: dict = {"backspace": None}

    def save() -> None:
        result["seconds"] = round(clock() - started, 1)
        if store is not None:
            with suppress(Exception):
                store(result)
            return
        with suppress(OSError, TypeError, ValueError):
            artifacts.mkdir(parents=True, exist_ok=True)
            (artifacts / RESULT_FILE).write_text(
                json.dumps(result, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )

    def clear(shown: str | None = None) -> None:
        # The field held nothing before the measurement, so a backspace too many deletes
        # nothing. `shown` is the field's text if the caller has just read it.
        empty_field(driver, state["backspace"], read, sleep, shown)

    def composed(length: int) -> str:
        # RIME separates syllables in the preedit with a space or an apostrophe.
        return settled_text(
            lambda: read().replace("'", "").replace(" ", ""), length, clock, sleep
        )

    def type_word(word: str, hold: float, interval: float) -> dict:
        record: dict = {
            "expected": word,
            "typed": None,
            "equal": False,
            "fingers": len(word),
        }
        points = [key_centers[letter] for letter in word]
        try:
            record["sent_at"] = round(now(), 3)
            try:
                tap_points_fingers(driver, points, hold, interval, result["delay"])
            except Exception as error:
                if result["delay"] != "pause":
                    raise
                # A WebDriverAgent that takes no pause before the first move: the same
                # taps, timed by the first move, from here on.
                result["delay"] = "move"
                result["pause_error"] = f"{word}: {describe(error)}"
                clear()
                record["sent_at"] = round(now(), 3)
                tap_points_fingers(driver, points, hold, interval, "move")
            record["returned_at"] = round(now(), 3)
            record["delay"] = result["delay"]
            record["typed"] = composed(len(word))
            record["equal"] = record["typed"] == word
        except Exception as error:  # noqa: BLE001
            record["error"] = describe(error)
        return record

    def run() -> None:
        if keyboard_pid is not None:
            with suppress(Exception):
                result["keyboard_pid"] = keyboard_pid()
        if prepare is not None:
            prepare()
        found = read()
        if found or (composing is not None and composing()):
            raise RuntimeError(f"the field is not empty and idle: it shows {found!r}")
        state["backspace"] = backspace()
        deadline = started + budget
        for position, (name, hold, interval) in enumerate(profiles):
            entry: dict = {
                "profile": name,
                "hold_ms": round(hold * 1000),
                "interval_ms": round(interval * 1000),
                "words": [],
                "clean": 0,
            }
            result["profiles"].append(entry)
            limit = clock() + (deadline - clock()) / (len(profiles) - position)
            for word in words:
                if clock() >= limit:
                    entry["stopped"] = "time"
                    break
                record = type_word(word, hold, interval)
                entry["words"].append(record)
                entry["clean"] += record["equal"]
                save()
                clear(record["typed"])
            save()

    def restore() -> None:
        clear()
        if composing is not None and composing():
            raise RuntimeError("a composition is still open over an empty field")

    error = attempt(run)
    if error:
        result["error"] = error
    if state["backspace"] is not None:
        # Only a field this measurement found empty is emptied.
        error = attempt(restore)
        result["restored"] = error is None
        if error:
            result["restore_error"] = error
    if keyboard_pid is not None and "keyboard_pid" in result:
        with suppress(Exception):
            result["keyboard_restarted"] = keyboard_pid() != result["keyboard_pid"]
    save()
    with suppress(Exception):
        for entry in result["profiles"]:
            emit(_profile_line(entry))
        if "error" in result:
            emit(f"FAST_TYPING error={result['error']}")
        if result.get("restored") is False:
            emit(f"FAST_TYPING field not restored: {result['restore_error']}")
    return result


def record_touches(
    artifacts: Path, emit: Callable[[str], None] = announce
) -> dict | None:
    """Add to fast-typing.json what the keyboard's trace shows for every word typed.

    Reads the latency.ndjson collect_latency saved. Per word: the touches logged while its
    request ran. Per profile: the words that arrived as exactly one touch per tap, and how
    long those touches lasted. The log's times and the request times come from the same
    clock (the simulator runs on the host). Never raises.
    """
    found: list[dict] = []

    def add() -> None:
        path = artifacts / RESULT_FILE
        result = json.loads(path.read_text(encoding="utf-8"))
        events = parse_ndjson(
            (artifacts / "latency.ndjson").read_text(encoding="utf-8")
        )
        lines = []
        for entry in result["profiles"]:
            timed = [word for word in entry["words"] if "returned_at" in word]
            lasted: list[int] = []
            for word in timed:
                word["touches"] = touches_between(
                    events, word["sent_at"], word["returned_at"] + TRACE_MARGIN
                )
                lasted += word["touches"]["event_ms"]
            exact = sum(word["touches"]["count"] == word["fingers"] for word in timed)
            entry["one_touch_per_tap"] = exact
            entry["touch_event_ms"] = (
                {
                    "min": min(lasted),
                    "median": statistics.median_low(lasted),
                    "max": max(lasted),
                }
                if lasted
                else None
            )
            spread = entry["touch_event_ms"] or {}
            lines.append(
                f"FAST_TYPING_TOUCHES profile={entry['profile']} "
                f"one_touch_per_tap={exact}/{len(timed)} touches={len(lasted)} "
                f"taps={sum(word['fingers'] for word in timed)} "
                f"event_ms min={spread.get('min')} median={spread.get('median')} "
                f"max={spread.get('max')}"
            )
        path.write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        for line in lines:
            emit(line)
        found.append(result)

    error = attempt(add)
    if error:
        with suppress(Exception):
            emit(f"FAST_TYPING_TOUCHES not recorded: {error}")
    return found[0] if found else None
