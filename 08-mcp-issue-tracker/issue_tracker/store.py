"""SQLite issue store (stdlib ``sqlite3`` only).

This is the "real system" the MCP server wraps. It knows nothing about MCP, so it
can be unit tested on its own and reused behind any other interface (a REST API,
a CLI, ...).

The database path comes from the ``ISSUE_TRACKER_DB`` environment variable and
defaults to ``./issues.db`` in the current working directory.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DB_ENV_VAR = "ISSUE_TRACKER_DB"
DEFAULT_DB_PATH = "issues.db"

STATUSES = ("open", "in_progress", "closed")
PRIORITIES = ("low", "medium", "high", "critical")

SCHEMA = """
CREATE TABLE IF NOT EXISTS issues (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'open',
    priority    TEXT NOT NULL DEFAULT 'medium',
    assignee    TEXT,
    labels      TEXT NOT NULL DEFAULT '[]',   -- JSON array of strings
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    closed_at   TEXT
);
CREATE TABLE IF NOT EXISTS comments (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_id   INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    author     TEXT NOT NULL,
    body       TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class ValidationError(ValueError):
    """The caller sent something invalid (bad status, empty title, ...)."""


class IssueNotFound(LookupError):
    """No issue with the requested id."""

    def __init__(self, issue_id: int) -> None:
        super().__init__(f"Issue {issue_id} not found")
        self.issue_id = issue_id


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def default_db_path() -> str:
    return os.environ.get(DB_ENV_VAR) or DEFAULT_DB_PATH


def _clean_labels(labels: list[str] | None) -> list[str]:
    if labels is None:
        return []
    if not isinstance(labels, list) or not all(isinstance(x, str) for x in labels):
        raise ValidationError("labels must be a list of strings")
    cleaned: list[str] = []
    for label in labels:
        label = label.strip().lower()
        if not label:
            raise ValidationError("labels must not contain empty strings")
        if label not in cleaned:
            cleaned.append(label)
    return cleaned


def _check_choice(name: str, value: str, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ValidationError(f"Invalid {name} {value!r}; must be one of: {', '.join(allowed)}")
    return value


def _check_title(title: str) -> str:
    title = (title or "").strip()
    if not title:
        raise ValidationError("title must not be empty")
    if len(title) > 200:
        raise ValidationError("title must be at most 200 characters")
    return title


class IssueStore:
    """Small CRUD layer over SQLite. One short-lived connection per call."""

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = str(path) if path is not None else default_db_path()
        if self.path != ":memory:":
            Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    # -- plumbing ---------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(Path(self.path).expanduser()) if self.path != ":memory:" else ":memory:")
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @staticmethod
    def _issue_dict(row: sqlite3.Row, comments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        issue: dict[str, Any] = {
            "id": row["id"],
            "title": row["title"],
            "description": row["description"],
            "status": row["status"],
            "priority": row["priority"],
            "assignee": row["assignee"],
            "labels": json.loads(row["labels"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "closed_at": row["closed_at"],
        }
        if comments is not None:
            issue["comments"] = comments
        return issue

    # -- operations -------------------------------------------------------------

    def create_issue(
        self,
        title: str,
        description: str = "",
        priority: str = "medium",
        labels: list[str] | None = None,
        assignee: str | None = None,
    ) -> dict[str, Any]:
        title = _check_title(title)
        _check_choice("priority", priority, PRIORITIES)
        labels = _clean_labels(labels)
        assignee = (assignee or "").strip() or None
        ts = now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO issues (title, description, priority, assignee, labels, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (title, description, priority, assignee, json.dumps(labels), ts, ts),
            )
            issue_id = int(cur.lastrowid or 0)
        return self.get_issue(issue_id)

    def get_issue(self, issue_id: int) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()
            if row is None:
                raise IssueNotFound(issue_id)
            comments = [
                dict(c)
                for c in conn.execute(
                    "SELECT id, author, body, created_at FROM comments WHERE issue_id = ? ORDER BY id",
                    (issue_id,),
                )
            ]
        return self._issue_dict(row, comments)

    def list_issues(
        self,
        status: str | None = None,
        label: str | None = None,
        assignee: str | None = None,
        priority: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        if status is not None:
            _check_choice("status", status, STATUSES)
        if priority is not None:
            _check_choice("priority", priority, PRIORITIES)
        if limit < 1 or limit > 1000:
            raise ValidationError("limit must be between 1 and 1000")
        sql = "SELECT * FROM issues WHERE 1=1"
        args: list[Any] = []
        if status is not None:
            sql += " AND status = ?"
            args.append(status)
        if priority is not None:
            sql += " AND priority = ?"
            args.append(priority)
        if assignee is not None:
            sql += " AND assignee = ?"
            args.append(assignee.strip())
        sql += " ORDER BY id"
        with self._connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        issues = [self._issue_dict(r) for r in rows]
        if label is not None:
            wanted = label.strip().lower()
            issues = [i for i in issues if wanted in i["labels"]]
        return issues[:limit]

    def update_issue(
        self,
        issue_id: int,
        title: str | None = None,
        description: str | None = None,
        status: str | None = None,
        priority: str | None = None,
        assignee: str | None = None,
        labels: list[str] | None = None,
    ) -> dict[str, Any]:
        """Update only the fields that are not ``None``. ``assignee=""`` clears the assignee."""
        current = self.get_issue(issue_id)  # raises IssueNotFound
        fields: dict[str, Any] = {}
        if title is not None:
            fields["title"] = _check_title(title)
        if description is not None:
            fields["description"] = description
        if status is not None:
            fields["status"] = _check_choice("status", status, STATUSES)
        if priority is not None:
            fields["priority"] = _check_choice("priority", priority, PRIORITIES)
        if assignee is not None:
            fields["assignee"] = assignee.strip() or None
        if labels is not None:
            fields["labels"] = json.dumps(_clean_labels(labels))
        if not fields:
            raise ValidationError("Nothing to update: pass at least one field to change")
        ts = now_iso()
        fields["updated_at"] = ts
        if fields.get("status") == "closed" and current["status"] != "closed":
            fields["closed_at"] = ts
        elif "status" in fields and fields["status"] != "closed":
            fields["closed_at"] = None
        sets = ", ".join(f"{col} = ?" for col in fields)
        with self._connect() as conn:
            conn.execute(f"UPDATE issues SET {sets} WHERE id = ?", [*fields.values(), issue_id])
        return self.get_issue(issue_id)

    def add_comment(self, issue_id: int, body: str, author: str = "anonymous") -> dict[str, Any]:
        body = (body or "").strip()
        if not body:
            raise ValidationError("comment body must not be empty")
        author = (author or "").strip() or "anonymous"
        self.get_issue(issue_id)  # raises IssueNotFound
        ts = now_iso()
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO comments (issue_id, author, body, created_at) VALUES (?, ?, ?, ?)",
                (issue_id, author, body, ts),
            )
            conn.execute("UPDATE issues SET updated_at = ? WHERE id = ?", (ts, issue_id))
        return self.get_issue(issue_id)

    def close_issue(self, issue_id: int, comment: str | None = None, author: str = "anonymous") -> dict[str, Any]:
        issue = self.get_issue(issue_id)
        if issue["status"] == "closed":
            raise ValidationError(f"Issue {issue_id} is already closed")
        if comment and comment.strip():
            self.add_comment(issue_id, comment, author)
        return self.update_issue(issue_id, status="closed")

    def stats(self) -> dict[str, Any]:
        issues = self.list_issues(limit=1000)
        by_status = {s: 0 for s in STATUSES}
        by_priority = {p: 0 for p in PRIORITIES}
        by_label: dict[str, int] = {}
        unassigned_open = 0
        for i in issues:
            by_status[i["status"]] += 1
            by_priority[i["priority"]] += 1
            for lab in i["labels"]:
                by_label[lab] = by_label.get(lab, 0) + 1
            if i["status"] != "closed" and not i["assignee"]:
                unassigned_open += 1
        return {
            "total": len(issues),
            "by_status": by_status,
            "by_priority": by_priority,
            "by_label": dict(sorted(by_label.items())),
            "unassigned_open": unassigned_open,
        }

    def recent_activity(self, days: int = 7) -> dict[str, list[dict[str, Any]]]:
        """Issues created, closed and commented on in the last ``days`` days."""
        if days < 1 or days > 365:
            raise ValidationError("days must be between 1 and 365")
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        issues = self.list_issues(limit=1000)
        with self._connect() as conn:
            commented = {
                r["issue_id"]
                for r in conn.execute("SELECT DISTINCT issue_id FROM comments WHERE created_at >= ?", (since,))
            }
        return {
            "created": [i for i in issues if i["created_at"] >= since],
            "closed": [i for i in issues if i["closed_at"] and i["closed_at"] >= since],
            "commented": [i for i in issues if i["id"] in commented],
        }
