"""Record first-page candidate ranking during the typing scenario."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from time import sleep

RANKING_INPUTS = (
    "pingguo",
    "zhongguo",
    "shijian",
    "jintiantianqihenhao",
    "woxiangqumaidongxi",
    "zhegewentihenfuza",
    "mingtianxiawusandiankaihui",
)
GRAMMAR_LOG_TEXT = "TinyPY shared RIME grammar"


def _labels(candidates: Callable[[], list[object]]) -> list[str]:
    return [item.get_attribute("label") or "" for item in candidates()]


def _grammar_evidence(simulator: object) -> tuple[list[str], bool]:
    try:
        output = subprocess.run(
            [
                "xcrun",
                "simctl",
                "spawn",
                simulator.udid,
                "log",
                "show",
                "--info",
                "--style",
                "compact",
                "--predicate",
                f'eventMessage CONTAINS[c] "{GRAMMAR_LOG_TEXT}"',
                "--last",
                "15m",
            ],
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        lines = [
            line.strip()
            for line in output.stdout.splitlines()
            if GRAMMAR_LOG_TEXT in line
        ]
        return lines, any("present=1" in line for line in lines)
    except (OSError, RuntimeError, subprocess.SubprocessError, AttributeError):
        return [], False


def record_ranking(
    driver: object,
    simulator: object,
    artifacts: Path,
    type_pinyin: Callable[[str], None],
    clear_composition: Callable[[str, str], None],
    first_candidate: Callable[[], object],
    candidates: Callable[[], list[object]],
    committed: str,
) -> None:
    """Write ranking.json; failures are recorded and never raised to the job."""
    del driver
    record: dict[str, object] = {
        "inputs": list(RANKING_INPUTS),
        "grammar": {"loaded": False, "evidence": []},
        "results": [],
        "errors": [],
    }
    results = record["results"]
    errors = record["errors"]
    assert isinstance(results, list)
    assert isinstance(errors, list)
    try:
        for pinyin in RANKING_INPUTS:
            try:
                type_pinyin(pinyin)
                first_candidate()
                sleep(0.4)
                results.append({"pinyin": pinyin, "first_page": _labels(candidates)})
            except Exception as error:  # noqa: BLE001
                errors.append(
                    {"pinyin": pinyin, "error": f"{type(error).__name__}: {error}"}
                )
            finally:
                try:
                    clear_composition(committed, pinyin)
                except Exception as error:  # noqa: BLE001
                    errors.append(
                        {
                            "pinyin": pinyin,
                            "clear_error": f"{type(error).__name__}: {error}",
                        }
                    )
        evidence, loaded = _grammar_evidence(simulator)
        record["grammar"] = {"loaded": loaded, "evidence": evidence}
    except Exception as error:  # noqa: BLE001
        errors.append({"fatal": f"{type(error).__name__}: {error}"})
    finally:
        artifacts.mkdir(parents=True, exist_ok=True)
        (artifacts / "ranking.json").write_text(
            json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
