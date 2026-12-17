import hashlib
import io
import json
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError
from zipfile import ZipFile

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import directory_status
from marketplace_versions import VERSION

REPO = "https://github.com/grebennikovxyz/ma-ru-plugin"


@pytest.fixture
def bundle(tmp_path):
    def create(version=VERSION, name="ma-ru", entry="launch.mjs"):
        path = tmp_path / f"ma-ru-{VERSION}.mcpb"
        with ZipFile(path, "w") as archive:
            archive.writestr(
                "manifest.json",
                json.dumps(
                    {
                        "name": name,
                        "version": version,
                        "server": {"type": "node", "entry_point": entry},
                    }
                ),
            )
            archive.writestr("launch.mjs", "console.log('test')")
        return path

    return create


def test_generate_release_metadata_from_final_bundle(bundle):
    path = bundle()
    process = subprocess.run(
        [sys.executable, SCRIPTS / "registry_manifest.py", path],
        check=False,
        capture_output=True,
        text=True,
    )
    assert process.returncode == 0, process.stderr
    manifest = json.loads(process.stdout)
    assert manifest["name"] == "io.github.grebennikovxyz/ma-ru"
    assert manifest["version"] == VERSION
    assert manifest["repository"]["url"] == REPO
    assert manifest["packages"] == [
        {
            "registryType": "mcpb",
            "identifier": f"{REPO}/releases/download/v{VERSION}/ma-ru-{VERSION}.mcpb",
            "fileSha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "transport": {"type": "stdio"},
        }
    ]


def test_renaming_old_archive_cannot_publish_as_new_release(bundle):
    process = subprocess.run(
        [sys.executable, SCRIPTS / "registry_manifest.py", bundle("0.0.0-stale")],
        check=False,
        capture_output=True,
        text=True,
    )
    assert process.returncode != 0
    assert "MCPB version" in process.stderr
    assert process.stdout == ""


def test_reject_unrelated_package_or_missing_entry_point(bundle):
    import registry_manifest as registry

    with pytest.raises(ValueError, match="MCPB name"):
        registry.generate(bundle(name="other"))
    with pytest.raises(ValueError, match="entry point"):
        registry.generate(bundle(entry="not-found.mjs"))


def test_mcpb_launches_bundled_backend_with_the_published_version(
    tmp_path, monkeypatch
):
    import package
    import registry_manifest

    monkeypatch.setattr(package, "DIST", tmp_path)
    path = package.mcpb_package()
    assert registry_manifest.generate(path)["version"] == VERSION
    with ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["manifest_version"] == "0.3"
        assert manifest["server"]["type"] == "node"
        launch = manifest["server"]["mcp_config"]
        assert launch["command"] == "node"
        assert launch["args"] == ["${__dirname}/launch.mjs", "serve"]
        assert launch["env"]["GREBENNIKOV_PLUGIN_CHANNEL"] == "github"
        assert (
            json.loads(archive.read(".claude-plugin/plugin.json"))["version"] == VERSION
        )
        for name in ("launch.mjs", "pyproject.toml", "README.md", "LICENSE", "NOTICE"):
            assert archive.read(name)
        for source in (package.ROOT / "src/ma_ru").glob("*.py"):
            name = source.relative_to(package.ROOT).as_posix()
            assert archive.read(name) == source.read_bytes()


def test_portable_archive_contains_client_setup_guides(tmp_path, monkeypatch):
    import package

    monkeypatch.setattr(package, "DIST", tmp_path)
    package.package()
    with ZipFile(tmp_path / f"ma-ru-{VERSION}.zip") as archive:
        for name in (
            "docs/mcp-2026-07-28.md",
            "distribution/directories.md",
            "integrations/cursor/mcp.json",
            "integrations/github-copilot/vscode/mcp.json",
        ):
            assert name in archive.namelist()
        for path in (package.ROOT / "integrations").rglob("*"):
            if path.is_file() and path.suffix in {".json", ".md", ".yaml", ".toml"}:
                assert (
                    archive.read(path.relative_to(package.ROOT).as_posix())
                    == path.read_bytes()
                )


def test_directory_check_handles_soft_404_and_unrelated_repository(monkeypatch, capsys):
    def fetch(request, timeout):
        assert request.get_method() == "GET"
        assert request.get_header("Authorization") is None
        url = request.full_url
        if "skills.sh/" in url:
            return io.BytesIO(b"<title>ma-ru</title>404 ma-ru is no longer available")
        if "glama.ai/" in url:
            return io.BytesIO(f'<a href="{REPO}-other">GitHub</a>'.encode())
        if "pickaplugin.com/" in url:
            return io.BytesIO(b'{"plugins":[]}')
        raise HTTPError(url, 503, "", None, None)

    monkeypatch.setenv("GH_TOKEN", "test-only-token")
    monkeypatch.setattr(directory_status, "urlopen", fetch)
    directory_status.main()
    report = capsys.readouterr().out
    assert "skills.sh" in report and "Glama" in report
    assert "confirmed" not in report
    assert "November 26, 2026" in report
    assert "test-only-token" not in report
    assert f"blob/v{VERSION}/distribution/" in report


def test_only_registry_404_allows_first_publication(bundle, monkeypatch):
    import registry_manifest as registry

    expected = registry.generate(bundle())
    for code in (404, 403, 503):

        def fetch(request, timeout, status=code):
            raise HTTPError(request.full_url, status, "", None, None)

        monkeypatch.setattr(registry, "urlopen", fetch)
        if code == 404:
            assert registry.status(expected) == "missing"
        else:
            with pytest.raises(HTTPError):
                registry.status(expected)


def test_registry_rejects_collision_at_same_version(bundle, monkeypatch):
    import registry_manifest as registry

    manifest = registry.generate(bundle())
    remote = json.loads(json.dumps(manifest))

    def fetch(request, timeout):
        assert request.full_url.endswith(
            f"/v0.1/servers/io.github.grebennikovxyz%2Fma-ru/versions/{VERSION}"
        )
        return io.BytesIO(json.dumps({"server": remote}).encode())

    monkeypatch.setattr(registry, "urlopen", fetch)
    assert registry.status(manifest) == "published"
    remote["packages"][0]["fileSha256"] = "0" * 64
    with pytest.raises(ValueError, match="different"):
        registry.status(manifest)


def test_directory_check_confirms_only_matching_sources(monkeypatch, capsys):
    def fetch(request, timeout):
        url = request.full_url
        if "skills.sh/" in url:
            return io.BytesIO(
                f"<code>npx skills add {REPO} --skill ma-ru</code>".encode()
            )
        if "glama.ai/" in url:
            return io.BytesIO(f'<a href="{REPO}">GitHub</a>'.encode())
        if "pickaplugin.com/" in url:
            return io.BytesIO(json.dumps({"plugins": [{"repo": REPO}]}).encode())
        raise HTTPError(url, 404, "", None, None)

    monkeypatch.setattr(directory_status, "urlopen", fetch)
    directory_status.main()
    report = capsys.readouterr().out
    for name in ("Glama", "skills.sh", "PickAPlugin"):
        assert any(name in line and "confirmed" in line for line in report.splitlines())
