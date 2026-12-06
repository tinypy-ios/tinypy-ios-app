#!/usr/bin/env python3
"""Send one short local Windows SAPI recording to the Falconshire relay."""
from __future__ import annotations

import json
import os
import pathlib
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.request


def wav_header(samples: bytes) -> bytes:
    return b"RIFF" + struct.pack("<I", 36 + len(samples)) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, 1, 16_000, 32_000, 2, 16
    ) + b"data" + struct.pack("<I", len(samples))


def make_wav(path: pathlib.Path) -> None:
    ps = r'''
$voice = New-Object -ComObject SAPI.SpVoice
$stream = New-Object -ComObject SAPI.SpFileStream
$stream.Format.Type = 39
$stream.Format.SamplesPerSec = 16000
$stream.Format.Channels = 1
$stream.Open($env:TINYPY_PROBE_WAV, 3)
$voice.AudioOutputStream = $stream
$voice.Speak("我今天用 TinyPY 打字. Voice input is useful.")
$stream.Close()
'''
    environment = os.environ.copy()
    environment["TINYPY_PROBE_WAV"] = str(path)
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )


def body(audio: bytes) -> bytes:
    header = b'{"languages":"zh+en","mode":"verbatim","keywords":[]}'
    return struct.pack("<I", len(header)) + header + audio


def main() -> int:
    url = os.environ.get("TINYPY_VOICE_RELAY_URL")
    if not url:
        config = pathlib.Path.home() / ".config/falcon-voice/relay.json"
        url = json.loads(config.read_text(encoding="utf-8-sig"))["url"]
    secret = os.environ.get("TINYPY_VOICE_RELAY_SECRET")
    if not secret:
        secret = subprocess.check_output(
            ["ssh", "gcp-free", "cat ~/jobs/.voice-relay-secret-team"], text=True
        ).strip()
    with tempfile.TemporaryDirectory() as directory:
        audio_path = pathlib.Path(directory) / "probe.wav"
        make_wav(audio_path)
        request = urllib.request.Request(
            url,
            data=body(audio_path.read_bytes()),
            headers={"Authorization": f"Bearer {secret}", "Content-Type": "application/octet-stream"},
            method="POST",
        )
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=125) as response:
                payload = json.loads(response.read())
                status = response.status
        except urllib.error.HTTPError as error:
            status = error.code
            payload = json.loads(error.read())
        latency = time.perf_counter() - started
    print(json.dumps({"status": status, "latency_s": round(latency, 3), "text": payload.get("text", payload.get("error", ""))}, ensure_ascii=False))
    return 0 if status == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())
