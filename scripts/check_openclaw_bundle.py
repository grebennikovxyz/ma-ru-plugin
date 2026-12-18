"""Check fresh and offline starts in separate, disposable Linux profiles."""

import asyncio
import json
import os
import shutil
import sys
import tarfile
import tempfile
from datetime import timedelta
from pathlib import Path
from zipfile import ZipFile

from marketplace_versions import ROOT, VERSION
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def verify(kind):
    if sys.platform != "linux":
        raise SystemExit(
            "Use Linux to isolate both XDG data and the credentials profile."
        )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        home = root / "clean home"
        home.mkdir(mode=0o700)
        bundle = root / "package"
        if kind == "MCPB":
            with ZipFile(ROOT / "dist" / f"ma-ru-{VERSION}.mcpb") as archive:
                archive.extractall(bundle)
            manifest = json.loads((bundle / "manifest.json").read_bytes())
            entry = manifest["server"]["mcp_config"]
            placeholder = "${__dirname}"
        else:
            with tarfile.open(
                ROOT / "dist" / f"ma-ru-{VERSION}-clawhub.tgz"
            ) as archive:
                archive.extractall(root, filter="data")
            entry = json.loads((bundle / ".mcp.json").read_bytes())["mcpServers"][
                "ma-ru"
            ]
            placeholder = "${CLAUDE_PLUGIN_ROOT}"
        args = [s.replace(placeholder, str(bundle)) for s in entry["args"]]
        expected = set(json.loads((ROOT / "n8n/nodes/MaRu/catalog.json").read_bytes()))
        expected.add("whats_new")
        expected.update(json.loads((ROOT / "scripts/stdio_only.json").read_bytes()))
        node = shutil.which(entry["command"])
        assert node
        env = {
            **entry["env"],
            "HOME": str(home),
            "XDG_DATA_HOME": str(home / "data"),
            "XDG_STATE_HOME": str(home / "state"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "PATH": os.environ["PATH"],
        }
        for offline in (False, True):
            if offline:
                env.update(UV_OFFLINE="true", PATH=str(home))
            params = StdioServerParameters(command=node, args=args, env=env)
            async with (
                stdio_client(params) as (reader, writer),
                ClientSession(
                    reader, writer, read_timeout_seconds=timedelta(minutes=4)
                ) as session,
            ):
                await session.initialize()
                assert {t.name for t in (await session.list_tools()).tools} == expected
                result = await session.call_tool("list_accounts", {})
                assert (
                    not result.isError
                    and json.loads(result.content[0].text)["accounts"] == []
                )
                assert (
                    home / "data/MaRuMailPlugin/runtime" / VERSION / "bin/ma-ru"
                ).is_file()
                print(f"{kind} offline={offline}: {len(expected)} tools, empty profile")


if __name__ == "__main__":
    for kind in ("OpenClaw", "MCPB"):
        asyncio.run(verify(kind))
