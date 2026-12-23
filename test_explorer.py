"""Explorer-style features. Run: python -m pytest test_explorer.py"""
import os, stat, zipfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from test_file_ops import App, tree, ui  # noqa: F401 (ui is a fixture)
from test_filemap import make, wait


def test_hidden_files_and_views(ui):
    from PySide6.QtCore import QDir
    ui.win.hidden_box.setChecked(True)
    assert all(m.filter() & QDir.Hidden for m in (ui.win.files, ui.win.panes[0][1]))
    ui.win.hidden_box.setChecked(False)
    assert not ui.win.files.filter() & QDir.Hidden
    ui.win.view_mode.setCurrentText("Large icons")
    assert ui.win.icons.isVisibleTo(ui.win) and not ui.win.tree.isVisibleTo(ui.win) and ui.win.sizes.thumbs
    ui.win.view_mode.setCurrentText("Details")
    assert ui.win.tree.isVisibleTo(ui.win) and not ui.win.icons.isVisibleTo(ui.win)


def test_thumbnail_and_selection_in_icon_view(ui):
    from PySide6.QtCore import QItemSelectionModel, Qt
    from PySide6.QtGui import QImage
    image = QImage(40, 30, QImage.Format_RGB32)
    image.fill(Qt.red)
    assert image.save(str(ui.home / "pic.png"))
    ui.win.view_mode.setCurrentText("Icons")
    sizes, files = ui.win.sizes, ui.win.files

    def index():
        return sizes.mapFromSource(files.index(str(ui.home / "pic.png")))

    assert wait(ui.app, lambda: index().isValid())
    sizes.data(index(), Qt.DecorationRole)
    assert wait(ui.app, lambda: any(sizes.pictures.values()))
    ui.win.icons.selectionModel().select(index(), QItemSelectionModel.Select)
    assert ui.win.selection() == [ui.home / "pic.png"]
    ui.win.view_mode.setCurrentText("Details")


def test_cut_is_dimmed_and_new_items_selected(ui):
    make(ui.home, {"a": "1"})
    ui.win.to_clipboard([ui.home / "a"], True)
    assert wait(ui.app, lambda: ui.win.sizes.cut == {(ui.home / "a").as_posix()})
    ui.win.to_clipboard([ui.home / "a"], False)
    assert wait(ui.app, lambda: not ui.win.sizes.cut)
    ui.type("fresh")
    ui.win.create(True)
    assert wait(ui.app, lambda: ui.win.tree_paths(ui.win.tree) == [ui.home / "fresh"])


def test_redo(ui):
    make(ui.home, {"a": "1"})
    (ui.home / "d").mkdir()
    ui.move(["a"], "d")
    ui.undo()
    ui.win.redo()
    ui.idle()
    assert ui.read("d/a") == "1" and not ui.win.redos
    ui.win.delete([ui.home / "d/a"])
    ui.idle()
    ui.undo()
    ui.win.redo()
    ui.idle()
    assert not (ui.home / "d/a").exists()
    ui.type("new.txt")
    ui.win.create(False)
    ui.undo()
    ui.win.redo()
    assert (ui.home / "new.txt").exists()
    ui.type("renamed.txt")
    ui.win.rename_one([ui.home / "new.txt"])
    ui.undo()
    ui.win.redo()
    assert (ui.home / "renamed.txt").exists()
    ui.undo()
    ui.type("other")
    ui.win.create(True)  # something new: the old redo is dropped
    assert not ui.win.redos


def test_zip_and_unzip(ui):
    make(ui.home, {"box/a": "1", "box/in/b": "2"})
    ui.win.compress([ui.home / "box"])
    ui.idle()
    with zipfile.ZipFile(ui.home / "box.zip") as z:
        assert {"box/a", "box/in/b"} <= set(z.namelist())
    ui.win.extract(ui.home / "box.zip")
    ui.idle()
    assert ui.read("box - Copy/box/in/b") == "2" or ui.read("box - Copy (2)/box/in/b") == "2"
    ui.undo()
    assert not (ui.home / "box - Copy").exists()
    make(ui.home, {"bad.zip": "not a zip"})
    ui.win.extract(ui.home / "bad.zip")
    ui.idle()
    assert ui.failures and not (ui.home / "bad").exists()
    assert not list(ui.home.glob(".athenaeum-part-*"))


def test_unzip_cannot_escape_its_folder(ui):
    with zipfile.ZipFile(ui.home / "evil.zip", "w") as z:
        z.writestr("../escaped", "x")
    ui.win.extract(ui.home / "evil.zip")
    ui.idle()
    assert not (ui.home / "escaped").exists() and (ui.home / "evil/escaped").exists()


def test_shortcut_copy_path_and_permanent_delete(ui):
    from PySide6.QtWidgets import QApplication
    make(ui.home, {"a": "1", "ro/locked": "2"})
    ui.win.create_shortcut([ui.home / "a"])
    link = ui.home / "a - Shortcut.lnk"
    assert os.path.lexists(link)
    ui.undo()
    assert not os.path.lexists(link)
    ui.win.copy_path([ui.home / "a"])
    assert QApplication.clipboard().text() == f'"{ui.home / "a"}"'
    ui.win.delete_for_good([ui.home / "a"])  # the answer is No
    assert (ui.home / "a").exists()
    ui.reply = ui.Box.Yes
    os.chmod(ui.home / "ro/locked", stat.S_IREAD)
    ui.win.delete_for_good([ui.home / "a", ui.home / "ro"])
    ui.idle()
    assert not (ui.home / "a").exists() and not (ui.home / "ro").exists()


def test_same_folder_paste_says_so_and_keeps_the_cut(ui):
    from PySide6.QtWidgets import QApplication, QLabel
    make(ui.home, {"a": "1"})
    ui.win.to_clipboard([ui.home / "a"], True)
    ui.win.paste()
    assert "Already in" in ui.win.toast.findChild(QLabel).text()
    assert ui.fileops.local_paths(QApplication.clipboard().mimeData()) == [ui.home / "a"]


def test_extension_change_asks_and_only_the_name_is_selected(ui):
    make(ui.home, {"report.txt": ""})
    ui.type("report.md")
    ui.win.rename_one([ui.home / "report.txt"])  # answer No, then give up
    assert (ui.home / "report.txt").exists()
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QInputDialog, QLineEdit
    ui.patch.undo()
    seen = []

    def look():
        box = ui.app.activeModalWidget()
        seen.append(box.findChild(QLineEdit).selectedText())
        box.reject()

    real = QInputDialog.getText
    ui.patch.setattr(QInputDialog, "getText", lambda *a, **k: (QTimer.singleShot(50, look), real(*a, **k))[1])
    ui.win.rename_one([ui.home / "report.txt"])
    assert seen == ["report"]


def test_unreadable_folder_and_failed_open_are_reported(ui):
    import filemap
    make(ui.home, {"locked/x": "", "a.pdf": ""})

    def refuse(path):
        raise PermissionError(13, "Access is denied")

    ui.patch.setattr(filemap.os, "scandir", refuse)
    ui.win.go(ui.home / "locked")
    assert ui.failures == [["locked"]] and ui.win.folder == ui.home
    ui.patch.setattr(filemap.QDesktopServices, "openUrl", lambda url: False)
    ui.win.open_file(ui.home / "a.pdf")
    ui.win.open_file(ui.home / "gone.pdf")
    assert ui.failures[1:] == [["a.pdf"], ["gone.pdf"]]


def test_drop_on_a_pinned_folder_and_drag_from_search(ui):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtWidgets import QListWidgetItem, QTreeWidgetItem
    from explorer import DropList
    make(ui.home, {"a": "1"})
    (ui.home / "pin").mkdir()
    item = QListWidgetItem("pin", ui.win.pins)
    item.setData(Qt.UserRole, ui.home / "pin")
    ui.app.processEvents()
    assert DropList(ui.win, ui.win.pins).folder_at(ui.win.pins.visualItemRect(item).center()) == ui.home / "pin"
    assert DropList(ui.win, ui.win.pins).folder_at(QPoint(-1, -1)) is None
    row = QTreeWidgetItem(["a"])
    row.setData(0, Qt.UserRole, str(ui.home / "a"))
    assert ui.fileops.local_paths(ui.win.finder.results.mimeData([row])) == [ui.home / "a"]


def test_duplicates_warns_before_the_last_copy(ui):
    from PySide6.QtWidgets import QPushButton, QTreeWidget, QDialog
    make(ui.home, {"one": "same", "two": "same"})
    ui.win.run_scan("Duplicates", lambda: [("2 identical files", [(ui.home / "one", ""), (ui.home / "two", "")])])
    assert wait(ui.app, lambda: ui.win.findChildren(QDialog))
    box = ui.win.findChildren(QDialog)[-1]
    box.findChild(QTreeWidget).selectAll()
    next(b for b in box.findChildren(QPushButton) if "Delete" in b.text()).click()
    assert not ui.win.jobs and (ui.home / "one").exists()
    box.close()


def test_empty_recycle_bin(ui):
    import recycle
    from PySide6.QtWidgets import QDialog, QPushButton
    make(ui.home, {"bin/$I1": "", "bin/$R1": "x", "bin/$I2": "", "bin/$R2/f": "y"})
    rows = [(ui.home / f"bin/$I{n}", ui.home / f"bin/$R{n}", ui.home / n, 1, 0) for n in "12"]
    ui.patch.setattr(recycle, "entries", lambda roots: [r for r in rows if r[1].exists()])
    recycle.show(ui.win)
    box = ui.win.findChildren(QDialog)[-1]
    button = next(b for b in box.findChildren(QPushButton) if b.text() == "Empty Recycle Bin")
    button.click()  # No
    assert (ui.home / "bin/$R1").exists()
    ui.reply = ui.Box.Yes
    button.click()
    ui.idle()
    assert tree(ui.home / "bin") == []
    box.close()


def test_folder_sizes_are_recounted(ui):
    ui.win.sizes.sizes["x"] = 1
    ui.win.files_changed()
    assert "x" not in ui.win.sizes.sizes


def test_windows_menu_entries(ui):
    """The Windows-only calls cannot run here; this checks they are offered and that errors are shown."""
    import winshell
    from PySide6.QtWidgets import QMenu
    make(ui.home, {"a": ""})
    ui.patch.setattr(winshell, "WINDOWS", True)
    ui.patch.setattr(winshell, "open_with", lambda path: (_ for _ in ()).throw(OSError("nope")))
    menu = QMenu()
    ui.win.add_explorer_actions(menu, [ui.home / "a"])
    names = [a.text().split("\t")[0] for a in menu.actions()]
    assert {"Open with...", "Properties", "Windows menu...", "Create shortcut", "Compress to zip"} <= set(names)
    next(a for a in menu.actions() if a.text() == "Open with...").trigger()
    assert ui.failures == [["a"]]
