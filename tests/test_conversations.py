from datetime import UTC, datetime, timedelta
from email import policy
from email.message import EmailMessage

import pytest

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


def test_scope_transitive_sent_and_block(env):
    a, b = env
    sent_role(b)
    first = insert(env, 1)
    sent = insert(env, 2, 1, "Sent")
    last = insert(env, 3, 2)
    partial = server.read_thread(first)
    assert "Sent" in partial["excluded_folders"] and not partial["history_complete"]
    assert len(partial["messages"]) == 1
    full = server.read_threads([first, sent], include_sent=True, include_archive=True)
    for page in full:
        assert [m["ref"]["uid"] for m in page["messages"]] == [1, 2, 3]
        assert page["history_complete"] and page["index_complete"]
        assert page["last_incoming"]["ref"] == last.model_dump()
        assert page["last_sent"]["ref"] == sent.model_dump()
    folders.update(a.email, "Sent", "/", "blocked", None)
    blocked = server.read_thread(first, include_sent=True)
    assert not blocked["history_complete"] and "Sent" in blocked["excluded_folders"]
    assert len(blocked["messages"]) == 1
    with pytest.raises(accounts.Problem):
        server.read_threads([first, sent], include_sent=True)


def test_thread_pages_complete_and_stale_cursor(env, monkeypatch):
    _, b = env
    monkeypatch.setattr(mail, "THREAD_BATCH", 70)
    first = insert(env, 1)
    for i in range(2, 251):
        insert(env, i, i - 1, "INBOX" if i % 2 else "Orders")
    page = server.read_thread(first, limit=100)
    assert not page["index_complete"]
    for _ in range(3):
        if page["index_complete"]:
            break
        assert page["remaining_headers"] and page["next_after"] is None
        page = server.read_thread(first, limit=100)
    assert page["index_complete"]
    fetch = b.fetch
    fetched = []

    def trace(ids, items):
        if "FLAGS" in items:
            fetched.extend(ids)
        return fetch(ids, items)

    monkeypatch.setattr(b, "fetch", trace)
    found = []
    for _ in range(3):
        found.extend(m["ref"]["uid"] for m in page["messages"])
        if page["next_after"] is None:
            break
        cursor = mail.Ref(**page["next_after"])
        page = server.read_thread(first, limit=100, after=cursor)
    assert found == list(range(1, 251))
    assert len(fetched) <= 154
    assert not page["truncated"]
    with pytest.raises(accounts.Problem):
        server.read_thread(first, after=cursor.model_copy(update={"validity": 51}))


def test_index_progress_can_continue_without_rescanning_new_mail(env):
    a, b = env
    root = insert(env, 1)
    for i in range(2, 6):
        insert(env, i, i - 1)
    page = server.index_mail_headers(a.email, limit=3)
    assert page["examined"] == 3 and page["indexed"] == 3
    cursor = mail.Ref(**page["next_before"])
    b.calls.clear()
    rest = server.index_mail_headers(a.email, limit=3, before=cursor)
    assert rest["examined"] == 2 and rest["next_before"] is None
    assert b.calls[0][1][-1] == "1:2"
    assert server.read_thread(root)["index_complete"]
    b.validity += 1
    with pytest.raises(accounts.Problem):
        server.index_mail_headers(a.email, before=cursor)


def test_follow_up_uses_last_direction_not_seen(env):
    a, b = env
    sent_role(b)
    insert(env, 1)
    insert(env, 2, 1, "Sent")
    insert(env, 3, 2)
    insert(env, 4, folder="Sent")
    insert(env, 5, **{"List-Id": "<news.example.org>"})
    b.flags[3] = {rb"\Seen"}
    result = server.reply_digest(
        a.email, include_sent=True, include_archive=True, days=60
    )
    assert {i["ref"]["uid"]: i["action"] for i in result["items"]} == {
        3: "reply",
        4: "waiting",
    }
    assert result["history_complete"]
    no_sent = server.reply_digest(a.email, days=60)
    assert not no_sent["history_complete"] and all(
        i["action"] == "check" for i in no_sent["items"]
    )


def test_digest_exclusions_and_revoked_sent_rights(env, monkeypatch):
    a, b = env
    sent_role(b)
    insert(env, 1)
    insert(env, 2, 1, "Sent")
    insert(env, 3, 2, "Archive")
    partial = server.reply_digest(a.email, include_sent=True)
    assert partial["scope_complete"] and not partial["history_complete"]
    assert (
        "Archive" in partial["excluded_folders"]
        and partial["items"][0]["action"] == "check"
    )
    full = server.reply_digest(a.email, include_sent=True, include_archive=True)
    assert full["items"][0]["action"] == "reply" and full["items"][0]["ref"]["uid"] == 3
    fetch = b.fetch

    def blocked(ids, items):
        if b.selected == "Sent":
            folders.update(a.email, "Sent", "/", "blocked", None)
        return fetch(ids, items)

    monkeypatch.setattr(b, "fetch", blocked)
    with pytest.raises(accounts.Problem):
        server.reply_digest(a.email, include_sent=True)


def test_conflicting_sent_role_never_yields_style_examples(env):
    a, b = env
    insert(env, 1, folder="Sent")
    b.list_folders = lambda: [
        ((rb"\Sent", rb"\Trash") if f == "Sent" else (), b"/", f) for f in b.data
    ]
    with pytest.raises(accounts.Problem):
        server.writing_examples(a.email, include_sent=True)
    assert not b.calls


def test_attachment_late_block_discards_bytes(env, monkeypatch):
    a, b = env
    ref = mail.Ref(account=a.email, folder="INBOX", validity=b.validity, uid=b.add())
    server.read_attachment(ref, 1, count=2)
    get = b.get_flags

    def block(ids):
        folders.update(a.email, "INBOX", "/", "blocked", None)
        return get(ids)

    monkeypatch.setattr(b, "get_flags", block)
    with pytest.raises(accounts.Problem):
        server.read_attachment(ref, 1, offset=2, count=2)


def test_style_needs_consent_and_removes_quotes_automatic_mail_and_signatures(env):
    a, b = env
    sent_role(b)
    insert(env, 1, folder="Sent", text="Хорошо.\n-- \nСекрет подписи\n> Цитата")
    insert(env, 2, folder="Sent", text="Понял.\nВчера адресат написал:\nТекст цитаты")
    insert(env, 3, folder="Sent", **{"Auto-Submitted": "auto-replied"})
    insert(env, 4, folder="Sent", text="----- Forwarded message -----\nСекрет")
    with pytest.raises(accounts.Problem):
        server.writing_examples(a.email)
    assert not b.calls
    result = server.writing_examples(a.email, include_sent=True)
    assert {m["text"] for m in result["examples"]} == {"Хорошо.", "Понял."}
    assert not b.flags
    folders.update(a.email, "Sent", "/", "blocked", None)
    with pytest.raises(accounts.Problem):
        server.writing_examples(a.email, include_sent=True)


def test_style_rules_are_local_editable_and_deleted_with_account(env):
    a, b = env
    assert server.writing_style(a.email)["rules"] is None
    server.writing_style(a.email, "  Коротко.  ")
    assert server.writing_style(a.email)["rules"] == "Коротко."
    assert server.writing_style(a.email, "")["rules"] is None
    server.writing_style(a.email, "Вежливо.")
    accounts.forget(a.email)
    accounts.save(a)
    assert server.writing_style(a.email)["rules"] is None
    assert not b.calls
