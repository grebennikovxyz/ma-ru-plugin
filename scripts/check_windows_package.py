import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile


async def verify(folder):
    import tkinter

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    from ma_ru.accounts import vault

    assert tkinter.Tcl().eval("info patchlevel")
    assert vault().priority > 0
    config = json.loads((folder / "mcp.json").read_bytes())
    for entry in config["mcpServers"].values():
        command = (folder / entry["command"]).resolve()
        assert command == Path(sys.executable).resolve()
        # Exercise the packaged entry point with an empty store. A normal serve
        # invocation also resumes real pending sends for the current OS user.
        args = entry["args"]
        assert args == ["-I", "-B", "-m", "ma_ru.cli", "serve"]
        bootstrap = (
            "import sys,runpy; from pathlib import Path; import ma_ru.accounts as a; "
            "import ma_ru.updates as u; u.start=lambda:None; a.DATA=Path(sys.argv.pop(1)); runpy.run_module('ma_ru.cli',run_name='__main__')"
        )
        params = StdioServerParameters(
            command=str(command),
            args=["-I", "-B", "-c", bootstrap, str(folder / "qa-data"), "serve"],
            env={
                "LOCALAPPDATA": str(folder / "qa-data"),
                "XDG_STATE_HOME": str(folder / "qa-data"),
            },
        )
        async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
            await session.initialize()
            names = {tool.name for tool in (await session.list_tools()).tools}
            catalog = (
                Path(__file__).resolve().parents[1] / "n8n/nodes/MaRu/catalog.json"
            )
            local = Path(__file__).with_name("stdio_only.json")
            assert names == set(json.loads(catalog.read_bytes())) | set(
                json.loads(local.read_bytes())
            ) | {"whats_new"}
            assert {
                "begin_mailbox_connection",
                "apply_bulk_labels",
                "run_routing_rule",
                "acknowledge_routing_rule",
                "search_message_ids",
                "poll_new",
                "prepare_reply",
                "mailbox_overview",
                "poll_mailboxes",
                "set_folder_rule",
                "route_attachments",
                "read_message",
                "modify_messages",
                "send_email",
                "cancel_send",
                "lazy_run",
                "version_status",
                "update_draft",
                "lazy_confirm_trash",
                "edit_queued_email",
                "cleanup_folder",
                "resolve_recipient",
                "export_mail_memory",
            } <= names
            print(f"Standalone plugin returned {len(names)} tools.")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        asyncio.run(verify(Path(sys.argv[1])))
    else:
        root = Path(__file__).resolve().parents[1]
        version = json.loads((root / "plugins/ma-ru/plugin.json").read_bytes())[
            "version"
        ]
        archive = root / "dist" / f"ma-ru-{version}-windows-x64.zip"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "Ma Ru QA"
            with ZipFile(archive) as z:
                assert not any(p.endswith("direct_url.json") for p in z.namelist())
                assert {
                    "connect.cmd",
                    "runtime/LICENSE.txt",
                    "assets/envelope.svg",
                    "NOTICE",
                } <= set(z.namelist())
                z.extractall(folder)
            subprocess.run(
                [folder / "runtime/python.exe", "-I", "-B", __file__, folder],
                check=True,
                timeout=90,
            )
