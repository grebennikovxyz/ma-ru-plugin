import base64
import json
import secrets
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import pytest
from conftest import Vault
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ma_ru import accounts, browser_pairing, chat_setup, cli, pairing, server


def decode(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def issue(email="qa@example.org"):
    link = chat_setup.begin(email, False)["url"]
    data = json.loads(decode(urlsplit(link).fragment))
    key = serialization.load_der_public_key(decode(data["key"]))
    return data, key


def seal(data, key, email=None):
    label = f"ma-ru-plugin/1:{data['id']}".encode()
    secret, nonce = secrets.token_bytes(32), secrets.token_bytes(12)
    wrapped = key.encrypt(
        secret,
        padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=label
        ),
    )
    fields = {
        "email": email or data["email"],
        "mode": "read",
        "password": "fixturepassword",
    }
    encrypted = nonce + AESGCM(secret).encrypt(
        nonce, json.dumps(fields).encode(), label
    )
    return ".".join(
        (
            "GP1",
            data["id"],
            browser_pairing.encode(wrapped),
            browser_pairing.encode(encrypted),
        )
    )


def test_personal_link_uses_mailru_gp1_form_with_fragment_only():
    result = server.begin_mailbox_connection("QA@example.org")
    url = result["url"]
    base, fragment = url.split("#", 1)
    assert base == "https://connect.plugins.grebennikov.xyz/ma-ru-plugin/"
    data = json.loads(decode(fragment))
    assert data["email"] == "qa@example.org"
    assert data["repo"] == "ma-ru-plugin"
    assert result["next_tool"] == "finish_mailbox_connection"
    assert "GP1" in result["instructions"]
    with pytest.raises(accounts.Problem):
        chat_setup.begin("", False)


def test_cli_https_setup_uses_only_validated_private_origin(monkeypatch):
    url = "https://mailbox.example.org:8443"
    monkeypatch.setattr(sys, "argv", ["ma-ru", "setup-origin", url + "/"])
    cli.main()
    for invalid in [
        "http://example.org",
        "https://user@example.org",
        url + "/bad",
        url + "?bad",
        url + "#bad",
        "https://example.org:99999",
        "https://example.org\n/path",
    ]:
        with pytest.raises(accounts.Problem):
            chat_setup.configure(invalid)
    assert (accounts.DATA / "setup-origin").read_text() == url


def test_cli_retries_only_retired_keys(monkeypatch, capsys):
    vault = Vault()
    monkeypatch.setattr(accounts, "vault", lambda: vault)
    vault.set_password(accounts.SERVICE, "retired", "fixture")
    with accounts.database() as db:
        db.execute("INSERT INTO retired_vault_keys VALUES('retired', '')")
    monkeypatch.setattr(sys, "argv", ["ma-ru", "cleanup-keys"])
    cli.main()
    assert json.loads(capsys.readouterr().out) == {"cleanup_pending": 0}
    assert not vault.records


def test_parallel_redeem_checks_provider_once_and_releases_after_failure(monkeypatch):
    vault = Vault()
    monkeypatch.setattr(accounts, "vault", lambda: vault)
    started = threading.Event()
    resume = threading.Event()
    checks = []

    def verify(email, password, mode):
        checks.append(email)
        if len(checks) == 1:
            started.set()
            assert resume.wait(15)
            raise accounts.Problem("temporary failure")
        return accounts.Account(email, mode, password)

    monkeypatch.setattr(pairing, "verify", verify)
    code = seal(*issue())
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(pairing.finish, code)
        assert started.wait(10)
        try:
            second = pool.submit(pairing.finish, code)
            with pytest.raises(accounts.Problem, match="выполняется"):
                second.result(timeout=5)
        finally:
            resume.set()
        with pytest.raises(accounts.Problem, match="temporary failure"):
            first.result(timeout=5)
    assert checks == ["qa@example.org"]
    assert pairing.finish(code)["connected"]
    assert len(checks) == 2


def test_reconnect_keeps_new_access_and_retries_only_retired_secret(monkeypatch):
    vault = Vault()
    monkeypatch.setattr(accounts, "vault", lambda: vault)
    accounts.save(accounts.Account("qa@example.org", "send", "old-pass"))
    previous = next(iter(vault.records))
    monkeypatch.setattr(
        pairing,
        "verify",
        lambda email, password, mode: accounts.Account(email, mode, password),
    )
    code = seal(*issue())

    def unavailable(*args):
        raise OSError("fault containing old-pass")

    with monkeypatch.context() as fault:
        fault.setattr(vault, "delete_password", unavailable)
        result = pairing.finish(code)
    assert result["connected"] is True and result["cleanup_pending"] is True
    assert "old-pass" not in json.dumps(result) and "fixturepassword" not in json.dumps(
        result
    )
    assert accounts.current("qa@example.org").password == "fixturepassword"
    with pytest.raises(accounts.Problem):
        pairing.finish(code)
    assert len(vault.records) == 2
    assert accounts.retry_vault_cleanup() == 0
    assert previous not in vault.records and len(vault.records) == 1
    assert accounts.retry_vault_cleanup() == 0
    assert accounts.current("qa@example.org").password == "fixturepassword"


def test_expired_claim_can_be_replaced_and_late_attempt_cannot_commit(monkeypatch):
    vault = Vault()
    monkeypatch.setattr(accounts, "vault", lambda: vault)
    code = seal(*issue())
    attempts = []

    def verify(email, password, mode):
        attempts.append(email)
        if len(attempts) == 1:
            with accounts.database() as db:
                db.execute("UPDATE pairing_claims SET expires=0")
            assert pairing.finish(code)["connected"]
            return accounts.Account(email, mode, "late")
        return accounts.Account(email, mode, password)

    monkeypatch.setattr(pairing, "verify", verify)
    with pytest.raises(accounts.Problem):
        pairing.finish(code)
    assert len(attempts) == 2 and len(vault.records) == 1
    assert accounts.current("qa@example.org").password == "fixturepassword"


def test_disconnect_invalidates_other_open_pairings(env, monkeypatch):
    acc, _ = env
    code = seal(*issue(acc.email))
    accounts.forget(acc.email)
    monkeypatch.setattr(
        pairing, "verify", lambda *a: pytest.fail("disconnected ticket reused")
    )
    with pytest.raises(accounts.Problem):
        pairing.finish(code)


def test_imap_ticket_cannot_be_redeemed_as_native_mailru(monkeypatch):
    email = "qa@example.org"
    link = chat_setup.begin(email, False, imap=True)["url"]
    data = json.loads(decode(urlsplit(link).fragment.removeprefix("imap.")))
    key = serialization.load_der_public_key(decode(data["key"]))
    code = seal(data, key)
    monkeypatch.setattr(
        pairing, "verify", lambda *a, **kw: pytest.fail("provider switched")
    )
    with pytest.raises(accounts.Problem):
        pairing.finish(code)


def test_encrypted_pairing_binding_expiry_and_replay(tmp_path, monkeypatch):
    monkeypatch.setattr(accounts, "DATA", tmp_path)
    calls = []

    def verify(email, password, mode):
        calls.append((email, password, mode))
        if len(calls) == 1:
            raise accounts.Problem("temporary failure")
        return accounts.Account(email, mode, password)

    monkeypatch.setattr(pairing, "verify", verify)

    class Vault:
        def set_password(self, *args):
            pass

    monkeypatch.setattr(accounts, "vault", Vault)
    data, key = issue()
    code = seal(data, key)
    with pytest.raises(accounts.Problem):
        pairing.finish(seal(data, key, "other@example.org"))
    assert not calls and "fixturepassword" not in code
    with pytest.raises(accounts.Problem, match="temporary failure"):
        pairing.finish(code)
    assert pairing.finish(code) == {
        "account": "qa@example.org",
        "mode": "read",
        "connected": True,
    }
    assert calls == [("qa@example.org", "fixturepassword", "read")] * 2
    with pytest.raises(accounts.Problem):
        pairing.finish(code)
    data, key = issue()
    with accounts.database() as db:
        db.execute("UPDATE mailbox_pairings SET expires=0")
    with pytest.raises(accounts.Problem):
        pairing.finish(seal(data, key))
    assert len(calls) == 2


def test_private_linux_storage(tmp_path, monkeypatch):
    import sys

    if sys.platform != "linux":
        pytest.skip("Linux headless storage")
    monkeypatch.setattr(accounts, "DATA", tmp_path)
    tmp_path.chmod(0o700)
    account = accounts.Account("qa@example.org", "read", "fixturepassword")
    accounts.save(account, local_store=True)
    assert accounts.current(account.email) == account
    with accounts.database() as db:
        record = db.execute("SELECT secret FROM accounts").fetchone()[0]
        assert record.startswith("local:") and account.password not in record
    assert (tmp_path / "mail-vault.key").stat().st_mode & 0o777 == 0o600
    accounts.forget(account.email)
    assert accounts.profiles() == []


def test_private_setup_normalizes_browser_origin_and_prefers_explicit_local(
    monkeypatch,
):
    import io
    from types import SimpleNamespace

    requests = []

    def launch(cmd, **kw):
        stream = io.BytesIO()
        stream.close = lambda: None
        requests.append((cmd, stream))
        return SimpleNamespace(stdin=stream, stdout=io.BytesIO(b"ready\n"))

    monkeypatch.setattr(chat_setup.subprocess, "Popen", launch)
    chat_setup.configure("https://MailBox.EXAMPLE.org:443/")
    email = "qa@example.org"
    for same_device, origin, imap in (
        (False, "https://mailbox.example.org", False),
        (True, "", False),
        (False, "https://mailbox.example.org", True),
        (True, "", True),
    ):
        setup = chat_setup.begin(email, same_device, imap=imap)
        assert setup["url"] == (origin or "http://127.0.0.1:8766") + "/ma-ru/connect/"
        assert setup["account"] == email and setup["expires_in_seconds"] == 600
        args, stdin = requests[-1]
        assert args == [sys.executable, "-I", "-m", "ma_ru.chat_setup"]
        assert json.loads(stdin.getvalue()) == [
            setup["pairing_code"],
            email,
            origin,
            imap,
        ]


def test_personal_setup_refuses_forged_ticket_and_redacts_storage_error(monkeypatch):
    def unavailable():
        raise OSError("secret-fixture")

    monkeypatch.setattr(accounts, "vault", unavailable)
    monkeypatch.setattr(
        pairing,
        "verify",
        lambda email, password, mode: accounts.Account(email, mode, password),
    )
    code = seal(*issue())
    with pytest.raises(accounts.Problem):
        server.finish_mailbox_connection(code[:-8] + "abcdefgh")
    with pytest.raises(accounts.Problem) as failure:
        server.finish_mailbox_connection(code)
    assert "secret-fixture" not in str(failure.value)
    assert accounts.profiles() == []
    vault = Vault()
    monkeypatch.setattr(accounts, "vault", lambda: vault)
    assert server.finish_mailbox_connection(code)["connected"]
