"""Host run of each part of the migration scenario (appium/tinypy/test_migration_faults.py).

The scenario needs a Mac. Here it runs against a small model of the keyboard, with Appium
and the simulator replaced, so the steps a part runs are executed for that part and a name
that only another part binds shows up on the host instead of two hours into a CI job.
Not run here: finding the simulator's containers, signalling the keyboard process, and
everything behind `tinypy.test_typing` and `tinypy.test_full_access`.
"""

import importlib.util
import json
import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from appium.tinypy import lifecycle_helpers, migration_faults
from appium.tinypy.migration_faults import (
    BLACKLIST_FILE,
    FAULT_POINTS,
    FAULT_STATE,
    PART_COMPLETE,
    PART_VARIABLE,
    backoff_delay_seconds,
    blacklisted_words,
    failure_marker,
    fault_hit,
    fault_marker,
    from_swift_date,
    migration_part,
    migration_state,
    read_failure,
    swift_date,
)

ROOT = Path(__file__).resolve().parents[2]
SCENARIO = ROOT / "appium" / "tinypy" / "test_migration_faults.py"
SPEC = importlib.util.spec_from_file_location(
    "release_inputs", ROOT / "scripts/check_release_inputs.py"
)
release_inputs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_inputs)


class FakeKeyboard:
    """What the scenario can see of the keyboard: two stores, the migration, its faults."""

    def __init__(self, root: Path) -> None:
        self.private = root / "private" / "Documents" / "data" / "rime"
        self.group = root / "group" / "data" / "rime"
        for store in (self.private, self.group):
            store.mkdir(parents=True)
        self.full_access = False
        self.pid: int | None = None
        self.last_pid = 4000
        self.composition = ""
        self.dictionary: dict[str, list[str]] = {}
        self.taught: dict[str, str] = {}
        self.faults: list[str] = []
        self.backed_off = 0
        self.typed: set[str] = set()

    def store(self) -> Path:
        return self.group if self.full_access else self.private

    def deletions(self, store: Path) -> set[str]:
        path = store / BLACKLIST_FILE
        return (
            blacklisted_words(path.read_text(encoding="utf-8"))
            if path.is_file()
            else set()
        )

    def candidates(self) -> list[str]:
        words = self.dictionary[self.composition]
        taught = self.taught.get(self.composition)
        ranked = (
            [taught, *(word for word in words if word != taught)] if taught else words
        )
        return [word for word in ranked if word not in self.deletions(self.store())]

    def delete(self, word: str) -> None:
        with (self.store() / BLACKLIST_FILE).open("a", encoding="utf-8") as rows:
            rows.write(f"{self.composition}\t{word}\n")

    def keyboard_pid(self) -> int:
        assert self.pid is not None, "the keyboard is not running"
        return self.pid

    def open_editor(self) -> None:
        if self.pid is None:
            self.last_pid += 1
            self.pid = self.last_pid
            self.composition = ""
            if self.full_access:
                self.migrate()

    def migrate(self) -> None:
        failure = failure_marker(self.private, "group")
        now = datetime.now(UTC)
        if (
            failure.is_file()
            and from_swift_date(read_failure(failure)["retryAt"]) > now
        ):
            self.backed_off += 1
            return
        state = migration_state(self.group)
        for point in FAULT_POINTS:
            marker = fault_marker(self.private, point)
            if not marker.exists():
                continue
            shutil.rmtree(state, ignore_errors=True)
            for entry in FAULT_STATE[point][0]:
                (state / entry).mkdir(parents=True)
            entries = ",".join(sorted(item.name for item in state.iterdir()))
            fault_hit(self.private, point).write_text(
                f"pid={self.pid}\nstore=group\nstate={entries}\n", encoding="utf-8"
            )
            marker.unlink()
            self.faults.append(point)
            if point != "forced-write-failure":
                self.pid = None  # the keyboard exits at the fault
                return
            attempts = read_failure(failure)["attempts"] + 1 if failure.is_file() else 1
            retry_at = now + timedelta(seconds=backoff_delay_seconds(attempts))
            failure.parent.mkdir(parents=True, exist_ok=True)
            failure.write_text(
                json.dumps({"attempts": attempts, "retryAt": swift_date(retry_at)}),
                encoding="utf-8",
            )
            return
        shutil.rmtree(state, ignore_errors=True)
        rows = sorted(self.deletions(self.private) | self.deletions(self.group))
        (self.group / BLACKLIST_FILE).write_text(
            "".join(f"code\t{word}\n" for word in rows), encoding="utf-8"
        )
        failure.unlink(missing_ok=True)


def load_scenario(
    monkeypatch: pytest.MonkeyPatch, keyboard: FakeKeyboard
) -> ModuleType:
    """Import the scenario with `tinypy.*` (Appium, selenium, simctl) replaced by fakes."""

    def tap_points(driver, points, *, hold, gap, single) -> None:
        letters = "".join(chr(x) for x, _ in points)
        keyboard.typed.update(letters)
        keyboard.composition += letters

    def clear_composition(driver, *expected) -> None:
        keyboard.composition = ""

    def candidate(driver, word: str) -> str | None:
        return word if word in keyboard.candidates() else None

    def until(check, message: str = ""):
        result = check(keyboard)
        assert result, message
        return result

    def open_delete_menu(driver, find, restore, word: str) -> str:
        assert find() == word
        return word

    def teach(driver, centers, pinyin: str, target: str) -> dict:
        assert set(pinyin) <= set(centers), (pinyin, sorted(centers))
        keyboard.taught[pinyin] = target
        return {"pinyin": pinyin, "target": target}

    def set_access(driver, on: bool) -> None:
        keyboard.full_access = on

    def expect_hidden(driver, word: str) -> None:
        assert word in keyboard.dictionary[keyboard.composition]
        assert word not in keyboard.candidates(), word

    typing = SimpleNamespace(
        artifacts=None,
        session=None,
        KEY_PREFIX="TinyPYKey-",
        TAP_PROFILES=(("single", 0.0, 0.0, True),),
        enable_keyboard=lambda driver: None,
        element=lambda driver, name: name,
        center=lambda element: (ord(element[-1]), 0),
        tap_points=tap_points,
        clear_composition=clear_composition,
        candidates=lambda driver: [
            SimpleNamespace(get_attribute=lambda _name, word=word: word)
            for word in keyboard.candidates()
        ],
        candidate=candidate,
        is_composing=lambda driver: bool(keyboard.composition),
        wait=lambda driver, seconds=None: SimpleNamespace(until=until),
        open_delete_menu=open_delete_menu,
        tap=keyboard.delete,
        open_editor=lambda driver, simulator: keyboard.open_editor(),
        calibrate_keyboard=lambda driver: None,
    )
    package = ModuleType("tinypy")
    package.__path__ = []
    modules = {
        "test_typing": typing,
        "test_full_access": SimpleNamespace(
            set_full_access=set_access,
            teach_and_require_rank=teach,
            expect_hidden=expect_hidden,
        ),
        "simulator": SimpleNamespace(Simulator=object, simctl=None),
        "retries": SimpleNamespace(retry_call=lambda action, *_, **__: action()),
        "lifecycle_helpers": lifecycle_helpers,
        "migration_faults": migration_faults,
    }
    monkeypatch.setitem(sys.modules, "tinypy", package)
    for name, module in modules.items():
        setattr(package, name, module)
        monkeypatch.setitem(sys.modules, f"tinypy.{name}", module)
    spec = importlib.util.spec_from_file_location("migration_scenario", SCENARIO)
    scenario = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scenario)

    def kill_keyboard(simulator, pid: int) -> None:
        assert pid == keyboard.pid
        keyboard.pid = None

    # The real ones signal a process and ask simctl for the containers.
    monkeypatch.setattr(scenario, "kill_keyboard", kill_keyboard)
    monkeypatch.setattr(scenario, "pid_alive", lambda pid: pid == keyboard.pid)
    monkeypatch.setattr(scenario, "private_rime", lambda simulator: keyboard.private)
    monkeypatch.setattr(scenario, "group_rime", lambda simulator: keyboard.group)
    for pinyin, word in scenario.LEARNED:
        keyboard.dictionary[pinyin] = [f"{pinyin}1", f"{pinyin}2", word]
    for pinyin, word in (*scenario.DELETED.values(), scenario.RETRY_DELETED):
        keyboard.dictionary[pinyin] = [word, f"{pinyin}2"]
    return scenario


def run_part(
    value: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ModuleType, FakeKeyboard, Path]:
    if value is None:
        monkeypatch.delenv(PART_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(PART_VARIABLE, value)
    keyboard = FakeKeyboard(tmp_path / "device")
    scenario = load_scenario(monkeypatch, keyboard)
    simulator = SimpleNamespace(
        udid="UDID", runtime="iOS 27.1", keyboard_pid=keyboard.keyboard_pid
    )
    folder = tmp_path / "artifact" / "run-1"
    folder.mkdir(parents=True)
    scenario.test_migration_faults((simulator, keyboard), folder)
    return scenario, keyboard, folder


@pytest.mark.parametrize("value", ["a", "b", "c", "all", None])
def test_each_part_runs_its_own_steps_to_part_complete(
    value: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scenario, keyboard, folder = run_part(value, tmp_path, monkeypatch)
    part = migration_part(value)
    records = json.loads((folder / "migration-faults.json").read_text(encoding="utf-8"))
    environment, *steps, complete = records["assertions"]
    assert environment == {
        "name": "environment",
        "simulator_udid": "UDID",
        "runtime": "iOS 27.1",
        "part": part.name,
    }
    assert [step["name"] for step in steps] == list(part.steps)
    assert all(step["passed"] is True for step in (*steps, complete))

    deleted = [scenario.DELETED[point] for point in part.fault_points]
    if part.tail_steps:
        deleted.append(scenario.RETRY_DELETED)
    assert complete["name"] == PART_COMPLETE
    assert complete["detail"] == {
        "part": part.name,
        "fault_points": list(part.fault_points),
        "steps": list(part.steps),
        "learned": [word for _, word in scenario.LEARNED],
        "deleted": [word for _, word in deleted],
    }
    # The keyboard met this part's faults and no other; the tail fails the write thrice.
    assert keyboard.faults == [
        *part.fault_points,
        *(["forced-write-failure"] * 3 if part.tail_steps else []),
    ]
    assert keyboard.backed_off == (1 if part.tail_steps else 0)
    # Only this part's phrases were typed and deleted, and both stores hide all of them.
    words = {word for _, word in deleted}
    assert (
        keyboard.deletions(keyboard.private)
        == keyboard.deletions(keyboard.group)
        == words
    )
    assert keyboard.typed == {
        c for pinyin, _ in (*scenario.LEARNED, *deleted) for c in pinyin
    }
    # Each recovery checked every phrase the part had deleted up to then, in both stores.
    recoveries = [step for step in steps if "recovered" in step["detail"]]
    assert len(recoveries) == len(part.fault_points) + bool(part.tail_steps)
    for count, step in enumerate(recoveries[: len(part.fault_points)], start=1):
        recovered = step["detail"]["recovered"]
        assert recovered["blacklist_files"]["words"] == [
            word for _, word in deleted[:count]
        ]
        assert recovered["private"]["hidden"]["word"] == deleted[count - 1][1]
        assert recovered["group"]["hidden"]["word"] == deleted[count - 1][1]
        assert (
            len(recovered["private"]["ranks"]) == len(recovered["group"]["ranks"]) == 2
        )
    if part.tail_steps:
        last = recoveries[-1]["detail"]["recovered"]
        assert last["blacklist_files"]["words"] == [word for _, word in deleted]
        assert last["group"]["hidden"]["word"] == scenario.RETRY_DELETED[1]
        failures = [step["detail"]["failure"]["attempts"] for step in steps[-5:-2]]
        assert failures == [1, 2, 3]
    assert (
        scenario.require_clean(keyboard.private, keyboard.group)["failure_markers"]
        == []
    )

    # The release gate takes this evidence for the part that wrote it and for no other.
    artifact = folder.parent
    run = {"attempt": 1, "infrastructure_retry": False}
    (artifact / "memory.json").write_text(json.dumps({"runs": [run]}), encoding="utf-8")
    accepted = [
        name
        for name in release_inputs.MIGRATION_PARTS
        if release_inputs.migration_part_complete(artifact, name)
    ]
    assert accepted == ([] if part.name == "all" else [part.name])


@pytest.mark.parametrize("value", ["", "d", "A", "a,b"])
def test_unknown_part_stops_the_scenario_before_it_touches_the_keyboard(
    value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PART_VARIABLE, value)
    keyboard = FakeKeyboard(tmp_path / "device")
    scenario = load_scenario(monkeypatch, keyboard)
    simulator = SimpleNamespace(udid="UDID", runtime="iOS 27.1")
    with pytest.raises(ValueError, match="unknown migration part"):
        scenario.test_migration_faults((simulator, keyboard), tmp_path)
    assert keyboard.pid is None and not keyboard.typed
    assert not (tmp_path / "migration-faults.json").exists()


def test_a_step_the_part_does_not_plan_fails_the_scenario(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`part-complete` is written only when the records are exactly the part's steps."""
    monkeypatch.setattr(
        migration_faults, "TAIL_STEPS", migration_faults.TAIL_STEPS[:-1]
    )
    with pytest.raises(AssertionError, match="forced-failure-later-success"):
        run_part("c", tmp_path, monkeypatch)
    records = json.loads(
        (tmp_path / "artifact/run-1/migration-faults.json").read_text(encoding="utf-8")
    )
    assert records["assertions"][-1]["name"] == "forced-failure-later-success"
