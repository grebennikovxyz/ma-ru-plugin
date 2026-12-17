"""Submit the pairing form in Android Chromium and iOS WebKit emulation."""

import argparse
import re
from http.server import HTTPServer
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from ma_ru import web_wizard


def check_preset(page):
    preset = page.get_by_label("Использовать настройки Mail.ru", exact=True)
    expect(preset).to_be_checked()
    for name in ("email", "password", "mode"):
        expect(page.locator("#" + name)).to_be_enabled()
    mode = page.locator("#mode")
    expect(mode).to_have_value("read")
    expect(page.locator("#smtp_host")).to_be_hidden()
    fields = {
        "host": "imap.mail.ru",
        "port": "993",
        "security": "tls",
        "login": "",
        "smtp_host": "smtp.mail.ru",
        "smtp_port": "465",
        "smtp_security": "tls",
    }
    password = page.locator("#password")
    password_link = page.get_by_role(
        "link", name="Создать пароль приложения в Mail ID", exact=True
    )
    expect(password_link).to_be_visible()
    expect(password_link).to_have_attribute("href", web_wizard.wizard.PASSWORDS)
    expect(password_link).to_have_attribute("target", "_blank")
    expect(password_link).to_have_attribute("rel", re.compile(r"\bnoreferrer\b"))

    def locked():
        for name, expected in fields.items():
            field = page.locator("#" + name)
            expect(field).to_be_visible()
            expect(field).to_have_value(expected)
            expect(field).to_be_disabled()
        expect(page.get_by_label("Пароль приложения Mail.ru")).to_be_visible()
        expect(password_link).to_be_visible()
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )

    mode.select_option("send")
    locked()
    password.fill("fixture")
    preset.uncheck()
    expect(password).to_have_value("")
    expect(page.get_by_label("Пароль аккаунта", exact=True)).to_be_visible()
    expect(page.locator("#app-password-help")).to_be_hidden()
    expect(password_link).to_be_hidden()
    for name in fields:
        expect(page.locator("#" + name)).to_be_enabled()
    for name in ("host", "smtp_host"):
        expect(page.locator("#" + name)).to_have_value("")
        page.locator("#" + name).fill("mx.example.org")
    page.locator("#login").fill("operator")
    for prefix, port in [("", "143"), ("smtp_", "587")]:
        page.locator("#" + prefix + "security").select_option("starttls")
        expect(page.locator("#" + prefix + "port")).to_have_value(port)
    password.fill("fixture2")
    preset.check()
    expect(password).to_have_value("")
    locked()
    mode.select_option("read")


def sealed_setup(page, public):
    from functools import partial
    from http.server import SimpleHTTPRequestHandler
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from urllib.parse import urlsplit

    from ma_ru import accounts, pairing
    from ma_ru.plugin_catalog import catalog

    docs = Path(__file__).resolve().parents[1] / "docs"
    handler = partial(SimpleHTTPRequestHandler, directory=str(docs))
    with (
        HTTPServer(("127.0.0.1", 0), handler) as static,
        TemporaryDirectory() as tmp,
        patch.object(accounts, "DATA", Path(tmp)),
        patch.object(catalog, "root", return_value=Path(tmp)),
        patch.object(pairing, "verify") as verify,
        patch.object(pairing, "store_verified", return_value={}),
    ):
        thread = Thread(target=static.serve_forever, daemon=True)
        thread.start()
        try:
            requests = []
            page.on("request", lambda r: requests.append(r.url.split("#")[0]))
            for custom in (True, False):
                page.goto("about:blank")
                requests.clear()
                email = "qa@example.org"
                url = pairing.challenge("" if custom else email, imap=True)["url"]
                base = (
                    pairing.IMAP_FORM
                    if public
                    else f"http://127.0.0.1:{static.server_port}/"
                )
                page.goto(base + "#" + urlsplit(url).fragment)
                expect(page.locator("#wizard")).to_be_visible()
                assert "#" not in page.url
                assert all(r.startswith(base) for r in requests)
                size = len(requests)
                check_preset(page)
                page.locator("#mode").select_option("read_send")
                if custom:
                    page.locator("#preset").uncheck()
                    page.locator("#email").fill(email)
                    page.locator("#host").fill("imap.example.org")
                    page.locator("#login").fill("operator")
                    page.locator("#security").select_option("starttls")
                    page.locator("#smtp_host").fill("smtp.example.org")
                else:
                    expect(page.locator("#email")).not_to_be_editable()
                    page.locator("#smtp_host").evaluate(
                        "(el) => el.value = 'mx.example.org'"
                    )
                password = " test! " * 45 if custom else "fixture"
                page.locator("#password").fill(password)
                page.locator("#encrypt").click()
                expect(page.locator("#code")).to_have_value(re.compile(r"^MI1\."))
                code = page.locator("#code").input_value()
                assert (
                    password not in code and not page.locator("#password").input_value()
                )
                assert len(requests) == size
                assert pairing.finish(code)["connected"]
                assert verify.call_args.args == (email, password, "read_send")
                settings = verify.call_args.kwargs["settings"]
                if custom:
                    assert settings["host"] == "imap.example.org"
                    assert settings["login"] == "operator"
                    assert settings["smtp_host"] == "smtp.example.org"
                    assert settings["security"] == "starttls"
                else:
                    assert settings is None
        finally:
            static.shutdown()
            thread.join()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--public", action="store_true")
    parser.add_argument("--chromium-only", action="store_true")
    args = parser.parse_args()
    with HTTPServer(("127.0.0.1", 0), web_wizard.handler("fixture-code")) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with (
                patch.object(web_wizard, "connect") as connect,
                sync_playwright() as pw,
            ):
                for engine, device in (
                    (pw.chromium, "Pixel 7"),
                    (pw.webkit, "iPhone 13"),
                ):
                    if args.chromium_only and engine != pw.chromium:
                        continue
                    server.connected = False
                    browser = engine.launch()
                    try:
                        page = browser.new_page(**pw.devices[device], locale="ru-RU")
                        sealed_setup(page, args.public)
                        server.RequestHandlerClass = web_wizard.handler(
                            "fixture-code", imap=True
                        )
                        page.goto(f"http://127.0.0.1:{server.server_port}/")
                        check_preset(page)
                        page.locator("#preset").uncheck()
                        page.locator("#pair").fill("incorrect-code")
                        page.locator("#email").fill("qa@example.org")
                        page.locator("#host").fill("imap.example.org")
                        page.locator("#password").fill("fixture")
                        page.locator("#mode").select_option("send")
                        page.locator("#smtp_port").fill("70000")
                        page.locator("#mode").select_option("read")
                        expect(page.locator("#smtp_port")).to_be_disabled()
                        page.get_by_role(
                            "button", name="Проверить и подключить"
                        ).click()
                        expect(page.get_by_role("alert")).to_be_visible()
                        expect(page.locator("#preset")).not_to_be_checked()
                        expect(page.locator("#app-password-help")).to_be_hidden()
                        expect(
                            page.get_by_label("Пароль аккаунта", exact=True)
                        ).to_be_visible()
                        expect(page.locator("#host")).to_be_enabled()
                        expect(page.locator("#host")).to_have_value("")
                        expect(page.locator("#password")).to_have_value("")
                        connect.assert_not_called()
                        page.locator("#preset").check()
                        page.locator("#pair").fill("fixture-code")
                        page.locator("#email").fill("qa@example.org")
                        page.locator("#password").fill("fixture")
                        page.get_by_role(
                            "button", name="Проверить и подключить"
                        ).click()
                        expect(
                            page.get_by_text("Ящик подключён.", exact=False)
                        ).to_be_visible()
                        connect.assert_called_once_with(
                            "qa@example.org", "fixture", "read"
                        )
                        connect.reset_mock()
                        server.connected = False
                        server.RequestHandlerClass = web_wizard.handler("fixture-code")
                        page.goto(f"http://127.0.0.1:{server.server_port}/")
                        assert page.evaluate(
                            "document.documentElement.scrollWidth <= window.innerWidth"
                        )
                        expect(
                            page.get_by_role(
                                "link", name="Пароли для внешних приложений"
                            )
                        ).to_have_attribute("href", web_wizard.wizard.PASSWORDS)
                        page.get_by_label("Код мастера").fill("fixture-code")
                        page.get_by_label("Полный адрес").fill("qa@example.org")
                        page.get_by_label("Пароль внешнего приложения").fill("fixture")
                        page.get_by_role(
                            "button", name="Проверить и подключить"
                        ).click()
                        expect(
                            page.get_by_text("Ящик подключён.", exact=False)
                        ).to_be_visible()
                        connect.assert_called_once_with(
                            "qa@example.org", "fixture", "read"
                        )
                        connect.reset_mock()
                        print(f"{device} ({engine.name}): OK")
                    finally:
                        browser.close()
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
