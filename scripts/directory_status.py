"""Build a maintainer handoff for external directories that require human review."""

import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from marketplace_versions import VERSION
from registry_manifest import REPO, URL

release = f"{REPO}/releases/tag/v{VERSION}"
slug = REPO.removeprefix("https://github.com/")
glama = f"https://glama.ai/mcp/servers/{slug}"
skills = f"https://skills.sh/{slug}/ma-ru"


def read(url):
    request = Request(url, headers={"User-Agent": f"Ma-Ru/{VERSION} (+{REPO})"})
    with urlopen(request, timeout=15) as response:
        return response.read().decode("utf-8")


def pickaplugin():
    try:
        plugins = json.loads(read("https://pickaplugin.com/catalog.json"))["plugins"]
        for entry in plugins:
            if entry.get("repo", "").lower().rstrip("/") == REPO.lower():
                return "PickAPlugin source confirmed. Its editors refresh their public sources daily."
        return "PickAPlugin has not listed the repository yet. The initial email was submitted on November 26, 2026. Track its review without submitting duplicates."
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return "PickAPlugin's public catalog could not be checked. Verify the repository link before contacting the editors."


def listing(url, marker):
    try:
        if marker in read(url):
            return "source confirmed. Check the copy against this release."
    except HTTPError as error:
        if error.code != 404:
            return f"check unavailable (HTTP {error.code})."
    except (OSError, UnicodeError):
        return "check unavailable."
    return "no matching source verified at this URL. Check manually."


def main():
    print(f"""[Release v{VERSION}]({release}) · [Distribution and review instructions]({REPO}/blob/v{VERSION}/docs/marketplaces.md)

- Claude Code and Codex read the bundled manifests from the repository. The release workflow checks both before building.
- ClawHub plugin and standalone skill publication each have a separate job. Check both jobs and their public verification.
- {pickaplugin()}
- [ ] Verify [MCP Registry v{VERSION}]({URL}) with `python scripts/registry_manifest.py dist/ma-ru-{VERSION}.mcpb --status`. Only `published` verifies the package and digest.
- [skills.sh]({skills}) — {listing(skills, f"npx skills add {REPO} --skill ma-ru</code>")} Do not generate artificial installs.
- [Glama]({glama}) — {listing(glama, f'href="{REPO}"')}
- [ ] Review [submission copy and links]({REPO}/blob/v{VERSION}/distribution/directories.md) for Glama, MCP.so and Awesome MCP Servers. Check open requests and existing entries before any submission. Update the existing listing if needed.
- [ ] Update the existing private Ma-Ru plugin through Plugin Creator using `ma-ru-{VERSION}-creator.zip` built by `python scripts/package.py --creator`. Confirm the version on the existing plugin.
- [ ] For an approved OpenAI desktop publisher, review changes and upload the new ZIP in the [submission portal](https://platform.openai.com/plugins) when required. Record the review or publication receipt. Keep this item pending if the organization has not been allowlisted.
""")


if __name__ == "__main__":
    main()
