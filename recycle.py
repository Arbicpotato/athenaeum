"""In-app view of the Windows Recycle Bin: list what was deleted and put it back."""
import os, shutil, struct, time
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QDialog, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout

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
    if os.path.isdir(content) and not os.path.islink(content):
        shutil.rmtree(content)
    else:
        os.remove(content)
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
    for info, content, original, size, when in entries(root for _, root in win.drive_cache):
        row = QTreeWidgetItem(tree, [original.name, str(original.parent), human(size),
                                     time.strftime("%d %b %Y %H:%M", time.localtime(when))])
        row.setData(0, Qt.UserRole, (str(info), str(content), str(original)))

    def put_back():
        for row in tree.selectedItems():
            info, content, original = map(Path, row.data(0, Qt.UserRole))
            try:
                restore(info, content, original)
                row.setHidden(True)
            except OSError as e:
                win.report(original, e)
        win.files_changed()

    def delete_forever():
        rows = [r for r in tree.selectedItems() if not r.isHidden()]
        if not rows or QMessageBox.question(
                box, "Delete permanently", f"Permanently delete {len(rows)} item(s)? This cannot be undone.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        for row in rows:
            info, content, original = map(Path, row.data(0, Qt.UserRole))
            try:
                destroy(info, content)
                row.setHidden(True)
            except OSError as e:
                win.report(original, e)

    Band(tree)
    forever = QPushButton("Delete permanently")
    forever.clicked.connect(delete_forever)
    button = QPushButton("Restore selected")
    button.clicked.connect(put_back)
    col.addWidget(tree)
    col.addWidget(button)
    col.addWidget(forever)
    box.show()
