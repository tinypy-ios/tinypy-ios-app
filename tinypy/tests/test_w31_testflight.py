import importlib.util
import plistlib
import re
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "signing" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


asc = load("asc")
load("identity")
release = load("release")


def test_testflight_build_number_is_date_prefixed_and_deterministic():
    assert release.testflight_build_number(42, 1) == "4201"
    assert release.testflight_build_number("000042", 2) == "4202"
    with pytest.raises(asc.SigningError, match="integer from 1"):
        release.testflight_build_number(0, 1)


def macho(minos=(16, 3, 0), platform=2):
    version = (minos[0] << 16) | (minos[1] << 8) | minos[2]
    header = struct.pack("<8I", 0xFEEDFACF, 0x0100000C, 0, 2, 1, 24, 0, 0)
    return header + struct.pack("<6I", 0x32, 24, platform, version, version, 0)


TOOLCHAIN = release.toolchain_keys("Xcode 27.1" + chr(10) + "Build version 27B74" + chr(10), "27.1", "24B70", "25B78")


def make_bundles(tmp_path, framework_info=None):
    app = tmp_path / "Fcitx5.app"
    extension = app / "PlugIns" / "Rime.appex"
    framework = app / "Frameworks" / "FcitxRuntime.framework"
    for bundle, executable in ((app, "Fcitx5"), (extension, "Rime"), (framework, "FcitxRuntime")):
        bundle.mkdir(parents=True, exist_ok=True)
        (bundle / executable).write_bytes(macho())
    base = {"CFBundleShortVersionString": "0.1.0", "CFBundleVersion": "0.1.0"}
    (app / "Info.plist").write_bytes(plistlib.dumps({**base, "CFBundleExecutable": "Fcitx5", "UILaunchScreen": "foo"}))
    (extension / "Info.plist").write_bytes(plistlib.dumps({**base, "CFBundleExecutable": "Rime"}))
    # The CI build's framework plist, as shipped in os64-signing-app of ci 46598211492.
    (framework / "Info.plist").write_bytes(plistlib.dumps(framework_info or {
        "CFBundleExecutable": "FcitxRuntime", "CFBundleIconFile": "", "CFBundleName": "",
        "CFBundlePackageType": "FMWK", "CFBundleVersion": "", "CFBundleShortVersionString": "",
        "CFBundleIdentifier": "app.tinypy.ios.FcitxRuntime"}))
    return app, extension, framework


def test_testflight_plists_add_the_keys_app_store_connect_requires(tmp_path):
    app, extension, framework = make_bundles(tmp_path)
    release.set_testflight_plists(app, extension, "4201", TOOLCHAIN)
    read = lambda bundle: plistlib.loads((bundle / "Info.plist").read_bytes())
    for bundle, package in ((app, "APPL"), (extension, "XPC!"), (framework, "FMWK")):
        info = read(bundle)
        assert info["CFBundleVersion"] == "4201"
        assert info["CFBundleShortVersionString"] == "0.1.0"
        assert info["CFBundlePackageType"] == package
        assert info["CFBundleInfoDictionaryVersion"] == "6.0"
        assert info["CFBundleSupportedPlatforms"] == ["iPhoneOS"]
        assert info["MinimumOSVersion"] == "16.3"
        assert info["DTSDKName"] == "iphoneos27.1" and info["DTXcode"] == "2710" and info["DTXcodeBuild"] == "27B74"
    for bundle in (app, extension):
        assert read(bundle)["ITSAppUsesNonExemptEncryption"] is False
        assert read(bundle)["UIDeviceFamily"] == [1]
        assert read(bundle)["UIRequiredDeviceCapabilities"] == ["arm64"]  # ITMS-90502 in run 46746039156
    assert "UIRequiredDeviceCapabilities" not in read(framework)
    assert read(app)["UILaunchScreen"] == {}
    framework_info = read(framework)
    assert framework_info["CFBundleName"] == "FcitxRuntime"
    assert "CFBundleIconFile" not in framework_info
    assert "UIDeviceFamily" not in framework_info and "ITSAppUsesNonExemptEncryption" not in framework_info


def test_testflight_plists_keep_values_the_build_already_set(tmp_path):
    app, extension, _ = make_bundles(tmp_path)
    info = plistlib.loads((app / "Info.plist").read_bytes())
    info.update({"MinimumOSVersion": "17.0", "UIDeviceFamily": [1, 2], "UILaunchScreen": {"UIColorName": "Launch"},
                 "ITSAppUsesNonExemptEncryption": True, "DTXcode": "2700"})
    (app / "Info.plist").write_bytes(plistlib.dumps(info))
    release.set_testflight_plists(app, extension, "4202", TOOLCHAIN)
    info = plistlib.loads((app / "Info.plist").read_bytes())
    assert info["MinimumOSVersion"] == "17.0" and info["UIDeviceFamily"] == [1, 2]
    assert info["UILaunchScreen"] == {"UIColorName": "Launch"}
    assert info["ITSAppUsesNonExemptEncryption"] is True and info["DTXcode"] == "2700"


def test_macho_min_os_and_toolchain_parsing(tmp_path):
    path = tmp_path / "bin"
    path.write_bytes(macho((17, 0, 1)))
    assert release.macho_min_os(path) == "17.0.1"
    path.write_bytes(macho(platform=7))
    with pytest.raises(asc.SigningError, match="not built for iOS devices"):
        release.macho_min_os(path)
    path.write_bytes(b"#!/bin/sh")
    with pytest.raises(asc.SigningError, match="not a thin 64-bit"):
        release.macho_min_os(path)
    assert release.xcode_number("16.2") == "1620" and release.xcode_number("27.1.1") == "2711"
    with pytest.raises(asc.SigningError, match="Xcode and iOS SDK"):
        release.toolchain_keys("no xcode here", "27.1", "24B70", "25B78")


def test_app_store_profile_requires_no_devices_and_preserves_group():
    profile = {
        "Entitlements": {
            "com.apple.security.application-groups": ["group.app.tinypy.ios"],
            "application-identifier": "TEAM123456.app.tinypy.ios",
            "com.apple.developer.team-identifier": "TEAM123456",
            "get-task-allow": False,
            "beta-reports-active": True,
        },
        "TeamIdentifier": ["TEAM123456"],
        "ApplicationIdentifierPrefix": ["TEAM123456"],
        "DeveloperCertificates": [b"cert"],
        "ExpirationDate": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).replace(
            year=2027,
        ),
    }
    assert release.app_store_profile_error(
        profile, "app.tinypy.ios", "group.app.tinypy.ios", "TEAM123456", b"cert"
    ) is None
    profile["ProvisionedDevices"] = ["UDID"]
    assert "devices" in release.app_store_profile_error(
        profile, "app.tinypy.ios", "group.app.tinypy.ios", "TEAM123456", b"cert"
    )


FIRST_PARTY_SOURCE_DIRS = (
    "src",
    "keyboard",
    "uipanel",
    "common",
    "iosfrontend",
    "iosnotifications",
    "ipc",
    "protocol",
    "tinypy",
)
FIRST_PARTY_SUFFIXES = {".swift", ".m", ".mm", ".c", ".cc", ".cpp", ".h", ".hpp"}
COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
REQUIRED_REASON_PATTERNS = {
    "NSPrivacyAccessedAPICategoryFileTimestamp": re.compile(
        r"\b(?:contentModificationDateKey|creationDateKey|fileModificationDate|fileCreationDate"
        r"|NSURLContentModificationDateKey|NSURLCreationDateKey|attributesOfItem"
        r"|getattrlist|getattrlistbulk|fgetattrlist|getattrlistat"
        r"|last_write_time)\b|\b(?:stat|fstat|lstat|fstatat)\s*\("
    ),
    "NSPrivacyAccessedAPICategorySystemBootTime": re.compile(
        r"\b(?:systemUptime|mach_absolute_time|mach_continuous_time)\b"
    ),
    "NSPrivacyAccessedAPICategoryDiskSpace": re.compile(
        r"\b(?:volumeAvailableCapacityKey|volumeAvailableCapacityForImportantUsageKey"
        r"|volumeAvailableCapacityForOpportunisticUsageKey|volumeTotalCapacityKey"
        r"|systemFreeSize|systemSize|NSFileSystemFreeSize|NSFileSystemSize"
        r"|attributesOfFileSystem)\b|\b(?:statfs|fstatfs|statvfs|fstatvfs)\s*\(|filesystem::space"
    ),
    "NSPrivacyAccessedAPICategoryActiveKeyboards": re.compile(r"\bactiveInputModes\b"),
    "NSPrivacyAccessedAPICategoryUserDefaults": re.compile(
        r"\b(?:UserDefaults|NSUserDefaults)\b|@AppStorage\b"
    ),
}
USER_DEFAULTS_STANDARD_RE = re.compile(r"\bUserDefaults\.standard\b|@AppStorage\b|\bNSUserDefaults\.standard\b")
USER_DEFAULTS_SUITE_RE = re.compile(r"\b(?:UserDefaults|NSUserDefaults)\s*\(\s*suiteName\s*:")
BOOT_TIME_ABSOLUTE_DATE_RE = re.compile(
    r"\bsystemUptime\b.*?\bDate\s*\(|\bDate\s*\([^)]*\bsystemUptime\b",
    re.DOTALL,
)
CMAKE_CALL_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(([^()]*)\)", re.DOTALL)
CMAKE_FIRST_PARTY_LISTS = (
    "CMakeLists.txt",
    "common/CMakeLists.txt",
    "src/CMakeLists.txt",
    "keyboard/CMakeLists.txt",
    "uipanel/CMakeLists.txt",
    "iosfrontend/CMakeLists.txt",
    "iosnotifications/CMakeLists.txt",
    "ipc/CMakeLists.txt",
    "protocol/CMakeLists.txt",
)


def _strip_cmake_comments(text):
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def _tokenize_cmake(args_text):
    tokens = []
    for match in re.finditer(r'"([^"]*)"|(\S+)', args_text):
        tokens.append(match.group(1) if match.group(1) is not None else match.group(2))
    return tokens


def _cmake_target_sources(root=REPO_ROOT):
    """Resolve the first-party source files CMake puts into app, keyboard, and framework."""
    direct_sources = {}
    linked_libs = {}
    addon_targets = {}
    var_globs = {}

    def resolve_source(cmake_dir, token):
        if token in ("STATIC", "SHARED", "MODULE", "OBJECT", "INTERFACE", "MACOSX_BUNDLE", "WIN32", "EXCLUDE_FROM_ALL"):
            return []
        if token.startswith("${") and token.endswith("}"):
            var = token[2:-1]
            return var_globs.get((cmake_dir, var), [])
        resolved = token.replace("${PROJECT_SOURCE_DIR}", str(root)).replace(
            "${CMAKE_CURRENT_SOURCE_DIR}", str(cmake_dir)
        )
        if "${" in resolved or "$<" in resolved:
            return []
        path = Path(resolved)
        if not path.is_absolute():
            path = cmake_dir / path
        path = path.resolve()
        if path.suffix not in FIRST_PARTY_SUFFIXES:
            return []
        try:
            rel = path.relative_to(root.resolve()).as_posix()
        except ValueError:
            return []
        return [rel] if path.is_file() else []

    for rel_cmake in CMAKE_FIRST_PARTY_LISTS:
        cmake_path = root / rel_cmake
        cmake_dir = cmake_path.parent
        text = _strip_cmake_comments(cmake_path.read_text(encoding="utf-8"))
        for match in CMAKE_CALL_RE.finditer(text):
            cmd = match.group(1).lower()
            tokens = _tokenize_cmake(match.group(2))
            if not tokens:
                continue
            if cmd == "file" and len(tokens) >= 3 and tokens[0].upper() == "GLOB":
                var_name = tokens[1]
                patterns = [t for t in tokens[2:] if t != "CONFIGURE_DEPENDS"]
                matched = []
                for pat in patterns:
                    for p in sorted(cmake_dir.glob(pat)):
                        if p.is_file() and p.suffix in FIRST_PARTY_SUFFIXES:
                            matched.append(p.resolve().relative_to(root.resolve()).as_posix())
                var_globs[(cmake_dir, var_name)] = matched
            elif cmd in ("add_library", "add_executable", "add_fcitx5_addon"):
                target = tokens[0]
                files = []
                for tok in tokens[1:]:
                    files.extend(resolve_source(cmake_dir, tok))
                direct_sources.setdefault(target, []).extend(files)
            elif cmd == "target_sources" and len(tokens) >= 3:
                target = tokens[0]
                for tok in tokens[1:]:
                    if tok in ("PRIVATE", "PUBLIC", "INTERFACE"):
                        continue
                    if tok == "${TINYPY_VOICE_RELAY_SOURCE}":
                        relay = root / "src/Voice/EmbeddedRelay.swift"
                        if relay.is_file():
                            direct_sources.setdefault(target, []).append("src/Voice/EmbeddedRelay.swift")
                        continue
                    direct_sources.setdefault(target, []).extend(resolve_source(cmake_dir, tok))
            elif cmd == "target_link_libraries" and len(tokens) >= 2:
                target = tokens[0]
                for tok in tokens[1:]:
                    if tok in ("PRIVATE", "PUBLIC", "INTERFACE") or tok.startswith("-") or "$<" in tok:
                        continue
                    linked_libs.setdefault(target, []).append(tok)
            elif cmd == "fcitx5_get_addon_targets" and len(tokens) >= 2:
                addon_targets[tokens[0]] = tokens[1:]
            elif cmd == "fcitx5_import_addons" and len(tokens) >= 2:
                target = tokens[0]
                if "ADDONS" in tokens:
                    idx = tokens.index("ADDONS")
                    for tok in tokens[idx + 1:]:
                        if tok.startswith("${") and tok.endswith("}"):
                            linked_libs.setdefault(target, []).extend(addon_targets.get(tok[2:-1], []))
                        else:
                            linked_libs.setdefault(target, []).append(tok)

    # Map CMake addon directory names (iosnotifications -> notifications) to add_fcitx5_addon names.
    addon_aliases = {"iosnotifications": "notifications"}

    def collect(root_target, *, follow_shared=False):
        visited = set()
        files = set()
        stack = [root_target]
        while stack:
            name = stack.pop()
            canonical = name if name in direct_sources or name in linked_libs else addon_aliases.get(name, name)
            if canonical in visited:
                continue
            visited.add(canonical)
            files.update(direct_sources.get(canonical, []))
            for dep in linked_libs.get(canonical, []):
                if not follow_shared and dep == "FcitxRuntime":
                    continue
                stack.append(dep)
        return sorted(files)

    targets = {
        "app": collect("${BUNDLE_NAME}"),
        "keyboard": collect("${extension}"),
        "framework": collect("FcitxRuntime"),
    }
    return {
        name: [(rel, (root / rel).read_text(encoding="utf-8", errors="ignore")) for rel in rels]
        for name, rels in targets.items()
    }


def _detect_required_reason_categories(sources):
    used = {}
    for rel, text in sources:
        stripped = COMMENT_RE.sub("", text)
        for category, pattern in REQUIRED_REASON_PATTERNS.items():
            if pattern.search(stripped):
                used.setdefault(category, []).append(rel)
    return used


def _detect_required_reasons(sources):
    """Detect specific required-reason codes implied by source usage."""
    reasons = {}
    for rel, text in sources:
        stripped = COMMENT_RE.sub("", text)
        if REQUIRED_REASON_PATTERNS["NSPrivacyAccessedAPICategoryFileTimestamp"].search(stripped):
            reasons.setdefault("NSPrivacyAccessedAPICategoryFileTimestamp", set()).add("C617.1")
        if REQUIRED_REASON_PATTERNS["NSPrivacyAccessedAPICategorySystemBootTime"].search(stripped):
            cat = reasons.setdefault("NSPrivacyAccessedAPICategorySystemBootTime", set())
            if BOOT_TIME_ABSOLUTE_DATE_RE.search(stripped):
                cat.add("8FFB.1")
            else:
                cat.add("35F9.1")
        if REQUIRED_REASON_PATTERNS["NSPrivacyAccessedAPICategoryActiveKeyboards"].search(stripped):
            reasons.setdefault("NSPrivacyAccessedAPICategoryActiveKeyboards", set()).add("3EC4.1")
        if USER_DEFAULTS_STANDARD_RE.search(stripped):
            reasons.setdefault("NSPrivacyAccessedAPICategoryUserDefaults", set()).add("CA92.1")
        if USER_DEFAULTS_SUITE_RE.search(stripped):
            reasons.setdefault("NSPrivacyAccessedAPICategoryUserDefaults", set()).add("1C8F.1")
    return reasons


def _first_party_sources(root=REPO_ROOT):
    results = []
    for folder in FIRST_PARTY_SOURCE_DIRS:
        base = root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file() and path.suffix in FIRST_PARTY_SUFFIXES:
                results.append((path.relative_to(root).as_posix(), path.read_text(encoding="utf-8", errors="ignore")))
    return results


def _undeclared_required_reason_categories(manifest_data, sources):
    declared = {
        item["NSPrivacyAccessedAPIType"]: set(item["NSPrivacyAccessedAPITypeReasons"])
        for item in manifest_data.get("NSPrivacyAccessedAPITypes", [])
    }
    used = _detect_required_reason_categories(sources)
    missing = {
        category: files
        for category, files in used.items()
        if not declared.get(category)
    }
    return missing, declared, used


def _undeclared_required_reasons(manifest_data, sources):
    declared = {
        item["NSPrivacyAccessedAPIType"]: set(item["NSPrivacyAccessedAPITypeReasons"])
        for item in manifest_data.get("NSPrivacyAccessedAPITypes", [])
    }
    needed = _detect_required_reasons(sources)
    missing = {}
    for category, codes in needed.items():
        absent = codes - declared.get(category, set())
        if absent:
            missing[category] = sorted(absent)
    return missing, declared, needed


def test_privacy_manifest_declares_sources_and_can_be_added_to_both_targets(tmp_path):
    manifest = ROOT / "signing" / "PrivacyInfo.xcprivacy"
    data = plistlib.loads(manifest.read_bytes())
    entries = {item["NSPrivacyAccessedAPIType"]: item["NSPrivacyAccessedAPITypeReasons"]
               for item in data["NSPrivacyAccessedAPITypes"]}
    assert entries == {
        "NSPrivacyAccessedAPICategoryFileTimestamp": ["C617.1"],
        "NSPrivacyAccessedAPICategorySystemBootTime": ["35F9.1"],
        "NSPrivacyAccessedAPICategoryActiveKeyboards": ["3EC4.1"],
        "NSPrivacyAccessedAPICategoryUserDefaults": ["CA92.1", "1C8F.1"],
    }
    collected = {item["NSPrivacyCollectedDataType"]: item for item in data["NSPrivacyCollectedDataTypes"]}
    assert set(collected) == {
        "NSPrivacyCollectedDataTypeAudioData",
        "NSPrivacyCollectedDataTypeDeviceID",
    }
    for item in collected.values():
        assert item["NSPrivacyCollectedDataTypeLinked"] is False
        assert item["NSPrivacyCollectedDataTypeTracking"] is False
        assert item["NSPrivacyCollectedDataTypePurposes"] == [
            "NSPrivacyCollectedDataTypePurposeAppFunctionality"
        ]
    app = tmp_path / "App.app"
    extension = app / "PlugIns" / "Rime.appex"
    extension.mkdir(parents=True)
    framework = app / "Frameworks" / "FcitxRuntime.framework"
    framework.mkdir(parents=True)
    framework_manifest = ROOT / "signing" / "PrivacyInfo.framework.xcprivacy"
    release.add_privacy_manifests(app, extension, manifest, framework_manifest)
    assert (app / "PrivacyInfo.xcprivacy").read_bytes() == manifest.read_bytes()
    assert (extension / "PrivacyInfo.xcprivacy").read_bytes() == manifest.read_bytes()
    assert (framework / "PrivacyInfo.xcprivacy").read_bytes() == framework_manifest.read_bytes()
    fw_data = plistlib.loads(framework_manifest.read_bytes())
    fw_entries = {
        item["NSPrivacyAccessedAPIType"]: item["NSPrivacyAccessedAPITypeReasons"]
        for item in fw_data["NSPrivacyAccessedAPITypes"]
    }
    assert set(fw_entries["NSPrivacyAccessedAPICategorySystemBootTime"]) == {"35F9.1", "8FFB.1"}


def test_privacy_manifest_covers_every_required_reason_api_used_in_first_party_code():
    app_manifest = plistlib.loads((ROOT / "signing" / "PrivacyInfo.xcprivacy").read_bytes())
    framework_manifest = plistlib.loads(
        (ROOT / "signing" / "PrivacyInfo.framework.xcprivacy").read_bytes()
    )
    target_sources = _cmake_target_sources()
    assert target_sources["app"] and target_sources["keyboard"] and target_sources["framework"]
    framework_paths = {rel for rel, _ in target_sources["framework"]}
    app_paths = {rel for rel, _ in target_sources["app"]}
    keyboard_paths = {rel for rel, _ in target_sources["keyboard"]}
    assert "uipanel/KeyTouchGesture.swift" in framework_paths
    assert "uipanel/KeyTouchGesture.swift" not in app_paths
    assert "uipanel/KeyTouchGesture.swift" not in keyboard_paths

    target_manifests = {
        "app": app_manifest,
        "keyboard": app_manifest,
        "framework": framework_manifest,
    }
    for target, sources in target_sources.items():
        manifest_data = target_manifests[target]
        missing_cats, _, _ = _undeclared_required_reason_categories(manifest_data, sources)
        assert not missing_cats, (
            f"Target {target!r} uses undeclared privacy categories: {missing_cats}"
        )
        missing_reasons, _, _ = _undeclared_required_reasons(manifest_data, sources)
        assert not missing_reasons, (
            f"Target {target!r} uses undeclared privacy reasons: {missing_reasons}"
        )

    # Confirm the expected per-target categories are actually detected from CMake sources.
    assert set(_detect_required_reasons(target_sources["app"])) == {
        "NSPrivacyAccessedAPICategoryFileTimestamp",
        "NSPrivacyAccessedAPICategoryActiveKeyboards",
        "NSPrivacyAccessedAPICategoryUserDefaults",
    }
    fw_reasons = _detect_required_reasons(target_sources["framework"])
    assert "8FFB.1" in fw_reasons["NSPrivacyAccessedAPICategorySystemBootTime"]
    assert fw_reasons["NSPrivacyAccessedAPICategoryUserDefaults"] == {"CA92.1", "1C8F.1"}
    assert "C617.1" in fw_reasons["NSPrivacyAccessedAPICategoryFileTimestamp"]


def test_required_reason_api_detector_catches_undeclared_categories():
    empty_manifest = {"NSPrivacyAccessedAPITypes": []}
    missing, _, _ = _undeclared_required_reason_categories(
        empty_manifest,
        [
            ("src/FakeDisk.swift", "let x = try url.resourceValues(forKeys: [.volumeAvailableCapacityKey])"),
            ("uipanel/FakeClock.cpp", "auto t = mach_absolute_time();"),
            ("src/CommentOnly.swift", "// UserDefaults.standard in a comment must not trigger"),
        ],
    )
    assert set(missing) == {
        "NSPrivacyAccessedAPICategoryDiskSpace",
        "NSPrivacyAccessedAPICategorySystemBootTime",
    }
    assert "NSPrivacyAccessedAPICategoryUserDefaults" not in missing

    # A target converting systemUptime to Date must declare 8FFB.1, not just 35F9.1.
    boot_only_35f9 = {
        "NSPrivacyAccessedAPITypes": [
            {
                "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategorySystemBootTime",
                "NSPrivacyAccessedAPITypeReasons": ["35F9.1"],
            }
        ]
    }
    missing_reasons, _, _ = _undeclared_required_reasons(
        boot_only_35f9,
        [
            (
                "uipanel/FakeTouch.swift",
                "let age = ProcessInfo.processInfo.systemUptime - t\nreturn Date(timeIntervalSinceNow: -age)",
            )
        ],
    )
    assert missing_reasons == {
        "NSPrivacyAccessedAPICategorySystemBootTime": ["8FFB.1"]
    }


def test_privacy_copy_permission_texts_and_ui_labels():
    plist = plistlib.loads((REPO_ROOT / "cmake/MacOSXBundleInfo.plist.in").read_bytes())
    for key in ("NSMicrophoneUsageDescription", "NSSpeechRecognitionUsageDescription"):
        assert "Google" in plist[key] and "服务器" in plist[key]
    assert "苹果" in plist["NSSpeechRecognitionUsageDescription"]

    about = (REPO_ROOT / "src/AboutView.swift").read_text(encoding="utf-8")
    assert 'Section("隐私")' in about
    assert "删词记录都在本机处理，不会发往任何外部服务器" not in about
    assert "打字" in about and "不会发往任何外部服务器" in about
    assert "Google" in about and "苹果听写" in about
    assert "多设备同步" in about and "自定义短语" in about and "语音热词" in about
    assert "AI 润色" in about and "不会随 Google" in about
    assert "发给发包人" not in about

    readme_en = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    # Placeholders before a release, the real build number after it; never a mix.
    assert ("BUILD_NUMBER" in readme_en) == ("RELEASE_DATE" in readme_en)
    assert "never with Google voice recognition" in readme_en
    assert "always available from the long-press menu" not in readme_en
    assert "actually inserted" in readme_en

    readme_zh = (REPO_ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
    # Placeholders before a release, the real build number after it; never a mix.
    assert ("BUILD_NUMBER" in readme_zh) == ("RELEASE_DATE" in readme_zh)
    assert "不会随 Google 语音识别发送" in readme_zh
    assert "长按「中／英」键随时可切简／繁" not in readme_zh
    assert "真正插进输入框" in readme_zh

    home = (REPO_ROOT / "src/TinyPYHomeView.swift").read_text(encoding="utf-8")
    assert 'NavigationLink("同步配置"' not in home
    assert 'NavigationLink("向键盘传输配置", destination: SyncConfigView())' in home

    status_area = (REPO_ROOT / "uipanel/StatusArea.swift").read_text(encoding="utf-8")
    assert 'Text("Terminate")' not in status_area
    assert "Color.red" not in status_area


def test_upload_command_uses_xcode_altool_api_key_flags(tmp_path):
    command = release.upload_command(
        tmp_path / "TinyPY-TestFlight.ipa", "1234567890", "app.tinypy.ios", "20261202000042", "2.1.4",
        "KEY123", "ISSUER",
    )
    assert command == (
        "xcrun", "altool", "--upload-package", str(tmp_path / "TinyPY-TestFlight.ipa"),
        "--platform", "ios", "--apple-id", "1234567890", "--bundle-id", "app.tinypy.ios",
        "--bundle-version", "20261202000042", "--bundle-short-version-string", "2.1.4",
        "--api-key", "KEY123", "--api-issuer", "ISSUER",
    )
    assert "p8" not in " ".join(command).lower()


class FakeAPI:
    def __init__(self):
        self.created = []
        self.requests = []
        self.responses = {
            "/v1/apps": [{"id": "123", "attributes": {"bundleId": "app.tinypy.ios", "appleId": "123"}}],
            "/v1/builds": [{"id": "build-1", "attributes": {"version": "42", "processingState": "VALID"}}],
            "/v1/betaGroups": [],
            "/v1/betaTesters": [],
            "/v1/users": [{"id": "user-1", "attributes": {"roles": ["ACCOUNT_HOLDER"], "username": "owner@example.com"}}],
        }

    def items(self, path, query=None):
        if path.endswith("/betaTesters") and "/betaGroups/" in path:
            return iter(self.responses.get(path, []))
        return iter(self.responses.get(path, []))

    def create(self, kind, attributes, relationships=None):
        self.created.append((kind, attributes, relationships))
        if kind == "betaGroups":
            group = {"id": "group-1", "attributes": attributes}
            self.responses["/v1/betaGroups/group-1/betaTesters"] = []
            return group
        if kind == "betaTesters":
            group_ids = ((relationships or {}).get("betaGroups") or {}).get("data") or []
            for group in group_ids:
                self.responses[f"/v1/betaGroups/{group['id']}/betaTesters"] = [{
                    "id": "tester-1", "attributes": {"email": attributes["email"]},
                }]
            return {"id": "tester-1", "attributes": attributes}
        raise AssertionError(kind)

    def request(self, method, path, *, query=None, data=None):
        self.requests.append((method, path, query, data))
        if method == "GET" and path == "/v1/builds":
            return {"data": self.responses["/v1/builds"]}
        if method == "POST" and "/relationships/betaTesters" in path:
            group_id = path.split("/")[3]
            tester_id = data[0]["id"]
            self.responses[f"/v1/betaGroups/{group_id}/betaTesters"] = [{
                "id": tester_id, "attributes": {"email": "owner@example.com"},
            }]
        return {"data": data}


def test_recorded_asc_fixture_resolves_app_build_group_and_account_holder():
    api = FakeAPI()
    assert release.exact_app(api, "app.tinypy.ios")["id"] == "123"
    build = release.wait_for_processed_build(api, "123", "2.1.4", "42", attempts=1)
    assert release.processing_state(build) == "VALID"
    group = release.ensure_internal_group(api, "123", "owner@example.com")
    assert group["id"] == "group-1"
    assert release.account_holder_email(api) == "owner@example.com"
    assert any(kind == "betaGroups" and attrs["hasAccessToAllBuilds"] for kind, attrs, _ in api.created)
    tester = next(item for item in api.created if item[0] == "betaTesters")
    assert tester[1]["email"] == "owner@example.com"
    assert tester[2]["betaGroups"]["data"] == [{"type": "betaGroups", "id": "group-1"}]
    assert not any(path.endswith("/relationships/betaTesters") for _, path, _, _ in api.requests)


def test_missing_app_record_is_actionable():
    api = FakeAPI()
    api.responses["/v1/apps"] = []
    with pytest.raises(asc.SigningError, match="create the app record"):
        release.exact_app(api, "app.tinypy.ios")


def test_processing_failure_and_timeout_are_bounded():
    api = FakeAPI()
    api.responses["/v1/builds"] = [{"id": "build-1", "attributes": {"version": "42", "processingState": "FAILED"}}]
    with pytest.raises(asc.SigningError, match="processing failed: FAILED"):
        release.wait_for_processed_build(api, "123", "2.1.4", "42", attempts=1)
    api.responses["/v1/builds"] = []
    with pytest.raises(asc.SigningError, match="Timed out"):
        release.wait_for_processed_build(api, "123", "2.1.4", "42", attempts=2, delay=0, sleep=lambda _: None)


def test_existing_manual_owner_group_gets_non_destructive_all_builds_group():
    api = FakeAPI()
    api.responses["/v1/betaGroups"] = [{
        "id": "manual", "attributes": {"name": "Owner", "isInternalGroup": True, "hasAccessToAllBuilds": False},
    }]
    group = release.ensure_internal_group(api, "123", "owner@example.com")
    api.responses["/v1/betaGroups/Owner - All Builds/betaTesters"] = []
    api.responses["/v1/betaTesters"] = []
    assert group["attributes"]["name"] == "Owner - All Builds"
    assert any(kind == "betaGroups" and attrs["name"] == "Owner - All Builds" for kind, attrs, _ in api.created)


def test_signed_entitlements_reads_xml_and_falls_back_to_raw_blob():
    from types import SimpleNamespace
    wanted = {"application-identifier": "TEAM.app.tinypy.ios", "get-task-allow": False}
    xml = plistlib.dumps(wanted)
    blob = bytes.fromhex("fade7171") + struct.pack(">I", len(xml) + 8) + xml
    calls = []

    def runner(outputs):
        def run(args, **kwargs):
            calls.append(args)
            code, out = outputs[len(calls) - 1]
            return SimpleNamespace(returncode=code, stdout=out, stderr=b"Executable=/x")
        return run

    # Current macOS: --xml works.
    assert release.signed_entitlements("App.app", "App", runner([(0, xml)])) == wanted
    assert "--xml" in calls[0]
    # Old codesign: --xml unknown, the raw blob with its header still parses.
    calls.clear()
    assert release.signed_entitlements("App.app", "App", runner([(1, b""), (0, blob)])) == wanted
    # A text dump only (what broke run 46743399817) is refused with a clear message.
    calls.clear()
    text = b"[Dict] [Key] get-task-allow [Value] [Bool] false"
    with pytest.raises(asc.SigningError, match="as a property list"):
        release.signed_entitlements("App.app", "App", runner([(0, text), (0, text)]))


def test_altool_report_keeps_apple_errors_and_hides_identifiers():
    raw = (b"Running altool at path ...\nKEYID123 issuer-uuid\n"
           b"*** Error: Validation failed (409) Invalid Bundle. ITMS-90056: missing CFBundleVersion\n"
           b"-----BEGIN PRIVATE KEY-----\n")
    report = release.altool_report(raw, "KEYID123", "issuer-uuid")
    assert "ITMS-90056" in report and "KEYID123" not in report and "issuer-uuid" not in report
    assert "PRIVATE KEY" not in report
    assert len(release.altool_report(b"x\n" * 200).splitlines()) == 80
