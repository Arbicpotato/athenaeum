import sqlite3, subprocess

import activity


def test_sync_and_record_do_not_count_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(activity, "PATH", tmp_path / "a.db")
    repo = tmp_path / "repo"
    repo.mkdir()
    git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "me@example.com")
    git("config", "user.name", "me")
    git("commit", "-q", "--allow-empty", "-m", "mine")
    git("-c", "user.email=other@example.com", "commit", "-q", "--allow-empty", "-m", "theirs")
    git("reset", "-q", "--hard", "HEAD~1")
    git("commit", "-q", "--allow-empty", "-m", "second")
    activity.note("commit", str(repo))
    activity.sync([str(repo)], tmp_path)
    activity.sync([str(repo)], tmp_path)
    rows = sqlite3.connect(tmp_path / "a.db").execute("SELECT kind FROM events").fetchall()
    assert rows == [("commit",), ("commit",)]
