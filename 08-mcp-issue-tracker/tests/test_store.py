import pytest

from issue_tracker.store import IssueNotFound, IssueStore, ValidationError


def test_create_and_get(store):
    issue = store.create_issue("Crash on save", "Stack trace attached", "high", ["Bug", "bug", " Editor "], "asha")
    assert issue["id"] == 1
    assert issue["status"] == "open"
    assert issue["labels"] == ["bug", "editor"]  # lowercased, de-duplicated
    assert issue["assignee"] == "asha"
    assert issue["comments"] == []
    assert store.get_issue(1)["title"] == "Crash on save"


@pytest.mark.parametrize(
    "kwargs",
    [{"title": ""}, {"title": "   "}, {"title": "x" * 201}, {"title": "ok", "priority": "urgent"}, {"title": "ok", "labels": [""]}],
)
def test_create_validation(store, kwargs):
    with pytest.raises(ValidationError):
        store.create_issue(**kwargs)


def test_get_missing(store):
    with pytest.raises(IssueNotFound, match="Issue 42 not found"):
        store.get_issue(42)


def test_list_filters(store):
    store.create_issue("a", priority="high", labels=["bug"], assignee="asha")
    store.create_issue("b", priority="low", labels=["feature"], assignee="ben")
    store.create_issue("c", priority="high", labels=["bug", "ui"])
    store.update_issue(2, status="in_progress")
    ids = lambda **kw: [i["id"] for i in store.list_issues(**kw)]  # noqa: E731
    assert ids() == [1, 2, 3]
    assert ids(status="in_progress") == [2]
    assert ids(priority="high") == [1, 3]
    assert ids(label="BUG") == [1, 3]
    assert ids(assignee="ben") == [2]
    assert ids(priority="high", label="ui") == [3]  # filters combine with AND
    assert ids(limit=2) == [1, 2]
    with pytest.raises(ValidationError):
        store.list_issues(status="done")
    with pytest.raises(ValidationError):
        store.list_issues(limit=0)


def test_update_only_changes_given_fields(store):
    store.create_issue("a", "desc", "low", ["x"], "asha")
    out = store.update_issue(1, priority="critical")
    assert out["priority"] == "critical"
    assert (out["title"], out["description"], out["assignee"], out["labels"]) == ("a", "desc", "asha", ["x"])
    assert store.update_issue(1, assignee="")["assignee"] is None  # empty string clears
    assert store.update_issue(1, labels=["y", "z"])["labels"] == ["y", "z"]


def test_update_validation(store):
    store.create_issue("a")
    with pytest.raises(ValidationError, match="Nothing to update"):
        store.update_issue(1)
    with pytest.raises(ValidationError):
        store.update_issue(1, status="done")
    with pytest.raises(IssueNotFound):
        store.update_issue(5, title="x")


def test_comments(store):
    store.create_issue("a")
    out = store.add_comment(1, "first", "asha")
    out = store.add_comment(1, "second")
    assert [(c["author"], c["body"]) for c in out["comments"]] == [("asha", "first"), ("anonymous", "second")]
    with pytest.raises(ValidationError):
        store.add_comment(1, "  ")
    with pytest.raises(IssueNotFound):
        store.add_comment(9, "hi")


def test_close_and_reopen(store):
    store.create_issue("a")
    closed = store.close_issue(1, comment="done", author="ben")
    assert closed["status"] == "closed"
    assert closed["closed_at"]
    assert closed["comments"][0]["body"] == "done"
    with pytest.raises(ValidationError, match="already closed"):
        store.close_issue(1)
    reopened = store.update_issue(1, status="open")
    assert reopened["closed_at"] is None


def test_stats(store):
    store.create_issue("a", priority="high", labels=["bug"], assignee="x")
    store.create_issue("b", labels=["bug", "ui"])
    store.close_issue(1)
    stats = store.stats()
    assert stats["total"] == 2
    assert stats["by_status"] == {"open": 1, "in_progress": 0, "closed": 1}
    assert stats["by_priority"]["high"] == 1
    assert stats["by_label"] == {"bug": 2, "ui": 1}
    assert stats["unassigned_open"] == 1


def test_recent_activity(store):
    store.create_issue("a")
    store.create_issue("b")
    store.add_comment(1, "hello")
    store.close_issue(2)
    act = store.recent_activity(7)
    assert [i["id"] for i in act["created"]] == [1, 2]
    assert [i["id"] for i in act["closed"]] == [2]
    assert [i["id"] for i in act["commented"]] == [1]
    with pytest.raises(ValidationError):
        store.recent_activity(0)


def test_persists_across_instances(tmp_path):
    path = tmp_path / "persist.db"
    IssueStore(path).create_issue("kept")
    assert IssueStore(path).get_issue(1)["title"] == "kept"


def test_db_path_from_env(tmp_path, monkeypatch):
    path = tmp_path / "nested" / "env.db"
    monkeypatch.setenv("ISSUE_TRACKER_DB", str(path))
    IssueStore().create_issue("via env")
    assert path.exists()
