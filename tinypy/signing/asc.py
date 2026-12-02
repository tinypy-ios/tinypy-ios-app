import base64
import json
import os
import re
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


ORIGIN = "https://api.appstoreconnect.apple.com"
UDID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{8}-[0-9a-f]{16})", re.IGNORECASE)


class SigningError(Exception):
    pass


class AppleError(SigningError):
    """An HTTP error from Apple's API, with the status and Apple's error codes for callers that branch on them."""

    def __init__(self, message, status, codes=()):
        super().__init__(message)
        self.status = status
        self.codes = tuple(codes)


def mask(text, secrets, shortest=1):
    """Replace every secret value in text with ***, longest first."""
    for secret in sorted({value for value in secrets if value and len(value) >= shortest}, key=len, reverse=True):
        text = text.replace(secret, "***")
    return text


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise SigningError(f"Missing Actions secret: {name}. See docs/SIGNING.md.")
    return value


def parse_devices(text):
    devices = {}
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        udid, separator, name = line.partition(",")
        udid, name = udid.strip().upper(), name.strip()
        if not separator or not UDID.fullmatch(udid) or not name or "," in name:
            raise SigningError(f"ADHOC_DEVICES line {number}: expected one iPhone UDID,name pair.")
        if udid in devices:
            raise SigningError(f"ADHOC_DEVICES line {number}: duplicate UDID.")
        devices[udid] = name
    if not 1 <= len(devices) <= 100:
        raise SigningError("ADHOC_DEVICES must contain 1 to 100 iPhone UDIDs.")
    return devices


def base64url(content):
    return base64.urlsafe_b64encode(content).rstrip(b"=")


def es256_signature(der):
    if len(der) < 8 or der[0] != 0x30 or der[1] != len(der) - 2:
        raise SigningError("ASC_KEY_P8 must be an Apple P-256 team API key.")
    parts = []
    offset = 2
    for _ in range(2):
        if offset + 2 > len(der) or der[offset] != 0x02:
            raise SigningError("Invalid P-256 JWT signature.")
        size = der[offset + 1]
        integer = der[offset + 2 : offset + 2 + size]
        if not 1 <= size <= 33 or len(integer) != size or integer[0] & 0x80:
            raise SigningError("Invalid P-256 JWT signature integer.")
        parts.append(integer.lstrip(b"\x00").rjust(32, b"\x00"))
        offset += 2 + size
    if offset != len(der) or any(len(part) != 32 for part in parts):
        raise SigningError("Invalid P-256 JWT signature length.")
    return b"".join(parts)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, *args):
        return None


class AppleAPI:
    read_only = False  # dry runs: refuse every request that is not a GET
    explain = False    # add Apple's own error codes and details to raised errors
    private = ()       # values that must never appear in error text (contact details)

    def __init__(self, scratch, openssl):
        self.openssl = openssl
        self.key_id = required("ASC_KEY_ID")
        self.issuer = required("ASC_ISSUER_ID")
        self.key = Path(scratch, "api.p8")
        p8 = required("ASC_KEY_P8")
        if not p8.isascii():
            raise SigningError("ASC_KEY_P8 must be the original Apple .p8 text.")
        self.key.write_text(p8 + "\n", encoding="ascii")
        self.opener = build_opener(NoRedirect())

    def token(self):
        now = int(time.time())
        header = {"alg": "ES256", "kid": self.key_id, "typ": "JWT"}
        claims = {"iss": self.issuer, "iat": now, "exp": now + 600, "aud": "appstoreconnect-v1"}
        message = b".".join(base64url(json.dumps(part).encode()) for part in (header, claims))
        signature = subprocess.run(
            [self.openssl, "dgst", "-sha256", "-sign", str(self.key)],
            input=message, capture_output=True, check=False,
        )
        if signature.returncode:
            raise SigningError("ASC_KEY_P8 is not readable. Paste the whole downloaded .p8 file.")
        return b".".join((message, base64url(es256_signature(signature.stdout)))).decode()

    def explanation(self, error, data):
        """Apple's error codes, plus its detail text when the request carried no private value."""
        try:
            errors = json.loads(error.read().decode("utf-8", "replace")).get("errors") or []
        except (OSError, ValueError, AttributeError):
            return (), ""
        carried_private = data is not None and any(
            value and value in json.dumps(data, ensure_ascii=False) for value in self.private)
        codes, lines = [], []
        for entry in errors[:5]:
            if not isinstance(entry, dict):
                continue
            code = str(entry.get("code", "UNKNOWN"))
            codes.append(code)
            pointer = (entry.get("source") or {}).get("pointer") if isinstance(entry.get("source"), dict) else None
            detail = "" if carried_private else str(entry.get("detail") or entry.get("title") or "")[:300]
            lines.append(code + (f" at {pointer}" if pointer else "") + (f": {detail}" if detail else ""))
        return codes, mask("; ".join(lines), self.private)

    def request(self, method, path, *, query=None, data=None):
        url = ORIGIN + path if path.startswith("/") else path
        parsed = urlsplit(url)
        if (parsed.scheme, parsed.netloc) != ("https", "api.appstoreconnect.apple.com"):
            raise SigningError("Unexpected App Store Connect API host.")
        if self.read_only and method != "GET":
            raise SigningError(f"Dry run: refusing {method} {parsed.path}.")
        if query:
            url += "?" + urlencode(query)
        try:
            with self.opener.open(
                Request(
                    url,
                    data=json.dumps({"data": data}).encode() if data is not None else None,
                    headers={"Authorization": "Bearer " + self.token(), "Content-Type": "application/json"},
                    method=method,
                ),
                timeout=30,
            ) as response:
                if response.status == 204:
                    return None
                return json.load(response)
        except HTTPError as error:
            route = re.sub(r"^/v1/([^/]+).*", r"/v1/\1", parsed.path)
            hints = {
                401: "Check the team API key secrets and whether the key is active.",
                403: "Check Apple membership, pending agreements, and the team key's Admin access.",
                409: "Check for a conflicting identifier, disabled device, or exhausted Apple quota.",
                422: "Check the requested resource in Certificates, Identifiers & Profiles.",
                429: "Apple rate-limited the request; wait before retrying.",
            }
            codes, explanation = self.explanation(error, data) if self.explain else ((), "")
            raise AppleError(f"Apple API {method} {route}: HTTP {error.code}. "
                             f"{explanation or hints.get(error.code, 'Try again later.')}",
                             error.code, codes) from None
        except (URLError, TimeoutError):
            raise SigningError("Could not reach the Apple API. Check runner connectivity, then retry.") from None

    def items(self, path, query=None):
        while path:
            result = self.request("GET", path, query=query)
            yield from result["data"]
            path = (result.get("links") or {}).get("next")
            query = None

    def create(self, kind, attributes, relationships=None):
        data = {"type": kind, "attributes": attributes}
        if relationships:
            data["relationships"] = relationships
        return self.request("POST", f"/v1/{kind}", data=data)["data"]

    def update(self, kind, identifier, attributes):
        data = {"type": kind, "id": identifier, "attributes": attributes}
        return self.request("PATCH", f"/v1/{kind}/{identifier}", data=data)["data"]

    def prepare(self, identifier, title):
        # Apple's identifier filter also returns longer identifiers that start with this one
        # (app.tinypy.ios finds app.tinypy.ios.Rime too), so keep exact matches only.
        candidates = [item for item in self.items("/v1/bundleIds", {"filter[identifier]": identifier})
                      if item["attributes"].get("identifier") == identifier]
        if len(candidates) > 1:
            raise SigningError("The explicit bundle identifier matched multiple Apple records.")
        entry = candidates[0] if candidates else self.create(
            "bundleIds", {"identifier": identifier, "name": title, "platform": "IOS"}
        )
        capabilities = self.items(f"/v1/bundleIds/{entry['id']}/bundleIdCapabilities")
        if not any(item["attributes"]["capabilityType"] == "APP_GROUPS" for item in capabilities):
            self.create("bundleIdCapabilities", {"capabilityType": "APP_GROUPS"}, {
                "bundleId": relationship("bundleIds", entry["id"]),
            })
        return entry["id"]

    def devices(self, wanted):
        device_ids = []
        for udid, name in wanted.items():
            items = [item for item in self.items("/v1/devices", {"filter[udid]": udid})
                     if str(item["attributes"].get("udid", "")).upper() == udid.upper()]
            if len(items) > 1:
                raise SigningError("A requested device matched multiple Apple records.")
            device = items[0] if items else self.create("devices", {"udid": udid, "name": name, "platform": "IOS"})
            if device["attributes"].get("status") != "ENABLED":
                raise SigningError("A requested device is disabled or pending in Apple's Devices list.")
            device_ids.append(device["id"])
        return device_ids


def relationship(kind, identifier):
    return {"data": {"type": kind, "id": identifier}}
