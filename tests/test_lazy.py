import asyncio
import json
import threading
from contextlib import nullcontext
from datetime import UTC, datetime
from email import policy
from email.message import EmailMessage

import pytest
from conftest import Box

from ma_ru import lazy_codex as codex
from ma_ru import lazy_mail as lm
from ma_ru import lazy_store as store
from ma_ru import lazy_worker as worker

NOW = datetime.now(UTC)
OLD = NOW.replace(year=NOW.year - 10, day=1)


class Inbox(Box):
    def __init__(self):
        super().__init__()
        self.data.update({"Sent": {}, lm.REVIEW: {}})
        self.dates = {}
        self.seen_bodies = []
        self.moves = []

    def message(
        self,
        uid,
        *,
        folder="INBOX",
        sender="shop@example.org",
        to="qa@example.org",
        subject="Offers",
        body="Our seasonal catalogue",
        refs=None,
        flag=None,
        when=OLD,
    ):
        msg = EmailMessage(policy=policy.SMTP)
        for key, value in {
            "From": sender,
            "To": to,
            "Subject": subject,
            "Message-ID": f"<{folder}-{uid}@fixture.org>",
            "List-ID": "weekly.fixture.org",
        }.items():
            msg[key] = value
        if refs:
            msg["References"] = refs
        msg.set_content(body)
        self.data[folder][uid] = msg.as_bytes()
        self.dates[folder, uid] = when
        if flag:
            self.flags[uid] = {flag}

    def find_special_folder(self, flag):
        return "Sent" if flag == rb"\Sent" else super().find_special_folder(flag)

    def list_folders(self):
        roles = {"Sent": rb"\Sent", "Trash": rb"\Trash"}
        return [
            ((roles[name],) if name in roles else (), b"/", name) for name in self.data
        ]

    def folder_exists(self, name):
        return name in self.data

    def folder_status(self, name, fields):
        return {
            b"UIDNEXT": max(self.data[name], default=0) + 1,
            b"UIDVALIDITY": self.validity,
        }

    def fetch(self, ids, items):
        if "BODY.PEEK[]" in items:
            self.seen_bodies.extend(ids)
        rows = super().fetch(ids, items)
        for uid, r in rows.items():
            r[b"INTERNALDATE"] = self.dates.get((self.selected, uid), OLD)
        return rows

    def move(self, ids, dest):
        self.moves.extend((self.selected, uid, dest) for uid in ids)
        super().move(ids, dest)


@pytest.fixture
def inbox(env, monkeypatch):
    acc, _ = env
    box = Inbox()
    monkeypatch.setattr(worker, "mailbox", lambda _: nullcontext(box))
    # A real connection has its own selected folder. These synchronous fixture sessions
    # must not interleave SELECT/FETCH from separate worker threads.
    guard = threading.RLock()
    from contextlib import contextmanager

    @contextmanager
    def connection(_):
        with guard:
            yield box

    monkeypatch.setattr(worker, "mailbox", connection)
    rules = store.Rules(
        sent=True, approved=["shop@example.org"], protected=["friend@example.org"]
    )
    store.save(acc.email, rules)
    return acc, box, rules


def test_personal_invoice_advert_and_digest(inbox):
    acc, box, rules = inbox
    box.message(1, sender="friend@example.org")
    box.message(2)
    box.message(3, body="Ваш счёт на оплату доступен")
    box.message(4, sender="colleague@example.org")
    box.message(
        5,
        folder="Sent",
        sender=acc.email,
        to="colleague@example.org",
        refs="<INBOX-4@fixture.org>",
    )
    box.message(6, when=NOW)
    box.message(7, flag=b"\\Flagged")
    classified = []

    async def classify(items):
        classified.extend(item.mid for item in items)
        return {
            "decisions": [
                {
                    "id": items[i].id,
                    "kind": "advertisement",
                    "reason": "Только каталог скидок",
                }
                for i in range(len(items))
            ]
        }

    r = asyncio.run(worker.run({acc.email: rules}, classify))
    assert classified == ["<INBOX-2@fixture.org>"]
    assert set(box.moves) == {("INBOX", 2, "Trash"), ("INBOX", 3, lm.REVIEW)}
    assert set(box.seen_bodies) == {2, 3}
    assert r["claimed"] >= 4
    report = worker.digest(acc.email, r["run"])
    assert report["attention"][0]["original_uid"] == 3
    assert report["counts"]["trash"] == report["counts"]["review"] == 1
    assert "qa@example.org" in store.skill_path(acc.email).read_text("utf-8")


def test_all_three_cancel_and_resume_without_second_move(inbox):
    acc, box, rules = inbox
    for uid in [1, 2, 3]:
        box.message(uid)

    async def scenario():
        allowed = True
        started = set()
        cancelled = set()

        async def classify(items):
            nonlocal allowed
            started.add(items[0].mid)
            if len(started) == 3:
                allowed = False
            try:
                await asyncio.sleep(10)
            finally:
                cancelled.add(items[0].mid)

        report = await asyncio.wait_for(
            worker.run({acc.email: rules}, classify, guard=lambda: allowed), 4
        )
        assert "Пауза" in report["reason"]
        assert len(started) == len(cancelled) == 3
        assert not box.moves

        async def approve(items):
            return {
                "decisions": [
                    {"id": items[i].id, "kind": "advertisement", "reason": "Каталог"}
                    for i in range(len(items))
                ]
            }

        await worker.run({acc.email: rules}, approve)
        await worker.run({acc.email: rules}, approve)
        assert len(box.moves) == 3

    asyncio.run(scenario())


def test_digest_pages_are_bounded_and_do_not_leak_blocked_folders(inbox):
    acc, _, _ = inbox
    run = store.start_run([acc.email])
    with store.db() as db:
        db.executemany(
            "INSERT INTO lazy_results VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                (
                    run,
                    acc.email,
                    "Private" if uid == 1 else "INBOX",
                    5,
                    uid,
                    uid,
                    "review",
                    str(uid),
                    "Отправитель требует согласования" if uid < 30 else "Счёт",
                    lm.REVIEW,
                )
                for uid in range(1, 31)
            ),
        )
    first = store.digest(acc.email, {"INBOX", lm.REVIEW}, run, 0, 20)
    assert first["counts"] == {"review": 29}
    assert len(first["attention"]) == 20 and first["next_offset"] == 20
    assert first["attention"][0]["subject"] == "30"
    second = store.digest(
        acc.email, {"INBOX", lm.REVIEW}, run, first["next_offset"], 20
    )
    assert len(second["attention"]) == 9 and second["next_offset"] is None


def test_dormant_contacts_rank_two_way_and_latest(inbox):
    acc, box, rules = inbox
    for uid, peer in [
        (1, "first@example.org"),
        (2, "first@example.org"),
        (3, "second@example.org"),
        (4, "recent@example.org"),
        (5, "only-news@example.org"),
    ]:
        box.message(uid, sender=peer)
    for uid, peer in [
        (10, "first@example.org"),
        (11, "second@example.org"),
        (12, "recent@example.org"),
    ]:
        box.message(
            uid,
            folder="Sent",
            sender=acc.email,
            to=peer,
            when=NOW if uid == 12 else OLD,
        )
    old, examples = lm.discover(box, acc, rules)
    assert [k for k, v in old] == ["first@example.org", "second@example.org"]
    assert dict(examples)["first@example.org"][0] == 2
    assert not box.seen_bodies


def test_ambiguous_move_reconciles_without_resending(inbox, monkeypatch):
    acc, box, rules = inbox
    box.message(10, sender="unapproved@example.org")
    move = box.move

    def lost_response(uids, dest):
        move(uids, dest)
        raise OSError("simulated lost response")

    monkeypatch.setattr(box, "move", lost_response)

    async def no_model(_):
        pytest.fail("unapproved sender went to the model")

    with pytest.raises(OSError):
        asyncio.run(worker.run({acc.email: rules}, no_model))
    with store.db() as con:
        row = con.execute("SELECT run,state FROM lazy_queue").fetchone()
        assert row["state"] == "moving_review"
    asyncio.run(worker.run({acc.email: rules}, no_model))
    assert len(box.moves) == 1
    assert worker.digest(acc.email, row["run"])["counts"] == {"review": 1}


def test_recheck_flags_after_classification_and_budget(inbox):
    acc, box, rules = inbox
    box.message(1)
    called = 0

    async def star_while_classifying(items):
        nonlocal called
        called += 1
        box.flags[1] = {rb"\Flagged"}
        return {
            "decisions": [
                {"id": items[0].id, "kind": "advertisement", "reason": "Sale"}
            ]
        }

    result = asyncio.run(
        worker.run({acc.email: rules}, star_while_classifying, token_budget=512)
    )
    assert "бюджет" in result["reason"]
    assert called == 0 and not box.moves
    asyncio.run(
        worker.run({acc.email: rules}, star_while_classifying, token_budget=5000)
    )
    assert called == 1 and not box.moves


def test_batched_decisions_reject_missing_or_duplicate_ids():
    ad = {"id": 1, "kind": "advertisement", "reason": "Каталог"}
    info = {"id": 0, "kind": "important", "reason": "Доставка"}
    assert [x[0] for x in codex.verdicts({"decisions": [ad, info]}, [0, 1])] == [
        "review",
        "trash",
    ]
    assert all(
        x[0] == "review" for x in codex.verdicts({"decisions": [ad, ad]}, [0, 1])
    )
    assert all(x[0] == "review" for x in codex.verdicts({"decisions": [ad]}, [0, 1]))


def test_absolute_window_survives_restart_and_week_limit():
    now = 1800000000
    short = {"windowDurationMins": 300, "usedPercent": 60, "resetsAt": now + 1800}
    week = {"windowDurationMins": 10080, "usedPercent": 32, "resetsAt": now + 86400}
    data = {"accountId": "owner", "rateLimits": {"primary": short, "secondary": week}}
    assert codex.capacity(data, 1, now) == 3
    short["usedPercent"] = 94
    assert codex.capacity(json.loads(json.dumps(data)), 1, now + 50) == 1
    short["usedPercent"] = 96
    assert codex.capacity(data, 1, now) == 0
    short["usedPercent"] = 60
    week["usedPercent"] = 33
    assert codex.capacity(data, 1, now) == 0
    assert codex.capacity(data, 1, short["resetsAt"] + 1) == 0
    assert codex.capacity({"rateLimits": data["rateLimits"]}, 1, now) == 0


def test_unknown_history_and_oldest_order(inbox):
    acc, box, rules = inbox
    box.message(9, when=OLD)
    box.message(1, when=OLD.replace(year=OLD.year + 1))
    rules.sent = False
    rows = worker.preview(acc.email, rules, 2)
    assert [x["ref"]["uid"] for x in rows] == [9, 1]
    assert all(x["decision"] == "keep" for x in rows)
    assert not box.seen_bodies and not box.moves


def test_activity_requires_observed_anchor_and_quiet_period(monkeypatch):
    proxy = codex.Proxy()
    state = {"type": "idle"}

    async def pages(_):
        return ["real"]

    async def rpc(method, params):
        if method == "thread/read":
            return {"thread": {"status": state, "updatedAt": 1}}
        return {}

    monkeypatch.setattr(proxy, "pages", pages)
    monkeypatch.setattr(proxy, "rpc", rpc)
    monkeypatch.setattr(codex, "capacity", lambda *args: 3)

    async def scenario():
        await proxy.sample({"unknown"}, 1)
        assert not proxy.allowed()
        await proxy.sample({"real"}, 1)
        assert not proxy.allowed()
        proxy.last_activity -= 901
        await proxy.sample({"real"}, 1)
        assert proxy.allowed()
        state["type"] = "active"
        await proxy.sample({"real"}, 1)
        assert not proxy.allowed()

    asyncio.run(scenario())


def test_approval_rechecks_star_and_binds_page_after_click(inbox):
    from types import SimpleNamespace

    acc, box, rules = inbox
    rules.confirm_trash = True
    store.save(acc.email, rules)
    box.message(1)
    box.message(2)

    async def advertisement(items):
        return {
            "decisions": [
                {"id": items[i].id, "kind": "advertisement", "reason": "Sale"}
                for i in range(len(items))
            ]
        }

    run = asyncio.run(worker.run({acc.email: rules}, advertisement))["run"]
    assert not box.moves

    async def click(prompt, schema):
        assert (
            acc.email in prompt and "Offers" in prompt and "shop@example.org" in prompt
        )
        box.flags[1] = {rb"\Flagged"}
        box.message(3)
        return SimpleNamespace(
            action="accept", data=schema(confirmation=prompt.splitlines()[-1])
        )

    async def decline(prompt, schema):
        return SimpleNamespace(action="decline", data=None)

    with pytest.raises(worker.Problem, match="Письма сохранены"):
        asyncio.run(
            worker.confirm_trash(acc.email, run, 100, SimpleNamespace(elicit=decline))
        )
    assert not box.moves
    result = asyncio.run(
        worker.confirm_trash(acc.email, run, 100, SimpleNamespace(elicit=click))
    )
    assert result["moved"] == 1 and box.moves == [("INBOX", 2, "Trash")]
    assert (
        asyncio.run(
            worker.confirm_trash(acc.email, run, 100, SimpleNamespace(elicit=click))
        )["moved"]
        == 0
    )


@pytest.mark.parametrize("changed", ["connection", "run"])
def test_approval_cannot_outlive_its_connection_or_queue_entry(inbox, changed):
    from types import SimpleNamespace

    acc, box, rules = inbox
    rules.confirm_trash = True
    store.save(acc.email, rules)
    box.message(1)

    async def advertisement(items):
        return {
            "decisions": [
                {"id": items[0].id, "kind": "advertisement", "reason": "Sale"}
            ]
        }

    run = asyncio.run(worker.run({acc.email: rules}, advertisement))["run"]

    async def click(prompt, schema):
        if changed == "connection":
            worker.accounts.save(acc)
        else:
            with store.db() as db:
                db.execute("UPDATE lazy_queue SET run='other' WHERE run=?", (run,))
        return SimpleNamespace(
            action="accept", data=schema(confirmation=prompt.splitlines()[-1])
        )

    ctx = SimpleNamespace(elicit=click)
    if changed == "connection":
        with pytest.raises(worker.Problem, match="Подключение"):
            asyncio.run(worker.confirm_trash(acc.email, run, 100, ctx))
    else:
        assert not asyncio.run(worker.confirm_trash(acc.email, run, 100, ctx))["moved"]
    assert not box.moves


def test_manual_mcp_sampling_proposes_instead_of_moving(inbox):
    from types import SimpleNamespace

    from ma_ru import server

    acc, box, rules = inbox
    rules.confirm_trash = True
    store.save(acc.email, rules)
    box.message(1)

    async def respond(messages, **options):
        assert options["include_context"] == "none"
        return SimpleNamespace(
            content=SimpleNamespace(
                text=json.dumps(
                    {
                        "decisions": [
                            {
                                "id": json.loads(
                                    messages[0].content.text.splitlines()[-1]
                                )[0]["id"],
                                "kind": "advertisement",
                                "reason": "Sale",
                            }
                        ]
                    }
                )
            )
        )

    session = SimpleNamespace(
        check_client_capability=lambda _: True, create_message=respond
    )
    result = asyncio.run(
        server.lazy_run(acc.email, 1, 12000, SimpleNamespace(session=session))
    )
    assert worker.digest(acc.email, result["run"])["counts"] == {"awaiting_trash": 1}
    assert not box.moves


def test_v030_policy_keeps_automatic_action_and_existing_work_identity():
    from hashlib import sha256

    old = '{"folders":["INBOX"],"protected":[],"approved":["ads@example.org"],"review":[],"sent":true,"weekly":1.0,"anchor":"","endpoint":""}'
    rules = store.Rules.model_validate_json(old)
    assert not rules.confirm_trash
    assert rules.revision == sha256(old.encode()).hexdigest()
    rules.confirm_trash = True
    assert rules.revision != sha256(old.encode()).hexdigest()


async def advertising(items):
    return {
        "decisions": [
            {"id": items[i].id, "kind": "advertisement", "reason": "Sale"}
            for i in range(len(items))
        ]
    }


@pytest.mark.parametrize("change", ["flag", "answer", "sent", "blocked", "late_flag"])
def test_protected_while_building_batch_never_reaches_model(inbox, monkeypatch, change):
    from ma_ru import folders

    acc, box, rules = inbox
    box.message(1, body="Sensitive")
    box.message(2)
    fetch = box.fetch
    checks = 0

    def change_before_batch_ready(ids, items):
        nonlocal checks
        if change == "late_flag" and lm.HEADERS in items and 2 in ids:
            checks += 1
            if checks == 2:
                box.flags[1] = {rb"\Flagged"}
        elif change != "late_flag" and "BODY.PEEK[]" in items and 2 in ids:
            if change == "sent":
                box.message(
                    20,
                    folder="Sent",
                    sender=acc.email,
                    to="other@example.org",
                    refs="<INBOX-1@fixture.org>",
                )
            elif change == "blocked":
                with store.policy_lock():
                    folders.update(acc.email, "INBOX", "/", "blocked", None)
            else:
                box.flags[1] = {rb"\Flagged" if change == "flag" else rb"\Answered"}
        return fetch(ids, items)

    monkeypatch.setattr(box, "fetch", change_before_batch_ready)
    classified = []

    async def classify(items):
        classified.extend(i.mid for i in items)
        return await advertising(items)

    asyncio.run(worker.run({acc.email: rules}, classify, width=lambda: 1))
    assert classified == ([] if change == "blocked" else ["<INBOX-2@fixture.org>"])
    assert box.moves == ([] if change == "blocked" else [("INBOX", 2, "Trash")])


@pytest.mark.parametrize("role_count", [0, 2])
def test_unverified_sent_keeps_mail_private(inbox, monkeypatch, role_count):
    acc, box, rules = inbox
    box.message(1)
    box.data["OtherSent"] = {}
    box.message(20, folder="OtherSent", sender=acc.email, to="shop@example.org")
    listed = box.list_folders()
    monkeypatch.setattr(
        box,
        "list_folders",
        lambda: [
            (
                ((rb"\Sent",) if role_count else ())
                if name in {"Sent", "OtherSent"}
                else roles,
                delim,
                name,
            )
            for roles, delim, name in listed
        ],
    )
    asyncio.run(worker.run({acc.email: rules}, advertising))
    assert not box.seen_bodies
    assert not box.moves


def test_repeated_thread_headers_cannot_hide_reply(inbox):
    acc, box, rules = inbox
    box.message(1)
    box.message(
        20,
        folder="Sent",
        sender=acc.email,
        to="other@example.org",
        refs="<other@example.org>",
    )
    box.data["Sent"][20] = box.data["Sent"][20].replace(
        b"References: <other@example.org>",
        b"References: <other@example.org>\r\nReferences: <INBOX-1@fixture.org>",
    )
    asyncio.run(worker.run({acc.email: rules}, advertising))
    assert not box.seen_bodies and not box.moves


@pytest.mark.parametrize("case", ["late", "duplicate", "incomplete_html"])
def test_incomplete_or_hidden_invoice_goes_to_review(inbox, case):
    acc, box, rules = inbox
    box.message(1)
    if case == "late":
        box.message(1, subject="Special offer " * 32 + "Your invoice dated 2016")
    elif case == "duplicate":
        box.data["INBOX"][1] = box.data["INBOX"][1].replace(
            b"Subject: Offers", b"Subject: Offers\r\nSubject: Invoice"
        )
    else:
        box.message(1, body="Sale<head><title>Sale</title><body>Invoice #1000</body>")
        box.data["INBOX"][1] = box.data["INBOX"][1].replace(
            b"Content-Type: text/plain", b"Content-Type: text/html"
        )
    asyncio.run(worker.run({acc.email: rules}, advertising))
    assert box.moves == [("INBOX", 1, lm.REVIEW)]


@pytest.mark.parametrize("when", ["copy", "flag", "deleted", "uninterrupted"])
def test_uidplus_stops_before_next_write(inbox, monkeypatch, when):
    acc, box, rules = inbox
    box.message(1)
    allowed = True
    writes = []
    add = box.add_flags

    def copy(ids, dest):
        nonlocal allowed
        writes.append("copy")
        box.data[dest][1] = box.data["INBOX"][1]
        if when == "copy":
            allowed = False
        if when == "flag":
            box.flags[1] = {rb"\Flagged"}

    def mark(ids, flags, silent=False):
        nonlocal allowed
        writes.append("deleted")
        add(ids, flags, silent)
        if when == "deleted":
            allowed = False

    def expunge(ids):
        writes.append("expunge")
        del box.data["INBOX"][1]

    monkeypatch.setattr(box, "has_capability", lambda name: name == "UIDPLUS")
    monkeypatch.setattr(box, "copy", copy, raising=False)
    monkeypatch.setattr(box, "add_flags", mark)
    monkeypatch.setattr(box, "uid_expunge", expunge, raising=False)
    if when == "uninterrupted":
        asyncio.run(worker.run({acc.email: rules}, advertising))
        assert writes == ["copy", "deleted", "expunge"]
        assert 1 not in box.data["INBOX"] and 1 in box.data["Trash"]
        assert worker.digest(acc.email)["counts"] == {"trash": 1}
        return
    with pytest.raises(worker.Problem):
        asyncio.run(worker.run({acc.email: rules}, advertising, guard=lambda: allowed))
    assert writes == (["copy", "deleted"] if when == "deleted" else ["copy"])
    assert 1 in box.data["INBOX"]
    assert rb"\Deleted" not in box.flags.get(1, set())
    worker.reconcile(acc.email)
    assert worker.digest(acc.email)["counts"] == {"uncertain": 1}


def test_pause_after_reservation_clears_unissued_move_from_digest(inbox, monkeypatch):
    acc, box, rules = inbox
    box.message(1)
    reserve = store.reserve_move
    allowed = True

    def pause(*args):
        nonlocal allowed
        reserve(*args)
        allowed = False

    monkeypatch.setattr(store, "reserve_move", pause)
    result = asyncio.run(
        worker.run({acc.email: rules}, advertising, guard=lambda: allowed)
    )
    assert not box.moves
    assert worker.digest(acc.email, result["run"])["counts"] == {}
    monkeypatch.setattr(store, "reserve_move", reserve)
    asyncio.run(worker.run({acc.email: rules}, advertising))
    assert box.moves == [("INBOX", 1, "Trash")]
    assert worker.digest(acc.email, result["run"])["attention"] == []


@pytest.mark.parametrize(
    "short_used,week_used", [(96, 32), (60, 33), (60, 100), (100, 32)]
)
def test_reached_quota_stays_closed_until_new_window(short_used, week_used):
    now = 1800000000
    short = {"windowDurationMins": 300, "usedPercent": 60, "resetsAt": now + 1800}
    week = {"windowDurationMins": 10080, "usedPercent": 32, "resetsAt": now + 86400}
    data = {"accountId": "owner", "rateLimits": {"primary": short, "secondary": week}}
    stale = json.loads(json.dumps(data))
    assert codex.capacity(data, 1, now) == 3
    short["usedPercent"], week["usedPercent"] = short_used, week_used
    if short_used == 100:
        data["ordinaryUsageAllowed"] = False
    assert codex.capacity(data, 1, now + 60) == 0
    assert codex.capacity(stale, 1, now + 120) == 0
    assert codex.capacity(dict(stale, accountId="another"), 1, now + 120) == 3
    stale["rateLimits"]["primary"]["resetsAt"] += 18000
    assert codex.capacity(stale, 1, now + 18000) == 3


def test_watch_reconnects_when_socket_closed_between_polls(inbox, monkeypatch):
    from websockets.exceptions import ConnectionClosedOK

    acc, _, rules = inbox
    rules.anchor = "anchor"
    store.save(acc.email, rules)
    attempts = []

    class ClosedSocket:
        async def send(self, message):
            raise ConnectionClosedOK(None, None)

    async def open_proxy(proxy):
        attempts.append(proxy)
        if len(attempts) == 2:
            rules.anchor = ""
            store.save(acc.email, rules)
        proxy.ws = ClosedSocket()
        return proxy

    async def noop(*args):
        pass

    monkeypatch.setattr(codex.Proxy, "__aenter__", open_proxy)
    monkeypatch.setattr(codex.Proxy, "__aexit__", noop)
    monkeypatch.setattr(asyncio, "sleep", noop)
    asyncio.run(worker.watch())
    assert len(attempts) == 2 and not attempts[1].allowed()


@pytest.mark.parametrize("setup", [False, True])
def test_recheck_after_waiting_for_model_catalog(inbox, monkeypatch, setup):
    from ma_ru import lazy_cli

    acc, box, _ = inbox
    box.message(1)

    async def discover(_):
        box.flags[1] = {rb"\Flagged"}
        return "test-model"

    async def classify(model, items):
        pytest.fail("Starred while discovering the model")

    monkeypatch.setattr(codex, "Proxy", lambda **kwargs: nullcontext(None))
    monkeypatch.setattr(codex, "model_name", discover)
    monkeypatch.setattr(codex, "classify", classify)
    if setup:
        answers = iter(("", "yes", "", "", "", "", "", "", ""))
        monkeypatch.setattr("builtins.input", lambda _: next(answers))
        monkeypatch.setattr(lazy_cli, "mailbox", worker.mailbox)
        lazy_cli.setup(acc.email)
    else:
        result = asyncio.run(lazy_cli.manual(acc.email, 1, 5000))
        assert worker.digest(acc.email, result["run"])["counts"] == {"keep": 1}
    assert box.seen_bodies == [1] and not box.moves


def test_review_retains_local_labels_with_confirmed_copyuid(inbox, monkeypatch):
    from ma_ru import accounts, mail

    acc, box, rules = inbox
    box.message(10, sender="unapproved@example.org")
    old_id = mail.tag_identity("INBOX", box.validity, 10)
    with accounts.database() as db:
        db.execute(
            "INSERT INTO local_tags VALUES(?,?,?)", (acc.email, "orders", old_id)
        )
    move = box.move

    def confirmed(uids, dest):
        move(uids, dest)
        return f"[COPYUID {box.validity} 10 1]".encode()

    monkeypatch.setattr(box, "move", confirmed)
    asyncio.run(worker.run({acc.email: rules}, None))
    assert box.moves == [("INBOX", 10, lm.REVIEW)]
    with accounts.database() as db:
        identities = [r[0] for r in db.execute("SELECT identity FROM local_tags")]
    assert identities == [mail.tag_identity(lm.REVIEW, box.validity, 1)]


def test_mcp_sampling_timeout_releases_pending_mail(inbox, monkeypatch):
    from types import SimpleNamespace

    from ma_ru import server

    acc, box, _ = inbox
    box.message(1)
    cancelled = []

    async def unresponsive(messages, **options):
        try:
            await asyncio.Future()
        finally:
            cancelled.append(True)

    session = SimpleNamespace(
        check_client_capability=lambda _: True, create_message=unresponsive
    )
    monkeypatch.setattr(codex, "CLASSIFICATION_TIMEOUT", 0.05)
    with pytest.raises(server.Problem, match="не ответил вовремя"):
        run = server.lazy_run(acc.email, 1, 12000, SimpleNamespace(session=session))
        asyncio.run(asyncio.wait_for(run, 5))

    assert cancelled and not box.moves
    with store.db() as db:
        row = db.execute("SELECT state, run FROM lazy_queue").fetchone()
        assert (row["state"], row["run"]) == ("pending", None)
    with store.lock().acquire(timeout=0):
        pass
