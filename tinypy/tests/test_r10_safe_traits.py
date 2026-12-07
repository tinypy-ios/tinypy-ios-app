"""Round 10: the return key and keyboard type are read behind an Objective-C @try.

Three crash reports of 2026-12-03 (iOS 27 simulator) end in one line of viewWillAppear, the
read of the proxy's returnKeyType: twice UIKit threw an Objective-C exception, which Swift
cannot unwind, and once it touched freed memory. The Swift and the build files are checked by
reading the source (no Swift compiler on the host).
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KEYBOARD = ROOT / "keyboard"
CONTROLLER = KEYBOARD / "KeyboardViewController.swift"
HELPER = KEYBOARD / "SafeInputTraits.mm"
HEADER = KEYBOARD / "SafeInputTraits.h"
MODULE_MAP = KEYBOARD / "module.modulemap"
CMAKE = KEYBOARD / "CMakeLists.txt"

TRAITS = ("returnKeyType", "keyboardType")


def swift_function(source: str, signature: str) -> str:
    """The text of a function from `signature` to the next declaration at its indentation."""
    start = source.index(signature)
    indent = len(signature) - len(signature.lstrip())
    following = re.compile(
        rf"\n {{{indent}}}(?://|@|private |public |override |func |struct |var |let |deinit)"
    )
    end = following.search(source, start + len(signature))
    return source[start : end.start() if end else len(source)]


def without_comments(source: str) -> str:
    return re.sub(r"//[^\n]*", "", source)


def controller() -> str:
    return CONTROLLER.read_text(encoding="utf-8")


# No direct read is left


def test_no_swift_file_of_the_keyboard_reads_a_trait_from_the_proxy() -> None:
    """Any member access would do it: `textDocumentProxy.keyboardType`, with or without
    `self.`, on one line or split after the dot."""
    sources = sorted(KEYBOARD.glob("*.swift"))
    assert CONTROLLER in sources and len(sources) >= 5

    for path in sources:
        source = path.read_text(encoding="utf-8")
        for trait in TRAITS:
            assert not re.search(
                rf"textDocumentProxy\s*\??\s*\.\s*{trait}\b", source
            ), (
                path.name,
                trait,
            )


def test_the_helper_is_called_in_one_place() -> None:
    source = controller()

    assert source.count("TinyPYSafeInputTraits(") == 1
    read = swift_function(source, "  private func readInputTraits(")
    assert "let traits = TinyPYSafeInputTraits(textDocumentProxy)" in read
    assert read.startswith("  private func readInputTraits() -> TinyPYInputTraits? {")
    # The only other Swift files of the keyboard do not touch the helper at all.
    for path in KEYBOARD.glob("*.swift"):
        if path != CONTROLLER:
            assert "TinyPYSafeInputTraits" not in path.read_text(encoding="utf-8")


def test_a_failed_read_is_logged_once_and_reported_as_nil() -> None:
    read = swift_function(controller(), "  private func readInputTraits(")

    ok = read.index("if traits.ok {")
    assert read.index("inputTraitsReadFailed = false", ok) < read.index("return traits")
    logged = read.index("if !inputTraitsReadFailed {")
    assert (
        logged < read.index("inputTraitsReadFailed = true") < read.index("FCITX_INFO(")
    )
    assert read.count("FCITX_INFO(") == 1
    assert "TinyPYInputTraitsFailure()" in read
    assert read.rstrip().endswith("return nil\n  }")


# The helper


def test_the_helper_reads_both_traits_inside_try_and_catches_everything() -> None:
    helper = HELPER.read_text(encoding="utf-8")
    code = without_comments(helper)

    body = code[code.index("TinyPYInputTraits TinyPYSafeInputTraits(") :]
    start = body.index("@try {")
    caught = body.index("} @catch (NSException *exception) {")
    anything = body.index("} @catch (...) {")
    assert start < caught < anything
    for trait in TRAITS:
        # Both properties are optional in UITextInputTraits.
        responds = body.index(f"[proxy respondsToSelector:@selector({trait})]")
        assert start < responds < body.index(f"[proxy {trait}]") < caught, trait
    assert (
        code.count("[proxy returnKeyType]") == code.count("[proxy keyboardType]") == 1
    )
    # Success is recorded last, so a throw in either read leaves ok false.
    assert body.index("[proxy keyboardType]") < body.index("read.ok = true;") < caught
    assert "{false, false, false, UIReturnKeyDefault," in body
    # Nothing is thrown on from the handlers.
    assert "@throw" not in code and "@finally" not in code


def test_the_helper_says_what_it_does_not_cover() -> None:
    helper = HELPER.read_text(encoding="utf-8")

    assert "EXC_BAD_ACCESS" in helper
    assert "cannot\n// be caught here" in helper


def test_the_header_is_what_swift_imports() -> None:
    header = HEADER.read_text(encoding="utf-8")

    assert "#import <UIKit/UIKit.h>" in header
    assert (
        "TinyPYInputTraits TinyPYSafeInputTraits(id<UITextDocumentProxy> proxy);"
        in header
    )
    assert "const char *TinyPYInputTraitsFailure(void);" in header
    for field in (
        "bool ok;",
        "bool hasReturnKeyType;",
        "bool hasKeyboardType;",
        "UIReturnKeyType returnKeyType;",
        "UIKeyboardType keyboardType;",
    ):
        assert field in header, field
    # C linkage: the implementation is Objective-C++ and Swift imports with C++ interop.
    assert header.index('extern "C" {') < header.index(
        "typedef struct TinyPYInputTraits {"
    )
    assert '#import "SafeInputTraits.h"' in HELPER.read_text(encoding="utf-8")

    module_map = MODULE_MAP.read_text(encoding="utf-8")
    assert re.fullmatch(
        r'module TinyPYSafeTraits \{\s*header "SafeInputTraits\.h"\s*\}\s*', module_map
    )
    assert re.search(r"^import TinyPYSafeTraits$", controller(), re.MULTILINE)


def test_the_helper_is_a_library_linked_into_the_keyboard_target() -> None:
    cmake = CMAKE.read_text(encoding="utf-8")

    # The extension target stays Swift only; the Objective-C++ file is a C++ library of its own.
    target = cmake[cmake.index("add_executable(${extension} MACOSX_BUNDLE") :]
    sources = re.sub(r"#[^\n]*", "", target[: target.index("\n    )")])
    listed = re.findall(r'"\$\{PROJECT_SOURCE_DIR\}/keyboard/([\w.]+)"', sources)
    assert "KeyboardViewController.swift" in listed
    assert all(name.endswith(".swift") for name in listed), listed
    for name in listed:
        assert (KEYBOARD / name).is_file(), name

    library = cmake[cmake.index("add_library(TinyPYSafeTraits STATIC") :]
    assert "keyboard/SafeInputTraits.mm" in library[: library.index("\n        )")]
    assert "if (NOT TARGET TinyPYSafeTraits)" in cmake
    link = cmake[cmake.index("target_link_libraries(${extension}") :]
    assert "TinyPYSafeTraits" in link[: link.index("\n    )")]
    # The module map is found through the include directory the target already has.
    includes = cmake[cmake.index("target_include_directories(${extension} PRIVATE") :]
    assert '"${PROJECT_SOURCE_DIR}/keyboard"' in includes[: includes.index("\n    )")]


# Where the traits are read


def test_view_will_appear_does_not_read_the_traits() -> None:
    appear = swift_function(controller(), "  override func viewWillAppear(")
    code = without_comments(appear)

    assert code.count("super.viewWillAppear(animated)") == 1
    after_super = code.index("super.viewWillAppear(animated)")
    # The read crashed here (freed memory inside UIKit); viewDidAppear does it.
    for name in ("readInputTraits", "refreshInputTraits", "TinyPYSafeInputTraits"):
        assert name not in code, name
    assert not re.search(r"textDocumentProxy\.(returnKeyType|keyboardType)", code)
    # Nothing that shows a return key or a layer runs before super either.
    for name in (
        "readInputTraits",
        "refreshInputTraits",
        "applyReturnKeyType",
        "updateDisplayModeForInputTraits",
        "TinyPYSafeInputTraits",
        "setReturnKeyType",
    ):
        assert name not in code[:after_super], name
    assert "applyCachedInputTraits()" in code
    assert "vm.clearInputPanel()" in code
    assert "startDocumentPolling()" not in code
    assert "answerFullAccessProbe(" not in code
    assert "2026-12-03" in appear and "iOS 27" in appear


def test_the_rest_of_view_will_appear_keeps_its_order() -> None:
    code = without_comments(
        swift_function(controller(), "  override func viewWillAppear(")
    )

    steps = [
        "acceptsFcitxCommands = false",
        "SwiftFrontend.setClient(self)",
        "installHostingController()",
        "noteStorageModeChange()",
        "Task { await vm.refreshClipboard() }",
        "super.viewWillAppear(animated)",
        "applyCachedInputTraits()",
        "vm.clearInputPanel()",
        'removeFile(appGroupTmp.appendingPathComponent("\\(Self.keyboard).reload"))',
        'logLatency("view_will_appear_finished")',
    ]
    positions = [code.index(step) for step in steps]
    assert positions == sorted(positions)
    # Clipboard monitoring waits for the engine's thread: it starts once the keyboard is shown.
    assert "startClipboardMonitoring()" not in code
    shown = swift_function(controller(), "  override func viewDidAppear(")
    for step in (
        "super.viewDidAppear(animated)",
        "hasAppearedForCurrentAppearance = true",
        "currentDocumentIdentifier()",
        "refreshInputTraits()",
        "startDocumentPolling()",
        "answerFullAccessProbe(hostTextBefore())",
        "startClipboardMonitoring()",
        "replayQueuedInputEvents()",
    ):
        assert step in shown
    assert shown.index("refreshInputTraits()") < shown.index("startDocumentPolling()")
    assert shown.index("answerFullAccessProbe(hostTextBefore())") < shown.index(
        "replayQueuedInputEvents()"
    )


def test_the_traits_are_read_again_once_shown_and_after_a_failure() -> None:
    source = controller()

    refresh = swift_function(source, "  private func refreshInputTraits(")
    assert (
        refresh.index("let traits = readInputTraits()")
        < refresh.index("applyReturnKeyType(traits)")
        < refresh.index("updateDisplayModeForInputTraits(traits)")
    )
    did_appear = swift_function(source, "  override func viewDidAppear(")
    assert did_appear.index("super.viewDidAppear(animated)") < did_appear.index(
        "refreshInputTraits()"
    )
    changed = swift_function(source, "  override func textDidChange(")
    assert "guard hasAppearedForCurrentAppearance else { return }" in changed
    # Only after a failure: a read at every text change would add exposure, not remove it.
    retry = (
        "if hostingController != nil, "
        "inputTraitsReadFailed || inputTraitsState?.wasRead == false {\n"
        "      refreshInputTraits()"
    )
    assert retry in changed and changed.count("refreshInputTraits()") == 1
    # A new appearance logs its own failure.
    disappear = swift_function(source, "  override func viewWillDisappear(")
    assert "inputTraitsReadFailed = false" in disappear


def test_first_frame_events_wait_for_view_did_appear_and_replay() -> None:
    source = controller()
    did_appear = swift_function(source, "  override func viewDidAppear(")
    key = swift_function(source, "  public func keyPressed(")
    forward = swift_function(source, "  public func forwardKey(")

    assert "private enum QueuedInputEvent" in source
    assert "queuedInputEvents = [QueuedInputEvent]()" in source
    assert "queuedInputEvents.append(.keyPressed(key, code, modifiers))" in key
    assert "queuedInputEvents.append(.forwardKey(key, code))" in forward
    assert "replayQueuedInputEvents()" in did_appear
    assert did_appear.index("answerFullAccessProbe(hostTextBefore())") < did_appear.index(
        "replayQueuedInputEvents()"
    )


def test_view_did_appear_records_the_will_appear_gap_publicly() -> None:
    source = controller()
    did_appear = swift_function(source, "  override func viewDidAppear(")

    assert "viewWillAppearUptimeNanoseconds = DispatchTime.now().uptimeNanoseconds" in source
    assert "event=view_did_appear_gap_ms t_ns=" in did_appear
    assert "delay_ms=\\(delayMilliseconds)" in did_appear
    assert 'notice("\\(gapLine, privacy: .public)")' in did_appear
    assert did_appear.index("super.viewDidAppear(animated)") < did_appear.index(
        "event=view_did_appear_gap_ms"
    )


def test_a_failed_read_keeps_what_is_known() -> None:
    source = controller()

    apply = swift_function(source, "  private func applyReturnKeyType(")
    failed = apply[
        apply.index("guard let traits else {") : apply.index("return\n    }")
    ]
    assert "if !Self.returnKeyTypeShown {" in failed
    assert "vm.setReturnKeyType(UIReturnKeyType.default)" in failed
    assert (
        "vm.setReturnKeyType(traits.hasReturnKeyType ? traits.returnKeyType : nil)"
        in apply
    )
    assert source.count("vm.setReturnKeyType(") == 3

    mode = swift_function(source, "  private func updateDisplayModeForInputTraits(")
    assert "if traits == nil && sameDocument { return }" in mode
    assert "keyboardType: knownKeyboardType(traits)," in mode
    assert "wasRead: traits != nil)" in mode
    # A correction switches to the numpad, but never resets the mode to the initial one.
    assert (
        mode.index(
            "let correctsFailedRead = sameDocument && previous?.wasRead == false"
        )
        < mode.index(
            "if correctsFailedRead && state.keyboardType != .numbersAndPunctuation { return }"
        )
        < mode.index("vm.setDisplayMode(")
    )
    known = swift_function(source, "  private func knownKeyboardType(")
    assert "guard let traits, traits.hasKeyboardType else { return nil }" in known
    # The diagnostic sheet shows "nil" for a type that could not be read.
    info = swift_function(source, "  public func currentDocumentInfo(")
    assert "keyboardTypeDescription(knownKeyboardType(readInputTraits()))" in info
