"""Generate MCP Registry metadata or verify one immutable, versioned listing."""

import argparse
import hashlib
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

from marketplace_versions import VERSION

REPO = "https://github.com/grebennikovxyz/ma-ru-plugin"
NAME = "io.github.grebennikovxyz/ma-ru"
URL = f"https://registry.modelcontextprotocol.io/v0.1/servers/{NAME.replace('/', '%2F')}/versions/{VERSION}"


def generate(bundle: Path) -> dict:
    if bundle.name != f"ma-ru-{VERSION}.mcpb":
        raise ValueError(f"Expected ma-ru-{VERSION}.mcpb")
    with bundle.open("rb") as stream:
        with ZipFile(stream) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            if manifest.get("name") != "ma-ru":
                raise ValueError("MCPB name must be ma-ru")
            if manifest.get("version") != VERSION:
                raise ValueError(f"MCPB version must be {VERSION}")
            if manifest["server"]["entry_point"] not in archive.namelist():
                raise ValueError("Missing MCPB server entry point")
        stream.seek(0)
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        "name": NAME,
        "title": "Ma-Ru",
        "description": "Search Mail.ru and IMAP mailboxes, manage folders and draft replies with per-account permissions.",
        "version": VERSION,
        "repository": {"source": "github", "url": REPO},
        "packages": [
            {
                "registryType": "mcpb",
                "identifier": f"{REPO}/releases/download/v{VERSION}/{bundle.name}",
                "fileSha256": digest,
                "transport": {"type": "stdio"},
            }
        ],
    }


def status(expected: dict) -> str:
    request = Request(URL, headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=20) as response:
            remote = json.load(response)["server"]
    except HTTPError as exc:
        if exc.code == 404:
            return "missing"
        raise
    if (
        remote["name"] != NAME
        or remote["version"] != VERSION
        or remote["repository"]["url"] != REPO
        or remote["packages"] != expected["packages"]
    ):
        raise ValueError("MCP Registry already contains different release metadata")
    return "published"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument(
        "--status", action="store_true", help="GET the exact registry version"
    )
    args = parser.parse_args()
    try:
        metadata = generate(args.bundle)
        print(status(metadata) if args.status else json.dumps(metadata, indent=2))
    except (OSError, BadZipFile, ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"MCP Registry: {error}") from error
