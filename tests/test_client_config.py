import asyncio
import json
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ma_ru import cli

EXAMPLES = {
    "amp": "amp/settings.json",
    "astrbot": "astrbot/mcp.json",
    "copilot": "github-copilot/mcp-config.json",
    "cursor": "cursor/mcp.json",
    "droid": "factory-droid/mcp.json",
    "gemini": "gemini-cli/settings.json",
    "goose": "goose/config.yaml",
    "hermes": "hermes-agent/config.yaml",
    "junie": "junie/mcp.json",
    "kiro": "kiro/mcp.json",
    "nanobot": "nanobot/config.json",
    "openhands": "openhands/mcp.json",
    "pi": "pi/mcp.json",
    "roo": "roo-code/mcp.json",
}


def generate(monkeypatch, capsys, client, *options):
    def unexpected_launch():
        pytest.fail("Printing a configuration must not register a mailbox launch")

    monkeypatch.setattr(cli, "record_launch", unexpected_launch)
    monkeypatch.setattr(sys, "argv", ["ma-ru", "client-config", client, *options])
    cli.main()
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("client", EXAMPLES)
@pytest.mark.parametrize(
    ("options", "mode"), [((), "serve-read"), (("--full",), "serve")]
)
def test_generated_config_preserves_client_schema_and_limits_access(
    client, options, mode, tmp_path, monkeypatch, capsys
):
    example = Path(__file__).resolve().parents[1] / "integrations" / EXAMPLES[client]
    expected = json.loads(example.read_text(encoding="utf-8"))
    python = str(tmp_path / "Моя почта #1" / "python.exe")
    monkeypatch.setattr(sys, "executable", python)
    monkeypatch.chdir(tmp_path)
    config = generate(monkeypatch, capsys, client, *options)

    sections = expected.get("tools", expected)
    server = next(iter(sections.values()))["ma-ru"]
    server["cmd" if client == "goose" else "command"] = python
    server["args"] = ["-I", "-m", "ma_ru.cli", mode]
    assert config == expected
    assert not list(tmp_path.iterdir())


def test_generated_server_starts_outside_checkout_with_read_only_tools(
    tmp_path, monkeypatch, capsys
):
    server = generate(monkeypatch, capsys, "astrbot")["mcpServers"]["ma-ru"]
    assert Path(server["command"]).is_absolute()
    assert server["command"] == sys.executable
    assert server["args"] == ["-I", "-m", "ma_ru.cli", "serve-read"]
    params = StdioServerParameters(cwd=tmp_path, **server)

    async def discover():
        async with (
            asyncio.timeout(30),
            stdio_client(params) as (reader, writer),
            ClientSession(reader, writer) as session,
        ):
            await session.initialize()
            return {tool.name for tool in (await session.list_tools()).tools}

    names = asyncio.run(discover())
    assert {"list_accounts", "read_message", "search_messages"} <= names
    assert names.isdisjoint({"send_email", "modify_messages", "poll_new"})
