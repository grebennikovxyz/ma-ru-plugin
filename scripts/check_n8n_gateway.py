"""Exercise the compiled n8n node against a real isolated HTTPS Ma-Ru gateway."""

import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import nullcontext
from pathlib import Path

import trustme
import uvicorn

from ma_ru import accounts, remote, server as mail_server

ROOT = Path(__file__).resolve().parents[1]


def check(work):
    sys.path.insert(0, str(ROOT / "tests"))
    from conftest import Box, Vault

    os.environ["LOCALAPPDATA"] = os.environ["XDG_STATE_HOME"] = str(work)
    cert, key, ca_file = work / "cert.pem", work / "key.pem", work / "ca.pem"
    ca = trustme.CA()
    localhost = ca.issue_cert("127.0.0.1")
    ca.cert_pem.write_to_path(ca_file)
    localhost.private_key_pem.write_to_path(key)
    localhost.cert_chain_pems[0].write_to_path(cert)
    accounts.DATA = work / "profile"
    vault, box = Vault(), Box()
    accounts.vault = lambda: vault
    mail_server.mailbox = lambda account: nullcontext(box)
    accounts.save(accounts.Account("fixture@example.org", "read", "fixture"))
    box.add()
    box.add()
    token = secrets.token_urlsafe(32)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"https://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(
                remote.application(origin, token),
                ssl_certfile=cert,
                ssl_keyfile=key,
                access_log=False,
            )
        )
        thread = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("Gateway startup failed")
                time.sleep(0.05)
            subprocess.run(
                ["node", "tests/gateway.cjs", origin + "/mcp"],
                cwd=ROOT / "n8n",
                check=True,
                env=os.environ
                | {"NODE_EXTRA_CA_CERTS": str(ca_file), "TEST_MA_RU_TOKEN": token},
                timeout=45,
            )
        finally:
            server.should_exit = True
            thread.join(15)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory))
