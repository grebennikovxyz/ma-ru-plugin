"""Cross-version contracts and shared authorization boundaries."""

import asyncio
import sqlite3
from uuid import UUID

import pytest
from conftest import apply_approved_label
from test_workflows import approve, ref

from ma_ru import accounts, mail, server


def test_reconnect_during_fetch_cannot_seed_contacts_for_next_connection(
    env, monkeypatch
):
    a, box = env
    box.add()
    fetch = box.fetch

    def replaced(*args):
        rows = fetch(*args)
        accounts.save(a)
        return rows

    monkeypatch.setattr(box, "fetch", replaced)
    with pytest.raises(accounts.Problem):
        server.search_messages(a.email, mail.Filter(), "INBOX")
    with accounts.database() as db:
        assert not db.execute("SELECT 1 FROM observed_uids").fetchone()
        assert not db.execute("SELECT 1 FROM contact_evidence").fetchone()


def test_reconnect_during_attachment_fetch_cannot_start_disk_upload(env, monkeypatch):
    a, box = env
    box.add()
    fetch = box.fetch
    uploads = []

    def replaced(*args):
        rows = fetch(*args)
        if "BODY.PEEK[]" in args[1]:
            accounts.save(a)
        return rows

    monkeypatch.setattr(box, "fetch", replaced)
    monkeypatch.setattr(server.routing, "store_files", lambda *args: uploads.append(1))
    with pytest.raises(accounts.Problem):
        server.route_attachments(ref(a), "owner", "/Orders", [], preview=False)
    assert not uploads


def test_ambiguous_trash_role_cannot_be_used_for_purge(env):
    from ma_ru import folders

    _, box = env
    box.list_folders = lambda: [((rb"\Trash", rb"\Sent"), b"/", "Sent")]
    assert folders.verified_role(box, "trash") is None
    assert folders.verified_role(box, "sent") is None


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("simple_first", [False, True])
def test_old_and_multi_folder_plans_cannot_cancel_each_others_labels(
    env, local, simple_first
):
    a, box = env
    if local:
        box.permanent = ()
    box.add()
    simple = UUID(server.preview_label(a.email, mail.Filter(), "Заказы")["job_id"])
    multi = server.preview_bulk_labels(a.email, mail.Filter(), ["Заказы"])["plan_id"]

    def apply(simple_mode, undo=False):
        if simple_mode:
            return apply_approved_label(a.email, simple, undo)
        return asyncio.run(server.apply_bulk_labels(a.email, multi, approve(), undo))

    apply(simple_first)
    server.modify_messages([ref(a)], mail.Changes(remove_labels=["Заказы"]))
    apply(not simple_first)
    apply(simple_first, True)
    assert server.count_messages(a.email, mail.Filter(label="Заказы"))["total"] == 1
    apply(not simple_first, True)
    assert server.count_messages(a.email, mail.Filter(label="Заказы"))["total"] == 0


def test_old_preview_migration_preserves_connection_binding(env):
    a, box = env
    box.add()
    ok, stale = [
        UUID(server.preview_label(a.email, mail.Filter(), "orders")["job_id"])
        for _ in range(2)
    ]
    with sqlite3.connect(accounts.DATA / "mail.sqlite3") as db:
        db.execute("PRAGMA user_version=0")
        db.execute(
            "UPDATE label_jobs SET connection=(SELECT secret FROM accounts) WHERE id=?",
            (str(ok),),
        )
        db.execute(
            "UPDATE label_jobs SET connection=? WHERE id=?", ("0" * 32, str(stale))
        )
    assert apply_approved_label(a.email, ok)["counts"] == {"added": 1}
    with pytest.raises(accounts.Problem):
        apply_approved_label(a.email, stale)


def test_missing_uid_stops_bulk_before_writing(env):
    a, box = env
    box.add()
    box.add()
    key = server.preview_bulk_labels(a.email, mail.Filter(), ["orders"])["plan_id"]
    del box.data["INBOX"][1]
    with pytest.raises(accounts.Problem):
        asyncio.run(server.apply_bulk_labels(a.email, key, approve()))
    assert not box.flags
    assert not server.bulk_label_status(a.email, key)["done"]


def test_external_assignment_during_uid_check_is_not_owned_by_bulk(env, monkeypatch):
    a, box = env
    box.add()
    key = server.preview_bulk_labels(a.email, mail.Filter(), ["orders"])["plan_id"]
    fetch = box.fetch

    def edited(*args):
        result = fetch(*args)
        box.flags[1] = {b"orders"}
        return result

    with monkeypatch.context() as changes:
        changes.setattr(box, "fetch", edited)
        with pytest.raises(accounts.Problem):
            asyncio.run(server.apply_bulk_labels(a.email, key, approve()))
    asyncio.run(server.apply_bulk_labels(a.email, key, approve(), True))
    assert box.flags[1] == {b"orders"}
