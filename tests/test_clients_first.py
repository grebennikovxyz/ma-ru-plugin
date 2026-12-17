"""Verify the client-specific stdio contracts without using a personal profile."""

import json
import tomllib
from pathlib import Path

import pytest
from mcp import StdioServerParameters

ROOT = Path(__file__).resolve().parents[1] / "integrations"


@pytest.mark.parametrize(
    ("example", "section", "executable", "settings"),
    [
        ("hermes-agent/config.yaml", "mcp_servers", "command", {}),
        ("pi/mcp.json", "mcpServers", "command", {}),
        ("gemini-cli/settings.json", "mcpServers", "command", {"trust": False}),
        (
            "github-copilot/mcp-config.json",
            "mcpServers",
            "command",
            {"type": "stdio", "tools": ["*"]},
        ),
        ("github-copilot/vscode/mcp.json", "servers", "command", {"type": "stdio"}),
        ("cursor/mcp.json", "mcpServers", "command", {"type": "stdio"}),
        (
            "goose/config.yaml",
            "extensions",
            "cmd",
            {
                "type": "stdio",
                "name": "ma-ru",
                "enabled": True,
                "env_keys": [],
                "envs": {},
            },
        ),
        ("openhands/mcp.json", "mcpServers", "command", {"transport": "stdio"}),
    ],
)
def test_local_example_starts_only_ma_ru_without_credentials(
    example, section, executable, settings
):
    path = ROOT / example
    assert path.is_file()
    # Both YAML snippets use YAML's JSON-compatible flow style.
    config = json.loads(path.read_text(encoding="utf-8"))
    assert set(config) == {section}
    assert set(config[section]) == {"ma-ru"}
    server = config[section]["ma-ru"]
    launch = StdioServerParameters(
        command=server.pop(executable), args=server.pop("args")
    )
    scripts = tomllib.loads(
        (ROOT.parent / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["scripts"]
    assert scripts[launch.command] == "ma_ru.cli:main"
    assert launch.args == ["serve"]
    # No inherited secret names, credentials, external endpoints or auto-approval.
    assert server == settings


def test_gemini_extension_uses_the_released_launcher_without_auto_approval():
    root = ROOT.parent
    path = root / "gemini-extension.json"
    assert path.is_file()
    manifest = json.loads(path.read_text(encoding="utf-8"))
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert manifest["version"] == project["project"]["version"]
    assert manifest["name"] == "ma-ru"
    assert manifest["mcpServers"] == {
        "ma-ru": {
            "command": "node",
            "args": ["${extensionPath}/plugins/ma-ru/launch.mjs", "serve"],
        }
    }
    assert (root / "plugins/ma-ru/launch.mjs").is_file()
