import argparse
import base64
import html
import os
import plistlib
import re
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from asc import AppleAPI, SigningError, parse_devices, relationship, required
from identity import create_identity, load_identity, password, run, signing_keychain


GROUPS = "com.apple.security.application-groups"
PROFILE_TYPE = "IOS_APP_ADHOC"
SIGNED_IPA_NAME = "TinyPY.ipa"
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


def signing_entitlements(template_path, profile, identifier, app_group, team, path):
    if not template_path.is_file():
        raise SigningError(f"The CI device artifact lacks the signing entitlements: {template_path.name}.")
    template = load_plist(template_path)
    if template != {GROUPS: [app_group]}:
        raise SigningError(f"{template_path.name} differs from the expected App Group; check APP_GROUP_IDENTIFIER.")
    requested = {**template, "application-identifier": f"{team}.{identifier}",
                 "com.apple.developer.team-identifier": team, "get-task-allow": False}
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


def release(api, scratch, source, artifacts, identifier, extension_id, app_group):
    team, udids, base = development_team(), parse_devices(required("ADHOC_DEVICES")), ota_base()
    asset_password = password("ADHOC_ASSET_PASSWORD")
    if asset_password == password("ADHOC_P12_PASSWORD"):
        raise SigningError("ADHOC_ASSET_PASSWORD must differ from ADHOC_P12_PASSWORD.")
    output = scratch / "ota"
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

    intermediate = Path(os.environ["RUNNER_TEMP"], "AppleWWDRCAG3.cer")
    with signing_keychain(api.openssl, scratch, pem, cert_der, intermediate) as (keychain, fingerprint):
        sign_bundle(app, extension, keychain, fingerprint, entitlements)
        for bundle, _, label, _ in targets:
            signed_result = subprocess.run(["codesign", "-d", "--entitlements", "-", str(bundle)],
                                           capture_output=True, check=False)
            if signed_result.returncode:
                raise SigningError(f"Cannot read signed {label} entitlements.")
            try:
                signed = plistlib.loads(signed_result.stdout or signed_result.stderr)
            except plistlib.InvalidFileException:
                raise SigningError(f"Signed {label} entitlements are not a property list.") from None
            if signed != load_plist(entitlements[bundle]):
                raise SigningError(f"Signed {label} entitlements differ from the authorized entitlements.")
            print(f"{label}: signed App Group and application-identifier verified.")

    run(f"Could not package {SIGNED_IPA_NAME}.", "zip", "-q", "-y", "-r", SIGNED_IPA_NAME, "Payload", cwd=output)
    write_ota(output, base, info)
    artifacts.mkdir(parents=True, exist_ok=True)
    archive = artifacts.resolve() / "TinyPY-Ad-Hoc.7z"
    run("Could not encrypt the release archive.", "7zz", "a", "-t7z", "-mx=1", "-mhe=on",
        f"-p{asset_password}", str(archive), SIGNED_IPA_NAME, "manifest.plist", "index.html", cwd=output)
    run("Encrypted release archive failed integrity check.", "7zz", "t", f"-p{asset_password}", str(archive))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("prepare-identifiers", "bootstrap-certificate", "renew-certificate", "release"))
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
        else:
            release(api, scratch, args.app, args.output, identifier, extension, group)


if __name__ == "__main__":
    try:
        main()
    except SigningError as error:
        sys.exit(str(error))
    except (KeyError, ValueError, OSError, plistlib.InvalidFileException) as error:
        sys.exit(f"Signing stopped: malformed input, Apple response, or runner file ({type(error).__name__}).")
