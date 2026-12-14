import asyncio
from pathlib import Path

from mcp.server.fastmcp import FastMCP


def test_n8n_description_keeps_the_full_first_paragraph(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "n8n/scripts"))
    import export_catalog

    tools = FastMCP("Fixture")

    @tools.tool()
    def confirm_page() -> dict:
        """Check Mail.ru and user.uid... Confirm only
        after processing the full batch.

        Extended details for the agent.
        """
        return {}

    monkeypatch.setattr(export_catalog, "mcp", tools)
    catalog = asyncio.run(export_catalog.export())
    assert catalog["confirm_page"]["description"] == (
        "Check Mail.ru and user.uid... Confirm only after processing the full batch."
    )
