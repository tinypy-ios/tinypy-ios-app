"""Host tests for attempt-deduplicated screen overview composition (T6)."""

from pathlib import Path

from PIL import Image

from appium.tinypy import compose_sheets


def touch_capture(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (16, 16), (255, 255, 255)).save(folder / "tinypy-idle.png")


def test_capture_folders_picks_latest_attempt_per_screen_role(tmp_path: Path) -> None:
    # largest succeeded on attempt 1; smallest failed attempt 1 and succeeded on attempt 6.
    touch_capture(tmp_path / "tinypy-screens-largest-attempt-1/run-1/iPhone 18 Pro Max/light")
    touch_capture(tmp_path / "tinypy-screens-smallest-attempt-1/run-1/iPhone 17e/light")
    touch_capture(tmp_path / "tinypy-screens-smallest-attempt-6/run-1/iPhone 17e/light")

    folders = compose_sheets.capture_folders(tmp_path)

    assert [folder.relative_to(tmp_path).as_posix() for folder in folders] == [
        "tinypy-screens-smallest-attempt-6/run-1/iPhone 17e/light",
        "tinypy-screens-largest-attempt-1/run-1/iPhone 18 Pro Max/light",
    ]


def test_capture_folders_keeps_single_job_layout_without_attempt_dirs(tmp_path: Path) -> None:
    touch_capture(tmp_path / "run-1/iPhone 17/light")
    touch_capture(tmp_path / "run-1/iPhone 17/dark")

    folders = compose_sheets.capture_folders(tmp_path)

    assert [folder.relative_to(tmp_path).as_posix() for folder in folders] == [
        "run-1/iPhone 17/light",
        "run-1/iPhone 17/dark",
    ]
