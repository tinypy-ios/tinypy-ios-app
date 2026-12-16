"""Host tests for T8: CandidateBar layout-loop fix, freeze diagnostics, and expand stress."""

from __future__ import annotations

import json
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "appium" / "tinypy"
CANDIDATE_BAR = ROOT / "uipanel" / "CandidateBar.swift"

if str(ROOT / "appium") not in sys.path:
    sys.path.insert(0, str(ROOT / "appium"))

from test_d1_candidate_action import body

from tinypy import expand_stress, freeze_diagnostics

# --- 1. CandidateBar.swift layout-feedback elimination (fails before fix, passes after) ---


def test_expanded_grid_and_compact_strip_do_not_share_a_preference_key() -> None:
    source = CANDIDATE_BAR.read_text(encoding="utf-8")
    strip = body(source, "private func compactStrip(")
    grid = body(source, "private func expandedGrid(")

    assert "struct CandidateViewport:" not in source
    assert "CandidateViewport.self" not in source
    assert "CandidateStripViewport.self" in strip
    assert "CandidateStripViewport.self" not in grid


def test_expanded_grid_uses_quantized_scroll_geometry_without_raw_cgrect_state() -> (
    None
):
    source = CANDIDATE_BAR.read_text(encoding="utf-8")
    grid = body(source, "private func expandedGrid(")

    assert "@State private var gridContent = CGRect.zero" not in source
    assert "@State private var gridMetrics = GridScrollMetrics.zero" in source
    assert "if #available(iOS 18.0, *)" in grid
    assert ".onScrollGeometryChange(for: GridScrollMetrics.self)" in grid
    assert "roundedScrollPoints(" in grid
    assert "CandidateGridViewport.self" in grid
    assert "if next != gridMetrics {" in source


def test_compact_strip_skips_geometry_preference_while_expanded_and_guards_state() -> (
    None
):
    source = CANDIDATE_BAR.read_text(encoding="utf-8")
    strip = body(source, "private func compactStrip(")

    assert "if !expanded {" in strip
    assert "if next != partialCells {" in strip


def test_expand_button_logs_latency_and_resets_grid_metrics() -> None:
    source = CANDIDATE_BAR.read_text(encoding="utf-8")
    bar_body = body(source, "var body: some View")

    assert 'logLatency(\n                "candidates_expand_toggled"' in bar_body or (
        'logLatency("candidates_expand_toggled"' in bar_body
    )
    assert "gridMetrics = .zero" in bar_body


def test_candidate_bar_swift_stays_within_100_columns() -> None:
    lines = CANDIDATE_BAR.read_text(encoding="utf-8").splitlines()
    too_long = [
        (i + 1, len(line), line) for i, line in enumerate(lines) if len(line) > 100
    ]
    assert not too_long, f"Lines over 100 columns in CandidateBar.swift: {too_long[:5]}"


# --- 2. Freeze diagnostics (`sample <Rime pid> 5` + `ps`) ---


def test_capture_freeze_diagnostics_saves_ps_and_sample_5s(tmp_path: Path) -> None:
    ext_path = Path(
        "/Users/runner/Library/Developer/CoreSimulator/Devices/UDID/data/Containers/"
        "Bundle/Application/APP/Fcitx5.app/PlugIns/Rime.appex/Rime"
    )
    sim = SimpleNamespace(extension_path=ext_path)
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["ps", "axww"]:
            stdout = (
                "  100 /sbin/launchd\n"
                f"27523 {ext_path}\n"
                "26855 /Applications/Fcitx5.app/Fcitx5\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
        if cmd[:2] == ["ps", "-p"]:
            stdout = (
                "  PID  PPID STAT  %CPU %MEM      TIME     ELAPSED COMMAND\n"
                f"27523     1 S      0.0  0.3   0:04.21       22:49 {ext_path}\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
        if Path(cmd[0]).name == "sample":
            out_file = Path(cmd[cmd.index("-file") + 1])
            out_file.write_text(
                "Sampling process 27523 for 5 seconds\nCall graph:\n", encoding="utf-8"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected command: {cmd}")

    summary = freeze_diagnostics.capture_freeze_diagnostics(
        sim,
        tmp_path,
        "tinypy-expanded-failed",
        reason="Missing visible accessibility element 'TinyPYNextCandidates'",
        run=fake_run,
        which=lambda name: "/usr/bin/sample" if name == "sample" else None,
    )

    assert summary["pids"] == [27523]
    assert summary["errors"] == []
    assert calls[0] == ["ps", "axww", "-o", "pid=,command="]
    assert calls[1] == ["ps", "-p", "27523", "-o", freeze_diagnostics.PS_COLUMNS]
    assert calls[2][:5] == ["/usr/bin/sample", "27523", "5", "-mayDie", "-file"]

    ps_file = tmp_path / "tinypy-expanded-failed-ps-27523.txt"
    sample_file = tmp_path / "tinypy-expanded-failed-sample-27523.txt"
    json_file = tmp_path / "tinypy-expanded-failed-freeze.json"
    assert ps_file.is_file() and "27523" in ps_file.read_text(encoding="utf-8")
    assert sample_file.is_file() and "Call graph:" in sample_file.read_text(
        encoding="utf-8"
    )
    saved = json.loads(json_file.read_text(encoding="utf-8"))
    assert saved["pids"] == [27523]
    assert saved["sample"][0]["bytes"] > 0


def test_capture_freeze_diagnostics_never_raises_on_tool_or_io_failure(
    tmp_path: Path,
) -> None:
    ext_path = Path("/nonexistent/Rime.appex/Rime")
    sim = SimpleNamespace(extension_path=ext_path)

    # Case 1: ps throws TimeoutExpired
    def timeout_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 10)

    summary = freeze_diagnostics.capture_freeze_diagnostics(
        sim, tmp_path, "timeout-case", run=timeout_run
    )
    assert summary["pids"] == []
    assert summary["errors"]

    # Case 2: PID found, sample binary missing (FileNotFoundError) and ps fails
    def broken_tools(cmd, **kwargs):
        if cmd[:2] == ["ps", "axww"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout=f"4242 {ext_path}\n", stderr=""
            )
        if cmd[:2] == ["ps", "-p"]:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="ps error")
        raise FileNotFoundError("sample not found")

    summary2 = freeze_diagnostics.capture_freeze_diagnostics(
        sim, tmp_path, "missing-sample", run=broken_tools, which=lambda _: None
    )
    assert summary2["pids"] == [4242]
    assert "FileNotFoundError" in summary2["sample"][0]["error"]

    # Case 3: folder is a regular file (unwritable directory)
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    summary3 = freeze_diagnostics.capture_freeze_diagnostics(
        sim, blocker, "bad-dir", run=broken_tools
    )
    assert isinstance(summary3, dict)


def test_freeze_capture_wired_before_recovery_in_e2e_harness() -> None:
    screens = (E2E / "test_screens.py").read_text(encoding="utf-8")
    typing_src = (E2E / "test_typing.py").read_text(encoding="utf-8")
    wave13 = (E2E / "test_wave13_typing.py").read_text(encoding="utf-8")

    # ScreenRun.step captures freeze diagnostics BEFORE self.save() on step failure.
    step_block = screens[
        screens.index("    def step(self, name: str)") : screens.index(
            "    def save_keyboard_lifecycle("
        )
    ]
    step_except = step_block[step_block.index("except STEP_ERRORS") :]
    assert step_except.index("capture_freeze_diagnostics(") < step_except.index(
        "self.save("
    )

    # open_editor captures freeze diagnostics BEFORE tapping Cancel to recover.
    editor_block = typing_src[
        typing_src.index("def open_editor(") : typing_src.index(
            "def pick_tinypy_from_globe_menu("
        )
    ]
    assert editor_block.index("capture_freeze_diagnostics(") < editor_block.index(
        'element(driver, "Cancel"'
    )

    # test_early_key captures freeze diagnostics BEFORE screenshot/recovery.
    early_block = wave13[
        wave13.index("def test_early_key(") : wave13.index("def test_populated_gloss(")
    ]
    assert early_block.index("capture_freeze_diagnostics(") < early_block.index(
        'f"early-key-{trial}-{case}-failed"'
    )


# --- 3. Expand/collapse stress check (40x light + 40x dark, bounded, samples on freeze) ---


def test_expand_stress_completes_40_cycles_in_light_and_dark(tmp_path: Path) -> None:
    now = [0.0]
    pauses: list[float] = []
    appearances_prepared: list[str] = []
    appearances_cleaned: list[str] = []
    taps = 0
    expanded = [False]

    def clock() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        pauses.append(dt)
        now[0] += dt

    def prepare(appearance: str) -> None:
        appearances_prepared.append(appearance)
        expanded[0] = False

    def tap_expand() -> None:
        nonlocal taps
        taps += 1
        now[0] += 0.12
        expanded[0] = not expanded[0]

    def is_expanded() -> bool:
        now[0] += 0.20
        return expanded[0]

    def is_collapsed() -> bool:
        now[0] += 0.18
        return not expanded[0]

    captured: list[str] = []
    result = expand_stress.run_expand_collapse_stress(
        simulator=SimpleNamespace(extension_path=Path("/fake/Rime")),
        driver=object(),
        artifacts=tmp_path,
        prepare_appearance=prepare,
        tap_expand=tap_expand,
        is_expanded=is_expanded,
        is_collapsed=is_collapsed,
        cleanup_appearance=appearances_cleaned.append,
        capture_freeze=lambda *args, **kwargs: captured.append(args[2]) or {},
        idle_guard=lambda _: nullcontext(),
        clock=clock,
        sleep=sleep,
    )

    assert result["frozen"] is False
    assert result["failure"] is None
    assert captured == []
    assert appearances_prepared == ["light", "dark"]
    assert appearances_cleaned == ["light", "dark"]
    assert taps == 40 * 2 * 2
    assert result["appearances"]["light"]["completed_cycles"] == 40
    assert result["appearances"]["dark"]["completed_cycles"] == 40
    assert result["appearances"]["light"]["expand"]["count"] == 40
    assert result["appearances"]["dark"]["collapse"]["count"] == 40
    assert len(pauses) == 160
    assert all(
        p == pytest.approx(expand_stress.EXPAND_STRESS_PAUSE_SECONDS) for p in pauses
    )
    assert (tmp_path / "expand-collapse-stress.json").is_file()


@pytest.mark.parametrize("freeze_phase", ["expand", "collapse"])
def test_expand_stress_fails_on_freeze_and_captures_sample_before_raising(
    tmp_path: Path, freeze_phase: str
) -> None:
    now = [0.0]
    expanded = [False]
    events: list[str] = []
    cycle_counter = [0]

    def clock() -> float:
        return now[0]

    def sleep(dt: float) -> None:
        now[0] += dt

    def tap_expand() -> None:
        if not expanded[0]:
            cycle_counter[0] += 1
        now[0] += 0.1
        # Simulate freeze on cycle 3 in the target phase.
        if cycle_counter[0] == 3 and (
            (freeze_phase == "expand" and not expanded[0])
            or (freeze_phase == "collapse" and expanded[0])
        ):
            return
        expanded[0] = not expanded[0]

    def is_expanded() -> bool:
        if cycle_counter[0] == 3 and freeze_phase == "expand":
            now[0] += 5.15  # XCTest 5.0 s remote AX snapshot timeout
            return False
        now[0] += 0.2
        return expanded[0]

    def is_collapsed() -> bool:
        if cycle_counter[0] == 3 and freeze_phase == "collapse":
            now[0] += 5.15  # XCTest 5.0 s remote AX snapshot timeout
            return False
        now[0] += 0.2
        return not expanded[0]

    def fake_capture(sim, folder, label, *, reason=""):
        events.append(f"capture:{label}")
        return {"pids": [27523], "label": label, "reason": reason}

    with pytest.raises(AssertionError, match="Keyboard unresponsive"):
        expand_stress.run_expand_collapse_stress(
            simulator=SimpleNamespace(extension_path=Path("/fake/Rime")),
            driver=object(),
            artifacts=tmp_path,
            prepare_appearance=lambda _: expanded.__setitem__(0, False),
            tap_expand=tap_expand,
            is_expanded=is_expanded,
            is_collapsed=is_collapsed,
            cleanup_appearance=lambda a: events.append(f"cleanup:{a}"),
            capture_freeze=fake_capture,
            idle_guard=lambda _: nullcontext(),
            clock=clock,
            sleep=sleep,
        )

    assert events == [f"capture:stress-light-cycle-03-{freeze_phase}"]
    saved = json.loads(
        (tmp_path / "expand-collapse-stress.json").read_text(encoding="utf-8")
    )
    assert saved["frozen"] is True
    assert saved["freeze_diagnostics"]["pids"] == [27523]
    assert saved["appearances"]["light"]["completed_cycles"] == 2


def test_stress_job_wires_expand_collapse_stress() -> None:
    stress = (E2E / "test_expand_stress.py").read_text(encoding="utf-8")
    wave13 = (E2E / "test_wave13_typing.py").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "e2e.yml").read_text(encoding="utf-8")

    assert "def test_expand_collapse_stress(" in stress
    assert "def test_expand_collapse_stress(" not in wave13
    assert "expand_stress.run_expand_collapse_stress(" in stress
    assert "set_appearance(simulator.udid, appearance)" in stress
    assert "probe_host=probe_host" in stress
    assert "read_toggle_events=" in stress
    assert "stress" in workflow
    assert "test_expand_stress.py" in workflow
    assert expand_stress.EXPAND_STRESS_CYCLES == 40
    assert expand_stress.EXPAND_STRESS_MIN_CYCLES == 20
    assert expand_stress.EXPAND_STRESS_BUDGET_SECONDS == 720.0
    assert expand_stress.EXPAND_STRESS_APPEARANCES == ("light", "dark")
    assert expand_stress.EXPAND_UNRESPONSIVE_BOUND_SECONDS == 8.0
