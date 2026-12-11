import json
import time
from dataclasses import replace
from pathlib import Path

from appium.webdriver.webdriver import WebDriver
from PIL import Image

from tinypy.simulator import Simulator, simctl

# The XCUITest driver targets W3C input and screenshots at currentDisplayId.
# CoreSimulator exposes these same two integrated panels as display 1 and 3.
DUO_DISPLAYS = {"cover": (0, (1398, 2034)), "inner": (180, (2007, 2853))}


def select_duo_display(
    simulator: Simulator, driver: WebDriver, artifacts: Path, panel: str
) -> Simulator:
    angle, native_size = DUO_DISPLAYS[panel]
    evidence = {
        "panel": panel,
        "requested_angle": angle,
        "expected_pixels": native_size,
    }
    try:
        (artifacts / "duo-screens.txt").write_text(
            simctl("io", simulator.udid, "enumerate") + "\n", encoding="utf-8"
        )
        if abs(driver.execute_script("mobile: getSimulatedHingeAngle") - angle) > 1:
            driver.execute_script("mobile: setSimulatedHingeAngle", {"angle": angle})
        evidence["observed_angle"] = driver.execute_script(
            "mobile: getSimulatedHingeAngle"
        )
        assert abs(evidence["observed_angle"] - angle) <= 1, evidence
        displays = evidence["displays"] = driver.execute_script("mobile: listDisplays")
        matches = [
            item["id"]
            for item in displays
            if all(
                abs(reported - expected) <= 1
                for reported, expected in zip(
                    sorted(
                        (
                            item["metrics"]["widthPixels"],
                            item["metrics"]["heightPixels"],
                        )
                    ),
                    native_size,
                    strict=True,
                )
            )
        ]
        assert len(matches) == 1, f"Missing unique {panel} display: {displays}"
        display_id = evidence["display_id"] = matches[0]
        driver.update_settings({"currentDisplayId": display_id})
        assert driver.get_settings()["currentDisplayId"] == display_id
        simulator = replace(simulator, display_id=display_id)

        # Hinge readback is immediate, but SpringBoard can take a few seconds to move.
        shot = artifacts / f"duo-{panel}-native.png"
        deadline = time.monotonic() + 15
        while True:
            simulator.capture_display(shot)
            with Image.open(shot) as image:
                evidence["native_pixels"] = image.size
                evidence["native_brightness"] = image.convert("L").getextrema()
            if evidence["native_brightness"][1] > 32:
                break
            assert time.monotonic() < deadline, f"The {panel} display stayed black"
            time.sleep(0.5)
        assert sorted(evidence["native_pixels"]) == list(native_size), evidence
        return simulator
    finally:
        (artifacts / "duo-display.json").write_text(
            json.dumps(evidence, indent=2) + "\n", encoding="utf-8"
        )
