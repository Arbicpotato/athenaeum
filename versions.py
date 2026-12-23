"""Version history for a whole project: click a version and the files become that version.

Saved versions are Git commits under refs/athenaeum/, so branches, HEAD and pushes are never touched.
A folder without its own .git gets a private repository outside the folder."""
import hashlib, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QInputDialog, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget

from fx import Toast
from panels import in_background

SKIP = "node_modules/\n.venv/\nvenv/\n__pycache__/\n.pytest_cache/\nbuild/\ndist/\n"


class Project:
    def __init__(self, folder, data):
        self.folder = Path(folder)
        self.own = (self.folder / ".git").exists()  # a Git project: use its own repository
        name = hashlib.sha1(os.path.normcase(os.path.abspath(folder)).encode("utf-8", "replace")).hexdigest()
        self.store = Path(data) / ".athenaeum-checkpoints" / name

    def git(self, *args, index=None):
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": "Athenaeum",
               "GIT_COMMITTER_NAME": "Athenaeum", "GIT_AUTHOR_EMAIL": "app@athenaeum.invalid",
               "GIT_COMMITTER_EMAIL": "app@athenaeum.invalid"}
        if index:
            env["GIT_INDEX_FILE"] = str(index)
        where = [] if self.own else ["--git-dir", str(self.store), "--work-tree", str(self.folder)]
        done = subprocess.run(["git", "-C", str(self.folder), *where, *args], capture_output=True, env=env,
                              timeout=600, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if done.returncode:
            raise OSError(done.stderr.decode("utf-8", "replace").strip() or f"git {args[0]} failed")
        return done.stdout.decode("utf-8", "replace")

    def prepare(self):
        if not self.own and not (self.store / "HEAD").exists():
            self.store.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init", "-q", "--bare", str(self.store)], check=True, capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.git("config", "core.bare", "false")
            self.git("config", "core.autocrlf", "false")  # give files back byte for byte
            (self.store / "info").mkdir(exist_ok=True)
            (self.store / "info" / "exclude").write_text(SKIP)

    def snapshot(self, work):
        """(tree of the files as they are now, the scratch index that holds it). The real index is left alone."""
        self.prepare()
        index = Path(work) / "index"
        real = self.folder / self.git("rev-parse", "--git-path", "index").strip()
        if real.exists():
            shutil.copy2(real, index)
        self.git("add", "-A", index=index)
        return self.git("write-tree", index=index).strip(), index

    def saved(self):
        """[{id, time, name, tree}], newest first: saved versions, and commits in a Git project."""
        out = self.git("for-each-ref", "refs/athenaeum",
                       "--format=%(objectname)%00%(creatordate:unix)%00%(subject)%00%(tree)%00")
        try:
            self.git("rev-parse", "-q", "--verify", "HEAD")
            out += self.git("log", "-50", "--format=%H%x00%ct%x00%s%x00%T%x00%D")
        except OSError:
            pass  # nothing committed
        found = []
        for line in out.splitlines():
            commit, when, name, tree, *refs = line.split("\0")
            tags = [r[5:] for r in "".join(refs).split(", ") if r.startswith("tag: ")]
            found.append({"id": commit, "time": int(when), "tree": tree,
                          "name": f"{', '.join(tags)}: {name}" if tags else name})
        return sorted(found, key=lambda v: v["time"], reverse=True)

    def listing(self):
        """(versions, tree of the files now)."""
        with tempfile.TemporaryDirectory() as work:
            now = self.snapshot(work)[0]
        return self.saved(), now

    def keep(self, tree, name):
        commit = self.git("commit-tree", tree, "-m", name).strip()
        self.git("update-ref", f"refs/athenaeum/{time.time_ns()}", commit)
        return commit

    def save(self, name):
        with tempfile.TemporaryDirectory() as work:
            return self.keep(self.snapshot(work)[0], name)

    def go(self, commit, name="another version"):
        """Make the files match a version. Returns the version that holds what was there before."""
        with tempfile.TemporaryDirectory() as work:
            if self.git("rev-parse", "--git-dir") and self.own and self.git("ls-files", "-u"):
                raise OSError("Finish the Git merge first.")
            now, index = self.snapshot(work)
            def added():
                return [p for p in self.git("diff-tree", "-r", "-z", "--no-renames", "--name-only", "--diff-filter=A",
                                            now, f"{commit}^{{tree}}").split("\0") if p]
            # ignored files the version would overwrite are not in the snapshot yet: add them, so undo brings them back
            ignored = [p for p in added() if os.path.isfile(self.folder / p)]
            if ignored:
                for i in range(0, len(ignored), 100):  # Windows limits command line length
                    self.git("update-index", "--add", "--", *ignored[i:i + 100], index=index)
                now = self.git("write-tree", index=index).strip()
            before = next((v["id"] for v in self.saved() if v["tree"] == now), None) \
                or self.keep(now, f"Before switching to {name}")
            target = f"{commit}^{{tree}}"
            running = Path(sys.executable).resolve()
            if getattr(sys, "frozen", False) and running.is_relative_to(self.folder.resolve()):
                # Windows cannot replace a running program: leave our own .exe out of both sides
                own = running.relative_to(self.folder.resolve()).as_posix()
                other = Path(work) / "target"
                self.git("read-tree", target, index=other)
                for i in (index, other):
                    self.git("update-index", "--force-remove", "--", own, index=i)
                now, target = (self.git("write-tree", index=i).strip() for i in (index, other))
            self.git("read-tree", "-m", "-u", now, target, index=index)
        return before


class Timeline(QWidget):
    """The side panel. One click on a version switches to it; the toast can undo that."""
    def __init__(self, win, data):
        super().__init__()
        self.win, self.data, self.key, self.busy = win, data, None, False
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(QLabel("Version history", objectName="head"))
        self.save_button = QPushButton("+ Save version")
        self.save_button.clicked.connect(self.save)
        col.addWidget(self.save_button)
        self.status = QLabel(wordWrap=True)
        col.addWidget(self.status)
        self.list = QListWidget(wordWrap=True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.itemClicked.connect(self.clicked)
        col.addWidget(self.list, 1)
        QTimer(self, interval=1000, timeout=self.follow).start()

    def project(self):
        key = self.win.key
        return Project(key, self.data) if key and Path(key).is_dir() else None

    def follow(self):
        """Reload when the panel is opened or another project is picked."""
        if self.isVisible() and not self.busy and self.key != self.win.key:
            self.reload()

    def run(self, message, work, done):
        self.busy = True
        self.list.setEnabled(False)
        self.save_button.setEnabled(False)
        self.status.setText(message)

        def finished(result):
            self.busy = False
            self.list.setEnabled(True)
            self.save_button.setEnabled(True)
            if isinstance(result, Exception):
                self.status.setText(f"Did not work: {result}")
            else:
                done(result)

        in_background(self, work, finished)

    def reload(self):
        self.key = self.win.key
        self.list.clear()
        project = self.project()
        if not project:
            return self.status.setText("Open a folder project first.")

        def show(result):
            found, now = result
            self.list.clear()
            here = False
            backups = [v for v in found if v["name"].startswith("Before switching to ")]
            shown = [v for v in found if v not in backups]
            if backups:  # only the newest, so unsaved work stays reachable after the Undo toast is gone
                shown.append({**backups[0], "name": "Latest backup"})
            for v in shown:
                current = v["tree"] == now and not here
                here = here or current
                stamp = time.strftime("%d %b, %H:%M", time.localtime(v["time"]))
                item = QListWidgetItem(f"{'🐟' if current else '🪷'}  {v['name']}\n{stamp}"
                                       + ("  ·  you are here" if current else ""), self.list)
                item.setData(Qt.UserRole, (v["id"], v["name"], current))
            self.status.setText("Click a version to switch to it." if found
                                else "No versions yet. Save one to start.")

        self.run("Reading versions...", project.listing, show)

    def save(self):
        project = self.project()
        if not project or self.busy:
            return
        name, ok = QInputDialog.getText(self.win, "Save version", "Name this version:")
        if ok and name.strip():
            self.run("Saving...", lambda: project.save(name.strip()), lambda _: self.reload())

    def clicked(self, item):
        commit, name, current = item.data(Qt.UserRole)
        if not current:
            self.switch(commit, name)

    def switch(self, commit, name, undo=True):
        project = self.project()
        if not project or self.busy:
            return
        if self.win.jobs:
            return self.status.setText("Wait for the file job to finish first.")
        folder = self.win.key

        def done(before):
            self.reload()
            self.win.refresh_now()
            self.win.view.shoal.react("commit")
            back = (lambda: self.switch(before, "what you had", False)) if undo else None
            if self.win.key == folder:
                Toast(self.win, f"Switched to {name}", back)

        self.run("Switching...", lambda: project.go(commit, name), done)
