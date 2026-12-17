"""Publish or verify one immutable GitHub release artifact on ClawHub."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from marketplace_versions import PLUGIN, ROOT, VERSION

OWNER = "grebennikovxyz"
REPO = f"{OWNER}/ma-ru-plugin"
PACKAGE = f"@{OWNER}/ma-ru"
SKILL = PLUGIN / "skills/ma-ru"
REGISTRY = "https://clawhub.ai"
LATEST_RELEASE = f"https://api.github.com/repos/{REPO}/releases/latest"


def read_json(url):
    request = Request(
        url,
        headers={
            "User-Agent": f"Ma-Ru/{VERSION} (+https://github.com/{REPO})",
            "Accept": "application/json",
        },
    )
    if url == LATEST_RELEASE and (token := os.environ.get("GH_TOKEN")):
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    # Only retry idempotent reads. An upload may already be pending moderation.
    delays = iter((5, 15))
    while True:
        try:
            with urlopen(request, timeout=25) as reply:
                return json.load(reply)
        except (URLError, TimeoutError, ConnectionError) as error:
            delay = next(delays, None)
            if delay is None:
                raise
            if isinstance(error, HTTPError):
                if error.code not in (408, 500, 502, 503, 504):
                    raise
                error.close()
            time.sleep(delay)


def published(channel, archive):
    if channel == "skill":
        path = f"/skills/ma-ru/versions/{VERSION}?ownerHandle={OWNER}"
    else:
        path = f"/packages/{quote(PACKAGE, safe='')}/versions/{VERSION}/artifact"
    try:
        data = read_json(f"{REGISTRY}/api/v1{path}")
    except HTTPError as error:
        if error.code == 404:
            return False
        raise
    if channel == "skill":
        expected = {
            item.relative_to(SKILL).as_posix(): hashlib.sha256(
                item.read_bytes()
            ).hexdigest()
            for item in SKILL.rglob("*")
            if item.is_file()
        }
        files = data["version"]["files"]
        match = data["version"]["version"] == VERSION and expected == {
            f["path"]: f["sha256"] for f in files
        }
    else:
        with archive.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        match = (
            data["package"]["name"] == PACKAGE
            and data["version"] == VERSION
            and data["artifact"]["sha256"] == digest
        )
    if not match:
        raise SystemExit(f"ClawHub {channel} {VERSION} exists with different content.")
    return True


def package_state():
    data = read_json(
        f"{REGISTRY}/api/v1/packages/{quote(PACKAGE, safe='')}/versions/{VERSION}/publication"
    )
    if data.get("name") != PACKAGE or data.get("version") != VERSION:
        raise SystemExit("Unexpected ClawHub package or version.")
    if data.get("state") not in ("published", "pending", "absent"):
        raise SystemExit("Check the ClawHub publication attempt before retrying.")
    return data["state"]


def wait_for_public(channel, archive):
    deadline = time.monotonic() + 30 * 60
    while True:
        if published(channel, archive):
            print(f"Verified public {channel} {VERSION}")
            return
        if channel == "package":
            package_state()  # Stop promptly if the registry rejects the attempt.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SystemExit(
                "Registry has not made this version public. Check moderation, then rerun the job."
            )
        time.sleep(min(30, remaining))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("channel", choices=("skill", "package"))
    parser.add_argument(
        "--archive", type=Path, default=ROOT / "dist" / f"ma-ru-{VERSION}-clawhub.tgz"
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    tag = f"v{VERSION}"
    commit = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    if not args.dry_run:
        if os.environ.get("GITHUB_REF") != f"refs/tags/{tag}":
            raise SystemExit("Publish from the matching release tag.")
        if read_json(LATEST_RELEASE)["tag_name"] != tag:
            raise SystemExit(
                "Only the latest stable GitHub release can update the latest registry tag."
            )
        if published(args.channel, args.archive):
            print(f"Verified public {args.channel} {VERSION}")
            return
        if args.channel == "package" and package_state() != "absent":
            print(
                "ClawHub already has this version. Waiting for the verified artifact."
            )
            return wait_for_public(args.channel, args.archive)

    if args.channel == "skill":
        cmd = [
            "skill",
            "publish",
            str(SKILL),
            "--slug",
            "ma-ru",
            "--name",
            "Ma-Ru",
            "--categories",
            "communication,productivity",
            "--topics",
            "email,mailru,mcp",
            "--source-path",
            SKILL.relative_to(ROOT).as_posix(),
        ]
    else:
        cmd = [
            "package",
            "publish",
            str(args.archive),
            "--family",
            "bundle-plugin",
            "--name",
            PACKAGE,
            "--display-name",
            "Ma-Ru",
            "--source-path",
            PLUGIN.relative_to(ROOT).as_posix(),
        ]
    cmd.extend(
        [
            "--version",
            VERSION,
            "--owner",
            OWNER,
            "--changelog",
            f"https://github.com/{REPO}/releases/tag/{tag}",
            "--source-repo",
            REPO,
            "--source-commit",
            commit,
            "--source-ref",
            f"refs/tags/{tag}",
        ]
    )
    if args.dry_run:
        cmd.append("--dry-run")
    executable = shutil.which("clawhub")
    if not executable:
        raise SystemExit("Install clawhub@0.27.0 to run the publisher.")
    env = os.environ.copy()
    env.pop("GH_TOKEN", None)
    subprocess.run([executable, *cmd], check=True, cwd=ROOT, env=env)
    if not args.dry_run:
        wait_for_public(args.channel, args.archive)


if __name__ == "__main__":
    main()
