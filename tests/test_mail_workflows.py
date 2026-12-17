import base64
import hashlib
from contextlib import contextmanager
from email import policy
from email.message import EmailMessage
from uuid import UUID

import pytest
from conftest import apply_approved_label
from imapclient.response_types import BodyData

from ma_ru import accounts, folders, mail, server


@pytest.mark.parametrize("operation", ["preview", "manual", "download", "thread"])
def test_reconnected_profile_cannot_use_opening_imap_session(
    env, monkeypatch, operation
):
    account, box = env
    ref = mail.Ref(
        account=account.email, folder="INBOX", validity=box.validity, uid=box.add()
    )

    @contextmanager
    def reconnect(_):
        accounts.save(account)
        yield box

    monkeypatch.setattr(server, "mailbox", reconnect)
    with pytest.raises(accounts.Problem):
        if operation == "preview":
            server.preview_label(account.email, mail.Filter(), "orders")
        elif operation == "manual":
            server.modify_messages([ref], mail.Changes(add_labels=["orders"]))
        elif operation == "download":
            server.read_attachment(ref, 1)
        else:
            server.read_thread(ref)
    assert not box.flags


def test_light_search_and_attachment_content_type_match_same_part(env, monkeypatch):
    a, box = env
    box.add()
    box.data["INBOX"][90000] = box.data["INBOX"][1]
    page = server.search_email_ids(a.email, mail.Filter(), limit=1)
    assert page["refs"][0]["uid"] == 90000 and page["count"] == 1
    assert all(c[0] == "search" and "UID" in c[1] for c in box.calls)
    assert (
        server.search_email_ids(
            a.email, mail.Filter(), before=mail.Ref(**page["next_before"])
        )["refs"][0]["uid"]
        == 1
    )

    def structure(ids, items):
        assert items == ["BODYSTRUCTURE"]
        pdf = (
            b"APPLICATION",
            b"PDF",
            None,
            None,
            None,
            b"BASE64",
            10,
            None,
            (b"ATTACHMENT", (b"FILENAME*", b"utf-8''%D0%A1%D1%87%D1%91%D1%82.pdf")),
        )
        text = (b"TEXT", b"PLAIN", (b"NAME", b"readme.txt"), None, None, b"7BIT", 5, 1)
        return {
            i: {
                b"BODYSTRUCTURE": BodyData.create(
                    (text, pdf, b"MIXED") if i == 1 else text
                )
            }
            for i in ids
        }

    monkeypatch.setattr(box, "fetch", structure)
    filters = mail.Filter(attachment_name="счёт", attachment_type="application/pdf")
    assert [r["uid"] for r in server.search_email_ids(a.email, filters)["refs"]] == [1]
    assert not server.search_email_ids(
        a.email, mail.Filter(attachment_name="txt", attachment_type="application/pdf")
    )["refs"]


def test_attachment_pages_check_access_but_only_download_once(env):
    a, box = env
    ref = mail.Ref(
        account=a.email, folder="INBOX", validity=box.validity, uid=box.add()
    )
    chunks = [server.read_attachment(ref, 1, i, 2) for i in range(0, 7, 2)]
    assert b"".join(base64.b64decode(c["base64"]) for c in chunks) == b"fixture"
    assert len([c for c in box.calls if c[0] == "fetch" and "BODY.PEEK[]" in c[1]]) == 1
    server.read_attachment(ref, 1, 0, 2)
    box.validity += 1
    with pytest.raises(accounts.Problem):
        server.read_attachment(ref, 1, 2, 2)
    box.validity -= 1
    del box.data["INBOX"][1]
    with pytest.raises(accounts.Problem):
        server.read_attachment(ref, 1, 2, 2)


def test_megabyte_hash_and_network_cost(env):
    a, box = env
    data = bytes(range(256)) * 4096
    msg = EmailMessage(policy=policy.SMTP)
    msg.set_content("hello")
    msg.add_attachment(
        data, maintype="application", subtype="octet-stream", filename="data.bin"
    )
    box.data["INBOX"][1] = msg.as_bytes()
    ref = mail.Ref(account=a.email, folder="INBOX", validity=box.validity, uid=1)
    digest = hashlib.sha256()
    for offset in range(0, len(data), 65536):
        chunk = server.read_attachment(ref, 1, offset)
        digest.update(base64.b64decode(chunk["base64"]))
    assert digest.digest() == hashlib.sha256(data).digest()
    assert len([c for c in box.calls if c[0] == "fetch" and "BODY.PEEK[]" in c[1]]) == 1


def test_bulk_lost_reply_and_undo_do_not_remove_unknown_flags(env, monkeypatch):
    a, b = env
    b.add()
    job = UUID(server.preview_label(a.email, mail.Filter(), "orders")["job_id"])
    write = b.add_flags

    def ambiguous(ids, flags, silent):
        write(ids, flags, silent)
        raise OSError("response lost")

    monkeypatch.setattr(b, "add_flags", ambiguous)
    with pytest.raises(OSError):
        apply_approved_label(a.email, job)
    assert apply_approved_label(a.email, job)["counts"] == {"uncertain": 1}
    assert apply_approved_label(a.email, job, undo=True)["counts"] == {"uncertain": 1}
    assert b.flags[1] == {b"orders"}


def test_manual_label_replacement_wins_over_bulk_undo(env):
    a, b = env
    ref = mail.Ref(account=a.email, folder="INBOX", validity=b.validity, uid=b.add())
    job = UUID(server.preview_label(a.email, mail.Filter(), "orders")["job_id"])
    apply_approved_label(a.email, job)
    server.modify_messages([ref], mail.Changes(remove_labels=["orders"]))
    server.modify_messages([ref], mail.Changes(add_labels=["orders"]))
    apply_approved_label(a.email, job, undo=True)
    assert b"orders" in b.flags[1]


def test_html_compact_page_and_connected_senders(env):
    a, box = env
    box.data["INBOX"][1] = (
        b"Content-Type: text/html\r\n\r\n<head>ads</head><p>Hello</p><script>hide</script><p>friend</p>"
    )
    ref = mail.Ref(account=a.email, folder="INBOX", validity=box.validity, uid=1)
    first = server.read_message(ref, compact=True, count=5)
    assert first["body"] == "Hello" and first["truncated"]
    rest = server.read_message(ref, compact=True, offset=first["next_offset"])
    assert rest["body"].strip() == "friend" and not rest["truncated"]
    assert server.list_sending_addresses() == [
        {"email": a.email, "mode": "send", "can_send": True}
    ]


@pytest.mark.parametrize("local", [False, True])
def test_frozen_bulk_1000_resume_retry_and_undo(env, local):
    a, box = env
    if local:
        box.permanent = (rb"\Seen",)
    for i in range(1, 1001):
        box.data["INBOX"][i] = f"Message-ID: <{i}@example.org>\r\n\r\n".encode()
    ref = mail.Ref(account=a.email, folder="INBOX", validity=box.validity, uid=7)
    server.modify_messages([ref], mail.Changes(add_labels=["orders"]))
    p = server.preview_label(a.email, mail.Filter(), "orders")
    assert p["total"] == 1000 and len(p["examples"]) <= 5
    job = UUID(p["job_id"])
    box.add()
    del box.data["INBOX"][9]
    result = apply_approved_label(a.email, job)
    assert result["remaining"] == 900
    for _ in range(10):
        result = apply_approved_label(a.email, job)
    assert result["counts"] == {"added": 998, "existing": 1, "missing": 1}
    assert result["exceptions"][0]["uid"] == 9
    assert not box.flags.get(1001)
    for _ in range(11):
        result = apply_approved_label(a.email, job, undo=True)
    assert result["counts"]["undone"] == 998
    assert server.count_messages(a.email, mail.Filter(label="orders"))["total"] == 1
    assert not apply_approved_label(a.email, job)["remaining"]
    with accounts.database() as db:
        assert db.execute("SELECT COUNT(*) FROM local_tags").fetchone()[0] == int(local)


def test_preview_rejects_changed_access_or_folder_and_exposes_color(env):
    a, box = env
    box.add()
    job = UUID(server.preview_label(a.email, mail.Filter(), "Заказы")["job_id"])
    server.set_label_color(a.email, "Заказы", "#aabbcc")
    assert server.list_labels(a.email)["local_colors"]["Заказы"] == "#AABBCC"
    box.validity += 1
    with pytest.raises(accounts.Problem):
        apply_approved_label(a.email, job)
    box.validity -= 1
    folders.update(a.email, "INBOX", "/", "blocked", None)
    with pytest.raises(accounts.Problem):
        apply_approved_label(a.email, job)
    folders.update(a.email, "INBOX", "/", "inherit", "blocked")
    accounts.save(accounts.Account(a.email, "read", a.password))
    with pytest.raises(accounts.Problem):
        apply_approved_label(a.email, job)
    assert not box.flags
