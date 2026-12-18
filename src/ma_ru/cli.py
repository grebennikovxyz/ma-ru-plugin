import argparse
import json

from . import clients, lazy_cli, wizard
from .accounts import Problem, forget, profiles


def record_launch():
    from .accounts import DATA
    from .plugin_catalog import catalog

    catalog.record_launch((DATA / "mail.sqlite3").exists())


def start_background():
    from .accounts import retry_vault_cleanup
    from .delivery import recover
    from .updates import start

    record_launch()
    retry_vault_cleanup()
    recover()
    start()
    lazy_cli.ensure_watch()


def main():
    cli = argparse.ArgumentParser(prog="ma-ru", description="Почта Mail.ru для агентов")
    actions = cli.add_subparsers(dest="action", required=True)
    lazy_cli.register(actions)
    monitor = actions.add_parser("watch", help="Почтовый дежурный")
    commands = monitor.add_subparsers(dest="watch_command", required=True)
    for command in (
        "run",
        "once",
        "status",
        "pause",
        "resume",
        "install",
        "uninstall",
        "service-status",
    ):
        commands.add_parser(command)
    for command in ("event", "retry", "dismiss"):
        commands.add_parser(command).add_argument("event_id")
    clients.register(actions)
    updates = actions.add_parser("updates", help="Проверка опубликованной версии Ma-Ru")
    setting = updates.add_mutually_exclusive_group()
    setting.add_argument(
        "--no-author",
        dest="author",
        action="store_false",
        default=None,
        help="Отключить сообщения об авторе",
    )
    setting.add_argument(
        "--author",
        dest="author",
        action="store_true",
        default=None,
        help="Включить сообщения об авторе со следующего обновления",
    )
    for flag in ("on", "off", "check"):
        setting.add_argument(
            "--" + flag, dest="update_mode", action="store_const", const=flag
        )
    setup = actions.add_parser("connect", help="Мастер подключения")
    setup.add_argument(
        "--imap", action="store_true", help="IMAP и SMTP своего почтового сервера"
    )
    interface = setup.add_mutually_exclusive_group()
    interface.add_argument("--terminal", action="store_true", help="Текстовый мастер")
    interface.add_argument(
        "--catalog", action="store_true", help="Персональная форма с кодом GP1 или MI1"
    )
    interface.add_argument(
        "--web",
        action="store_true",
        help="Форма в браузере для компьютера или SSH-туннеля",
    )
    setup.add_argument(
        "--port", type=int, help="Локальный порт веб-мастера (по умолчанию 8766)"
    )
    interface.add_argument(
        "--local",
        action="store_true",
        help="Локальный мастер (по умолчанию для Mail.ru)",
    )
    setup.add_argument(
        "--local-store",
        action="store_true",
        help="Хранить пароль с локальным ключом личного Linux-сервера (с --terminal)",
    )
    config = actions.add_parser(
        "setup-origin", help="HTTPS-адрес личного мастера для подключения из чата"
    )
    config.add_argument("origin")
    actions.add_parser(
        "cleanup-keys", help="Повторить удаление старых ключей после переподключения"
    )
    actions.add_parser("serve-read", help="MCP только для чтения через stdio")
    actions.add_parser("status", help="Подключённые ящики и разрешения")
    check = actions.add_parser(
        "check", help="Проверить список папок и поиск по INBOX без вывода писем"
    )
    check.add_argument("account")
    actions.add_parser("serve", help="MCP через stdio")
    http = actions.add_parser("serve-http", help="Личный MCP за HTTPS-прокси")
    http.add_argument(
        "--public-origin", required=True, help="Внешний HTTPS-адрес без пути"
    )
    http.add_argument("--port", type=int, default=8765, help="Порт на 127.0.0.1")
    http.add_argument("--rule-account", help="Ограничить шлюз одним ящиком и правилом")
    http.add_argument("--rule-id", help="Идентификатор правила для ограниченного шлюза")
    worker = actions.add_parser("deliver", help=argparse.SUPPRESS)
    worker.add_argument("job")
    read = actions.add_parser(
        "read", help="Экономичный разовый запуск Codex для чтения почты"
    )
    read.add_argument("--show-model", action="store_true")
    read.add_argument("prompt", nargs="?")
    logout = actions.add_parser(
        "disconnect", help="Удалить локальный доступ и позиции расписаний"
    )
    logout.add_argument("account")
    args = cli.parse_args()
    if args.action == "watch":
        from . import watch, watch_codex

        try:
            if args.watch_command == "event":
                watch_codex.serve(args.event_id)
                return
            if args.watch_command in ("run", "once"):
                result = watch.run(once=args.watch_command == "once")
            elif args.watch_command == "status":
                result = watch.status()
            else:
                action = (
                    "status"
                    if args.watch_command == "service-status"
                    else args.watch_command
                )
                result = watch.control(action, getattr(args, "event_id", None))
            print(json.dumps(result, ensure_ascii=False, indent=2))
        except (Problem, ValueError) as exc:
            cli.exit(1, f"{exc}\n")
        return
    if args.action == "client-config":
        clients.dispatch(args)
        return
    if args.action == "serve-read":
        from .readonly import mcp

        mcp.run()
        return
    try:
        # Connection, status and updates can create the mailbox database before
        # the MCP server is started. Inspect it before dispatching any of them.
        if args.action not in {"serve", "serve-http", "deliver"}:
            record_launch()
        if args.action == "updates":
            from . import updates as releases

            value = releases.status(
                refresh=args.update_mode == "check",
                automatic={"on": True, "off": False}.get(args.update_mode),
                scheduled=args.update_mode is None and args.author is None,
            )
            if args.author is not None:
                value.update(releases.author_fields(enabled=args.author))
            print(json.dumps(value, ensure_ascii=False, indent=2))
            if args.author is None and args.update_mode in (None, "check"):
                releases.show_terminal_note()
        elif args.action == "setup-origin":
            from .chat_setup import configure

            configure(args.origin)
        elif args.action == "cleanup-keys":
            from .accounts import retry_vault_cleanup

            print(json.dumps({"cleanup_pending": retry_vault_cleanup()}))
        elif args.action == "lazy":
            lazy_cli.dispatch(args)
        elif args.action in {"serve", "serve-http"}:
            if args.action == "serve-http":
                from .remote import serve

                if not 1 <= args.port <= 65535:
                    raise Problem("Укажите порт от 1 до 65535.")
                serve(
                    args.public_origin,
                    args.port,
                    rule_account=args.rule_account,
                    rule_id=args.rule_id,
                )
            else:
                from . import server

                start_background()
                server.interactive = True
                try:
                    server.register_local(server.mcp)
                    server.mcp.run()
                finally:
                    server.interactive = False
        elif args.action == "deliver":
            from .delivery import run

            run(args.job)
        elif args.action == "read":
            from .economy import launch

            raise SystemExit(launch(args.prompt, args.show_model))
        elif args.action == "status":
            from .updates import show_terminal_note

            print(json.dumps(profiles(), ensure_ascii=False, indent=2))
            show_terminal_note()
        elif args.action == "check":
            from .accounts import current
            from .folders import allow
            from .transport import mailbox

            account = current(args.account)
            with mailbox(account) as client:
                allow(account.email, "INBOX", client)
                folders = client.list_folders()
                client.select_folder("INBOX", readonly=True)
                matches = client.search(["UNDELETED", "UNSEEN"])
                print(
                    json.dumps(
                        {
                            "imap": "OK",
                            "folder_count": len(folders),
                            "unread_count": len(matches),
                        }
                    )
                )
        elif args.action == "disconnect":
            custom = any(
                item["email"] == args.account.strip().lower()
                and item.get("provider") == "imap"
                for item in profiles()
            )
            forget(args.account)
            if custom:
                print(
                    "Локальный доступ отключён. Пароль на почтовом сервере не менялся."
                )
                return
            print(
                "Локальный доступ отключён. Для отзыва пароля удалите его на",
                wizard.PASSWORDS,
            )
        elif args.local_store:
            import sys

            if not args.terminal or sys.platform != "linux":
                raise Problem(
                    "Для --local-store нужен --terminal на личном сервере Linux."
                )
            wizard.terminal(local_store=True, imap=args.imap)
        elif args.web or (
            args.imap and not args.terminal and (args.local or args.port is not None)
        ):
            from .web_wizard import serve

            port = args.port if args.port is not None else 8766
            if not 1 <= port <= 65535:
                raise Problem("Укажите порт от 1 до 65535.")
            serve(port, imap=args.imap)
        elif args.terminal and args.imap:
            wizard.terminal(imap=True)
        elif args.terminal:
            wizard.terminal()
        elif args.imap:
            import getpass
            import webbrowser

            from . import pairing

            link = pairing.challenge("", imap=True)
            print("Персональная ссылка:", link["url"])
            webbrowser.open(link["url"])
            result = pairing.finish(getpass.getpass("Код MI1 из формы: ").strip())
            print(result["account"])
            if "warning" in result:
                print(result["warning"])
        elif args.catalog:
            from .connect_browser import session

            session.interactive()
        else:
            try:
                import tkinter
            except ImportError:
                wizard.terminal()
            else:
                try:
                    wizard.window()
                except tkinter.TclError:
                    wizard.terminal()
    except Problem as exc:
        cli.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
