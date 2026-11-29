#!/usr/bin/env python3
"""Compare the built pack with the rime-data directory inside the Android APK, which is
the same dictionary + config as actually deployed on Android (LF line endings).

usage: compare_with_apk.py <pack dir> <TinyPY-Android.apk>
Prints files that differ, files only in one side, and the count of identical files.
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

PREFIX = "assets/usr/share/rime-data/"


def main() -> int:
    pack = Path(sys.argv[1])
    apk = {}
    with zipfile.ZipFile(sys.argv[2]) as z:
        for info in z.infolist():
            if info.filename.startswith(PREFIX) and not info.is_dir():
                apk[info.filename[len(PREFIX):]] = z.read(info)
    mine = {p.relative_to(pack).as_posix(): p.read_bytes() for p in pack.rglob("*") if p.is_file()}
    same = [k for k in mine if k in apk and mine[k] == apk[k]]
    diff = [k for k in mine if k in apk and mine[k] != apk[k]]
    only_pack = sorted(k for k in mine if k not in apk)
    only_apk = sorted(k for k in apk if k not in mine)
    crlf = [k for k, v in mine.items() if b"\r\n" in v]
    print("identical:", len(same))
    print("differ   :", sorted(diff))
    print("only pack:", only_pack)
    print("only apk :", only_apk)
    print("pack files still containing CRLF:", crlf)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
