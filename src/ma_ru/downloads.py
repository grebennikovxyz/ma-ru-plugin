"""Bounded, process-local reuse of a decoded attachment between adjacent MCP calls."""

import base64
import time
from threading import Lock

from . import mail
from .accounts import Problem, connection_id

_lock = Lock()
_parts = {}


def chunk(client, account, ref, part, offset, count):
    mail.checked_folder(client, ref, account)
    connection = connection_id(account)
    # The credential record ID changes on every reconnect. Never retain the password.
    key = (connection, ref.folder, ref.validity, ref.uid, part)
    with _lock:
        now = time.monotonic()
        for old in [k for k, row in _parts.items() if row[0] <= now]:
            del _parts[old]
        hit = _parts.pop(key, None)
    if hit:
        if ref.uid not in client.get_flags([ref.uid]):
            raise Problem("Письмо перемещено или удалено. Повторите поиск.")
        _, name, mime, data = hit
    else:
        msg = mail.raw_message(client, ref, account)
        parts = list(mail.parts(msg))
        if not 1 <= part <= len(parts):
            raise Problem("Вложение не найдено.")
        item = parts[part - 1]
        name, mime, data = (
            item.get_filename(),
            item.get_content_type(),
            mail.attachment_content(item),
        )
    mail.checked_folder(client, ref, account)
    if connection_id(account) != connection:
        raise Problem("Подключение изменилось. Повторите поиск.")
    end = offset + count
    if end < len(data) <= mail.MAX_MESSAGE:
        with _lock:
            while _parts and (
                len(_parts) >= 8
                or sum(len(v[3]) for v in _parts.values()) + len(data)
                > mail.MAX_MESSAGE
            ):
                del _parts[next(iter(_parts))]
            _parts[key] = (time.monotonic() + 45, name, mime, data)
    return {
        "name": name,
        "type": mime,
        "size": len(data),
        "base64": base64.b64encode(data[offset:end]).decode(),
        "next_offset": end if end < len(data) else None,
    }
