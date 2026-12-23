"""Everyday file actions: delete to the Recycle Bin, cut/copy/paste, new items, drag and drop, drives."""
import copy as copying, os, shutil, struct, sys, threading
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QFile, QMimeData, QObject, QPoint, QStorageInfo, Qt, QTimer, QUrl
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QCheckBox, QInputDialog, QListWidget, QListWidgetItem, QMessageBox, QPushButton

import backend
import history
import recycle
from band import Band
from fx import Busy, Toast
from panels import in_background

CUT = 'application/x-qt-windows-mime;value="Preferred DropEffect"'  # how Explorer marks cut files
QUEUE = threading.Lock()  # one file job at a time, so two can never fight over a name


def _com():
    if sys.platform == "win32":  # the Recycle Bin needs COM on a background thread
        __import__("ctypes").windll.ole32.CoInitializeEx(None, 2)


def _overlap(a, b):
    return a == b or a in b.parents or b in a.parents


def trash(path):
    """Send to the Recycle Bin. Returns where it went ('' if unknown). Never deletes for good."""
    item = QFile(str(path))
    if not item.moveToTrash():
        raise OSError("Could not move it to the Recycle Bin.")
    now = item.fileName()
    return "" if Path(now) == Path(path) else now


def copy(source, folder):
    """Copy into folder under a free name. Returns the new path."""
    source, folder = Path(source), Path(folder)
    target = backend.free_name(folder, source)
    backend.place(source, target, False)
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
        if self.tree in (self.win.tree, self.win.icons):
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
        recycle.show(self.win)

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
        views = [self.tree, self.icons, self.finder.results, self.view, *(tree for tree, _ in self.panes)]
        for view in views:  # tied to the file views, so typing in text boxes is left alone
            for keys, fn in (("Del", lambda: self.delete(self.selection())),
                             ("Ctrl+C", lambda: self.to_clipboard(self.selection(), False)),
                             ("Ctrl+X", lambda: self.to_clipboard(self.selection(), True)),
                             ("Ctrl+V", self.paste), ("Ctrl+Z", self.undo),
                             ("Ctrl+Shift+N", lambda: self.create(folder=True))):
                QShortcut(QKeySequence(keys), view, fn, context=Qt.WidgetWithChildrenShortcut)
        for tree in (self.tree, *(tree for tree, _ in self.panes)):
            Dropper(self, tree)
            Band(tree)  # installed last, so it sees the mouse first
        Dropper(self, self.icons)
        Band(self.finder.results)
        self.drive_timer = QTimer(self, interval=3000, timeout=self.list_drives)
        self.drive_timer.start()
        self.list_drives()

    def file_commands(self):
        return [("New folder", "Ctrl+Shift+N", lambda: self.create(folder=True)),
                ("New file", "", lambda: self.create(folder=False)),
                ("Copy selected files", "Ctrl+C", lambda: self.to_clipboard(self.selection(), False)),
                ("Cut selected files", "Ctrl+X", lambda: self.to_clipboard(self.selection(), True)),
                ("Paste", "Ctrl+V", self.paste),
                ("Delete to Recycle Bin", "Del", lambda: self.delete(self.selection())),
                *self.explorer_commands()]

    def add_file_actions(self, menu, paths):
        """Put these at the foot of a right-click menu."""
        menu.addSeparator()
        if paths:
            menu.addAction("Cut\tCtrl+X", lambda: self.to_clipboard(paths, True))
            menu.addAction("Copy\tCtrl+C", lambda: self.to_clipboard(paths, False))
        into = paths[0] if len(paths) == 1 and paths[0].is_dir() else None
        if into or self.current_folder():
            paste = menu.addAction(f"Paste into {into.name}".replace("&", "&&") if into else "Paste\tCtrl+V",
                                   lambda: self.paste(into))
            paste.setEnabled(bool(local_paths(QApplication.clipboard().mimeData())))
        if self.current_folder():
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

    def undoable(self, message, undo, redo=None):
        """undo(finish) reverses the action, then calls finish(True), or finish(False) to stay undoable."""
        def once():
            if once not in self.history:
                return
            if self.jobs:
                return self.statusBar().showMessage("Wait for the current file job to finish, then undo.")
            self.history.remove(once)

            def finish(done, undid=True):
                if not done:
                    self.history.append(once)
                self.files_changed()
                if done and undid:
                    if redo:
                        self.redos.append((message, redo))
                    self.notice(f"Undid: {message}", self.redo if redo else None)

            undo(finish)

        self.history.append(once)
        if message != self.redoing:  # something new happened: the old redo steps no longer fit
            self.redos.clear()
        self.redoing = None
        Toast(self, message, once)

    def notice(self, text, redo=None):
        Toast(self, text, redo, "Redo")

    def files_changed(self):
        self.leave_missing_folder()
        self.sizes.reset()  # 34: folder sizes are counted again
        self.tree.viewport().update()
        if self.finder.active():
            self.finder.run()
        if self.bin_refresh:
            self.bin_refresh()
        if self.key:
            self.stamp = None
            self.refresh(force=True)

    def leave_missing_folder(self):
        """The open folder was deleted or moved away: show the nearest one that is left."""
        folder = getattr(self, "folder", None)
        if folder and not folder.is_dir():
            self.go(next((p for p in folder.parents if p.is_dir()), Path.home()), remember=False)

    # ---- questions and problems

    def dialog_parent(self):
        return QApplication.activeWindow() or self

    def problems(self, title, failed, retry=None):
        """Every failure in one box, so none slips past in the status bar."""
        lines = []
        for path, error in failed[:12]:
            holders = backend.lockers(path) if Path(path).is_file() else None
            if holders:
                error = "open in " + ", ".join(f"{name} (process {pid})" for name, pid in holders)
            lines.append(f"{Path(path).name}: {error}")
        if len(failed) > 12:
            lines.append(f"...and {len(failed) - 12} more.")
        box = QMessageBox(QMessageBox.Warning, title, "\n\n".join(lines), parent=self.dialog_parent())
        box.setTextFormat(Qt.PlainText)
        again = box.addButton("Retry", QMessageBox.AcceptRole) if retry else None
        box.addButton("Skip" if retry else "Close", QMessageBox.RejectRole)
        box.exec()
        if again and box.clickedButton() == again:
            retry()

    def undo_blocked(self):
        """True to give up on an undo that did not work; otherwise it is kept for another try."""
        return QMessageBox.question(
            self.dialog_parent(), "Undo not finished", "Keep this step so you can try Undo again?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes) == QMessageBox.No

    def ask_conflict(self, source, target, several):
        """('replace', 'keep', 'skip' or 'cancel', apply to all the rest)."""
        kind = "folder" if target.is_dir() else "file"
        text = f"{target.parent} already has a {kind} named {target.name}."
        if kind == "folder":
            text += "\n\nReplace sends that whole folder to the Recycle Bin. The contents are not merged."
        else:
            text += "\n\nReplace sends the existing file to the Recycle Bin."
        box = QMessageBox(QMessageBox.Question, "Name already taken", text, parent=self.dialog_parent())
        box.setTextFormat(Qt.PlainText)
        buttons = {box.addButton(label, role): choice for label, role, choice in (
            ("Replace", QMessageBox.DestructiveRole, "replace"), ("Keep both", QMessageBox.AcceptRole, "keep"),
            ("Skip", QMessageBox.ActionRole, "skip"), ("Cancel", QMessageBox.RejectRole, "cancel"))}
        for button, choice in buttons.items():
            if choice == "skip":
                box.setDefaultButton(button)
            if choice == "cancel":
                box.setEscapeButton(button)
        every = QCheckBox("Do this for all remaining conflicts")
        if several:
            box.setCheckBox(every)
        box.exec()
        return buttons.get(box.clickedButton(), "cancel"), every.isChecked()

    # ---- the background jobs

    def in_use(self, paths):
        if any(_overlap(Path(p), busy) for p in paths for job in self.jobs.values() for busy in job):
            self.statusBar().showMessage("Those files are part of a job that is still running.", 6000)
            return True
        return False

    def background(self, title, paths, work, finished, progress=None):
        """Run work(cancel) off the screen thread, with a box that shows progress and can cancel."""
        cancel = threading.Event()
        busy = Busy(self, title, progress, cancel)
        self.jobs[cancel] = [Path(p) for p in paths]

        def queued():
            with QUEUE:
                _com()
                return work(cancel)

        def done(result):
            busy.finish()
            del self.jobs[cancel]
            if isinstance(result, Exception):
                self.problems("That did not work", [(Path(paths[0]), result)])
            else:
                finished(result)
            if self.closing and not self.jobs:
                self.close()

        in_background(self, queued, done)

    def plan(self, jobs, move):
        """Ask about taken names before anything changes. None means the person cancelled."""
        planned, skipped, taken, leaving, rest = [], [], set(), set(), None
        for n, (source, target) in enumerate(jobs):
            if source == target and move:
                continue
            action = "new"
            if source == target:
                action = "keep"  # pasting beside the original
            elif target in taken or os.path.lexists(target) and target not in leaving:
                action = rest
                if not action:
                    action, every = self.ask_conflict(source, target, len(jobs) - n > 1)
                    rest = action if every else None
                if action == "cancel":
                    return None
            if action == "skip":
                skipped.append((source, target))
                continue
            planned.append((source, target, action))
            if move:  # its old name is free for the jobs that follow
                taken.discard(source)
                leaving.add(source)
            taken.add(target)
            leaving.discard(target)
        return planned, skipped

    def run_jobs(self, jobs, move, title, finished, make_parents=False):
        """finished(done [(source, target, binned)], failed [(job, error)], skipped [job])."""
        if self.in_use([p for job in jobs for p in job]):
            return False
        answer = self.plan(jobs, move)
        if answer is None:
            return False
        planned, skipped = answer
        if not planned:
            finished([], [], skipped)
            return True
        progress, database = {"done": 0, "total": 0, "name": ""}, self.finder.database
        versions = self.versions

        def work(cancel):
            done, failed, index = [], [], backend.Index(database)
            for source, target, action in planned:
                if cancel.is_set():
                    skipped.append((source, target))
                    continue
                try:
                    if make_parents:
                        target.parent.mkdir(parents=True, exist_ok=True)
                    if action == "keep":
                        target = backend.free_name(target.parent, source, target.name)
                    binned, warning = backend.place(source, target, move, trash if action == "replace" else None,
                                                    progress, cancel)
                except backend.Cancelled:
                    skipped.append((source, target))
                    continue
                except OSError as e:
                    failed.append(((source, target), e))
                    continue
                done.append((source, target, binned))
                if warning:
                    failed.append(((source, target), warning))
                if binned is not None:
                    index.forget(target)
                if move:
                    history.moved(versions, source, target)
                if not (move and index.moved(source, target)):
                    index.add(target)
            index.db.close()
            return done, failed

        def after(result):
            finished(*result, skipped)

        self.background(title, [s for s, _, _ in planned], work, after, progress)
        return True

    def trash_all(self, paths, finished):
        """finished(gone [(path, where it went)], failed [(path, error)], not reached [path])."""
        database = self.finder.database

        def work(cancel):
            gone, failed, left, index = [], [], [], backend.Index(database)
            for p in paths:
                if cancel.is_set():
                    left.append(p)
                    continue
                if backend.protected(p):
                    failed.append((p, "your home folder, the folders above it and whole drives are protected"))
                    continue
                try:
                    gone.append((p, trash(p)))
                    index.forget(p)
                except OSError as e:
                    failed.append((p, e))
            index.db.close()
            return gone, failed, left

        self.background(f"Deleting {len(paths)} item(s)", paths, work, lambda r: finished(*r))

    def restore_items(self, items, finish, moved_back=False):
        """Undo helper: move each (where it is, where it was) back, keeping what could not be moved."""
        lost = [(old, "restore it from the Recycle Bin by hand") for now, old in items
                if not now or not os.path.lexists(now)]
        jobs = [(Path(now), old) for now, old in items if now and os.path.lexists(now)]

        def finished(done, failed, skipped):
            restored = {(s, t) for s, t, _ in done}
            items[:] = [(now, old) for now, old in items
                        if now and (Path(now), old) not in restored and (Path(now), old) in jobs]
            if moved_back:  # only real files carry notes; things coming out of the bin do not
                self.paths_changed([(s, t) for s, t, _ in done if s in moved_back])
            if lost or failed:
                self.problems("Could not undo everything", lost + [(job[1], e) for job, e in failed])
            finish(not items or bool(failed or lost) and self.undo_blocked(), not items and not lost)

        if not self.run_jobs(jobs, True, "Undoing", finished, make_parents=True):
            finish(False)

    # ---- actions

    def delete(self, paths, then=None):
        paths = [p for p in paths if os.path.lexists(p)]
        if not paths:
            return self.statusBar().showMessage("Select a file first.")
        if self.in_use(paths):
            return

        def finished(gone, failed, left):
            self.files_changed()
            if gone:
                items = [(now, old) for old, now in reversed(gone)]
                self.undoable(f"Sent {len(gone)} item(s) to the Recycle Bin",
                              lambda finish: self.restore_items(items, finish),
                              lambda: self.delete([old for old, _ in gone]))
            if failed:
                self.problems("Could not delete", failed, retry=lambda: self.delete([p for p, _ in failed], then))
            if then:
                then()

        self.trash_all(paths, finished)

    def to_clipboard(self, paths, cut):
        if not paths:
            return self.statusBar().showMessage("Select a file first.")
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        mime.setData(CUT, QByteArray(struct.pack("<I", 2 if cut else 5)))
        QApplication.clipboard().setMimeData(mime)
        self.statusBar().showMessage(f"{'Cut' if cut else 'Copied'} {len(paths)} item(s).", 4000)

    def paste(self, into=None):
        folder, mime = into or self.current_folder(), QApplication.clipboard().mimeData()
        paths = local_paths(mime)
        if folder is None:
            return self.statusBar().showMessage("Open a folder to paste into.")
        if not paths:
            return self.statusBar().showMessage("Nothing to paste.")
        effect = bytes(mime.data(CUT))
        cut = bool(effect) and bool(effect[0] & 2) and not effect[0] & 1
        self.transfer(paths, folder, cut, from_clipboard=cut)

    def transfer(self, paths, folder, move, from_clipboard=False, then=None):
        """Copy or move on a background thread, so big files do not freeze the window."""
        if not folder.is_dir():
            return self.problems(f"Could not {'move' if move else 'copy'}",
                                 [(folder, "that destination folder does not exist")])
        jobs = [(p, folder / p.name) for p in paths if not (move and p.parent == folder)]
        if not jobs:
            return self.notice(f"Already in {folder.name or folder}. Nothing was moved.")
        self.save()

        def finished(done, failed, skipped):
            if done:
                if move:
                    self.paths_changed([(s, t) for s, t, _ in done])
                self.files_changed()
                self.reveal([t for _, t, _ in done])
                sources = [s for s, _, _ in done]
                self.undoable(f"{'Moved' if move else 'Copied'} {len(done)} item(s) to {folder.name or folder}",
                              self.undo_transfer(done, move), lambda: self.transfer(sources, folder, move))
            if from_clipboard:
                self.keep_cut(paths, [s for s, _, _ in done])
            if then and not failed and not skipped:
                then()
            if failed:
                again = [job[0] for job, _ in failed if os.path.lexists(job[0])]
                self.problems(f"Could not {'move' if move else 'copy'} everything",
                              [(job[0], e) for job, e in failed],
                              retry=again and (lambda: self.transfer(again, folder, move, from_clipboard, then)))

        self.run_jobs(jobs, move, f"{'Moving' if move else 'Copying'} {len(jobs)} item(s)", finished)

    def keep_cut(self, cut, moved):
        """After pasting a cut, leave only what did not move on the clipboard."""
        if local_paths(QApplication.clipboard().mimeData()) != cut:
            return  # something else has been copied meanwhile
        left = [p for p in cut if p not in moved]
        if left:
            self.to_clipboard(left, True)
        else:
            QApplication.clipboard().clear()

    def undo_transfer(self, done, move):
        if move:  # newest first: a later item may have replaced an earlier one with the same name
            items = []
            for source, target, binned in reversed(done):
                items.append((target, source))
                if binned is not None:
                    items.append((binned, target))
            moved = {target for _, target, _ in done}
            return lambda finish: self.restore_items(items, finish, moved_back=moved)
        first = {}  # what each name held before the whole operation
        for _, target, binned in done:
            first.setdefault(target, binned)
        replaced = [(binned, target) for target, binned in first.items() if binned is not None]
        copies = list(first)

        def undo(finish):
            def finished(gone, failed, left):
                copies[:] = [p for p, _ in failed] + left
                if failed:
                    self.problems("Could not undo everything", failed)
                if copies:
                    finish(bool(failed) and self.undo_blocked(), False)
                else:
                    self.restore_items(replaced, finish)

            present = [p for p in copies if os.path.lexists(p)]
            if present:
                self.trash_all(present, finished)
            else:
                self.restore_items(replaced, finish)

        return undo

    def create(self, folder):
        where, kind = self.current_folder(), "folder" if folder else "file"
        if where is None:
            return self.statusBar().showMessage(f"Open a folder to make a new {kind} in.")
        name = f"New {kind}" + ("" if folder else ".txt")
        while True:  # a refused name comes back to be corrected
            name, ok = QInputDialog.getText(self, f"New {kind}", "Name", text=name)
            name = name.strip()
            if not ok or not name:
                return
            new = where / name
            try:
                if backend.BAD_NAME.search(name) or not name.strip("."):
                    raise OSError("Windows does not allow that name.")
                if folder:
                    new.mkdir()
                else:
                    new.open("x").close()
                break
            except FileExistsError:
                self.problems("Not created", [(new, "that name already exists")])
            except OSError as e:
                self.problems("Not created", [(new, e)])
        self.created(new, kind)

    def created(self, new, kind):
        self.finder.index.add(new)
        self.files_changed()
        self.reveal([new])
        binned = []  # where Undo put it, so Redo can bring the same one back

        def undo(finish):
            try:
                filled = any(new.iterdir()) if new.is_dir() else new.stat().st_size > 0
                if filled and QMessageBox.question(
                        self.dialog_parent(), "Undo new " + kind,
                        f"{new.name} is no longer empty. Send it to the Recycle Bin?",
                        QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                    return finish(True, False)
                binned.append(trash(new))
                self.finder.index.forget(new)
            except OSError as e:
                self.problems("Could not undo", [(new, e)])
                return finish(self.undo_blocked(), False)
            finish(True)

        def redo():
            try:
                if os.path.lexists(new):
                    raise OSError("that name is taken now")
                if binned and binned[-1] and os.path.lexists(binned[-1]):
                    shutil.move(binned[-1], str(new))
                elif kind == "folder":
                    new.mkdir()
                else:
                    new.open("x").close()
            except OSError as e:
                return self.problems("Could not redo", [(new, e)])
            self.created(new, kind)

        self.undoable(f"Created {new.name}", undo, redo)

    def list_drives(self):
        self.leave_missing_folder()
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
