"""Sign the TinyPY author's own iOS build and send it to TestFlight under TinyPY's app record.

The author publishes an Xcode project (TinyPY-iOS-<version>-XcodeProject.zip) with his own bundle IDs.
upstream.yml swaps in TinyPY's IDs, builds it unsigned, and runs this script:

    upstream.py testflight --app <TinyPY.app>       sign with TinyPY's distribution identity and upload
    upstream.py testflight-public [--dry-run]        external group UPSTREAM_GROUP with its own public link

It reuses release.py for everything Apple-side. The build keeps the author's version (e.g. 2.1.13) and
his build number as the first field of CFBundleVersion: <his build>.<run number>.<attempt>.
"""
import argparse
import os
import plistlib
import re
import shutil
import sys
import tempfile
from pathlib import Path

import release as r
from asc import AppleAPI, SigningError, required

UPSTREAM_GROUP = "TinyPY 作者版"
IPA_NAME = "TinyPY-upstream.ipa"
UPSTREAM_TEXTS = {
    "BETA_DESCRIPTION": {
        "zh-Hans": "TinyPY 拼音是基于 RIME 和雾凇拼音的拼音键盘，候选词带英文释义，长按候选词可以删词。"
                   "作者版另有离线语音听写（iPhone 设备端识别），以及默认关闭的局域网词库同步和语音整理。",
        "en-US": "TinyPY 拼音 is a pinyin keyboard built on RIME and 雾凇拼音 (rime-ice), with English glosses under "
                 "candidates and long-press to delete a word. The author's edition adds offline dictation (on-device "
                 "speech recognition) and optional, off-by-default sync and text clean-up with the user's own server "
                 "on the local network.",
    },
    "BETA_WHAT_TO_TEST": {
        "zh-Hans": "1. 输入 pingguo，看候选词和英文释义，点一个候选词上屏。\n2. 长按候选词删词。\n"
                   "3. 在 TinyPY App 里试离线语音听写，说一句带“呃、嗯”的话，看口癖有没有去掉。",
        "en-US": "1. Type pingguo, look at the candidates and glosses, and tap one.\n"
                 "2. Long-press a candidate to delete it.\n"
                 "3. In the TinyPY app, try offline dictation with a sentence that has filler words.",
    },
    "BETA_REVIEW_NOTES": (
        "TinyPY 拼音 is a custom keyboard extension: a Chinese pinyin input method, with a companion app.\n\n"
        "To enable it: Settings → General → Keyboard → Keyboards → Add New Keyboard → TinyPY 拼音. "
        "Then switch to it with the globe key in any text field. Type pingguo to see candidates.\n\n"
        "The app offers offline dictation through on-device speech recognition (microphone and speech "
        "recognition permissions are asked when it is first used). Optional features, off by default, connect "
        "only to a server the user runs on their own local network or Tailscale: word-list sync and a "
        "clean-up pass for dictated text. There is no account, no sign-in and no third-party cloud service."
    ),
}


def stage(source, output, identifier, extension_id):
    payload = output / "Payload"
    payload.mkdir(parents=True)
    app = payload / source.name
    r.run("Could not stage the unsigned app bundle.", "ditto", str(source), str(app))
    extensions = sorted((app / "PlugIns").glob("*.appex"))
    if len(extensions) != 1:
        raise SigningError(f"Expected one keyboard extension in PlugIns, found {len(extensions)}.")
    extension = extensions[0]
    info, extension_info = r.load_plist(app / "Info.plist"), r.load_plist(extension / "Info.plist")
    if info["CFBundleIdentifier"] != identifier or extension_info["CFBundleIdentifier"] != extension_id:
        raise SigningError("The upstream build still carries other bundle IDs; check upstream.yml's ID swap.")
    point = (extension_info.get("NSExtension") or {}).get("NSExtensionPointIdentifier")
    if point != "com.apple.keyboard-service":
        raise SigningError(f"{extension.name} is not a keyboard extension ({point}).")
    return app, extension, info


def build_number(info):
    base = str(info.get("CFBundleVersion", "")).split(".")[0]
    if not re.fullmatch(r"[0-9]{1,9}", base):
        raise SigningError("The upstream CFBundleVersion does not start with a number.")
    run_number, attempt = int(required("GITHUB_RUN_NUMBER")), int(required("GITHUB_RUN_ATTEMPT"))
    return f"{base}.{run_number}.{attempt}"


def add_privacy(app, extension):
    """TinyPY's privacy manifests where the upstream bundle has none (Apple rejects uploads without them)."""
    here = Path(r.__file__).parent
    for bundle in (app, extension):
        if not (bundle / "PrivacyInfo.xcprivacy").exists():
            shutil.copyfile(here / "PrivacyInfo.xcprivacy", bundle / "PrivacyInfo.xcprivacy")
    for framework in app.rglob("*.framework"):
        if not (framework / "PrivacyInfo.xcprivacy").exists():
            shutil.copyfile(here / "PrivacyInfo.framework.xcprivacy", framework / "PrivacyInfo.xcprivacy")


def sign(api, scratch, output, app, extension, identifier, extension_id, app_group, number):
    team = r.development_team()
    r.set_testflight_plists(app, extension, number, r.runner_toolchain())
    add_privacy(app, extension)
    cert_id, cert_der, pem = r.load_identity(api, scratch)
    template = scratch / "group.entitlements"
    r.dump_plist(template, {r.GROUPS: [app_group]})
    entitlements = {}
    for bundle, bundle_id, label, name in ((app, identifier, "App", "app.entitlements"),
                                           (extension, extension_id, "Keyboard", "keyboard.entitlements")):
        record = api.prepare(bundle_id, f"TinyPY {label}")
        profile = r.provision_app_store(api, bundle / "embedded.mobileprovision", record, bundle_id, app_group,
                                        team, cert_id, cert_der, label)
        path = scratch / name
        r.signing_entitlements(template, profile, bundle_id, app_group, team, path, testflight=True)
        entitlements[bundle] = path
        print(f"{label} App Store profile expires {profile['ExpirationDate'].isoformat()}Z.")
    r.sign_and_verify(api, scratch, pem, cert_der, app, extension, entitlements)
    r.run(f"Could not package {IPA_NAME}.", "zip", "-q", "-y", "-r", IPA_NAME, "Payload", cwd=output)
    return output / IPA_NAME


def testflight(api, scratch, source, identifier, extension_id, app_group):
    state, group, number = "NOT_UPLOADED", "Not confirmed", "?"

    def record_state(value):
        nonlocal state
        state = value

    try:
        app_id = r.exact_app(api, identifier)["id"]
        output = scratch / "upstream"
        app, extension, info = stage(source, output, identifier, extension_id)
        version, number = info["CFBundleShortVersionString"], build_number(info)
        r.check_build_number(api, app_id, version, number)
        ipa = sign(api, scratch, output, app, extension, identifier, extension_id, app_group, number)
        r.upload_testflight(api, scratch, ipa, app_id, identifier, number, version)
        state = "AWAITING_PROCESSING"
        group = r.ensure_internal_group(api, app_id, r.account_holder_email(api))["attributes"]["name"]
        r.wait_for_processed_build(api, app_id, version, number, on_state=record_state)
        print(f"Upstream TestFlight build {version} ({number}): {state}; internal group {group}.")
    finally:
        r.write_testflight_summary(os.environ.get("GITHUB_STEP_SUMMARY"), number, state, group)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("testflight", "testflight-public"))
    parser.add_argument("--app", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--build-number", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    identifier, extension_id, app_group = r.bundle_ids(os.environ.get("BUNDLE_IDENTIFIER", "app.tinypy.ios"))
    os.umask(0o077)
    openssl = os.environ.get("OPENSSL_BIN") or shutil.which("openssl")
    if not openssl:
        raise SigningError("OpenSSL is missing from this runner.")
    with tempfile.TemporaryDirectory(prefix="tinypy-upstream-", dir=os.environ.get("RUNNER_TEMP")) as temp:
        scratch = Path(temp)
        api = AppleAPI(scratch, openssl)
        if args.operation == "testflight":
            if not args.app:
                raise SigningError("--app is required for testflight.")
            testflight(api, scratch, args.app, identifier, extension_id, app_group)
        else:
            for name, value in UPSTREAM_TEXTS.items():
                setattr(r, name, value)
            api.explain, api.read_only = True, args.dry_run
            r.testflight_public(api, identifier, args.output, build_number=args.build_number.strip() or None,
                                group_name=UPSTREAM_GROUP, dry_run=args.dry_run)


if __name__ == "__main__":
    try:
        main()
    except SigningError as error:
        sys.exit(str(error))
    except (KeyError, ValueError, OSError, plistlib.InvalidFileException) as error:
        sys.exit(f"Signing stopped: malformed input, Apple response, or runner file ({type(error).__name__}).")
