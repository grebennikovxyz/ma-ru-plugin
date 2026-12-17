"""Freeze one folder's exact search results and journal reversible label additions."""

import json
from itertools import islice
from uuid import uuid4

from filelock import FileLock

from . import accounts, folders, mail
from .accounts import Problem, database

MAX_SELECTION = 5000


def lock():
    # Manual edits and bulk jobs can touch the same keyword on the same UID.
    return FileLock(accounts.DATA / "label-jobs.lock", timeout=30)


def authorize(db, email, folder, connection=None):
    row = db.execute(
        "SELECT mode,secret FROM accounts WHERE email=?", (email,)
    ).fetchone()
    if not row or row["mode"] not in {"organize", "send"}:
        raise Problem("Нет разрешения на изменение почты.")
    current = accounts.revision_of(row["secret"])
    if connection is not None and current != connection:
        raise Problem("Подключение изменилось. Создайте новую подборку.")
    settings = {
        row["folder"]: (row["mode"], row["delimiter"])
        for row in db.execute("SELECT * FROM folder_rules WHERE email=?", (email,))
    }
    if folders.blocked(folder, settings):
        raise Problem("Доступ к этой папке запрещён владельцем ящика.")
    return current


def supersede(db, email, folder, validity, uids, keywords):
    """A later assignment must survive undo of a prior assignment to the same UID."""
    tokens = {flag.lower() for flag in keywords if not flag.startswith("\\")}
    if not uids or not tokens:
        return
    jobs = db.execute(
        "SELECT id,label FROM label_jobs WHERE email=? AND folder=? AND validity=?",
        (email, folder, validity),
    )
    previous = [
        row["id"] for row in jobs if mail.keyword(row["label"]).lower() in tokens
    ]
    marks = ",".join("?" for _ in uids)
    db.executemany(
        f"""UPDATE label_deltas SET state='changed'
            WHERE plan IN (SELECT id FROM label_plans WHERE email=?)
            AND state='applied' AND folder=? AND validity=? AND flag=? AND uid IN ({marks})""",
        [(email, folder, validity, flag, *uids) for flag in tokens],
    )
    db.executemany(
        f"""UPDATE label_items SET state='changed'
            WHERE job=? AND state='added' AND uid IN ({marks})""",
        ((job, *uids) for job in previous),
    )


def preview(client, account, filters, folder, label):
    mail.keyword(label)
    folders.allow(account.email, folder, client)
    with database() as db:
        connection = authorize(db, account.email, folder, account.revision)
    validity = client.select_folder(folder, readonly=True)[b"UIDVALIDITY"]
    matches = mail.matching_uids(client, account, folder, validity, filters)
    uids = list(islice(matches, MAX_SELECTION + 1))
    if len(uids) > MAX_SELECTION:
        raise Problem("В выборке больше 5000 писем. Уточните период.")
    folders.allow(account.email, folder, client)
    examples = mail.summaries(client, account, folder, validity, uids[:5])
    folders.allow(account.email, folder, client)
    job = str(uuid4())
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        authorize(db, account.email, folder, connection)
        db.execute(
            "INSERT INTO label_jobs(id,email,connection,folder,validity,label) VALUES (?,?,?,?,?,?)",
            (job, account.email, connection, folder, validity, label),
        )
        db.execute(
            "INSERT INTO label_consent(job,expires) VALUES (?,unixepoch()+86400)",
            (job,),
        )
        db.executemany(
            "INSERT INTO label_items(job,uid) VALUES (?,?)",
            ((job, uid) for uid in uids),
        )
    return {
        "job_id": job,
        "label": label,
        "folder": folder,
        "account": account.email,
        "total": len(uids),
        "expires_in_seconds": 86400,
        "examples": examples,
    }


def check(db, job):
    authorize(db, job["email"], job["folder"], job["connection"])


def load_job(db, account, job_id):
    job = db.execute(
        "SELECT * FROM label_jobs WHERE id=? AND email=?", (job_id, account.email)
    ).fetchone()
    if not job:
        raise Problem("Подборка не найдена в этом ящике.")
    check(db, job)
    return job


def status(account, job_id, after_uid=0):
    if not 0 <= after_uid <= 4294967295:
        raise Problem("Укажите корректный UID начала страницы.")
    with database() as db:
        db.execute("BEGIN")
        job = load_job(db, account, job_id)
        undo = bool(job["undo"])
        counts = dict(
            db.execute(
                "SELECT state,COUNT(*) FROM label_items WHERE job=? GROUP BY state",
                (job_id,),
            )
        )
        exceptions = [
            dict(r)
            for r in db.execute(
                """SELECT uid,state FROM label_items WHERE job=? AND uid>?
               AND state IN ('missing','uncertain','changed') ORDER BY uid LIMIT 101""",
                (job_id, after_uid),
            )
        ]
    return {
        "job_id": job_id,
        "account": account.email,
        "folder": job["folder"],
        "validity": job["validity"],
        "label": job["label"],
        "undo": undo,
        "remaining": counts.get("added" if undo else "pending", 0),
        "counts": counts,
        "exceptions": exceptions[:100],
        "next_after_uid": exceptions[99]["uid"] if len(exceptions) > 100 else None,
    }


def confirmed(db, job_id):
    row = db.execute(
        "SELECT confirmed FROM label_consent WHERE job=? AND expires>unixepoch()",
        (job_id,),
    ).fetchone()
    if not row:
        raise Problem("Подборка устарела. Создайте новый просмотр.")
    return bool(row[0])


async def request_approval(ctx, account, job_id, undo):
    from .bulk import LabelApproval

    report = status(account, job_id)
    if report["undo"]:
        return None
    if not undo:
        with database() as db:
            if confirmed(db, job_id):
                return None
    summary = {key: report[key] for key in ("account", "folder", "label", "counts")}
    question = (
        "Остановить разметку и отменить только подтверждённые добавления метки?"
        if undo
        else "Применить метку к выбранным письмам?"
    )
    answer = await ctx.elicit(
        question + "\n" + json.dumps(summary, ensure_ascii=False), LabelApproval
    )
    if answer.action != "accept" or not answer.data or not answer.data.apply_labels:
        raise Problem("Изменение меток отменено.")
    return report["counts"]


def apply(connect, account, job_id, undo, *, approval):
    with lock():
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            job = load_job(db, account, job_id)
            if not job["undo"]:
                needs_approval = undo or not confirmed(db, job_id)
                if needs_approval and approval is None:
                    raise Problem("Нужно подтверждение владельца.")
                if approval is not None:
                    current = dict(
                        db.execute(
                            "SELECT state,COUNT(*) FROM label_items WHERE job=? GROUP BY state",
                            (job_id,),
                        )
                    )
                    if current != approval:
                        raise Problem(
                            "Позиция изменилась. Проверьте статус и повторите."
                        )
                if not undo and needs_approval:
                    db.execute(
                        "UPDATE label_consent SET confirmed=1 WHERE job=?", (job_id,)
                    )
            if undo:
                # Persist the stop first. A failed connection must never leave
                # outstanding additions eligible for a retry.
                db.execute("UPDATE label_jobs SET undo=1 WHERE id=?", (job_id,))
                db.execute(
                    "UPDATE label_items SET state='cancelled' WHERE job=? AND state='pending'",
                    (job_id,),
                )
            rows = dict(
                db.execute(
                    "SELECT uid,local FROM label_items WHERE job=? AND state=? ORDER BY uid LIMIT 100",
                    (job_id, "added" if undo else "pending"),
                )
            )
        if rows and (undo or not job["undo"]):
            with connect(account) as client:
                apply_page(client, account, job, rows, undo)
        return status(account, job_id)


def apply_page(client, account, job, rows, undo):
    job_id, folder, validity = job["id"], job["folder"], job["validity"]
    ref = mail.Ref(
        account=account.email, folder=folder, validity=validity, uid=next(iter(rows))
    )
    info = mail.checked_folder(client, ref, account, write=True)
    flag = mail.keyword(job["label"])
    writable = {f.lower() for f in info.get(b"PERMANENTFLAGS", ())}
    token = flag.lower().encode()
    local = token not in writable and rb"\*" not in writable
    found = (
        set() if undo else {uid for uid, _ in mail.identifier_rows(client, list(rows))}
    )
    flags = client.get_flags(list(rows))
    outcomes, remote = {}, []
    folders.allow(account.email, folder, client)
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        check(db, job)
        if not undo:
            db.execute(
                "INSERT OR IGNORE INTO labels VALUES (?,?)",
                (account.email, job["label"]),
            )
        for uid, was_local in rows.items():
            present = {f.lower() for f in flags.get(uid, ())}
            identity = mail.tag_identity(folder, validity, uid)
            if undo and was_local:
                db.execute(
                    "DELETE FROM local_tags WHERE email=? AND flag=? AND identity=?",
                    (account.email, flag, identity),
                )
                outcomes[uid] = "undone"
            elif (
                uid not in flags
                or rb"\deleted" in present
                or (not undo and uid not in found)
            ):
                outcomes[uid] = "missing"
            elif undo and token not in present:
                outcomes[uid] = "undone"
            elif undo and local:
                outcomes[uid] = "changed"
            elif not undo and (
                token in present
                or db.execute(
                    "SELECT 1 FROM local_tags WHERE email=? AND flag=? AND identity=?",
                    (account.email, flag, identity),
                ).fetchone()
            ):
                outcomes[uid] = "existing"
            elif local:
                # Never tag later arrivals or duplicates sharing this Message-ID.
                db.execute(
                    "INSERT INTO local_tags VALUES(?,?,?)",
                    (account.email, flag, identity),
                )
                outcomes[uid] = "added"
            else:
                # A power loss after STORE must not grant ownership of an unknown flag.
                remote.append(uid)
                outcomes[uid] = "uncertain"
        if not undo:
            added = [
                uid
                for uid, state in outcomes.items()
                if state in ("added", "uncertain")
            ]
            supersede(db, account.email, folder, validity, added, [flag])
        db.executemany(
            "UPDATE label_items SET state=?,local=? WHERE job=? AND uid=?",
            [(state, local, job_id, uid) for uid, state in outcomes.items()],
        )
    if remote:
        folders.allow(account.email, folder, client)
        with database() as db:
            check(db, job)
        change = client.remove_flags if undo else client.add_flags
        change(remote, [flag], silent=True)
        folders.allow(account.email, folder, client)
        with database() as db:
            check(db, job)
        actual = client.get_flags(remote)
        done = [
            uid
            for uid in remote
            if uid in actual and (token in {f.lower() for f in actual[uid]}) != undo
        ]
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            check(db, job)
            db.executemany(
                "UPDATE label_items SET state=? WHERE job=? AND uid=?",
                [("undone" if undo else "added", job_id, uid) for uid in done],
            )
