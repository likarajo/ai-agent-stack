"""Issue Tracker MCP server, built with the official MCP Python SDK.

A small server that exposes three kinds of things any MCP host can discover:

* tools     - actions a model can call (create / list / get / update / comment / close)
* resources - data a host can read (``issues://all``, ``issues://{id}``, ``issues://stats``)
* prompts   - reusable templates (``triage``, ``weekly_summary``, ``bug_report``)

Run it over stdio (what Cursor, Claude Desktop and the demo client do)::

    python -m issue_tracker.server

Never ``print()`` to stdout in here: over stdio, stdout *is* the protocol channel.
Anything you want to log must go to stderr.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable
from typing import Any, Literal, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError

from issue_tracker import __version__
from issue_tracker.store import IssueNotFound, IssueStore, ValidationError

F = TypeVar("F", bound=Callable[..., Any])

Status = Literal["open", "in_progress", "closed"]
Priority = Literal["low", "medium", "high", "critical"]

SERVER_NAME = "issue-tracker"

mcp = MCPServer(
    name=SERVER_NAME,
    version=__version__,
    instructions=(
        "A simple issue tracker. Use list_issues to find issues (filter by status, label, assignee, "
        "priority), get_issue for one issue with its comments, create_issue / update_issue / add_comment "
        "/ close_issue to change things. Read issues://stats for an overview. "
        "Statuses: open, in_progress, closed. Priorities: low, medium, high, critical."
    ),
)

_store: IssueStore | None = None


def get_store() -> IssueStore:
    """Open the store lazily so ``ISSUE_TRACKER_DB`` is read when the server actually starts."""
    global _store
    if _store is None:
        _store = IssueStore()
    return _store


def set_store(store: IssueStore | None) -> None:
    """Swap the store (used by the tests to point the server at a temp database)."""
    global _store
    _store = store


def expected_errors(fn: F) -> F:
    """Turn the store's "you asked for something invalid" errors into MCP ``ToolError``.

    The client then gets a normal tool result with ``is_error=True`` and a readable message, so
    a model can read it and fix its call. Any other exception is a real bug: the SDK hides its
    text from the client and logs the traceback on stderr.
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (ValidationError, IssueNotFound) as exc:
            raise ToolError(str(exc)) from exc

    return wrapper  # type: ignore[return-value]


# --------------------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------------------


@mcp.tool()
@expected_errors
def create_issue(
    title: str,
    description: str = "",
    priority: Priority = "medium",
    labels: list[str] | None = None,
    assignee: str | None = None,
) -> dict[str, Any]:
    """Create a new issue. It starts with status "open".

    Args:
        title: Short summary, 1-200 characters.
        description: Longer details, steps to reproduce, context.
        priority: One of low, medium, high, critical.
        labels: Free-form tags such as ["bug", "login"]. Stored lowercase, de-duplicated.
        assignee: Who owns it (optional).
    """
    return get_store().create_issue(title, description, priority, labels, assignee)


@mcp.tool()
@expected_errors
def list_issues(
    status: Status | None = None,
    label: str | None = None,
    assignee: str | None = None,
    priority: Priority | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """List issues, oldest first. Every filter is optional and filters combine with AND.

    Args:
        status: Only issues with this status (open, in_progress, closed).
        label: Only issues carrying this label (case-insensitive).
        assignee: Only issues assigned to exactly this person.
        priority: Only issues with this priority.
        limit: Maximum number of issues to return (1-1000).
    """
    issues = get_store().list_issues(status, label, assignee, priority, limit)
    return {"count": len(issues), "issues": issues}


@mcp.tool()
@expected_errors
def get_issue(issue_id: int) -> dict[str, Any]:
    """Get one issue by id, including its comments. Errors if the id does not exist."""
    return get_store().get_issue(issue_id)


@mcp.tool()
@expected_errors
def update_issue(
    issue_id: int,
    title: str | None = None,
    description: str | None = None,
    status: Status | None = None,
    priority: Priority | None = None,
    assignee: str | None = None,
    labels: list[str] | None = None,
) -> dict[str, Any]:
    """Change fields on an issue. Only the fields you pass are changed.

    Pass assignee="" to clear the assignee. Passing labels replaces the whole label list.
    At least one field must be provided.
    """
    return get_store().update_issue(issue_id, title, description, status, priority, assignee, labels)


@mcp.tool()
@expected_errors
def add_comment(issue_id: int, body: str, author: str = "anonymous") -> dict[str, Any]:
    """Add a comment to an issue and return the updated issue (with all comments).

    Args:
        issue_id: The issue to comment on.
        body: The comment text. Must not be empty.
        author: Who is commenting.
    """
    return get_store().add_comment(issue_id, body, author)


@mcp.tool()
@expected_errors
def close_issue(issue_id: int, comment: str | None = None, author: str = "anonymous") -> dict[str, Any]:
    """Close an issue, optionally leaving a closing comment. Errors if it is already closed."""
    return get_store().close_issue(issue_id, comment, author)


# --------------------------------------------------------------------------------------
# Resources: data the host can read
# --------------------------------------------------------------------------------------


@mcp.resource("issues://all", name="all_issues", mime_type="application/json")
def all_issues_resource() -> str:
    """Every issue (without comments), as a JSON array."""
    return json.dumps(get_store().list_issues(limit=1000), indent=2)


@mcp.resource("issues://stats", name="issue_stats", mime_type="application/json")
def issue_stats_resource() -> str:
    """Counts by status, priority and label, plus unassigned open issues."""
    return json.dumps(get_store().stats(), indent=2)


@mcp.resource("issues://{id}", name="issue", mime_type="application/json")
def issue_resource(id: int) -> str:  # noqa: A002 - the URI template variable is called {id}
    """One issue, with comments, as JSON. Example URI: issues://1"""
    try:
        return json.dumps(get_store().get_issue(id), indent=2)
    except IssueNotFound as exc:
        raise ResourceNotFoundError(str(exc)) from exc


# --------------------------------------------------------------------------------------
# Prompts: reusable templates the host can offer to the user
# --------------------------------------------------------------------------------------


@mcp.prompt()
@expected_errors
def triage(issue_id: int) -> str:
    """Ask the model to triage one issue: priority, labels, owner and next step."""
    issue = get_store().get_issue(issue_id)
    return (
        f"Triage issue #{issue['id']} in our issue tracker.\n\n"
        f"Current state:\n{json.dumps(issue, indent=2)}\n\n"
        "Decide and explain briefly:\n"
        "1. Is the priority right (low, medium, high, critical)?\n"
        "2. Which labels fit?\n"
        "3. Who should own it, and what is the very next step?\n\n"
        "If a change is needed, apply it with the update_issue tool, then leave a short add_comment "
        "explaining the triage decision."
    )


@mcp.prompt()
def weekly_summary(days: int = 7) -> str:
    """Ask the model to write a short status report for the last N days."""
    store = get_store()
    activity = store.recent_activity(days)

    def lines(issues: list[dict[str, Any]]) -> str:
        return "\n".join(f"- #{i['id']} [{i['priority']}] {i['title']} ({i['status']})" for i in issues) or "- none"

    return (
        f"Write a concise status report of our issue tracker for the last {days} days.\n\n"
        f"Created:\n{lines(activity['created'])}\n\n"
        f"Closed:\n{lines(activity['closed'])}\n\n"
        f"Discussed (new comments):\n{lines(activity['commented'])}\n\n"
        f"Overall counts:\n{json.dumps(store.stats(), indent=2)}\n\n"
        "Structure: a one-sentence headline, then Highlights, Risks (high/critical issues still open or "
        "unassigned), and Suggested focus for next week."
    )


@mcp.prompt()
def bug_report(summary: str, steps: str = "", expected: str = "", actual: str = "") -> str:
    """Ask the model to turn rough notes into a well-formed bug issue, then file it."""
    return (
        "Turn these notes into a clear bug report and file it with the create_issue tool.\n\n"
        f"Summary: {summary}\n"
        f"Steps to reproduce: {steps or '(not provided - ask or infer carefully)'}\n"
        f"Expected: {expected or '(not provided)'}\n"
        f"Actual: {actual or '(not provided)'}\n\n"
        'Use a title under 80 characters, put the steps / expected / actual in the description, add the label '
        '"bug", and pick a priority (low, medium, high, critical) that matches the impact. '
        "Before creating it, call list_issues with label=\"bug\" and mention any likely duplicate."
    )


def main() -> None:
    # stdio transport: the usual way local hosts (Cursor, Claude Desktop) launch a server.
    mcp.run()


if __name__ == "__main__":
    main()
