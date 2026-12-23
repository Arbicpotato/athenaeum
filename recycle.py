"""In-app view of the Windows Recycle Bin: list what was deleted and put it back."""
import os, shutil, struct, time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QDialog, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout

import backend
from backend import human
from band import Band


def read_info(data):
    """(size, deleted time, original path) from a $I file."""
    version, size, filetime = struct.unpack_from("<qqq", data)
    raw = data[28:28 + 2 * struct.unpack_from("<i", data, 24)[0]] if version == 2 else data[24:544]
    return size, filetime / 1e7 - 11644473600, raw.decode("utf-16-le").split("\0")[0]


def entries(roots):
    """[(info file, content, original path, size, when)], newest first."""
    found = []
    for root in roots:
        for info in Path(root, "$Recycle.Bin").glob("*/$I*"):  # other users' folders are unreadable and skipped
            content = info.with_name("$R" + info.name[2:])
            try:
                size, when, original = read_info(info.read_bytes())
            except (OSError, struct.error, UnicodeError):
                continue
            if os.path.lexists(content):
                found.append((info, content, Path(original), size, when))
    return sorted(found, key=lambda e: -e[4])


def restore(info, content, original):
    if os.path.lexists(original):
        raise OSError("something with that name is already there")
    original.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(content), str(original))
    info.unlink()


def destroy(info, content):
    """Delete a binned item for good."""
    backend.remove(content)  # handles read-only files, which Windows otherwise refuses
    info.unlink()


def show(win):
    box = QDialog(win)
    box.setWindowTitle("Recycle Bin")
    box.setAttribute(Qt.WA_DeleteOnClose)
    box.resize(900, 520)
    col, tree = QVBoxLayout(box), QTreeWidget()
    tree.setHeaderLabels(["Name", "Was in", "Size", "Deleted"])
    tree.setRootIsDecorated(False)
    tree.setSelectionMode(QTreeWidget.ExtendedSelection)
    tree.setColumnWidth(0, 260)
    tree.setColumnWidth(1, 380)
    def fill():
        tree.clear()
        for info, content, original, size, when in entries(root for _, root in win.drive_cache):
            row = QTreeWidgetItem(tree, [original.name, str(original.parent), human(size),
                                         time.strftime("%d %b %Y %H:%M", time.localtime(when))])
            row.setData(0, Qt.UserRole, (str(info), str(content), str(original)))

    def put_back():
        rows = [tuple(map(Path, r.data(0, Qt.UserRole))) for r in tree.selectedItems()]
        if not rows:
            return
        infos = {content: info for info, content, _ in rows}

        def finished(done, failed, skipped):
            for content, _, _ in done:
                try:
                    infos[content].unlink()
                except OSError:
                    pass  # the list skips entries whose content has gone
            win.files_changed()
            if failed:
                win.problems("Could not restore everything", [(job[1], e) for job, e in failed])

        win.run_jobs([(content, original) for _, content, original in rows], True, "Restoring",
                     finished, make_parents=True)

    def destroy_rows(rows, question):
        rows = [tuple(map(Path, r.data(0, Qt.UserRole))) for r in rows]
        if not rows or QMessageBox.question(box, "Delete permanently", question,
                                            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return

        def work(cancel):
            failed = []
            for info, content, original in rows:
                if cancel.is_set():
                    break
                try:
                    destroy(info, content)
                except OSError as e:
                    failed.append((original, e))
            return failed

        def finished(failed):
            fill()
            if failed:
                win.problems("Could not delete everything", failed)

        win.background(f"Deleting {len(rows)} item(s)", [content for _, content, _ in rows], work, finished)

    def delete_forever():
        rows = tree.selectedItems()
        destroy_rows(rows, f"Permanently delete {len(rows)} item(s)? This cannot be undone.")

    def empty():
        fill()  # count what is really there now
        rows = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
        if not rows:
            return win.statusBar().showMessage("The Recycle Bin is already empty.")
        destroy_rows(rows, f"Empty the Recycle Bin? {len(rows)} item(s) will be gone for good.")

    Band(tree)
    forever = QPushButton("Delete permanently")
    forever.clicked.connect(delete_forever)
    all_of_it = QPushButton("Empty Recycle Bin")
    all_of_it.clicked.connect(empty)
    button = QPushButton("Restore selected")
    button.clicked.connect(put_back)
    col.addWidget(tree)
    col.addWidget(button)
    col.addWidget(forever)
    col.addWidget(all_of_it)
    fill()
    win.bin_refresh = fill
    box.destroyed.connect(lambda: setattr(win, "bin_refresh", None))
    box.show()
