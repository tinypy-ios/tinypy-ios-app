"""Round 11: every read of the host's text field is behind an Objective-C @try.

Crash report of 2026-12-04 (iOS 27 simulator, e2e 47416497103, typing 1): a keyboard process
18 seconds old trapped in viewWillAppear. The registers show the unwinder's landing pad inside
currentDocumentIdentifier(): -[proxy documentIdentifier] threw an Objective-C exception, and
Swift (built with C++ interop) traps on one. The traits had the same failure a day earlier
(test_r10_safe_traits.py). The source is checked by reading it (no Swift compiler on the host).
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KEYBOARD = ROOT / "keyboard"
CONTROLLER = KEYBOARD / "KeyboardViewController.swift"
HELPER = KEYBOARD / "SafeInputTraits.mm"
HEADER = KEYBOARD / "SafeInputTraits.h"

READS = {
    "TinyPYSafeDocumentIdentifier": "documentIdentifier",
    "TinyPYSafeTextBefore": "documentContextBeforeInput",
    "TinyPYSafeTextSelected": "selectedText",
    "TinyPYSafeTextAfter": "documentContextAfterInput",
}


def without_comments(source: str) -> str:
    return re.sub(r"//[^\n]*", "", source)


def test_no_swift_file_of_the_keyboard_reads_the_host_field_directly() -> None:
    sources = sorted(KEYBOARD.glob("*.swift"))
    assert CONTROLLER in sources
    for path in sources:
        code = without_comments(path.read_text(encoding="utf-8"))
        for member in READS.values():
            assert not re.search(rf"textDocumentProxy\s*\??\s*\.\s*{member}\b", code), (
                path.name,
                member,
            )
        # The old route to the identifier: a selector performed from Swift.
        assert 'NSSelectorFromString("documentIdentifier")' not in code, path.name
        assert ".perform(" not in code, path.name


def test_each_helper_is_called_in_one_swift_function() -> None:
    code = without_comments(CONTROLLER.read_text(encoding="utf-8"))
    for helper in READS:
        assert code.count(f"{helper}(textDocumentProxy)") == 1, helper
        assert f"hostRead({helper}(textDocumentProxy))" in code, helper
    assert 'hostRead(TinyPYSafeDocumentIdentifier(textDocumentProxy)) ?? ""' in code


def test_a_failed_read_is_logged_a_few_times_not_on_every_poll() -> None:
    source = CONTROLLER.read_text(encoding="utf-8")
    start = source.index("  private func hostRead(")
    body = source[start : source.index("\n  }\n", start)]
    changed = body.index("if failures != Self.proxyReadFailuresLogged {")
    limited = body.index("if failures <= 3 || failures % 100 == 0 {")
    assert changed < body.index("Self.proxyReadFailuresLogged = failures") < limited
    assert (
        limited
        < body.index("FCITX_INFO(")
        < body.index('logLatency("host_read_failed")')
    )
    assert body.rstrip().endswith("return value")
    assert "private static var proxyReadFailuresLogged: UInt = 0" in source


def test_every_helper_reads_inside_the_guard() -> None:
    code = without_comments(HELPER.read_text(encoding="utf-8"))
    guard = code[code.index("static NSString *guardedRead(") :]
    guard = guard[: guard.index("\n}\n")]
    start = guard.index("@try {")
    caught = guard.index("} @catch (NSException *exception) {")
    anything = guard.index("} @catch (...) {")
    assert start < guard.index("return read();") < caught < anything
    assert (
        anything < guard.index("proxyReadFailures += 1;") < guard.index("return nil;")
    )

    for helper, member in READS.items():
        body = code[
            code.index(f"NSString *{helper}(id<UITextDocumentProxy> proxy) {{") :
        ]
        body = body[: body.index("\n}\n")]
        assert body.count("guardedRead(") == 1, helper
        assert body.index("guardedRead(") < body.index(f"[proxy {member}]"), helper
        assert code.count(f"[proxy {member}]") == 1, member
    # UIKit can hand back nil, or something that is not a UUID, for the identifier.
    identifier = code[code.index("NSString *TinyPYSafeDocumentIdentifier(") :]
    assert identifier.index("isKindOfClass:[NSUUID class]") < identifier.index(
        "UUIDString"
    )
    assert "@throw" not in code and "@finally" not in code


def test_the_header_declares_what_swift_calls() -> None:
    header = HEADER.read_text(encoding="utf-8")
    inside_c = header.index('extern "C" {')
    for helper in READS:
        declaration = f"NSString *_Nullable {helper}(id<UITextDocumentProxy> proxy);"
        assert inside_c < header.index(declaration), helper
    assert "unsigned long TinyPYProxyReadFailures(void);" in header
    assert (
        "unsigned long TinyPYProxyReadFailures(void) { return proxyReadFailures; }"
        in (HELPER.read_text(encoding="utf-8"))
    )
