"""The things people expect from File Explorer: hidden files, icon views, zip, shortcuts, drive actions."""
import os, time, zipfile
from pathlib import Path

from PySide6.QtCore import QDir, QFile, QItemSelectionModel, QSize, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QListView, QMenu, QMessageBox)

import backend
import winshell
from fileops import Dropper, local_paths, trash

VIEWS = {"Details": None, "Icons": 48, "Large icons": 128}


class DropList(Dropper):
    """Dropping files onto a pinned folder or a drive."""
    def __init__(self, win, places):
        super().__init__(win, places)
        places.setDragEnabled(False)

    def folder_at(self, pos):
        item = self.tree.itemAt(pos)
        folder = item.data(Qt.UserRole) if item else None
        return folder if folder and folder.is_dir() else None

    def watch_hover(self, pos, paths):
        pass


def make_zip(paths, target, cancel):
    if len({p.name.lower() for p in paths}) < len(paths):
        raise OSError("Two of the selected items have the same name.")
    part = backend._temp(target.parent)
    try:
        with zipfile.ZipFile(part, "x", zipfile.ZIP_DEFLATED, strict_timestamps=False) as out:
            for top in paths:
                inside = (Path(d, n) for d, dirs, names in os.walk(top) for n in dirs + names)
                for p in (top, *inside):
                    if cancel.is_set():
                        raise backend.Cancelled
                    if p == part:  # zipping the folder the zip is being made in
                        continue
                    out.write(p, p.relative_to(top.parent))
        if os.path.lexists(target):
            raise OSError(f"{target.name} already exists there.")
        os.rename(part, target)
    finally:
        backend.remove(part)


def unzip(source, target, cancel):
    part = backend._temp(target.parent)
    try:
        with zipfile.ZipFile(source) as z:
            size = sum(i.file_size for i in z.infolist())
            if size > backend.shutil.disk_usage(target.parent).free:
                raise OSError(f"Not enough free space: {backend.human(size)} is needed.")
            part.mkdir()
            for item in z.infolist():
                if cancel.is_set():
                    raise backend.Cancelled
                z.extract(item, part)  # zipfile drops "..", so nothing lands outside the folder
        if os.path.lexists(target):
            raise OSError(f"{target.name} already exists there.")
        os.rename(part, target)
    finally:
        backend.remove(part)


class Explorer:
    """Mixed into the main window."""

    def build_view_options(self, column):
        """The view picker and the hidden-files switch under the side panel."""
        self.view_mode = QComboBox()
        self.view_mode.addItems(list(VIEWS))
        self.view_mode.currentTextChanged.connect(self.set_view)
        column.addWidget(self.view_mode)
        self.hidden_box = QCheckBox("Show hidden files (Ctrl+H)")
        self.hidden_box.toggled.connect(self.set_hidden)
        column.addWidget(self.hidden_box)

    def build_icons(self):
        """The icon view shares the list's model and selection, so every action works on both."""
        self.icons = QListView(viewMode=QListView.IconMode, resizeMode=QListView.Adjust,
                               movement=QListView.Static, wordWrap=True)
        self.icons.setModel(self.sizes)
        self.icons.setSelectionModel(self.tree.selectionModel())
        self.icons.setSelectionMode(QListView.ExtendedSelection)
        self.icons.setSelectionBehavior(QListView.SelectRows)
        self.icons.setSelectionRectVisible(True)
        self.icons.activated.connect(self.activate)
        self.icons.setContextMenuPolicy(Qt.CustomContextMenu)
        self.icons.customContextMenuRequested.connect(
            lambda pos: self.file_menu(self.tree_paths(self.tree), self.icons.viewport().mapToGlobal(pos)))
        self.icons.hide()
        return self.icons

    def set_view(self, name):
        size = VIEWS.get(name)
        self.sizes.thumbs = bool(size)
        if size:
            self.icons.setIconSize(QSize(size, size))
            self.icons.setGridSize(QSize(max(size + 32, 110), size + 52))
        self.prefs["view"] = name
        self.show_file_view()

    def show_file_view(self):
        """Search results, the details list or the icons: whichever is wanted now."""
        searching, icons = self.finder.active(), bool(VIEWS.get(self.view_mode.currentText()))
        self.tree.setVisible(not searching and not icons)
        self.icons.setVisible(not searching and icons)

    def set_hidden(self, on):
        flags = QDir.AllEntries | QDir.NoDotAndDotDot | QDir.AllDirs
        for model in (self.files, *(model for _, model in self.panes)):
            model.setFilter(flags | QDir.Hidden if on else flags)
        self.prefs["hidden"] = on

    def setup_explorer(self):
        self.to_reveal, self.reveal_tries = set(), 0
        self.reveal_timer = QTimer(self, interval=100, timeout=self.try_reveal)
        QApplication.clipboard().dataChanged.connect(self.dim_cut)
        self.view_mode.setCurrentText(self.prefs.get("view", "Details"))
        self.hidden_box.setChecked(self.prefs.get("hidden", False))
        self.set_hidden(self.hidden_box.isChecked())
        QShortcut(QKeySequence("Ctrl+H"), self, self.hidden_box.toggle)
        for view in (self.tree, self.icons, self.finder.results, self.view, *(t for t, _ in self.panes)):
            for keys, fn in (("Shift+Del", lambda: self.delete_for_good(self.selection())),
                             ("Ctrl+Y", self.redo),
                             ("Alt+Return", lambda: self.properties(self.selection())),
                             ("Alt+Enter", lambda: self.properties(self.selection())),
                             ("Ctrl+Shift+C", lambda: self.copy_path(self.selection()))):
                QShortcut(QKeySequence(keys), view, fn, context=Qt.WidgetWithChildrenShortcut)
        for view in (self.tree, self.icons):
            QShortcut(QKeySequence("Backspace"), view, self.back, context=Qt.WidgetShortcut)
        for places in (self.pins, self.drives):
            DropList(self, places)
        self.drives.setContextMenuPolicy(Qt.CustomContextMenu)
        self.drives.customContextMenuRequested.connect(self.drive_menu)

    def explorer_commands(self):
        commands = [("Redo", "Ctrl+Y", self.redo),
                    ("Show or hide hidden files", "Ctrl+H", self.hidden_box.toggle),
                    *((f"View: {name}", "", lambda n=name: self.view_mode.setCurrentText(n)) for name in VIEWS),
                    ("Properties", "Alt+Enter", lambda: self.properties(self.selection())),
                    ("Copy as path", "Ctrl+Shift+C", lambda: self.copy_path(self.selection())),
                    ("Compress to zip", "", lambda: self.compress(self.selection()))]
        if winshell.WINDOWS:
            commands += [("Map network drive", "", lambda: winshell.map_drive(int(self.winId()))),
                         ("Disconnect network drive", "", lambda: winshell.disconnect_drive(int(self.winId()))),
                         ("Open Network in File Explorer", "", winshell.open_network)]
        return commands

    def add_explorer_actions(self, menu, paths):
        if not paths:
            return
        one = paths[0] if len(paths) == 1 else None
        menu.addSeparator()
        if one and one.is_file():
            if winshell.WINDOWS:
                menu.addAction("Open with...", lambda: self.safely("Could not open", one, winshell.open_with, one))
            if one.suffix.lower() == ".zip":
                menu.addAction("Extract all", lambda: self.extract(one))
        menu.addAction("Compress to zip", lambda: self.compress(paths))
        menu.addAction("Create shortcut", lambda: self.create_shortcut(paths))
        menu.addAction("Copy as path\tCtrl+Shift+C", lambda: self.copy_path(paths))
        menu.addAction("Properties\tAlt+Enter", lambda: self.properties(paths))
        if winshell.WINDOWS and len({p.parent for p in paths}) == 1:
            menu.addAction("Windows menu...", lambda: self.safely(
                "Could not show the Windows menu", paths[0], winshell.context_menu, int(self.winId()), paths))

    def safely(self, title, path, function, *args):
        try:
            function(*args)
        except Exception as e:  # Windows and pywin32 raise their own error types
            self.problems(title, [(path, e)])

    # ---- one item or a few

    def properties(self, paths):
        if not paths:
            return self.statusBar().showMessage("Select a file first.")
        path = paths[0]
        if winshell.WINDOWS:
            return self.safely("No properties", path, winshell.properties, int(self.winId()), path)
        try:
            info = path.stat()
        except OSError as e:
            return self.problems("No properties", [(path, e)])
        size = backend.folder_size(str(path)) if path.is_dir() else info.st_size
        QMessageBox.information(self, "Properties", f"{path}\nSize: {backend.human(size)}\n"
                                                    f"Modified: {time.ctime(info.st_mtime)}")

    def copy_path(self, paths):
        if paths:
            QApplication.clipboard().setText("\n".join(f'"{os.path.normpath(p)}"' for p in paths))
            self.statusBar().showMessage(f"Copied {len(paths)} path(s).", 4000)

    def create_shortcut(self, paths):
        made, failed = [], []
        for p in paths:
            link = backend.free_name(p.parent, p, f"{p.name} - Shortcut.lnk")
            if QFile(str(p)).link(str(link)):  # a real .lnk on Windows
                made.append(link)
            else:
                failed.append((p, "the shortcut could not be created here"))
        if made:
            self.added(made, f"Created {len(made)} shortcut(s)", lambda: self.create_shortcut(paths))
        if failed:
            self.problems("No shortcut", failed)

    def added(self, new, message, redo):
        """Show newly made items, select them, and let Undo send them to the Recycle Bin."""
        for p in new:
            self.finder.index.add(p)
        self.files_changed()
        self.reveal(new)

        def undo(finish):
            failed = []
            for p in new:
                try:
                    if os.path.lexists(p):
                        trash(p)
                        self.finder.index.forget(p)
                except OSError as e:
                    failed.append((p, e))
            if failed:
                self.problems("Could not undo", failed)
                return finish(self.undo_blocked(), False)
            finish(True)

        self.undoable(message, undo, redo)

    def compress(self, paths):
        paths = [p for p in paths if os.path.lexists(p)]
        if not paths:
            return self.statusBar().showMessage("Select a file first.")
        stem = paths[0].name if paths[0].is_dir() else paths[0].stem
        target = backend.free_name(paths[0].parent, paths[0].parent / "a.zip", f"{stem}.zip")
        self.zip_job(f"Compressing {len(paths)} item(s)", paths, target,
                     lambda cancel: make_zip(paths, target, cancel), lambda: self.compress(paths))

    def extract(self, path):
        target = backend.free_name(path.parent, path.parent, path.stem)
        self.zip_job(f"Extracting {path.name}", [path], target,
                     lambda cancel: unzip(path, target, cancel), lambda: self.extract(path))

    def zip_job(self, title, paths, target, work, redo):
        if self.in_use(paths):
            return

        def run(cancel):
            try:
                work(cancel)
            except backend.Cancelled:
                return False
            except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as e:  # damaged or password protected
                raise OSError(e) from e
            return True

        def finished(done):
            if done:
                self.added([target], f"Created {target.name}", redo)

        self.background(title, paths, run, finished)

    def delete_for_good(self, paths):
        paths = [p for p in paths if os.path.lexists(p)]
        if not paths or self.in_use(paths):
            return
        what = paths[0].name if len(paths) == 1 else f"these {len(paths)} items"
        if QMessageBox.question(self.dialog_parent(), "Delete permanently",
                                f"Permanently delete {what}? This cannot be undone.",
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return

        def work(cancel):
            failed = []
            for p in paths:
                if cancel.is_set():
                    break
                try:
                    if backend.protected(p):
                        raise OSError("this folder is protected")
                    backend.remove(p)
                except OSError as e:
                    failed.append((p, e))
            return failed

        def finished(failed):
            for p in paths:
                if not os.path.lexists(p):
                    self.finder.index.forget(p)
            self.files_changed()
            if failed:
                self.problems("Could not delete everything", failed)

        self.background(f"Deleting {len(paths)} item(s)", paths, work, finished)

    # ---- drives

    def drive_menu(self, pos):
        item = self.drives.itemAt(pos)
        menu = QMenu(self)
        if item:
            root, hwnd = item.data(Qt.UserRole), int(self.winId())
            menu.addAction("Properties", lambda: self.properties([root]))
            if winshell.removable(root):
                menu.addAction("Eject", lambda: self.eject(root))
                menu.addAction("Format...", lambda: self.safely("Cannot format", root, winshell.format_drive, hwnd, root))
        for name, _, fn in self.explorer_commands():
            if "network" in name.lower():
                menu.addAction(name, fn)
        if not menu.isEmpty():
            menu.exec(self.drives.viewport().mapToGlobal(pos))

    def eject(self, root):
        if self.jobs:
            return self.statusBar().showMessage("Wait for the current file job to finish, then eject.")
        if self.folder == root or root in self.folder.parents:
            self.go(Path.home())  # the open folder would keep the drive busy
        self.safely("Cannot eject", root, winshell.eject, root)

    # ---- showing what is cut, and what was just made

    def dim_cut(self):
        from fileops import CUT
        mime = QApplication.clipboard().mimeData()
        effect = bytes(mime.data(CUT)) if mime else b""
        cut = effect and effect[0] & 2 and not effect[0] & 1
        self.sizes.cut = {p.as_posix() for p in local_paths(mime)} if cut else set()
        self.tree.viewport().update()
        self.icons.viewport().update()

    def reveal(self, paths):
        """Select these once the file list has noticed them."""
        self.to_reveal = {Path(p) for p in paths if Path(p).parent == self.folder}
        self.reveal_tries = 30
        if self.to_reveal:
            self.tree.selectionModel().clearSelection()
            self.reveal_timer.start()

    def try_reveal(self):
        self.reveal_tries -= 1
        for path in list(self.to_reveal):
            index = self.sizes.mapFromSource(self.files.index(str(path)))
            if index.isValid() and index.parent() == self.tree.rootIndex():
                self.tree.selectionModel().select(index, QItemSelectionModel.Select | QItemSelectionModel.Rows)
                view = self.icons if self.sizes.thumbs else self.tree
                view.scrollTo(index)
                self.to_reveal.discard(path)
        if not self.to_reveal or self.reveal_tries <= 0:
            self.reveal_timer.stop()
