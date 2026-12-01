import argparse
import base64
import html
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from asc import AppleAPI, SigningError, parse_devices, relationship, required
from identity import create_identity, load_identity, password, run, signing_keychain


GROUPS = "com.apple.security.application-groups"
BETA_REPORTS = "beta-reports-active"
PROFILE_TYPE = "IOS_APP_ADHOC"
APP_STORE_PROFILE_TYPE = "IOS_APP_STORE"
SIGNED_IPA_NAME = "TinyPY.ipa"
TESTFLIGHT_IPA_NAME = "TinyPY-TestFlight.ipa"
TESTFLIGHT_GROUP_NAME = "Owner"
TESTFLIGHT_FALLBACK_GROUP_NAME = "Owner - All Builds"
MACH_O = {bytes.fromhex(value) for value in (
    "feedface", "cefaedfe", "feedfacf", "cffaedfe", "cafebabe", "bebafeca", "cafebabf", "bfbafeca",
)}


def load_plist(path):
    with path.open("rb") as stream:
        return plistlib.load(stream)


def dump_plist(path, data):
    with path.open("wb") as stream:
        plistlib.dump(data, stream)


def bundle_ids(value):
    if not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", value) or len(value) > 120:
        raise SigningError("BUNDLE_IDENTIFIER must be an explicit reverse-DNS identifier.")
    return value, value + ".Rime", "group." + value


def ota_base():
    value = required("ADHOC_OTA_BASE_URL").rstrip("/")
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or not parts.path or parts.username or parts.password
            or parts.query or parts.fragment or not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?:/[a-zA-Z0-9_.~-]+)+", value)
            or any(segment in (".", "..") for segment in parts.path.split("/"))):
        raise SigningError("ADHOC_OTA_BASE_URL must be an HTTPS directory URL with no query or fragment.")
    return value


def development_team():
    team = required("APPLE_TEAM_ID")
    if not re.fullmatch(r"[A-Z0-9]{10}", team):
        raise SigningError("APPLE_TEAM_ID must be the 10-character Apple Developer Team ID.")
    return team


def decode_profile(path):
    return plistlib.loads(run("Cannot decode an Apple-signed provisioning profile.", "security", "cms", "-D", "-i", str(path)))


def profile_error(profile, identifier, app_group, team, udids, cert_der):
    entitlements = profile.get("Entitlements", {})
    if app_group not in entitlements.get(GROUPS, []):
        return "App Group missing; associate it with both App IDs in the Apple Developer portal."
    expected = {"application-identifier": f"{team}.{identifier}", "com.apple.developer.team-identifier": team}
    if (team not in profile.get("TeamIdentifier", []) or team not in profile.get("ApplicationIdentifierPrefix", [])
            or any(entitlements.get(key) != value for key, value in expected.items())):
        return "Wrong team or application-identifier; check APPLE_TEAM_ID and the explicit App IDs."
    if profile.get("ProvisionsAllDevices") or entitlements.get("get-task-allow") is not False:
        return "Profile is not a device-restricted distribution profile."
    if {udid.upper() for udid in profile.get("ProvisionedDevices", [])} != set(udids):
        return "Profile's device list differs from ADHOC_DEVICES."
    if cert_der not in profile.get("DeveloperCertificates", []):
        return "Profile does not include the certificate from ADHOC_P12_BASE64."
    if profile["ExpirationDate"].replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc) + timedelta(days=7):
        return "Profile is expired or expires within seven days."
    return None


def app_store_profile_error(profile, identifier, app_group, team, cert_der):
    """Validate an App Store profile without device entitlements."""
    entitlements = profile.get("Entitlements", {})
    if app_group not in entitlements.get(GROUPS, []):
        return "App Group missing; associate it with both App IDs in the Apple Developer portal."
    expected = {"application-identifier": f"{team}.{identifier}",
                "com.apple.developer.team-identifier": team}
    if (team not in profile.get("TeamIdentifier", []) or team not in profile.get("ApplicationIdentifierPrefix", [])
            or any(entitlements.get(key) != value for key, value in expected.items())):
        return "Wrong team or application-identifier; check APPLE_TEAM_ID and the explicit App IDs."
    if profile.get("ProvisionsAllDevices") or entitlements.get("get-task-allow") is not False:
        return "Profile is not an App Store distribution profile."
    if entitlements.get(BETA_REPORTS) is not True:
        return "App Store profile is missing the TestFlight beta-reports-active entitlement."
    if profile.get("ProvisionedDevices"):
        return "App Store profile unexpectedly contains registered devices."
    if cert_der not in profile.get("DeveloperCertificates", []):
        return "Profile does not include the certificate from ADHOC_P12_BASE64."
    if profile["ExpirationDate"].replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc) + timedelta(days=7):
        return "Profile is expired or expires within seven days."
    return None


def provision(api, path, api_bundle, identifier, app_group, team, udids, device_ids, cert_id, cert_der, label):
    def check(entry):
        attributes = entry["attributes"]
        path.write_bytes(base64.b64decode(attributes["profileContent"], validate=True))
        profile = decode_profile(path)
        return profile, profile_error(profile, identifier, app_group, team, udids, cert_der)

    prefix = f"TinyPY CI {label} Ad Hoc "
    entries = [entry for entry in api.items(f"/v1/bundleIds/{api_bundle}/profiles")
               if entry["attributes"].get("profileType") == PROFILE_TYPE
               and entry["attributes"].get("profileState") == "ACTIVE"
               and entry["attributes"].get("name", "").startswith(prefix)]
    entries.sort(key=lambda entry: entry["attributes"]["expirationDate"], reverse=True)
    for entry in entries:
        profile, problem = check(entry)
        if not problem:
            return profile

    name = prefix + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    entry = api.create("profiles", {"name": name, "profileType": PROFILE_TYPE}, {
        "bundleId": relationship("bundleIds", api_bundle),
        "certificates": {"data": [relationship("certificates", cert_id)["data"]]},
        "devices": {"data": [relationship("devices", device_id)["data"] for device_id in device_ids]},
    })
    profile, problem = check(entry)
    if problem:
        raise SigningError(f"{label} provisioning: {problem}")
    return profile


def provision_app_store(api, path, api_bundle, identifier, app_group, team, cert_id, cert_der, label):
    def check(entry):
        attributes = entry["attributes"]
        path.write_bytes(base64.b64decode(attributes["profileContent"], validate=True))
        profile = decode_profile(path)
        return profile, app_store_profile_error(profile, identifier, app_group, team, cert_der)

    prefix = f"TinyPY CI {label} App Store "
    entries = [entry for entry in api.items(f"/v1/bundleIds/{api_bundle}/profiles")
               if entry["attributes"].get("profileType") == APP_STORE_PROFILE_TYPE
               and entry["attributes"].get("profileState") == "ACTIVE"
               and entry["attributes"].get("name", "").startswith(prefix)]
    entries.sort(key=lambda entry: entry["attributes"]["expirationDate"], reverse=True)
    for entry in entries:
        profile, problem = check(entry)
        if not problem:
            return profile

    name = prefix + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    entry = api.create("profiles", {"name": name, "profileType": APP_STORE_PROFILE_TYPE}, {
        "bundleId": relationship("bundleIds", api_bundle),
        "certificates": {"data": [relationship("certificates", cert_id)["data"]]},
    })
    profile, problem = check(entry)
    if problem:
        raise SigningError(f"{label} App Store provisioning: {problem}")
    return profile


def sign_bundle(app, extension, keychain, fingerprint, entitlements):
    base = ("codesign", "--force", "--sign", fingerprint, "--keychain", keychain, "--timestamp=none")
    bundles = {app, extension, *app.rglob("*.framework")}
    executables = {
        (bundle / load_plist(bundle / "Info.plist")["CFBundleExecutable"]).resolve() for bundle in bundles
    }
    loose_mach_o = []
    for path in app.rglob("*"):
        if path.is_symlink() or not path.is_file() or path.resolve() in executables:
            continue
        with path.open("rb") as stream:
            is_mach_o = stream.read(4) in MACH_O
        if is_mach_o and b"Mach-O" in run("Cannot classify nested executable.", "/usr/bin/file", "-b", str(path)):
            loose_mach_o.append(path)
    ordered = sorted((*bundles, *loose_mach_o), key=lambda path: (-len(path.parts), path.as_posix()))
    for path in ordered:
        extra = ("--entitlements", str(entitlements[path])) if path in entitlements else ()
        run(f"codesign failed for {path.name}; check the identity, nested code and entitlements.", *base, *extra, str(path))
    for path in ordered:
        extra = ("--deep",) if path in bundles else ()
        run(f"Strict signature verification failed for {path.name}.", "codesign", "--verify", *extra, "--strict", str(path))
    print(f"Strict signature verification passed for {len(ordered)} code objects.")


def signing_entitlements(template_path, profile, identifier, app_group, team, path, *, testflight=False):
    if not template_path.is_file():
        raise SigningError(f"The CI device artifact lacks the signing entitlements: {template_path.name}.")
    template = load_plist(template_path)
    if template != {GROUPS: [app_group]}:
        raise SigningError(f"{template_path.name} differs from the expected App Group; check APP_GROUP_IDENTIFIER.")
    requested = {**template, "application-identifier": f"{team}.{identifier}",
                 "com.apple.developer.team-identifier": team, "get-task-allow": False}
    if testflight:
        requested[BETA_REPORTS] = True
    if any(profile["Entitlements"].get(key) != value for key, value in requested.items() if key != GROUPS):
        raise SigningError("Signing entitlements are not authorized by Apple's provisioning profile.")
    dump_plist(path, requested)


def write_ota(output, base, info):
    template = Path(__file__).with_name("manifest.plist.in").read_text("utf-8")
    manifest = template.replace("{{SIGNED_IPA_URL}}", html.escape(f"{base}/{SIGNED_IPA_NAME}"))
    manifest = manifest.replace("{{BUNDLE_IDENTIFIER}}", html.escape(info["CFBundleIdentifier"]))
    manifest = manifest.replace("{{BUNDLE_VERSION}}", html.escape(info["CFBundleVersion"]))
    plistlib.loads(manifest.encode())
    (output / "manifest.plist").write_text(manifest, "utf-8")
    link = "itms-services://?action=download-manifest&url=" + quote(f"{base}/manifest.plist", safe="")
    template = Path(__file__).with_name("install.html").read_text("utf-8")
    (output / "index.html").write_text(template.replace("{{INSTALL_URL}}", html.escape(link, quote=True)), "utf-8")


def testflight_build_number(run_number, run_attempt):
    """Return a unique App Store Connect build number for every upload attempt."""
    try:
        run_number = int(str(run_number).strip())
        run_attempt = int(str(run_attempt).strip())
    except (TypeError, ValueError):
        raise SigningError("GITHUB_RUN_NUMBER and GITHUB_RUN_ATTEMPT must be positive integers for TestFlight uploads.") from None
    if not 1 <= run_number <= 999899:
        raise SigningError("GITHUB_RUN_NUMBER must be an integer from 1 to 999899 for TestFlight uploads.")
    if not 1 <= run_attempt <= 99:
        raise SigningError("GITHUB_RUN_ATTEMPT must be an integer from 1 to 99 for TestFlight uploads.")
    return str(run_number * 100 + run_attempt)


def add_privacy_manifests(app, extension, app_source, framework_source):
    shutil.copyfile(app_source, app / "PrivacyInfo.xcprivacy")
    shutil.copyfile(app_source, extension / "PrivacyInfo.xcprivacy")
    for bundle in sorted(app.rglob("*.framework"), key=lambda path: path.as_posix()):
        shutil.copyfile(framework_source, bundle / "PrivacyInfo.xcprivacy")


def macho_min_os(path):
    """Minimum iOS version from LC_BUILD_VERSION of a thin 64-bit device binary."""
    data = Path(path).read_bytes()
    if len(data) < 32 or struct.unpack_from("<I", data, 0)[0] != 0xFEEDFACF:
        raise SigningError(f"{Path(path).name} is not a thin 64-bit Mach-O binary.")
    offset = 32
    for _ in range(struct.unpack_from("<I", data, 16)[0]):
        command, size = struct.unpack_from("<II", data, offset)
        if command == 0x32:  # LC_BUILD_VERSION
            platform, minos = struct.unpack_from("<II", data, offset + 8)
            if platform != 2:  # PLATFORM_IOS
                raise SigningError(f"{Path(path).name} is not built for iOS devices (platform {platform}).")
            patch = minos & 0xFF
            return f"{minos >> 16}.{(minos >> 8) & 0xFF}" + (f".{patch}" if patch else "")
        offset += size
    raise SigningError(f"{Path(path).name} has no LC_BUILD_VERSION load command.")


def xcode_number(version):
    parts = [int(part) for part in version.split(".")] + [0, 0]
    return f"{parts[0]:02d}{parts[1]}{parts[2]}"


def toolchain_keys(xcode_version_output, sdk_version, sdk_build, os_build):
    """Info.plist keys Xcode writes for the toolchain; values come from the runner that signs the build."""
    match = re.search(r"Xcode (\d+(?:\.\d+)*)\s+Build version (\w+)", xcode_version_output)
    if not match or not re.fullmatch(r"\d+(\.\d+)+", sdk_version) or not sdk_build or not os_build:
        raise SigningError("Could not read the Xcode and iOS SDK versions on this runner.")
    return {
        "DTCompiler": "com.apple.compilers.llvm.clang.1_0",
        "DTPlatformBuild": sdk_build,
        "DTPlatformName": "iphoneos",
        "DTPlatformVersion": sdk_version,
        "DTSDKBuild": sdk_build,
        "DTSDKName": f"iphoneos{sdk_version}",
        "DTXcode": xcode_number(match.group(1)),
        "DTXcodeBuild": match.group(2),
        "BuildMachineOSBuild": os_build,
    }


def runner_toolchain():
    text = lambda *args: run(f"Could not run {args[0]}.", *args).decode().strip()
    return toolchain_keys(text("xcodebuild", "-version"),
                          text("xcrun", "--sdk", "iphoneos", "--show-sdk-version"),
                          text("xcrun", "--sdk", "iphoneos", "--show-sdk-build-version"),
                          text("sw_vers", "-buildVersion"))


def set_testflight_plists(app, extension, build_number, toolchain):
    """Fill in the bundle keys App Store Connect requires that the CMake/Ninja build leaves out.

    Existing values are kept, except CFBundleVersion (unique per upload), an empty framework
    version, and a UILaunchScreen that is not a dictionary.
    """
    short_version = load_plist(app / "Info.plist")["CFBundleShortVersionString"]
    frameworks = sorted((app / "Frameworks").glob("*.framework")) if (app / "Frameworks").is_dir() else []
    for bundle, package in [(app, "APPL"), (extension, "XPC!")] + [(path, "FMWK") for path in frameworks]:
        path = bundle / "Info.plist"
        info = load_plist(path)
        info["CFBundleVersion"] = build_number
        info.setdefault("CFBundleInfoDictionaryVersion", "6.0")
        info.setdefault("CFBundlePackageType", package)
        info.setdefault("CFBundleSupportedPlatforms", ["iPhoneOS"])
        info.setdefault("MinimumOSVersion", macho_min_os(bundle / info["CFBundleExecutable"]))
        for key, value in toolchain.items():
            info.setdefault(key, value)
        if package == "FMWK":
            if not info.get("CFBundleShortVersionString"):
                info["CFBundleShortVersionString"] = short_version
            if not info.get("CFBundleName"):
                info["CFBundleName"] = bundle.stem
            if info.get("CFBundleIconFile") == "":
                del info["CFBundleIconFile"]
        else:
            info.setdefault("UIDeviceFamily", [1])
            info.setdefault("ITSAppUsesNonExemptEncryption", False)
            # ITMS-90502: a 64-bit binary must require arm64.
            capabilities = info.setdefault("UIRequiredDeviceCapabilities", [])
            if isinstance(capabilities, list) and "arm64" not in capabilities:
                capabilities.append("arm64")
        if package == "APPL" and not isinstance(info.get("UILaunchScreen", {}), dict):
            info["UILaunchScreen"] = {}
        dump_plist(path, info)


def upload_command(ipa, apple_id, bundle_id, build_number, short_version, key_id, issuer_id):
    return ("xcrun", "altool", "--upload-package", str(ipa), "--platform", "ios",
            "--apple-id", str(apple_id), "--bundle-id", bundle_id,
            "--bundle-version", build_number, "--bundle-short-version-string", short_version,
            "--api-key", key_id, "--api-issuer", issuer_id)


def exact_app(api, identifier):
    apps = [entry for entry in api.items("/v1/apps", {"filter[bundleId]": identifier})
            if entry["attributes"].get("bundleId") == identifier]
    if not apps:
        raise SigningError(f"App Store Connect app record missing for {identifier}; create the app record in App Store Connect first.")
    if len(apps) > 1:
        raise SigningError(f"App Store Connect returned multiple app records for {identifier}.")
    if not re.fullmatch(r"[0-9]+", apps[0]["id"]):
        raise SigningError("App Store Connect did not return a numeric Apple ID for the app record.")
    return apps[0]


def processing_state(build):
    return (build.get("attributes") or {}).get("processingState", "UNKNOWN")


def build_filters(app_id, version):
    return {"filter[app]": app_id, "filter[preReleaseVersion.version]": version,
            "filter[preReleaseVersion.platform]": "IOS"}


def check_build_number(api, app_id, version, build_number):
    def version_tuple(value):
        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", value):
            raise SigningError("App Store Connect has an unexpected build number in this version train.")
        return tuple(map(int, (value + ".0.0").split(".")[:3]))

    latest = api.request("GET", "/v1/builds", query={**build_filters(app_id, version),
                         "sort": "-uploadedDate", "limit": "1"})["data"]
    if latest and version_tuple(build_number) <= version_tuple(latest[0]["attributes"]["version"]):
        raise SigningError("TestFlight build number is not newer than the last upload; dispatch a new workflow run.")


def wait_for_processed_build(api, app_id, version, build_number, *, attempts=45, delay=40, sleep=time.sleep,
                             on_state=lambda state: None):
    for attempt in range(1, attempts + 1):
        builds = api.request("GET", "/v1/builds", query={**build_filters(app_id, version),
                             "filter[version]": build_number, "limit": "2"})["data"]
        builds = [build for build in builds if str((build.get("attributes") or {}).get("version")) == str(build_number)]
        if len(builds) > 1:
            raise SigningError("App Store Connect returned multiple matches for this TestFlight build.")
        if builds:
            build = builds[0]
            state = processing_state(build)
            on_state(state)
            print(f"TestFlight processing check {attempt}/{attempts}: {state}.")
            if state == "VALID":
                return build
            if state in {"FAILED", "INVALID"}:
                raise SigningError(f"TestFlight build processing failed: {state}. Check App Store Connect for details.")
        else:
            print(f"TestFlight processing check {attempt}/{attempts}: waiting for build.")
        if attempt < attempts:
            sleep(delay)
    raise SigningError("Timed out waiting for App Store Connect build processing.")


def ensure_internal_group(api, app_id, email, *, name=TESTFLIGHT_GROUP_NAME):
    def eligible(group):
        attributes = group["attributes"]
        return attributes.get("isInternalGroup") is True and attributes.get("hasAccessToAllBuilds") is True

    for candidate in (name, TESTFLIGHT_FALLBACK_GROUP_NAME):
        groups = [entry for entry in api.items("/v1/betaGroups", {"filter[app]": app_id, "filter[name]": candidate})
                  if entry["attributes"].get("name") == candidate]
        if len(groups) > 1:
            raise SigningError(f"App Store Connect has multiple beta groups named {candidate!r}.")
        if not groups:
            group = api.create("betaGroups", {
                "name": candidate, "isInternalGroup": True, "hasAccessToAllBuilds": True,
            }, {"app": relationship("apps", app_id)})
            if not eligible(group):
                raise SigningError(f"Apple did not enable automatic distribution for group {candidate!r}.")
            break
        if eligible(groups[0]):
            group = groups[0]
            break
    else:
        raise SigningError("Neither Owner nor Owner - All Builds is an automatic internal group; check TestFlight groups in App Store Connect.")

    group_testers = f"/v1/betaGroups/{group['id']}/betaTesters"
    if any(entry["attributes"].get("email", "").casefold() == email.casefold() for entry in api.items(group_testers)):
        return group
    candidates = [entry for entry in api.items("/v1/betaTesters", {"filter[email]": email})
                  if entry["attributes"].get("email", "").casefold() == email.casefold()]
    if len(candidates) > 1:
        raise SigningError("Multiple beta testers match the account holder; check TestFlight testers in App Store Connect.")
    try:
        if candidates:
            api.request("POST", f"/v1/betaGroups/{group['id']}/relationships/betaTesters",
                        data=[{"type": "betaTesters", "id": candidates[0]["id"]}])
        else:
            api.create("betaTesters", {"email": email}, {
                "betaGroups": {"data": [{"type": "betaGroups", "id": group["id"]}]},
            })
    except SigningError as error:
        raise SigningError(f"{error} Add the account holder to {group['attributes']['name']} under TestFlight > Internal Testing.") from None
    if not any(entry["attributes"].get("email", "").casefold() == email.casefold() for entry in api.items(group_testers)):
        raise SigningError(f"Account holder membership was not confirmed; check {group['attributes']['name']} in App Store Connect.")
    return group


def account_holder_email(api):
    users = [entry for entry in api.items("/v1/users", {"filter[roles]": "ACCOUNT_HOLDER", "limit": "50"})
             if "ACCOUNT_HOLDER" in entry["attributes"].get("roles", [])]
    if len(users) != 1 or "@" not in (users[0]["attributes"].get("username") or ""):
        raise SigningError("Could not resolve exactly one App Store Connect account holder email.")
    return users[0]["attributes"]["username"]


def stage_app(source, output, identifier, extension_id, app_group):
    payload = output / "Payload"
    payload.mkdir(parents=True)
    app = payload / source.name
    run("Could not stage the unsigned app bundle.", "ditto", str(source), str(app))
    extension = app / "PlugIns" / "Rime.appex"
    if list((app / "PlugIns").glob("*.appex")) != [extension]:
        raise SigningError("Expected only PlugIns/Rime.appex. Merge TinyPY's Rime-only build changes first.")
    info = load_plist(app / "Info.plist")
    extension_info = load_plist(extension / "Info.plist")
    if info["CFBundleIdentifier"] != identifier or extension_info["CFBundleIdentifier"] != extension_id:
        raise SigningError("BUNDLE_IDENTIFIER must match the IDs baked into the CI device app. Check CI's CMake configuration.")
    if any(entry.get("TinyPYAppGroupIdentifier") != app_group for entry in (info, extension_info)):
        raise SigningError("The app or keyboard runtime App Group differs from group.BUNDLE_IDENTIFIER.")
    data = extension / "share/rime-data"
    if not all((data / relative).is_file() for relative in ("build/rime_ice.prism.bin", "data/english_gloss.bkt")):
        raise SigningError("The precompiled TinyPY Rime data is missing. Refusing to sign the IPA.")
    return app, extension, info


def parse_signed_entitlements(output):
    """Entitlements from `codesign -d --entitlements`: XML (--xml) or the raw blob with its 8-byte header."""
    data = output.strip()
    if data[:4] == bytes.fromhex("fade7171"):  # CSMAGIC_EMBEDDED_ENTITLEMENTS + length
        data = data[8:]
    start = data.find(b"<?xml")
    return plistlib.loads(data[start:] if start > 0 else data)


def signed_entitlements(bundle, label, runner=subprocess.run):
    # Since macOS 12, `--entitlements -` prints a text dump; `--xml` asks for a property list.
    # `:-` (the raw blob) is the fallback for a codesign without --xml.
    for args in (["--entitlements", "-", "--xml"], ["--entitlements", ":-"]):
        result = runner(["codesign", "-d", *args, str(bundle)], capture_output=True, check=False)
        if result.returncode:
            continue
        try:
            return parse_signed_entitlements(result.stdout)
        except (plistlib.InvalidFileException, ValueError):
            continue
    raise SigningError(f"Cannot read signed {label} entitlements as a property list.")


def sign_and_verify(api, scratch, pem, cert_der, app, extension, entitlements):
    intermediate = Path(os.environ["RUNNER_TEMP"], "AppleWWDRCAG3.cer")
    with signing_keychain(api.openssl, scratch, pem, cert_der, intermediate) as (keychain, fingerprint):
        sign_bundle(app, extension, keychain, fingerprint, entitlements)
        for bundle, label in ((app, "App"), (extension, "Keyboard")):
            signed = signed_entitlements(bundle, label)
            if signed != load_plist(entitlements[bundle]):
                raise SigningError(f"Signed {label} entitlements differ from the authorized entitlements.")
            print(f"{label}: signed entitlements verified.")


def release(api, scratch, source, artifacts, identifier, extension_id, app_group):
    team, udids, base = development_team(), parse_devices(required("ADHOC_DEVICES")), ota_base()
    asset_password = password("ADHOC_ASSET_PASSWORD")
    if asset_password == password("ADHOC_P12_PASSWORD"):
        raise SigningError("ADHOC_ASSET_PASSWORD must differ from ADHOC_P12_PASSWORD.")
    output = scratch / "ota"
    app, extension, info = stage_app(source, output, identifier, extension_id, app_group)

    cert_id, cert_der, pem = load_identity(api, scratch)
    targets = [(app, identifier, "App", "app.entitlements"),
               (extension, extension_id, "Keyboard", "keyboard.entitlements")]
    bundle_records = [api.prepare(bundle_id, f"TinyPY {label}") for _, bundle_id, label, _ in targets]
    device_ids = api.devices(udids)
    entitlements = {}
    for target, bundle_record in zip(targets, bundle_records):
        bundle, bundle_id, label, template = target
        profile_path = bundle / "embedded.mobileprovision"
        profile = provision(api, profile_path, bundle_record, bundle_id, app_group, team, udids, device_ids,
                            cert_id, cert_der, label)
        signing_file = scratch / template
        signing_entitlements(source.parent.parent / "assets" / template, profile, bundle_id, app_group, team, signing_file)
        entitlements[bundle] = signing_file
        print(f"{label} profile expires {profile['ExpirationDate'].isoformat()}Z; {len(profile['ProvisionedDevices'])} devices.")

    sign_and_verify(api, scratch, pem, cert_der, app, extension, entitlements)

    run(f"Could not package {SIGNED_IPA_NAME}.", "zip", "-q", "-y", "-r", SIGNED_IPA_NAME, "Payload", cwd=output)
    write_ota(output, base, info)
    artifacts.mkdir(parents=True, exist_ok=True)
    archive = artifacts.resolve() / "TinyPY-Ad-Hoc.7z"
    run("Could not encrypt the release archive.", "7zz", "a", "-t7z", "-mx=1", "-mhe=on",
        f"-p{asset_password}", str(archive), SIGNED_IPA_NAME, "manifest.plist", "index.html", cwd=output)
    run("Encrypted release archive failed integrity check.", "7zz", "t", f"-p{asset_password}", str(archive))


def write_testflight_summary(path, build_number, state, group):
    if path:
        with Path(path).open("a", encoding="utf-8") as stream:
            stream.write(f"## TinyPY TestFlight\n\n- Build: `{build_number}`\n"
                         f"- Processing: `{state}`\n- Internal group: `{group}`\n")


def testflight(api, scratch, source, identifier, extension_id, app_group):
    build_number = testflight_build_number(required("GITHUB_RUN_NUMBER"), required("GITHUB_RUN_ATTEMPT"))
    state, group = "NOT_UPLOADED", "Not confirmed"

    def record_state(value):
        nonlocal state
        state = value

    try:
        app_id = exact_app(api, identifier)["id"]
        output = scratch / "testflight"
        app, extension, info = stage_app(source, output, identifier, extension_id, app_group)
        version = info["CFBundleShortVersionString"]
        check_build_number(api, app_id, version, build_number)
        ipa = sign_testflight(api, scratch, source, output, app, extension, identifier, extension_id, app_group,
                              build_number)
        upload_testflight(api, scratch, ipa, app_id, identifier, build_number, version)
        state = "AWAITING_PROCESSING"
        # The group has access to all builds, so set it up first: if processing outlasts the wait,
        # the build still reaches the owner's TestFlight app when Apple finishes.
        group = ensure_internal_group(api, app_id, account_holder_email(api))["attributes"]["name"]
        wait_for_processed_build(api, app_id, version, build_number, on_state=record_state)
        print(f"TestFlight build {build_number}: {state}; internal group {group}.")
    finally:
        write_testflight_summary(os.environ.get("GITHUB_STEP_SUMMARY"), build_number, state, group)


def sign_testflight(api, scratch, source, output, app, extension, identifier, extension_id, app_group, build_number):
    team = development_team()
    set_testflight_plists(app, extension, build_number, runner_toolchain())
    privacy = Path(__file__).with_name("PrivacyInfo.xcprivacy")
    if not privacy.is_file():
        raise SigningError("tinypy/signing/PrivacyInfo.xcprivacy is missing.")
    framework_privacy = Path(__file__).with_name("PrivacyInfo.framework.xcprivacy")
    if not framework_privacy.is_file():
        raise SigningError("tinypy/signing/PrivacyInfo.framework.xcprivacy is missing.")
    add_privacy_manifests(app, extension, privacy, framework_privacy)
    cert_id, cert_der, pem = load_identity(api, scratch)
    targets = [(app, identifier, "App", "app.entitlements"),
               (extension, extension_id, "Keyboard", "keyboard.entitlements")]
    bundle_records = [api.prepare(bundle_id, f"TinyPY {label}") for _, bundle_id, label, _ in targets]
    entitlements = {}
    for target, bundle_record in zip(targets, bundle_records):
        bundle, bundle_id, label, template = target
        profile_path = bundle / "embedded.mobileprovision"
        profile = provision_app_store(api, profile_path, bundle_record, bundle_id, app_group, team,
                                      cert_id, cert_der, label)
        signing_file = scratch / template
        signing_entitlements(source.parent.parent / "assets" / template, profile, bundle_id, app_group, team,
                             signing_file, testflight=True)
        entitlements[bundle] = signing_file
        print(f"{label} App Store profile expires {profile['ExpirationDate'].isoformat()}Z.")

    sign_and_verify(api, scratch, pem, cert_der, app, extension, entitlements)
    run(f"Could not package {TESTFLIGHT_IPA_NAME}.", "zip", "-q", "-y", "-r", TESTFLIGHT_IPA_NAME, "Payload", cwd=output)
    return output / TESTFLIGHT_IPA_NAME


def altool_report(raw, *secrets, limit=80):
    """altool's own messages for the log: the last lines, without the key ID or issuer, never the key."""
    text = raw.decode("utf-8", "replace")
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    lines = [line.rstrip()[:400] for line in text.splitlines() if line.strip()]
    lines = [line for line in lines if "PRIVATE KEY" not in line]
    return "\n".join(lines[-limit:])


def upload_testflight(api, scratch, ipa, app_id, identifier, build_number, version):
    if not re.fullmatch(r"[A-Za-z0-9]+", api.key_id):
        raise SigningError("Invalid ASC_KEY_ID for altool.")
    key_dir = scratch / "api-keys"
    key_dir.mkdir()
    shutil.copyfile(api.key, key_dir / f"AuthKey_{api.key_id}.p8")
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("ADHOC_", "ASC_"))}
    env["API_PRIVATE_KEYS_DIR"] = str(key_dir)
    command = upload_command(ipa, app_id, identifier, build_number, version, api.key_id, api.issuer)
    print(f"Uploading TinyPY {version} ({build_number}) to App Store Connect.", flush=True)
    try:
        result = subprocess.run(command, env=env, capture_output=True, check=False, timeout=1200)
    except subprocess.TimeoutExpired:
        raise SigningError("altool timed out after 20 minutes; check App Store Connect before retrying.") from None
    output = altool_report(result.stdout + b"\n" + result.stderr, api.key_id, api.issuer)
    if output:
        print("altool says:\n" + output, flush=True)
    if result.returncode:
        codes = sorted(set(re.findall(r"\bITMS-[0-9]{5}\b", output)))
        detail = f": {', '.join(codes)}" if codes else ""
        raise SigningError(f"altool upload failed (exit {result.returncode}{detail}); its messages are printed above.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("prepare-identifiers", "bootstrap-certificate", "renew-certificate", "release", "testflight"))
    parser.add_argument("--app", type=Path, default=Path("build/OS64/src/Fcitx5.app"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    identifier, extension, group = bundle_ids(os.environ.get("BUNDLE_IDENTIFIER", "app.tinypy.ios"))
    os.umask(0o077)
    openssl = os.environ.get("OPENSSL_BIN") or shutil.which("openssl")
    if not openssl:
        raise SigningError("OpenSSL is missing from the xcode-27 runner.")
    with tempfile.TemporaryDirectory(prefix="tinypy-sign-", dir=os.environ.get("RUNNER_TEMP")) as temp:
        scratch = Path(temp)
        api = AppleAPI(scratch, openssl)
        if args.operation == "prepare-identifiers":
            api.prepare(identifier, "TinyPY App")
            api.prepare(extension, "TinyPY Keyboard")
            print(f"App Groups enabled. Associate {group} with both App IDs in the Apple Developer portal.")
        elif args.operation in ("bootstrap-certificate", "renew-certificate"):
            create_identity(api, scratch, args.output, renew=args.operation == "renew-certificate")
        elif args.operation == "release":
            release(api, scratch, args.app, args.output, identifier, extension, group)
        else:
            testflight(api, scratch, args.app, identifier, extension, group)


if __name__ == "__main__":
    try:
        main()
    except SigningError as error:
        sys.exit(str(error))
    except (KeyError, ValueError, OSError, plistlib.InvalidFileException) as error:
        sys.exit(f"Signing stopped: malformed input, Apple response, or runner file ({type(error).__name__}).")
