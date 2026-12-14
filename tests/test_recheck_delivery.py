import asyncio
import json
import time
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from conftest import accept_digest
from test_cleanup_memory import roles
from test_delivery import enqueue, record

from ma_ru import accounts, delivery, folders, mail, outbox, removal, server


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (
            b"[COPYUID 60 1:2 7:8]",
            {"orders": "uid:60:7:Archive", "bills": "uid:60:8:Archive"},
        ),
        (
            b"[COPYUID 60 2,1 7:8]",
            {"orders": "uid:60:8:Archive", "bills": "uid:60:7:Archive"},
        ),
        (b"[COPYUID 60 1:3 7:8]", None),
        (b"[COPYUID 60 1:2 8,8]", None),
        (b"[COPYUID 60 1,3 7:8]", None),
        (b"[COPYUID 60 1:2 9:4294967295]", None),
        (None, None),
    ],
)
def test_local_labels_follow_confirmed_uid_mapping_only(env, reply, expected):
    acc, _ = env
    refs = [
        mail.Ref(account=acc.email, folder="INBOX", validity=50, uid=i) for i in [2, 1]
    ]
    original = {"orders": "uid:50:1:INBOX", "bills": "uid:50:2:INBOX"}
    with accounts.database() as db:
        db.executemany(
            "INSERT INTO local_tags VALUES(?,?,?)",
            [(acc.email, flag, identity) for flag, identity in original.items()],
        )
    removal.record_move(acc.email, "Archive", len(refs), reply, refs)
    with accounts.database() as db:
        mapped = dict(
            db.execute(
                "SELECT flag,identity FROM local_tags WHERE email=?", (acc.email,)
            )
        )
    assert mapped == (expected or original)


@pytest.mark.parametrize("change", ["read", "reconnect", "block"])
def test_smtp_rechecks_rights_after_authentication(env, monkeypatch, change):
    acc, _ = env
    job = enqueue(acc)["job_id"]
    with accounts.database() as db:
        db.execute("UPDATE delivery_jobs SET due=0")
    sent = []

    def send(msg, *, from_addr, to_addrs):
        sent.append(msg)
        return {}

    @contextmanager
    def revoked(_):
        if change == "block":
            folders.update(acc.email, "Archive", "/", "blocked", None)
        else:
            mode = "read" if change == "read" else "send"
            accounts.save(accounts.Account(acc.email, mode, "rotated"))
        yield SimpleNamespace(send_message=send)

    monkeypatch.setattr(outbox, "outgoing", revoked)
    delivery.dispatch(record(job), time.time())
    assert not sent
    assert record(job)["state"] == "failed"
    with accounts.database() as db:
        assert not db.execute("SELECT 1 FROM sends").fetchone()


@pytest.mark.parametrize("mode", ["read", "send"])
def test_cleanup_rechecks_permission_after_search(env, monkeypatch, mode):
    acc, box = env
    roles(box)
    box.add("Trash")
    search = box.search

    def revoked(*args, **kwargs):
        uids = search(*args, **kwargs)
        accounts.save(accounts.Account(acc.email, mode, "rotated"))
        return uids

    monkeypatch.setattr(box, "search", revoked)
    with pytest.raises(accounts.Problem):
        server.cleanup_folder(acc.email, "trash", 0)
    assert not box.flags and box.data["Trash"]


def test_cleanup_preview_excludes_protected_drafts_and_does_not_age_messages(env):
    acc, box = env
    roles(box)
    job = enqueue(acc)["job_id"]
    server.edit_queued_email(acc.email, job, text="protected")
    uid = box.add("Drafts")
    accounts.save(accounts.Account(acc.email, "read", "rotated"))
    summary = removal.cleanup(
        accounts.current(acc.email), "drafts", 0, server.mailbox, preview=True
    )
    assert summary["protected"] == 1 and summary["deleted"] == 0
    assert summary["eligible"] == 1 and summary["size_bytes"] == len(
        box.data["Drafts"][uid]
    )
    assert not box.writable and not box.flags and len(box.data["Drafts"]) == 2
    with accounts.database() as db:
        assert db.execute("SELECT count(*) FROM observed_uids").fetchone()[0] == 1


@pytest.mark.parametrize("change", ["read", "reconnect", "block"])
def test_move_rechecks_after_final_selection(env, monkeypatch, change):
    acc, box = env
    roles(box)
    ref = mail.Ref(account=acc.email, folder="INBOX", validity=50, uid=box.add())
    flags = box.get_flags

    def revoked(ids):
        if box.writable:
            if change == "block":
                folders.update(acc.email, "INBOX", "/", "blocked", None)
            else:
                mode = "read" if change == "read" else "send"
                accounts.save(accounts.Account(acc.email, mode, "rotated"))
        return flags(ids)

    monkeypatch.setattr(box, "get_flags", revoked)
    ctx = SimpleNamespace(elicit=accept_digest)
    with pytest.raises(accounts.Problem):
        asyncio.run(server.move_messages([ref], ctx, role="trash"))
    assert not box.data["Trash"] and box.data["INBOX"]


def test_revision_retains_old_draft_when_access_revoked_after_append(env, monkeypatch):
    acc, box = env
    roles(box)
    old = server.create_draft(acc.email, outbox.Letter(subject="old", text="old"))
    append = box.append

    def revoked(*args, **kwargs):
        result = append(*args, **kwargs)
        accounts.save(accounts.Account(acc.email, "read", "rotated"))
        return result

    monkeypatch.setattr(box, "append", revoked)
    new = outbox.Letter(subject="new", text="new")
    with pytest.raises(accounts.Problem):
        server.update_draft(mail.Ref(**old["ref"]), new)
    assert not box.data["Trash"] and len(box.data["Drafts"]) == 2
    accounts.save(accounts.Account(acc.email, "send", "fresh"))
    saved = server.update_draft(mail.Ref(**old["ref"]), new)
    assert saved["ref"]["uid"] == 2 and len(box.data["Drafts"]) == 1


@pytest.mark.parametrize("legacy", [False, True])
def test_recovery_never_adopts_changed_draft_with_same_message_id(
    env, monkeypatch, legacy
):
    acc, box = env
    roles(box)
    old = server.create_draft(acc.email, outbox.Letter(subject="old", text="old"))
    ref = mail.Ref(**old["ref"])
    new = outbox.Letter(
        subject="Новый счёт",
        text="new",
        to=["owner@example.org"],
        attachments=[outbox.Attachment(name="order.pdf", content_base64="cGRm")],
    )
    append = box.append

    def interrupted(*args, **kwargs):
        append(*args, **kwargs)
        raise OSError("lost APPEND response")

    with monkeypatch.context() as patch:
        patch.setattr(box, "append", interrupted)
        with pytest.raises(OSError):
            server.update_draft(ref, new)
    if legacy:
        # Ma-Ru 0.5 stored the pending revision but no hash of the MIME bytes.
        with accounts.database() as db:
            db.execute("DELETE FROM draft_appends")
    raw = box.data["Drafts"][2]
    box.data["Drafts"][2] = raw.replace(b"owner@example.org", b"other@example.org")
    with pytest.raises(accounts.Problem):
        server.update_draft(ref, new)
    assert not box.data["Trash"] and len(box.data["Drafts"]) == 2
    box.data["Drafts"][2] = raw
    recovered = server.update_draft(ref, new)
    assert recovered["ref"]["uid"] == 2
    assert recovered["to"] == ["owner@example.org"]
    assert list(box.data["Drafts"]) == [2] and len(box.data["Trash"]) == 1


def test_pre_upgrade_queue_edit_requires_same_recipients_after_interruption(
    env, monkeypatch
):
    acc, box = env
    job = enqueue(acc)["job_id"]
    append = box.append

    def interrupted(*args, **kwargs):
        append(*args, **kwargs)
        raise OSError("lost APPEND response")

    with monkeypatch.context() as patch:
        patch.setattr(box, "append", interrupted)
        with pytest.raises(OSError):
            server.edit_queued_email(acc.email, job, text="updated")
    # Ma-Ru 0.5 recorded the envelope in the edit marker.
    marker = json.loads(record(job)["result"])
    marker.update(
        to=["ivan@example.org"], cc=["copy@example.org"], bcc=["hidden@example.org"]
    )
    with accounts.database() as db:
        db.execute("DELETE FROM draft_appends")
        db.execute(
            "UPDATE delivery_jobs SET result=? WHERE id=?", (json.dumps(marker), job)
        )
    raw = box.data["Drafts"][1]
    box.data["Drafts"][1] = raw.replace(b"hidden@example.org", b"other@example.org")
    with pytest.raises(accounts.Problem):
        server.edit_queued_email(acc.email, job, text="updated")
    assert record(job)["state"] == "saving_draft"
    box.data["Drafts"][1] = raw
    saved = server.edit_queued_email(acc.email, job, text="updated")
    assert saved["bcc"] == ["hidden@example.org"]
    assert list(box.data["Drafts"]) == [1]
