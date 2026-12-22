"""Commit button: pick files, write a message, commit locally. Push is a separate button."""
import os, re, subprocess
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
                               QVBoxLayout)

from panels import in_background


def git(folder, *args, timeout=120, data=None):
    """Run Git and return its output. Raises OSError with Git's own message on failure."""
    done = subprocess.run(["git", "--literal-pathspecs", "-C", str(folder), *args], capture_output=True,
                          input=data, timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise OSError((done.stderr or done.stdout).decode("utf-8", "replace").strip())
    return done.stdout.decode("utf-8", "replace")


def changes(folder):
    """(repository root, [(status, relative path)])."""
    top = git(folder, "rev-parse", "--show-toplevel").strip()
    out = git(top, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
    return top, [(item[:2], item[3:]) for item in out.split("\0") if item]


def set_up(folder, url):
    """Turn a plain folder into a repository, connected to url if one is given."""
    git(folder, "init", "-b", "main")
    if url:
        git(folder, "remote", "add", "origin", url)


def create_repo(name, visibility):
    """Make an empty repository on GitHub with GitHub CLI and return its address."""
    try:
        done = subprocess.run(["gh", "repo", "create", name, f"--{visibility}"], capture_output=True, timeout=60,
                              env={**os.environ, "GH_PROMPT_DISABLED": "1"},
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        raise OSError("GitHub CLI is not installed. Get it from cli.github.com, run 'gh auth login', "
                      "then reopen Athenaeum.")
    if done.returncode:
        raise OSError((done.stderr or done.stdout).decode("utf-8", "replace").strip())
    return done.stdout.decode("utf-8", "replace").strip()


def ask_new_repo(win, folder):
    """Ask for a name and visibility, then create it. Returns its address, or None if cancelled."""
    name = os.path.basename(folder)
    while True:
        name, ok = QInputDialog.getText(win, "New GitHub repository", "Repository name", text=name)
        if not ok:
            return None
        name = name.strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", name) or not name.strip(".-") or name.startswith("-"):
            QMessageBox.warning(win, "Name not allowed", "Use letters, numbers, - _ and . only (no spaces).")
            continue
        choice, ok = QInputDialog.getItem(win, "Who can see it?", "Visibility",
                                          ["Private (only you)", "Public (anyone)"], 0, False)
        if not ok:
            return None
        try:
            return create_repo(name, choice.split()[0].lower())
        except (OSError, subprocess.SubprocessError) as e:
            QMessageBox.warning(win, "Could not create the repository", str(e))


def push(top):
    try:
        git(top, "rev-parse", "--abbrev-ref", "@{upstream}")
    except OSError:  # first push of a branch has nowhere set to go yet
        return git(top, "push", "-u", "origin", "HEAD")
    return git(top, "push")


def commit(top, files, message):
    names = "\0".join(files).encode()  # through stdin: Windows limits how long a command line can be
    listed = ("--pathspec-from-file=-", "--pathspec-file-nul")
    git(top, "add", *listed, data=names)
    git(top, "commit", "-m", message, *listed, data=names)  # only the ticked files, even if others were staged


def pull(top):
    """Bring in GitHub's changes. A clash is undone, so files are never left half merged."""
    try:
        git(top, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    except OSError:
        pass
    else:
        raise OSError("A merge is already in progress. Finish or cancel it first.")
    try:
        return git(top, "pull", "--no-rebase", "--no-edit")
    except OSError as e:
        try:
            git(top, "merge", "--abort")
        except OSError:
            raise e  # nothing was merged, so Git's message says why
        raise OSError(f"Your changes clash with GitHub's, so the pull was undone.\n\n{e}")


def clone(url, parent):
    """Download a repository into a new folder inside parent and return that folder."""
    name = re.split(r"[/:\\]", url.rstrip("/\\"))[-1].removesuffix(".git")
    if not name.strip("."):
        raise OSError("That does not look like a repository address.")
    git(parent, "clone", "--", url, name, timeout=1800)
    return Path(parent) / name


def ask_clone(win):
    url, ok = QInputDialog.getText(win, "Clone from GitHub", "Repository address")
    url = url.strip()
    if not (ok and url):
        return
    parent = QFileDialog.getExistingDirectory(win, "Where should it go?", str(Path.home()))
    if not parent:
        return
    win.statusBar().showMessage("Cloning...")

    def done(result):
        if isinstance(result, Exception):
            return QMessageBox.warning(win, "Clone failed", str(result))
        win.statusBar().showMessage(f"Cloned to {result}")
        win.add_project(result)

    in_background(win, lambda: clone(url, parent), done)


def show(win):
    key = win.current_project()
    if not (key and os.path.isdir(key)):
        return win.statusBar().showMessage("Open a project folder first.")
    try:
        try:
            top, found = changes(key)
        except OSError as e:
            if "not a git repository" not in str(e):
                raise
            if Path(key) == Path.home():
                return win.statusBar().showMessage("Git is not set up on your whole home folder, for safety.")
            url = ask_new_repo(win, key)
            if not url:
                return
            set_up(key, url)
            top, found = changes(key)
        if not git(top, "remote").strip():  # a repository that was never connected to GitHub
            url = ask_new_repo(win, top)
            if url:
                git(top, "remote", "add", "origin", url)
    except FileNotFoundError:
        return win.statusBar().showMessage("Git is not installed. Get it from git-scm.com, then reopen Athenaeum.")
    except (OSError, subprocess.SubprocessError) as e:
        return win.statusBar().showMessage(f"Git: {e}")
    box = QDialog(win)
    box.setWindowTitle(f"Commit · {top}")
    box.setAttribute(Qt.WA_DeleteOnClose)
    box.resize(640, 480)
    col, files = QVBoxLayout(box), QListWidget()
    for status, path in found:
        item = QListWidgetItem(f"{'new' if status == '??' else status.strip()}   {path}", files)
        item.setData(Qt.UserRole, path)
        item.setCheckState(Qt.Unchecked if status == "??" else Qt.Checked)  # new files may hold secrets
    message = QLineEdit(placeholderText="Commit message")
    changed = [os.path.basename(p) for s, p in found if s != "??"]
    if changed:
        message.setText("Update " + ", ".join(changed[:3]) + (" and more" if len(changed) > 3 else ""))
    commit_button, push_button = QPushButton("Commit"), QPushButton("Push")

    def do_commit():
        rows = [files.item(i) for i in range(files.count())]
        chosen = [r for r in rows if r.checkState() == Qt.Checked]
        if not chosen or not message.text().strip():
            return win.statusBar().showMessage("Tick at least one file and write a message.")
        try:
            commit(top, [r.data(Qt.UserRole) for r in chosen], message.text().strip())
        except (OSError, subprocess.SubprocessError) as e:
            return win.report(top, e)
        for r in chosen:
            files.takeItem(files.row(r))
        win.statusBar().showMessage("Committed on this PC. Press Push to upload.")

    def do_push():
        push_button.setEnabled(False)
        win.statusBar().showMessage("Pushing...")

        def done(result):
            win.statusBar().showMessage(f"Push failed: {result}" if isinstance(result, Exception) else "Pushed.")
            try:
                push_button.setEnabled(True)
            except RuntimeError:  # window already closed
                pass

        in_background(win, lambda: push(top), done)

    pull_button = QPushButton("Pull")

    def do_pull():
        pull_button.setEnabled(False)
        win.statusBar().showMessage("Pulling...")

        def done(result):
            if isinstance(result, Exception):
                QMessageBox.warning(win, "Pull failed", str(result))
            else:
                win.statusBar().showMessage("Pulled the latest changes.")
            try:
                pull_button.setEnabled(True)
            except RuntimeError:  # window already closed
                pass

        in_background(win, lambda: pull(top), done)

    pull_button.clicked.connect(do_pull)
    commit_button.clicked.connect(do_commit)
    push_button.clicked.connect(do_push)
    row = QHBoxLayout()
    row.addWidget(pull_button)
    row.addWidget(commit_button)
    row.addWidget(push_button)
    tick_all = QPushButton("Tick all (check for passwords first)")
    tick_all.clicked.connect(lambda: [files.item(i).setCheckState(Qt.Checked) for i in range(files.count())])
    col.addWidget(tick_all)
    for w in (files, QLabel("Commit name (type your own)"), message):
        col.addWidget(w)
    col.addLayout(row)
    box.show()
    message.setFocus()
    message.selectAll()  # typing replaces the suggested name
