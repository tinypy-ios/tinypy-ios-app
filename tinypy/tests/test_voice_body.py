from __future__ import annotations

import json
import struct


def wav_from_pcm(samples: bytes) -> bytes:
    return b"RIFF" + struct.pack("<I", 36 + len(samples)) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, 1, 16_000, 32_000, 2, 16
    ) + b"data" + struct.pack("<I", len(samples)) + samples

def fixture_wav() -> bytes:
    samples = b"\x00\x00" * 160
    return b"RIFF" + struct.pack("<I", 36 + len(samples)) + b"WAVEfmt " + struct.pack(
        "<IHHIIHH", 16, 1, 1, 16_000, 32_000, 2, 16
    ) + b"data" + struct.pack("<I", len(samples)) + samples


def test_voice_body_matches_relay_layout() -> None:
    audio = fixture_wav()
    header = b'{"languages":"zh+en","mode":"verbatim","keywords":[]}'
    result = struct.pack("<I", len(header)) + header + audio
    header_length = struct.unpack("<I", result[:4])[0]
    encoded_header = result[4 : 4 + header_length]
    assert encoded_header == header
    assert json.loads(encoded_header) == {
        "languages": "zh+en",
        "mode": "verbatim",
        "keywords": [],
    }
    assert result[4 + header_length :] == audio


def test_wav_encoder_matches_swift_layout() -> None:
    pcm = b"\x00\x80\xff\x7f" * 9
    wav = wav_from_pcm(pcm)
    assert wav[:4] == b"RIFF"
    assert struct.unpack("<I", wav[4:8])[0] == len(wav) - 8
    assert wav[8:16] == b"WAVEfmt "
    assert struct.unpack("<I", wav[16:20])[0] == 16
    assert struct.unpack("<HHIIHH", wav[20:36]) == (1, 1, 16_000, 32_000, 2, 16)
    assert wav[36:40] == b"data"
    assert struct.unpack("<I", wav[40:44])[0] == len(pcm)
    assert wav[44:] == pcm
