"""Single-use GP1 codes for Mail.ru and MI1 codes for the private IMAP form."""

import json
import re
import secrets
import sys
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import accounts
from .accounts import MODES, Problem, address
from .browser_pairing import decode, encode
from .connect_browser import session
from .transport import store_verified, verify

TTL = 600
CLAIM_TTL = 180
IMAP_FORM = "https://grebennikovxyz.github.io/ma-ru-plugin/"


def challenge(email, *, imap=False):
    email = address(email).lower() if email or not imap else ""
    now = int(time.time())
    with accounts.database() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM mailbox_pairings WHERE expires <= ?", (now,))
        if db.execute("SELECT COUNT(*) FROM mailbox_pairings").fetchone()[0] >= 16:
            raise Problem("Слишком много открытых форм. Повторите через 10 минут.")
        ticket = secrets.token_hex(16)
        try:
            private, public = session.key_pair()
        except Exception:  # noqa: BLE001 - suppress platform keystore details
            raise Problem(
                "Не удалось открыть хранилище ключей. Используйте ma-ru connect --terminal."
            ) from None
        db.execute(
            "INSERT INTO mailbox_pairings VALUES (?,?,?,?)",
            (ticket, email, now + TTL, private),
        )
        if imap:
            db.execute("INSERT INTO imap_pairings VALUES (?)", (ticket,))
    if imap:
        context = {
            "id": ticket,
            "email": email,
            "key": public,
            "linux": sys.platform == "linux",
            "mailruPreset": True,
            "repo": "ma-ru-plugin",
        }
        return {
            "url": IMAP_FORM + "#imap." + encode(json.dumps(context).encode()),
            "account": email,
            "expires_in_seconds": TTL,
            "next_tool": "finish_mailbox_connection",
            "instructions": (
                "Откройте форму «Подключить IMAP». Для Mail.ru введите пароль внешнего приложения. "
                "Для своего сервера снимите галочку «Использовать настройки Mail.ru» и укажите "
                "адрес сервера, логин и пароль только в форме. Для отправки укажите также SMTP. "
                "Верните в личный чат только зашифрованный код MI1. "
                "Если форма недоступна, запустите ma-ru connect --imap --terminal."
            ),
        }
    return {
        "url": session.url(ticket, public, email=email),
        "account": email,
        "expires_in_seconds": TTL,
        "next_tool": "finish_mailbox_connection",
        "instructions": (
            "Откройте ссылку из личного чата. Укажите выбранный адрес и пароль "
            "для внешнего приложения Mail.ru с полным доступом к Почте. "
            "Верните в этот чат только зашифрованный код GP1. "
            "Если форма недоступна, запустите ma-ru connect --terminal."
        ),
    }


def _decrypt_imap(private, ticket, wrapped, encrypted):
    key = serialization.load_der_private_key(session.unprotect(private), password=None)
    label = f"Ma-Ru/1:{ticket}".encode()
    secret = key.decrypt(
        decode(wrapped),
        padding.OAEP(padding.MGF1(hashes.SHA256()), hashes.SHA256(), label),
    )
    body = decode(encrypted)
    payload = json.loads(AESGCM(secret).decrypt(body[:12], body[12:], label))
    if not isinstance(payload, list):
        raise TypeError
    mode, password, local, entered, settings = payload
    if (
        not isinstance(entered, str)
        or not isinstance(settings, dict)
        or not isinstance(password, str)
        or type(local) is not bool
        or (local and sys.platform != "linux")
        or ("preset" in settings and settings != {"preset": "mailru"})
    ):
        raise ValueError
    return {
        "email": address(entered).lower(),
        "password": password,
        "mode": mode,
        "local": local,
        "settings": None if "preset" in settings else settings,
    }


def finish(envelope):
    imap = envelope.startswith("MI1.")
    if imap:
        match = re.fullmatch(
            r"MI1\.([0-9a-f]{32})\.([A-Za-z0-9_-]{512})\.([A-Za-z0-9_-]{40,8192})",
            envelope,
        )
        if not match:
            raise Problem("Вставьте полный зашифрованный код MI1 из формы.")
        ticket, wrapped, encrypted = match.groups()
    else:
        ticket, wrapped, encrypted = session.parse(envelope)
    with accounts.database() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM mailbox_pairings WHERE id=? AND expires>?",
            (ticket, int(time.time())),
        ).fetchone()
        if not row:
            raise Problem(
                "Срок подключения истёк или код уже использован. Запросите новую форму."
            )
        if imap != bool(
            db.execute(
                "SELECT 1 FROM imap_pairings WHERE ticket=?", (ticket,)
            ).fetchone()
        ):
            raise Problem("Код не соответствует типу подключения.")
        claim = secrets.token_hex(16)
        # Do not hold the writer lock across provider calls. An interrupted process
        # loses its lease, and a late response cannot consume a subsequent attempt.
        claimed = db.execute(
            """INSERT INTO pairing_claims VALUES(?,?,unixepoch()+?)
               ON CONFLICT(ticket) DO UPDATE SET owner=excluded.owner, expires=excluded.expires
               WHERE pairing_claims.expires<=unixepoch()""",
            (ticket, claim, CLAIM_TTL),
        ).rowcount
        if not claimed:
            raise Problem("Проверка этого кода уже выполняется. Дождитесь результата.")
        try:
            decrypt = _decrypt_imap if imap else session.decrypt
            fields = decrypt(row["private_key"], ticket, wrapped, encrypted)
        except Exception:  # noqa: BLE001 - suppress platform keystore details
            raise Problem(
                "Код не соответствует этой форме. Откройте исходную ссылку."
            ) from None
        email = fields.get("email", "").strip().lower()
        if (
            not email
            or (row["email"] and email != row["email"])
            or fields.get("mode") not in MODES
            or not fields.get("password")
        ):
            raise Problem("Проверьте адрес ящика и поля в персональной форме.")
        if imap and not row["email"]:
            db.execute(
                "UPDATE mailbox_pairings SET email=? WHERE id=?", (email, ticket)
            )
        mode = fields["mode"]
    try:
        options = {"settings": fields["settings"]} if imap else {}
        account = verify(email, fields["password"], mode, **options)
        details = store_verified(
            account, ticket=ticket, claim=claim, local_store=imap and fields["local"]
        )
    except BaseException:
        with accounts.database() as db:
            db.execute(
                "DELETE FROM pairing_claims WHERE ticket=? AND owner=?", (ticket, claim)
            )
        raise
    return {"account": email, "mode": mode, "connected": True, **details}
