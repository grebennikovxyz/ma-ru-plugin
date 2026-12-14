import asyncio
import json
from uuid import uuid4

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from ma_ru import accounts, remote


def test_rule_gateway_exposes_only_the_bound_rule(env):
    account, _ = env
    target = str(uuid4())
    app = remote.rule_server(account.email, target)
    names = {t.name for t in asyncio.run(app.list_tools())}
    assert names == {
        "routing_rule_status",
        "run_routing_rule",
        "acknowledge_routing_rule",
    }

    async def check():
        result = await app.call_tool(
            "routing_rule_status", {"account": account.email, "rule_id": target}
        )
        assert json.loads(result[0].text)["rules"] == []
        for name, args in (
            ("routing_rule_status", {"account": account.email}),
            (
                "routing_rule_status",
                {"account": "other@example.org", "rule_id": target},
            ),
            ("run_routing_rule", {"account": account.email, "rule_id": str(uuid4())}),
            (
                "run_routing_rule",
                {
                    "account": account.email,
                    "rule_id": target,
                    "receipt": "a",
                    "decisions": [{"uid": 1, "skip_calendar": True}],
                },
            ),
            (
                "acknowledge_routing_rule",
                {
                    "account": account.email,
                    "rule_id": target,
                    "receipt": "a",
                    "skip_missing_uids": [1],
                },
            ),
        ):
            with pytest.raises(ToolError, match="владельц"):
                await app.call_tool(name, args)

    asyncio.run(check())
    with pytest.raises(accounts.Problem):
        remote.rule_server(account.email, "")


def test_rule_service_requires_separate_token_and_avoids_full_background(monkeypatch):
    from ma_ru import cli

    origin = "https://mailbox.example.org"
    target = str(uuid4())
    rule = {"rule_account": "qa@example.org", "rule_id": target}
    monkeypatch.setenv("MA_RU_MCP_TOKEN", "a" * 43)
    monkeypatch.setenv("MA_RU_RULE_TOKEN", "a" * 43)
    starts = []
    monkeypatch.setattr(cli, "start_background", lambda: pytest.fail("full server"))
    monkeypatch.setattr(remote.uvicorn, "run", lambda app, **opts: starts.append(opts))
    with pytest.raises(accounts.Problem):
        remote.serve(origin, 8765, rule_id=target)
    with pytest.raises(accounts.Problem):
        remote.serve(origin, 8765, **rule)
    assert not starts
    monkeypatch.setenv("MA_RU_RULE_TOKEN", "b" * 43)
    remote.serve(origin, 8765, **rule)
    assert len(starts) == 1 and starts[0]["host"] == "127.0.0.1"
