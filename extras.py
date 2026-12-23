"""Search inside files, duplicate finder, Space to preview, Git status on the map."""
import hashlib, os, subprocess
from pathlib import Path

import gitui

from shiboken6 import isValid
from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QFont, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QMessageBox, QAbstractItemView, QDialog, QFileDialog, QGraphicsRectItem, QGraphicsSimpleTextItem, QInputDialog, QLabel, QPlainTextEdit,
                               QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from backend import human
from panels import in_background

SKIP = {"node_modules", "__pycache__", "venv", "AppData"}
MAX_FILES = 20000  # shortcut: fixed cap and no cancel button; add both if big folders matter


def walk(root):
    count = 0
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP and not d.startswith(".")]
        for name in names:
            p = Path(folder, name)
            if not p.is_symlink():
                yield p
                count += 1
                if count >= MAX_FILES:
                    return


def grep(root, word):
    """[(path, 'line 3: ...')] for the first match in each text file under 2 MB."""
    found, word_low = [], word.lower()
    for p in walk(root):
        try:
            if p.stat().st_size > 2_000_000:
                continue
            data = p.read_bytes()
        except OSError:
            continue
        if b"\0" in data:
            continue
        for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if word_low in line.lower():
                found.append((p, f"line {n}: {line.strip()[:120]}"))
                break
        if len(found) >= 500:
            break
    return found


def duplicates(root):
    """Groups of files with identical contents. Only same-sized files are read."""
    sizes, groups = {}, []
    for p in walk(root):
        try:
            sizes.setdefault(p.stat().st_size, []).append(p)
        except OSError:
            pass
    for size, paths in sorted(sizes.items(), reverse=True):
        if not size or len(paths) < 2:
            continue
        same = {}
        for p in paths:
            try:
                with open(p, "rb") as f:
                    same.setdefault(hashlib.file_digest(f, "sha256").digest(), []).append(p)
            except OSError:
                pass
        groups += [g for g in same.values() if len(g) > 1]
    return groups


def git_status(folder):
    """{absolute path: 'M', '?', ...}. Empty if not a repository or Git is missing."""
    def run(*args):
        return subprocess.run(["git", "--no-optional-locks", "-C", str(folder), *args], capture_output=True,
                              check=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                              ).stdout.decode("utf-8", "replace")
    try:
        top = Path(run("rev-parse", "--show-toplevel").strip())
        parts = iter(run("status", "--porcelain", "-z", "--untracked-files=all").split("\0"))
    except (OSError, subprocess.SubprocessError):
        return {}
    out = {}
    for item in parts:
        if item:
            out[top / item[3:]] = item[:2].strip()[0]
            if item[0] in "RC":
                next(parts, None)  # the old name of a rename
    return out


class Workspaces:
    """A saved list of files and apps per project. Mixed into Extras."""

    def workspace(self):
        if not (self.stack.currentIndex() and self.key):
            self.statusBar().showMessage("Open a project first.")
            return None
        return self.prefs.setdefault("workspaces", {}).setdefault(self.key, [])

    def add_to_workspace(self, paths):
        saved = self.workspace()
        if saved is None or not paths:
            return
        saved += [str(p) for p in paths if str(p) not in saved]
        self.write()
        self.statusBar().showMessage(f"Workspace now has {len(saved)} item(s).")

    def add_selected(self):
        self.add_to_workspace(self.selection())

    def add_app(self):
        if self.workspace() is not None:
            app, _ = QFileDialog.getOpenFileName(self, "Choose an app or shortcut")
            self.add_to_workspace([Path(app)] if app else [])

    def open_workspace(self):
        saved = self.workspace()
        if not saved:
            return saved is not None and self.statusBar().showMessage("This workspace is empty.")
        for item in saved:
            if os.path.exists(item):
                self.open_file(Path(item))
        missing = sum(not os.path.exists(i) for i in saved)
        if missing:
            self.statusBar().showMessage(f"{missing} item(s) are missing and were skipped.")

    def clear_workspace(self):
        saved = self.workspace()
        if saved:
            before = list(saved)
            saved.clear()
            self.write()

            def undo(finish):
                saved[:0] = [x for x in before if x not in saved]
                self.write()
                finish(True)

            self.undoable("Workspace cleared.", undo, self.clear_workspace)

    def space_map(self):
        root = self.scan_root()
        self.statusBar().showMessage(f"Measuring {root}...")

        def done(tree):
            if isinstance(tree, Exception):
                return self.statusBar().showMessage(f"That did not work: {tree}")
            self.statusBar().clearMessage()
            SpaceMap(self, root, tree).show()

        in_background(self, lambda: disk_sizes(root), done)


class Extras(Workspaces):
    """Mixed into the main window."""

    only_changes = False

    def toggle_changes(self):
        """Fade everything except changed files and the files that use them directly."""
        self.only_changes = not self.only_changes
        self.statusBar().showMessage("Changed files view on" if self.only_changes else "Changed files view off")
        self.mark_git()

    def smooth_scrolling(self):
        for view in self.findChildren(QAbstractItemView):
            view.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
            view.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)

    def setup_extras(self):
        QShortcut(QKeySequence("Ctrl+Shift+G"), self, self.toggle_changes)
        QTimer.singleShot(0, self, self.smooth_scrolling)
        for view in (self.tree, self.finder.results, self.view, *(t for t, _ in self.panes)):
            QShortcut(QKeySequence("Space"), view, self.preview, context=Qt.WidgetWithChildrenShortcut)
        QShortcut(QKeySequence("Ctrl+Shift+F"), self, self.search_inside)
        QShortcut(QKeySequence("Ctrl+Shift+D"), self, self.find_duplicates)
        QTimer(self, interval=10000, timeout=self.mark_git).start()

    def extra_commands(self):
        return [("Show changed files and their users", "Ctrl+Shift+G", self.toggle_changes),
                ("Search inside files", "Ctrl+Shift+F", self.search_inside),
                ("Find duplicate files", "Ctrl+Shift+D", self.find_duplicates),
                ("Preview selected file", "Space", self.preview),
                ("Disk space map", "", self.space_map),
                ("Workspace: open", "", self.open_workspace),
                ("Workspace: add selected files", "", self.add_selected),
                ("Workspace: add an app", "", self.add_app),
                ("Workspace: clear", "", self.clear_workspace)]

    def preview(self):
        paths = [p for p in self.selection() if p.is_file()]
        if not paths:
            return self.statusBar().showMessage("Select a file first.")
        path, box = paths[0], QDialog(self)
        box.setWindowTitle(path.name)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.resize(760, 560)
        col, picture = QVBoxLayout(box), QPixmap(str(path))
        if not picture.isNull():
            view = QLabel(alignment=Qt.AlignCenter)
            view.setPixmap(picture.scaled(720, 520, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            try:
                with open(path, "rb") as f:
                    data = f.read(100_000)
            except OSError as e:
                return self.report(path, e)
            view = QPlainTextEdit(readOnly=True)
            view.setPlainText("No preview for this file type." if b"\0" in data else data.decode("utf-8", "replace"))
        col.addWidget(view)
        QShortcut(QKeySequence("Space"), box, box.close)
        view.setFocusPolicy(Qt.NoFocus)
        box.show()

    def scan_root(self):
        if self.stack.currentIndex() and self.root and Path(self.root).is_dir():
            return Path(self.root)
        return self.folder

    def search_inside(self):
        word, ok = QInputDialog.getText(self, "Search inside files", f"Text to find in {self.scan_root()}")
        if ok and word.strip():
            root = self.scan_root()
            self.run_scan("Matches", lambda: [(None, grep(root, word.strip()))])

    def find_duplicates(self):
        root = self.scan_root()
        self.run_scan("Duplicates", lambda: [(f"{len(g)} identical files", [(p, "") for p in g])
                                             for g in duplicates(root)])

    def run_scan(self, title, work):
        self.statusBar().showMessage(f"{title}: scanning...")

        def done(groups):
            if isinstance(groups, Exception):
                return self.statusBar().showMessage(f"That did not work: {groups}")
            self.statusBar().clearMessage()
            box = QDialog(self)
            box.setWindowTitle(f"{title} (first {MAX_FILES:,} files at most)")
            box.resize(900, 520)
            col, tree = QVBoxLayout(box), QTreeWidget()
            tree.setHeaderLabels(["File", "Detail"])
            tree.setColumnWidth(0, 520)
            tree.setSelectionMode(QTreeWidget.ExtendedSelection)
            for head, rows in groups:
                parent = QTreeWidgetItem(tree, [head]) if head else tree
                for path, detail in rows:
                    QTreeWidgetItem(parent, [str(path), detail]).setData(0, Qt.UserRole, str(path))
            tree.expandAll()
            if not tree.topLevelItemCount() or (groups and not groups[0][1]):
                QTreeWidgetItem(tree, ["Nothing found."])
            tree.itemDoubleClicked.connect(
                lambda i: i.data(0, Qt.UserRole) and self.open_file(Path(i.data(0, Qt.UserRole))))
            delete = QPushButton("Delete selected to Recycle Bin")

            def remove():
                chosen = [i for i in tree.selectedItems() if i.data(0, Qt.UserRole)]
                if title == "Duplicates":
                    lost = 0
                    for n in range(tree.topLevelItemCount()):
                        group = tree.topLevelItem(n)
                        left = [group.child(c) for c in range(group.childCount()) if not group.child(c).isHidden()]
                        lost += bool(left) and all(i.isSelected() for i in left)
                    if lost and QMessageBox.question(
                            box, "Delete every copy?", f"For {lost} file(s) no copy would be left. "
                            "They would all go to the Recycle Bin. Continue?",
                            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                        return
                def hide():
                    for i in chosen:
                        if isValid(tree) and not os.path.lexists(i.data(0, Qt.UserRole)):
                            i.setHidden(True)

                self.delete([Path(i.data(0, Qt.UserRole)) for i in chosen], hide)

            delete.clicked.connect(remove)
            col.addWidget(tree)
            col.addWidget(delete)
            box.show()

        in_background(self, work, done)

    def mark_secrets(self):
        """A red ! on files the commit screen's leak check would warn about."""
        boxes, root = dict(self.boxes), self.root
        seen = self.__dict__.setdefault("scanned", {})

        def work():
            risky = set()
            for f in boxes:
                try:
                    info = f.stat()
                    if seen.get(f, (None,))[0] != info.st_mtime:
                        text = f.read_text("utf-8", "ignore") if info.st_size <= 500_000 else ""
                        seen[f] = info.st_mtime, bool(gitui.SECRET_FILE.search(f.as_posix())
                                                      or any(p.search(text) for _, p in gitui.SECRETS))
                    if seen[f][1]:
                        risky.add(f)
                except OSError:
                    continue
            return risky

        def done(risky):
            if isinstance(risky, Exception) or root != self.root:
                return
            for f, box in self.boxes.items():
                flag = getattr(box, "flag", None)
                if flag is None:
                    flag = box.flag = QGraphicsSimpleTextItem("!", box)
                    flag.setFont(QFont("Consolas", 16, QFont.Bold))
                    flag.setBrush(QBrush(QColor("#f85149")))
                    flag.setPos(box.boundingRect().left() + 8, box.boundingRect().top() + 4)
                    flag.setToolTip("May contain a password or key")
                flag.setVisible(f in risky)

        in_background(self, work, done)

    def mark_git(self):
        """Letter badge on each changed file's box: M changed, A added, ? new."""
        if not (self.stack.currentIndex() and self.root and Path(self.root).is_dir()):
            if self.stack.currentIndex():
                self.mark_secrets()
            return
        self.mark_secrets()
        root = self.root

        def done(status):
            if isinstance(status, Exception) or root != self.root:
                return
            for box in self.boxes.values():
                badge = getattr(box, "badge", None)
                if badge is None:
                    badge = box.badge = QGraphicsSimpleTextItem(box)
                    badge.setFont(QFont("Consolas", 14, QFont.Bold))
                    badge.setPos(box.boundingRect().topRight().x() - 20, box.boundingRect().top() + 4)
                letter = status.get(os.path.normcase(box.path), "")
                badge.setText(letter)
                badge.setBrush(QBrush(QColor("#3fb950" if letter in "A?" else "#d29922")))
            changed = {f for f in self.boxes if os.path.normcase(f) in status}
            keep = changed | {user for user, used in self.links if used in changed}
            for f, box in self.boxes.items():
                box.setOpacity(0.25 if self.only_changes and f not in keep else 1.0)

        in_background(self, lambda: {os.path.normcase(p): s for p, s in git_status(root).items()}, done)


CELL_W, CELL_H = 215, 115


def folder_layout(files):
    """{file: [x, y]}: one block per folder, blocks wrapped into rows."""
    groups = {}
    for f in files:
        groups.setdefault(f.parent, []).append(f)
    wide = max(1600, int((len(files) * CELL_W * CELL_H * 2) ** 0.5))
    spots, x, y, tallest = {}, 0, 0, 0
    for folder in sorted(groups):
        group = sorted(groups[folder])
        cols = max(1, round(len(group) ** 0.5))
        w, h = cols * CELL_W, ((len(group) - 1) // cols + 1) * CELL_H
        if x and x + w > wide:
            x, y, tallest = 0, y + tallest + 100, 0
        for i, f in enumerate(group):
            spots[f] = [x + i % cols * CELL_W, y + i // cols * CELL_H]
        x, tallest = x + w + 90, max(tallest, h)
    return spots


class Frame(QGraphicsRectItem):
    """Outline and name around one folder's boxes; follows them when they are dragged."""
    def __init__(self, name, boxes, color):
        super().__init__()
        self.boxes = boxes
        self.setZValue(-1)
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setPen(QPen(QColor(color), 2, Qt.DashLine))
        self.label = QGraphicsSimpleTextItem(name, self)
        self.label.setBrush(QColor(color))
        self.label.setFont(QFont("Segoe UI", 13, QFont.Bold))
        for box in boxes:
            box.frame = self
        self.fit()

    def fit(self):
        area = QRectF()
        for box in self.boxes:
            area = area.united(box.mapRectToScene(box.boundingRect()))
        area.adjust(-6, -26, 6, 6)
        self.setRect(area)
        self.label.setPos(area.left() + 8, area.top() + 4)


def disk_sizes(root):
    """{folder: {child: bytes}} for everything under root. Links are not followed."""
    tree, total = {}, {}
    for folder, dirs, names in os.walk(root, topdown=False):
        here = Path(folder)
        items = {}
        for name in names:
            try:
                items[here / name] = os.lstat(here / name).st_size
            except OSError:
                pass
        for d in dirs:
            if here / d in total:
                items[here / d] = total[here / d]
        tree[here], total[here] = items, sum(items.values())
    return tree


def split(items, x, y, w, h):
    """Treemap: halve the list by size, cut the longer side to match. items = [(path, size)], largest first."""
    if len(items) == 1:
        return [(items[0][0], items[0][1], QRectF(x, y, w, h))]
    total, run, cut = sum(s for _, s in items), 0, 0
    while cut < len(items) - 1 and run < total / 2:
        run += items[cut][1]
        cut += 1
    share = run / total
    if w >= h:
        return split(items[:cut], x, y, w * share, h) + split(items[cut:], x + w * share, y, w * (1 - share), h)
    return split(items[:cut], x, y, w, h * share) + split(items[cut:], x, y + h * share, w, h * (1 - share))


class SpaceMap(QDialog):
    """Bigger rectangle, more disk. Click a folder to go in, right-click to go up. Changes nothing."""
    def __init__(self, parent, root, tree):
        super().__init__(parent)
        self.root, self.folder, self.tree, self.cells = root, root, tree, []
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(1000, 640)
        self.show_folder(root)

    def show_folder(self, folder):
        self.folder = folder
        total = sum(self.tree.get(folder, {}).values())
        self.setWindowTitle(f"{folder}  ·  {human(total)}  ·  right-click to go up")
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        items = sorted(((k, s) for k, s in self.tree.get(self.folder, {}).items() if s), key=lambda i: -i[1])[:80]
        self.cells = split(items, 0, 0, self.width(), self.height()) if items else []
        for path, size, r in self.cells:
            folder = path in self.tree
            p.setPen(QColor("white"))
            p.setBrush(QColor.fromHsv(sum(map(ord, path.name)) * 47 % 360, 150 if folder else 70, 150))
            p.drawRect(r)
            if r.width() > 60 and r.height() > 34:
                name = p.fontMetrics().elidedText(path.name, Qt.ElideMiddle, int(r.width()) - 8)
                p.drawText(r.adjusted(4, 2, -4, -2), Qt.AlignLeft | Qt.AlignTop, f"{name}\n{human(size)}")

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            if self.folder != self.root:
                self.show_folder(self.folder.parent)
            return
        for path, _, r in self.cells:
            if path in self.tree and r.contains(e.position()):
                return self.show_folder(path)
