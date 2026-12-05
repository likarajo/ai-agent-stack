"""End to end: spawn the real server as a subprocess and talk to it over stdio with the real client."""

from __future__ import annotations

import asyncio
import json

from mcp import ClientSession
from mcp.client.stdio import stdio_client

from issue_tracker.client import connect, demo, server_params


def test_discovery_over_stdio(tmp_path):
    async def _run():
        async with connect(tmp_path / "e2e.db") as session:
            assert {t.name for t in (await session.list_tools()).tools} == {
                "create_issue",
                "list_issues",
                "get_issue",
                "update_issue",
                "add_comment",
                "close_issue",
            }
            assert {str(r.uri) for r in (await session.list_resources()).resources} == {
                "issues://all",
                "issues://stats",
            }
            assert [t.uri_template for t in (await session.list_resource_templates()).resource_templates] == [
                "issues://{id}"
            ]
            assert {p.name for p in (await session.list_prompts()).prompts} == {
                "triage",
                "weekly_summary",
                "bug_report",
            }

    asyncio.run(_run())


def test_full_demo_walkthrough(tmp_path, capsys):
    async def _run():
        async with connect(tmp_path / "demo.db") as session:
            return await demo(session)

    facts = asyncio.run(_run())
    assert facts["created_ids"] == [1, 2, 3]
    assert set(facts["errors"]) == {"bad_priority", "empty_title", "missing_issue", "no_fields"}
    assert all(isinstance(v, str) for v in facts["errors"].values())  # error text, not payloads
    assert "not found" in facts["missing_resource"]
    assert facts["closed"]["status"] == "closed"
    assert "already closed" in facts["closed_again"]
    assert facts["stats_after"]["by_status"] == {"open": 1, "in_progress": 1, "closed": 1}
    assert "Login page hangs" in facts["triage_text"]
    assert "Export button does nothing" in facts["bug_text"]
    assert "Every step above went over the MCP protocol" in capsys.readouterr().out


def test_data_persists_in_the_database_file(tmp_path):
    async def _run():
        db = tmp_path / "persist.db"
        async with connect(db) as session:
            await session.call_tool("create_issue", {"title": "Survives restarts"})
        async with connect(db) as session:  # a brand-new server process, same file
            result = await session.call_tool("list_issues", {})
            assert result.structured_content["issues"][0]["title"] == "Survives restarts"

    asyncio.run(_run())


def test_stdout_is_protocol_only(tmp_path):
    """Regression guard: the server must not print stray text to stdout (it would corrupt the protocol)."""

    async def _run():
        params = server_params(tmp_path / "x.db")
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                info = await session.initialize()
                assert info.server_info.name == "issue-tracker"
                res = await session.read_resource("issues://stats")
                assert json.loads(res.contents[0].text)["total"] == 0

    asyncio.run(_run())
