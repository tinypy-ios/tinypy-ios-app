"""Host tests for four harness weaknesses that failed healthy simulator jobs:

1. a memory sample the runner could not take (`KeyError: 'pid'` after typing had passed),
2. plain letters left in the editor when the first letter of a word was lost,
3. `simctl ui <udid> appearance` printing nothing once,
4. `npm install --global appium` running into EIDLETIMEOUT.
"""

import json
import re
import subprocess
from pathlib import Path

import pytest
from test_r9_checked_typing import Editor, type_checked_for

from appium.tinypy import retries, run_ci, setup_ci, simulator

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "appium" / "tinypy"
WORKFLOW = ROOT / ".github" / "workflows" / "e2e.yml"
APPLE = "苹果"
BUDGET = 60 * 1024**2
PHASES = ("cold", "start", "end", "ordinary_end")
AFTER_300 = ("end", "ordinary_end")
NO_FOOTPRINT = "Cannot measure footprint of PID 4242; see start-memory.txt"


@pytest.fixture(autouse=True)
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    lines: list[str] = []
    monkeypatch.setattr(retries, "_state", {"folder": None, "emit": None})
    retries.start(tmp_path, lines.append)
    return lines


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(simulator.time, "sleep", slept.append)
    return slept


def saved(folder: Path) -> list[dict]:
    entries = json.loads((folder / retries.RETRIES_FILE).read_text(encoding="utf-8"))
    return [{name: entry[name] for name in entry if name != "at"} for entry in entries]


def sample(mib: float = 40, pid: int = 4242) -> dict:
    return {
        "pid": pid,
        "command": ["/usr/bin/vmmap", "-summary", str(pid)],
        "reported": f"{mib} M",
        "physical_footprint_bytes": round(mib * 1024**2),
        "physical_footprint_mib": mib,
    }


class Sampler:
    """`Simulator.memory` on a runner whose tools fail on the takes listed in `fails`."""

    def __init__(self, *fails: BaseException | dict) -> None:
        self.fails = list(fails)
        self.takes = 0

    def __call__(self) -> dict:
        self.takes += 1
        if not self.fails:
            return sample()
        failure = self.fails.pop(0)
        if isinstance(failure, BaseException):
            raise failure
        return failure


# 1. Memory samples


def test_a_clean_sample_is_taken_once(sleeps: list[float], tmp_path: Path) -> None:
    take = Sampler()

    assert simulator.memory_sample(take, "cold") == sample()

    assert take.takes == 1
    assert sleeps == []
    assert saved(tmp_path) == []


@pytest.mark.parametrize(
    "failure",
    [
        AssertionError(NO_FOOTPRINT),
        FileNotFoundError("footprint: No such file or directory"),
        subprocess.CalledProcessError(1, ["ps", "axww"]),
        {"error": "no footprint line"},
        {"pid": 4242, "reported": ""},
    ],
)
def test_a_failed_sample_is_taken_once_more_after_two_seconds(
    failure: BaseException | dict, sleeps: list[float], log: list[str], tmp_path: Path
) -> None:
    take = Sampler(failure)

    assert simulator.memory_sample(take, "start") == sample()

    assert take.takes == 2
    assert sleeps == [2]
    (entry,) = saved(tmp_path)
    assert (entry["what"], entry["attempt"], entry["max_attempts"]) == (
        "memory sample start",
        1,
        2,
    )
    assert entry["reason"]
    assert len(log) == 1 and log[0].startswith("RETRY ")


def test_a_sample_that_fails_twice_becomes_an_error_entry(
    sleeps: list[float], tmp_path: Path
) -> None:
    take = Sampler(AssertionError(NO_FOOTPRINT), AssertionError(NO_FOOTPRINT))

    result = simulator.memory_sample(take, "start")

    assert result == {"error": f"AssertionError: {NO_FOOTPRINT}"}
    assert take.takes == 2
    assert sleeps == [2]
    assert [entry["attempt"] for entry in saved(tmp_path)] == [1]


def test_the_scenario_goes_on_without_the_start_sample(
    sleeps: list[float], tmp_path: Path
) -> None:
    """The job of this round: every typing assertion passed, `start` had no sample."""
    failing = Sampler(AssertionError(NO_FOOTPRINT), AssertionError(NO_FOOTPRINT))
    memory = {
        "budget_bytes": BUDGET,
        "cold": sample(31),
        "start": simulator.memory_sample(failing, "start"),
        "end": sample(44),
    }

    simulator.expect_one_process(memory, ("cold", "start", "end"))
    memory["ordinary_end"] = sample(45, pid=5151)
    simulator.expect_within_budget(memory, PHASES, BUDGET, AFTER_300)

    assert memory["skipped"] == [
        "restart check, start: no sample",
        "budget check, start: no sample",
    ]
    assert json.loads(json.dumps(memory))["start"] == {
        "error": f"AssertionError: {NO_FOOTPRINT}"
    }


def test_complete_samples_skip_nothing() -> None:
    memory = {phase: sample(40) for phase in PHASES}

    simulator.expect_one_process(memory, ("cold", "start", "end"))
    simulator.expect_within_budget(memory, PHASES, BUDGET, AFTER_300)

    assert "skipped" not in memory


def test_a_restarted_keyboard_still_fails_when_a_sample_is_missing() -> None:
    memory = {"cold": sample(pid=1), "start": {"error": "x"}, "end": sample(pid=2)}

    with pytest.raises(AssertionError, match="Keyboard extension restarted"):
        simulator.expect_one_process(memory, ("cold", "start", "end"))

    assert memory["skipped"] == ["restart check, start: no sample"]


@pytest.mark.parametrize("over", PHASES)
def test_a_sample_over_budget_fails_even_when_another_is_missing(over: str) -> None:
    missing = "cold" if over == "start" else "start"
    memory = {phase: sample(40) for phase in PHASES}
    memory[over] = sample(60.01)
    memory[missing] = {"error": NO_FOOTPRINT}

    with pytest.raises(AssertionError) as failure:
        simulator.expect_within_budget(memory, PHASES, BUDGET, AFTER_300)

    assert f"{over}: 60.01 MiB exceeds the 60 MiB budget" in str(failure.value)
    assert memory["skipped"] == [f"budget check, {missing}: no sample"]


def test_a_sample_exactly_at_the_budget_passes() -> None:
    memory = {phase: sample(60) for phase in PHASES}

    simulator.expect_within_budget(memory, PHASES, BUDGET, AFTER_300)


def test_one_sample_after_300_hanzi_is_enough_and_none_is_not() -> None:
    memory = {phase: sample(40) for phase in PHASES}
    memory["end"] = {"error": NO_FOOTPRINT}

    simulator.expect_within_budget(memory, PHASES, BUDGET, AFTER_300)

    assert memory["skipped"] == ["budget check, end: no sample"]
    memory["ordinary_end"] = {"error": "vmmap timed out"}
    with pytest.raises(AssertionError, match="No memory sample for any of") as failure:
        simulator.expect_within_budget(memory, PHASES, BUDGET, AFTER_300)
    assert NO_FOOTPRINT in str(failure.value)
    assert "vmmap timed out" in str(failure.value)


def test_a_phase_that_was_never_sampled_fails() -> None:
    memory = {phase: sample(40) for phase in PHASES if phase != "ordinary_end"}

    with pytest.raises(AssertionError, match="ordinary_end: memory was never sampled"):
        simulator.expect_within_budget(memory, PHASES, BUDGET, AFTER_300)


def test_the_typing_scenario_reads_no_sample_by_key() -> None:
    source = (E2E / "test_typing.py").read_text(encoding="utf-8")
    scenario = source[source.index("\ndef test_typing(") :]

    assert '["pid"]' not in scenario
    assert '["physical_footprint' not in scenario
    assert "simulator.memory(" in scenario
    # Every sample goes through the one helper that retries and records.
    assert scenario.count("simulator.memory(") == 1
    assert scenario.count("memory_sample(") == 1
    for phase in PHASES:
        assert f'measure("{phase}")' in scenario, phase
    assert 'expect_one_process(memory, ("cold", "start", "end"))' in scenario
    check = scenario[scenario.index("expect_within_budget(") :]
    assert '("cold", "start", "end", "ordinary_end")' in check
    assert "FOOTPRINT_BUDGET" in check
    assert 'required=("end", "ordinary_end")' in check
    # The notes reach memory.json even when a check fails.
    assert scenario.count("    finally:\n        save_memory()") == 2


# 2. Checked typing


def test_stray_letters_are_deleted_and_the_word_is_typed_once_more(
    log: list[str], tmp_path: Path
) -> None:
    """The n of nihao was lost; `ihao` then stood in the field with nothing composing."""
    editor = Editor(APPLE, typed_as=("commit:ihao",))

    type_checked_for(editor)("nihao", APPLE)

    assert editor.attempts == ["nihao", "nihao"]
    assert editor.backspaces == len("ihao")
    assert editor.committed == APPLE
    assert editor.value() == f"{APPLE}niha o"
    assert saved(tmp_path) == [
        {
            "what": "type nihao",
            "attempt": 1,
            "max_attempts": 2,
            "reason": f"field shows '{APPLE}ihao'",
        }
    ]
    assert len(log) == 1


@pytest.mark.parametrize(
    ("committed", "stray"),
    [("", "ihao"), (APPLE, "i'h ao"), (APPLE, "IHAO"), ("abc", "x" * 16)],
)
def test_letters_apostrophes_and_spaces_count_as_stray(
    committed: str, stray: str
) -> None:
    editor = Editor(committed, typed_as=(f"commit:{stray}",))

    type_checked_for(editor)("nihao", committed)

    assert editor.backspaces == len(stray)
    assert editor.committed == committed
    assert editor.attempts == ["nihao", "nihao"]


@pytest.mark.parametrize("tail", ["ihao9", "i，hao", "好", "x" * 17, "i\nhao"])
def test_any_other_tail_is_left_alone_and_fails(tail: str, tmp_path: Path) -> None:
    editor = Editor(APPLE, typed_as=(f"commit:{tail}",))

    with pytest.raises(AssertionError, match="it held before typing"):
        type_checked_for(editor)("nihao", APPLE)

    assert editor.backspaces == 0
    assert editor.committed == APPLE + tail
    assert editor.attempts == ["nihao"]
    assert len(saved(tmp_path)) == 1


def test_nothing_is_deleted_when_the_field_does_not_start_with_the_text() -> None:
    editor = Editor("梨", typed_as=("commit:ihao",))

    with pytest.raises(AssertionError, match="it held before typing"):
        type_checked_for(editor)("nihao", APPLE)

    assert editor.backspaces == 0
    assert editor.committed == "梨ihao"


def test_a_second_miss_after_the_stray_letters_still_fails(tmp_path: Path) -> None:
    editor = Editor(APPLE, typed_as=("commit:ihao", "niha"))

    with pytest.raises(AssertionError, match="typed twice and the field still shows"):
        type_checked_for(editor)("nihao", APPLE)

    assert editor.attempts == ["nihao", "nihao"]
    assert editor.committed == APPLE
    assert len(saved(tmp_path)) == 1


def test_a_backspace_that_deletes_nothing_stops_after_twenty_presses() -> None:
    class Stuck(Editor):
        def backspace(self) -> None:
            self.backspaces += 1

    editor = Stuck(APPLE, typed_as=("commit:ihao",))

    with pytest.raises(AssertionError, match="it held before typing"):
        type_checked_for(editor)("nihao", APPLE)

    assert editor.backspaces == 20
    assert editor.attempts == ["nihao"]


def test_a_doubled_backspace_stops_at_the_first_committed_character() -> None:
    class Doubled(Editor):
        def backspace(self) -> None:
            self.backspaces += 1
            self.committed = self.committed[:-2]

    editor = Doubled(APPLE, typed_as=("commit:iha",))

    with pytest.raises(AssertionError, match="it held before typing"):
        type_checked_for(editor)("nihao", APPLE)

    # `iha` -> `i` -> one committed character gone: the field no longer starts with
    # the text, so no further key is pressed.
    assert editor.backspaces == 2
    assert editor.committed == APPLE[:1]


# 3. Appearance


class Appearance:
    """`simctl ui <udid> appearance`: prints `reads` in turn, then the last of them."""

    def __init__(self, *reads: str | BaseException, sets: tuple = ()) -> None:
        self.reads = list(reads)
        self.set_failures = list(sets)
        self.set_calls: list[str] = []
        self.read_calls = 0

    def __call__(self, *arguments: str, timeout: int = 60) -> str:
        assert arguments[:3] == ("ui", "UDID", "appearance"), arguments
        assert timeout == 30
        if len(arguments) == 4:
            self.set_calls.append(arguments[3])
            if self.set_failures:
                raise self.set_failures.pop(0)
            return ""
        self.read_calls += 1
        printed = self.reads.pop(0) if len(self.reads) > 1 else self.reads[0]
        if isinstance(printed, BaseException):
            raise printed
        return printed


@pytest.mark.parametrize("printed", ["light", "Light", "Appearance: light."])
def test_an_appearance_read_back_at_once_records_nothing(
    printed: str, monkeypatch: pytest.MonkeyPatch, sleeps: list[float], tmp_path: Path
) -> None:
    simctl = Appearance(printed)
    monkeypatch.setattr(simulator, "simctl", simctl)

    assert simulator.set_appearance("UDID", "light") == printed

    assert (simctl.set_calls, simctl.read_calls) == (["light"], 1)
    assert sleeps == []
    assert saved(tmp_path) == []


@pytest.mark.parametrize(
    "first",
    ["", "dark", RuntimeError("simctl ui"), subprocess.TimeoutExpired("simctl", 30)],
)
def test_an_empty_or_wrong_first_read_is_read_again_and_recorded(
    first: str | BaseException,
    monkeypatch: pytest.MonkeyPatch,
    sleeps: list[float],
    log: list[str],
    tmp_path: Path,
) -> None:
    simctl = Appearance(first, "light")
    monkeypatch.setattr(simulator, "simctl", simctl)

    assert simulator.set_appearance("UDID", "light") == "light"

    assert (simctl.set_calls, simctl.read_calls) == (["light"], 2)
    assert sleeps == [2]
    shown = first if isinstance(first, str) else ""
    assert saved(tmp_path) == [
        {
            "what": "simctl ui appearance light",
            "attempt": 1,
            "max_attempts": 10,
            "reason": f"read {shown!r}, not 'light'",
        }
    ]
    assert len(log) == 1 and log[0].startswith("RETRY ")


def test_five_wrong_reads_set_the_appearance_once_more(
    monkeypatch: pytest.MonkeyPatch, sleeps: list[float], tmp_path: Path
) -> None:
    simctl = Appearance("", "", "light", "light", "light", "dark")
    monkeypatch.setattr(simulator, "simctl", simctl)

    assert simulator.set_appearance("UDID", "dark") == "dark"

    assert (simctl.set_calls, simctl.read_calls) == (["dark", "dark"], 6)
    assert sleeps == [2] * 5
    assert len(saved(tmp_path)) == 1


def test_an_appearance_that_never_matches_fails_as_before(
    monkeypatch: pytest.MonkeyPatch, sleeps: list[float], tmp_path: Path
) -> None:
    simctl = Appearance("")
    monkeypatch.setattr(simulator, "simctl", simctl)

    with pytest.raises(AssertionError) as failure:
        simulator.set_appearance("UDID", "light")

    assert str(failure.value) == "Simulator did not enter light appearance: ''"
    assert (simctl.set_calls, simctl.read_calls) == (["light", "light"], 10)
    assert sleeps == [2] * 10
    assert len(saved(tmp_path)) == 1


def test_a_hanging_switch_is_repeated_as_before(
    monkeypatch: pytest.MonkeyPatch, sleeps: list[float], tmp_path: Path
) -> None:
    hang = subprocess.TimeoutExpired("simctl", 30)
    simctl = Appearance("dark", sets=(hang, RuntimeError("simctl ui")))
    monkeypatch.setattr(simulator, "simctl", simctl)

    assert simulator.set_appearance("UDID", "dark") == "dark"

    assert (simctl.set_calls, simctl.read_calls) == (["dark"] * 3, 1)
    assert sleeps == [5, 5]
    assert saved(tmp_path) == []


def test_the_screen_scenario_switches_through_the_helper() -> None:
    source = (E2E / "test_screens.py").read_text(encoding="utf-8")
    scenario = source[source.index("\ndef test_screens(") :]

    assert "set_appearance(simulator.udid, appearance)" in scenario
    assert '"appearance"' not in scenario
    assert "did not enter" not in source


# 4. npm install


def jobs() -> dict[str, str]:
    text = WORKFLOW.read_text(encoding="utf-8").replace("\r\n", "\n")
    body = text[text.index("\njobs:\n") + len("\njobs:\n") :]
    parts = re.split(r"^  ([\w-]+):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_every_job_that_installs_appium_retries_the_install() -> None:
    found = jobs()
    assert list(found) == [
        "simulator",
        "lifecycle",
        "migration",
        "screens",
        "screens-overview",
    ]
    installing = [name for name, job in found.items() if "npm install" in job]
    assert installing == ["simulator", "lifecycle", "migration", "screens"]
    # Every job that runs a scenario starts Appium, so it has the step.
    assert installing == [
        name
        for name, job in found.items()
        if "tinypy/run_ci.py" in job or "tinypy/screen_device.py" in job
    ]

    steps = set()
    for name in installing:
        job = found[name]
        assert job.count("npm install") == 1, name
        start = job.index("      - name: Install Appium and the XCUITest driver\n")
        step = job[start : job.index("\n\n", start)]
        lines = [line.strip() for line in step.splitlines()]
        assert lines[1] == "run: |", name
        assert not any(line.startswith(("shell:", "env:")) for line in lines), name
        loop = lines[lines.index("for attempt in 1 2 3; do") : lines.index("done") + 1]
        assert (
            "npm install --global appium && appium driver install xcuitest && break"
            in loop
        ), name
        assert 'if [ "$attempt" -eq 3 ]; then' in loop, name
        assert "exit 1" in loop, name
        assert loop[-2] == "sleep 20", name
        assert any(line.startswith('echo "RETRY {') for line in loop), name
        # The Python packages are installed once, after the loop.
        assert lines[-1] == "python -m pip install -r appium/requirements.txt", name
        steps.add(step)
    assert len(steps) == 1


def test_every_simulator_job_prebuilds_wda_once_before_appium() -> None:
    for name, job in jobs().items():
        build = "python appium/tinypy/setup_ci.py build"
        if name == "screens-overview":
            assert build not in job
            continue
        assert job.count(build) == 1
        assert (
            job.index("appium driver install xcuitest")
            < job.index("python appium/tinypy/setup_ci.py restart")
            < job.index("Build WebDriverAgent for the iOS Simulator")
            < job.index(build)
            < job.index("python appium/tinypy/", job.index(build) + len(build))
        )
    boot = (E2E / "simulator.py").read_text(encoding="utf-8")
    assert boot.index("wait_for_boot(udid)") < boot.index("yield Simulator(")
    typing = (E2E / "test_typing.py").read_text(encoding="utf-8")
    assert (
        typing.index("boot_simulator(Path(app)")
        < typing.index("appium_server(artifacts)")
        < typing.index('derived_data = os.environ.get("TINYPY_WDA_DERIVED_DATA")')
        < typing.index('set_capability("usePrebuiltWDA", True)')
        < typing.index('set_capability("derivedDataPath", derived_data)')
        < typing.index("webdriver.Remote(")
    )


@pytest.mark.parametrize("nested", [True, False])
def test_wda_build_exports_only_verified_products(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nested: bool
) -> None:
    home = tmp_path / "Appium Home"
    modules = home / "node_modules"
    if nested:
        modules /= "appium-xcuitest-driver/node_modules"
    project = modules / "appium-webdriveragent/WebDriverAgent.xcodeproj"
    project.mkdir(parents=True)
    env = tmp_path / "github-env"
    monkeypatch.setenv("APPIUM_HOME", str(home))
    monkeypatch.setenv("GITHUB_ENV", str(env))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    data = tmp_path / "TinyPY-WDA"

    def build(args, *, check):
        assert check and args[:2] == ["xcodebuild", "build-for-testing"]
        assert args[args.index("-project") + 1] == str(project)
        assert args[args.index("-derivedDataPath") + 1] == str(data)
        assert args[args.index("-destination") + 1] == "generic/platform=iOS Simulator"

    monkeypatch.setattr(subprocess, "run", build)
    with pytest.raises(FileNotFoundError, match="Missing WDA test bundle"):
        setup_ci.build()
    assert not env.exists()
    products = data / "Build/Products/Debug-iphonesimulator"
    (
        products / "WebDriverAgentRunner-Runner.app/PlugIns/WebDriverAgentRunner.xctest"
    ).mkdir(parents=True)
    setup_ci.build()
    assert env.read_text(encoding="utf-8") == f"TINYPY_WDA_DERIVED_DATA={data}\n"


@pytest.mark.parametrize("kind", ["error", "failure"])
def test_wda_recovery_only_after_setup_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TINYPY_E2E_RUNS", "1")
    monkeypatch.setenv("TINYPY_WDA_DERIVED_DATA", str(tmp_path))
    monkeypatch.setattr(run_ci, "unpack", lambda _: tmp_path)
    calls = []

    def run(args, *, check, **kwargs):
        if args[-1] == "restart":
            assert check and Path(args[1]).name == "setup_ci.py"
            calls.append("restart")
            return
        assert "pytest" in args
        issue = "" if calls else f"<{kind}/>"
        calls.append("pytest")
        report = Path(args[-1].removeprefix("--junitxml="))
        report.write_text(f"<testcase>{issue}</testcase>", encoding="utf-8")
        return subprocess.CompletedProcess(args, int(bool(issue)))

    monkeypatch.setattr(subprocess, "run", run)
    assert run_ci.main(tmp_path) == int(kind == "failure")
    assert calls == (["pytest", "restart", "pytest"] if kind == "error" else ["pytest"])


def test_simulator_restart_repeats_stalled_probe(
    monkeypatch: pytest.MonkeyPatch, sleeps
) -> None:
    calls = []

    def probe(args, **kwargs):
        calls.append(args[0])
        if args[0] == "xcrun":
            assert args[1:] == ["simctl", "list", "devices", "available", "-j"]
            assert kwargs["timeout"] == 120
            if len(calls) == 2:
                raise subprocess.TimeoutExpired(args, 120)

    monkeypatch.setattr(subprocess, "run", probe)
    setup_ci.restart()
    assert calls == ["sudo", "xcrun"] * 2
    assert sleeps == [5, 5]
