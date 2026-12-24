"""Commit button: pick files, read their changes, commit locally, undo it. Push is a separate button."""
import os, re, subprocess
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
                               QPushButton, QSplitter, QVBoxLayout)

import activity, ai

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


def _head(top):
    try:
        git(top, "rev-parse", "-q", "--verify", "HEAD")
        return True
    except OSError:  # nothing committed yet
        return False


def diff(top, status, path):
    """What a commit of this file would change, as diff text."""
    if status != "??" and _head(top):
        return git(top, "diff", "HEAD", "--no-color", "--no-ext-diff", "--no-textconv", "--", path)
    try:
        with open(Path(top) / path, "rb") as f:
            data = f.read(2_000_000)
    except OSError as e:
        return f"Cannot read this file: {e}"
    if b"\0" in data:
        return "Binary file."
    lines = data.decode("utf-8", "replace").splitlines()
    return "\n".join([f"@@ new file, {len(lines)} lines @@", *("+" + line for line in lines)])


def added(text):
    """The added lines of a diff, without their '+'."""
    inside = False
    for line in text.splitlines():
        if line.startswith("@@"):
            inside = True
        elif line.startswith("diff --git"):
            inside = False
        elif inside and line.startswith("+"):
            yield line[1:]


SECRET_FILE = re.compile(r"(^|/)(\.env(\.(?!example$|sample$|template$)[\w.-]+)?|id_rsa|id_ed25519|credentials\.json"
                         r"|[^/]+\.(pem|p12|pfx))$", re.I)
SECRETS = [(name, re.compile(pattern)) for name, pattern in (
    ("a private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    ("an AWS key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("a GitHub token", r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{50,})"),
    ("an API key", r"\b(sk-[A-Za-z0-9_-]{24,}|AIza[0-9A-Za-z_-]{35}|xox[abprs]-[0-9A-Za-z-]{20,})"),
    ("a password or key", r"""(?i)(password|passwd|secret|api_?key|access_?key|auth_?token|client_?secret)\w*["']?"""
                          r"""\s*[:=]\s*["'](?!your|change|example|xxx|<|\$|\{)[^"'\s]{8,}["']"""))]


def leaks(top, chosen):
    """Warnings for [(status, path)] about to be committed. The secrets themselves are never repeated."""
    found = []
    for status, path in chosen:
        if status.strip() == "D":
            continue
        if SECRET_FILE.search(path):
            found.append(f"{path}: this kind of file usually holds secrets")
            continue
        lines = list(added(diff(top, status, path)))
        found += [f"{path}: looks like it contains {name}" for name, pattern in SECRETS
                  if any(pattern.search(line) for line in lines)]
    return found


def can_undo(top):
    """True when the last commit exists only on this PC and is not a merge."""
    try:
        if len(git(top, "rev-list", "--parents", "-n", "1", "HEAD").split()) > 2:
            return False
        return not git(top, "branch", "-r", "--contains", "HEAD").strip()
    except OSError:
        return False


def undo_commit(top):
    """Take back the last commit. Files on disk are not touched."""
    if not can_undo(top):
        raise OSError("The last commit is already on GitHub, is a merge, or does not exist.")
    if len(git(top, "rev-list", "--parents", "-n", "1", "HEAD").split()) == 2:
        git(top, "reset", "-q", "--mixed", "HEAD~1")
    else:  # the very first commit has nothing before it
        git(top, "update-ref", "-d", "HEAD")
        git(top, "read-tree", "--empty")


class DiffColors(QSyntaxHighlighter):
    def highlightBlock(self, text):
        color = {"+": "#2e9e55", "-": "#d9534f", "@": "#4b8fc4"}.get(text[:1])
        if color:
            style = QTextCharFormat()
            style.setForeground(QColor(color))
            self.setFormat(0, len(text), style)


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
    box.resize(1040, 560)
    col, files = QVBoxLayout(box), QListWidget()
    view = QPlainTextEdit(readOnly=True, lineWrapMode=QPlainTextEdit.NoWrap,
                          placeholderText="Click a file to see the lines added and removed")
    view.setFont(QFont("Consolas", 10))
    DiffColors(view.document())

    def show_diff(item, _=None):
        if not item:
            return view.clear()
        try:
            text = diff(top, item.data(Qt.UserRole + 1), item.data(Qt.UserRole))
        except (OSError, subprocess.SubprocessError) as e:
            text = str(e)
        view.setPlainText(text[:200_000] or "No line changes.")

    def fill(rows):
        files.clear()
        for status, path in rows:
            item = QListWidgetItem(f"{'new' if status == '??' else status.strip()}   {path}", files)
            item.setData(Qt.UserRole, path)
            item.setData(Qt.UserRole + 1, status)
            item.setCheckState(Qt.Unchecked if status == "??" else Qt.Checked)  # new files may hold secrets

    files.currentItemChanged.connect(show_diff)
    fill(found)
    message = QLineEdit(placeholderText="Commit message")
    changed = [os.path.basename(p) for s, p in found if s != "??"]
    if changed:
        message.setText("Update " + ", ".join(changed[:3]) + (" and more" if len(changed) > 3 else ""))
    commit_button, push_button = QPushButton("Commit"), QPushButton("Push")
    undo_button = QPushButton("Undo last commit",
                              toolTip="Only for commits not pushed yet. Your file changes stay.")
    undo_button.setEnabled(can_undo(top))

    def do_undo():
        try:
            last = git(top, "log", "-1", "--format=%s").strip()
            if QMessageBox.question(box, "Undo last commit",
                                    f"Undo '{last}'? Your file changes stay.") != QMessageBox.Yes:
                return
            undo_commit(top)
            fill(changes(top)[1])
        except (OSError, subprocess.SubprocessError) as e:
            return QMessageBox.warning(box, "Could not undo", str(e))
        message.setText(last)
        undo_button.setEnabled(can_undo(top))
        win.statusBar().showMessage("Commit undone. Your changes are still here.")

    def do_commit():
        rows = [files.item(i) for i in range(files.count())]
        chosen = [r for r in rows if r.checkState() == Qt.Checked]
        if not chosen or not message.text().strip():
            return win.statusBar().showMessage("Tick at least one file and write a message.")
        try:
            warnings = leaks(top, [(r.data(Qt.UserRole + 1), r.data(Qt.UserRole)) for r in chosen])
            if warnings:
                more = f"\n...and {len(warnings) - 12} more" if len(warnings) > 12 else ""
                text = "\n".join(warnings[:12]) + more + "\n\nOnce pushed, a secret is hard to take back. Commit anyway?"
                if QMessageBox.warning(box, "Possible secrets", text, QMessageBox.Yes | QMessageBox.No,
                                       QMessageBox.No) != QMessageBox.Yes:
                    return
            commit(top, [r.data(Qt.UserRole) for r in chosen], message.text().strip())
        except (OSError, subprocess.SubprocessError) as e:
            return win.report(top, e)
        for r in chosen:
            files.takeItem(files.row(r))
        undo_button.setEnabled(can_undo(top))
        activity.note("commit", top)
        win.cheer("commit")
        win.statusBar().showMessage("Committed on this PC. Press Push to upload.")

    def do_push():
        push_button.setEnabled(False)
        undo_button.setEnabled(False)
        win.statusBar().showMessage("Pushing...")

        def done(result):
            failed = isinstance(result, Exception)
            win.statusBar().showMessage(f"Push failed: {result}" if failed else "Pushed.")
            if not failed:
                activity.note("push", top)
            win.cheer("fail" if failed else "push")
            try:
                push_button.setEnabled(True)
                undo_button.setEnabled(can_undo(top))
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
                fill(changes(top)[1])
                undo_button.setEnabled(can_undo(top))
            except (OSError, subprocess.SubprocessError):
                pass
            except RuntimeError:  # window already closed
                pass

        in_background(win, lambda: pull(top), done)

    pull_button.clicked.connect(do_pull)
    undo_button.clicked.connect(do_undo)
    commit_button.clicked.connect(do_commit)
    push_button.clicked.connect(do_push)
    row = QHBoxLayout()
    row.addWidget(pull_button)
    row.addWidget(commit_button)
    row.addWidget(push_button)
    row.addWidget(undo_button)
    tick_all = QPushButton("Tick all (check for passwords first)")
    tick_all.clicked.connect(lambda: [files.item(i).setCheckState(Qt.Checked) for i in range(files.count())])
    col.addWidget(tick_all)
    panes = QSplitter()
    panes.addWidget(files)
    panes.addWidget(view)
    panes.setSizes([380, 660])
    col.addWidget(panes, 1)
    for w in (QLabel("Commit name (type your own)"), message):
        col.addWidget(w)
    col.addLayout(row)
    suggest = QPushButton("Suggest message (local AI)", autoDefault=False)

    def do_suggest():
        rows = [files.item(i) for i in range(files.count())]
        chosen = [(r.data(Qt.UserRole + 1), r.data(Qt.UserRole)) for r in rows if r.checkState() == Qt.Checked]
        if not chosen:
            return win.statusBar().showMessage("Tick at least one file first.")
        suggest.setEnabled(False)

        def work():
            text = "\n".join(f"{path}\n{diff(top, status, path)}" for status, path in chosen)
            return ai.ask("Write a one-line git commit message for this diff. Reply with the line only.\n\n" + text[:6000])

        def done(result):
            suggest.setEnabled(True)
            if isinstance(result, Exception) or not result:
                return win.statusBar().showMessage(str(result))
            message.setText(result.splitlines()[0].strip('"'))

        in_background(box, work, done)

    suggest.clicked.connect(do_suggest)
    col.addWidget(suggest)
    box.show()
    message.setFocus()
    message.selectAll()  # typing replaces the suggested name
