import asyncio
import json
import subprocess
import sys
import time
from contextlib import nullcontext
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from conftest import consent
from mcp import types
from mcp.shared.memory import create_connected_server_and_client_session

from ma_ru import accounts, delivery, mail, outbox, server


def enqueue(acc, ctx=None, key=None):
    letter = outbox.Letter(
        to=["ivan@example.org"],
        cc=["copy@example.org"],
        bcc=["hidden@example.org"],
        subject="Проба",
        text="Заказ",
        attachments=[outbox.Attachment(name="x.pdf", content_base64="YQ==")],
    )
    return asyncio.run(
        server.send_email(acc.email, key or uuid4(), letter, ctx or consent())
    )


def record(job):
    with accounts.database() as db:
        return db.execute("SELECT * FROM delivery_jobs WHERE id=?", (job,)).fetchone()


def test_read_send_submits_direct_mail_without_organize_or_draft_access(
    env, monkeypatch
):
    acc, box = env
    accounts.save(accounts.Account(acc.email, "read_send", "fixture"))
    assert accounts.current(acc.email).mode == "read_send"
    assert server.list_sending_addresses()[0]["can_send"]
    with pytest.raises(accounts.Problem):
        accounts.current(acc.email, "organize")
    letter = outbox.Letter(to=["ivan@example.org"], subject="Проба", text="Тест")
    with pytest.raises(accounts.Problem):
        server.create_draft(acc.email, letter)
    ref = mail.Ref(account=acc.email, folder="Drafts", uid=1, validity=box.validity)
    with pytest.raises(accounts.Problem, match="режим доступа"):
        asyncio.run(server.send_draft(ref, consent()))
    smtp = MagicMock()
    monkeypatch.setattr(outbox, "outgoing", lambda _: nullcontext(smtp))
    queued = enqueue(acc)
    job = queued["job_id"]
    row = record(job)
    monkeypatch.setattr(delivery.time, "time", lambda: row["due"] + 1)
    delivery.dispatch(row, row["due"])
    smtp.send_message.assert_called_once()
    assert not box.data["Drafts"]
    other = enqueue(acc)["job_id"]
    with pytest.raises(accounts.Problem, match="Отправка остановлена"):
        server.edit_queued_email(acc.email, other, text="Исправление")
    assert record(other)["state"] == "stopped"
    assert server.forget_stopped_copy(acc.email, other)["copy_removed"]
    assert record(other)["mime"] is None


def test_cancel_at_29_edit_wait_and_fresh_send(env, monkeypatch):
    acc, box = env
    now = [1_800_000_000]
    monkeypatch.setattr(delivery.time, "time", lambda: now[0])
    smtp = MagicMock()
    monkeypatch.setattr(outbox, "outgoing", lambda _: nullcontext(smtp))
    key = uuid4()
    q = enqueue(acc, key=key)
    assert (
        q["from"] == acc.email
        and q["bcc"] == ["hidden@example.org"]
        and q["attachments"] == ["x.pdf"]
    )
    job = q["job_id"]
    stale = record(job)
    now[0] += 29
    draft = server.edit_queued_email(
        acc.email, job, text="Исправлено", to=["new@example.org"]
    )
    assert server.edit_queued_email(acc.email, job) == draft
    assert enqueue(acc, key=key)["state"] == "edited"
    second = server.edit_queued_email(acc.email, job, subject="Ещё одна правка")
    assert second["ref"] != draft["ref"] and second["subject"] == "Ещё одна правка"
    with pytest.raises(accounts.Problem, match="заменён"):
        asyncio.run(server.send_draft(mail.Ref(**draft["ref"]), consent()))
    draft = second
    ref = mail.Ref(**draft["ref"])
    msg = mail.raw_message(box, ref, acc)
    assert (
        "Исправлено" in msg.get_body().get_content()
        and next(msg.iter_attachments()).get_filename() == "x.pdf"
    )
    now[0] += 3600
    delivery.dispatch(stale, now[0])
    assert not smtp.send_message.called
    q2 = asyncio.run(server.send_draft(ref, consent()))
    assert record(q2["job_id"])["due"] == now[0] + 30
    now[0] += 29
    delivery.dispatch(record(q2["job_id"]), now[0])
    assert not smtp.send_message.called
    server.cancel_send(acc.email, q2["job_id"])
    assert record(q2["job_id"])["state"] == "stopped"


def test_edit_recovers_interrupted_append_without_another_copy(env, monkeypatch):
    acc, box = env
    job = enqueue(acc)["job_id"]
    append = box.append

    def interrupted(*args, **kwargs):
        append(*args, **kwargs)
        raise OSError("reply lost")

    monkeypatch.setattr(box, "append", interrupted)
    with pytest.raises(OSError):
        server.edit_queued_email(acc.email, job, subject="Вторая версия")
    assert record(job)["state"] == "saving_draft"
    recovered = server.edit_queued_email(acc.email, job, subject="Вторая версия")
    assert recovered["subject"] == "Вторая версия" and len(box.data["Drafts"]) == 1
    assert record(job)["state"] == "edited"


def test_worker_restart_sleep_and_smtp_takeover(env, monkeypatch):
    acc, _ = env
    now = [1_800_000_000]
    monkeypatch.setattr(delivery.time, "time", lambda: now[0])
    job = enqueue(acc)["job_id"]
    with accounts.database() as db:
        db.execute("UPDATE delivery_jobs SET started=1,due=0 WHERE id=?", (job,))
    due = []

    def tick(_):
        due.append(record(job)["due"])
        if len(due) == 1:
            now[0] += 600
        else:
            server.cancel_send(acc.email, job)

    monkeypatch.setattr(delivery.time, "sleep", tick)
    delivery.run(job)
    assert due == [now[0] - 600 + 30, now[0] + 30]
    job = enqueue(acc)["job_id"]
    now[0] += 30
    smtp = MagicMock()

    def accepted(*args, **kw):
        with pytest.raises(accounts.Problem, match="Отменить уже нельзя"):
            server.cancel_send(acc.email, job)
        return {}

    smtp.send_message.side_effect = accepted
    monkeypatch.setattr(outbox, "outgoing", lambda _: nullcontext(smtp))
    delivery.dispatch(record(job), now[0])
    assert record(job)["state"] == "finished" and smtp.send_message.call_count == 1


def test_interactive_recipient_guard_binds_exact_content(env):
    acc, box = env
    draft = server.create_draft(
        acc.email,
        outbox.Letter(to=["first@example.org"], subject="subject", text="body"),
    )
    ref = mail.Ref(**draft["ref"])

    async def answer(_, params):
        assert "first@example.org" in params.message and acc.email in params.message
        changed = mail.raw_message(box, ref, acc)
        changed.replace_header("To", "replacement@example.org")
        box.data[ref.folder][ref.uid] = changed.as_bytes()
        return types.ElicitResult(
            action="accept", content={"send_to_these_addresses": True}
        )

    async def check():
        async with create_connected_server_and_client_session(
            server.mcp, elicitation_callback=answer
        ) as session:
            assert (
                await session.call_tool("send_draft", {"ref": ref.model_dump()})
            ).isError

    asyncio.run(check())
    assert not server.list_outbox(acc.email)


def test_detached_sender_outlives_parent(env, tmp_path):
    # Exercise the production spawn flags, interpreter and worker loop. The child bootstrap
    # replaces only the vault and network transport. It cannot reach an actual SMTP endpoint.
    acc, _ = env
    job = enqueue(acc)["job_id"]
    fake = tmp_path / "worker.py"
    fake.write_text(
        """
import sys, smtplib
from pathlib import Path
from contextlib import nullcontext
from unittest.mock import Mock
from ma_ru import accounts, delivery, outbox
accounts.DATA = Path(sys.argv[1])
delivery.current = lambda email, access: accounts.Account(email, 'send', 'fixture')
smtp = Mock()
smtp.send_message.return_value = {}
outbox.outgoing = lambda a: nullcontext(smtp)
delivery.run(sys.argv[2])
""",
        encoding="utf-8",
    )
    parent = """
import sys
from ma_ru import delivery
popen = delivery.subprocess.Popen
def isolated(argv, **kw):
    return popen([argv[0], '-I', sys.argv[1], sys.argv[2], argv[-1]], **kw)
delivery.subprocess.Popen = isolated
delivery.spawn(sys.argv[3])
"""
    subprocess.run(
        [sys.executable, "-I", "-c", parent, str(fake), str(tmp_path), job],
        check=True,
        timeout=20,
    )
    assert record(job)["state"] == "queued"
    until = time.monotonic() + 50
    while time.monotonic() < until:
        row = record(job)
        if row["state"] == "finished":
            break
        time.sleep(0.3)
    assert row["state"] == "finished" and json.loads(row["result"])["accepted"] == [
        "ivan@example.org",
        "copy@example.org",
        "hidden@example.org",
    ]


def test_v030_smtp_receipts_survive_upgrade_without_queueing(env):
    import hashlib

    acc, _ = env
    letter = outbox.Letter(to=["buyer@example.org"], subject="Order", text="One")
    key = uuid4()
    # Existing receipts predate reply-all and selective forwarding fields.
    digest = hashlib.sha256(
        b'{"to":["buyer@example.org"],"cc":[],"bcc":[],"subject":"Order","text":"One",'
        b'"attachments":[],"reply_to_message":null,"forward_message":null}'
    ).hexdigest()
    result = {
        "message_id": "<legacy@example.org>",
        "accepted": ["buyer@example.org"],
        "refused": [],
    }
    with accounts.database() as db:
        db.execute(
            "INSERT INTO sends VALUES(?,?,?,?,?)",
            (acc.email, str(key), digest, result["message_id"], json.dumps(result)),
        )
    ctx = consent()
    assert (
        asyncio.run(server.send_email(acc.email, key, letter, ctx))["result"] == result
    )
    assert not server.list_outbox(acc.email)
    ctx.elicit.assert_not_called()


@pytest.mark.parametrize("reply", [True, False])
def test_v050_optional_fields_keep_existing_receipts(env, reply):
    import hashlib

    acc, box = env
    ref = mail.Ref(account=acc.email, folder="INBOX", validity=50, uid=box.add())
    legacy = (
        b'{"to":[],"cc":[],"bcc":[],"subject":"Re","text":"One","attachments":[],'
        b'"reply_to_message":{"account":"qa@example.org","folder":"INBOX","validity":50,"uid":1},'
        b'"forward_message":null,"reply_all":true,"forward_inline":false,"forward_attachments":null}'
        if reply
        else b'{"to":["peer@example.org"],"cc":[],"bcc":[],"subject":"Re","text":"One","attachments":[],'
        b'"reply_to_message":null,"forward_message":{"account":"qa@example.org","folder":"INBOX","validity":50,"uid":1},'
        b'"reply_all":false,"forward_inline":true,"forward_attachments":[1]}'
    )
    letter = outbox.Letter.model_validate_json(legacy)
    assert ref in (letter.reply_to_message, letter.forward_message)
    key = uuid4()
    result = {
        "message_id": "<existing@example.org>",
        "accepted": ["user@example.org" if reply else "peer@example.org"],
        "refused": [],
    }
    with accounts.database() as db:
        db.execute(
            "INSERT INTO sends VALUES(?,?,?,?,?)",
            (
                acc.email,
                str(key),
                hashlib.sha256(legacy).hexdigest(),
                result["message_id"],
                json.dumps(result),
            ),
        )
    ctx = consent()
    assert (
        asyncio.run(server.send_email(acc.email, key, letter, ctx))["result"] == result
    )
    assert not server.list_outbox(acc.email)
    ctx.elicit.assert_not_called()
