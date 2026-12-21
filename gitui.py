"""Commit button: pick files, write a message, commit locally. Push is a separate button."""
import os, subprocess

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QVBoxLayout)

from panels import in_background


def git(folder, *args):
    """Run Git and return its output. Raises OSError with Git's own message on failure."""
    done = subprocess.run(["git", "--literal-pathspecs", "-C", str(folder), *args], capture_output=True,
                          timeout=120, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise OSError((done.stderr or done.stdout).decode("utf-8", "replace").strip())
    return done.stdout.decode("utf-8", "replace")


def changes(folder):
    """(repository root, [(status, relative path)])."""
    top = git(folder, "rev-parse", "--show-toplevel").strip()
    out = git(top, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all")
    return top, [(item[:2], item[3:]) for item in out.split("\0") if item]


def commit(top, files, message):
    git(top, "add", "--", *files)
    git(top, "commit", "-m", message, "--", *files)  # only the ticked files, even if others were staged


def show(win):
    if not (win.key and os.path.isdir(win.key)):
        return win.statusBar().showMessage("Open a project folder first.")
    try:
        top, found = changes(win.key)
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

        in_background(win, lambda: git(top, "push"), done)

    commit_button.clicked.connect(do_commit)
    push_button.clicked.connect(do_push)
    row = QHBoxLayout()
    row.addWidget(commit_button)
    row.addWidget(push_button)
    for w in (files, message):
        col.addWidget(w)
    col.addLayout(row)
    box.show()
