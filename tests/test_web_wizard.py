import http.client
import io
import threading
from http.server import HTTPServer
from types import SimpleNamespace
from urllib.parse import urlencode

from ma_ru import web_wizard


def test_rejected_form_consumes_only_declared_body():
    # Closing a socket with unread POST data may reset it before a Windows
    # client receives the 403. Exercise the HTTP handler with a complete stream.
    body = b"pair=test-pair&email=qa%40example.org&password=sample&mode=read"
    request = io.BytesIO(
        b"POST / HTTP/1.0\r\nHost: 127.0.0.1:8766\r\nOrigin: https://other.example\r\n"
        b"Content-Type: application/x-www-form-urlencoded\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode() + body + b"next"
    )
    response = bytearray()
    connection = SimpleNamespace(
        settimeout=lambda timeout: None, makefile=lambda *args: request,
        sendall=response.extend,
    )
    # Keep the stream open after the handler finishes so we can inspect it.
    request.close = lambda: None
    web_wizard.handler("test-pair")(connection, ("127.0.0.1", 1), SimpleNamespace(server_port=8766))
    assert response.startswith(b"HTTP/1.0 403") and b"sample" not in response
    assert request.read() == b"next"


def test_phone_form_requires_pairing_and_same_origin(monkeypatch):
    writes = []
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
            assert not writes
            response, html = call("POST", urlencode(fields), **headers)
            assert response.status == 200 and "sample" not in html
            assert server.connected and writes == [("qa@example.org", "sample", "read")]
        finally:
            server.shutdown()
            thread.join()
