import asyncio
from uuid import UUID

import pytest
from conftest import apply_approved_label
from mcp import types
from mcp.shared.memory import create_connected_server_and_client_session

from ma_ru import accounts, mail, server


def test_single_mcp_label_requires_consent_for_apply_and_undo(env):
    account, box = env
    box.add()
    job = server.preview_label(account.email, mail.Filter(), "orders")["job_id"]
    replies = iter(["decline", "accept", "decline", "accept"])
    prompts = []

    async def approve(ctx, params):
        prompts.append(params.message)
        action = next(replies)
        return types.ElicitResult(
            action=action,
            content={"apply_labels": True} if action == "accept" else None,
        )

    async def exercise():
        async with create_connected_server_and_client_session(
            server.mcp, elicitation_callback=approve
        ) as session:
            for undo in (False, True):
                args = {"account": account.email, "job_id": job, "undo": undo}
                assert (await session.call_tool("apply_label", args)).isError
                assert server.label_status(account.email, UUID(job))["counts"] == {
                    ("added" if undo else "pending"): 1
                }
                for _ in range(2):
                    result = await session.call_tool("apply_label", args)
                    assert not result.isError, result
                assert server.label_status(account.email, UUID(job))["counts"] == {
                    ("undone" if undo else "added"): 1
                }

    asyncio.run(exercise())
    assert len(prompts) == 4 and all("orders" in p and "INBOX" in p for p in prompts)


def test_single_selection_caps_matching_messages_and_expires(env, monkeypatch):
    account, box = env
    box.add()
    job = server.preview_label(account.email, mail.Filter(), "orders")["job_id"]
    with accounts.database() as db:
        db.execute("UPDATE label_consent SET expires=0 WHERE job=?", (job,))
    with pytest.raises(accounts.Problem, match="устарела"):
        apply_approved_label(account.email, UUID(job))
    monkeypatch.setattr(mail, "matching_uids", lambda *_: iter(range(1, 5002)))
    with pytest.raises(accounts.Problem, match="5000"):
        server.preview_label(account.email, mail.Filter(), "orders")
