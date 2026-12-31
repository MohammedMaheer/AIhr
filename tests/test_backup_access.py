"""Backup-origin OAuth and offline delivery tests. No real account or mail traffic."""
import base64
from email import policy
from email.parser import BytesParser
import json
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlencode, urlsplit

from fastapi.testclient import TestClient
from lxml import html
import pytest

import main
from services import calendar_service, email_branding as brand, email_service as mail
from services import microsoft_consent as consent
from test_integration_workflows import api
from test_microsoft_consent import CFG


SITE = "https://backup.example.invalid"
CALLBACK = SITE + "/api/oauth/microsoft/callback"


@pytest.fixture
def backup(api, monkeypatch):
    _, db = api
    monkeypatch.setattr(main.limiter, "enabled", False)
    monkeypatch.setenv("MS_BACKUP_REDIRECT_URI", CALLBACK)
    config = {**CFG, "client_secret": "synthetic-only"}
    monkeypatch.setattr(calendar_service, "calendar_config", lambda: {"microsoft": config})
    client = TestClient(main.app, base_url=SITE)
    client.cookies.set("session_token", "synthetic-session")
    return client, db


def start(client, action="start"):
    response = client.get("/api/oauth/microsoft/" + action, follow_redirects=False)
    assert response.status_code == 302
    dest = urlsplit(response.headers["location"])
    assert dest.hostname == "login.microsoftonline.com"
    return parse_qs(dest.query)


def test_backup_reconnect_uses_same_uri_for_exchange_and_returns_locally(backup, monkeypatch):
    client, db = backup
    params = start(client)
    assert params["redirect_uri"] == [CALLBACK]
    assert params["code_challenge_method"] == ["S256"]
    token = MagicMock()
    token.return_value.json.return_value = {"access_token": "synthetic", "expires_in": 300}
    account = MagicMock()
    account.return_value.json.return_value = {"mail": "hr@example.invalid", "id": "synthetic"}
    monkeypatch.setattr(main.requests, "post", token)
    monkeypatch.setattr(main.requests, "get", account)
    response = client.get(CALLBACK, params={"state": params["state"][0], "code": "fixture"},
                          follow_redirects=False)
    assert response.headers["location"] == "/?integration=microsoft&status=connected"
    assert token.call_args.kwargs["data"]["redirect_uri"] == CALLBACK
    assert token.call_args.kwargs["data"]["code_verifier"]
    db.save_oauth_token.assert_called_once()
    assert CFG["redirect_uri"] != CALLBACK


def test_setup_is_public_and_does_not_contact_microsoft_until_check(backup, monkeypatch):
    client, db = backup
    client.cookies.clear()
    provider = MagicMock()
    monkeypatch.setattr(consent.requests, "get", provider)
    for path in ["/microsoft-setup", "/microsoft-approval"]:
        response = client.get(path)
        assert response.status_code == 200 and "Check address" in response.text
        assert "effortsairecruiter.tech" not in response.text
    details = client.get("/api/oauth/microsoft/setup")
    assert details.json() == dict(client_id=CFG["client_id"], redirect_uri=CALLBACK,
                                  backup=True, accepted=None)
    assert details.headers["cache-control"] == "no-store"
    provider.assert_not_called()
    db.verify_session.assert_not_called()
    params = start(client, "admin-consent/start")
    assert params["redirect_uri"] == [CALLBACK]
    response = client.get(CALLBACK, params={"state": params["state"][0], "tenant": CFG["tenant_id"],
                                            "admin_consent": "True"})
    assert "Microsoft returned an approval response" in response.text
    db.save_oauth_token.assert_not_called()


@pytest.mark.parametrize("scenario,accepted", [
    ("accepted", True), ("fragment", True), ("different", False), ("missing", False), ("wrong-state", False),
    ("unavailable", None), ("timeout", None)])
def test_setup_check_only_accepts_matching_anonymous_redirect(backup, monkeypatch, scenario, accepted):
    client, _ = backup
    def probe(url, *, params, allow_redirects, timeout):
        assert url.startswith("https://login.microsoftonline.com/")
        assert params["redirect_uri"] == CALLBACK and params["prompt"] == "none"
        assert allow_redirects is False and timeout <= 10
        if scenario == "timeout":
            raise consent.requests.Timeout()
        dest = CALLBACK if scenario != "different" else CFG["redirect_uri"]
        state = "wrong" if scenario == "wrong-state" else params["state"]
        url = dest + "?" + urlencode({"error": "login_required", "state": state})
        if scenario == "fragment":
            url += "#"
        return MagicMock(status_code={"unavailable": 503, "missing": 200}.get(scenario, 302),
                         headers={"Location": url})
    monkeypatch.setattr(consent.requests, "get", probe)
    assert client.get("/api/oauth/microsoft/setup?check=true").json()["accepted"] is accepted


def test_primary_ignores_forwarded_host_and_switched_callback_is_rejected(backup, monkeypatch):
    client, db = backup
    primary = TestClient(main.app, base_url="https://effortsairecruiter.tech")
    primary.cookies.set("session_token", "synthetic-session")
    primary.headers["X-Forwarded-Host"] = "backup.example.invalid"
    assert start(primary)["redirect_uri"] == [CFG["redirect_uri"]]
    params = start(client)
    monkeypatch.delenv("MS_BACKUP_REDIRECT_URI")
    post = MagicMock()
    monkeypatch.setattr(main.requests, "post", post)
    response = client.get(CALLBACK, params={"state": params["state"][0], "code": "fixture"})
    assert response.status_code == 400
    post.assert_not_called()
    db.save_oauth_token.assert_not_called()


@pytest.mark.parametrize("invalid", [SITE + "/other", CALLBACK + "?query", CALLBACK.replace("https:", "http:")])
def test_invalid_configuration_never_used_for_redirect(backup, monkeypatch, invalid):
    client, _ = backup
    monkeypatch.setenv("MS_BACKUP_REDIRECT_URI", invalid)
    assert client.get("/api/oauth/microsoft/start", follow_redirects=False).status_code == 503


def test_outlook_new_brand_is_embedded_and_preview_is_same_origin(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://retired.example.invalid")
    _, preview = brand.render_plain_message("Interview", "Please confirm.", company=brand.BRAND)
    assert html.fromstring(preview).xpath("//img/@src") == [brand.LOGO_PATH]
    send = MagicMock(return_value=MagicMock(status_code=202))
    monkeypatch.setattr(mail.requests, "post", send)
    assert mail._send_via_graph("fixture", "me", "test@example.invalid", "Test", preview)["success"]
    message = json.loads(send.call_args.kwargs["data"])["message"]
    attachment, = message["attachments"]
    assert attachment["isInline"] and attachment["contentType"] == "image/png"
    assert base64.b64decode(attachment["contentBytes"]) == brand.logo_bytes()
    assert html.fromstring(message["body"]["content"]).xpath("//img/@src") == ["cid:" + attachment["contentId"]]
    assert "retired.example.invalid" not in str(message)


@pytest.mark.parametrize("transport", ["smtp", "gmail"])
def test_alternate_transports_deliver_one_inline_png_and_original_content(monkeypatch, transport):
    content = brand.branded_html('<p>Interview confirmation</p><a href="https://example.invalid/join">Join</a>')
    if transport == "smtp":
        monkeypatch.setattr(mail, "email_config", lambda: {"smtp": {
            "host": "smtp.example.invalid", "from": "hr@example.invalid", "port": 465}})
        smtp = MagicMock()
        monkeypatch.setattr(mail.smtplib, "SMTP_SSL", smtp)
        assert mail._send_via_smtp("test@example.invalid", "Test", content, "Plain version")["success"]
        raw = smtp.return_value.__enter__.return_value.sendmail.call_args.args[2].encode()
    else:
        send = MagicMock(return_value=MagicMock(status_code=200))
        monkeypatch.setattr(mail.requests, "post", send)
        assert mail._send_via_gmail("fixture", None, "test@example.invalid", "Test", content)["success"]
        raw = base64.urlsafe_b64decode(json.loads(send.call_args.kwargs["data"])["raw"])
    message = BytesParser(policy=policy.default).parsebytes(raw)
    logo, = [part for part in message.walk() if part.get_content_type() == "image/png"]
    assert logo.get_content_disposition() == "inline"
    assert logo.get_payload(decode=True) == brand.logo_bytes()
    markup = message.get_body(("html",)).get_content()
    assert "cid:" + logo["Content-ID"].strip("<>") in markup
    assert "Interview confirmation" in markup and "https://example.invalid/join" in markup
    if transport == "smtp":
        assert message.get_body(("plain",)).get_content() == "Plain version"
