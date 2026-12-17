import http.client
import io
import threading
from http.server import HTTPServer
from types import SimpleNamespace
from urllib.parse import urlencode

from ma_ru import web_wizard


def test_custom_form_only_accepts_private_fields_after_pairing(monkeypatch):
    writes = []
    monkeypatch.setattr(
        web_wizard, "connect", lambda *args, **kw: writes.append((args, kw))
    )
    with HTTPServer(
        ("127.0.0.1", 0), web_wizard.handler("secret", imap=True)
    ) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:

            def request(data=None):
                with_conn = http.client.HTTPConnection(
                    "127.0.0.1", server.server_port, timeout=4
                )
                with_conn.request(
                    "POST" if data else "GET",
                    "/",
                    urlencode(data, doseq=True) if data else None,
                    {
                        "Origin": f"http://127.0.0.1:{server.server_port}",
                        "Content-Type": "application/x-www-form-urlencoded",
                    },
                )
                response = with_conn.getresponse()
                html = response.read().decode()
                with_conn.close()
                return response.status, html

            status, html = request()
            assert status == 200 and "Подключить IMAP" in html
            assert 'name="preset" value="mailru" checked' in html
            assert 'value="imap.mail.ru"' in html
            assert 'value="smtp.mail.ru"' in html
            assert f'href="{web_wizard.wizard.PASSWORDS}"' in html
            assert (
                'id="app-password-help"' in html and "«Полный доступ к Почте»" in html
            )
            fields = {
                "pair": "wrong",
                "email": "qa@example.org",
                "password": " a! ",
                "mode": "read",
                "host": "mx.example.org",
                "login": "",
                "port": "993",
                "security": "tls",
                "smtp_host": "",
                "smtp_port": "465",
                "smtp_security": "tls",
            }
            status, retry = request(fields)
            assert status == 403 and not writes
            assert 'name="preset" value="mailru" checked' not in retry
            assert " a! " not in retry and "mx.example.org" not in retry
            fields["pair"] = "secret"
            assert request({**fields, "host": ["mx", "other"]})[0] == 400
            assert request({**fields, "preset": "mailru"})[0] == 400
            preset = {k: fields[k] for k in ("pair", "email", "mode", "password")}
            assert request({**preset, "preset": "other"})[0] == 400
            assert (
                request({**preset, "preset": "mailru", "host": "mx.example.org"})[0]
                == 400
            )
            assert not writes
            assert request(fields)[0] == 200
            assert writes[0][0] == ("qa@example.org", " a! ", "read")
            assert writes[0][1]["settings"]["host"] == "mx.example.org"
            assert request(fields)[0] == 410
            server.connected = False
            assert (
                request({**preset, "preset": "mailru", "password": "fixture"})[0] == 200
            )
            assert writes[1] == (("qa@example.org", "fixture", "read"), {})
            server.connected = False
            incoming = {k: v for k, v in fields.items() if not k.startswith("smtp_")}
            assert request({**incoming, "mode": "send"})[0] == 400
            assert request(incoming)[0] == 200
            assert writes[2][1]["settings"]["host"] == "mx.example.org"
        finally:
            server.shutdown()
            thread.join()


def test_rejected_form_consumes_only_declared_body():
    # Closing a socket with unread POST data may reset it before a Windows
    # client receives the 403. Exercise the HTTP handler with a complete stream.
    body = b"pair=test-pair&email=qa%40example.org&password=sample&mode=read"
    request = io.BytesIO(
        b"POST / HTTP/1.0\r\nHost: 127.0.0.1:8766\r\nOrigin: https://other.example\r\n"
        b"Content-Type: application/x-www-form-urlencoded\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode()
        + body
        + b"next"
    )
    response = bytearray()
    connection = SimpleNamespace(
        settimeout=lambda timeout: None,
        makefile=lambda *args: request,
        sendall=response.extend,
    )
    # Keep the stream open after the handler finishes so we can inspect it.
    request.close = lambda: None
    web_wizard.handler("test-pair")(
        connection, ("127.0.0.1", 1), SimpleNamespace(server_port=8766)
    )
    assert response.startswith(b"HTTP/1.0 403") and b"sample" not in response
    assert request.read() == b"next"


def test_phone_form_requires_pairing_and_same_origin(monkeypatch):
    writes = []
    notes = []

    def note():
        notes.append(True)
        return {"author_note": "pending"}

    monkeypatch.setattr(web_wizard.updates, "author_fields", note)
    monkeypatch.setattr(web_wizard, "connect", lambda *args: writes.append(args))
    with HTTPServer(("127.0.0.1", 0), web_wizard.handler("test-pair")) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"

        def call(method, body=None, **headers):
            conn = http.client.HTTPConnection(
                "127.0.0.1", server.server_port, timeout=4
            )
            conn.request(method, "/", body, headers)
            response = conn.getresponse()
            data = response.read().decode()
            conn.close()
            return response, data

        try:
            response, html = call("GET")
            assert response.getheader("Referrer-Policy") == "same-origin"
            assert (
                response.status == 200
                and response.getheader("Cache-Control") == "no-store"
            )
            assert 'type="password"' in html and "https://account.mail.ru/" in html
            assert call("GET", Host="unrelated.example")[0].status == 404
            fields = {
                "email": "qa@example.org",
                "password": "sample",
                "mode": "read",
                "pair": "wrong",
            }
            headers = {
                "Origin": origin,
                "Content-Type": "application/x-www-form-urlencoded",
            }
            assert call("POST", urlencode(fields), **headers)[0].status == 403
            fields["pair"] = "test-pair"
            assert (
                call(
                    "POST",
                    urlencode(fields),
                    **{**headers, "Origin": "https://other.example"},
                )[0].status
                == 403
            )
            assert not writes and not notes
            response, html = call("POST", urlencode(fields), **headers)
            assert (
                notes == [True] and 'href="https://boosty.to/grebennikov.xyz"' in html
            )
            assert response.status == 200 and "sample" not in html
            assert server.connected and writes == [("qa@example.org", "sample", "read")]
        finally:
            server.shutdown()
            thread.join()


def test_scoped_web_form_checks_origin_expiry_identity_and_explicit_store(monkeypatch):
    import time

    writes = []
    monkeypatch.setattr(web_wizard, "connect", lambda *a, **kw: writes.append((a, kw)))
    monkeypatch.setattr(web_wizard, "sys", SimpleNamespace(platform="linux"))
    origin, path = "https://mailbox.example.org", "/ma-ru/connect/"
    now = time.monotonic()
    deadline = now + 60
    email = "qa@example.org"
    form = web_wizard.handler(
        "test-pair", public_origin=origin, path=path, email=email, deadline=deadline
    )
    with HTTPServer(("127.0.0.1", 0), form) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def post(fields, source=origin):
            headers = {
                "Host": "mailbox.example.org",
                "Origin": source,
                "Content-Type": "application/x-www-form-urlencoded",
            }
            conn = http.client.HTTPConnection(
                "127.0.0.1", server.server_port, timeout=4
            )
            conn.request("POST", path, urlencode(fields, doseq=True), headers)
            response = conn.getresponse()
            assert b"secret-fixture" not in response.read()
            conn.close()
            return response.status

        try:
            fields = {
                "email": email,
                "password": "secret-fixture",
                "mode": "read",
                "pair": "test-pair",
            }
            assert post(fields, source="https://other.example.org") == 403
            assert post(dict(fields, email="other@example.org")) == 400
            assert post(dict(fields, mode=["read", "send"])) == 400
            assert post(dict(fields, local="false")) == 400
            with monkeypatch.context() as expired:
                expired.setattr(
                    web_wizard, "time", SimpleNamespace(monotonic=lambda: deadline)
                )
                assert post(fields) == 410
            assert not writes
            assert post(dict(fields, local="yes")) == 200
            assert post(fields) == 410
            assert writes == [
                ((email, "secret-fixture", "read"), {"local_store": True})
            ]
        finally:
            server.shutdown()
            thread.join()
