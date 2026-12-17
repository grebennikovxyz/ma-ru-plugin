"""Cross-operation ownership, interrupted undo and read-only label reports."""

from uuid import UUID

import pytest
from conftest import apply_approved_label

from ma_ru import accounts, folders, label_jobs, mail, server


def freeze(account, label="orders"):
    return UUID(server.preview_label(account.email, mail.Filter(), label)["job_id"])


def seed(box, count):
    for uid in range(1, count + 1):
        box.data["INBOX"][uid] = f"Message-ID: <{uid}@example.org>\r\n\r\n".encode()


def test_preview_cannot_disclose_examples_after_block(env, monkeypatch):
    account, box = env
    seed(box, 1)
    fetch = box.fetch

    def fetch_and_block(*args):
        rows = fetch(*args)
        folders.update(account.email, "INBOX", "/", "blocked", None)
        return rows

    monkeypatch.setattr(box, "fetch", fetch_and_block)
    with pytest.raises(accounts.Problem):
        freeze(account)
    with accounts.database() as db:
        assert not db.execute("SELECT 1 FROM label_jobs").fetchone()


@pytest.mark.parametrize("local", [True, False])
@pytest.mark.parametrize("revocation", ["downgrade", "reconnect", "block"])
def test_manual_rechecks_access_after_fetch(env, monkeypatch, local, revocation):
    account, box = env
    if local:
        box.permanent = (rb"\Seen",)
    ref = mail.Ref(
        account=account.email, folder="INBOX", validity=box.validity, uid=box.add()
    )
    fetch = box.fetch

    def revoke(*args):
        rows = fetch(*args)
        if revocation == "block":
            folders.update(account.email, "INBOX", "/", "blocked", None)
        else:
            mode = "read" if revocation == "downgrade" else "organize"
            accounts.save(accounts.Account(account.email, mode, account.password))
        return rows

    monkeypatch.setattr(box, "fetch", revoke)
    with pytest.raises(accounts.Problem):
        server.modify_messages([ref], mail.Changes(add_labels=["orders"]))
    assert not box.flags
    with accounts.database() as db:
        assert not db.execute("SELECT 1 FROM local_tags").fetchone()


def test_revocation_after_store_prevents_second_store(env, monkeypatch):
    account, box = env
    ref = mail.Ref(
        account=account.email, folder="INBOX", validity=box.validity, uid=box.add()
    )
    box.flags[1] = {b"old"}
    add = box.add_flags

    def revoke(*args, **kwargs):
        add(*args, **kwargs)
        folders.update(account.email, "INBOX", "/", "blocked", None)

    monkeypatch.setattr(box, "add_flags", revoke)
    with pytest.raises(accounts.Problem):
        server.modify_messages(
            [ref], mail.Changes(add_labels=["new"], remove_labels=["old"])
        )
    assert box.flags[1] == {b"old", b"new"}


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("label", ["orders", "Заказы"])
def test_older_undo_respects_later_assignment_on_one_uid(env, local, label):
    account, box = env
    if local:
        box.permanent = (rb"\Seen",)
    seed(box, 2)
    ref = mail.Ref(account=account.email, folder="INBOX", validity=box.validity, uid=1)
    older = freeze(account, label)
    apply_approved_label(account.email, older)
    server.modify_messages([ref], mail.Changes(remove_labels=[label]))
    later = freeze(account, label)
    apply_approved_label(account.email, later)
    result = apply_approved_label(account.email, older, undo=True)
    assert result["counts"] == {"changed": 1, "undone": 1}
    refs = server.search_email_ids(account.email, mail.Filter(label=label))["refs"]
    assert [r["uid"] for r in refs] == [1]
    apply_approved_label(account.email, later, undo=True)
    assert server.count_messages(account.email, mail.Filter(label=label))["total"] == 0


@pytest.mark.parametrize("label", ["orders", "Заказы"])
def test_new_bulk_assignment_after_external_removal_wins(env, label):
    account, box = env
    seed(box, 1)
    first = freeze(account, label)
    apply_approved_label(account.email, first)
    box.flags[1].clear()
    second = freeze(account, label)
    apply_approved_label(account.email, second)
    apply_approved_label(account.email, first, undo=True)
    assert server.count_messages(account.email, mail.Filter(label=label))["total"] == 1


@pytest.mark.parametrize("offline_at", ["connect", "fetch"])
def test_undo_stops_pending_before_network(env, monkeypatch, offline_at):
    account, box = env
    seed(box, 101)
    job = freeze(account)
    assert apply_approved_label(account.email, job)["remaining"] == 1

    def offline(*args):
        raise OSError("offline")

    with monkeypatch.context() as patch:
        if offline_at == "connect":
            patch.setattr(server, "mailbox", offline)
        else:
            patch.setattr(box, "get_flags", offline)
        with pytest.raises(OSError):
            apply_approved_label(account.email, job, undo=True)
    stopped = apply_approved_label(account.email, job)
    assert stopped["undo"] and stopped["counts"] == {"added": 100, "cancelled": 1}
    assert 101 not in box.flags
    assert apply_approved_label(account.email, job, undo=True)["remaining"] == 0
    assert not any(box.flags.values())


def test_local_undo_removes_scoped_tag_even_if_temporarily_deleted(env):
    account, box = env
    box.permanent = (rb"\Seen",)
    seed(box, 1)
    job = freeze(account)
    apply_approved_label(account.email, job)
    box.flags[1] = {rb"\Deleted"}
    result = apply_approved_label(account.email, job, undo=True)
    assert result["counts"] == {"undone": 1}
    box.flags[1].clear()
    assert (
        server.count_messages(account.email, mail.Filter(label="orders"))["total"] == 0
    )


def test_report_pages_do_not_advance_job_or_disclose_blocked_folder(env):
    account, box = env
    seed(box, 251)
    job = freeze(account)
    box.data["INBOX"].clear()
    apply_approved_label(account.email, job)
    first = apply_approved_label(account.email, job)
    assert first["remaining"] == 51
    assert first.get("next_after_uid") == 100
    second = label_jobs.status(account, str(job), first["next_after_uid"])
    assert second["remaining"] == 51
    assert second["next_after_uid"] is None
    assert [item["uid"] for item in second["exceptions"]] == list(range(101, 201))
    apply_approved_label(account.email, job)
    page = label_jobs.status(account, str(job), 200)
    assert page["counts"] == {"missing": 251}
    assert [item["uid"] for item in page["exceptions"]] == list(range(201, 252))
    folders.update(account.email, "INBOX", "/", "blocked", None)
    with pytest.raises(accounts.Problem):
        label_jobs.status(account, str(job))


def test_bulk_report_rechecks_access_after_confirmation(env, monkeypatch):
    account, box = env
    seed(box, 1)
    job = freeze(account)
    flags = box.get_flags

    def revoke(ids):
        rows = flags(ids)
        if box.flags:
            folders.update(account.email, "INBOX", "/", "blocked", None)
        return rows

    monkeypatch.setattr(box, "get_flags", revoke)
    with pytest.raises(accounts.Problem):
        apply_approved_label(account.email, job)
    assert box.flags[1] == {b"orders"}


@pytest.mark.parametrize("local", [False, True])
def test_unsent_manual_removal_does_not_disown_a_batch(env, monkeypatch, local):
    account, box = env
    if local:
        box.permanent = (rb"\Seen",)
    seed(box, 1)
    ref = mail.Ref(account=account.email, folder="INBOX", validity=box.validity, uid=1)
    job = freeze(account)
    apply_approved_label(account.email, job)

    def interrupted(*args, **kwargs):
        raise OSError("interrupted before removing orders")

    with monkeypatch.context() as patch:
        patch.setattr(box, "add_flags", interrupted)
        with pytest.raises(OSError):
            server.modify_messages(
                [ref], mail.Changes(read=True, remove_labels=["orders"])
            )
    assert apply_approved_label(account.email, job, undo=True)["counts"] == {"undone": 1}
    assert (
        server.count_messages(account.email, mail.Filter(label="orders"))["total"] == 0
    )
