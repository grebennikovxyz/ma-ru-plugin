"""Advisory release checks. Never run installers or send mailbox data."""

import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import UTC, datetime

import httpx

from .accounts import database

RELEASES = "https://github.com/grebennikovxyz/ma-ru-plugin/releases"
LATEST = "https://api.github.com/repos/grebennikovxyz/ma-ru-plugin/releases/latest"
INTERVAL = 86400
AUTHOR_INTERVAL = 7 * INTERVAL
BOOSTY = "https://boosty.to/grebennikov.xyz"
AUTHOR = (
    "Ma-Ru - плагин для работы с почтой mail.ru обновлён. Автор — Антон Гребенников."
)
CHANGES = {
    "0.7.0": [
        "Почтовый дежурный по вашему выбору вызывает Codex для новых писем, собирает дайджест или сохраняет вложения на Диск. Для пустых проверок модель не нужна.",
        "Можно посмотреть список писем по папке или метке вместе с именами и размерами вложений без загрузки текста.",
        "Таблицы из писем доступны в Markdown. Для скачивания вложения на этом компьютере можно запросить одноразовую ссылку на 120 секунд.",
        "Появились отдельные команды добавления и снятия меток, локальная категория при перемещении и перенос одного письма в Корзину с подтверждением.",
    ],
    "0.6.0": [
        "Команда ma-ru client-config готовит настройки для 14 клиентов. По умолчанию доступно только чтение.",
        "Добавлен установочный пакет MCPB и проверка совместимости с клиентами MCP 2.",
        "При разметке одной папки Ma-Ru запрашивает подтверждение на применение и отдельно на отмену. Выборка до 5 000 писем действует сутки.",
        "В чате можно спросить, что изменилось в установленной версии Ma-Ru.",
    ],
}


def record_installation(db, current, prior_state):
    """Remember the highest installed version, never a registry advertisement."""
    db.execute("""CREATE TABLE IF NOT EXISTS author_reminder(
        id INTEGER PRIMARY KEY CHECK(id=1), version TEXT NOT NULL,
        pending INTEGER NOT NULL, shown INTEGER, enabled INTEGER NOT NULL DEFAULT 1)""")
    if not numbers(current):
        return
    previous = db.execute("SELECT version FROM author_reminder").fetchone()
    if not previous:
        # Upgrade from pre-0.6.0 requires both the old catalogue and mailbox state.
        legacy = (
            prior_state
            and db.execute(
                "SELECT 1 FROM preferences WHERE name='first_launch'"
            ).fetchone()
            is not None
        )
        db.execute(
            "INSERT INTO author_reminder(id,version,pending) VALUES(1,?,?)",
            (current, int(legacy)),
        )
    elif numbers(current) > numbers(previous[0]):
        db.execute("UPDATE author_reminder SET version=?,pending=enabled", (current,))


def author_fields(*, enabled=None):
    """Claim one pending note across local interactive clients, including after restarts."""
    from .plugin_catalog import catalog

    now = int(time.time())
    try:
        with closing(catalog.database()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if enabled is not None:
                db.execute(
                    "UPDATE author_reminder SET enabled=?,pending=CASE WHEN ? THEN pending ELSE 0 END",
                    (enabled, enabled),
                )
                return {"author_reminders": enabled}
            row = db.execute(
                """UPDATE author_reminder SET pending=0,shown=?
                   WHERE version=? AND enabled=1 AND pending=1 AND (shown IS NULL OR shown<=?)
                   RETURNING version""",
                (now, installed(), now - AUTHOR_INTERVAL),
            ).fetchone()
            if row:
                return {"author_note": f"{AUTHOR} Другие плагины на Boosty — {BOOSTY}"}
    except (OSError, sqlite3.Error):
        if enabled is not None:
            from .accounts import Problem

            raise Problem("Не удалось сохранить настройку напоминаний.") from None
    return {}


def show_terminal_note():
    import sys

    if not all(
        stream and stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)
    ):
        return
    if note := author_fields().get("author_note"):
        print(note, file=sys.stderr)


def installed():
    from .plugin_catalog import catalog

    return catalog.installed()


def numbers(value):
    if isinstance(value, str) and re.fullmatch(
        r"(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})", value
    ):
        return tuple(map(int, value.split(".")))
    return ()


def fetch():
    response = httpx.get(LATEST, timeout=4.0, follow_redirects=False, trust_env=False)
    response.raise_for_status()
    release = response.json()
    tag = release["tag_name"]
    if (
        release["draft"]
        or release["prerelease"]
        or not tag.startswith("v")
        or not numbers(tag[1:])
    ):
        raise ValueError("Unexpected release metadata")
    return tag[1:]


def row(db):
    db.execute("INSERT OR IGNORE INTO release_checks(id) VALUES(1)")
    return db.execute("SELECT * FROM release_checks WHERE id=1").fetchone()


def state(db):
    entry = row(db)
    current = installed()
    latest = entry["latest"]
    available = bool(numbers(current) and numbers(latest) > numbers(current))
    return {
        "installed": current,
        "latest": latest,
        "available": available,
        "automatic_check": bool(entry["enabled"]),
        "last_success": datetime.fromtimestamp(entry["success"], UTC).isoformat()
        if entry["success"]
        else None,
        "check_failed": bool(entry["failed"]),
        "release_url": f"{RELEASES}/tag/v{latest}" if latest else RELEASES,
    }


def check(*, force=False, all_channels=False):
    """Reserve one daily run for this profile before contacting any channel."""
    now = int(time.time())
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        entry = row(db)
        if not force and (
            not entry["enabled"] or 0 <= now - entry["attempt"] < INTERVAL
        ):
            return state(db)
        db.execute("UPDATE release_checks SET attempt=? WHERE id=1", (now,))
    try:
        latest = fetch()
    except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError):
        latest = None
    with database() as db:
        if latest is None:
            changed = db.execute(
                "UPDATE release_checks SET failed=1 WHERE id=1 AND attempt=?", (now,)
            )
        else:
            changed = db.execute(
                "UPDATE release_checks SET success=?, latest=?, failed=0 WHERE id=1 AND attempt=?",
                (now, latest, now),
            )
        result = state(db)
    if all_channels and changed.rowcount and (force or result["automatic_check"]):
        from .plugin_catalog import catalog

        catalog.refresh_channels(now, latest)
    return result


def status(
    *, refresh=False, channel="", automatic=None, all_channels=False, scheduled=False
):
    """Present both interfaces with the same comparison and honor legacy opt-outs."""
    from .plugin_catalog import catalog, channels_differ

    if automatic is False:
        # Turning checks off must not trigger a last outbound request.
        refresh = False
    report = catalog.check_plugin_updates(False, channel, automatic)
    with database() as db:
        legacy = state(db)
    source = report["installed_from"]
    if refresh or (scheduled and report["automatic"]):
        sync_channels = all_channels or scheduled or source != "unknown"
        legacy = check(force=refresh, all_channels=sync_channels)
        if sync_channels:
            report = catalog.check_plugin_updates(refresh=False)
    if source == "unknown":
        # Existing installations without channel metadata have always used GitHub.
        for row in report["channels"]:
            if row["channel"] == "github" and (
                legacy["last_success"] or legacy["check_failed"]
            ):
                row.update(
                    version=legacy["latest"],
                    last_success=legacy["last_success"],
                    failed=legacy["check_failed"],
                )
        return {
            **report,
            **legacy,
            "comparison_channel": "github",
            "channels_differ": channels_differ(report["channels"]),
            "update_available": legacy["available"],
        }
    selected = next(row for row in report["channels"] if row["channel"] == source)
    return {
        **report,
        "comparison_channel": source,
        "latest": selected["version"],
        "available": bool(report["update_available"]),
        "automatic_check": report["automatic"],
        "last_success": selected["last_success"],
        "check_failed": selected["failed"],
        "release_url": selected["url"],
    }


def start():
    def background():
        while True:
            try:
                status(scheduled=True, all_channels=True)
                with database() as db:
                    last = row(db)["attempt"]
                delay = (
                    min(INTERVAL, max(60, last + INTERVAL - time.time()))
                    if last
                    else INTERVAL
                )
            except (OSError, sqlite3.Error):
                delay = INTERVAL
            time.sleep(delay)

    threading.Thread(target=background, name="ma-ru-updates", daemon=True).start()


def automatic_enabled():
    with database() as db:
        return bool(row(db)["enabled"])


def configure(enabled):
    with database() as db:
        row(db)
        db.execute("UPDATE release_checks SET enabled=? WHERE id=1", (enabled,))
        return state(db)


def notice():
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        entry = row(db)
        data = state(db)
        if (
            entry["enabled"]
            and data["available"]
            and entry["notified"] != data["latest"]
        ):
            db.execute(
                "UPDATE release_checks SET notified=? WHERE id=1", (data["latest"],)
            )
            return {
                "installed": data["installed"],
                "available_version": data["latest"],
                "release_url": data["release_url"],
            }
    return None
