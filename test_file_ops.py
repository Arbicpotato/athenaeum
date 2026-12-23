"""Name conflicts, failed transfers and undo. Run: python -m pytest test_file_ops.py"""
import errno, os, threading
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import backend
from test_filemap import make, wait


def busy(*_):
    raise PermissionError(errno.EACCES, "in use")


def tree(root):
    return sorted(p.relative_to(root).as_posix() for p in Path(root).rglob("*"))


def other_drive(monkeypatch, source, locked=False):
    """Renaming this source out of its folder behaves as across drives; 'locked' also refuses taking it away."""
    real = os.rename

    def rename(a, b, *args):
        if Path(a) == source:
            if Path(b).parent != source.parent:
                raise OSError(errno.EXDEV, "cross-device")
            if locked:
                busy()
        return real(a, b, *args)

    monkeypatch.setattr(os, "rename", rename)


# ---- the engine (2, 3, 4, 14, 16, 24, 25)

@pytest.mark.parametrize("move", [True, False])
def test_failure_leaves_no_half_item(tmp_path, monkeypatch, move):
    make(tmp_path, {"src/big": "0123456789", "usb/big": "old"})
    if move:
        other_drive(monkeypatch, tmp_path / "src/big")

    def full(source, target, *a):
        Path(target).write_text("0123")
        raise OSError(errno.ENOSPC, "No space left")

    monkeypatch.setattr(backend, "_duplicate", full)
    binned = []
    with pytest.raises(OSError):
        backend.place(tmp_path / "src/big", tmp_path / "usb/big", move, binned.append)
    assert not binned and (tmp_path / "usb/big").read_text() == "old"
    assert tree(tmp_path / "usb") == ["big"] and (tmp_path / "src/big").read_text() == "0123456789"


def test_in_use_folder_is_not_split(tmp_path, monkeypatch):
    make(tmp_path, {"dir/a": "1", "dir/b": "2"})
    (tmp_path / "to").mkdir()
    real = os.rename
    monkeypatch.setattr(os, "rename", busy)  # same drive, something open inside
    with pytest.raises(OSError):
        backend.move(tmp_path / "dir", tmp_path / "to")
    monkeypatch.setattr(os, "rename", real)
    other_drive(monkeypatch, tmp_path / "dir", locked=True)  # other drive, original cannot be taken away
    with pytest.raises(OSError, match="nothing was moved"):
        backend.move(tmp_path / "dir", tmp_path / "to")
    assert tree(tmp_path) == ["dir", "dir/a", "dir/b", "to"]


def test_cross_drive_move_progress_cancel_and_space(tmp_path, monkeypatch):
    make(tmp_path, {"dir/a": "12345"})
    (tmp_path / "to").mkdir()
    other_drive(monkeypatch, tmp_path / "dir")
    stop = threading.Event()
    stop.set()
    with pytest.raises(backend.Cancelled):
        backend.place(tmp_path / "dir", tmp_path / "to/dir", True, cancel=stop)
    monkeypatch.setattr(backend.shutil, "disk_usage", lambda p: type("U", (), {"free": 1}))
    with pytest.raises(OSError, match="Not enough free space"):
        backend.move(tmp_path / "dir", tmp_path / "to")
    assert tree(tmp_path) == ["dir", "dir/a", "to"]
    monkeypatch.undo()
    other_drive(monkeypatch, tmp_path / "dir")
    progress = {"done": 0}
    backend.place(tmp_path / "dir", tmp_path / "to/dir", True, progress=progress)
    assert tree(tmp_path) == ["to", "to/dir", "to/dir/a"] and progress["done"] == progress["total"] == 5


def test_replace_failure_puts_old_item_back(tmp_path, monkeypatch):
    make(tmp_path, {"new": "new", "d/new": "old"})
    (tmp_path / "bin").mkdir()
    real = os.rename

    def rename(a, b):
        if Path(a).name.startswith(".athenaeum-part-") and Path(b) == tmp_path / "d/new":
            busy()
        return real(a, b)

    def to_bin(p):
        real(p, tmp_path / "bin/new")
        return str(tmp_path / "bin/new")

    monkeypatch.setattr(os, "rename", rename)
    with pytest.raises(OSError):
        backend.place(tmp_path / "new", tmp_path / "d/new", True, to_bin)
    assert (tmp_path / "d/new").read_text() == "old" and (tmp_path / "new").read_text() == "new"


def test_protected_and_bad_names(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "users/me"))
    make(tmp_path, {"users/me/x": ""})
    (tmp_path / "to").mkdir()
    for folder in (tmp_path / "users", tmp_path / "users/me"):
        with pytest.raises(OSError, match="protected"):
            backend.move(folder, tmp_path / "to")
        _, errors = backend.apply_rename([(folder, folder.with_name("z"))])
        assert errors and folder.is_dir()
    for bad in ("CON", "con.txt", "LPT1", "name.", "name ", "a?b"):
        assert backend.BAD_NAME.search(bad), bad
    for good in ("console.txt", "a.b", ".env", "COM10"):
        assert not backend.BAD_NAME.search(good), good


# ---- the window

class App:
    """A window with a throwaway home. Questions are answered from .answers and problems collected."""
    def __init__(self, tmp_path, monkeypatch):
        self.home = tmp_path / "home"
        (self.home / ".local/share").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(self.home))
        monkeypatch.setenv("USERPROFILE", str(self.home))
        import filemap, fileops
        from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox
        monkeypatch.setattr(filemap, "DATA", tmp_path)
        self.app = QApplication.instance() or QApplication([])
        self.fileops, self.Box, self.Input, self.patch = fileops, QMessageBox, QInputDialog, monkeypatch
        self.win = filemap.Window()
        self.win.show()
        self.win.go(self.home)
        wait(self.app, lambda: not self.win.finder.busy)
        self.answers, self.asked, self.failures, self.reply = [], [], [], QMessageBox.No
        monkeypatch.setattr(self.win, "ask_conflict", lambda s, t, several: (self.asked.append(t.name), self.answers.pop(0))[1])
        monkeypatch.setattr(self.win, "problems", lambda title, failed, retry=None: self.failures.append([p.name for p, _ in failed]))
        monkeypatch.setattr(QMessageBox, "question", lambda *a: self.reply)

    def idle(self):
        assert wait(self.app, lambda: not self.win.jobs)

    def move(self, sources, folder):
        self.win.perform_move([self.home / s for s in sources], self.home / folder)
        self.idle()

    def undo(self):
        self.win.undo()
        self.idle()

    def read(self, name):
        return (self.home / name).read_text()

    def type(self, *names):
        replies = iter([(n, True) for n in names] + [("", False)])
        self.patch.setattr(self.Input, "getText", lambda *a, **k: next(replies))


@pytest.fixture
def ui(tmp_path, monkeypatch):
    app = App(tmp_path, monkeypatch)
    yield app
    app.idle()
    app.app.clipboard().clear()  # Qt under pytest crashes at exit if files are still on the clipboard
    app.win.close()


def test_conflict_choices_apply_to_all_and_undo(ui):  # 1
    make(ui.home, {f"s/{n}": "new" for n in "abc"} | {f"d/{n}": "old" for n in "abc"})
    ui.answers = [("cancel", False)]
    ui.move(["s/a"], "d")
    assert ui.read("s/a") == "new" and ui.read("d/a") == "old" and not ui.win.history
    ui.answers = [("replace", False), ("keep", False), ("skip", False)]
    ui.move(["s/a", "s/b", "s/c"], "d")
    assert ui.read("d/a") == "new" and ui.read("d/b") == "old" and ui.read("d/b - Copy") == "new"
    assert ui.read("s/c") == "new" and ui.read("d/c") == "old"
    ui.undo()  # the replaced file comes back out of the Recycle Bin
    assert [ui.read(f"d/{n}") for n in "abc"] == ["old"] * 3 and [ui.read(f"s/{n}") for n in "abc"] == ["new"] * 3
    ui.asked, ui.answers = [], [("replace", True)]
    ui.move(["s/a", "s/b", "s/c"], "d")
    assert ui.asked == ["a"] and [ui.read(f"d/{n}") for n in "abc"] == ["new"] * 3


def test_copy_replace_folder_and_undo(ui):  # 1
    make(ui.home, {"s/f/new": "n", "d/f/old": "o"})
    ui.answers = [("replace", False)]
    ui.win.transfer([ui.home / "s/f"], ui.home / "d", False)
    ui.idle()
    assert tree(ui.home / "d") == ["f", "f/new"]
    ui.undo()
    assert tree(ui.home / "d") == ["f", "f/old"] and ui.read("s/f/new") == "n"


def test_no_bin_means_no_replace(ui):  # 1
    make(ui.home, {"s/a": "new", "d/a": "old"})
    ui.patch.setattr(ui.fileops, "trash", busy)
    ui.answers = [("replace", False)]
    ui.move(["s/a"], "d")
    assert ui.read("d/a") == "old" and ui.read("s/a") == "new" and ui.failures == [["a"]]


@pytest.mark.parametrize("label", ["Replace", "Keep both", "Skip", "Cancel"])
def test_the_real_conflict_dialog(tmp_path, monkeypatch, label):  # 1
    ui = App(tmp_path, monkeypatch)
    monkeypatch.undo()

    def click(box):
        box.checkBox().setChecked(True)
        next(b for b in box.buttons() if b.text() == label).click()

    monkeypatch.setattr(ui.Box, "exec", click)
    assert ui.win.ask_conflict(ui.home / "a", ui.home / "b", True) == (
        {"Replace": "replace", "Keep both": "keep", "Skip": "skip", "Cancel": "cancel"}[label], True)
    ui.win.close()


def test_every_failure_is_listed(ui):  # 11, 12
    make(ui.home, {"s/a": "1", "s/b": "2"})
    (ui.home / "d").mkdir()
    ui.patch.setattr(backend, "place", busy)
    ui.move(["s/a", "s/b"], "d")
    assert ui.failures == [["a", "b"]]


def test_failed_cut_keeps_clipboard(ui):  # 13
    from PySide6.QtWidgets import QApplication
    make(ui.home, {"s/a": "1", "s/b": "2", "d/a": "old"})
    ui.win.go(ui.home / "d")
    ui.win.to_clipboard([ui.home / "s/a", ui.home / "s/b"], True)
    ui.answers = [("skip", False)]
    ui.win.paste()
    ui.idle()
    assert ui.fileops.local_paths(QApplication.clipboard().mimeData()) == [ui.home / "s/a"]


def test_blocked_undo_can_be_retried(ui):  # 7, 15
    make(ui.home, {"x": "original"})
    ui.win.delete([ui.home / "x"])
    ui.idle()
    make(ui.home, {"x": "newer"})
    ui.answers = [("skip", False)]
    ui.undo()
    assert ui.read("x") == "newer" and len(ui.win.history) == 1
    ui.answers = [("replace", False)]
    ui.undo()
    assert ui.read("x") == "original" and not ui.win.history


def test_project_data_can_be_brought_back(ui):  # 6, 22, 23
    make(ui.home, {"p/m.py": "", "out.txt": ""})
    out, inside = str(ui.home / "out.txt"), str(ui.home / "p/m.py")
    ui.win.add_project(ui.home / "p")
    ui.win.add_to_project(ui.win.key, [out])
    key, data = ui.win.key, ui.win.data
    for action in (lambda: ui.win.remove_from_project(key, [out]), lambda: ui.win.forget(Path(out))):
        data()["notes"][out] = "important"
        action()
        assert out not in data()["notes"]
        ui.undo()
        assert data()["notes"][out] == "important" and out in data()["extra"]
    ui.win.boxes[Path(inside)].setPos(900, 900)
    ui.win.arrange()
    ui.undo()
    assert data()["pos"][inside] == [900, 900]
    ui.win.remove_project(key)
    assert key not in ui.win.saved
    ui.undo()
    assert ui.win.saved[key]["notes"][out] == "important"
    ui.patch.setattr(ui.win, "workspace", lambda: ui.win.prefs.setdefault("ws", ["a"]))
    ui.win.clear_workspace()
    ui.undo()
    assert ui.win.prefs["ws"] == ["a"]


def test_undo_new_file_asks_once_filled(ui):  # 8
    ui.type("n.txt")
    ui.win.create(False)
    make(ui.home, {"n.txt": "hours of work"})
    ui.undo()
    assert ui.read("n.txt") == "hours of work"


def test_refused_names_come_back(ui):  # 11, 25
    make(ui.home, {"taken": ""})
    ui.type("CON", "taken", "good")
    ui.win.create(False)
    assert (ui.home / "good").exists() and len(ui.failures) == 2
    ui.type("taken", "better")
    ui.win.rename_one([ui.home / "good"])
    assert (ui.home / "better").exists() and len(ui.failures) == 3


def test_undo_last_rename_only_undoes_a_rename(ui):  # 9
    make(ui.home, {"old": "", "victim": ""})
    ui.type("new")
    ui.win.rename_one([ui.home / "old"])
    ui.win.delete([ui.home / "victim"])
    ui.idle()
    ui.win.undo_rename()
    assert (ui.home / "old").exists() and not (ui.home / "victim").exists()


def test_relative_and_typed_destinations(ui):  # 10, 17
    make(ui.home, {"s/a": "", "s/backup/x": ""})
    assert ui.win.destination("backup", [ui.home / "s/a"]) == ui.home / "s/backup"
    left = ui.home / "s/a"
    ui.patch.setattr(ui.win, "tree_paths", lambda t: [left])
    ui.win.dest.setText("backup")
    ui.win.move_file()
    ui.idle()
    assert (ui.home / "s/backup/a").exists() and ui.win.dest.text() == ""


def test_closing_during_a_job_asks(ui):  # 5
    make(ui.home, {"a": "1"})
    (ui.home / "d").mkdir()
    go = threading.Event()
    ui.patch.setattr(backend, "place", lambda *a: (go.wait(5), (None, None))[1])
    ui.win.transfer([ui.home / "a"], ui.home / "d", False)
    assert not ui.win.close() and ui.win.isVisible()
    ui.reply = ui.Box.Yes
    assert not ui.win.close()
    go.set()
    assert wait(ui.app, lambda: not ui.win.isVisible())


def test_second_job_on_the_same_files_is_refused(ui):  # 16
    make(ui.home, {"a": "1"})
    (ui.home / "d").mkdir()
    go = threading.Event()
    ui.patch.setattr(backend, "place", lambda *a: (go.wait(5), (None, None))[1])
    ui.win.transfer([ui.home / "a"], ui.home / "d", False)
    ui.win.delete([ui.home / "a"])
    ui.win.undo()
    assert len(ui.win.jobs) == 1 and (ui.home / "a").exists()
    go.set()


def test_screen_and_index_follow_changes(ui, tmp_path):  # 18, 19, 21
    import history
    make(ui.home, {"cur/in/zebra.txt": "v1"})
    history.keep(ui.win.versions, ui.home / "cur/in/zebra.txt")
    backend.Index(tmp_path / ".filemap-index.db").build([ui.home])
    ui.win.go(ui.home / "cur/in")
    ui.win.apply_names([(ui.home / "cur", ui.home / "cur2")])
    moved = ui.home / "cur2/in/zebra.txt"
    assert ui.win.folder == moved.parent and len(history.versions(ui.win.versions, moved)) == 1
    ui.win.finder.text.setText("zebra")
    assert wait(ui.app, lambda: ui.win.finder.results.topLevelItemCount() == 1)
    ui.win.delete([ui.home / "cur2"])
    ui.idle()
    assert ui.win.finder.results.topLevelItemCount() == 0 and ui.win.folder == ui.home


def test_right_click_paste_goes_into_that_folder(ui):  # 20
    from PySide6.QtWidgets import QMenu
    make(ui.home, {"a": "1"})
    (ui.home / "d").mkdir()
    ui.win.to_clipboard([ui.home / "a"], False)
    menu = QMenu()
    ui.win.add_file_actions(menu, [ui.home / "d"])
    next(a for a in menu.actions() if a.text() == "Paste into d").trigger()
    ui.idle()
    assert ui.read("d/a") == "1"


def test_recycle_window_restore_keeps_both(ui):  # 26
    import recycle
    from PySide6.QtWidgets import QDialog, QPushButton, QTreeWidget
    make(ui.home, {"bin/$Ix": "", "bin/$Rx": "binned", "a": "current"})
    info, content = ui.home / "bin/$Ix", ui.home / "bin/$Rx"
    ui.patch.setattr(recycle, "entries",
                     lambda roots: [(info, content, ui.home / "a", 6, 0)] if content.exists() else [])
    recycle.show(ui.win)
    box = ui.win.findChildren(QDialog)[-1]
    rows = box.findChild(QTreeWidget)
    rows.selectAll()
    ui.answers = [("keep", False)]
    next(b for b in box.findChildren(QPushButton) if "Restore" in b.text() or "Put" in b.text()).click()
    ui.idle()
    assert ui.read("a") == "current" and ui.read("a - Copy") == "binned"
    assert not info.exists() and rows.topLevelItemCount() == 0  # the list refreshed itself
    box.close()


def test_replaced_files_note_is_kept():  # 1
    saved = {"k": {"notes": {"/s/a": "mine", "/d/a": "theirs"}}}
    backend.remap(saved, "/s/a", "/d/a")
    assert saved["k"]["notes"] == {"/d/a": "theirs\nmine"}


def test_undo_when_two_same_names_replace_each_other(ui):  # 1
    make(ui.home, {"one/a": "1", "two/a": "2", "d/a": "old"})
    for move in (True, False):
        ui.answers = [("replace", True)]
        ui.win.transfer([ui.home / "one/a", ui.home / "two/a"], ui.home / "d", move)
        ui.idle()
        assert ui.read("d/a") == "2"
        ui.undo()
        assert [ui.read(n) for n in ("one/a", "two/a", "d/a")] == ["1", "2", "old"]
