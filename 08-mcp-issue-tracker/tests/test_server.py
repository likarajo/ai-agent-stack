"""Exercise the MCP server in-process (no subprocess): tool/resource/prompt registration and calls."""

from __future__ import annotations

import asyncio
import json

import pytest
from mcp.server.mcpserver.exceptions import ResourceError, ToolError

from issue_tracker.server import mcp

pytestmark = pytest.mark.usefixtures("server_store")


async def call(name, **args):
    """Call a tool and return its structured result (what a client receives)."""
    result = await mcp.call_tool(name, args)
    return result.structured_content if hasattr(result, "structured_content") else result


def test_registered_tools_resources_prompts():
    async def _run():
        tools = {t.name: t for t in await mcp.list_tools()}
        assert set(tools) == {
            "create_issue",
            "list_issues",
            "get_issue",
            "update_issue",
            "add_comment",
            "close_issue",
        }
        for tool in tools.values():
            assert tool.description  # every tool is documented
        schema = tools["create_issue"].input_schema
        assert schema["required"] == ["title"]
        assert schema["properties"]["priority"]["enum"] == ["low", "medium", "high", "critical"]
        assert {r.name for r in await mcp.list_resources()} == {"all_issues", "issue_stats"}
        assert [t.uri_template for t in await mcp.list_resource_templates()] == ["issues://{id}"]
        assert {p.name for p in await mcp.list_prompts()} == {"triage", "weekly_summary", "bug_report"}

    asyncio.run(_run())


def test_tool_flow():
    async def _run():
        created = await call("create_issue", title="Bug A", priority="high", labels=["bug"], assignee="asha")
        assert created["id"] == 1 and created["status"] == "open"
        await call("create_issue", title="Feature B", labels=["feature"])
        listed = await call("list_issues", label="bug")
        assert listed["count"] == 1 and listed["issues"][0]["title"] == "Bug A"
        assert (await call("list_issues", status="closed"))["count"] == 0
        assert (await call("get_issue", issue_id=1))["assignee"] == "asha"
        updated = await call("update_issue", issue_id=1, status="in_progress")
        assert updated["status"] == "in_progress"
        commented = await call("add_comment", issue_id=1, body="looking", author="ben")
        assert commented["comments"][0]["author"] == "ben"
        closed = await call("close_issue", issue_id=1, comment="fixed")
        assert closed["status"] == "closed" and len(closed["comments"]) == 2

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("tool", "args", "message"),
    [
        ("create_issue", {"title": ""}, "title must not be empty"),
        ("create_issue", {"title": "x", "priority": "urgent"}, "priority"),
        ("list_issues", {"status": "done"}, "status"),
        ("get_issue", {"issue_id": 99}, "Issue 99 not found"),
        ("update_issue", {"issue_id": 1}, "Nothing to update"),
        ("add_comment", {"issue_id": 1, "body": " "}, "must not be empty"),
        ("close_issue", {"issue_id": 99}, "Issue 99 not found"),
    ],
)
def test_validation_errors(tool, args, message):
    async def _run():
        await call("create_issue", title="seed")
        with pytest.raises(ToolError, match=message):
            await call(tool, **args)

    asyncio.run(_run())


def test_resources():
    async def _run():
        await call("create_issue", title="One", labels=["bug"])
        await call("create_issue", title="Two")
        await call("add_comment", issue_id=1, body="hi")

        async def read(uri):
            contents = list(await mcp.read_resource(uri))
            return json.loads(contents[0].content)

        assert [i["title"] for i in await read("issues://all")] == ["One", "Two"]
        one = await read("issues://1")
        assert one["title"] == "One" and one["comments"][0]["body"] == "hi"
        stats = await read("issues://stats")
        assert stats["total"] == 2 and stats["by_status"]["open"] == 2 and stats["by_label"] == {"bug": 1}
        with pytest.raises(ResourceError, match="Issue 99 not found"):
            await read("issues://99")

    asyncio.run(_run())


def test_prompts():
    async def _run():
        await call("create_issue", title="Login hangs", priority="high")
        triage = await mcp.get_prompt("triage", {"issue_id": 1})
        text = triage.messages[0].content.text
        assert "Login hangs" in text and "update_issue" in text
        weekly = await mcp.get_prompt("weekly_summary", {"days": 7})
        assert "Login hangs" in weekly.messages[0].content.text and "last 7 days" in weekly.messages[0].content.text
        bug = await mcp.get_prompt("bug_report", {"summary": "Export fails", "steps": "Click export"})
        text = bug.messages[0].content.text
        assert "Export fails" in text and "Click export" in text and "create_issue" in text

    asyncio.run(_run())
