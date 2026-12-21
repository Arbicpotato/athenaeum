"""Everyday file actions: delete to the Recycle Bin, cut/copy/paste, new items, drag and drop, drives."""
import os, shutil, struct, sys
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QFile, QMimeData, QObject, QPoint, QStorageInfo, Qt, QTimer, QUrl
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QInputDialog, QListWidget, QListWidgetItem, QPushButton

import backend
from fx import Busy, Toast
from panels import in_background

CUT = 'application/x-qt-windows-mime;value="Preferred DropEffect"'  # how Explorer marks cut files


def trash(path):
    """Send to the Recycle Bin. Returns where it went ('' if unknown). Never deletes for good."""
    item = QFile(str(path))
    if not item.moveToTrash():
        raise OSError("Could not move it to the Recycle Bin.")
    now = item.fileName()
    return "" if Path(now) == Path(path) else now


def free_name(folder, source):
    """'a.txt', then 'a - Copy.txt', 'a - Copy (2).txt': never overwrite."""
    stem, ext = (source.name, "") if source.is_dir() else (source.stem, source.suffix)
    target, n = folder / source.name, 1
    while os.path.lexists(target):
        target = folder / f"{stem} - Copy{f' ({n})' if n > 1 else ''}{ext}"
        n += 1
    return target


def copy(source, folder):
    """Copy into folder under a free name. Returns the new path."""
    source, folder = Path(source), Path(folder)
    if not folder.is_dir():
        raise OSError("That destination folder does not exist.")
    if source.is_dir() and (folder.resolve() == source.resolve() or source.resolve() in folder.resolve().parents):
        raise OSError("A folder cannot be copied into itself.")
    if not os.path.lexists(source):
        raise OSError("That file is no longer there.")
    target = free_name(folder, source)
    try:
        if source.is_dir():
            shutil.copytree(source, target, symlinks=True)
        else:
            shutil.copy2(source, target, follow_symlinks=False)
    except OSError:  # leave no half copy behind; target did not exist before this call
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, ignore_errors=True)
        elif os.path.lexists(target):
            target.unlink()
        raise
    return target


def local_paths(mime):
    return [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()] if mime else []  # empty clipboard


def drives():
    """[(label, root)] of every ready drive, USB sticks included."""
    found = []
    for volume in QStorageInfo.mountedVolumes():
        root = volume.rootPath()
        if not (volume.isValid() and volume.isReady()):
            continue
        if sys.platform != "win32" and root != "/" and not root.startswith(("/media", "/mnt", "/Volumes", "/run/media")):
            continue
        free = backend.human(volume.bytesAvailable())
        found.append((f"{volume.name() or 'Drive'} ({root.rstrip('/') or '/'})  {free} free", root))
    return found


class Dropper(QObject):
    """Accepts files dragged onto a folder view, from inside the app or from any other app."""
    def __init__(self, win, tree):
        super().__init__(tree)
        self.win, self.tree = win, tree
        tree.setDragEnabled(True)
        tree.setAcceptDrops(True)
        tree.viewport().setAcceptDrops(True)
        tree.viewport().installEventFilter(self)
        self.hover = None  # folder waiting to open while something is dragged over it
        self.spring = QTimer(self, singleShot=True, interval=800, timeout=self.open_hovered)

    def folder_at(self, pos):
        """The folder under the pointer, else the folder being shown."""
        model, index = self.tree.model(), self.tree.indexAt(pos).siblingAtColumn(0)
        for i in (index, self.tree.rootIndex()):
            if not i.isValid():
                continue
            if hasattr(model, "mapToSource"):
                i, path = model.mapToSource(i), model.sourceModel().filePath(model.mapToSource(i))
            else:
                path = model.filePath(i)
            if path and Path(path).is_dir():
                return Path(path)
        return None

    def watch_hover(self, pos, paths):
        index = self.tree.indexAt(pos).siblingAtColumn(0)
        folder = self.folder_at(pos) if index.isValid() else None
        if folder == self.tree_root() or folder in paths:
            folder = None
        if folder != self.hover:
            self.hover = folder
            self.spring.start() if folder else self.spring.stop()

    def tree_root(self):
        return self.folder_at(QPoint(-1, -1))

    def open_hovered(self):
        folder, model = self.hover, self.tree.model()
        if folder is None:
            return
        if self.tree is self.win.tree:
            self.win.go(folder)
        elif hasattr(model, "filePath"):  # side-by-side panes expand in place
            self.tree.expand(model.index(str(folder)))

    def eventFilter(self, obj, e):
        if e.type() in (QEvent.DragLeave, QEvent.Drop):
            self.hover = None
            self.spring.stop()
        if e.type() not in (QEvent.DragEnter, QEvent.DragMove, QEvent.Drop):
            return False
        paths, folder = local_paths(e.mimeData()), self.folder_at(e.position().toPoint())
        if not paths or folder is None:
            e.ignore()
            return True
        if e.type() != QEvent.Drop:
            self.watch_hover(e.position().toPoint(), paths)
        keys = e.modifiers()
        if keys & Qt.ControlModifier:
            move = False
        elif keys & Qt.ShiftModifier:
            move = True
        else:  # like Explorer: move within a drive, copy across drives
            move = all(os.path.splitdrive(p)[0].lower() == os.path.splitdrive(folder)[0].lower() for p in paths)
        move = move and bool(e.possibleActions() & Qt.MoveAction)
        # dropping something back where it already is must not make a copy by accident
        if all(p.parent == folder for p in paths) and not keys & Qt.ControlModifier or folder in paths:
            # still accept the entry, or no move events arrive and hovering never works
            e.accept() if e.type() == QEvent.DragEnter else e.ignore()
            return True
        # CopyAction even for a move: we do the moving, so the other app must not delete anything
        e.setDropAction(Qt.CopyAction)
        e.accept()
        if e.type() == QEvent.Drop:
            QTimer.singleShot(0, lambda: self.win.transfer(paths, folder, move))
        return True


class BinButton(QPushButton):
    """Click to open the Recycle Bin; drop files on it to delete them (Ctrl+Z restores)."""
    def __init__(self, win):
        super().__init__("\U0001F5D1 Recycle Bin")
        self.win = win
        self.setAcceptDrops(True)
        self.clicked.connect(self.open_bin)

    def open_bin(self):
        if sys.platform == "win32":
            os.startfile("shell:RecycleBinFolder")
        else:
            self.win.statusBar().showMessage("Opening the bin only works on Windows.")

    def dragEnterEvent(self, e):
        if local_paths(e.mimeData()):
            e.setDropAction(Qt.CopyAction)  # we delete it ourselves
            e.accept()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        paths = local_paths(e.mimeData())
        self.dragEnterEvent(e)
        QTimer.singleShot(0, lambda: self.win.delete(paths))


class FileOps:
    """Mixed into the main window."""

    def setup_fileops(self):
        views = [self.tree, self.finder.results, self.view, *(tree for tree, _ in self.panes)]
        for view in views:  # tied to the file views, so typing in text boxes is left alone
            for keys, fn in (("Del", lambda: self.delete(self.selection())),
                             ("Ctrl+C", lambda: self.to_clipboard(self.selection(), False)),
                             ("Ctrl+X", lambda: self.to_clipboard(self.selection(), True)),
                             ("Ctrl+V", self.paste), ("Ctrl+Z", self.undo),
                             ("Ctrl+Shift+N", lambda: self.create(folder=True))):
                QShortcut(QKeySequence(keys), view, fn, context=Qt.WidgetWithChildrenShortcut)
        for tree in (self.tree, *(tree for tree, _ in self.panes)):
            Dropper(self, tree)
        self.drive_timer = QTimer(self, interval=3000, timeout=self.list_drives)
        self.drive_timer.start()
        self.list_drives()

    def file_commands(self):
        return [("New folder", "Ctrl+Shift+N", lambda: self.create(folder=True)),
                ("New file", "", lambda: self.create(folder=False)),
                ("Copy selected files", "Ctrl+C", lambda: self.to_clipboard(self.selection(), False)),
                ("Cut selected files", "Ctrl+X", lambda: self.to_clipboard(self.selection(), True)),
                ("Paste", "Ctrl+V", self.paste),
                ("Delete to Recycle Bin", "Del", lambda: self.delete(self.selection()))]

    def add_file_actions(self, menu, paths):
        """Put these at the foot of a right-click menu."""
        menu.addSeparator()
        if paths:
            menu.addAction("Cut\tCtrl+X", lambda: self.to_clipboard(paths, True))
            menu.addAction("Copy\tCtrl+C", lambda: self.to_clipboard(paths, False))
        if self.current_folder():
            paste = menu.addAction("Paste\tCtrl+V", self.paste)
            paste.setEnabled(bool(local_paths(QApplication.clipboard().mimeData())))
            menu.addAction("New folder\tCtrl+Shift+N", lambda: self.create(folder=True))
            menu.addAction("New file", lambda: self.create(folder=False))
        if paths:
            menu.addAction("Delete\tDel", lambda: self.delete(paths))

    def current_folder(self):
        """Where Paste and New put things, or None when no single folder is on screen."""
        if self.stack.currentIndex() == 0:
            return None if self.finder.active() else self.folder
        if self.tabs.currentWidget() is self.view:
            return Path(self.root) if self.key and self.root and Path(self.root).is_dir() else None
        for tree, model in self.panes:
            if tree.hasFocus():
                return Path(model.filePath(tree.rootIndex()))
        return None

    def undoable(self, message, undo):
        def once():
            if once in self.history:
                self.history.remove(once)
                undo()
                self.files_changed()

        self.history.append(once)
        Toast(self, message, once)

    def files_changed(self):
        if self.key:
            self.stamp = None
            self.refresh(force=True)

    def delete(self, paths):
        paths = [p for p in paths if os.path.lexists(p)]
        if not paths:
            return self.statusBar().showMessage("Select a file first.")
        gone, problem = [], None
        for p in paths:
            if p == Path.home() or p.parent == p:
                problem = (p, "your home folder and whole drives are protected")
                continue
            try:
                gone.append((p, trash(p)))
            except OSError as e:
                problem = (p, e)
        if gone:
            self.files_changed()

            def restore():
                for old, now in reversed(gone):
                    try:
                        if not now or os.path.lexists(old):
                            raise OSError("restore it from the Recycle Bin by hand")
                        old.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(now, str(old))
                    except OSError as e:
                        self.report(old, e)

            self.undoable(f"Sent {len(gone)} item(s) to the Recycle Bin", restore)
        if problem:
            self.report(*problem)

    def to_clipboard(self, paths, cut):
        if not paths:
            return self.statusBar().showMessage("Select a file first.")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        mime.setData(CUT, QByteArray(struct.pack("<I", 2 if cut else 5)))
        QApplication.clipboard().setMimeData(mime)
        self.statusBar().showMessage(f"{'Cut' if cut else 'Copied'} {len(paths)} item(s).", 4000)

    def paste(self):
        folder, mime = self.current_folder(), QApplication.clipboard().mimeData()
        paths = local_paths(mime)
        if folder is None:
            return self.statusBar().showMessage("Open a folder to paste into.")
        if not paths:
            return self.statusBar().showMessage("Nothing to paste.")
        effect = bytes(mime.data(CUT))
        cut = bool(effect) and bool(effect[0] & 2) and not effect[0] & 1
        if cut:
            QApplication.clipboard().clear()
        self.transfer(paths, folder, cut)

    def transfer(self, paths, folder, move):
        """Copy or move on a background thread, so big files do not freeze the window."""
        if move:
            paths = [p for p in paths if p.parent != folder]
        if not paths:
            return
        self.save()
        busy = Busy(self, f"{'Moving' if move else 'Copying'} {len(paths)} item(s)")

        def work():
            done, problem = [], None
            for p in paths:
                try:
                    done.append((p, (backend.move if move else copy)(p, folder)))
                except OSError as e:
                    problem = (p, e)
            return done, problem

        def finished(result):
            busy.finish()
            if isinstance(result, Exception):
                return self.statusBar().showMessage(f"That did not work: {result}")
            done, problem = result
            if done:
                if move:
                    self.paths_changed(done)

                    def undo():
                        back = []
                        for old, new in done:
                            try:
                                back.append((new, backend.move(new, old.parent)))
                            except OSError as e:
                                self.report(new, e)
                        self.paths_changed(back)
                else:
                    def undo():
                        for _, new in done:
                            try:
                                trash(new)
                            except OSError as e:
                                self.report(new, e)

                self.files_changed()
                self.undoable(f"{'Moved' if move else 'Copied'} {len(done)} item(s) to {folder.name or folder}", undo)
            if problem:
                self.report(*problem)

        in_background(self, work, finished)

    def create(self, folder):
        where, kind = self.current_folder(), "folder" if folder else "file"
        if where is None:
            return self.statusBar().showMessage(f"Open a folder to make a new {kind} in.")
        name, ok = QInputDialog.getText(self, f"New {kind}", "Name", text=f"New {kind}" + ("" if folder else ".txt"))
        name = name.strip()
        if not ok or not name:
            return
        if backend.BAD_NAME.search(name) or not name.strip("."):
            return self.statusBar().showMessage("That name has characters Windows does not allow.")
        new = where / name
        try:
            if folder:
                new.mkdir()
            else:
                new.open("x").close()
        except FileExistsError:
            return self.statusBar().showMessage("Not created: that name already exists.")
        except OSError as e:
            return self.statusBar().showMessage(f"Could not create it: {e}")
        self.files_changed()
        self.undoable(f"Created {name}", lambda: trash(new))

    def list_drives(self):
        found = drives()
        if found == getattr(self, "drive_cache", None):
            return
        self.drive_cache = found
        self.drives.clear()
        for label, root in found:
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, Path(root))
            item.setToolTip(label)
            self.drives.addItem(item)
        if not self.folder.is_dir():  # the stick holding the open folder was pulled out
            self.go(Path.home())
