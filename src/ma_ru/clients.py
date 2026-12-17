"""Print a local MCP configuration without opening a mailbox or client profile."""

import argparse
import json
import sys
from pathlib import Path

CLIENTS = (
    "amp",
    "astrbot",
    "copilot",
    "cursor",
    "droid",
    "gemini",
    "goose",
    "hermes",
    "junie",
    "kiro",
    "nanobot",
    "openhands",
    "pi",
    "roo",
)


def register(actions):
    parser = actions.add_parser(
        "client-config",
        help="Вывести настройки MCP без записи в профиль клиента",
    )
    parser.add_argument("client", choices=CLIENTS)
    parser.add_argument(
        "--full",
        action="store_true",
        help="Все инструменты в пределах прав ящика (по умолчанию только чтение)",
    )


def dispatch(args: argparse.Namespace) -> None:
    # Keep the venv executable even when it is a symlink to the system Python.
    python = str(Path(sys.executable).absolute())
    client = args.client
    argv = ["-I", "-m", "ma_ru.cli", "serve" if args.full else "serve-read"]
    section = {
        "amp": "amp.mcpServers",
        "hermes": "mcp_servers",
        "goose": "extensions",
    }.get(client, "mcpServers")
    options = {
        "copilot": {"type": "stdio", "tools": ["*"]},
        "cursor": {"type": "stdio"},
        "droid": {"type": "stdio", "disabled": False},
        "gemini": {"trust": False},
        "goose": {
            "type": "stdio",
            "name": "ma-ru",
            "enabled": True,
            "env_keys": [],
            "envs": {},
        },
        "kiro": {"disabled": False, "autoApprove": []},
        "nanobot": {"type": "stdio"},
        "openhands": {"transport": "stdio"},
        "roo": {"disabled": False, "alwaysAllow": []},
    }
    executable = "cmd" if client == "goose" else "command"
    server = {executable: python, "args": argv, **options.get(client, {})}
    config = {section: {"ma-ru": server}}
    if client == "nanobot":
        config = {"tools": config}
    # JSON is also YAML flow syntax, accepted by Goose and Hermes Agent.
    print(json.dumps(config, indent=2))
