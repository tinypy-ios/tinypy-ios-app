#!/usr/bin/env python3
"""Build the bilingual gloss bucket file the Lua filter reads on demand.

Layout (bytes, LF only):
    line 1   "# RimeInput-English-bkt-v1 <buckets>\n"
    index    (<buckets> + 1) lines, each a 10-digit absolute byte offset + "\n"
    data     bucket i spans [offset[i], offset[i+1]); each bucket starts with "\n"
             and holds "key\twith_pos\tplain\n" lines.

Bucket of a key ("word\treading" or "en|word", UTF-8 bytes):
    h = 0; for b in bytes: h = (h * 31 + b) % 65521; bucket = h % buckets
The same arithmetic is used in english_hints.lua (no bit operators, so it runs on
Lua 5.1, 5.4 and LuaJIT alike).
"""
from __future__ import annotations

import sys
from pathlib import Path

BUCKETS = 4096
MAGIC = b"# RimeInput-English-bkt-v1 "
OFFSET_WIDTH = 10


def bucket_of(key: bytes, buckets: int = BUCKETS) -> int:
    h = 0
    for b in key:
        h = (h * 31 + b) % 65521
    return h % buckets


def read_rows(tsv: Path, english_keys: bool = False):
    magic = b"# TinyPY-EnToZh-v1" if english_keys else b"# RimeInput-English-v1"
    key_columns = 1 if english_keys else 2
    with tsv.open("rb") as fh:
        header = fh.readline()
        if header.rstrip(b"\r\n") != magic:
            raise SystemExit(f"unexpected header in {tsv}: {header[:40]!r}")
        for raw in fh:
            line = raw.rstrip(b"\r\n")
            if not line or line.startswith(b"#"):
                continue
            parts = line.split(b"\t")
            if len(parts) != key_columns + 2 or not all(parts[:key_columns]):
                continue
            with_pos, plain = parts[key_columns:]
            if not with_pos and not plain:
                continue
            key = b"en|" + parts[0] if english_keys else b"\t".join(parts[:key_columns])
            yield key, with_pos, plain


def build(tsv: Path, out: Path, buckets: int = BUCKETS, *, en_to_zh: Path | None = None) -> dict:
    rows: list[list[bytes]] = [[] for _ in range(buckets)]

    def add(source: Path, english_keys: bool) -> int:
        count = 0
        for key, with_pos, plain in read_rows(source, english_keys):
            rows[bucket_of(key, buckets)].append(b"\t".join((key, with_pos, plain)) + b"\n")
            count += 1
        return count

    zh_rows = add(tsv, False)
    en_rows = add(en_to_zh, True) if en_to_zh else 0

    head = MAGIC + str(buckets).encode() + b"\n"
    index_len = (buckets + 1) * (OFFSET_WIDTH + 1)
    pos = len(head) + index_len
    offsets = []
    blobs = []
    for bucket in rows:
        offsets.append(pos)
        blob = b"\n" + b"".join(bucket)
        blobs.append(blob)
        pos += len(blob)
    offsets.append(pos)

    with out.open("wb") as fh:
        fh.write(head)
        for off in offsets:
            fh.write(f"{off:0{OFFSET_WIDTH}d}\n".encode())
        for blob in blobs:
            fh.write(blob)

    sizes = [len(b) for b in blobs]
    return {"rows": zh_rows + en_rows, "zh_to_en_rows": zh_rows, "en_to_zh_rows": en_rows,
            "buckets": buckets, "bytes": pos, "max_bucket_bytes": max(sizes),
            "avg_bucket_bytes": round(sum(sizes) / buckets), "max_rows_in_bucket": max(len(r) for r in rows)}


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        raise SystemExit("usage: build_gloss_buckets.py english_gloss.tsv english_gloss.bkt [en_to_zh_gloss.tsv]")
    en_path = Path(sys.argv[3]) if len(sys.argv) == 4 else None
    print(build(Path(sys.argv[1]), Path(sys.argv[2]), en_to_zh=en_path))
