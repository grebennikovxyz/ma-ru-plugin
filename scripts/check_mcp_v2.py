"""Probe Ma-Ru stdio and Streamable HTTP with the official MCP 2.x client."""

import argparse
import asyncio
import json
import os
import secrets
import subprocess
import tempfile
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path

import httpx2
from mcp import Client, ClientSession, MCPError, StdioServerParameters, stdio_client
from mcp.client.stdio import get_default_environment
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parents[1]
SERVER_PYTHON = (
    ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
)
MODERN = "2026-07-28"
LEGACY = "2025-11-25"

# Windows Known Folder APIs may ignore HOME and LOCALAPPDATA. Point the actual
# database at an empty directory and suppress the launch of delivery/update jobs.
BOOTSTRAP = """
import logging, sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
from ma_ru import accounts, cli
accounts.DATA = Path.cwd() / 'profile'
cli.start_background = lambda: None
logging.disable(logging.WARNING)
"""

# Like serve-http, terminate HTTP on loopback only. Bind before advertising the
# port to avoid the check-then-bind race. EOF on stdin requests a clean shutdown.
GATEWAY = """
import os, socket, threading, uvicorn
from ma_ru import remote
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    app = remote.application(f'https://127.0.0.1:{port}', os.environ.pop('PROBE_TOKEN'))
    config = uvicorn.Config(app, proxy_headers=False, access_log=False, log_level='error')
    gateway = uvicorn.Server(config)
    def stop_on_eof():
        sys.stdin.buffer.read(1)
        gateway.should_exit = True
    threading.Thread(target=stop_on_eof, daemon=True).start()
    sock.listen()
    print(port, flush=True)
    gateway.run(sockets=[sock])
"""


def profile_env(work):
    return dict.fromkeys(
        ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME"), str(work)
    )


def server(python, work, action):
    return StdioServerParameters(
        command=str(python),
        args=["-I", "-B", "-c", BOOTSTRAP + "cli.main()", str(ROOT / "src"), action],
        cwd=work,
        env=profile_env(work),
    )


@asynccontextmanager
async def gateway(python, work):
    token = secrets.token_urlsafe(32)
    env = get_default_environment() | profile_env(work)
    child = await asyncio.create_subprocess_exec(
        str(python),
        "-I",
        "-B",
        "-c",
        BOOTSTRAP + GATEWAY,
        str(ROOT / "src"),
        cwd=work,
        env=env | {"PROBE_TOKEN": token},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        port = int(await asyncio.wait_for(child.stdout.readline(), 30))
        url = f"http://127.0.0.1:{port}/mcp"
        async with httpx2.AsyncClient(trust_env=False, timeout=25) as http:
            if (await http.post(url, json={})).status_code != 401:
                raise RuntimeError("gateway accepted an unauthenticated request")
            http.headers["Authorization"] = f"Bearer {token}"
            yield http, url
    finally:
        child.stdin.close()
        try:
            await asyncio.wait_for(child.wait(), 10)
        except TimeoutError:
            child.kill()
            await child.wait()
            raise
        if child.returncode:
            raise RuntimeError(f"test gateway exited with {child.returncode}")


async def discover(transport):
    """Observe the probe separately: the auto client hides the fallback reason."""
    async with (
        transport as (reader, writer),
        ClientSession(reader, writer, read_timeout_seconds=25) as session,
    ):
        try:
            result = await session.discover()
        except MCPError as error:
            if error.code not in {-32600, -32601, -32602}:
                raise
            return {"error": error.code}
        if MODERN not in result.supported_versions or result.capabilities.tools is None:
            raise RuntimeError(
                "server/discover did not advertise the expected version and tools"
            )
        return {"supportedVersions": result.supported_versions}


async def check_client(action, params, mode, expected):
    async with Client(params, mode=mode, read_timeout_seconds=25) as client:
        negotiated = client.protocol_version
        used_discover = client.session.discover_result is not None
        used_initialize = client.session.initialize_result is not None
        if (
            negotiated != expected
            or used_discover != (negotiated == MODERN)
            or used_initialize != (negotiated == LEGACY)
        ):
            raise RuntimeError(f"{mode} negotiated {negotiated}, expected {expected}")
        if client.server_capabilities.tools is None:
            raise RuntimeError("server does not expose tools")

        tools = set()
        cursor = None
        for _ in range(100):
            page = await client.list_tools(cursor=cursor)
            for tool in page.tools:
                if tool.name in tools:
                    raise RuntimeError(f"duplicate tool: {tool.name}")
                tools.add(tool.name)
            cursor = page.next_cursor
            if cursor is None:
                break
        else:
            raise RuntimeError("tools/list did not terminate")

        if not {"list_accounts", "read_message", "search_messages"} <= tools:
            raise RuntimeError("missing mail tools")
        result = await client.call_tool("list_accounts", {})
        if result.is_error or json.loads(result.content[0].text)["accounts"] != []:
            raise RuntimeError("list_accounts did not return an empty test profile")
        print(
            json.dumps(
                {
                    "action": action,
                    "mode": mode,
                    "version": negotiated,
                    "handshake": "server/discover" if used_discover else "initialize",
                    "tools": len(tools),
                    "accounts": 0,
                }
            ),
            flush=True,
        )
        return tools


def report_versions(python):
    client_version = version("mcp")
    if not client_version.startswith("2."):
        raise RuntimeError(
            "run this script with the separate MCP 2.x client environment"
        )
    server_version = subprocess.check_output(
        [
            str(python),
            "-I",
            "-c",
            "from importlib.metadata import version; print(version('mcp'))",
        ],
        text=True,
        timeout=15,
    ).strip()
    print(json.dumps({"client": client_version, "server": server_version}), flush=True)


async def check(python, expect):
    local = set(json.loads((ROOT / "scripts/stdio_only.json").read_bytes()))
    catalogs = {}
    versions = {}
    for action in ("serve", "serve-read"):
        with tempfile.TemporaryDirectory() as tmp:
            probe = await discover(stdio_client(server(python, Path(tmp), action)))
        print(json.dumps({"action": action, "server/discover": probe}), flush=True)
        expected = LEGACY if "error" in probe else MODERN
        with tempfile.TemporaryDirectory() as tmp:
            auto = await check_client(
                action, server(python, Path(tmp), action), "auto", expected
            )
        with tempfile.TemporaryDirectory() as tmp:
            legacy = await check_client(
                action, server(python, Path(tmp), action), "legacy", LEGACY
            )
        if auto != legacy:
            raise RuntimeError(f"{action} tool sets differ: {sorted(auto ^ legacy)}")
        if ("send_email" in auto) != (action == "serve"):
            raise RuntimeError(f"wrong mail access scope for {action}")
        if (auto & local) != (local if action == "serve" else set()):
            raise RuntimeError(f"wrong local tool scope for {action}")
        versions[action] = expected
        catalogs[action] = auto

    with tempfile.TemporaryDirectory() as tmp:
        async with gateway(python, Path(tmp)) as (http, url):
            statuses = []

            async def observe(response):
                if response.request.headers.get("mcp-method") == "server/discover":
                    statuses.append(response.status_code)

            http.event_hooks["response"].append(observe)
            probe = await discover(streamable_http_client(url, http_client=http))
            if not statuses:
                raise RuntimeError("no HTTP discovery request")
            print(
                json.dumps(
                    {
                        "action": "http",
                        "server/discover": probe,
                        "http_status": statuses[-1],
                    }
                ),
                flush=True,
            )
            expected = LEGACY if "error" in probe else MODERN
            for mode in ("auto", "legacy"):
                transport = streamable_http_client(url, http_client=http)
                tools = await check_client(
                    "http", transport, mode, expected if mode == "auto" else LEGACY
                )
                if tools != catalogs["serve"] - local:
                    raise RuntimeError(
                        "HTTP must expose the shared tools and exclude local-only tools"
                    )
            versions["http"] = expected

    if expect != "auto" and set(versions.values()) != {expect}:
        raise RuntimeError(f"negotiated {versions}, required {expect}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-python", type=Path, default=SERVER_PYTHON)
    parser.add_argument("--expect", choices=["auto", MODERN, LEGACY], default="auto")
    args = parser.parse_args()
    server_python = args.server_python.absolute()
    report_versions(server_python)
    asyncio.run(check(server_python, args.expect))
