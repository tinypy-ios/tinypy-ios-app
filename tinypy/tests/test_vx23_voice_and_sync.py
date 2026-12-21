"""VX23 regression tests: safe voice undo reads, kept pending transcript, 8 MiB local sync."""

from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_r10_safe_traits import swift_function, without_comments
from test_vr4_voice_destination_and_errors import brace_block

ROOT = Path(__file__).resolve().parents[2]
CONTROLLER = ROOT / "keyboard" / "KeyboardViewController.swift"
VOICE_CAPTURE = ROOT / "keyboard" / "Voice" / "VoiceCapture.swift"
SYNC = ROOT / "src" / "Sync"
SYNC_PROTOCOL = SYNC / "SyncProtocol.swift"
SYNC_FILES = SYNC / "SyncFiles.swift"
SYNC_CLIENT = SYNC / "TinyPyRimeSyncClient.swift"
RIME_SNAPSHOTS = SYNC / "RimeSnapshots.cpp"
SNAPSHOT = "rime_ice.userdb.txt"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. Critical 3: Undo after a failed read
# ---------------------------------------------------------------------------


def simulate_vx23_undo_guard(
    *,
    previous_before: str | None,
    previous_after: str | None,
    previous_selected: str | None,
    has_text: bool | None,
    had_marked: bool,
    inserted: str,
    post_before: str | None,
    post_after: str | None,
    post_selected: str | None,
    pre_read_failures: int = 0,
    post_read_failures: int = 0,
    post_destination_matches: bool = True,
) -> bool:
    """Reference mirror of VX23 commitVoiceString offer-undo guard."""
    if not inserted or had_marked:
        return False
    pre_reads_ok = pre_read_failures == 0
    previous_before_known = pre_reads_ok and (
        previous_before is not None or has_text is False
    )
    if not previous_before_known:
        return False
    if previous_selected:
        return False
    if not post_destination_matches:
        return False
    if post_selected:
        return False
    if post_before is None:
        return False
    base = previous_before or ""
    expected = base + inserted
    if post_before != expected:
        return False
    if len(post_before) != len(base) + len(inserted):
        return False
    if not post_before.endswith(inserted):
        return False
    if post_read_failures != 0:
        return False
    return post_after == previous_after


def test_vx23_critical3_commit_voice_rejects_failed_reads_and_after_context_guess() -> None:
    controller = without_comments(_read(CONTROLLER))
    commit = swift_function(controller, "  private func commitVoiceString(")

    # A non-empty after-context must never stand in for a missing before-context read.
    assert "previousAfter?.isEmpty == false" not in commit

    # Proxy read failure count must be captured before pre-reads and checked before commit,
    # after post-reads, and around reads inside the undo closure.
    assert "TinyPYProxyReadFailures()" in commit
    offer_idx = commit.index("VoiceRuntime.shared.offerUndo")
    pre_offer = commit[:offer_idx]
    undo_body = commit[offer_idx:]

    assert pre_offer.count("TinyPYProxyReadFailures()") >= 3
    assert pre_offer.index("TinyPYProxyReadFailures()") < pre_offer.index(
        "let previousSelected = hostTextSelected()"
    )
    assert (
        pre_offer.index("let previousAfter = hostTextAfter()")
        < pre_offer.index("commitString(text)")
        < pre_offer.index("let after = hostTextAfter()")
    )
    after_pos = pre_offer.index("let after = hostTextAfter()")
    assert "TinyPYProxyReadFailures()" in pre_offer[after_pos:]

    # Undo loop checks read failures both before deleteBackward and after reading updated text.
    delete_pos = undo_body.index("self.textDocumentProxy.deleteBackward()")
    assert "TinyPYProxyReadFailures()" in undo_body[:delete_pos]
    assert "TinyPYProxyReadFailures()" in undo_body[delete_pos:]


@pytest.mark.parametrize(
    (
        "prev_b",
        "prev_a",
        "prev_s",
        "has_t",
        "text",
        "post_b",
        "post_a",
        "post_s",
        "pre_fail",
        "post_fail",
        "expected",
    ),
    [
        # FX22 Critical 3 exact reproduction: field X|Y, first before read throws (nil),
        # after is Y, host refuses X, later reads return X|Y -> MUST NOT offer undo.
        (None, "Y", None, True, "X", "X", "Y", None, 1, 0, False),
        # Missing before-context with non-empty after-context even without thrown exception
        # while hasText is true -> MUST NOT offer undo.
        (None, "Y", None, True, "X", "X", "Y", None, 0, 0, False),
        # Empty field (hasText == False) but a pre-read threw -> MUST NOT offer undo.
        (None, None, None, False, "你好", "你好", None, None, 1, 0, False),
        # Failed selectedText read before insertion -> MUST NOT offer undo.
        ("foo", None, None, True, "bar", "foobar", None, None, 1, 0, False),
        # Failed post-read (e.g. postSelected or postAfter threw -> nil) -> MUST NOT offer undo.
        ("foo", None, None, True, "bar", "foobar", None, None, 0, 1, False),
        # Genuine empty field (hasText == False, 0 read failures) -> undo allowed.
        (None, None, None, False, "你好", "你好", None, None, 0, 0, True),
        # Explicit empty string before cursor (not nil, 0 read failures) with Y after -> allowed.
        ("", "Y", None, True, "X", "X", "Y", None, 0, 0, True),
        # Normal non-empty growth with 0 read failures -> undo allowed.
        ("X", "Y", None, True, "Z", "XZ", "Y", None, 0, 0, True),
    ],
)
def test_vx23_critical3_undo_guard_failed_read_truth_table(
    prev_b: str | None,
    prev_a: str | None,
    prev_s: str | None,
    has_t: bool | None,
    text: str,
    post_b: str | None,
    post_a: str | None,
    post_s: str | None,
    pre_fail: int,
    post_fail: int,
    expected: bool,
) -> None:
    assert (
        simulate_vx23_undo_guard(
            previous_before=prev_b,
            previous_after=prev_a,
            previous_selected=prev_s,
            has_text=has_t,
            had_marked=False,
            inserted=text,
            post_before=post_b,
            post_after=post_a,
            post_selected=post_s,
            pre_read_failures=pre_fail,
            post_read_failures=post_fail,
        )
        is expected
    )


# ---------------------------------------------------------------------------
# 2. Major 2: Kept transcript behind 「插入：…」
# ---------------------------------------------------------------------------


def test_vx23_major2_ordinary_typing_preserves_pending_insert_transcript() -> None:
    capture = without_comments(_read(VOICE_CAPTURE))
    dismiss = brace_block(capture, "  public func dismissTransientStatus()")

    # Ordinary typing still clears undo, transient errors, and stale fallback banners,
    # but MUST NOT clear pendingInsert.
    assert "forceClearUndo()" in dismiss
    assert 'status == "error"' in dismiss
    assert "pendingInsert" not in dismiss

    # Pending transcript is cleared only by explicit insert, explicit dismiss, or keyboard close.
    insert_fn = brace_block(capture, "  func insertPendingResult()")
    assert 'guard status == "pendingInsert", let text = pendingInsertText' in insert_fn
    assert "if inserted {" in insert_fn and "reset()" in insert_fn

    dismiss_pending = brace_block(capture, "  func dismissPendingResult()")
    assert 'guard status == "pendingInsert"' in dismiss_pending
    assert "reset()" in dismiss_pending

    disappear = brace_block(capture, "  public func disappear(")
    assert 'status == "pendingInsert"' in disappear


def test_vx23_major2_pending_insert_lifecycle_model() -> None:
    """Verify pendingInsert survives ordinary typing and clears on insert/dismiss/disappear."""

    class VoiceState:
        def __init__(self) -> None:
            self.status = "idle"
            self.pending: str | None = None
            self.has_undo = False

        def present_pending(self, text: str) -> None:
            self.status = "pendingInsert"
            self.pending = text

        def dismiss_transient_status(self) -> None:
            self.has_undo = False
            if self.status == "error":
                self.reset()

        def insert_pending(self, commit_ok: bool) -> None:
            if self.status != "pendingInsert" or self.pending is None:
                return
            if commit_ok:
                self.reset()

        def dismiss_pending(self) -> None:
            if self.status == "pendingInsert":
                self.reset()

        def disappear(self) -> None:
            self.has_undo = False
            if self.status in ("pendingInsert", "error"):
                self.reset()

        def reset(self) -> None:
            self.status = "idle"
            self.pending = None

    state = VoiceState()
    state.present_pending("明天开会")
    state.has_undo = True
    # Repeated ordinary keys do not erase pendingInsert, though undo clears.
    state.dismiss_transient_status()
    state.dismiss_transient_status()
    assert state.status == "pendingInsert"
    assert state.pending == "明天开会"
    assert not state.has_undo

    # Failed insert keeps pendingInsert intact; successful insert clears it.
    state.insert_pending(commit_ok=False)
    assert state.status == "pendingInsert" and state.pending == "明天开会"
    state.insert_pending(commit_ok=True)
    assert state.status == "idle" and state.pending is None

    # Explicit dismiss clears pendingInsert.
    state.present_pending("第二句")
    state.dismiss_pending()
    assert state.status == "idle" and state.pending is None

    # Closing keyboard clears pendingInsert.
    state.present_pending("第三句")
    state.disappear()
    assert state.status == "idle" and state.pending is None


# ---------------------------------------------------------------------------
# 3. Major 3: 8 MiB local backup/upload, 4 MiB incoming merge, upload failure isolation
# ---------------------------------------------------------------------------


def test_vx23_major3_sync_limits_and_upload_failure_isolation_contract() -> None:
    protocol = without_comments(_read(SYNC_PROTOCOL))
    assert "static let dictionaryLimit = 4 * 1024 * 1024" in protocol
    assert "static let localDictionaryLimit = 8 * 1024 * 1024" in protocol

    snapshots = without_comments(_read(RIME_SNAPSHOTS))
    assert "constexpr std::uintmax_t kMaxSnapshotBytes = 4 * 1024 * 1024;" in snapshots
    assert (
        "constexpr std::uintmax_t kMaxLocalSnapshotBytes = 8 * 1024 * 1024;"
        in snapshots
    )
    assert (
        "constexpr std::uintmax_t kMaxMergeBytesPerStart = 4 * 1024 * 1024;"
        in snapshots
    )
    assert re.search(
        r"validSnapshot\(expected / snapshot,\s*kMaxLocalSnapshotBytes\)", snapshots
    )

    client = without_comments(_read(SYNC_CLIENT))
    sync_dict = brace_block(client, "  private func syncDictionary()")
    assert "SyncProtocol.localDictionaryLimit" in sync_dict
    assert "SyncProtocol.dictionaryLimit" in sync_dict

    # Local read and local upload must be isolated in do/catch so failures never skip inventory().
    inv_pos = sync_dict.index("let peers = try await inventory()")
    upload_part = sync_dict[:inv_pos]
    download_part = sync_dict[inv_pos:]

    assert upload_part.count("catch") >= 2
    assert 'files.read("sync/\\(id)/\\(file)", limit: localLimit)' in upload_part
    assert "snapshot(local, limit: localLimit)" in upload_part
    assert "transport.send(key, tag: tag, limit: incomingLimit)" in download_part
    assert "snapshot(result.body, limit: incomingLimit)" in download_part
    assert "files.write(text, to: target, limit: incomingLimit)" in download_part


def _compile_bridge(tmp_path: Path) -> tuple[Path, Path]:
    from test_w25_bridge import _vcvars

    dll = Path(
        os.getenv("TINYPY_LIBRIME_DLL", "E:/AI/Tools/librime/1.18.0/dist/lib/rime.dll")
    )
    vc = _vcvars()
    if not vc or not dll.is_file():
        pytest.skip("Windows librime 1.18 + MSVC needed")
    script = tmp_path / "compile.cmd"
    script.write_text(
        f'@call "{vc}"\n'
        "if errorlevel 1 exit /b 1\n"
        f'cl /nologo /EHsc /MD /std:c++17 /LD /I "{dll.parent.parent / "include"}" '
        f'"{RIME_SNAPSHOTS}" "{dll.with_suffix(".lib")}" '
        "/link /export:tinypy_sync_snapshots /out:bridge.dll\n",
        encoding="ascii",
    )
    subprocess.run(["cmd", "/d", "/c", script], cwd=tmp_path, check=True)
    return dll, tmp_path / "bridge.dll"


def _run_native(tmp_path: Path, dll: Path, mode: str, root: Path) -> bool:
    env = dict(
        os.environ, TINYPY_LIBRIME_DLL=str(dll), TINYPY_RIME_USER_DIR=str(tmp_path)
    )
    result = subprocess.run(
        [sys.executable, "-B", __file__, mode, str(root)],
        cwd=tmp_path,
        env=env,
        check=False,
    )
    return result.returncode == 0


def _make_snapshot(words: list[tuple[str, str]], pad_bytes: int = 0) -> str:
    lines = [
        "# Rime user dictionary",
        "#@/db_name\trime_ice",
        "#@/db_type\tuserdb",
        "#@/rime_version\t1.18.0",
        "#@/tick\t10",
    ]
    for code, word in words:
        lines.append(f"{code} \t{word}\tc=5 d=1 t=10")
    body = "\n".join(lines) + "\n"
    if pad_bytes > len(body.encode("utf-8")):
        extra_line = "# " + ("x" * 98) + "\n"
        needed = pad_bytes - len(body.encode("utf-8"))
        body += extra_line * ((needed + len(extra_line) - 1) // len(extra_line))
    return body


def test_vx23_major3_native_large_local_backup_succeeds_while_incoming_peer_stays_4mib(
    tmp_path: Path,
) -> None:
    dll, _ = _compile_bridge(tmp_path)

    root = tmp_path / "large_local"
    queue = root / ".tinypy-sync"
    queue.mkdir(parents=True)
    assert _run_native(tmp_path, dll, "seed_large", root)

    # 1. Local dictionary backup > 4 MiB and <= 8 MiB must succeed and write device marker.
    (queue / "requested").write_text("1\n", encoding="utf-8")
    assert _run_native(tmp_path, dll, "sync", root)
    assert not (queue / "requested").exists()
    assert (queue / "merge_result").read_text(encoding="utf-8").strip() == "ok"
    device = (queue / "device").read_text(encoding="utf-8").strip()
    assert device
    backup_file = root / "sync" / device / SNAPSHOT
    assert backup_file.is_file()
    backup_size = backup_file.stat().st_size
    assert 4 * 1024 * 1024 < backup_size <= 8 * 1024 * 1024

    # 2. Incoming peer > 4 MiB is still quarantined as oversized while local backup still succeeds.
    big_peer = queue / "pending" / "big_peer" / SNAPSHOT
    big_peer.parent.mkdir(parents=True, exist_ok=True)
    big_peer.write_text(
        _make_snapshot([("bp", "big_peer_word")], pad_bytes=4_300_000),
        encoding="utf-8",
        newline="\n",
    )
    (queue / "requested").write_text("1\n", encoding="utf-8")
    assert not _run_native(tmp_path, dll, "sync", root)
    assert not (queue / "requested").exists()
    assert not big_peer.exists()
    assert (queue / "quarantine" / "big_peer" / SNAPSHOT).exists()
    assert (queue / "merge_result").read_text(encoding="utf-8").strip() == "oversized"
    assert (queue / "device").read_text(encoding="utf-8").strip() == device
    assert backup_file.stat().st_size > 4 * 1024 * 1024


def test_vx23_modified_swift_files_column_and_whitespace_limits() -> None:
    for path in (VOICE_CAPTURE, SYNC_PROTOCOL, SYNC_FILES, SYNC_CLIENT):
        for lineno, line in enumerate(_read(path).splitlines(), start=1):
            assert len(line) <= 100, f"{path.name}:{lineno} is {len(line)} chars"
            assert not re.search(r"[ \t]+$", line), (
                f"{path.name}:{lineno} has trailing whitespace"
            )
    # Also check the owned voice region of KeyboardViewController.swift.
    ctrl_lines = _read(CONTROLLER).splitlines()
    for lineno in range(1775, 1885):
        if lineno <= len(ctrl_lines):
            line = ctrl_lines[lineno - 1]
            assert len(line) <= 100, f"KeyboardViewController.swift:{lineno} is {len(line)} chars"
            assert not re.search(r"[ \t]+$", line), (
                f"KeyboardViewController.swift:{lineno} has trailing whitespace"
            )


if __name__ == "__main__":
    mode, folder = sys.argv[1:]
    if mode == "seed_large":
        from test_w22_librime_merge import _import_seed

        # ~4.5 MiB local user dictionary once backed up by librime.
        rows = [f"localword{idx:05d}_{'a' * 800}\ta{idx % 26}\t10\n" for idx in range(5500)]
        _import_seed(Path(folder), "".join(rows), Path.cwd())
    else:
        with os.add_dll_directory(str(Path(os.environ["TINYPY_LIBRIME_DLL"]).parent)):
            lib = ctypes.CDLL(str(Path.cwd() / "bridge.dll"))
            sync = lib.tinypy_sync_snapshots
            sync.restype = ctypes.c_bool
            sync.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            ok = sync(os.fsencode(Path.cwd()), os.fsencode(folder))
            sys.exit(0 if ok else 1)
