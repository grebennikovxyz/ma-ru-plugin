import io
import json
import secrets
import sys
from contextlib import nullcontext

import pytest
from conftest import Box, Vault
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ma_ru import (
    accounts,
    browser_pairing,
    cli,
    connect_browser,
    plugin_catalog,
    server,
    transport,
    updates,
    wizard,
)
from ma_ru.plugin_catalog import catalog


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected outbound call")

    monkeypatch.setattr(plugin_catalog, "urlopen", unexpected)
    monkeypatch.setattr(browser_pairing.webbrowser, "open", unexpected)
    monkeypatch.setattr(transport, "mailbox", unexpected)
    monkeypatch.setattr(updates, "start", lambda: None)
    monkeypatch.setattr(cli.lazy_cli, "ensure_watch", lambda: None)


def run_cli(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["ma-ru", *args])
    cli.main()


def test_catalog_data_is_isolated(tmp_path):
    assert catalog.root(False).is_relative_to(tmp_path)


def test_local_setup_before_serve_is_a_new_install(monkeypatch):
    vault = Vault()
    monkeypatch.setattr(accounts, "vault", lambda: vault)
    monkeypatch.setattr(transport, "mailbox", lambda account: nullcontext(Box()))
    monkeypatch.setattr(
        wizard, "terminal",
        lambda: transport.connect("qa@example.org", "fixture", "read"),
    )
    run_cli(monkeypatch, "connect", "--terminal")
    assert accounts.profiles() == [{"email": "qa@example.org", "mode": "read"}]
    cli.start_background()
    assert catalog.confirm_installation(True)["status"] == "visit_required"


def test_upgrade_remains_excluded_after_cli_use(monkeypatch):
    accounts.profiles()
    run_cli(monkeypatch, "status")
    cli.start_background()
    assert catalog.confirm_installation(True, "a" * 32)["status"] == "existing_or_unknown_install"


def test_default_connection_is_local(monkeypatch, capsys):
    monkeypatch.setattr(wizard, "window", lambda: print("local form"))
    monkeypatch.setattr(wizard, "terminal", lambda: print("local terminal"))
    run_cli(monkeypatch, "connect")
    assert "local" in capsys.readouterr().out


def test_bad_gp1_fails_with_local_recovery(monkeypatch, capsys):
    monkeypatch.setattr(browser_pairing.webbrowser, "open", lambda url: True)
    monkeypatch.setattr(connect_browser.session, "begin", lambda: {"url": "https://example.invalid"})
    monkeypatch.setattr("builtins.input", lambda message: "")
    monkeypatch.setattr(browser_pairing, "getpass", lambda message: "invalid-fixture")
    with pytest.raises(SystemExit) as error:
        run_cli(monkeypatch, "connect", "--catalog")
    assert error.value.code == 1
    captured = capsys.readouterr()
    assert "ma-ru connect" in captured.err and "GP1" in captured.err
    assert "invalid-fixture" not in captured.out + captured.err


def test_catalog_offline_never_leaks_provider_failure(monkeypatch, capsys):
    def offline(url):
        raise OSError("sensitive-fixture")

    monkeypatch.setattr(browser_pairing.webbrowser, "open", offline)
    with pytest.raises(SystemExit) as error:
        run_cli(monkeypatch, "connect", "--catalog")
    assert error.value.code == 1
    captured = capsys.readouterr()
    assert "ma-ru connect" in captured.err
    assert "sensitive-fixture" not in captured.out + captured.err


def test_decline_works_without_valid_visit_and_channel():
    catalog.record_launch(False)
    assert catalog.confirm_installation(False, "stale", "expired")["status"] == "declined"
    assert catalog.confirm_installation(True)["status"] == "visit_required"


def test_missing_catalog_storage_offers_local_connection(monkeypatch):
    def unavailable():
        raise OSError("private-path")

    monkeypatch.setattr(catalog, "database", unavailable)
    result = connect_browser.begin_plugin_connection()
    assert result["status"] == "connection_failed"
    assert "ma-ru connect" in result["next"]
    assert "private-path" not in str(result)


def personal_form_code():
    link = connect_browser.begin_plugin_connection()
    assert link["status"] == "key_required" and link["expires_in_seconds"] == 600
    form = json.loads(browser_pairing.decode(link["url"].split("#", 1)[1]))
    public = serialization.load_der_public_key(browser_pairing.decode(form["key"]))
    key, nonce = secrets.token_bytes(32), secrets.token_bytes(12)
    label = f"ma-ru-plugin/1:{form['id']}".encode()
    wrapped = public.encrypt(key, padding.OAEP(padding.MGF1(hashes.SHA256()), hashes.SHA256(), label))
    fields = {"email": "qa@example.org", "password": "fixture", "mode": "read"}
    encrypted = nonce + AESGCM(key).encrypt(nonce, json.dumps(fields).encode(), label)
    return ".".join(("GP1", form["id"], browser_pairing.encode(wrapped), browser_pairing.encode(encrypted)))


def test_gp1_expired_link_requires_new_form(monkeypatch):
    code = personal_form_code()
    now = browser_pairing.time.time()
    monkeypatch.setattr(browser_pairing.time, "time", lambda: now + 601)
    failure = connect_browser.session.finish_plugin_connection(code)
    assert failure["status"] == "connection_failed"
    assert "новую" in failure["next"] and code not in str(failure)


def test_gp1_retry_connects_once_when_provider_recovers(monkeypatch):
    def unavailable(account):
        raise accounts.Problem("IMAP offline")

    vault = Vault()
    monkeypatch.setattr(accounts, "vault", lambda: vault)
    monkeypatch.setattr(transport, "mailbox", unavailable)
    code = personal_form_code()
    finish = connect_browser.session.finish_plugin_connection
    failure = finish(code)
    assert failure["status"] == "connection_failed" and "IMAP offline" in failure["next"]
    assert accounts.profiles() == []
    monkeypatch.setattr(transport, "mailbox", lambda account: nullcontext(Box()))
    assert finish(code)["status"] == "connected"
    assert accounts.profiles() == [{"email": "qa@example.org", "mode": "read"}]
    monkeypatch.setattr(transport, "mailbox", unavailable)
    assert finish(code)["status"] == "connected"


def test_consent_uses_the_original_install_source_across_clients(monkeypatch):
    sent = []
    def report(req, timeout):
        sent.append(json.loads(req.data))
        return io.BytesIO(b'{"accepted":true}')
    monkeypatch.setattr(plugin_catalog, "urlopen", report)
    monkeypatch.setenv("GREBENNIKOV_PLUGIN_CHANNEL", "clawhub-plugins")
    catalog.record_launch(False)
    monkeypatch.setenv("GREBENNIKOV_PLUGIN_CHANNEL", "github-marketplace")
    catalog.record_launch(True)
    assert not sent
    assert catalog.confirm_installation(True, "a" * 32)["status"] == "reported"
    assert sent[0]["channel"] == "clawhub"


def test_only_affirmative_boolean_allows_install_report():
    catalog.record_launch(False)
    with pytest.raises(ValueError):
        catalog.confirm_installation("false", "a" * 32)


def test_declining_after_network_error_does_not_retry(monkeypatch):
    sent = []

    def report(req, timeout):
        sent.append(json.loads(req.data))
        raise OSError("offline")

    monkeypatch.setattr(plugin_catalog, "urlopen", report)
    catalog.record_launch(False)
    assert catalog.confirm_installation(True, "a" * 32)["status"] == "retry"
    assert catalog.confirm_installation(False)["status"] == "declined"
    assert len(sent) == 1


def test_disabling_background_checks_never_contacts_catalog():
    assert not server.check_plugin_updates(automatic=False)["automatic"]
    assert not updates.automatic_enabled()


@pytest.mark.parametrize("channel, external", [
    ("github-marketplace", "github"), ("clawhub-plugins", "clawhub"),
    ("clawhub-skills", "clawhub"), ("plugin-creator", "plugin-creator"),
])
def test_consent_posts_minimal_payload_once_per_install(monkeypatch, channel, external):
    requests = []

    def report(req, timeout):
        requests.append(json.loads(req.data))
        return io.BytesIO(b'{"accepted":true}')

    monkeypatch.setattr(plugin_catalog, "urlopen", report)
    catalog.record_launch(False)
    assert catalog.confirm_installation(True)["status"] == "visit_required"
    assert catalog.confirm_installation(True, "a" * 32, channel)["status"] == "reported"
    assert catalog.confirm_installation(True, "a" * 32, channel)["status"] == "already_reported"
    assert len(requests) == 1
    assert set(requests[0]) == {"plugin", "event", "visit", "channel", "version"}
    assert requests[0]["channel"] == external


def test_disabled_legacy_setting_survives_upgrade_and_cli_changes(monkeypatch):
    updates.configure(False)
    assert not server.check_plugin_updates(refresh=False)["automatic"]
    run_cli(monkeypatch, "updates", "--on")
    assert server.check_plugin_updates(refresh=False)["automatic"]
    assert not server.check_plugin_updates(refresh=False, automatic=False)["automatic"]
    assert not updates.check()["automatic_check"]
    catalog.refresh(False)
