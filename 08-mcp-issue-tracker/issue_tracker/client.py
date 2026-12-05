"""A stdio MCP client that discovers the issue-tracker server and calls it end to end.

There is no model and there are no API keys here. In a real host (Cursor, Claude Desktop, an
agent) a model would read the discovered tool list and choose the calls. This client is plain
code that always makes the same calls, so you can watch the protocol on its own.

Roles (same words as the MCP docs):
    host   - the AI app you work in. None here; this script stands in for it.
    client - lives inside the host and talks to ONE server. That is ``ClientSession`` below.
    server - wraps a real system and describes what it offers: ``issue_tracker.server``.

Usage::

    python -m issue_tracker.client                  # temp database, deleted afterwards
    python -m issue_tracker.client --db ./my.db     # keep the data in a file you choose
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from issue_tracker.store import DB_ENV_VAR

MODULE_ROOT = Path(__file__).resolve().parents[1]


def _child_env(db_path: str | Path) -> dict[str, str]:
    """Env for the spawned server: full parent env, plus the database path and PYTHONPATH.

    ``StdioServerParameters.env`` is merged over a small default set, so we pass ``os.environ``
    (the same pattern as ``04-mcp/client/demo.py``). PYTHONPATH must include this module's
    directory so ``python -m issue_tracker.server`` works without an editable install.
    """
    import os

    env = {**os.environ, DB_ENV_VAR: str(db_path)}
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(MODULE_ROOT), existing) if part
    )
    return env


def server_params(db_path: str | Path) -> StdioServerParameters:
    """How to launch the server: same Python, ``-m issue_tracker.server``, database via env var."""
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "issue_tracker.server"],
        env=_child_env(db_path),
        cwd=str(MODULE_ROOT),
    )


@asynccontextmanager
async def connect(db_path: str | Path) -> AsyncIterator[ClientSession]:
    """Spawn the server as a child process, open a session and run the initialize handshake."""
    async with stdio_client(server_params(db_path)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


# ------------------------------------------------------------------------------------------
# Small helpers
# ------------------------------------------------------------------------------------------


def heading(text: str) -> None:
    print(f"\n=== {text} ===")


def tool_payload(result: Any) -> Any:
    """Return the structured JSON a tool produced, or the error text if ``is_error``."""
    if result.is_error:
        return result.content[0].text if result.content else "error"
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


async def call(session: ClientSession, name: str, arguments: dict[str, Any], *, quiet: bool = False) -> Any:
    """Call a tool, print a one-line summary, return the payload (error text if it failed)."""
    result = await session.call_tool(name, arguments)
    payload = tool_payload(result)
    if not quiet:
        shown = ", ".join(f"{k}={v!r}" for k, v in arguments.items())
        if result.is_error:
            short = "\n".join(ln for ln in str(payload).splitlines() if "errors.pydantic.dev" not in ln)
            print(f"  call_tool {name}({shown})\n    -> ERROR: {short}")
        else:
            print(f"  call_tool {name}({shown})\n    -> {summarize(payload)}")
    return payload


def summarize(payload: Any) -> str:
    if isinstance(payload, dict) and "issues" in payload:
        items = ", ".join(f"#{i['id']} {i['title']!r} [{i['status']}/{i['priority']}]" for i in payload["issues"])
        return f"{payload['count']} issue(s): {items or '-'}"
    if isinstance(payload, dict) and "id" in payload and "title" in payload:
        extra = f", {len(payload['comments'])} comment(s)" if payload.get("comments") else ""
        return (
            f"#{payload['id']} {payload['title']!r} status={payload['status']} priority={payload['priority']} "
            f"assignee={payload['assignee']} labels={payload['labels']}{extra}"
        )
    return json.dumps(payload)


def first_text(contents: Any) -> str:
    return contents[0].text


# ------------------------------------------------------------------------------------------
# The demo
# ------------------------------------------------------------------------------------------


async def discover(session: ClientSession) -> dict[str, list[str]]:
    """Step 1: ask the server what it offers. Nothing here is hard-coded on the client side."""
    heading("1. Discover: what does this server offer?")
    info = await session.initialize()  # already done in connect(); returns the cached handshake result
    print(f"Server: {info.server_info.name} {info.server_info.version or ''} (protocol {info.protocol_version})")
    tools = (await session.list_tools()).tools
    resources = (await session.list_resources()).resources
    templates = (await session.list_resource_templates()).resource_templates
    prompts = (await session.list_prompts()).prompts

    print(f"Tools ({len(tools)}):  actions a model can call")
    for t in tools:
        props = (t.input_schema or {}).get("properties", {})
        required = set((t.input_schema or {}).get("required", []))
        args = ", ".join(f"{k}{'' if k in required else '?'}" for k in props)
        first_line = (t.description or "").strip().splitlines()[0] if t.description else ""
        print(f"  - {t.name}({args})\n      {first_line}")
    print(f"Resources ({len(resources)}):  data the host can read")
    for r in resources:
        print(f"  - {r.uri}  [{r.mime_type}]  {r.description or ''}")
    print(f"Resource templates ({len(templates)}):  parameterised data")
    for tpl in templates:
        print(f"  - {tpl.uri_template}  [{tpl.mime_type}]  {tpl.description or ''}")
    print(f"Prompts ({len(prompts)}):  reusable templates")
    for p in prompts:
        pargs = ", ".join(f"{a.name}{'' if a.required else '?'}" for a in (p.arguments or []))
        print(f"  - {p.name}({pargs})  {p.description or ''}")
    return {
        "tools": [t.name for t in tools],
        "resources": [str(r.uri) for r in resources],
        "resource_templates": [t.uri_template for t in templates],
        "prompts": [p.name for p in prompts],
    }


async def demo(session: ClientSession) -> dict[str, Any]:
    """Run the full walkthrough against a connected session. Returns facts the tests check."""
    discovered = await discover(session)

    heading("2. Tools: create issues")
    a = await call(session, "create_issue", {
        "title": "Login page hangs after SSO redirect",
        "description": "After the SSO redirect the spinner never stops.",
        "priority": "high", "labels": ["bug", "login"], "assignee": "asha",
    })
    b = await call(session, "create_issue", {
        "title": "Add dark mode", "priority": "low", "labels": ["feature", "ui"],
    })
    c = await call(session, "create_issue", {
        "title": "Password reset email is slow", "priority": "medium", "labels": ["bug", "email"], "assignee": "ben",
    })

    heading("3. Tools: list and filter")
    await call(session, "list_issues", {})
    await call(session, "list_issues", {"label": "bug"})
    await call(session, "list_issues", {"priority": "high"})
    await call(session, "list_issues", {"assignee": "ben", "status": "open"})

    heading("4. Tools: get, update, comment")
    await call(session, "get_issue", {"issue_id": a["id"]})
    await call(session, "update_issue", {"issue_id": a["id"], "status": "in_progress", "priority": "critical"})
    await call(session, "update_issue", {"issue_id": b["id"], "assignee": "cleo"})
    await call(session, "add_comment", {"issue_id": a["id"], "body": "Reproduced on Safari 17.", "author": "asha"})
    await call(session, "add_comment", {"issue_id": a["id"], "body": "Fix is in review.", "author": "ben"})

    heading("5. Tools: validation errors come back as results, not crashes")
    errors = {
        "bad_priority": await call(session, "create_issue", {"title": "x", "priority": "urgent"}),
        "empty_title": await call(session, "create_issue", {"title": "   "}),
        "missing_issue": await call(session, "get_issue", {"issue_id": 9999}),
        "no_fields": await call(session, "update_issue", {"issue_id": a["id"]}),
    }

    heading("6. Resources: read data by URI")
    all_text = first_text((await session.read_resource("issues://all")).contents)
    print(f"  issues://all     -> {len(json.loads(all_text))} issues")
    one_text = first_text((await session.read_resource(f"issues://{a['id']}")).contents)
    one = json.loads(one_text)
    print(f"  issues://{a['id']}       -> #{one['id']} {one['title']!r} with {len(one['comments'])} comments")
    stats_text = first_text((await session.read_resource("issues://stats")).contents)
    print(f"  issues://stats   -> {json.dumps(json.loads(stats_text))}")
    try:
        await session.read_resource("issues://9999")
        missing_resource = "no error"
    except Exception as exc:  # protocol-level error for an unknown resource
        missing_resource = str(exc)
        print(f"  issues://9999    -> error as expected: {missing_resource}")

    heading("7. Prompts: fetch ready-made templates")
    triage = await session.get_prompt("triage", {"issue_id": str(a["id"])})
    print(f"  triage(issue_id={a['id']}) -> {len(triage.messages)} message(s), first lines:")
    for line in first_text([triage.messages[0].content]).splitlines()[:3]:
        print(f"    | {line}")
    weekly = await session.get_prompt("weekly_summary", {"days": "7"})
    print("  weekly_summary(days=7) -> first lines:")
    for line in first_text([weekly.messages[0].content]).splitlines()[:6]:
        print(f"    | {line}")
    bug = await session.get_prompt("bug_report", {"summary": "Export button does nothing", "steps": "Click Export"})
    print("  bug_report(summary=...) -> first lines:")
    for line in first_text([bug.messages[0].content]).splitlines()[:4]:
        print(f"    | {line}")

    heading("8. Tools: close")
    closed = await call(session, "close_issue", {"issue_id": c["id"], "comment": "Fixed by queue tuning."})
    again = await call(session, "close_issue", {"issue_id": c["id"]})
    final = await call(session, "list_issues", {"status": "closed"}, quiet=True)
    print(f"  closed issues now: {[i['id'] for i in final['issues']]}")
    stats_after = json.loads(first_text((await session.read_resource("issues://stats")).contents))
    print(f"  stats after: {json.dumps(stats_after['by_status'])}")

    print("\nDone. Every step above went over the MCP protocol on stdio.")
    return {
        "discovered": discovered,
        "created_ids": [a["id"], b["id"], c["id"]],
        "errors": errors,
        "missing_resource": missing_resource,
        "closed": closed,
        "closed_again": again,
        "stats_after": stats_after,
        "triage_text": first_text([triage.messages[0].content]),
        "weekly_text": first_text([weekly.messages[0].content]),
        "bug_text": first_text([bug.messages[0].content]),
    }


async def amain(db: str | None) -> None:
    if db:
        async with connect(db) as session:
            await demo(session)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            print(f"(using a throwaway database in {tmp})")
            async with connect(Path(tmp) / "demo.db") as session:
                await demo(session)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--db", help="SQLite file to use (default: a temporary database that is deleted)")
    args = parser.parse_args()
    asyncio.run(amain(args.db))


if __name__ == "__main__":
    main()
