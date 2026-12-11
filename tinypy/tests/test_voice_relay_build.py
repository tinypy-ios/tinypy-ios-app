from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GENERATOR = ROOT / "src/Voice/generate_embedded_relay.py"


def generate(output, **settings):
    env = {key: value for key, value in os.environ.items() if not key.startswith("TINYPY_VOICE_")}
    return subprocess.run(
        [sys.executable, str(GENERATOR), str(output)],
        env={**env, **settings},
        capture_output=True,
        check=False,
    )


def test_relay_source_needs_only_https_url(tmp_path):
    output = tmp_path / "EmbeddedRelay.swift"
    url = "https://example.test/voice/v1/transcribe"
    assert generate(output, TINYPY_VOICE_RELAY_URL=url).returncode == 0
    generated = output.read_text(encoding="utf-8")
    assert generated.splitlines()[1:] == [
        "enum EmbeddedVoiceRelay {",
        f'  static let url = "{url}"',
        "}",
    ]


def test_missing_url_disables_voice_after_configured_build(tmp_path):
    output = tmp_path / "EmbeddedRelay.swift"
    assert generate(output, TINYPY_VOICE_RELAY_URL="https://example.test").returncode == 0
    assert generate(output).returncode == 0
    assert not output.exists()


@pytest.mark.parametrize(
    "url",
    ["http://example.test", "https://", "https://personal@example.test", "https://example.test?k=x"],
)
def test_generator_rejects_invalid_relay_origin(tmp_path, url):
    output = tmp_path / "EmbeddedRelay.swift"
    assert generate(output, TINYPY_VOICE_RELAY_URL=url).returncode != 0
    assert not output.exists()
