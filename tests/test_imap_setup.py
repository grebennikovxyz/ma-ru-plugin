import base64
import json
import os
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import pytest
from conftest import Vault
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ma_ru import accounts, browser_pairing, pairing, server, transport


def decode(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def seal(fragment, address, password, mode="read", settings=None):
    data = json.loads(decode(fragment.removeprefix("imap.")))
    ticket = data["id"]
    key = serialization.load_der_public_key(decode(data["key"]))
    secret = AESGCM.generate_key(256)
    nonce = os.urandom(12)
    label = ("Ma-Ru/1:" + ticket).encode()
    wrapped = key.encrypt(
        secret,
        padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=label
        ),
    )
    payload = json.dumps(
        [mode, password, False, address, settings or {"host": "mx.example.org"}]
    ).encode()
    encrypted = AESGCM(secret).encrypt(nonce, payload, label)
    return f"MI1.{ticket}.{browser_pairing.encode(wrapped)}.{browser_pairing.encode(nonce + encrypted)}"


def test_imap_open_from_chat_without_sharing_password_or_address(monkeypatch):
    vault = Vault()
    monkeypatch.setattr(accounts, "vault", lambda: vault)
    imap = MagicMock()
    monkeypatch.setattr(transport, "IMAPClient", imap)
    info = server.begin_imap_connection()
    fragment = urlsplit(info["url"]).fragment
    assert info["url"] == "https://grebennikovxyz.github.io/ma-ru-plugin/#" + fragment
    assert fragment.startswith("imap.") and "MI1" in info["instructions"]
    data = json.loads(decode(fragment.removeprefix("imap.")))
    assert data["mailruPreset"] is True and not data["email"]
    email = "qa@example.org"
    password = ' x!?# "' * 60
    code = seal(fragment, email, password)
    with pytest.raises(accounts.Problem):
        pairing.finish(code[:-4] + "AA")
    assert not imap.called
    result = server.finish_mailbox_connection(code)
    assert result["connected"] and result["account"] == email
    assert password not in json.dumps(result)
    assert accounts.current(email).password == password
    with pytest.raises(accounts.Problem):
        pairing.finish(code)
    assert imap.call_count == 1


def test_imap_preset_uses_native_mailru_and_rejects_overrides(monkeypatch):
    vault = Vault()
    monkeypatch.setattr(accounts, "vault", lambda: vault)
    imap = MagicMock()
    monkeypatch.setattr(transport, "IMAPClient", imap)
    email = "qa@example.org"
    fragment = urlsplit(server.begin_imap_connection(email)["url"]).fragment
    preset = {"preset": "mailru"}
    with pytest.raises(accounts.Problem):
        pairing.finish(
            seal(
                fragment,
                email,
                "fixture",
                settings={**preset, "host": "mx.example.org"},
            )
        )
    assert not imap.called
    assert pairing.finish(seal(fragment, email, " test-pass ", settings=preset))[
        "connected"
    ]
    account = accounts.current(email)
    assert account.settings is None and account.password == "test-pass"
    assert imap.call_args.args[0] == "imap.mail.ru"


def test_session_cannot_switch_provider_or_bound_address(monkeypatch):
    imap = MagicMock()
    monkeypatch.setattr(transport, "IMAPClient", imap)
    email = "qa@example.org"
    for info, other in [
        (server.begin_mailbox_connection(email), email),
        (server.begin_imap_connection(email), "other@example.org"),
    ]:
        with pytest.raises(accounts.Problem):
            pairing.finish(seal(urlsplit(info["url"]).fragment, other, "test!"))
    assert not imap.called
    assert not accounts.profiles()


@pytest.mark.parametrize("choice", ["", "нет", "ошибка"])
def test_terminal_requires_explicit_opt_out_of_mailru(monkeypatch, choice):
    from ma_ru import wizard

    connect = MagicMock()
    password = MagicMock(return_value="fixture")
    email = "qa@example.org"
    answers = iter([choice, email, "", "imap.example.org", "", "", ""])
    monkeypatch.setattr(wizard.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(wizard.getpass, "getpass", password)
    monkeypatch.setattr(wizard, "connect", connect)
    if choice == "ошибка":
        with pytest.raises(accounts.Problem):
            wizard.terminal(imap=True)
        password.assert_not_called()
        connect.assert_not_called()
        return
    wizard.terminal(imap=True)
    if not choice:
        connect.assert_called_once_with(email, "fixture", "read")
        assert "приложения" in password.call_args.args[0]
    else:
        assert connect.call_args.kwargs["settings"]["host"] == "imap.example.org"


@pytest.mark.parametrize("catalog", [False, True])
def test_connect_imap_uses_private_hosted_form(monkeypatch, capsys, catalog):
    import getpass
    import sys
    import webbrowser

    from ma_ru import cli, web_wizard

    args = ["ma-ru", "connect", "--imap"]
    if catalog:
        args.append("--catalog")
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(cli, "record_launch", lambda: None)
    monkeypatch.setattr(web_wizard, "serve", lambda *a, **kw: pytest.fail("loopback"))
    monkeypatch.setattr(
        "builtins.input", lambda _: pytest.fail("Address belongs in form")
    )
    browser = MagicMock(return_value=True)
    monkeypatch.setattr(webbrowser, "open", browser)
    read_code = MagicMock(return_value="MI1.fixture")
    monkeypatch.setattr(getpass, "getpass", read_code)
    finish = MagicMock(return_value={"account": "qa@example.org"})
    monkeypatch.setattr(pairing, "finish", finish)
    cli.main()
    browser.assert_called_once()
    url = browser.call_args.args[0]
    assert url.startswith("https://grebennikovxyz.github.io/ma-ru-plugin/#imap.")
    assert "MI1" in read_code.call_args.args[0]
    finish.assert_called_once_with("MI1.fixture")
    output = capsys.readouterr().out
    assert url in output and "127.0.0.1" not in output


@pytest.mark.parametrize(
    "flags,port", [(["--port", "8788"], 8788), (["--web"], 8766), (["--local"], 8766)]
)
def test_connect_imap_local_browser(monkeypatch, flags, port):
    import sys

    from ma_ru import cli, web_wizard

    calls = []
    monkeypatch.setattr(sys, "argv", ["ma-ru", "connect", "--imap", *flags])
    monkeypatch.setattr(cli, "record_launch", lambda: None)
    monkeypatch.setattr(
        web_wizard, "serve", lambda port, **kw: calls.append((port, kw))
    )
    cli.main()
    assert calls == [(port, {"imap": True})]


def test_connect_imap_terminal_with_local_store(monkeypatch):
    import sys
    from types import SimpleNamespace

    from ma_ru import cli, wizard

    monkeypatch.setattr(
        sys, "argv", ["ma-ru", "connect", "--imap", "--terminal", "--local-store"]
    )
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(cli, "record_launch", lambda: None)
    monkeypatch.setattr(
        wizard, "sys", SimpleNamespace(stdin=SimpleNamespace(isatty=lambda: True))
    )
    answers = iter(
        [
            "нет",
            "qa@example.org",
            "3",
            "imap.example.org",
            "",
            "",
            "",
            "smtp.example.org",
            "STARTTLS",
            "",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(wizard.getpass, "getpass", lambda _: "fixture")
    calls = []
    monkeypatch.setattr(wizard, "connect", lambda *args, **kw: calls.append((args, kw)))
    cli.main()
    args, kw = calls[0]
    assert args == ("qa@example.org", "fixture", "send") and kw["local_store"]
    assert kw["settings"]["smtp_host"] == "smtp.example.org"
    assert kw["settings"]["smtp_port"] == 587
