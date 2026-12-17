"""Build a portable manifest archive or a self-contained Windows x64 plugin."""

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "ma-ru"
DIST = ROOT / "dist"
VERSION = json.loads((PLUGIN / "plugin.json").read_bytes())["version"]
SUPPORT_FILES = (
    "LICENSE",
    "NOTICE",
    "docs/marketplaces.md",
    "distribution/directories.md",
    "docs/ya-ma-parity-2026-12-14.md",
    "n8n/README.md",
)
FILES = (
    "plugin.json",
    ".codex-plugin/plugin.json",
    "mcp.json",
    ".claude-plugin/plugin.json",
    ".mcp.json",
    "skills/ma-ru/SKILL.md",
    "assets/envelope.svg",
)


def backend_files():
    # Build the same package as the CLI without keeping a second source tree.
    return [
        "pyproject.toml",
        *(
            p.relative_to(ROOT).as_posix()
            for p in sorted((ROOT / "src/ma_ru").glob("*.py"))
        ),
    ]


def runtime_files(archive, runtime, packages):
    for path in runtime.rglob("*"):
        rel = path.relative_to(runtime)
        if (
            rel.parts[0] in {"include", "libs", "Scripts"}
            or rel.parts[:2] == ("Lib", "site-packages")
            or "__pycache__" in rel.parts
            or path.suffix == ".pyc"
        ):
            continue
        if path.is_file():
            archive.write(path, "runtime/" + rel.as_posix())
    for path in packages.rglob("*"):
        rel = path.relative_to(packages)
        if (
            rel.parts[0] in {"Scripts", "bin"}
            or "__pycache__" in rel.parts
            or path.suffix == ".pyc"
            or path.name in {"direct_url.json", "uv_cache.json", "uv_build.json"}
        ):
            continue
        if path.is_file():
            archive.write(path, "runtime/Lib/site-packages/" + rel.as_posix())


def package(runtime=None, *, creator=False):
    DIST.mkdir(exist_ok=True)
    name = f"ma-ru-{VERSION}" + ("-windows-x64" if runtime else "")
    if creator:
        name += "-creator"
    path = DIST / (name + ".zip")
    with tempfile.TemporaryDirectory() as tmp:
        packages = Path(tmp) / "packages"
        if runtime:
            if sys.platform != "win32" or not (runtime / "python.exe").is_file():
                raise SystemExit(
                    "Select a clean uv standalone Windows x64 runtime directory."
                )
            wheel = next(DIST.glob(f"grebennikov_ma_ru-{VERSION}-*.whl"))
            subprocess.run(
                [
                    "uv",
                    "pip",
                    "install",
                    "--python",
                    str(runtime / "python.exe"),
                    "--target",
                    str(packages),
                    "--cache-dir",
                    str(ROOT / ".cache/uv"),
                    "--only-binary",
                    ":all:",
                    str(wheel),
                ],
                check=True,
            )
        with ZipFile(path, "w", ZIP_DEFLATED) as archive:
            for f in FILES:
                content = (PLUGIN / f).read_bytes()
                if f in {"mcp.json", ".mcp.json"}:
                    config = json.loads(content)
                    for server in config["mcpServers"].values():
                        server["env"]["GREBENNIKOV_PLUGIN_CHANNEL"] = (
                            "plugin-creator" if creator else "github"
                        )
                        if not runtime:
                            continue
                        server["command"] = "./runtime/python.exe"
                        server["args"] = [
                            "-I",
                            "-B",
                            "-m",
                            "ma_ru.cli",
                            *server["args"],
                        ]
                    content = json.dumps(config, indent=2).encode()
                archive.writestr(f, content)
            readme = (ROOT / "README.md").read_text(encoding="utf-8")
            archive.writestr("README.md", readme)
            for f in SUPPORT_FILES:
                archive.write(ROOT / f, f)
            if not runtime and not creator:
                protocol_guide = "docs/mcp-2026-07-28.md"
                archive.write(ROOT / protocol_guide, protocol_guide)
                for example in sorted((ROOT / "integrations").rglob("*")):
                    if (
                        example.is_file()
                        and not example.is_symlink()
                        and example.suffix in {".md", ".json", ".yaml", ".yml", ".toml"}
                    ):
                        archive.write(example, example.relative_to(ROOT).as_posix())
                for f in (
                    "openclaw.plugin.json",
                    "package.json",
                    "openclaw.js",
                    "launch.mjs",
                ):
                    archive.write(PLUGIN / f, f)
                for f in backend_files():
                    archive.write(ROOT / f, f)
            if runtime:
                runtime_files(archive, runtime, packages)
                archive.writestr(
                    "connect.cmd",
                    '@echo off\r\n"%~dp0runtime\\python.exe" -I -B -m ma_ru.cli connect\r\nif errorlevel 1 pause\r\n',
                )
    print(path.name)


def mcpb_package():
    """Package the Node launcher and Python backend for MCPB desktop clients."""
    DIST.mkdir(exist_ok=True)
    path = DIST / f"ma-ru-{VERSION}.mcpb"
    metadata = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_bytes())
    manifest = {
        "manifest_version": "0.3",
        "name": "ma-ru",
        "display_name": "Ma-Ru",
        "version": VERSION,
        "description": metadata["description"],
        "author": metadata["author"],
        "license": metadata["license"],
        "repository": {"type": "git", "url": metadata["repository"]},
        "server": {
            "type": "node",
            "entry_point": "launch.mjs",
            "mcp_config": {
                "command": "node",
                "args": ["${__dirname}/launch.mjs", "serve"],
                "env": {"GREBENNIKOV_PLUGIN_CHANNEL": "github"},
            },
        },
    }
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, indent=2))
        for name in ("launch.mjs", ".claude-plugin/plugin.json"):
            archive.write(PLUGIN / name, name)
        for name in ("LICENSE", "NOTICE", "README.md", *backend_files()):
            archive.write(ROOT / name, name)
    return path


def clawhub_package():
    """ClawHub accepts one bundle manifest. Package the Claude-format entrypoint."""
    import io
    import tarfile

    path = DIST / f"ma-ru-{VERSION}-clawhub.tgz"
    with tarfile.open(path, "w:gz", format=tarfile.USTAR_FORMAT) as archive:
        metadata = json.dumps(
            {
                "name": "@grebennikovxyz/ma-ru",
                "version": VERSION,
                "license": "Apache-2.0",
            }
        ).encode()
        entry = tarfile.TarInfo("package/package.json")
        entry.size = len(metadata)
        archive.addfile(entry, io.BytesIO(metadata))
        config = json.loads((PLUGIN / "openclaw.plugin.json").read_bytes())[
            "mcpServers"
        ]
        config["ma-ru"].update(
            type="stdio",
            args=["${CLAUDE_PLUGIN_ROOT}/launch.mjs", "serve"],
            env={"GREBENNIKOV_PLUGIN_CHANNEL": "clawhub-plugins"},
        )
        metadata = json.dumps({"mcpServers": config}, indent=2).encode()
        entry = tarfile.TarInfo("package/.mcp.json")
        entry.size = len(metadata)
        archive.addfile(entry, io.BytesIO(metadata))
        for name in (
            ".claude-plugin/plugin.json",
            "launch.mjs",
            "assets/envelope.svg",
            "skills/ma-ru/SKILL.md",
        ):
            archive.add(PLUGIN / name, arcname="package/" + name, recursive=False)
        for name in ("README.md", *SUPPORT_FILES, *backend_files()):
            archive.add(ROOT / name, arcname="package/" + name, recursive=False)
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--windows-runtime", type=Path)
    parser.add_argument(
        "--creator",
        action="store_true",
        help="Build the private Plugin Creator overlay",
    )
    args = parser.parse_args()
    if args.creator:
        package(creator=True)
        raise SystemExit
    package()
    clawhub_package()
    from registry_manifest import generate

    metadata = generate(mcpb_package())
    (DIST / "server.json").write_text(
        json.dumps(metadata, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    if args.windows_runtime:
        package(args.windows_runtime.resolve())
    with (DIST / "SHA256SUMS.txt").open("w", encoding="utf-8", newline="\n") as sums:
        for path in sorted(DIST.iterdir()):
            if path.name == "server.json" or (
                VERSION in path.name
                and path.suffix in {".zip", ".whl", ".tgz", ".mcpb"}
            ):
                with path.open("rb") as f:
                    sums.write(
                        f"{hashlib.file_digest(f, 'sha256').hexdigest()}  {path.name}\n"
                    )
