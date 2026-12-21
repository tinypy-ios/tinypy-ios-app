"""Cross-device protocol, real keyboard store and native Rime snapshot tests."""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_w26_recovery import LOG, STORE, WORD, Keyboard

ROOT = Path(__file__).resolve().parents[2]
SYNC = ROOT / "src/Sync"
INBOX = STORE + ".incoming"
HEADER = "# RimeInput-DeletedPhrases-v2\n"
SNAPSHOT = "rime_ice.userdb.txt"


def deliver(root, hits, timestamp, suffix=""):
    (root / (INBOX + suffix)).write_text(
        HEADER + f"pg\t{WORD}\t{hits}\t{timestamp}\n", encoding="utf-8", newline=""
    )


@pytest.mark.parametrize(
    "op,hits,stamp,hidden",
    [
        ("D", -1, 99, True),
        ("D", -1, 100, False),
        ("D", -1, 101, False),
        ("R", 0, 99, False),
        ("R", 0, 100, False),
        ("R", 0, 101, True),
    ],
)
def test_local_and_remote_order(tmp_path, op, hits, stamp, hidden):
    keyboard = Keyboard(tmp_path)
    keyboard.delete("pg")
    if op == "R":
        assert keyboard.spell() == (1, 0)
        assert keyboard.spell() == (1, 1)
    deliver(tmp_path, hits, stamp)
    reloaded = Keyboard(tmp_path)
    assert reloaded.hidden("pg") is hidden
    assert not (tmp_path / INBOX).exists()
    assert (WORD in reloaded.rows().decode()) is hidden
    assert reloaded.log()[0].operation == ("D" if hidden else "R")
    assert Keyboard(tmp_path).hidden("pg") is hidden


def test_v1_projection_and_recovery_after_live_delivery(tmp_path):
    (tmp_path / STORE).write_bytes("xx\t学习\n".encode())
    keyboard = Keyboard(tmp_path)
    deliver(tmp_path, 1, 98)
    keyboard.lua.execute("os.time = function() return 101 end")
    assert keyboard.hidden("pg")
    assert keyboard.rows() == (
        "# RimeInput-DeletedPhrases-v1\npg\t苹果\t1\nxx\t学习\n".encode()
    )
    assert keyboard.spell() == (1, 1)
    assert b"\tR\tpg\t" in (tmp_path / LOG).read_bytes()
    deliver(tmp_path, 0, 100)
    assert not Keyboard(tmp_path).hidden("pg")


def test_claimed_inbox_replay_and_equal_timestamp_hits(tmp_path):
    deliver(tmp_path, 1, 100, ".claimed")
    deliver(tmp_path, 0, 100)
    keyboard = Keyboard(tmp_path)
    assert keyboard.spell() == (1, 1)
    assert not (tmp_path / (INBOX + ".claimed")).exists()
    assert not (tmp_path / INBOX).exists()


def test_failed_publish_retries_without_losing_recovery(tmp_path):
    keyboard = Keyboard(tmp_path)
    keyboard.delete("pg")
    deliver(tmp_path, -1, 101)
    keyboard.lua.execute("store.save = function() return false end")
    keyboard.store.load(None, True)
    assert (tmp_path / (INBOX + ".claimed")).exists()
    assert not Keyboard(tmp_path).hidden("pg")


def test_transport_and_shared_storage_contract():
    client = (SYNC / "TinyPyRimeSyncClient.swift").read_text(encoding="utf-8")
    files = (SYNC / "SyncFiles.swift").read_text(encoding="utf-8")
    transport = (SYNC / "SyncTransport.swift").read_text(encoding="utf-8")
    protocol = (SYNC / "SyncProtocol.swift").read_text(encoding="utf-8")
    assert 'appGroupData.appendingPathComponent("rime"' in files
    assert "writingItemAt: appGroup" in files
    assert (
        "willPerformHTTPRedirection" in transport
        and "completionHandler(nil)" in transport
    )
    assert (
        "SyncProtocol.privateIP(address)" in transport
        and "parts?.host = try" in transport
    )
    assert 'static let wordsFile = "voice_hotwords.txt"' in protocol
    assert "static let dictionaryLimit = 4 * 1024 * 1024" in protocol
    assert "case address, invalidData, tooLarge, conflict, unavailable" in protocol
    assert "response.expectedContentLength <= Int64(limit)" in transport
    assert "guard data.count < limit else { throw SyncFailure.tooLarge }" in transport
    assert "func readPeerResults()" in files
    assert "func writePeerResults(" in files
    assert "func clearPeerQuarantine(" in files
    snapshots = (SYNC / "RimeSnapshots.cpp").read_text(encoding="utf-8")
    assert "constexpr std::uintmax_t kMaxSnapshotBytes = 4 * 1024 * 1024;" in snapshots
    assert (
        "constexpr std::uintmax_t kMaxMergeBytesPerStart = 4 * 1024 * 1024;"
        in snapshots
    )
    assert 'get: "/" + SyncProtocol.wordsFile' in client
    assert "post: SyncProtocol.hotwords" in client
    assert "files.read(file, limit: limit) == raw" in client
    assert "files.write(current.text, to: files.inbox)" in client
    assert 'files.write(current.text, to: "deleted_phrases.tsv")' not in client
    peer_loop = client[client.index("for peer in peers {") :]
    assert "do {" in peer_loop
    assert peer_loop.index("do {") < peer_loop.index("try await transport.send(")
    assert "catch SyncFailure.tooLarge {" in peer_loop
    assert "catch SyncFailure.invalidData {" in peer_loop
    assert 'recordPeerOutcome(peer.id, status: "oversized")' in peer_loop
    assert 'recordPeerOutcome(peer.id, status: "failed")' in peer_loop
    assert "if saved?.hash == hash && quarantined {" in peer_loop
    assert "files.clearPeerQuarantine(peer.id)" in peer_loop
    assert "results.removeValue(forKey: peer.id)" in peer_loop


def test_swift_wire_protocol(tmp_path):
    swift = shutil.which("swiftc")
    if not swift:
        pytest.skip("Swift 6 compiler unavailable")
    driver = tmp_path / "main.swift"
    driver.write_text(
        r"""
import Foundation
let origin = try SyncProtocol.origin(" 100.64.0.2:18794/api ")
precondition(origin.absoluteString == "http://100.64.0.2:18794")
for host in ["10.0.0.2", "localhost", "[::1]", "127.0.0.1", "192.168.1.2",
             "172.16.0.1", "172.31.255.255", "100.127.1.2", "x.local", "a.b.ts.net"] {
  precondition((try? SyncProtocol.origin(host)) != nil, host)
}
for host in ["8.8.8.8", "172.32.0.1", "172.15.1.1", "100.63.1.1", "100.128.1.1",
             "10.1.1.1.evil", "10.a.1.1.1", "010.0.0.1", "192.168.1.256", "10.1.1.1:0",
             "ftp://10.0.0.1", "me@10.0.0.1", "10.0.0.1@evil.com", "a.ts.net.invalid"] {
  precondition((try? SyncProtocol.origin(host)) == nil, host)
}
precondition(SyncProtocol.device("win_1.2-3"))
for id in ["../x", ".", "/tmp", "a\n", "x?y", String(repeating: "a", count: 65)] {
  precondition(!SyncProtocol.device(id))
}
let body = "gic=Geneseeq\n极空间\nFishTank\n"
let post = try SyncProtocol.request(origin, path: SyncProtocol.hotwords, body: body,
                                    tag: "\"abc\"", json: true)
precondition(post.httpMethod == "POST" && post.httpBody == Data(body.utf8))
precondition(post.url?.path == "/api/hotwords")
precondition(post.value(forHTTPHeaderField: "If-Match") == "\"abc\"")
precondition(post.value(forHTTPHeaderField: "X-TinyPY-Hotwords") == "1")
precondition(post.value(forHTTPHeaderField: "Accept") == "application/json")
let get = try SyncProtocol.request(origin, path: "/voice_hotwords.txt", tag: "v2")
precondition(get.httpMethod == "GET" && get.value(forHTTPHeaderField: "If-None-Match") == "v2")
precondition((try? SyncProtocol.request(origin, path: "/x", tag: "x\r\nY")) == nil)
precondition(SyncProtocol.union("一\r\n二\r\n", "二\n三\n") == "一\n二\n三\n")
var list = SyncBlacklist()
try list.merge("P G\t苹果\nxx\t学习\t1\n")
try list.merge("20\tR\tpg\t苹果\t0\t9000001\n", events: true)
try list.merge("pg\t苹果\t0\t20\nxx\t学习\t0\t0\n")
precondition(list.text == "# RimeInput-DeletedPhrases-v2\npg\t苹果\t-1\t20\nxx\t学习\t1\t0\n")
try list.merge("pg\t苹果\t0\t21\n")
precondition(list.text.contains("pg\t苹果\t0\t21\n"))
try list.merge("pg\t苹果\n", restoring: 22)
var copy = SyncBlacklist()
try copy.merge(list.text)
precondition(copy.text == list.text && copy.text.contains("pg\t苹果\t-1\t22\n"))
""",
        encoding="utf-8",
    )
    binary = tmp_path / "wire"
    subprocess.run(
        [
            swift,
            "-swift-version",
            "6",
            SYNC / "SyncProtocol.swift",
            driver,
            "-o",
            binary,
        ],
        check=True,
    )
    subprocess.run([binary], check=True)


def test_real_rime_snapshot_exchange(tmp_path):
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
        f'"{SYNC / "RimeSnapshots.cpp"}" "{dll.with_suffix(".lib")}" '
        "/link /export:tinypy_sync_snapshots /out:bridge.dll\n",
        encoding="ascii",
    )
    subprocess.run(["cmd", "/d", "/c", script], cwd=tmp_path, check=True)
    env = dict(
        os.environ, TINYPY_LIBRIME_DLL=str(dll), TINYPY_RIME_USER_DIR=str(tmp_path)
    )

    def run(mode, root):
        subprocess.run(
            [sys.executable, "-B", __file__, mode, root],
            cwd=tmp_path,
            env=env,
            check=True,
        )

    def exchange(root):
        (root / ".tinypy-sync/requested").touch()
        run("exchange", root)
        device = (root / ".tinypy-sync/device").read_text()
        return root / "sync" / device / SNAPSHOT

    first, second = tmp_path / "first", tmp_path / "second"
    for root in first, second:
        (root / ".tinypy-sync").mkdir(parents=True)
        run("seed", root)
    peer = exchange(first)
    pending = second / ".tinypy-sync/pending/peer" / SNAPSHOT
    pending.parent.mkdir(parents=True)
    shutil.copyfile(peer, pending)
    merged = exchange(second)
    assert not pending.exists()
    text = merged.read_text(encoding="utf-8")
    assert "first_word" in text and "second_word" in text
    pending.write_text(text.replace("rime_ice", "../other"), encoding="utf-8")
    (second / ".tinypy-sync/requested").touch()
    run("reject", second)
    assert pending.exists() and (second / ".tinypy-sync/requested").exists()


if __name__ == "__main__":
    mode, folder = sys.argv[1:]
    if mode == "seed":
        from test_w22_librime_merge import _import_seed

        _import_seed(Path(folder), f"{Path(folder).name}_word\tabc\t10\n", Path.cwd())
    else:
        with os.add_dll_directory(str(Path(os.environ["TINYPY_LIBRIME_DLL"]).parent)):
            lib = ctypes.CDLL(str(Path.cwd() / "bridge.dll"))
            sync = lib.tinypy_sync_snapshots
            sync.restype = ctypes.c_bool
            sync.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            assert sync(os.fsencode(Path.cwd()), os.fsencode(folder)) == (
                mode == "exchange"
            )
