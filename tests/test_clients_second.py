"""Check the local MCP launch contract without opening a real mail profile."""

import json
import tomllib
from pathlib import Path

import pytest
from mcp import StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("client", "filename", "section"),
    [
        ("junie", "mcp.json", ("mcpServers",)),
        ("kiro", "mcp.json", ("mcpServers",)),
        ("amp", "settings.json", ("amp.mcpServers",)),
        ("factory-droid", "mcp.json", ("mcpServers",)),
        ("roo-code", "mcp.json", ("mcpServers",)),
        ("nanobot", "config.json", ("tools", "mcpServers")),
        ("astrbot", "mcp.json", ("mcpServers",)),
    ],
)
def test_local_mail_server_is_enabled_without_secrets_or_auto_approval(
    client, filename, section
):
    path = ROOT / "integrations" / client / filename
    assert path.is_file(), f"Missing {client} configuration"
    config = json.loads(path.read_text(encoding="utf-8"))
    for key in section:
        assert set(config) == {key}
        config = config[key]
    assert set(config) == {"ma-ru"}
    server = config["ma-ru"]
    assert set(server) <= {
        "command",
        "args",
        "type",
        "disabled",
        "autoApprove",
        "alwaysAllow",
    }
    assert server.get("disabled", False) is False
    assert server.get("type", "stdio") == "stdio"
    assert server.get("autoApprove", []) == server.get("alwaysAllow", []) == []

    launch = StdioServerParameters.model_validate(server)
    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"
    ]["scripts"]
    if client == "astrbot":
        # AstrBot's default launcher allowlist permits Python, but not ma-ru.
        module, entry = scripts["ma-ru"].split(":")
        assert entry == "main"
        assert launch.command == "python"
        assert launch.args == ["-I", "-m", module, "serve"]
    else:
        assert launch.command == "ma-ru"
        assert scripts[launch.command] == "ma_ru.cli:main"
        assert launch.args == ["serve"]
