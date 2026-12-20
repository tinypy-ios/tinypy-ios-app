"""Run the production Swift client against a scripted loopback peer on macOS."""

import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SYNC = Path(__file__).resolve().parents[2] / "src/Sync"
SWIFT = shutil.which("swiftc")


@pytest.mark.skipif(
    sys.platform != "darwin" or not SWIFT, reason="macOS Swift 6 required"
)
def test_exchange_and_conflict(tmp_path):
    driver = tmp_path / "Driver.swift"
    driver.write_text(
        r"""
import Foundation

let appGroupAvailable = true
let appGroup = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let appGroupData = appGroup.appendingPathComponent("data")

@main
struct Driver {
  static func main() async throws {
    defer { UserDefaults.standard.removePersistentDomain(forName: CommandLine.arguments[3]) }
    let server = CommandLine.arguments[2]
    let file = SyncFiles()
    let first = await TinyPyRimeSyncClient.run(server)
    precondition(first.hasPrefix("已同步删词"), first)
    try file.write("本地\tbd\n", to: "custom_phrase.txt")
    let second = await TinyPyRimeSyncClient.run(server)
    precondition(second.hasPrefix("已同步删词"), second)
    let client = try SyncTransport(SyncProtocol.origin(server))
    defer { client.session.invalidateAndCancel() }
    let redirect = try? await client.send("/redirect")
    precondition(redirect == nil)
  }
}
""",
        encoding="utf-8",
    )
    sources = [SYNC / "SyncProtocol.swift", SYNC / "SyncTransport.swift"]
    for name in ("SyncFiles.swift", "TinyPyRimeSyncClient.swift"):
        source = (SYNC / name).read_text(encoding="utf-8")
        # Replace only the host app's import and preference domain.
        source = source.replace("import SwiftUtil", "").replace(
            "UserDefaults.standard",
            "UserDefaults(suiteName: CommandLine.arguments[3])!",
        )
        (tmp_path / name).write_text(source, encoding="utf-8")
        sources.append(tmp_path / name)
    binary = tmp_path / "exchange"
    subprocess.run(
        [SWIFT, "-swift-version", "6", *sources, driver, "-o", binary], check=True
    )
    group = tmp_path / "group"
    root = group / "data/rime"
    root.mkdir(parents=True)
    (root / "voice_hotwords.txt").write_text("极空间\n", encoding="utf-8")
    calls = []
    script = [
        ("POST", "/api/rime/deleted-phrases", 200, "pg\t苹果\t-1\t40\n", "del"),
        ("GET", "/api/rime/custom-phrase", 200, "原始\tys\n", "old"),
        ("GET", "/voice_hotwords.txt", 200, "TinyPY\n", "words"),
        ("POST", "/api/hotwords", 200, '{"etag":"hw"}', None),
        (
            "GET",
            "/api/rime/userdb",
            200,
            '{"devices":[{"id":"win","etag":"db"}]}',
            None,
        ),
        (
            "GET",
            "/api/rime/userdb/win/rime_ice.userdb.txt",
            200,
            "# Rime user dictionary\n#@/db_name\trime_ice\n",
            "db",
        ),
        ("GET", "/api/rime/deleted-phrases", 304, "", "del"),
        ("POST", "/api/rime/custom-phrase", 409, "", None),
        ("GET", "/api/rime/custom-phrase", 200, "对方\tdf\n", "new"),
        ("POST", "/api/rime/custom-phrase", 200, '{"etag":"merged"}', None),
        ("GET", "/voice_hotwords.txt", 304, "", "hw"),
        ("GET", "/api/rime/userdb", 200, '[{"id":"win","etag":"db"}]', None),
        ("GET", "/redirect", 307, "", None),
    ]

    class Peer(BaseHTTPRequestHandler):
        def do_GET(self):
            data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            index = len(calls)
            calls.append((self.command, self.path, self.headers, data.decode()))
            if index >= len(script):
                self.send_error(400)
                return
            _, _, status, body, tag = script[index]
            self.send_response(status)
            if tag:
                self.send_header("ETag", tag)
            if status == 307:
                self.send_header("Location", "/forbidden")
            self.end_headers()
            self.wfile.write(body.encode())

        do_POST = do_GET

    with HTTPServer(("127.0.0.1", 0), Peer) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            address = f"http://127.0.0.1:{server.server_port}"
            subprocess.run(
                [binary, group, address, f"sy20.{tmp_path.name}.{server.server_port}"],
                check=True,
                timeout=45,
            )
        finally:
            server.shutdown()
            thread.join()
    assert [item[:2] for item in calls] == [item[:2] for item in script]
    assert calls[3][3] == "TinyPY\n极空间\n"
    assert calls[6][2]["If-None-Match"] == "del"
    assert calls[7][2]["If-Match"] == "old"
    assert calls[9][2]["If-Match"] == "new"
    assert calls[9][3] == "对方\tdf\n本地\tbd\n"
    assert (root / "custom_phrase.txt").read_text() == calls[9][3]
    assert (root / "voice_hotwords.txt").read_text() == calls[3][3]
    assert "pg\t苹果\t-1\t40" in (root / "deleted_phrases.tsv.incoming").read_text()
    assert (root / ".tinypy-sync/pending/win/rime_ice.userdb.txt").is_file()
