import hashlib
import json
import sys
import tarfile
from pathlib import Path
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import clawhub_release as release
import marketplace_versions


def test_checkout_matches_marketplaces():
    marketplace_versions.synchronize()


def test_only_github_release_check_receives_the_actions_token(monkeypatch):
    import io

    seen = []

    def inspect(request, timeout):
        seen.append((request.get_header("Authorization"), dict(request.headers)))
        return io.BytesIO(b"{}")

    monkeypatch.setenv("GH_TOKEN", "fixture")
    monkeypatch.setattr(release, "urlopen", inspect)
    release.read_json(f"https://api.github.com/repos/{release.REPO}/releases/latest")
    release.read_json(f"{release.REGISTRY}/api/v1/skills/ma-ru")
    assert [auth for auth, _ in seen] == ["Bearer fixture", None]
    # urllib copies regular headers when following redirects.
    assert all("Authorization" not in headers for _, headers in seen)


def test_channel_metadata_for_manual_and_creator_archives(tmp_path, monkeypatch):
    from zipfile import ZipFile

    import package

    monkeypatch.setattr(package, "DIST", tmp_path)
    for creator, channel in ((True, "plugin-creator"), (False, "github")):
        package.package(creator=creator)
        suffix = "-creator" if creator else ""
        with ZipFile(tmp_path / f"ma-ru-{package.VERSION}{suffix}.zip") as archive:
            for name in (".mcp.json", "mcp.json"):
                entry = json.loads(archive.read(name))["mcpServers"]["ma-ru"]
                assert entry["env"]["GREBENNIKOV_PLUGIN_CHANNEL"] == channel


def test_clawhub_bootstraps_the_bundled_server_without_a_global_cli(
    tmp_path, monkeypatch
):
    import package

    monkeypatch.setattr(package, "DIST", tmp_path)
    with tarfile.open(package.clawhub_package()) as bundle:
        entry = json.load(bundle.extractfile("package/.mcp.json"))["mcpServers"][
            "ma-ru"
        ]
        assert entry["command"] == "node"
        assert entry["env"]["GREBENNIKOV_PLUGIN_CHANNEL"] == "clawhub-plugins"
        assert entry["args"] == ["${CLAUDE_PLUGIN_ROOT}/launch.mjs", "serve"]
        assert bundle.extractfile("package/launch.mjs").read()
        for source in (package.ROOT / "src/ma_ru").glob("*.py"):
            path = source.relative_to(package.ROOT).as_posix()
            assert bundle.extractfile("package/" + path).read() == source.read_bytes()
        assert (
            bundle.extractfile("package/pyproject.toml").read()
            == (package.ROOT / "pyproject.toml").read_bytes()
        )
        assert "package/openclaw.plugin.json" not in bundle.getnames()


@pytest.mark.parametrize("channel", ["package", "skill"])
def test_retry_verifies_the_existing_public_artifact(channel, tmp_path, monkeypatch):
    skill = tmp_path / "SKILL.md"
    skill.write_bytes(b"example")
    digest = hashlib.sha256(skill.read_bytes()).hexdigest()
    monkeypatch.setattr(release, "SKILL", tmp_path)
    data = (
        {
            "version": {
                "version": release.VERSION,
                "files": [{"path": "SKILL.md", "sha256": digest}],
            }
        }
        if channel == "skill"
        else {
            "version": release.VERSION,
            "package": {"name": release.PACKAGE},
            "artifact": {"sha256": digest},
        }
    )
    monkeypatch.setattr(release, "read_json", lambda url: data)
    assert release.published(channel, skill)
    skill.write_bytes(b"changed")
    with pytest.raises(SystemExit, match="different content"):
        release.published(channel, skill)


def test_only_http_404_means_absent(monkeypatch, tmp_path):
    for code in (404, 403, 503):

        def unavailable(url, status=code):
            raise HTTPError(url, status, "", None, None)

        monkeypatch.setattr(release, "read_json", unavailable)
        if code == 404:
            assert not release.published("skill", tmp_path)
        else:
            with pytest.raises(HTTPError):
                release.published("skill", tmp_path)
