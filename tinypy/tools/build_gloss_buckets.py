#!/usr/bin/env python3
"""Turn english_gloss.tsv into english_gloss.bkt, a bucketed file the Lua filter
reads on demand instead of loading all 106,840 rows into memory.

Layout (bytes, LF only):
    line 1   "# RimeInput-English-bkt-v1 <buckets>\n"
    index    (<buckets> + 1) lines, each a 10-digit absolute byte offset + "\n"
    data     bucket i spans [offset[i], offset[i+1]); each bucket starts with "\n"
             and holds "word\treading\twith_pos\tplain\n" lines.

Bucket of a key (word + "\t" + reading, UTF-8 bytes):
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


def build(tsv: Path, out: Path, buckets: int = BUCKETS) -> dict:
    rows: list[list[bytes]] = [[] for _ in range(buckets)]
    n = 0
    with tsv.open("rb") as fh:
        header = fh.readline()
        if not header.startswith(b"# RimeInput-English-v1"):
            raise SystemExit(f"unexpected header in {tsv}: {header[:40]!r}")
        for raw in fh:
            line = raw.rstrip(b"\r\n")
            if not line or line.startswith(b"#"):
                continue
            parts = line.split(b"\t")
            if len(parts) != 4 or not parts[0] or not parts[1]:
                continue
            word, reading, with_pos, plain = parts
            if not with_pos and not plain:
                continue
            key = word + b"\t" + reading
            rows[bucket_of(key, buckets)].append(key + b"\t" + with_pos + b"\t" + plain + b"\n")
            n += 1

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
    return {"rows": n, "buckets": buckets, "bytes": pos, "max_bucket_bytes": max(sizes),
            "avg_bucket_bytes": round(sum(sizes) / buckets), "max_rows_in_bucket": max(len(r) for r in rows)}


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: build_gloss_buckets.py english_gloss.tsv english_gloss.bkt")
    print(build(Path(sys.argv[1]), Path(sys.argv[2])))
