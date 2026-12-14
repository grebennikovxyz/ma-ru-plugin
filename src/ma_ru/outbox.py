import base64
import hashlib
import json
import re
import smtplib
import time
from email import policy
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from imaplib import IMAP4
from typing import Annotated

from filelock import FileLock, Timeout
from pydantic import BaseModel, ConfigDict, Field

from . import accounts, mail
from .accounts import Problem, address, database
from .folders import allow
from .mail import Filter, Ref, Short, raw_message, reply_source, search_folder, special
from .transport import outgoing

Addresses = Annotated[list[Short], Field(max_length=100)]


class Attachment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Short
    content_base64: Annotated[str, Field(max_length=5600000)]
    mime: Short = "application/octet-stream"


class Letter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    to: Addresses = Field(default_factory=list)
    cc: Addresses = Field(default_factory=list)
    bcc: Addresses = Field(default_factory=list)
    subject: Short
    text: Annotated[str, Field(max_length=500000)]
    attachments: list[Attachment] = Field(default_factory=list, max_length=10)
    reply_to_message: Ref | None = None
    forward_message: Ref | None = None
    reply_all: bool = False
    forward_inline: bool = False
    forward_attachments: list[Annotated[int, Field(ge=1)]] | None = Field(
        default=None, max_length=100
    )

    def fingerprint(self):
        # Preserve existing SMTP and draft receipts after adding optional features.
        if (
            not self.reply_all
            and not self.forward_inline
            and self.forward_attachments is None
        ):
            return self.model_dump_json(
                exclude={"reply_all", "forward_inline", "forward_attachments"}
            ).encode()
        return self.model_dump_json().encode()


def reply_addresses(original):
    header = original.get("Reply-To") or original.get("From")
    if not header or header.defects or not header.addresses:
        raise Problem("Проверьте адрес получателя ответа в исходном письме.")
    return [address(a.addr_spec) for a in header.addresses]


def reply_all_addresses(original):
    seen = {p["email"].lower() for p in accounts.profiles()}

    def collect(items):
        unique = []
        for item in items:
            addr = address(item)
            if addr.lower() not in seen:
                seen.add(addr.lower())
                unique.append(addr)
        return unique

    primary = collect(reply_addresses(original))
    copies = []
    for key in ("To", "Cc"):
        for header in original.get_all(key, []):
            if header.defects:
                raise Problem("Проверьте адреса для ответа всем.")
            copies.extend(collect(a.addr_spec for a in header.addresses))
    if not primary and copies:
        primary.append(copies.pop(0))
    if not primary or len(primary) + len(copies) > 100:
        raise Problem("Проверьте список адресатов для ответа всем.")
    return primary, copies


def forward(msg, account, client, letter):
    from .routing import VisibleText, attachment_name

    original = raw_message(client, letter.forward_message, account)
    # Also strip routing and blind-copy headers from nested attached messages.
    for node in original.walk():
        for header in (
            "Bcc",
            "Resent-Bcc",
            "Delivered-To",
            "Return-Path",
            "Received",
            "Authentication-Results",
            "X-Original-To",
            "Envelope-To",
            "X-Envelope-To",
        ):
            del node[header]
    if not letter.forward_inline:
        msg.add_attachment(original, filename="forwarded.eml")
        return
    content, mime = mail.body(original)
    if mime == "text/html":
        parser = VisibleText()
        parser.feed(content)
        parser.close()
        content = " ".join(parser.text)
    metadata = [
        f"{key}: " + " ".join(str(original[key]).split())
        for key in ("From", "Date", "Subject")
        if original.get(key)
    ]
    msg.set_content(
        "\n".join(
            [letter.text, "", "----- Пересланное письмо -----", *metadata, "", content]
        )
    )
    parts = list(mail.parts(original))
    for index in dict.fromkeys(letter.forward_attachments or []):
        if not 1 <= index <= len(parts):
            raise Problem("Вложение для пересылки не найдено.")
        part = parts[index - 1]
        if part.get_content_type() == "message/rfc822":
            msg.add_attachment(part.get_payload(0), filename=attachment_name(part))
        else:
            msg.add_attachment(
                mail.attachment_content(part),
                maintype=part.get_content_maintype(),
                subtype=part.get_content_subtype(),
                filename=attachment_name(part),
            )


def build(client, account, letter, *, original=None):
    if letter.reply_to_message and letter.forward_message:
        raise Problem("Выберите ответ или пересылку.")
    if letter.reply_all and (
        not letter.reply_to_message or letter.to or letter.cc or letter.bcc
    ):
        raise Problem("Для ответа всем укажите исходное письмо без ручных адресатов.")
    if (letter.forward_inline and not letter.forward_message) or (
        letter.forward_attachments is not None and not letter.forward_inline
    ):
        raise Problem(
            "Для выбора вложений укажите исходное письмо и пересылку в тексте."
        )
    msg = EmailMessage(policy=policy.SMTP)
    msg["From"] = account.email
    for header, entries in (("To", letter.to), ("Cc", letter.cc), ("Bcc", letter.bcc)):
        if entries:
            msg[header] = ", ".join(address(item) for item in entries)
    msg["Subject"] = letter.subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=account.email.split("@")[1])
    if letter.reply_to_message:
        if original is None:
            original = reply_source(client, letter.reply_to_message, account)
        if letter.reply_all:
            to, cc = reply_all_addresses(original)
            msg["To"] = ", ".join(to)
            if cc:
                msg["Cc"] = ", ".join(cc)
        elif not (letter.to or letter.cc or letter.bcc):
            msg["To"] = ", ".join(reply_addresses(original))
        parent = str(original.get("Message-ID", ""))
        if not re.fullmatch(r"<[^<>\s]+>", parent):
            raise Problem("У исходного письма отсутствует корректный Message-ID.")
        refs = re.findall(r"<[^<>\s]+>", str(original.get("References", "")))
        msg["In-Reply-To"] = parent
        msg["References"] = " ".join([*refs[-20:], parent])
    msg.set_content(letter.text)
    if letter.forward_message:
        forward(msg, account, client, letter)
    for att in letter.attachments:
        if not re.fullmatch(r"[\w.+-]+/[\w.+-]+", att.mime) or any(
            c in att.name for c in "\\/"
        ):
            raise Problem("Проверьте MIME-тип и имя вложения.")
        try:
            payload = base64.b64decode(att.content_base64, validate=True)
        except ValueError:
            raise Problem("Некорректный base64 вложения.") from None
        msg.add_attachment(
            payload,
            maintype=att.mime.split("/")[0],
            subtype=att.mime.split("/")[1],
            filename=att.name,
        )
    if len(msg.as_bytes()) > 25 * 1024 * 1024:
        raise Problem("Исходящее письмо превышает 25 МиБ.")
    return msg


def draft(client, account, letter, *, original=None):
    msg = build(client, account, letter, original=original)
    refs = [r for r in (letter.reply_to_message, letter.forward_message) if r]
    return save_draft(client, account, msg, refs)


def save_draft(client, account, msg, sources, protected=False):
    folder = special(client, "drafts")
    allow(account.email, folder, client)
    reply = client.append(folder, msg.as_bytes(), flags=[r"\Draft", r"\Seen"])
    match = re.search(rb"\bAPPENDUID (\d+) (\d+)", reply or b"", re.IGNORECASE)
    ref = None
    if match:
        ref = Ref(
            account=account.email,
            folder=folder,
            validity=int(match[1]),
            uid=int(match[2]),
        )
    else:
        # APPEND succeeded. Even if the follow-up lookup fails the draft is saved.
        try:
            found = search_folder(
                client, account, folder, Filter(message_id=str(msg["Message-ID"])), 2
            )
            if len(found["messages"]) == 1:
                ref = Ref(**found["messages"][0]["ref"])
        except (IMAP4.error, OSError, Problem):
            pass
    return register_draft(account, folder, ref, msg, sources, protected)


def register_draft(account, folder, ref, msg, sources, protected):
    if ref:
        with database() as db:
            db.execute(
                "INSERT OR IGNORE INTO observed_uids VALUES(?,?,?,?,?)",
                (account.email, ref.folder, ref.validity, ref.uid, time.time()),
            )
            db.execute(
                "INSERT OR REPLACE INTO draft_origins VALUES (?,?,?,?)",
                (
                    account.email,
                    ref.model_dump_json(),
                    json.dumps([r.model_dump() for r in sources]),
                    int(protected),
                ),
            )
    elif protected or sources:
        raise Problem(
            "Черновик сохранён, но сервер не подтвердил его UID. Проверьте Черновики по Message-ID "
            + str(msg["Message-ID"])
        )
    return {
        "from": str(msg["From"]),
        **{
            key.lower(): [
                a.addr_spec for h in msg.get_all(key, []) for a in h.addresses
            ]
            for key in ("To", "Cc", "Bcc")
        },
        "subject": str(msg["Subject"]),
        "folder": folder,
        "message_id": str(msg["Message-ID"]),
        "ref": ref.model_dump() if ref else None,
    }


def envelope(account, msg):
    recipients = [
        addr.addr_spec
        for key in ("To", "Cc", "Bcc")
        for h in msg.get_all(key, [])
        for addr in h.addresses
    ]
    if not recipients:
        raise Problem("Для отправки укажите хотя бы одного адресата.")
    if any(
        msg.get_all(key)
        for key in (
            "Resent-Date",
            "Resent-From",
            "Resent-To",
            "Resent-Cc",
            "Resent-Bcc",
        )
    ):
        raise Problem("Для отправки пересланного черновика создайте новое письмо.")
    if len(msg.get_all("From", [])) != 1 or [
        a.addr_spec.lower() for a in msg["From"].addresses
    ] != [account.email]:
        raise Problem(
            "Отправитель черновика должен совпадать с адресом подключённого ящика."
        )
    recipients = list(dict.fromkeys(address(r) for r in recipients))
    if len(msg.as_bytes()) > 25 * 1024 * 1024:
        raise Problem("Исходящее письмо превышает 25 МиБ.")
    return recipients


def submit(account, request, fingerprint, msg):
    """Reserve before SMTP DATA. An ambiguous delivery may never be retried automatically."""
    return submit_digest(account, request, hashlib.sha256(fingerprint).hexdigest(), msg)


def submit_digest(account, request, digest, msg, *, before_submit=None):
    request = str(request)
    message_id = str(msg.get("Message-ID") or make_msgid())
    if not msg.get("Message-ID"):
        msg["Message-ID"] = message_id
    recipients = envelope(account, msg)

    def existing(db):
        row = db.execute(
            "SELECT * FROM sends WHERE email=? AND request=?", (account.email, request)
        ).fetchone()
        if row:
            if row["digest"] != digest:
                raise Problem("Этот ключ отправки уже использован с другим содержимым.")
            if row["result"]:
                return json.loads(row["result"])
            raise Problem(
                "Результат отправки ещё неизвестен. Проверьте «Отправленные» по Message-ID "
                + row["message_id"]
            )

    with database() as db:
        previous = existing(db)
    if previous:
        return previous
    with outgoing(account) as smtp:
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = existing(db)
            if previous:
                return previous
            if before_submit:
                before_submit(db)
            db.execute(
                "INSERT INTO sends VALUES (?,?,?,?,NULL)",
                (account.email, request, digest, message_id),
            )
        # smtplib strips Bcc from the transmitted MIME, retaining envelope recipients.
        try:
            refused = smtp.send_message(
                msg, from_addr=account.email, to_addrs=recipients
            )
        except smtplib.SMTPRecipientsRefused as exc:
            refused = exc.recipients
        except (
            smtplib.SMTPSenderRefused,
            smtplib.SMTPDataError,
            smtplib.SMTPNotSupportedError,
        ):
            # These are explicit rejections before acceptance. Authentication was
            # already successful and a corrected request may be retried.
            with database() as db:
                db.execute(
                    "DELETE FROM sends WHERE email=? AND request=?",
                    (account.email, request),
                )
            raise Problem(
                "SMTP отклонил отправку. Проверьте адреса и размер письма."
            ) from None
        except (OSError, smtplib.SMTPException):
            raise Problem(
                "Ответ SMTP потерян. Проверьте «Отправленные» по Message-ID "
                + message_id
            ) from None
        result = {
            "message_id": message_id,
            "accepted": [r for r in recipients if r not in refused],
            "refused": list(refused),
        }
        with database() as db:
            db.execute(
                "UPDATE sends SET result=? WHERE email=? AND request=?",
                (json.dumps(result), account.email, request),
            )
        return result


def revise(client, account, ref, letter, sources):
    lock_name = hashlib.sha256(ref.model_dump_json().encode()).hexdigest()
    try:
        with FileLock(accounts.DATA / f"revision-{lock_name}.lock", timeout=0):
            return revise_locked(client, account, ref, letter, sources)
    except Timeout:
        raise Problem("Сохранение этого черновика ещё выполняется.") from None


def recovered_draft(client, account, ref, msg, sources):
    """Reconcile an interrupted APPEND by its reserved Message-ID before retrying."""
    marker = str(msg["Message-ID"])
    found = search_folder(client, account, ref.folder, Filter(message_id=marker), 2)
    if not found["messages"]:
        return None
    if len(found["messages"]) != 1:
        raise Problem("Проверьте несколько черновиков с Message-ID " + marker)
    saved_ref = Ref(**found["messages"][0]["ref"])
    saved = raw_message(client, saved_ref, account)

    def signature(item):
        return (
            tuple(
                tuple(map(str, item.get_all(k, [])))
                for k in (
                    "Message-ID",
                    "From",
                    "To",
                    "Cc",
                    "Bcc",
                    "Subject",
                    "In-Reply-To",
                    "References",
                )
            ),
            mail.body(item),
            [
                (
                    part.get_filename(),
                    part.get_content_type(),
                    hashlib.sha256(mail.attachment_content(part)).digest(),
                )
                for part in mail.parts(item)
            ],
        )

    # Compare the transmitted CRLF representation, not the in-memory LF payload.
    expected = mail.PARSER.parsebytes(msg.as_bytes())
    if (
        saved_ref == ref
        or saved_ref.validity != ref.validity
        or signature(saved) != signature(expected)
    ):
        raise Problem("Найденный черновик изменился. Проверьте Message-ID " + marker)
    return register_draft(account, ref.folder, saved_ref, saved, sources, 2)


def revise_locked(client, account, ref, letter, sources):
    from . import removal

    if ref.folder != special(client, "drafts"):
        raise Problem("Для редактирования выберите письмо из Черновиков.")
    trash = special(client, "trash")
    allow(account.email, ref.folder, client)
    allow(account.email, trash, client)
    if trash == ref.folder:
        raise Problem("Выберите разные системные папки для Черновиков и Корзины.")
    key = (account.email, ref.folder, ref.validity, ref.uid)
    digest = hashlib.sha256(letter.fingerprint()).hexdigest()
    with database() as db:
        old = db.execute(
            "SELECT digest,message_id,result FROM revisions WHERE email=? AND folder=? AND validity=? AND uid=?",
            key,
        ).fetchone()
        if old:
            if old["digest"] != digest:
                raise Problem(
                    "Эта версия уже редактировалась. Получите актуальный черновик."
                )
            if old["result"]:
                return json.loads(old["result"])
    msg = build(client, account, letter)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        access = removal.access_key(db, account.email)
        mail.checked_folder(client, ref, account, write=True)
        state = db.execute(
            "SELECT state FROM delivery_jobs WHERE email=? AND draft_ref=?",
            (account.email, ref.model_dump_json()),
        ).fetchone()
        if state and state[0] not in ("stopped", "failed"):
            raise Problem(
                "Этот черновик связан с очередью. Используйте edit_queued_email и номер отправки."
            )
        origin = db.execute(
            "SELECT protected FROM draft_origins WHERE ref=?", (ref.model_dump_json(),)
        ).fetchone()
        if not old and origin and origin[0] < 0:
            raise Problem("Выберите последнюю версию черновика.")
        if ref.uid not in client.get_flags([ref.uid]):
            raise Problem("Исходный черновик перемещён. Обновите список.")
        old_msg = mail.reply_source(client, ref, account)
        if not letter.reply_to_message and not letter.forward_message:
            for header in ("In-Reply-To", "References"):
                if old_msg.get(header):
                    msg[header] = old_msg[header]
        # A pending revision protects the source from send/cleanup until APPEND is confirmed.
        if old:
            msg.replace_header("Message-ID", old["message_id"])
        else:
            db.execute(
                "INSERT INTO revisions VALUES(?,?,?,?,?,?,NULL)",
                (*key, digest, str(msg["Message-ID"])),
            )

    for src in (letter.reply_to_message, letter.forward_message):
        if src and src not in sources:
            sources = [*sources, src]
    result = recovered_draft(client, account, ref, msg, sources) if old else None
    if result is None:
        mail.checked_folder(client, ref, account)
        result = save_draft(client, account, msg, sources, protected=2)
    result["original"] = "check_original"

    def record():
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            if removal.access_key(db, account.email) != access:
                raise Problem("Подключение изменилось. Проверьте обе версии черновика.")
            db.execute(
                "INSERT INTO draft_origins VALUES(?,?,?,-1) ON CONFLICT(ref) DO UPDATE SET protected=-1",
                (
                    account.email,
                    ref.model_dump_json(),
                    json.dumps([s.model_dump() for s in sources]),
                ),
            )
            db.execute(
                "UPDATE revisions SET result=? WHERE email=? AND folder=? AND validity=? AND uid=?",
                (json.dumps(result), *key),
            )

    record()

    before_delete = removal.move_guard(client, account.email, access, ref.folder, trash)
    try:
        mail.checked_folder(client, ref, account, write=True)
        reply = removal.move_uids(client, [ref.uid], trash, before_delete=before_delete)
        removal.record_move(account.email, trash, 1, reply)
    except (IMAP4.error, OSError, Problem):
        return result
    result["original"] = "moved_to_trash"
    record()
    return result
