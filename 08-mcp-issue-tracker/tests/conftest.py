"""Put the module and repo root on sys.path, the same way the other modules' tests do."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1]
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(MODULE))

from issue_tracker.server import set_store  # noqa: E402
from issue_tracker.store import IssueStore  # noqa: E402


@pytest.fixture
def store(tmp_path):
    """A fresh SQLite database in a temp dir for every test (never touches ./issues.db)."""
    return IssueStore(tmp_path / "test.db")


@pytest.fixture
def server_store(store):
    """Point the in-process MCP server at the temp database for the duration of a test."""
    set_store(store)
    yield store
    set_store(None)
