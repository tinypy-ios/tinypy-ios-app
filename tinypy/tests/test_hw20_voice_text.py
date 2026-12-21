"""Run production voice rules under Swift 6 and verify app packaging on Windows."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src"
VOICE = SRC / "VoiceText"
TABLE = VOICE / "char_pinyin.tsv"


def test_voice_bundle():
    data = TABLE.read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(data).hexdigest() == (
        "521654e9ad5be2e09f228a93a1e62220b5ff2decc2c6175fb4eb731adadd0d18"
    )
    rows = dict(line.split("\t") for line in data.decode().splitlines()[1:])
    assert rows["了"].split() == ["le", "liao"]
    assert rows["极"] == rows["集"] and rows["卖"] == rows["迈"]
    cmake = (SRC / "CMakeLists.txt").read_text()
    common_cmake = (SRC.parent / "common" / "CMakeLists.txt").read_text()
    combined_cmake = cmake + "\n" + common_cmake
    assert "VoiceTextSettingsView.swift" in cmake
    for path in VOICE.glob("*.swift"):
        assert path.relative_to(SRC).as_posix() in combined_cmake
    assert (
        'copy_to(app copy "${CMAKE_CURRENT_SOURCE_DIR}/VoiceText/char_pinyin.tsv"'
        in cmake
    )
    assert '"-framework Security"' in cmake


def test_storage_and_transport():
    store = (VOICE / "VoiceTextStore.swift").read_text()
    for name in (
        "fillerCleanEnabled",
        "privatePolishEnabled",
        "privatePolishUrl",
        "privatePolishModel",
    ):
        assert f'"tinypy.voice.{name}"' in store
    assert 'appGroupData.appendingPathComponent("rime", isDirectory: true)' in store
    assert "writingItemAt: appGroup" in store
    assert "wordsLimit = 64 * 1024" in store
    assert "kSecAttrAccessibleWhenUnlockedThisDeviceOnly" in store
    assert "kSecAttrAccessGroup" in store
    assert "TinyPYAppGroupIdentifier" in store
    assert "UserDefaults(suiteName: group)" in store
    client = (VOICE / "PrivatePolish.swift").read_text()
    assert "willPerformHTTPRedirection" in client and "completionHandler(nil)" in client
    assert "delegate: NoRedirect()" in client
    assert "timeoutIntervalForResource = request.timeoutInterval + 3" in client
    assert "data.count < TinyPyVoicePolish.maxResponseBytes" in client
    assert "URLError(.userAuthenticationRequired)" in client
    pipeline = (VOICE / "VoiceTextPipeline.swift").read_text()
    assert "static func process(_ text: String) async -> String" in pipeline
    assert "defaults.bool(forKey: VoiceTextStore.enabled)" in pipeline


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("呃，那个，就是说，明天三点开会", "明天三点开会"),
        ("那个那个项目已经完成了", "那个项目已经完成了"),
        ("我我我不想去", "我不想去"),
        ("嗯，明天不去，嗯。", "明天不去。"),
        ("我觉得嗯明天可以", "我觉得明天可以"),
        ("我就是喜欢那个地方", "我就是喜欢那个地方"),
    ],
)
def test_production_cleanup_patterns(raw, expected):
    # Exercise the actual ICU patterns' portable subset even without swiftc.
    src = (VOICE / "TinyPyVoicePolish.swift").read_text()
    body = src.split("var out = trimmed")[1].split("let punctOnly")[0]
    adjacent = re.search(r'let adjacent = #"(.*?)"#', body)[1]
    body = body.replace(r"\(adjacent)", adjacent)
    rules = re.findall(r'pattern: #?"(.*?)"#?,\s*template: "(.*?)"', body)
    assert len(rules) == 13
    for pattern, replacement in rules:
        raw = re.sub(pattern, replacement.replace("$1", r"\g<1>"), raw)
    assert raw.strip() == expected


def test_voice_swift(tmp_path):
    compiler = shutil.which("swiftc")
    if not compiler or sys.platform != "darwin":
        pytest.skip("requires macOS Foundation and swiftc")
    fixture = tmp_path / "VoiceChecks.swift"
    fixture.write_text(SWIFT, encoding="utf8")
    binary = tmp_path / "voice-tests"
    sources = [p for p in VOICE.glob("*.swift") if p.name != "VoiceTextStore.swift"]
    subprocess.run(
        [
            compiler,
            "-swift-version",
            "6",
            "-parse-as-library",
            *sources,
            fixture,
            "-o",
            binary,
        ],
        check=True,
        timeout=90,
        env={**os.environ, "MACOSX_DEPLOYMENT_TARGET": "13.0"},
    )
    subprocess.run([binary, TABLE], check=True, timeout=15)


SWIFT = r"""
import Foundation

@main struct Checks {
  static func main() async throws {
    typealias HW = TinyPyVoiceHotwords
    typealias P = TinyPyVoicePolish
    let table = try HW.loadTable(URL(fileURLWithPath: CommandLine.arguments[1]))
    precondition(HW.fileName == "voice_hotwords.txt")
    precondition(HW.normalizeLines("a\r\nb\r\r") == "a\nb\n")
    func check(_ rules: String, _ input: String, _ expected: String) throws {
      let output = try HW(rules, table: table).apply(input)
      precondition(output == expected, "\(input) -> \(output), expected \(expected)")
    }
    try check("# x\n// y\ngic=Geneseeq\n极空间\n迈胜\nFishTank",
              "今天用 GIC 和 fish tank 备份到集空件以及卖生",
              "今天用 Geneseeq 和 FishTank 备份到极空间以及迈胜")
    try check("gic=$1", "magic GIC gic9", "magic $1 gic9")
    try check("放了科=放疗科", "放了科和放疗科", "放疗科和放疗科")
    try check("放了科=门诊", "放疗科", "门诊")
    try check("南京市", "蓝金市", "南京市")
    try check("方先生", "凡先生", "方先生")
    try check("南京\n方先", "蓝京凡先", "蓝京凡先")
    try check("深圳\n陈年\n搜寻", "森镇成年收寻", "深圳陈年搜寻")
    try check("FishTank\nABC", "fishtank xFishTank fi shtank abc", "FishTank xFishTank fi shtank abc")
    try check("极空\n极空间", "集空件", "极空间")
    precondition(P.cleanSpokenFillers("呃，那个，就是说，明天三点开会") == "明天三点开会")
    precondition(P.cleanSpokenFillers("那个那个项目已经完成了") == "那个项目已经完成了")
    precondition(P.cleanSpokenFillers("我我我不想去") == "我不想去")
    for text in ["嗯好的", "患者出现呃逆症状", "嗯哼，我知道了", "呃嗯呃嗯", "我就是喜欢那个地方"] {
      precondition(P.cleanSpokenFillers(text) == text)
    }
    for host in ["10.0.0.1", "172.16.0.1", "172.31.255.255", "192.168.1.8", "100.64.0.0",
                 "100.127.255.255", "mac.local", "https://one.two.ts.net", "MAC.LOCAL:8080"] {
      precondition(PrivatePolish.endpoint(host)?.path == "/v1/chat/completions", host)
    }
    for host in ["10.0.0.1.evil.com", "10.0.0.1@evil.com", "evil.com@10.1.2.3", "127.0.0.1",
                 "10.1.1.256", "10.1", "010.0.0.1", "100.63.255.255", "100.128.0.0",
                 "172.15.0.1", "172.32.0.1", "192.169.0.1", "evil.com", "x.local.evil.com",
                 "x.ts.net.evil.org", "ts.net", ".local", "a..local", "bad-.local", "[::1]",
                 "one.two.ts.net", "http://one.two.ts.net", "http://one.two.ts.net:8080",
                 "https://10.0.0.1:65536", "ftp://a.local", "10.0.0.1#@bad", "10.0.0.1%2eevil.com",
                 "10.0.0.1\\@evil.org", "a.local:0", "10.0.0.1?url=http://evil.org"] {
      precondition(PrivatePolish.endpoint(host) == nil, host)
    }
    precondition(PrivatePolish.needsHTTPS("one.two.ts.net"))
    precondition(PrivatePolish.needsHTTPS("http://one.two.ts.net:8080"))
    precondition(!PrivatePolish.needsHTTPS("https://one.two.ts.net"))
    precondition(!PrivatePolish.needsHTTPS("evil.com"))
    precondition(!PrivatePolish.needsHTTPS("ftp://one.two.ts.net"))
    let url = PrivatePolish.endpoint("https://host.ts.net/v1/")!
    precondition(url.absoluteString == "https://host.ts.net/v1/chat/completions")
    let request = try PrivatePolish(url: url, model: "test", key: "secret")
      .request("请问明天几点开会", vocabulary: ["FishTank"])
    precondition(request.value(forHTTPHeaderField: "Authorization") == "Bearer secret")
    precondition(request.httpMethod == "POST" && request.timeoutInterval > 5)
    precondition(P.computeDynamicReadTimeoutSec(charCount: 5000) == 20)
    let reply = #"{ "choices":[{"message":{"content":"<think>hidden</think>{\"cleaned_text\":\"明天见。\"}"}}]}"#
    let extracted = try PrivatePolish.candidate(Data(reply.utf8))
    precondition(extracted == "明天见。")
    precondition(P.extractCleanedText("```json\n{\"cleaned_text\":\"明天见。\"}\n```") == "明天见。")
    let question = "请问我应该新开一个会话还是继续当前会话"
    for bad in ["建议你新开一个会话来继续。", "抱歉，无法回答。", "今晚去公园散步", "   ",
                String(repeating: "新开会话", count: 40)] {
      precondition(!P.isSanePolish(rawText: question, polishedText: bad))
    }
    precondition(!P.isSanePolish(rawText: "明天不要发邮件", polishedText: "明天要发邮件。"))
    precondition(P.isSanePolish(rawText: question, polishedText: question + "？"))
    precondition(P.isSanePolish(rawText: "明天下午开会不对改成后天三点", polishedText: "后天三点。"))
    let hw = HW("gic=Geneseeq", table: table)
    let raw = "呃，今天用 gic"
    let local = "今天用 Geneseeq"
    let disabled = await VoiceTextPipeline.run(raw, hotwords: hw, clean: true, enabled: false) {
      _, _ in fatalError()
    }
    precondition(disabled == local)
    let ok = await VoiceTextPipeline.run(raw, hotwords: hw, clean: true, enabled: true) {
      text, vocabulary in
      precondition(text == local && vocabulary == ["Geneseeq"])
      return text + "。"
    }
    precondition(ok == local + "。")
    for code in [URLError.timedOut, URLError.cannotConnectToHost, URLError.cancelled] {
      let failed = await VoiceTextPipeline.run(raw, hotwords: hw, clean: true, enabled: true) {
        _, _ in throw URLError(code)
      }
      precondition(failed == local)
    }
    let refused = await VoiceTextPipeline.run(raw, hotwords: hw, clean: true, enabled: true) {
      _, _ in "抱歉，无法回答。"
    }
    precondition(refused == local)
    let slow = await VoiceTextPipeline.run(
      raw, hotwords: hw, clean: true, enabled: true, polishTimeout: 0.05
    ) { _, _ in
      try await Task.sleep(nanoseconds: 2_000_000_000)
      return "太晚了。"
    }
    precondition(slow == local)
    // Major 7: deduplicated rules, rule cap, and bounded expansion fallback to original text.
    let dupRules = Array(repeating: "甲=甲甲", count: 25).joined(separator: "\n")
    let dupHW = HW(dupRules, table: table)
    precondition(dupHW.rules.directed.count == 1)
    let deduplicated = try dupHW.apply("甲")
    precondition(deduplicated == "甲甲")
    let chain = [
      "甲=乙乙", "乙=丙丙", "丙=丁丁", "丁=戊戊", "戊=己己",
      "己=庚庚", "庚=辛辛", "辛=壬壬", "壬=癸癸", "癸=子子",
    ].joined(separator: "\n")
    let chained = try HW(chain, table: table).apply("甲")
    precondition(chained == "甲")
    let giantRule = "甲=" + String(repeating: "乙", count: 400)
    let giant = try HW(giantRule, table: table).apply("甲")
    precondition(giant == "甲")
    let manyRules = (0..<600).map { "w\($0)=r\($0)" }.joined(separator: "\n")
    precondition(HW(manyRules, table: table).rules.directed.count <= HW.maxRuleCount)
    // Major 4: runWithOutcome reports failure reason while returning local text.
    let authFail = await VoiceTextPipeline.runWithOutcome(
      raw, hotwords: hw, clean: true, enabled: true
    ) { _, _ in throw URLError(.userAuthenticationRequired) }
    precondition(authFail.text == local && authFail.failureReason != nil)
    let okOutcome = await VoiceTextPipeline.runWithOutcome(
      raw, hotwords: hw, clean: true, enabled: true
    ) { text, _ in text + "。" }
    precondition(okOutcome.text == local + "。" && okOutcome.failureReason == nil)
  }
}
"""
