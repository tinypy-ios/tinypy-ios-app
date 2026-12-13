"""Development-sign Appium's prebuilt WebDriverAgent runner for the registered test iPhones.

The Apple Development identity lives in DEV_P12_BASE64 / DEV_P12_PASSWORD. On the first run (no DEV_P12_BASE64)
it is issued here and its AES-256 encrypted backup is written for the lead to store as DEV_P12_BASE64.
"""
import argparse
import base64
import hashlib
import os
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from asc import AppleAPI, SigningError, parse_devices, relationship, required
from identity import password, run, signing_keychain
from release import decode_profile, development_team, dump_plist, load_plist

CERT_TYPE = "DEVELOPMENT"
PROFILE_TYPE = "IOS_APP_DEVELOPMENT"
RUNNER_ID = "app.tinypy.wda.xctrunner"
TEST_ID = "app.tinypy.wda"
PROFILE_PREFIX = "TinyPY CI WDA Development "
IPA_NAME = "TinyPY-WDA.ipa"
WDA_SHA256 = "2176793538d902f6b1e61291e9997f68d306541f222ea715d256a7c6ce9d4fc5"  # appium/WebDriverAgent v16.15.3


def issue_identity(api, scratch, output):
    key_password = password("DEV_P12_PASSWORD")
    key, csr, cert, cert_pem, pem, backup = (scratch / name for name in (
        "dev-key.pem", "dev.csr", "dev-cert.der", "dev-cert.pem", "dev-identity.pem", "dev-backup.p12"))
    run("Could not generate a development key and CSR.", api.openssl, "req", "-new", "-newkey", "rsa:2048",
        "-noenc", "-subj", "/CN=TinyPY WDA Development CI", "-keyout", str(key), "-out", str(csr))
    issued = api.create("certificates", {"certificateType": CERT_TYPE, "csrContent": csr.read_text("ascii")})
    cert.write_bytes(base64.b64decode(issued["attributes"]["certificateContent"], validate=True))
    run("Could not convert the development certificate.", api.openssl, "x509", "-inform", "DER", "-in", str(cert),
        "-out", str(cert_pem))
    pem.write_bytes(key.read_bytes() + cert_pem.read_bytes())
    run("Could not encrypt the Apple Development identity.", api.openssl, "pkcs12", "-export",
        "-inkey", str(key), "-in", str(cert_pem), "-out", str(backup), "-passout", "env:KEY_PASSWORD",
        "-keypbe", "AES-256-CBC", "-certpbe", "AES-256-CBC", "-macalg", "sha256", "-iter", "200000",
        env={**os.environ, "KEY_PASSWORD": key_password})
    output.mkdir(parents=True, exist_ok=True)
    (output / "DEV_P12_BASE64.txt").write_bytes(base64.b64encode(backup.read_bytes()) + b"\n")
    print("Apple Development certificate issued; store the encrypted backup as DEV_P12_BASE64. Expires "
          + issued["attributes"]["expirationDate"])
    return issued["id"], cert.read_bytes(), pem


def load_identity(api, scratch):
    key_password = password("DEV_P12_PASSWORD")
    backup, pem, certificate = (scratch / name for name in ("dev-backup.p12", "dev-identity.pem", "dev-cert.der"))
    backup.write_bytes(base64.b64decode("".join(required("DEV_P12_BASE64").split()), validate=True))
    run("Cannot unlock DEV_P12_BASE64 with DEV_P12_PASSWORD.", api.openssl, "pkcs12", "-in", str(backup), "-noenc",
        "-out", str(pem), "-passin", "env:KEY_PASSWORD", env={**os.environ, "KEY_PASSWORD": key_password})
    run("Cannot read the development certificate.", api.openssl, "x509", "-in", str(pem), "-outform", "DER",
        "-out", str(certificate))
    data = certificate.read_bytes()
    for entry in api.items("/v1/certificates", {"filter[certificateType]": CERT_TYPE}):
        attributes = entry["attributes"]
        if base64.b64decode(attributes["certificateContent"], validate=True) == data:
            if datetime.fromisoformat(attributes["expirationDate"].replace("Z", "+00:00")) <= datetime.now(timezone.utc):
                break
            print(f"Apple Development certificate expires {attributes['expirationDate']}")
            return entry["id"], data, pem
    raise SigningError("DEV_P12_BASE64 is not an active Apple Development certificate for this team.")


def enabled_devices(api, wanted):
    """Register missing devices and keep the ENABLED ones; a newly registered iPhone can sit in PROCESSING."""
    enabled, ids = {}, []
    for number, (udid, name) in enumerate(wanted.items(), start=1):
        items = [item for item in api.items("/v1/devices", {"filter[udid]": udid})
                 if str(item["attributes"].get("udid", "")).upper() == udid]
        device = items[0] if items else api.create("devices", {"udid": udid, "name": name, "platform": "IOS"})
        status = device["attributes"].get("status")
        print(f"Device {number} ({name}): {status}")
        if status == "ENABLED":
            enabled[udid] = name
            ids.append(device["id"])
    if len(enabled) != len(wanted):
        raise SigningError("Not every ADHOC_DEVICES iPhone is ENABLED yet; rerun once Apple finishes processing.")
    return enabled, ids


def revoke_orphan(api, expiration):
    """Revoke the one development certificate with this exact expiry (one whose key was lost), nothing else."""
    entries = list(api.items("/v1/certificates", {"filter[certificateType]": CERT_TYPE}))
    print(f"{len(entries)} Apple Development certificates on the team.")
    matches = [entry for entry in entries if entry["attributes"].get("expirationDate", "").startswith(expiration)]
    if len(matches) != 1:
        raise SigningError(f"Expected exactly one development certificate expiring {expiration}; found {len(matches)}.")
    api.request("DELETE", f"/v1/certificates/{matches[0]['id']}")
    print(f"Revoked the orphaned development certificate expiring {expiration}.")


def bundle_record(api):
    found = [item for item in api.items("/v1/bundleIds", {"filter[identifier]": RUNNER_ID})
             if item["attributes"].get("identifier") == RUNNER_ID]
    if len(found) > 1:
        raise SigningError("The WDA bundle identifier matched multiple Apple records.")
    return (found[0] if found else api.create(
        "bundleIds", {"identifier": RUNNER_ID, "name": "TinyPY WDA Runner", "platform": "IOS"}))["id"]


def profile_problem(profile, team, udids, cert_der):
    if profile.get("Entitlements", {}).get("application-identifier") != f"{team}.{RUNNER_ID}":
        return "wrong application identifier"
    if profile.get("Entitlements", {}).get("get-task-allow") is not True:
        return "not a development profile"
    if {str(item).upper() for item in profile.get("ProvisionedDevices", [])} != set(udids):
        return "device list differs from ADHOC_DEVICES"
    if cert_der not in profile.get("DeveloperCertificates", []):
        return "does not contain the development certificate"
    return None


def provision(api, scratch, team, udids, device_ids, cert_id, cert_der):
    bundle = bundle_record(api)
    path = scratch / "wda.mobileprovision"

    def check(entry):
        path.write_bytes(base64.b64decode(entry["attributes"]["profileContent"], validate=True))
        profile = decode_profile(path)
        return profile, profile_problem(profile, team, udids, cert_der)

    entries = [entry for entry in api.items(f"/v1/bundleIds/{bundle}/profiles")
               if entry["attributes"].get("profileType") == PROFILE_TYPE
               and entry["attributes"].get("profileState") == "ACTIVE"
               and entry["attributes"].get("name", "").startswith(PROFILE_PREFIX)]
    for entry in sorted(entries, key=lambda item: item["attributes"]["expirationDate"], reverse=True):
        profile, problem = check(entry)
        if not problem:
            return path, profile
    entry = api.create("profiles", {"name": PROFILE_PREFIX + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S"),
                                    "profileType": PROFILE_TYPE}, {
        "bundleId": relationship("bundleIds", bundle),
        "certificates": {"data": [relationship("certificates", cert_id)["data"]]},
        "devices": {"data": [relationship("devices", device_id)["data"] for device_id in device_ids]},
    })
    profile, problem = check(entry)
    if problem:
        raise SigningError(f"WDA provisioning: {problem}")
    return path, profile


def unpack_runner(archive, scratch):
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != WDA_SHA256:
        raise SigningError("WebDriverAgentRunner-Runner.zip does not match the pinned v16.15.3 checksum.")
    payload = scratch / "Payload"
    with zipfile.ZipFile(archive) as source:
        source.extractall(payload)
    apps = list(payload.rglob("WebDriverAgentRunner-Runner.app"))
    if len(apps) != 1:
        raise SigningError("Expected one WebDriverAgentRunner-Runner.app in the archive.")
    app = apps[0]
    if app.parent != payload:
        app = Path(shutil.move(str(app), payload / app.name))
    for dsym in app.rglob("*.dSYM"):
        shutil.rmtree(dsym)
    for path in app.rglob("*"):  # zipfile drops the executable bits
        if path.is_file():
            path.chmod(0o755)
    return payload, app


def sign_runner(api, scratch, app, profile_path, profile, team, cert_der, pem):
    info = load_plist(app / "Info.plist")
    info["CFBundleIdentifier"] = RUNNER_ID
    dump_plist(app / "Info.plist", info)
    test = app / "PlugIns" / "WebDriverAgentRunner.xctest"
    test_info = load_plist(test / "Info.plist")
    test_info["CFBundleIdentifier"] = TEST_ID
    dump_plist(test / "Info.plist", test_info)
    shutil.copyfile(profile_path, app / "embedded.mobileprovision")
    wanted = {"application-identifier": f"{team}.{RUNNER_ID}", "com.apple.developer.team-identifier": team,
              "get-task-allow": True}
    if any(profile["Entitlements"].get(key) != value for key, value in wanted.items()):
        raise SigningError("WDA entitlements are not authorized by the development profile.")
    entitlements = scratch / "wda.entitlements"
    dump_plist(entitlements, wanted)
    nested = sorted({*app.rglob("*.framework"), *app.rglob("*.dylib"), *app.rglob("*.xctest")},
                    key=lambda path: -len(path.parts))
    intermediate = Path(os.environ.get("RUNNER_TEMP", scratch), "AppleWWDRCAG3.cer")
    with signing_keychain(api.openssl, scratch, pem, cert_der, intermediate) as (keychain, fingerprint):
        base = ("codesign", "--force", "--sign", fingerprint, "--keychain", keychain, "--timestamp=none")
        for path in nested:
            run(f"codesign failed for {path.name}.", *base, str(path))
        run("codesign failed for the WDA runner.", *base, "--entitlements", str(entitlements), str(app))
        run("WDA signature verification failed.", "codesign", "--verify", "--deep", "--strict", str(app))
    print(f"WDA runner signed as {RUNNER_ID}; {len(nested)} nested bundles; "
          f"{len(profile['ProvisionedDevices'])} devices; profile expires {profile['ExpirationDate'].isoformat()}Z.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runner-zip", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--revoke-expiration", default="", help="revoke the orphaned certificate with this expiry")
    args = parser.parse_args()
    os.umask(0o077)
    openssl = os.environ.get("OPENSSL_BIN") or shutil.which("openssl")
    if not openssl:
        raise SigningError("OpenSSL is missing from this runner.")
    team, udids = development_team(), parse_devices(required("ADHOC_DEVICES"))
    with tempfile.TemporaryDirectory(prefix="tinypy-wda-", dir=os.environ.get("RUNNER_TEMP")) as temp:
        scratch = Path(temp)
        api = AppleAPI(scratch, openssl)
        udids, device_ids = enabled_devices(api, udids)  # before any certificate is issued
        if args.revoke_expiration.strip():
            revoke_orphan(api, args.revoke_expiration.strip())
        if os.environ.get("DEV_P12_BASE64", "").strip():
            cert_id, cert_der, pem = load_identity(api, scratch)
        else:
            cert_id, cert_der, pem = issue_identity(api, scratch, args.output)
        profile_path, profile = provision(api, scratch, team, udids, device_ids, cert_id, cert_der)
        payload, app = unpack_runner(args.runner_zip, scratch)
        sign_runner(api, scratch, app, profile_path, profile, team, cert_der, pem)
        args.output.mkdir(parents=True, exist_ok=True)
        run("Could not package the WDA IPA.", "zip", "-q", "-y", "-r", str((args.output / IPA_NAME).resolve()),
            "Payload", cwd=payload.parent)
        print(f"{IPA_NAME} written.")


if __name__ == "__main__":
    try:
        main()
    except SigningError as error:
        sys.exit(str(error))
    except (KeyError, ValueError, OSError) as error:
        sys.exit(f"WDA signing stopped: malformed input, Apple response, or runner file ({type(error).__name__}).")
