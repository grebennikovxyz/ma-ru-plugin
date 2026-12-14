import asyncio
import time
from contextlib import contextmanager
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from conftest import consent
from test_cleanup_memory import roles
from test_delivery import enqueue, record

from ma_ru import accounts, delivery, mail, outbox, removal, server


def source(acc, box):
    uid = box.add()
    msg = mail.PARSER.parsebytes(box.data["INBOX"][uid])
    msg.replace_header("From", "author@press.example")
    msg.replace_header("To", acc.email + ", cc@org.example")
    msg["Cc"] = "CC@org.example, alias@example.org, next@org.example"
    msg["Bcc"] = "hidden@example.net"
    msg["Delivered-To"] = "private@example.net"
    msg.add_attachment(
        b"choose", maintype="application", subtype="pdf", filename="ok.pdf"
    )
    box.data["INBOX"][uid] = msg.as_bytes()
    return mail.Ref(account=acc.email, folder="INBOX", validity=box.validity, uid=uid)


@pytest.mark.parametrize("field", ["cc", "bcc"])
def test_trusted_copy_on_reply_requires_confirmation(env, field):
    acc, box = env
    author, other = "author@press.example", "third@ngo.biz"
    with accounts.database() as db:
        db.executemany(
            "INSERT INTO contact_aliases VALUES(?,?,?)",
            [(acc.email, a, a) for a in [author, other]],
        )
    ctx = consent()
    ctx.elicit.return_value.action = "decline"
    letter = outbox.Letter(
        subject="Re",
        text="tax",
        reply_to_message=source(acc, box),
        to=[] if field == "cc" else [author],
        **{field: [other]},
    )
    with pytest.raises(accounts.Problem, match="не запланирована"):
        asyncio.run(server.send_email(acc.email, uuid4(), letter, ctx))
    assert other in ctx.elicit.await_args.args[0]
    assert not server.list_outbox(acc.email)


def test_reply_all_excludes_connected_addresses_and_hidden_recipients(env):
    acc, box = env
    accounts.save(accounts.Account("alias@example.org", "read", "test"))
    ref = source(acc, box)
    msg = mail.PARSER.parsebytes(box.data["INBOX"][ref.uid])
    msg["Reply-To"] = "replies@press.example"
    box.data["INBOX"][ref.uid] = msg.as_bytes()
    letter = outbox.Letter(
        subject="Re", text="yes", reply_to_message=ref, reply_all=True
    )
    draft = server.create_draft(acc.email, letter)
    assert draft["to"] == ["replies@press.example"]
    assert draft["cc"] == ["cc@org.example", "next@org.example"]
    r = mail.Ref(**draft["ref"])
    assert delivery.origins(r) == [ref]
    assert not mail.raw_message(box, r, acc).get("Bcc")
    with pytest.raises(accounts.Problem):
        outbox.build(box, acc, letter.model_copy(update={"to": ["other@example.net"]}))


def test_inline_forward_selects_only_requested_parts_and_keeps_origin(env):
    acc, box = env
    ref = source(acc, box)
    letter = outbox.Letter(
        subject="Fwd",
        text="FYI",
        forward_message=ref,
        forward_inline=True,
        forward_attachments=[2],
    )
    draft = server.create_draft(acc.email, letter)
    r = mail.Ref(**draft["ref"])
    assert delivery.origins(r) == [ref]
    msg = mail.raw_message(box, r, acc)
    text, mime = mail.body(msg)
    assert "FYI" in text and "Заказ готов" in text and mime == "text/plain"
    assert b"hidden@example.net" not in msg.as_bytes()
    assert b"private@example.net" not in msg.as_bytes()
    assert [item.get_filename() for item in mail.parts(msg)] == ["ok.pdf"]
    assert mail.attachment_content(next(mail.parts(msg))) == b"choose"
    plain = outbox.build(
        box, acc, letter.model_copy(update={"forward_attachments": None})
    )
    assert not mail.attachments(plain)
    for patch in [{"forward_attachments": [3]}, {"forward_inline": False}]:
        with pytest.raises(accounts.Problem):
            outbox.build(box, acc, letter.model_copy(update=patch))


def test_legacy_fingerprint_stays_stable(env):
    letter = outbox.Letter(subject="test", text="hi")
    assert letter.fingerprint() == (
        b'{"to":[],"cc":[],"bcc":[],"subject":"test","text":"hi","attachments":[],'
        b'"reply_to_message":null,"forward_message":null}'
    )


def test_retry_old_edit_does_not_stop_new_send(env):
    acc, box = env
    original = enqueue(acc)["job_id"]
    updated = server.edit_queued_email(acc.email, original, text="fixed")
    job = asyncio.run(server.send_draft(mail.Ref(**updated["ref"]), consent()))
    assert server.edit_queued_email(acc.email, original, text="fixed") == updated
    assert record(job["job_id"])["state"] == "queued"
    assert len(box.data["Drafts"]) == 1


def test_forget_only_stopped_copy_preserves_request_id(env):
    acc, _ = env
    key = uuid4()
    job = enqueue(acc, key=key)["job_id"]
    with pytest.raises(accounts.Problem):
        delivery.forget_stopped_copy(acc.email, job)
    server.cancel_send(acc.email, job)
    assert record(job)["mime"]
    with pytest.raises(accounts.Problem):
        delivery.forget_stopped_copy("other@example.org", job)
    with delivery.worker_lock(job, prefix="edit") as owner:
        assert owner
        with pytest.raises(accounts.Problem):
            delivery.forget_stopped_copy(acc.email, job)
    for _ in range(2):
        assert delivery.forget_stopped_copy(acc.email, job)["state"] == "stopped"
    assert record(job)["mime"] is None
    assert enqueue(acc, key=key)["state"] == "stopped"
    with pytest.raises(accounts.Problem, match="копи"):
        server.edit_queued_email(acc.email, job, text="never")


def test_changed_permission_while_authenticating_prevents_smtp(env, monkeypatch):
    acc, _ = env
    job = enqueue(acc)["job_id"]
    with accounts.database() as db:
        db.execute("UPDATE delivery_jobs SET due=0")
    smtp = MagicMock()
    smtp.send_message.return_value = {}

    @contextmanager
    def revoked(_):
        accounts.save(accounts.Account(acc.email, "read", "rotated"))
        yield smtp

    monkeypatch.setattr(outbox, "outgoing", revoked)
    delivery.dispatch(record(job), time.time())
    smtp.send_message.assert_not_called()
    with accounts.database() as db:
        assert not db.execute("SELECT * FROM sends").fetchall()


@pytest.mark.parametrize("lost_ack", [False, True])
def test_update_draft_recovery_protects_both_versions(env, monkeypatch, lost_ack):
    acc, box = env
    roles(box)
    job = enqueue(acc)["job_id"]
    draft = server.edit_queued_email(acc.email, job, text="old")
    old = mail.Ref(**draft["ref"])
    with accounts.database() as db:
        db.execute("UPDATE observed_uids SET observed=observed-8*86400")
    new = outbox.Letter(subject="new", text="new text")
    append = box.append

    def interrupted(*args, **kwargs):
        if lost_ack:
            append(*args, **kwargs)
        raise OSError("network down")

    monkeypatch.setattr(box, "append", interrupted)
    with pytest.raises(OSError):
        server.update_draft(old, new)
    assert server.cleanup_folder(acc.email, "drafts")["deleted"] == 0
    assert server.cleanup_folder(acc.email, "drafts", 0)["deleted"] == 0
    assert old.uid in box.data["Drafts"]
    monkeypatch.setattr(box, "append", append)
    result = server.update_draft(old, new)
    assert result == server.update_draft(old, new)
    assert result["ref"]["uid"] == 2
    assert list(box.data["Drafts"]) == [2]
    assert len(box.data["Trash"]) == 1


def test_cleanup_rechecks_permission_after_search(env, monkeypatch):
    acc, box = env
    roles(box)
    box.add("Trash")
    search = box.search

    def revoked(*args, **kwargs):
        uids = search(*args, **kwargs)
        accounts.save(accounts.Account(acc.email, "read", "rotated"))
        return uids

    monkeypatch.setattr(box, "search", revoked)
    with pytest.raises(accounts.Problem):
        server.cleanup_folder(acc.email, "trash", 0)
    assert not box.flags and box.data["Trash"]


def test_preview_is_readonly_counts_only_unprotected_bytes(env):
    acc, box = env
    roles(box)
    job = enqueue(acc)["job_id"]
    server.edit_queued_email(acc.email, job, text="protected")
    uid = box.add("Drafts")
    summary = removal.cleanup(acc, "drafts", 0, server.mailbox, preview=True)
    assert summary["protected"] == 1 and summary["deleted"] == 0
    assert summary["eligible"] == 1 and summary["size_bytes"] == len(
        box.data["Drafts"][uid]
    )
    assert not box.writable and not box.flags and len(box.data["Drafts"]) == 2
    with accounts.database() as db:
        assert db.execute("SELECT count(*) FROM observed_uids").fetchone()[0] == 1


def test_unverified_spam_name_needs_consent_for_bulk_move(env):
    acc, box = env
    box.data["Bulk"] = {}
    box.list_folders = lambda: [
        ((rb"\Trash",) if name == "Trash" else (), b"/", name) for name in box.data
    ]
    refs = [source(acc, box) for _ in range(2)]
    ctx = consent()
    ctx.elicit.return_value.action = "decline"
    with pytest.raises(accounts.Problem):
        asyncio.run(server.move_messages(refs, ctx, folder="Bulk"))
    assert len(box.data["INBOX"]) == 2


def test_copy_fallback_restores_only_new_deleted_flags_when_cancelled(env):
    _, box = env
    roles(box)
    box.has_capability = lambda name: name == "UIDPLUS"
    box.copy = MagicMock(return_value=b"copied")
    box.select_folder("INBOX")
    ids = [box.add(), box.add()]
    box.add_flags([ids[0]], [r"\Deleted"])
    seen = []

    def gate(*, expunge=False):
        seen.append(expunge)
        if expunge:
            raise accounts.Problem("cancel")

    with pytest.raises(accounts.Problem):
        removal.move_uids(box, ids, "Trash", before_delete=gate)
    assert seen == [False, False, True]  # COPY, STORE, UID EXPUNGE
    assert box.get_flags(ids) == {1: (rb"\Deleted",), 2: ()}
    assert len(box.data["INBOX"]) == 2


def test_move_checks_current_rights_after_final_selection(env, monkeypatch):
    acc, box = env
    roles(box)
    ref = source(acc, box)
    flags = box.get_flags

    def revoke_before_move(ids):
        if box.writable:
            accounts.save(accounts.Account(acc.email, "read", "rotated"))
        return flags(ids)

    monkeypatch.setattr(box, "get_flags", revoke_before_move)
    with pytest.raises(accounts.Problem):
        asyncio.run(server.move_messages([ref], consent(), role="trash"))
    assert not box.data["Trash"]


def test_unacknowledged_append_cannot_be_sent_before_recovery(env, monkeypatch):
    acc, box = env
    old = server.create_draft(
        acc.email, outbox.Letter(subject="a", text="a", to=["peer@example.net"])
    )
    original = mail.Ref(**old["ref"])
    new = outbox.Letter(subject="b", text="b", to=["other@example.net"])
    append = box.append

    def interrupted(*args, **kwargs):
        append(*args, **kwargs)
        raise OSError("lost ACK")

    monkeypatch.setattr(box, "append", interrupted)
    with pytest.raises(OSError):
        server.update_draft(original, new)
    for uid in box.data["Drafts"]:
        ref = original.model_copy(update={"uid": uid})
        with pytest.raises(accounts.Problem, match="завершена"):
            asyncio.run(server.send_draft(ref, consent()))
    assert not server.list_outbox(acc.email)


def test_stopped_copy_and_preview_server_wiring(env):
    acc, box = env
    roles(box)
    job = enqueue(acc)["job_id"]
    server.cancel_send(acc.email, job)
    assert server.forget_stopped_copy(acc.email, job)["copy_removed"]
    uid = box.add("Trash")
    result = server.cleanup_folder(acc.email, "trash", days=0, preview=True)
    assert result["size_bytes"] == len(box.data["Trash"][uid])
    assert not box.writable
    data = server.prepare_reply(source(acc, box), "hello", reply_all=True)
    assert "cc@org.example" in data["cc"]
