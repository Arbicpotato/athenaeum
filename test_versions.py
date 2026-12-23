import subprocess

import pytest

import versions


@pytest.mark.parametrize("own", [False, True])
def test_switch_and_back(tmp_path, own):
    folder = tmp_path / "app"
    folder.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=True).stdout

    if own:
        git("init", "-q")
        git("-c", "user.name=a", "-c", "user.email=a@b", "commit", "-q", "--allow-empty", "-m", "start")
    (folder / "a.txt").write_bytes(b"one\r\n")
    project = versions.Project(folder, tmp_path / "data")
    first = project.save("first")
    head = git("rev-parse", "HEAD") if own else None
    (folder / "a.txt").write_bytes(b"two")
    (folder / "new.txt").write_text("added later")

    before = project.go(first)
    assert (folder / "a.txt").read_bytes() == b"one\r\n" and not (folder / "new.txt").exists()
    project.go(before)
    assert (folder / "a.txt").read_bytes() == b"two" and (folder / "new.txt").exists()
    if own:  # branch and staging area are untouched
        assert git("rev-parse", "HEAD") == head and git("diff", "--cached", "--name-only") == ""
    else:
        assert not (folder / ".git").exists()


def test_ignored_file_is_backed_up(tmp_path):
    project = versions.Project(tmp_path / "app", tmp_path / "data")
    project.folder.mkdir()
    env = project.folder / ".env"
    env.write_text("old")
    first = project.save("first")
    (project.folder / ".gitignore").write_text(".env\n")
    env.write_text("secret")
    before = project.go(first)
    assert env.read_text() == "old"
    project.go(before)
    assert env.read_text() == "secret"
