import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "tinypy_asc", Path(__file__).resolve().parents[1] / "signing" / "asc.py"
)
asc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(asc)


def bundle(record_id, identifier):
    return {"id": record_id, "attributes": {"identifier": identifier}}


class FakeAPI(asc.AppleAPI):
    """AppleAPI with Apple's prefix-matching list filter and no network."""

    def __init__(self, bundles=(), devices=()):
        self.bundles = list(bundles)
        self.device_records = list(devices)
        self.created = []

    def items(self, path, query=None):
        if path == "/v1/bundleIds":
            prefix = query["filter[identifier]"]
            return iter([b for b in self.bundles if b["attributes"]["identifier"].startswith(prefix)])
        if path == "/v1/devices":
            wanted = query["filter[udid]"].upper()
            return iter([d for d in self.device_records if d["attributes"]["udid"].upper().startswith(wanted)])
        if path.endswith("/bundleIdCapabilities"):
            return iter([{"attributes": {"capabilityType": "APP_GROUPS"}}])
        raise AssertionError(path)

    def create(self, kind, attributes, relationships=None):
        self.created.append((kind, attributes))
        return {"id": "new", "attributes": attributes}


def test_app_identifier_ignores_extension_identifier():
    api = FakeAPI([bundle("APP", "app.tinypy.ios"), bundle("EXT", "app.tinypy.ios.Rime")])
    assert api.prepare("app.tinypy.ios", "TinyPY App") == "APP"
    assert api.prepare("app.tinypy.ios.Rime", "TinyPY Keyboard") == "EXT"
    assert api.created == []


def test_missing_identifier_is_created_even_when_a_longer_one_exists():
    api = FakeAPI([bundle("EXT", "app.tinypy.ios.Rime")])
    assert api.prepare("app.tinypy.ios", "TinyPY App") == "new"
    assert api.created == [("bundleIds", {"identifier": "app.tinypy.ios", "name": "TinyPY App", "platform": "IOS"})]


def test_true_duplicate_identifier_is_still_refused():
    api = FakeAPI([bundle("A", "app.tinypy.ios"), bundle("B", "app.tinypy.ios")])
    with pytest.raises(asc.SigningError, match="multiple"):
        api.prepare("app.tinypy.ios", "TinyPY App")


def test_device_lookup_matches_udid_exactly_and_ignores_case():
    udid = "00008150-0012345678901234"
    record = {"id": "DEV", "attributes": {"udid": udid.lower(), "status": "ENABLED"}}
    api = FakeAPI(devices=[record])
    assert api.devices({udid: "Owner iPhone"}) == ["DEV"]
    assert api.created == []
