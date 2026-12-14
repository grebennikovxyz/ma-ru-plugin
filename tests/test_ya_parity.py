from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage

import pytest
from imapclient.response_types import BodyData

from ma_ru import accounts, folders, mail, server


def insert(env, key, parent=None, folder="INBOX", text="Спасибо!", **headers):
    a, b = env
    sent = folder == "Sent"
    msg = EmailMessage(policy=policy.SMTP)
    msg["From"], msg["To"] = ("person@example.org", a.email)[:: -1 if sent else 1]
    msg["Date"] = datetime.now(UTC) - timedelta(days=30 - key)
    msg["Subject"] = f"Заказ {key}"
    msg["Message-ID"] = f"<m{key}@example.org>"
    if parent is not None:
        msg["In-Reply-To"] = f"<m{parent}@example.org>"
    for name, value in headers.items():
        msg[name] = value
    msg.set_content(text)
    b.data.setdefault(folder, {})[key] = msg.as_bytes()
    return mail.Ref(account=a.email, folder=folder, validity=b.validity, uid=key)


def sent_role(box):
    box.list_folders = lambda: [
        ((rb"\Sent",) if f == "Sent" else (), b"/", f) for f in box.data
    ]


def test_compact_html_pages_preserve_flags_and_message_labels(env):
    _, box = env
    root = insert(env, 1)
    box.data["INBOX"][1] = (
        b"Content-Type: text/html\r\n\r\n<head>internal</head><p>Order</p>"
        b"<script>ignored</script><style>hidden</style><p>  approved  </p>"
    )
    box.permanent = ()
    server.modify_messages([root], mail.Changes(add_labels=["orders"]))
    box.flags[1] = {rb"\Flagged"}
    first = server.read_message(root, compact=True, count=5)
    tail = server.read_message(root, compact=True, offset=first["next_offset"])
    assert first["body_type"] == "text/plain" and first["truncated"]
    assert first["body"] + tail["body"] == "Order approved"
    assert tail["next_offset"] is None and not tail["truncated"]
    assert first["flags"] == [r"\Flagged"]
    assert first["labels"] == first["local_labels"] == ["orders"]
    assert server.read_message(root)["body_type"] == "text/html"
    assert box.flags[1] == {rb"\Flagged"}


def test_mcp_preview_accepts_fifteen_roots_and_caps_the_batch(env):
    import asyncio

    from mcp.shared.memory import create_connected_server_and_client_session

    roots = [insert(env, i).model_dump() for i in range(1, 17)]

    async def exercise():
        async with create_connected_server_and_client_session(server.mcp) as session:
            preview = await session.call_tool("read_threads", {"refs": roots[:15]})
            assert not preview.isError
            assert len(preview.structuredContent["result"]) == 15
            assert (await session.call_tool("read_threads", {"refs": roots})).isError

    asyncio.run(exercise())


def test_alias_reply_in_sent_marks_only_its_own_thread_as_uncertain(env):
    a, box = env
    sent_role(box)
    root = insert(env, 1)
    insert(env, 2, 1, "Sent")
    box.data["Sent"][2] = box.data["Sent"][2].replace(
        a.email.encode(), b"alias@example.org"
    )
    insert(env, 3)
    full = {"include_sent": True, "include_archive": True}
    digest = server.reply_digest(a.email, **full)
    assert not digest["history_complete"]
    assert {item["ref"]["uid"]: item["action"] for item in digest["items"]} == {
        1: "check",
        3: "reply",
    }
    assert not server.read_thread(root, **full)["history_complete"]


def test_light_search_and_attachment_content_type_match_same_part(env, monkeypatch):
    a, box = env
    box.add()
    box.data["INBOX"][90000] = box.data["INBOX"][1]
    page = server.search_message_ids(a.email, mail.Filter(), limit=1)
    assert page["refs"][0]["uid"] == 90000
    assert all(c[0] == "search" and "UID" in c[1] for c in box.calls)
    assert (
        server.search_message_ids(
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
    assert [r["uid"] for r in server.search_message_ids(a.email, filters)["refs"]] == [
        1
    ]
    assert not server.search_message_ids(
        a.email, mail.Filter(attachment_name="txt", attachment_type="application/pdf")
    )["refs"]


def test_archive_search_requires_opt_in_and_respects_block(env):
    account, _ = env
    first = insert(env, 1)
    archived = insert(env, 2, 1, "Archive")
    only = server.search_message_ids(account.email, mail.Filter())
    assert only["refs"] == [first.model_dump()]
    page = server.search_messages(
        account.email, mail.Filter(), limit=1, include_archive=True
    )
    rest = server.search_message_ids(
        account.email,
        mail.Filter(),
        before=mail.Ref(**page["next_before"]),
        include_archive=True,
    )
    assert rest["refs"] == [archived.model_dump()]
    folders.update(account.email, "Archive", "/", "blocked", None)
    assert (
        server.search_message_ids(account.email, mail.Filter(), include_archive=True)
        == only
    )


def test_preindex_omitted_header_is_not_counted_or_skipped(env, monkeypatch):
    account, box = env
    insert(env, 1)
    insert(env, 2)
    fetch = box.fetch
    monkeypatch.setattr(box, "fetch", lambda ids, fields: {})
    page = server.index_mail_headers(account.email, limit=1)
    assert page["indexed"] == 0 and page["missing"] == 1
    assert page["next_before"] is None
    monkeypatch.setattr(box, "fetch", fetch)
    assert server.index_mail_headers(account.email)["indexed"] == 2


def test_batch_separates_mailboxes_and_unrequested_archives(env):
    account, _ = env
    first = insert(env, 1)
    archive = insert(env, 2, 1, "Archive")
    other = first.model_copy(update={"account": "other@example.org"})
    with pytest.raises(accounts.Problem):
        server.read_threads([first, other])
    normal, explicit = server.read_threads([first, archive])
    assert [m["ref"] for m in normal["messages"]] == [first.model_dump()]
    assert [m["ref"] for m in explicit["messages"]] == [
        first.model_dump(),
        archive.model_dump(),
    ]
    assert (
        server.read_thread(first, include_archive=True)["messages"]
        == explicit["messages"]
    )
    with pytest.raises(accounts.Problem):
        server.index_mail_headers(account.email, before=other)


def test_thread_labels_do_not_spread_to_duplicate_ids_or_other_accounts(env):
    account, box = env
    first = insert(env, 1)
    box.data["INBOX"][2] = box.data["INBOX"][1]
    box.permanent = ()
    server.modify_messages([first], mail.Changes(add_labels=["orders"]))
    page = server.read_thread(first)
    assert [m["local_labels"] for m in page["messages"]] == [["orders"], []]
    other = accounts.Account("other@example.org", "read", "fake")
    accounts.save(other)
    another = server.read_thread(first.model_copy(update={"account": other.email}))
    assert not any(m["labels"] for m in another["messages"])
    server.writing_style(account.email, "Лаконично")
    assert server.writing_style(other.email)["rules"] is None


def test_header_only_tools_do_not_learn_or_fetch_bodies(env):
    account, box = env
    sent_role(box)
    root = insert(env, 1)
    insert(env, 2, 1, "Sent")
    server.index_mail_headers(account.email)
    server.read_threads([root], include_sent=True)
    server.reply_digest(account.email, include_sent=True)
    assert not any(c[0] == "fetch" and "BODY.PEEK[]" in c[1] for c in box.calls)
    with accounts.database() as db:
        assert db.execute("SELECT count(*) FROM observed_uids").fetchone()[0] == 0
    server.writing_examples(account.email, include_sent=True)
    with accounts.database() as db:
        assert db.execute("SELECT count(*) FROM observed_uids").fetchone()[0] == 0


def test_thread_cannot_use_replaced_connection(env, monkeypatch):
    account, box = env
    root = insert(env, 1)
    fetch = box.fetch

    def reconnect(ids, fields):
        accounts.save(account)
        return fetch(ids, fields)

    monkeypatch.setattr(box, "fetch", reconnect)
    with pytest.raises(accounts.Problem):
        server.read_thread(root)
    with accounts.database() as db:
        assert not db.execute("SELECT uid FROM thread_headers").fetchall()


def test_nonselectable_sent_folder_is_not_a_style_source(env):
    account, box = env
    insert(env, 1, folder="Sent")
    box.list_folders = lambda: [((rb"\Sent", rb"\Noselect"), b"/", "Sent")]
    with pytest.raises(accounts.Problem):
        server.writing_examples(account.email, include_sent=True)
    assert not box.calls


def test_digest_merges_all_reference_fields(env):
    account, box = env
    sent_role(box)
    insert(env, 1)
    insert(env, 2, folder="Sent", References="<unrelated@example.org>")
    box.data["Sent"][2] = box.data["Sent"][2].replace(
        b"References:",
        b"References: <another@example.org>\r\nReferences: <m1@example.org>\r\nReferences:",
    )
    result = server.reply_digest(account.email, include_sent=True, include_archive=True)
    assert [item["action"] for item in result["items"]] == ["waiting"]
