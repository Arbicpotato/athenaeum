"""Run: pip install pytest, then python -m pytest test_filemap.py"""
import ctypes, json, os, threading, time, zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import backend


def make(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def links(root):
    return {(a.relative_to(root).as_posix(), b.relative_to(root).as_posix())
            for a, b in backend.find_links(root, backend.scan(root))}


@pytest.mark.parametrize("user,text,used,extra", [
    ("a.py", "import b\n", "b.py", {}),
    ("a.py", "from pkg import mod\n", "pkg/mod.py", {}),
    ("i.js", "import x from './u'\n", "u.ts", {}),
    ("src/a.tsx", "import B from '@/c/B'\n", "src/c/B.tsx", {}),
    ("p.html", '<img src="img/a.gif">', "img/a.gif", {}),
    ("s.scss", "@use 'vars';\n", "_vars.scss", {}),
    ("s.css", "a{background:url(bg.webp)}", "bg.webp", {}),
    ("d.md", "![x](pic.png)", "pic.png", {}),
    ("src/main/java/x/A.java", "import y.B;\n", "src/main/java/y/B.java", {}),
    ("A.kt", "val x = Helper()\n", "Helper.kt", {"Helper.kt": "class Helper\n"}),
    ("A.cs", "var s = new Service();\n", "Service.cs", {"Service.cs": "public class Service {}"}),
    ("V.swift", "let m = Model()\n", "Model.swift", {"Model.swift": "struct Model {}"}),
    ("a.c", '#include "a.h"\n', "a.h", {}),
    ("src/a.cpp", '#include <lib/u.hpp>\n', "include/lib/u.hpp", {}),
    ("main.go", 'import "app/store"\n', "store/db.go", {"go.mod": "module app\n"}),
    ("src/main.rs", "use crate::net::Client;\n", "src/net.rs", {}),
    ("i.php", "require __DIR__ . '/lib/db.php';\n", "lib/db.php", {}),
    ("c.php", "use App\\Models\\User;\n", "src/App/Models/User.php", {}),
    ("a.rb", "require_relative 'helper'\n", "helper.rb", {}),
    ("lib/m.dart", "import 'package:app/w/b.dart';\n", "lib/w/b.dart", {}),
    ("App.vue", "<script>import H from './H'</script>", "H.vue", {}),
    ("A.svelte", "<script>import H from './H.svelte'</script>", "H.svelte", {}),
    ("run.sql", "\\i schema.sql\n", "schema.sql", {}),
    ("run.sh", "source ./env.sh\n", "env.sh", {}),
    ("run.ps1", ". .\\lib.ps1\n", "lib.ps1", {}),
    ("ci.yml", "script: tools/build.py\n", "tools/build.py", {}),
    ("c.toml", 'readme = "README.md"\n', "README.md", {}),
    ("c.xml", '<a file="d.json"/>', "d.json", {}),
])
def test_links(tmp_path, user, text, used, extra):
    files = {user: text, used: extra.get(used, "x\n"), **{k: v for k, v in extra.items() if k != used}}
    make(tmp_path, files)
    assert (user, used) in links(tmp_path)


def test_mentions_in_documents(tmp_path):
    make(tmp_path, {"logo.txt": "x"})
    with zipfile.ZipFile(tmp_path / "spec.docx", "w") as z:
        z.writestr("word/document.xml", "<w:p><w:t>See logo.txt</w:t></w:p>")
    files = [tmp_path / "spec.docx", tmp_path / "logo.txt"]
    assert (files[0], files[1]) in backend.find_mentions(files)


def test_guesses(tmp_path):
    make(tmp_path, {n: "" for n in ("home/psd", "home/png", "a/report", "b/report", "z/mock", "z/code")})
    old = time.time() - 10_000
    for i, f in enumerate(sorted(tmp_path.rglob("*"))):
        os.utime(f, (old + i * 1000, old + i * 1000))
    os.utime(tmp_path / "z/mock", (old, old))
    os.utime(tmp_path / "z/code", (old + 5, old + 5))
    os.rename(tmp_path / "z/mock", tmp_path / "z/sketch.fig")
    os.rename(tmp_path / "z/code", tmp_path / "z/screen.py")
    files = backend.scan(tmp_path)
    reasons = {frozenset(p.name for p in pair): why for pair, why in backend.find_guesses(files, set()).items()}
    assert reasons[frozenset({"sketch.fig", "screen.py"})] == "edited together"
    assert reasons[frozenset({"report"})] == "same name"


def test_index_search_and_filters(tmp_path):
    make(tmp_path, {"docs/Report_2026.txt": "x", "pic.png": "x" * 10})
    (tmp_path / "big.bin").write_bytes(b"0" * (2 << 20))
    old = time.time() - 90 * 86400
    os.utime(tmp_path / "pic.png", (old, old))
    index = backend.Index(tmp_path.parent / f"{tmp_path.name}.db")
    index.build([tmp_path])
    names = lambda **kw: {Path(r[0]).name for r in index.search(**kw)}
    assert names(text="report 2026") == {"Report_2026.txt"}
    assert names(text="_") == {"Report_2026.txt"}  # underscore is literal, not a wildcard
    assert names(kind="Images") == {"pic.png"}
    assert names(kind="Folders") == {"docs"}
    assert names(min_size=1 << 20) == {"big.bin"}
    assert "pic.png" not in names(days=7)
    index.moved(tmp_path / "docs", tmp_path / "papers")
    assert index.search("report")[0][0] == str(tmp_path / "papers" / "Report_2026.txt")
    (tmp_path / "big.bin").unlink()
    index.build([tmp_path])
    assert not index.search("big")
    assert backend.folder_size(tmp_path) == 11


def test_rename_numbering_chain_clash_and_undo(tmp_path):
    for n in (1, 2, 10):
        (tmp_path / f"shot{n}.txt").write_text(str(n))
    files = list(tmp_path.iterdir())
    pairs = backend.plan_rename(files, number=True, start=2, digits=1)
    assert [(a.name, b.name) for a, b in pairs] == [("shot1.txt", "shot1_2.txt"), ("shot2.txt", "shot2_3.txt"),
                                                    ("shot10.txt", "shot10_4.txt")]
    chain = backend.plan_rename(files, find="shot1.txt", replace="shot2.txt")
    assert chain == []  # shot2 is staying, so this would overwrite it
    pairs = [(tmp_path / "shot1.txt", tmp_path / "shot2.txt"), (tmp_path / "shot2.txt", tmp_path / "shot3.txt")]
    done, errors = backend.apply_rename(pairs)
    assert not errors and (tmp_path / "shot3.txt").read_text() == "2" and (tmp_path / "shot2.txt").read_text() == "1"
    backend.apply_rename([(b, a) for a, b in done])
    assert (tmp_path / "shot1.txt").read_text() == "1" and (tmp_path / "shot2.txt").read_text() == "2"
    named = backend.plan_rename(files, find="shot", replace="img-{n}-", number=True)
    assert named[0][1].name == "img-01-1.txt"
    assert backend.plan_rename(files, find="shot", replace="a/b") == []


def test_move_refuses_to_overwrite(tmp_path):
    make(tmp_path, {"a/f": "1", "b/f": "2"})
    with pytest.raises(OSError):
        backend.move(tmp_path / "a/f", tmp_path / "b")
    with pytest.raises(OSError):
        backend.move(tmp_path / "a", tmp_path / "a")
    assert (tmp_path / "b/f").read_text() == "2"


def test_store_migrates_and_remaps(tmp_path):
    folder = str(tmp_path / "proj")
    old = tmp_path / "old.json"
    old.write_text(json.dumps({folder: {"notes": {os.path.join(folder, "a.py"): "hi"}}, "_settings": {"dark": True}}))
    store = backend.Store(tmp_path / "s.db", old)
    assert store.settings["dark"] and folder in store.projects
    backend.remap(store.projects, folder, str(tmp_path / "moved"))
    store.save()
    again = backend.Store(tmp_path / "s.db", old)
    assert again.projects[str(tmp_path / "moved")]["notes"] == {os.path.join(str(tmp_path / "moved"), "a.py"): "hi"}
    assert old.exists()


def test_ai_suggestions_with_a_stand_in_model(tmp_path):
    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            inputs = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["input"]
            vectors = [[1, 0] if "koi" in t else [0, 1] for t in inputs]
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"embeddings": vectors}).encode())

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name, word in (("a.txt", "koi"), ("b.txt", "koi"), ("c.txt", "tax")):
        (tmp_path / name).write_text(f"{word} " * 30)
    url = f"http://127.0.0.1:{server.server_port}"
    found = backend.ai_suggest(sorted(tmp_path.iterdir()), set(), url=url)
    server.shutdown()
    assert {(a.name, b.name) for a, b in found} == {("a.txt", "b.txt")}
    with pytest.raises(OSError):
        backend.ai_suggest(sorted(tmp_path.iterdir()), set(), url="http://127.0.0.1:9")


def test_lock_structure_matches_windows():
    assert ctypes.sizeof(backend._Process) == 668  # RM_PROCESS_INFO


# ---------------------------------------------------------------- the window itself

def wait(app, ready, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        if ready():
            return True
        time.sleep(0.02)
    return False


def test_window(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = home / "proj"
    make(home, {"proj/main.py": "import util\n", "proj/util.py": "", "notes.txt": "buy food"})
    (home / "other").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    import filemap
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox
    monkeypatch.setattr(filemap, "DATA", tmp_path)
    app = QApplication.instance() or QApplication([])
    errors = []
    monkeypatch.setattr("sys.excepthook", lambda *e: errors.append(e))
    win = filemap.Window()
    win.show()
    assert wait(app, lambda: not win.finder.busy)

    # search replaces the folder list, filters work
    win.finder.text.setText("util")
    assert wait(app, lambda: win.finder.results.topLevelItemCount() == 1)
    assert win.tree.isHidden() and not win.finder.results.isHidden()
    win.finder.text.clear()
    assert wait(app, lambda: not win.tree.isHidden())

    # folder sizes arrive and can be sorted
    win.tree.sortByColumn(1, Qt.DescendingOrder)
    assert wait(app, lambda: project.as_posix() in win.sizes.sizes)
    wait(app, lambda: False, 0.6)
    top = win.sizes.index(0, 0, win.tree.rootIndex())
    assert top.data() == "proj" and top.siblingAtColumn(1).data() == f"{(project / 'main.py').stat().st_size} bytes"

    # a project, plus a file from outside it
    win.add_project(project)
    assert len(win.boxes) == 2 and wait(app, lambda: len(win.links) == 1)  # links arrive in the background
    win.add_to_project(win.key, [home / "notes.txt"])
    assert home / "notes.txt" in win.boxes and (home / "notes.txt").exists()
    win.focus(home / "notes.txt")
    win.status.setCurrentText("Doing")
    win.notes.setPlainText("remember")

    # moving inside the app keeps the note, status and membership
    win.perform_move([home / "notes.txt"], home / "other")
    moved = home / "other/notes.txt"
    assert wait(app, lambda: moved in win.boxes)
    assert win.data()["notes"][str(moved)] == "remember" and str(moved) in win.data()["extra"]
    assert moved in win.boxes

    # renaming the project folder itself keeps the project and its tab
    win.apply_names([(project, home / "renamed")])
    assert win.key == str(home / "renamed") and win.open_tabs.tabData(0) == win.key and len(win.boxes) == 3
    win.undo()
    assert win.key == str(project) and project.is_dir()

    # deleting a file elsewhere flags it as missing
    moved.unlink()
    win.refresh(force=True)
    assert moved in win.boxes and "Missing" in win.boxes[moved].toolTip()
    win.forget(moved)
    assert moved not in win.boxes

    # hand-picked project, project status, projects view
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Mixed", True))
    win.new_project([project / "util.py"])
    win.set_project_status("collection:Mixed", "Done")
    win.fill_overview()
    rows = [win.overview.topLevelItem(i) for i in range(win.overview.topLevelItemCount())]
    mixed = next(r for r in rows if r.text(0) == "Mixed")
    mixed.setExpanded(True)
    assert mixed.childCount() == 1 and win.overview.itemWidget(mixed, 1).currentText() == "Done"
    win.open_project("collection:Mixed")
    assert list(win.boxes) == [project / "util.py"]

    # menu is short by default and follows the person's choice
    names = lambda: [a.text().split("\t")[0] for a in win.build_menu([project / "util.py"]).actions() if a.text()]
    win.stack.setCurrentIndex(0)
    assert names() == ["Open", "Add to project", "Move to...", "Rename...", "Who is locking this?",
                       "Explain this file", "Customise menu..."]
    win.prefs["menu"] = ["Copy path"]
    assert names() == ["Copy path", "Explain this file", "Customise menu..."]

    # numbering from the Bulk Rename tab, then undo
    win.open_project(str(project))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.Yes)
    win.renamer.number.setChecked(True)
    win.renamer.rename()
    assert (project / "main_01.py").exists() and (project / "util_02.py").exists()
    win.undo()
    assert (project / "main.py").exists()

    win.close()
    assert not errors, errors
    assert str(project) in backend.Store(tmp_path / ".filemap.db").projects


def test_file_actions(tmp_path, monkeypatch):
    home = tmp_path / "home"
    make(home, {"a.txt": "one", "box/b.txt": "two", "dest/a.txt": "keep me"})
    (home / ".local/share").mkdir(parents=True)  # Linux keeps its bin here
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    import filemap, fileops
    from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDropEvent
    from PySide6.QtWidgets import QApplication, QInputDialog
    monkeypatch.setattr(filemap, "DATA", tmp_path)
    app = QApplication.instance() or QApplication([])
    errors = []
    monkeypatch.setattr("sys.excepthook", lambda *e: errors.append(e))
    win = filemap.Window()
    win.show()
    win.go(home)

    # delete, then undo brings it back
    win.delete([home / "a.txt", home / "box"])
    assert wait(app, lambda: not win.jobs and win.history)  # deleting runs in the background
    assert not (home / "a.txt").exists() and not (home / "box").exists()
    win.undo()
    assert wait(app, lambda: not win.jobs)
    assert (home / "a.txt").read_text() == "one" and (home / "box/b.txt").read_text() == "two"

    # the home folder is refused, and the refusal is shown
    refused = []
    monkeypatch.setattr(win, "problems", lambda title, failed, retry=None: refused.extend(p for p, _ in failed))
    win.delete([home])
    assert wait(app, lambda: not win.jobs) and home.is_dir() and refused == [home]

    # copy and paste never overwrites: it asks, and here the answer is "Keep both"
    monkeypatch.setattr(win, "ask_conflict", lambda *a: ("keep", False))
    win.go(home / "dest")
    win.to_clipboard([home / "a.txt"], False)
    win.paste()
    assert wait(app, lambda: (home / "dest/a - Copy.txt").exists() and win.history)
    assert (home / "dest/a.txt").read_text() == "keep me"
    win.undo()
    assert wait(app, lambda: not win.jobs)
    assert not (home / "dest/a - Copy.txt").exists() and (home / "a.txt").exists()

    # cut and paste moves; undo moves back
    win.to_clipboard([home / "box"], True)
    win.paste()
    assert wait(app, lambda: (home / "dest/box/b.txt").exists() and win.history)
    assert not (home / "box").exists()
    win.undo()
    assert wait(app, lambda: not win.jobs and (home / "box/b.txt").exists())

    # a folder cannot be pasted into itself
    with pytest.raises(OSError):
        fileops.copy(home / "box", home / "box")

    # new folder and file, existing names are left alone
    win.go(home)
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("fresh", True))
    win.create(folder=True)
    assert (home / "fresh").is_dir()
    replies = iter([("a.txt", True), ("", False)])  # refused, then the person gives up
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: next(replies))
    win.create(folder=False)
    assert (home / "a.txt").read_text() == "one"

    # a drop from another app onto the folder view
    make(tmp_path, {"outside/c.txt": "three"})
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(tmp_path / "outside/c.txt"))])
    drop = QDropEvent(QPointF(5, 5000), Qt.CopyAction | Qt.MoveAction, mime, Qt.LeftButton, Qt.ControlModifier)
    win.tree.findChild(fileops.Dropper).eventFilter(win.tree.viewport(), drop)  # Qt ignores a hand-sent drop
    assert wait(app, lambda: (home / "c.txt").exists())
    assert (tmp_path / "outside/c.txt").exists()

    wait(app, lambda: False, 0.5)
    assert win.drives.count() >= 1 and not errors
    win.close()


def test_failed_rename_says_where_the_file_went(tmp_path):
    for n in "xyz":
        (tmp_path / n).write_text(n)
    _, errors = backend.apply_rename([(tmp_path / "x", tmp_path / "y"), (tmp_path / "y", tmp_path / "z")])
    stranded = next(tmp_path.glob(".renaming-*"))
    assert stranded.read_text() == "y" and stranded.name in str(errors[0][1])


def test_tsconfig_aliases(tmp_path):
    make(tmp_path, {
        "tsconfig.json": '{"files": [], "references": [{"path": "./tsconfig.app.json"}]}',
        "tsconfig.base.json": '{"compilerOptions": {"paths": {"@ui/*": ["./src/ui/*"], "~db": ["./src/db.ts"]}}}',
        "tsconfig.app.json": '{ // comment\n "extends": "./tsconfig.base", /* more */ }',
        "src/a.ts": "import B from '@ui/Button'\nimport { db } from '~db'\nimport r from 'react'\n",
        "src/ui/Button.tsx": "", "src/db.ts": "", "src/react.ts": "",
        "web/jsconfig.json": '{"compilerOptions": {"baseUrl": "src", "paths": {"@/*": ["app/*"],},},}',
        "web/src/main.js": "const x = require('@/x')\nimport y from 'lib/y'\n",
        "web/src/app/x.js": "", "web/src/lib/y.js": "",
    })
    found = {(a, b) for a, b in links(tmp_path) if not a.endswith(".json")}
    assert found == {("src/a.ts", "src/ui/Button.tsx"), ("src/a.ts", "src/db.ts"),
                     ("web/src/main.js", "web/src/app/x.js"), ("web/src/main.js", "web/src/lib/y.js")}


def test_shared_edits(tmp_path):
    one, two = tmp_path / "one", tmp_path / "two"
    make(one, {"a.py": "", "b.py": ""})
    make(two, {"a.py": "", "b.py": ""})
    pair = lambda root, a="a.py", b="b.py": [str(root / a), str(root / b)]
    shared = one / backend.SHARED

    assert backend.sync_shared(one, {}) and not shared.exists()  # nothing edited, no file
    mine = {"links": [pair(one), [str(one / "a.py"), str(tmp_path / "elsewhere.txt")]]}
    assert backend.sync_shared(one, mine)
    assert json.loads(shared.read_text())["links"] == [["a.py", "b.py"]]  # relative, inside only
    assert len(mine["links"]) == 2
    assert shared not in backend.scan(one)

    (two / backend.SHARED).write_text(shared.read_text())  # someone else clones it
    theirs = {}
    backend.sync_shared(two, theirs)
    assert theirs["links"] == [pair(two)]

    theirs["links"], theirs["removed"] = [], [pair(two, "b.py", "a.py")]
    backend.sync_shared(two, theirs)
    shared.write_text((two / backend.SHARED).read_text())  # ...and their change is pulled back
    backend.sync_shared(one, mine)
    assert mine["links"] == [[str(one / "a.py"), str(tmp_path / "elsewhere.txt")]]
    assert mine["removed"] == [pair(one, "b.py", "a.py")]


def test_shared_file_is_not_trusted(tmp_path):
    shared = tmp_path / backend.SHARED
    shared.write_text(json.dumps({"links": [["../x", "a"], ["/etc/passwd", "a"], ["C:/x", "a"], [1, 2], "no"]}))
    data = {}
    assert backend.sync_shared(tmp_path, data) and data["links"] == []
    shared.write_text("<<<<<<< HEAD\n")
    assert not backend.sync_shared(tmp_path, {"links": [[str(tmp_path / "a"), str(tmp_path / "b")]]})
    assert shared.read_text() == "<<<<<<< HEAD\n"
