import base64
import hashlib
import os
import re
import secrets
import subprocess
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from asc import SigningError, required


CERT_TYPE = "DISTRIBUTION"
RENEWAL_WINDOW_SECONDS = 14 * 24 * 60 * 60


def run(message, *args, env=None, cwd=None):
    result = subprocess.run(args, capture_output=True, env=env, cwd=cwd, check=False)
    if result.returncode:
        raise SigningError(message)
    return result.stdout


def password(name):
    value = required(name)
    if not re.fullmatch(r"[!-~]{32,128}", value):
        raise SigningError(f"{name} must be a randomly generated 32 to 128 character ASCII password without spaces.")
    return value


def create_identity(api, scratch, output, *, renew):
    key_password = password("ADHOC_P12_PASSWORD")
    if os.environ.get("ADHOC_P12_BASE64", "").strip() and not renew:
        raise SigningError("A reusable certificate is already configured. Use release or renew-certificate.")
    key, csr, cert, backup = (scratch / name for name in ("key.pem", "request.csr", "cert.der", "backup.p12"))
    run("Could not generate a signing key and CSR.", api.openssl, "req", "-new", "-newkey", "rsa:2048",
        "-noenc", "-subj", "/CN=TinyPY Ad Hoc CI", "-keyout", str(key), "-out", str(csr))
    issued = api.create("certificates", {"certificateType": CERT_TYPE, "csrContent": csr.read_text("ascii")})
    cert.write_bytes(base64.b64decode(issued["attributes"]["certificateContent"], validate=True))
    run("Could not encrypt the issued Apple Distribution identity.", api.openssl, "pkcs12", "-export",
        "-inkey", str(key), "-in", str(cert), "-out", str(backup), "-passout", "env:KEY_PASSWORD",
        "-keypbe", "AES-256-CBC", "-certpbe", "AES-256-CBC", "-macalg", "sha256", "-iter", "200000",
        env={**os.environ, "KEY_PASSWORD": key_password})
    output.mkdir(parents=True, exist_ok=True)
    (output / "ADHOC_P12_BASE64.txt").write_bytes(base64.b64encode(backup.read_bytes()) + b"\n")
    print("Apple Distribution certificate issued; export is AES-256 encrypted. Expires "
          + datetime.fromisoformat(issued["attributes"]["expirationDate"].replace("Z", "+00:00")).isoformat())


def load_identity(api, scratch):
    encoded = required("ADHOC_P12_BASE64")
    key_password = password("ADHOC_P12_PASSWORD")
    backup, pem, certificate = (scratch / name for name in ("backup.p12", "identity.pem", "cert.der"))
    try:
        backup.write_bytes(base64.b64decode("".join(encoded.split()), validate=True))
    except ValueError:
        raise SigningError("ADHOC_P12_BASE64 is not the complete certificate backup text.") from None
    run("Cannot unlock the certificate backup. Check ADHOC_P12_BASE64 and ADHOC_P12_PASSWORD.",
        api.openssl, "pkcs12", "-in", str(backup), "-noenc", "-out", str(pem), "-passin", "env:KEY_PASSWORD",
        env={**os.environ, "KEY_PASSWORD": key_password})
    run("Cannot read the certificate from the backup.", api.openssl, "x509", "-in", str(pem), "-outform", "DER",
        "-out", str(certificate))
    run("Apple Distribution certificate expires within 14 days. Run renew-certificate.", api.openssl, "x509",
        "-in", str(certificate), "-inform", "DER", "-checkend", str(RENEWAL_WINDOW_SECONDS), "-noout")
    cert_data = certificate.read_bytes()
    serial = run("Cannot read the certificate serial number.", api.openssl, "x509", "-in", str(pem),
                 "-serial", "-noout").decode().strip().split("=", 1)[1]
    for entry in api.items("/v1/certificates", {"filter[serialNumber]": serial}):
        attributes = entry["attributes"]
        if attributes.get("certificateType") == CERT_TYPE and base64.b64decode(
            attributes["certificateContent"], validate=True
        ) == cert_data:
            expires = datetime.fromisoformat(attributes["expirationDate"].replace("Z", "+00:00"))
            if expires <= datetime.now(timezone.utc):
                break
            print(f"Apple Distribution certificate expires {expires.isoformat()}")
            return entry["id"], cert_data, pem
    raise SigningError("Certificate backup is not an active Apple Distribution identity for this API team.")


@contextmanager
def signing_keychain(openssl, scratch, pem, certificate, intermediate):
    import_file = scratch / "import.p12"
    import_password = secrets.token_hex(32)
    chain_password = secrets.token_hex(32)
    keychain = str(scratch / "release.keychain-db")
    run("Could not prepare the temporary macOS keychain import.", openssl, "pkcs12", "-export", "-in", str(pem),
        "-out", str(import_file), "-passout", "env:IMPORT_PASSWORD", "-keypbe", "PBE-SHA1-3DES",
        "-certpbe", "PBE-SHA1-3DES", "-macalg", "sha1",
        env={**os.environ, "IMPORT_PASSWORD": import_password})
    search_list = run("Could not read the macOS keychain search list.", "security", "list-keychains", "-d", "user")
    previous = re.findall(r'"([^"\n]+)"', search_list.decode())
    run("Could not create a temporary macOS keychain.", "security", "create-keychain", "-p", chain_password, keychain)
    try:
        run("Could not enable keychain lookup for signing.", "security", "list-keychains", "-d", "user", "-s",
            keychain, *previous)
        run("Could not unlock the signing keychain.", "security", "unlock-keychain", "-p", chain_password, keychain)
        if intermediate.is_file() and intermediate.stat().st_size:
            run("Could not import the Apple WWDR intermediate certificate.", "security", "import", str(intermediate),
                "-k", keychain)
        run("Could not import the Apple Distribution identity.", "security", "import", str(import_file), "-f", "pkcs12",
            "-k", keychain, "-P", import_password, "-T", "/usr/bin/codesign")
        run("Could not allow codesign to use the temporary keychain.", "security", "set-key-partition-list", "-S",
            "apple-tool:,apple:,codesign:", "-s", "-k", chain_password, keychain)
        fingerprint = hashlib.sha1(certificate).hexdigest().upper()
        identities = run("Could not list code-signing identities.", "security", "find-identity", "-v", "-p",
                         "codesigning", keychain).decode()
        if fingerprint not in identities:
            raise SigningError("Apple Distribution identity is not trusted. Check the runner's Apple WWDR G3 chain.")
        yield keychain, fingerprint
    finally:
        restore = subprocess.run(["security", "list-keychains", "-d", "user", "-s", *previous], capture_output=True)
        remove = subprocess.run(["security", "delete-keychain", keychain], capture_output=True)
        if restore.returncode or remove.returncode:
            raise SigningError("Temporary signing keychain cleanup failed; discard this runner before reuse.")
