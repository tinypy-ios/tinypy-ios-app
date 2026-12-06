from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "appium"))

from tinypy.ranking_record import GRAMMAR_PROBES, _grammar_status


def test_runtime_writes_direct_grammar_status() -> None:
    runtime = (ROOT / "common/runtime_main.cpp").read_text(encoding="utf-8")
    assert "#include <rime_api.h>" in runtime
    assert 'api->find_module("octagram")' in runtime
    assert '"tinypy-grammar-status.json"' in runtime
    assert '"gram_path"' in runtime
    assert '"gram_bytes"' in runtime
    assert '"language"' in runtime
    assert "TinyPY grammar status " in runtime


def test_ranking_record_declares_and_serializes_grammar_probes() -> None:
    source = (ROOT / "appium/tinypy/ranking_record.py").read_text(encoding="utf-8")
    assert set(GRAMMAR_PROBES) == {"woxiangqumaidongxi", "jintiantianqihenhao"}
    assert '"grammar_probes": []' in source
    assert '"expected_present"' in source
    assert '"reason"' in source


def test_grammar_status_parses_direct_json(monkeypatch) -> None:
    class Simulator:
        udid = "SIMULATOR-UDID"

    payload = {
        "octagram_module": True,
        "gram_path": "/app/share/rime-data/wanxiang-lts-zh-hans.gram",
        "gram_bytes": 382124076,
        "language": "wanxiang-lts-zh-hans",
    }

    class Completed:
        stdout = "2026-12-07 TinyPY grammar status " + json.dumps(payload)

    monkeypatch.setattr(
        "tinypy.ranking_record.subprocess.run",
        lambda *args, **kwargs: Completed(),
    )
    status = _grammar_status(Simulator())
    assert status["loaded"] is True
    assert status["status"] == payload
