"""Record first-page candidate ranking during the typing scenario."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from time import sleep

from tinypy.simulator import Simulator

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
GRAMMAR_STATUS_LOG_TEXT = "TinyPY grammar status "
GRAMMAR_LOADING = re.compile(r"\bgram_db\.cc\b.*?loading gram db:\s*(.+)")
GRAMMAR_SELECTED = re.compile(r"\boctagram\.cc\b.*?use grammar:\s*(\S+)")
GRAMMAR_FAILED = re.compile(
    r"\boctagram\.cc\b.*?failed to load grammar database:\s*(\S+)"
)
GRAMMAR_PROBES = {
    "woxiangqumaidongxi": {
        "expected": "买",
        "reason": "grammar should prefer 买东西 over 卖东西 in this sentence",
    },
    "jintiantianqihenhao": {
        "expected": "今天天气很好",
        "reason": "grammar should prefer the common sentence segmentation",
    },
}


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


def _grammar_status(simulator: object) -> dict[str, object]:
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
                f'eventMessage CONTAINS[c] "{GRAMMAR_STATUS_LOG_TEXT}"',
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
            if GRAMMAR_STATUS_LOG_TEXT in line
        ]
        for line in reversed(lines):
            payload = line.split(GRAMMAR_STATUS_LOG_TEXT, 1)[1].strip()
            try:
                status = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if not isinstance(status, dict):
                continue
            try:
                gram_bytes = int(status.get("gram_bytes", 0))
            except (TypeError, ValueError):
                gram_bytes = 0
            loaded = bool(
                status.get("octagram_module")
                and status.get("gram_path")
                and gram_bytes > 0
            )
            return {"loaded": loaded, "evidence": lines, "status": status}
        return {"loaded": False, "evidence": lines, "status": {}}
    except (OSError, RuntimeError, subprocess.SubprocessError, AttributeError):
        return {"loaded": False, "evidence": [], "status": {}}


def _grammar_from_keyboard_log(log: Path) -> dict[str, object]:
    evidence: list[str] = []
    databases: set[str] = set()
    name = line = None
    selected = False
    with log.open(encoding="utf-8", errors="replace") as source:
        for raw in source:
            entry = raw.strip()
            if match := GRAMMAR_SELECTED.search(entry):
                name, line, selected = match[1], entry, True
            elif match := GRAMMAR_LOADING.search(entry):
                database = Path(match[1].strip('"')).stem
                databases.add(database)
                if not selected:
                    name, line = database, entry
            elif match := GRAMMAR_FAILED.search(entry):
                databases.discard(match[1])
            else:
                continue
            evidence.append(entry)
    # Octagram logs the selected name before opening the database. A failed open
    # has both INFO lines as well, followed by a separate ERROR from Octagram.
    loaded = selected and name in databases
    return {"loaded": loaded, "name": name, "line": line, "evidence": evidence}


def record_ranking(
    driver: object,
    simulator: Simulator,
    artifacts: Path,
    type_pinyin: Callable[[str], None],
    clear_composition: Callable[[str, str], None],
    first_candidate: Callable[[], object],
    candidates: Callable[[], list[object]],
    committed: str,
) -> None:
    """Record ranking errors, but never continue typing into an uncleared field."""
    del driver
    record: dict[str, object] = {
        "inputs": list(RANKING_INPUTS),
        "grammar": {"loaded": False, "evidence": []},
        "grammar_probes": [],
        "results": [],
        "errors": [],
    }
    grammar_probes = record["grammar_probes"]
    results = record["results"]
    errors = record["errors"]
    assert isinstance(grammar_probes, list)
    assert isinstance(results, list)
    assert isinstance(errors, list)
    cleanup_failed = False
    try:
        for pinyin in RANKING_INPUTS:
            try:
                type_pinyin(pinyin)
                first_candidate()
                sleep(0.4)
                first_page = _labels(candidates)
                result = {"pinyin": pinyin, "first_page": first_page}
                probe = GRAMMAR_PROBES.get(pinyin)
                if probe is not None:
                    expected = probe["expected"]
                    grammar_probes.append(
                        {
                            "pinyin": pinyin,
                            "expected": expected,
                            "reason": probe["reason"],
                            "first_page": first_page,
                            "expected_present": any(
                                expected in label for label in first_page
                            ),
                        }
                    )
                results.append(result)
            except Exception as error:  # noqa: BLE001
                errors.append(
                    {"pinyin": pinyin, "error": f"{type(error).__name__}: {error}"}
                )
            finally:
                try:
                    clear_composition(committed, pinyin)
                except Exception as error:
                    cleanup_failed = True
                    errors.append(
                        {
                            "pinyin": pinyin,
                            "clear_error": f"{type(error).__name__}: {error}",
                        }
                    )
                    raise
        grammar = {"loaded": False, "name": None, "line": None, "evidence": []}
        try:
            grammar = _grammar_from_keyboard_log(simulator.app_group() / "log.txt")
        except (OSError, ValueError, KeyError) as error:
            grammar["log_error"] = f"{type(error).__name__}: {error}"
        status = _grammar_status(simulator)
        evidence = status["evidence"]
        if status["status"]:
            grammar["status"] = status["status"]
        else:
            legacy_evidence, _ = _grammar_evidence(simulator)
            evidence = [*evidence, *legacy_evidence]
        grammar["evidence"] = [*grammar["evidence"], *evidence]
        record["grammar"] = grammar
    except Exception as error:
        if cleanup_failed:
            raise
        errors.append({"fatal": f"{type(error).__name__}: {error}"})
    finally:
        artifacts.mkdir(parents=True, exist_ok=True)
        (artifacts / "ranking.json").write_text(
            json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
