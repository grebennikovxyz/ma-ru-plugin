import asyncio
import concurrent.futures
import json
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from ma_ru import cli, server, updates
from ma_ru.plugin_catalog import catalog


def test_current_version_has_release_notes():
    import tomllib
    from pathlib import Path

    project = Path(__file__).resolve().parents[1] / "pyproject.toml"
    assert updates.CHANGES.get(
        tomllib.loads(project.read_text("utf-8"))["project"]["version"]
    )


@pytest.fixture()
def version(monkeypatch):
    value = ["0.6.0"]
    monkeypatch.setattr(catalog, "installed", lambda: value[0])
    cli.record_launch()
    return value


def test_release_summary_is_always_available_and_only_a_direct_question_claims_note(
    version,
):
    async def exercise():
        async with create_connected_server_and_client_session(server.mcp) as session:

            async def ask(direct):
                response = await session.call_tool(
                    "whats_new", {"direct_question": direct}
                )
                assert not response.isError, response
                return json.loads(response.content[0].text)

            first = await ask(True)
            assert first["changes"] and "author_note" not in first
            version[0] = "0.6.1"
            cli.record_launch()
            assert "author_note" not in await ask(False)
            for result in (server.list_accounts(), server.version_status()):
                assert "boosty" not in json.dumps(result).lower()
            http = SimpleNamespace(request_context=SimpleNamespace(request=object()))
            assert "author_note" not in server.whats_new(http, True)
            second = await ask(True)
            assert "boosty.to/grebennikov.xyz" in second["author_note"]
            assert second["installed"] == "0.6.1"
            assert "author_note" not in await ask(True)

    asyncio.run(exercise())


def test_shared_limit_merges_updates_and_downgrades_never_rearm(version, monkeypatch):
    now = [1800000000]
    monkeypatch.setattr(updates.time, "time", lambda: now[0])
    version[0] = "0.7.0"
    cli.record_launch()
    with concurrent.futures.ThreadPoolExecutor(5) as pool:
        assert (
            sum(bool(r) for r in pool.map(lambda _: updates.author_fields(), range(8)))
            == 1
        )
    for item in ("0.7.1", "0.8.0"):
        version[0] = item
        cli.record_launch()
    now[0] += 7 * 86400 - 1
    assert not updates.author_fields()
    now[0] += 1
    assert "Антон Гребенников" in updates.author_fields()["author_note"]
    for item in ("0.6.0", "0.8.0"):
        version[0] = item
        cli.record_launch()
    now[0] += 7 * 86400
    assert not updates.author_fields()


def test_only_interactive_status_and_updates_and_persistent_opt_out(
    version, monkeypatch, capsys
):
    def run(*args, tty=True):
        monkeypatch.setattr(sys, "argv", ["ma-ru", *args])
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            monkeypatch.setattr(stream, "isatty", lambda: tty)
        cli.main()
        out, err = capsys.readouterr()
        json.loads(out)
        return err

    version[0] = "0.6.1"
    assert not run("status", tty=False)
    assert "Boosty" in run("status")
    assert not run("status")
    assert not run("updates", "--no-author")
    version[0] = "0.7.0"
    monkeypatch.setattr(updates.time, "time", lambda: 2100000000)
    assert not run("status")
    assert not run("updates", "--author")
    assert not run("status")
    version[0] = "0.8.0"
    monkeypatch.setattr(updates, "fetch", lambda: "0.8.0")
    monkeypatch.setattr(catalog, "refresh_channels", lambda *_: None)
    assert "Boosty" in run("updates", "--check")


def test_upgrade_from_legacy_profile_needs_existing_state(monkeypatch):
    monkeypatch.setattr(catalog, "installed", lambda: "0.6.0")
    with closing(catalog.database()) as db, db:
        db.execute("INSERT INTO preferences VALUES('first_launch','new')")
    catalog.record_launch(True)
    assert updates.author_fields()
    assert not updates.author_fields()
