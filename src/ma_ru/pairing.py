"""Single-use mailbox-bound GP1 codes using the existing Mail.ru catalog form."""

import secrets
import time

from . import accounts
from .accounts import MODES, Problem, address
from .connect_browser import session
from .transport import store_verified, verify

TTL = 600
CLAIM_TTL = 180


def challenge(email):
    email = address(email).lower()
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


def finish(envelope):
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
            fields = session.decrypt(row["private_key"], ticket, wrapped, encrypted)
        except Exception:  # noqa: BLE001 - suppress platform keystore details
            raise Problem(
                "Код не соответствует этой форме. Откройте исходную ссылку."
            ) from None
        if (
            fields.get("email", "").strip().lower() != row["email"]
            or fields.get("mode") not in MODES
            or not fields.get("password")
        ):
            raise Problem("Проверьте адрес ящика и поля в персональной форме.")
        mode = fields["mode"]
    try:
        account = verify(row["email"], fields["password"], mode)
        details = store_verified(account, ticket=ticket, claim=claim)
    except BaseException:
        with accounts.database() as db:
            db.execute(
                "DELETE FROM pairing_claims WHERE ticket=? AND owner=?", (ticket, claim)
            )
        raise
    return {"account": row["email"], "mode": mode, "connected": True, **details}
