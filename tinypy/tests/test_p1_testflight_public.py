import importlib.util
import io
import json
import re
import sys
from pathlib import Path
from urllib.error import HTTPError

import pytest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT.parent / ".github" / "workflows" / "release.yml"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "signing" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


asc = load("asc")
load("identity")
release = load("release")

CONTACT = {
    "BETA_FEEDBACK_EMAIL": "feedback-zebra@example.org",
    "BETA_CONTACT_FIRST_NAME": "Quillon",
    "BETA_CONTACT_LAST_NAME": "Vandermeer",
    "BETA_CONTACT_PHONE": "+86 139 5550 0147",
    "BETA_CONTACT_EMAIL": "reviewer-okapi@example.org",
}
LINK = "https://testflight.apple.com/join/AbCdEf12"


def build(identifier, number, **attributes):
    return {"type": "builds", "id": identifier, "attributes": {
        "version": number, "processingState": "VALID", "expired": False, "usesNonExemptEncryption": False,
        "buildAudienceType": "APP_STORE_ELIGIBLE", **attributes}}


class FakeConnect(asc.AppleAPI):
    """App Store Connect in memory. Only `request` is replaced, so every write the operation makes is recorded."""

    def __init__(self, builds=None, link_needs_approval=False):
        self.calls = []
        self.builds = builds or [build("build-new", "4201"), build("build-old", "4101")]
        self.external = {entry["id"]: "READY_FOR_BETA_SUBMISSION" for entry in self.builds}
        self.app_localizations, self.build_localizations, self.groups, self.submissions = [], [], [], []
        self.group_builds = {}
        self.review_detail = {"type": "betaAppReviewDetails", "id": "123", "attributes": {
            "contactFirstName": None, "contactLastName": None, "contactPhone": None, "contactEmail": None,
            "demoAccountName": None, "demoAccountPassword": None, "demoAccountRequired": False, "notes": None}}
        self.link_needs_approval = link_needs_approval
        self.fail = {}  # (method, route) -> AppleError raised instead of answering
        self.serial = 0

    def writes(self):
        return [(method, path) for method, path, _ in self.calls if method != "GET"]

    def new(self, kind, data, **extra):
        self.serial += 1
        return {"type": kind, "id": f"{kind}-{self.serial}", "attributes": dict(data.get("attributes") or {}), **extra}

    def approved(self):
        return any(state in ("BETA_APPROVED", "IN_BETA_TESTING") for state in self.external.values())

    def link_guard(self, attributes):
        if self.link_needs_approval and attributes.get("publicLinkEnabled") and not self.approved():
            raise asc.AppleError("Apple API: HTTP 409. STATE_ERROR", 409, ("STATE_ERROR",))

    def request(self, method, path, *, query=None, data=None):
        self.calls.append((method, path, data))
        query = query or {}
        route = re.sub(r"^/v1/([^/]+).*", r"/v1/\1", path)
        if (method, route) in self.fail:
            raise self.fail[(method, route)]
        parts = path.strip("/").split("/")[1:]
        kind = parts[0]
        if method == "GET":
            return {"data": self.read(kind, parts, query)}
        if method == "POST" and len(parts) == 4 and parts[2:] == ["relationships", "builds"]:
            self.group_builds[parts[1]] += [entry["id"] for entry in data]
            return None
        if method == "POST":
            return {"data": self.post(kind, data)}
        if method == "PATCH":
            return {"data": self.patch(kind, parts[1], data)}
        raise AssertionError((method, path))

    def read(self, kind, parts, query):
        if kind == "apps":
            return [{"type": "apps", "id": "123", "attributes": {"bundleId": "app.tinypy.ios"}}]
        if kind == "builds" and len(parts) == 1:
            found = self.builds
            if "filter[version]" in query:
                found = [entry for entry in found if entry["attributes"]["version"] == query["filter[version]"]]
            if query.get("filter[processingState]"):
                found = [entry for entry in found if entry["attributes"]["processingState"] == query["filter[processingState]"]]
            if query.get("filter[expired]") == "false":
                found = [entry for entry in found if not entry["attributes"]["expired"]]
            return found
        if kind == "builds" and parts[2] == "preReleaseVersion":
            return {"type": "preReleaseVersions", "id": "v1", "attributes": {"version": "0.1.0", "platform": "IOS"}}
        if kind == "builds" and parts[2] == "buildBetaDetail":
            return {"type": "buildBetaDetails", "id": parts[1], "attributes": {"externalBuildState": self.external[parts[1]]}}
        if kind == "betaAppLocalizations":
            return list(self.app_localizations)
        if kind == "betaAppReviewDetails":
            return [self.review_detail]
        if kind == "betaBuildLocalizations":
            return [entry for entry in self.build_localizations if entry["build"] == query["filter[build]"]]
        if kind == "betaAppReviewSubmissions":
            return [entry for entry in self.submissions if entry["build"] == query["filter[build]"]]
        if kind == "betaGroups" and len(parts) == 1:
            # Like Apple's other name filters, this one also returns longer names.
            return [entry for entry in self.groups if entry["attributes"]["name"].startswith(query["filter[name]"])]
        if kind == "betaGroups" and len(parts) == 2:
            return next(entry for entry in self.groups if entry["id"] == parts[1])
        if kind == "betaGroups" and parts[2:] == ["relationships", "builds"]:
            return [{"type": "builds", "id": identifier} for identifier in self.group_builds[parts[1]]]
        raise AssertionError(parts)

    def post(self, kind, data):
        assert data["type"] == kind
        related = {name: value["data"]["id"] for name, value in (data.get("relationships") or {}).items()}
        if kind == "betaAppLocalizations":
            assert related == {"app": "123"}
            assert not any(entry["attributes"]["locale"] == data["attributes"]["locale"] for entry in self.app_localizations)
            entry = self.new(kind, data)
            self.app_localizations.append(entry)
        elif kind == "betaBuildLocalizations":
            entry = self.new(kind, data, build=related["build"])
            assert not any(other["build"] == entry["build"] and other["attributes"]["locale"] == entry["attributes"]["locale"]
                           for other in self.build_localizations)
            self.build_localizations.append(entry)
        elif kind == "betaGroups":
            assert related == {"app": "123"}
            self.link_guard(data["attributes"])
            entry = self.new(kind, data)
            if entry["attributes"].get("publicLinkEnabled"):
                entry["attributes"]["publicLink"] = LINK
            self.groups.append(entry)
            self.group_builds[entry["id"]] = []
        elif kind == "betaAppReviewSubmissions":
            assert set(data) == {"type", "relationships"} and set(related) == {"build"}
            if any(entry["build"] == related["build"] for entry in self.submissions):
                raise asc.AppleError("Apple API: HTTP 409. ENTITY_ERROR", 409, ("ENTITY_ERROR.RELATIONSHIP.INVALID",))
            entry = self.new(kind, {"attributes": {"betaReviewState": "WAITING_FOR_REVIEW"}}, build=related["build"])
            self.submissions.append(entry)
            self.external[related["build"]] = "WAITING_FOR_BETA_REVIEW"
        else:
            raise AssertionError(kind)
        return entry

    def patch(self, kind, identifier, data):
        assert data["type"] == kind and data["id"] == identifier and data["attributes"]
        if kind == "betaAppReviewDetails":
            entry = self.review_detail
        elif kind == "betaGroups":
            self.link_guard(data["attributes"])
            entry = next(entry for entry in self.groups if entry["id"] == identifier)
            if data["attributes"].get("publicLinkEnabled"):
                entry["attributes"]["publicLink"] = LINK
        else:
            pool = {"betaAppLocalizations": self.app_localizations, "betaBuildLocalizations": self.build_localizations,
                    "builds": self.builds}[kind]
            entry = next(entry for entry in pool if entry["id"] == identifier)
        entry["attributes"].update(data["attributes"])
        return entry


@pytest.fixture
def contact(monkeypatch, tmp_path):
    for name, value in CONTACT.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "step-summary.md"))
    return CONTACT


def run(api, tmp_path, **options):
    release.testflight_public(api, "app.tinypy.ios", tmp_path / "out", **options)
    return (tmp_path / "out" / release.PUBLIC_SUMMARY_NAME).read_text("utf-8")


def assert_private(text):
    for value in CONTACT.values():
        assert value not in text


def test_clean_app_gets_test_information_group_link_and_review_submission(contact, tmp_path, capsys):
    api = FakeConnect()
    summary = run(api, tmp_path)

    descriptions = {entry["attributes"]["locale"]: entry["attributes"] for entry in api.app_localizations}
    assert set(descriptions) == {"zh-Hans", "en-US"}
    assert "雾凇拼音" in descriptions["zh-Hans"]["description"] and "RIME" in descriptions["en-US"]["description"]
    assert all(entry["feedbackEmail"] == CONTACT["BETA_FEEDBACK_EMAIL"] for entry in descriptions.values())

    review = api.review_detail["attributes"]
    assert (review["contactFirstName"], review["contactLastName"]) == ("Quillon", "Vandermeer")
    assert (review["contactPhone"], review["contactEmail"]) == (CONTACT["BETA_CONTACT_PHONE"], CONTACT["BETA_CONTACT_EMAIL"])
    assert review["demoAccountRequired"] is False
    for phrase in ("custom keyboard extension", "Settings → General → Keyboard → Keyboards → Add New Keyboard → TinyPY 拼音",
                   "Full Access is optional", "App Group", "Optional features use the network",
                   "relay server to Google", "no account"):
        assert phrase in review["notes"]

    what_to_test = {entry["attributes"]["locale"]: entry for entry in api.build_localizations}
    assert set(what_to_test) == {"zh-Hans", "en-US"}
    assert all(entry["build"] == "build-new" and "pingguo" in entry["attributes"]["whatsNew"] for entry in what_to_test.values())

    (group,) = api.groups
    assert {name: group["attributes"][name] for name in (
        "name", "isInternalGroup", "publicLinkEnabled", "publicLinkLimitEnabled", "publicLinkLimit", "feedbackEnabled",
    )} == {"name": "TinyPY 公开测试", "isInternalGroup": False, "publicLinkEnabled": True,
           "publicLinkLimitEnabled": True, "publicLinkLimit": 50, "feedbackEnabled": True}
    assert "hasAccessToAllBuilds" not in group["attributes"]
    assert api.group_builds[group["id"]] == ["build-new"]
    assert ("POST", f"/v1/betaGroups/{group['id']}/relationships/builds") in api.writes()
    assert [entry["build"] for entry in api.submissions] == ["build-new"]

    for line in ("- Build: `0.1.0 (4201)`", "- Group: `TinyPY 公开测试`", f"- Public link: {LINK}",
                 "- Beta App Review: `WAITING_FOR_REVIEW`"):
        assert line in summary
    assert (tmp_path / "step-summary.md").read_text("utf-8") == summary
    assert_private(summary)
    assert_private(capsys.readouterr().out)


def test_second_run_changes_nothing(contact, tmp_path):
    api = FakeConnect()
    run(api, tmp_path)
    api.calls.clear()
    summary = run(api, tmp_path)
    assert api.writes() == []
    assert (len(api.groups), len(api.app_localizations), len(api.build_localizations), len(api.submissions)) == (1, 2, 2, 1)
    assert "None; everything was in place." in summary and LINK in summary


def test_values_apple_stores_differently_are_not_rewritten(contact, tmp_path):
    api = FakeConnect()
    run(api, tmp_path)
    api.review_detail["attributes"].update(contactPhone="+8613955500147", contactEmail="Reviewer-Okapi@Example.org")
    api.app_localizations[0]["attributes"]["description"] += "\r\n"
    api.calls.clear()
    run(api, tmp_path)
    assert api.writes() == []


def test_dry_run_only_reads_and_needs_no_beta_values(monkeypatch, tmp_path, capsys):
    for name in CONTACT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    api = FakeConnect()
    summary = run(api, tmp_path, dry_run=True)
    assert api.calls and all(method == "GET" for method, _, _ in api.calls)
    assert not (api.groups or api.app_localizations or api.build_localizations or api.submissions)
    assert api.review_detail["attributes"]["notes"] is None
    assert "(dry run)" in summary and "Changes a real run would make" in summary
    for change in ("create beta app localization zh-Hans (description, feedbackEmail)",
                   "update Beta App Review details (notes, contactFirstName, contactLastName, contactPhone, contactEmail)",
                   "create What to Test en-US (whatsNew)", "create external beta group 'TinyPY 公开测试'",
                   "add build 4201 to beta group", "submit build 4201 for Beta App Review"):
        assert change in summary
    assert "would create external beta group" in capsys.readouterr().out


def test_dry_run_after_a_real_run_reports_nothing_to_do(contact, tmp_path):
    api = FakeConnect()
    run(api, tmp_path)
    api.calls.clear()
    summary = run(api, tmp_path, dry_run=True)
    assert all(method == "GET" for method, _, _ in api.calls)
    assert "None; everything was in place." in summary
    assert_private(summary)


def test_real_request_refuses_writes_in_a_dry_run():
    api = asc.AppleAPI.__new__(asc.AppleAPI)
    api.read_only = True
    with pytest.raises(asc.SigningError, match="Dry run: refusing POST /v1/betaGroups"):
        api.request("POST", "/v1/betaGroups", data={"type": "betaGroups"})


def test_real_run_requires_every_beta_value_and_names_only_the_secret(contact, monkeypatch, tmp_path):
    monkeypatch.delenv("BETA_CONTACT_PHONE")
    api = FakeConnect()
    with pytest.raises(asc.SigningError, match="Missing Actions secret: BETA_CONTACT_PHONE") as caught:
        run(api, tmp_path)
    assert api.calls == []
    assert_private(str(caught.value))
    monkeypatch.setenv("BETA_CONTACT_PHONE", "13955500147")
    with pytest.raises(asc.SigningError, match="BETA_CONTACT_PHONE must be in international format") as caught:
        run(api, tmp_path)
    assert "13955500147" not in str(caught.value)
    monkeypatch.setenv("BETA_CONTACT_PHONE", CONTACT["BETA_CONTACT_PHONE"])
    monkeypatch.setenv("BETA_FEEDBACK_EMAIL", "not-an-address")
    with pytest.raises(asc.SigningError, match="BETA_FEEDBACK_EMAIL must be one email address") as caught:
        run(api, tmp_path)
    assert "not-an-address" not in str(caught.value)


class Offline(asc.AppleAPI):
    """The real request and error path, with Apple's answer replaced by one HTTP error."""

    explain = True

    def __init__(self, status, errors, private):
        self.private = private
        body = json.dumps({"errors": errors}).encode()

        class Opener:
            def open(self, request, timeout=None):
                raise HTTPError(request.full_url, status, "error", {}, io.BytesIO(body))

        self.opener = Opener()

    def token(self):
        return "token"


def test_apple_error_text_never_carries_contact_values():
    private = tuple(CONTACT.values())
    phone = CONTACT["BETA_CONTACT_PHONE"]
    echo = [{"status": "409", "code": "ENTITY_ERROR.ATTRIBUTE.INVALID", "title": "Invalid",
             "detail": f"'{phone}' is not a phone number; +8613955500147 neither",
             "source": {"pointer": "/data/attributes/contactPhone"}}]
    # A request that carried a contact value: Apple's code and pointer only, no detail at all.
    with pytest.raises(asc.AppleError) as caught:
        Offline(409, echo, private).update("betaAppReviewDetails", "123", {"contactPhone": phone})
    text = str(caught.value)
    assert "ENTITY_ERROR.ATTRIBUTE.INVALID at /data/attributes/contactPhone" in text
    assert "phone number" not in text and "13955500147" not in text
    assert_private(text)
    assert (caught.value.status, caught.value.codes) == (409, ("ENTITY_ERROR.ATTRIBUTE.INVALID",))
    # Any other request: Apple's detail is kept, with contact values masked.
    with pytest.raises(asc.AppleError) as caught:
        Offline(422, [{"code": "ENTITY_UNPROCESSABLE", "detail": f"Reviewer {CONTACT['BETA_CONTACT_EMAIL']} unreachable"}],
                private).request("POST", "/v1/betaAppReviewSubmissions", data={"type": "betaAppReviewSubmissions"})
    assert "ENTITY_UNPROCESSABLE: Reviewer *** unreachable" in str(caught.value)
    assert_private(str(caught.value))
    # Operations that did not ask for details keep the short hint.
    plain = Offline(409, echo, ())
    plain.explain = False
    with pytest.raises(asc.SigningError, match="HTTP 409. Check for a conflicting identifier") as caught:
        plain.create("devices", {"udid": "X"})
    assert "phone" not in str(caught.value)


def test_failure_is_summarised_without_contact_values(contact, tmp_path, capsys):
    api = FakeConnect()
    leaked = f"Apple API POST /v1/betaAppReviewSubmissions: HTTP 500. {CONTACT['BETA_CONTACT_EMAIL']} {CONTACT['BETA_CONTACT_PHONE']}"
    api.fail[("POST", "/v1/betaAppReviewSubmissions")] = asc.AppleError(leaked, 500)
    with pytest.raises(asc.SigningError, match="HTTP 500") as caught:
        run(api, tmp_path)
    summary = (tmp_path / "out" / release.PUBLIC_SUMMARY_NAME).read_text("utf-8")
    assert "- Result: stopped: Apple API POST /v1/betaAppReviewSubmissions: HTTP 500. *** ***" in summary
    assert "- Build: `0.1.0 (4201)`" in summary
    for text in (str(caught.value), summary, capsys.readouterr().out):
        assert_private(text)


def test_build_selection(contact, tmp_path):
    api = FakeConnect([build("b3", "4301", expired=True), build("b2", "4201"), build("b1", "4101")])
    assert release.public_build(api, "123")["id"] == "b2"
    assert release.public_build(api, "123", "4101")["id"] == "b1"
    with pytest.raises(asc.SigningError, match="Build 4301 cannot be tested: processing state VALID, expired"):
        release.public_build(api, "123", "4301")
    with pytest.raises(asc.SigningError, match="no build 9999"):
        release.public_build(api, "123", "9999")
    with pytest.raises(asc.SigningError, match="build_number must be"):
        release.public_build(api, "123", "4201; rm")
    api.builds = [build("b4", "4401", processingState="PROCESSING")]
    with pytest.raises(asc.SigningError, match="no processed, unexpired build"):
        release.public_build(api, "123")
    api.builds = [build("b5", "4501", buildAudienceType="INTERNAL_ONLY")]
    with pytest.raises(asc.SigningError, match="Internal Only"):
        release.public_build(api, "123")
    api = FakeConnect([build("b3", "4301"), build("b1", "4101")])
    assert "- Build: `0.1.0 (4101)`" in run(api, tmp_path, build_number="4101")
    assert api.submissions[0]["build"] == "b1" and api.build_localizations[0]["build"] == "b1"


def test_approved_or_already_submitted_build_is_not_submitted_again(contact, tmp_path):
    api = FakeConnect()
    api.external["build-new"] = "BETA_APPROVED"  # a later build of an approved version: no submission record
    summary = run(api, tmp_path)
    assert not api.submissions and ("POST", "/v1/betaAppReviewSubmissions") not in api.writes()
    assert f"- Public link: {LINK}\n" in summary and "- Beta App Review: `APPROVED`" in summary

    # Apple lists no submission, then answers 409 because one exists after all: success, with its state.
    api = FakeConnect()
    hidden = [{"type": "betaAppReviewSubmissions", "id": "s", "build": "build-new",
               "attributes": {"betaReviewState": "IN_REVIEW"}}]
    original = api.post

    def post(kind, data):
        if kind == "betaAppReviewSubmissions":
            api.submissions = hidden
        return original(kind, data)

    api.post = post
    assert "- Beta App Review: `IN_REVIEW`" in run(api, tmp_path)

    api = FakeConnect()
    api.fail[("POST", "/v1/betaAppReviewSubmissions")] = asc.AppleError("HTTP 422. ENTITY_UNPROCESSABLE.BETA_CONTRACT_MISSING", 422)
    with pytest.raises(asc.SigningError, match="BETA_CONTRACT_MISSING"):
        run(api, tmp_path)


def test_rejected_build_is_reported_and_fails(contact, tmp_path):
    api = FakeConnect()
    api.submissions = [{"type": "betaAppReviewSubmissions", "id": "s", "build": "build-new",
                        "attributes": {"betaReviewState": "REJECTED"}}]
    api.external["build-new"] = "BETA_REJECTED"
    with pytest.raises(asc.SigningError, match="rejected build 4201"):
        run(api, tmp_path)
    assert "- Beta App Review: `REJECTED`" in (tmp_path / "out" / release.PUBLIC_SUMMARY_NAME).read_text("utf-8")
    assert ("POST", "/v1/betaAppReviewSubmissions") not in api.writes()


def test_public_link_that_apple_grants_only_after_approval(contact, tmp_path):
    api = FakeConnect(link_needs_approval=True)
    summary = run(api, tmp_path)
    (group,) = api.groups
    assert group["attributes"]["isInternalGroup"] is False and not group["attributes"].get("publicLinkEnabled")
    assert api.group_builds[group["id"]] == ["build-new"] and len(api.submissions) == 1
    assert "- Public link: not available" in summary and "Run testflight-public again after Beta App Review" in summary

    api.external["build-new"] = "BETA_APPROVED"
    api.submissions[0]["attributes"]["betaReviewState"] = "APPROVED"
    api.calls.clear()
    summary = run(api, tmp_path)
    assert api.writes() == [("PATCH", f"/v1/betaGroups/{group['id']}")]
    assert f"- Public link: {LINK}\n" in summary and "- Beta App Review: `APPROVED`" in summary
    assert len(api.groups) == 1 and len(api.submissions) == 1


def test_existing_group_and_localizations_are_reused(contact, tmp_path):
    api = FakeConnect()
    api.groups = [
        {"type": "betaGroups", "id": "g-long", "attributes": {"name": "TinyPY 公开测试 2", "isInternalGroup": False}},
        {"type": "betaGroups", "id": "g", "attributes": {
            "name": "TinyPY 公开测试", "isInternalGroup": False, "publicLinkEnabled": False, "feedbackEnabled": True}},
    ]
    api.group_builds = {"g": ["build-old"], "g-long": []}
    api.app_localizations = [
        {"type": "betaAppLocalizations", "id": "l-zh", "attributes": {"locale": "zh-Hans", "description": "旧说明", "feedbackEmail": None}},
        {"type": "betaAppLocalizations", "id": "l-ja", "attributes": {"locale": "ja", "description": "", "feedbackEmail": None}},
        {"type": "betaAppLocalizations", "id": "l-fr", "attributes": {"locale": "fr-FR", "description": "Clavier", "feedbackEmail": "old@example.org"}},
    ]
    run(api, tmp_path)
    assert len(api.groups) == 2 and api.group_builds == {"g": ["build-old", "build-new"], "g-long": []}
    assert api.groups[1]["attributes"]["publicLinkEnabled"] is True and api.groups[1]["attributes"]["publicLinkLimit"] == 50
    by_locale = {entry["attributes"]["locale"]: entry["attributes"] for entry in api.app_localizations}
    assert set(by_locale) == {"zh-Hans", "en-US", "ja", "fr-FR"}
    assert by_locale["zh-Hans"]["description"] == release.BETA_DESCRIPTION["zh-Hans"]
    # Apple wants a description in every localization: an empty one is filled, a written one is kept.
    assert by_locale["ja"]["description"] == release.BETA_DESCRIPTION["en-US"]
    assert by_locale["ja"]["feedbackEmail"] == CONTACT["BETA_FEEDBACK_EMAIL"]
    assert (by_locale["fr-FR"]["description"], by_locale["fr-FR"]["feedbackEmail"]) == ("Clavier", "old@example.org")

    api = FakeConnect()
    api.groups = [{"type": "betaGroups", "id": "g", "attributes": {"name": "TinyPY 公开测试", "isInternalGroup": True}}]
    with pytest.raises(asc.SigningError, match="is an internal group"):
        run(api, tmp_path)


def test_missing_export_compliance_answer_is_filled_in(contact, tmp_path):
    api = FakeConnect([build("b", "4201", usesNonExemptEncryption=None)])
    summary = run(api, tmp_path)
    assert api.builds[0]["attributes"]["usesNonExemptEncryption"] is False
    assert "answer export compliance for build 4201" in summary


def test_workflow_runs_the_operation_on_linux_without_the_mac_job():
    text = WORKFLOW.read_text("utf-8")
    assert "          - testflight-public\n" in text
    jobs = text.split("\njobs:\n", 1)[1]
    mac, public = jobs.split("\n  testflight-public:\n")
    mac = mac.split("\n  adhoc:\n", 1)[1]
    assert "inputs.operation != 'testflight-public'" in mac.splitlines()[0]
    assert public.splitlines()[0].strip() == "if: github.ref == 'refs/heads/tinypy' && inputs.operation == 'testflight-public'"
    assert "runs-on: ubuntu-24.04" in public and "environment: adhoc" in public
    for name in ("ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_KEY_P8", *CONTACT):
        assert f"{name}: ${{{{ secrets.{name} }}}}" in public
        if name.startswith("BETA_"):
            assert name not in mac
    assert "brew" not in public and "check_release_inputs" not in public


def test_command_line_passes_build_number_and_dry_run(monkeypatch, tmp_path):
    for name in CONTACT:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("BUNDLE_IDENTIFIER", raising=False)
    monkeypatch.setenv("OPENSSL_BIN", "openssl-not-run")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    api = FakeConnect()
    monkeypatch.setattr(release, "AppleAPI", lambda scratch, openssl: api)
    monkeypatch.setattr(sys, "argv", ["release.py", "testflight-public", "--output", str(tmp_path / "out"),
                                      "--build-number", "4101", "--dry-run"])
    release.main()
    assert (api.read_only, api.explain) == (True, True)
    assert all(method == "GET" for method, _, _ in api.calls)
    assert "- Build: `0.1.0 (4101)`" in (tmp_path / "out" / release.PUBLIC_SUMMARY_NAME).read_text("utf-8")


def test_device_ipa_operation_uploads_a_short_lived_plain_ipa():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "          - device-ipa\n" in text.replace("\r\n", "\n")
    upload = text.replace("\r\n", "\n").split("name: Upload the test-iPhone IPA", 1)[1].split("\n\n", 1)[0]
    assert "inputs.operation == 'device-ipa'" in upload
    assert "retention-days: 1" in upload
    assert "TinyPY-device.ipa" in upload
    assert release.DEVICE_IPA_NAME == "TinyPY-device.ipa"
