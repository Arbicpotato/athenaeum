"""The file management widgets: indexed search, folder sizes, bulk rename, move box, menu editor."""
import json, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path

from PySide6.QtGui import QColor, QDrag, QIcon, QImageReader, QPixmap
from PySide6.QtCore import QDir, QObject, QSortFilterProxyModel, Qt, QTimer, Signal, QMimeData, QUrl
from PySide6.QtWidgets import *
from PySide6.QtWidgets import QFileSystemModel

import backend

MENU = ["Open", "Open containing folder", "Add to project", "Move to...", "Rename...", "Bulk rename...",
        "Copy path", "Who is locking this?"]
MENU_DEFAULT = ["Open", "Add to project", "Move to...", "Rename...", "Who is locking this?"]


PICTURES = {bytes(f).decode().lower() for f in QImageReader.supportedImageFormats()}

class Signals(QObject):
    done = Signal(object)


def in_background(owner, work, finished):
    """Run work() on a thread and call finished(result or exception) on the screen thread."""
    signals = Signals(owner)
    signals.done.connect(finished)

    def run():
        try:
            result = work()
        except Exception as e:  # shown to the person by the caller
            result = e
        try:
            signals.done.emit(result)
        except RuntimeError:
            pass  # the window closed first

    threading.Thread(target=run, daemon=True).start()


def folder_completer(field):
    model = QFileSystemModel(field)
    model.setRootPath("")
    model.setFilter(QDir.AllDirs | QDir.Drives | QDir.NoDotAndDotDot)
    completer = QCompleter(model, field)
    completer.setCaseSensitivity(Qt.CaseInsensitive)
    field.setCompleter(completer)


class MoveDialog(QDialog):
    """Type a folder (Tab completes, Enter moves). Recent destinations are one arrow key away."""
    def __init__(self, parent, paths, recent, start):
        super().__init__(parent)
        self.setWindowTitle("Move to...")
        self.resize(560, 120)
        col = QVBoxLayout(self)
        col.addWidget(QLabel(f"Move {paths[0].name if len(paths) == 1 else f'{len(paths)} items'} to:"))
        self.box = QComboBox(editable=True, insertPolicy=QComboBox.NoInsert)
        self.box.addItems(recent or [str(start)])
        folder_completer(self.box.lineEdit())
        self.box.lineEdit().selectAll()
        col.addWidget(self.box)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        browse = buttons.addButton("Browse...", QDialogButtonBox.ActionRole)
        browse.clicked.connect(self.browse)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        col.addWidget(buttons)
        self.box.setFocus()

    def browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Destination", self.folder())
        if folder:
            self.box.setCurrentText(folder)

    def folder(self):
        return self.box.currentText().strip()


class MenuEditor(QDialog):
    """Tick the actions to keep, drag to reorder."""
    def __init__(self, parent, chosen):
        super().__init__(parent)
        self.setWindowTitle("Customise right-click menu")
        self.resize(340, 360)
        col = QVBoxLayout(self)
        col.addWidget(QLabel("Tick to show. Drag to reorder."))
        self.list = QListWidget(dragDropMode=QAbstractItemView.InternalMove)
        for name in [n for n in chosen if n in MENU] + [n for n in MENU if n not in chosen]:
            item = QListWidgetItem(name, self.list)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if name in chosen else Qt.Unchecked)
        col.addWidget(self.list)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        col.addWidget(buttons)

    def chosen(self):
        items = (self.list.item(i) for i in range(self.list.count()))
        return [i.text() for i in items if i.checkState() == Qt.Checked]


class RenamePanel(QWidget):
    """Find and replace plus numbering, with a live preview."""
    def __init__(self, files, apply, undo, label=str):
        super().__init__()
        self.files, self.apply, self.label = files, apply, label
        col = QVBoxLayout(self)
        self.find = QLineEdit(placeholderText="Find in file names (empty with numbering = every file)")
        self.swap = QLineEdit(placeholderText="Replace with ({n} puts the number here)")
        col.addWidget(self.find)
        col.addWidget(self.swap)
        row = QHBoxLayout()
        self.number = QCheckBox("Add numbering")
        self.start = QSpinBox(minimum=0, maximum=999999, value=1, prefix="start ")
        self.digits = QSpinBox(minimum=1, maximum=8, value=2, suffix=" digits")
        self.before = QCheckBox("Number first")
        for w in (self.number, self.start, self.digits, self.before):
            row.addWidget(w)
        row.addStretch(1)
        col.addLayout(row)
        self.preview = QPlainTextEdit(readOnly=True)
        col.addWidget(self.preview)
        for text, fn in (("Rename files", self.rename), ("Undo last rename", undo)):
            button = QPushButton(text, autoDefault=False)
            button.clicked.connect(fn)
            col.addWidget(button)
        for signal in (self.find.textChanged, self.swap.textChanged, self.number.toggled,
                       self.start.valueChanged, self.digits.valueChanged, self.before.toggled):
            signal.connect(lambda *_: self.show_plan())
        self.show_plan()

    def plan(self):
        return backend.plan_rename(self.files(), self.find.text(), self.swap.text(), self.number.isChecked(),
                                   self.start.value(), self.digits.value(), self.before.isChecked())

    def show_plan(self):
        lines = [f"{self.label(a)}  →  {b.name}" for a, b in self.plan()]
        self.preview.setPlainText("\n".join(lines) or "Nothing to rename. Names that would clash are skipped.")

    def rename(self):
        pairs = self.plan()
        if pairs:  # no confirm box: the window offers Undo afterwards
            self.apply(pairs)


class SizeProxy(QSortFilterProxyModel):
    """The file list with real folder sizes, worked out in the background, and sorting by them."""
    ready = Signal(int, str, object)
    pictured = Signal(object, str, object)
    closed = False

    def __init__(self, model):
        super().__init__()
        self.sizes, self.pending, self.generation, self.known = {}, {}, 0, {}
        self.thumbs, self.pictures, self.cut = False, {}, set()  # icon view pictures, and files waiting to move
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.setSourceModel(model)
        self.later = QTimer(self, singleShot=True, interval=300, timeout=self.invalidate)
        self.ready.connect(self.store)
        self.pictured.connect(self.store_picture)

    def reset(self):
        """Called on every folder change: forget queued work so sizes are fresh and relevant."""
        self.generation += 1
        for job in self.pending.values():
            job.cancel()
        self.sizes, self.pending = {}, {}

    def request(self, path):
        if self.closed or path in self.sizes or path in self.pending:
            return
        run = self.generation

        def work():
            size = backend.folder_size(path, lambda: run != self.generation)
            if run == self.generation:
                self.ready.emit(run, path, size)

        self.pending[path] = self.pool.submit(work)

    def store(self, run, path, size):
        if run == self.generation:
            self.sizes[path] = self.known[path] = size
            self.pending.pop(path, None)
            if self.sortColumn() != 1:  # repaint one cell; re-sorting the whole list made it stutter
                cell = self.mapFromSource(self.sourceModel().index(path, 1))
                self.dataChanged.emit(cell, cell)
            elif not self.later.isActive():
                self.later.start()

    def picture(self, source):
        """A thumbnail for an image file, loaded in the background; None until it is ready."""
        model = self.sourceModel()
        path = model.filePath(source)
        if self.closed or os.path.splitext(path)[1].lower()[1:] not in PICTURES:
            return None
        key = path, model.lastModified(source).toMSecsSinceEpoch()
        if key not in self.pictures:
            self.pictures[key] = None

            def work():
                reader = QImageReader(path)
                reader.setAutoTransform(True)
                size = reader.size()
                if size.isValid():
                    reader.setScaledSize(size.scaled(128, 128, Qt.KeepAspectRatio))
                image = reader.read()
                if not image.isNull():
                    self.pictured.emit(key, path, image)

            self.pool.submit(work)
        return self.pictures[key]

    def store_picture(self, key, path, image):
        self.pictures[key] = QIcon(QPixmap.fromImage(image))
        cell = self.mapFromSource(self.sourceModel().index(path, 0))
        self.dataChanged.emit(cell, cell)

    def data(self, index, role=Qt.DisplayRole):
        if role == Qt.DecorationRole and index.column() == 0 and self.thumbs:
            picture = self.picture(self.mapToSource(index))
            if picture:
                return picture
        if role == Qt.ForegroundRole and self.cut:
            if self.sourceModel().filePath(self.mapToSource(index)) in self.cut:
                return QColor(128, 128, 128, 150)
        if role == Qt.DisplayRole and index.column() == 1:
            source = self.mapToSource(index)
            if self.sourceModel().isDir(source):
                path = self.sourceModel().filePath(source)
                self.request(path)
                size = self.sizes.get(path, self.known.get(path))
                return "counting..." if size is None else backend.human(size)
        return super().data(index, role)

    def size_of(self, source):
        model = self.sourceModel()
        if not model.isDir(source):
            return model.size(source)
        path = model.filePath(source)
        self.request(path)
        return self.sizes.get(path, -1)

    def lessThan(self, left, right):
        model, column = self.sourceModel(), left.column()
        if column == 1:
            return self.size_of(left) < self.size_of(right)
        if column == 3:
            return model.lastModified(left) < model.lastModified(right)
        folders = model.isDir(left), model.isDir(right)
        if folders[0] != folders[1]:  # folders stay together at the top
            return folders[0] == (self.sortOrder() == Qt.AscendingOrder)
        return str(model.data(left)).casefold() < str(model.data(right)).casefold()

    def close(self):
        self.closed = True
        self.reset()
        self.pool.shutdown(wait=False, cancel_futures=True)


class Row(QTreeWidgetItem):
    def __lt__(self, other):
        column = self.treeWidget().sortColumn()
        key = Qt.UserRole + 1
        a, b = self.data(column, key), other.data(column, key)
        return a < b if a is not None and b is not None else self.text(column).casefold() < other.text(column).casefold()


JOBS = set()  # helper processes still running, ended when the window closes


def apart(code, payload):
    """Run code in a separate Python process: heavy work there cannot stall the animation."""
    start = "import json,sys; sys.path.insert(0,sys.argv[1]); import backend; data=json.load(sys.stdin); "
    job = subprocess.Popen([sys.executable, "-c", start + code, str(Path(backend.__file__).parent)],
                           stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    JOBS.add(job)
    try:
        out, err = job.communicate(json.dumps(payload).encode())
    finally:
        JOBS.discard(job)
    if job.returncode:
        lines = err.decode(errors="replace").strip().splitlines()
        raise OSError(lines[-1].removeprefix("OSError: ") if lines else "The background job stopped.")
    return json.loads(out)


def build_index(database, roots, stop):
    if getattr(sys, "frozen", False):  # a packaged .exe has no python to start
        return backend.Index(database).build(roots, stop.is_set)
    return apart("print(backend.Index(data[0]).build(data[1]))", [str(database), [str(r) for r in roots]])


def suggest_links(files, known):
    if getattr(sys, "frozen", False):
        return backend.ai_suggest(files, known)
    found = apart("from pathlib import Path; "
                  "r=backend.ai_suggest([Path(f) for f in data[0]], {(Path(a),Path(b)) for a,b in data[1]}); "
                  "print(json.dumps([[str(a),str(b),w] for (a,b),w in r.items()]))",
                  [[str(f) for f in files], [[str(a), str(b)] for a, b in known]])
    return {(Path(a), Path(b)): why for a, b, why in found}


class Results(QTreeWidget):
    """Search results that can be dragged into folders and other apps."""
    def mimeTypes(self):
        return ["text/uri-list"]

    def mimeData(self, items):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(i.data(0, Qt.UserRole)) for i in items])
        return mime

    def startDrag(self, actions):
        items = self.selectedItems()
        if items:
            drag = QDrag(self)
            drag.setMimeData(self.mimeData(items))
            drag.exec(Qt.CopyAction | Qt.MoveAction, Qt.CopyAction)


class SearchPanel(QWidget):
    """Instant search over our own index, with type, size and date filters."""
    SIZES = {"Any size": 0, "Over 1 MB": 1 << 20, "Over 10 MB": 10 << 20, "Over 100 MB": 100 << 20,
             "Over 1 GB": 1 << 30}
    DATES = {"Any date": 0, "Past day": 1, "Past week": 7, "Past month": 31, "Past year": 366}

    def __init__(self, database, roots, activated, menu, add_root):
        super().__init__()
        self.database, self.roots, self.index = database, roots, backend.Index(database)
        self.stop, self.busy, self.again = threading.Event(), False, False
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.text = QLineEdit(placeholderText="Search all files (Ctrl+F)", clearButtonEnabled=True)
        row.addWidget(self.text, 1)
        self.kind, self.size, self.date = QComboBox(), QComboBox(), QComboBox()
        self.kind.addItems(["Any type", "Folders", *backend.KINDS])
        self.size.addItems(list(self.SIZES))
        self.date.addItems(list(self.DATES))
        for box in (self.kind, self.size, self.date):
            box.currentIndexChanged.connect(self.run)
            row.addWidget(box)
        for text, fn in (("Re-index", self.reindex), ("Index another folder...", add_root)):
            button = QPushButton(text)
            button.clicked.connect(fn)
            row.addWidget(button)
        col.addLayout(row)
        self.note = QLabel("")
        col.addWidget(self.note)
        self.results = Results(rootIsDecorated=False, sortingEnabled=True,
                                   selectionMode=QAbstractItemView.ExtendedSelection)
        self.results.setDragEnabled(True)
        self.results.setHeaderLabels(["Name", "Folder", "Size", "Modified"])
        self.results.sortByColumn(3, Qt.DescendingOrder)
        self.results.header().setSectionResizeMode(1, QHeaderView.Stretch)
        self.results.header().setStretchLastSection(False)
        self.results.setColumnWidth(0, 260)
        self.results.setColumnWidth(3, 130)
        self.results.itemActivated.connect(lambda i, _: activated(Path(i.data(0, Qt.UserRole))))
        self.results.setContextMenuPolicy(Qt.CustomContextMenu)
        self.results.customContextMenuRequested.connect(
            lambda pos: menu(self.selected(), self.results.viewport().mapToGlobal(pos)))
        col.addWidget(self.results)
        self.wait = QTimer(self, singleShot=True, interval=150, timeout=self.run)
        self.text.textChanged.connect(lambda _: self.wait.start())
        QTimer(self, interval=600_000, timeout=self.reindex).start()

    def active(self):
        return bool(self.text.text().strip() or self.kind.currentIndex() or self.size.currentIndex()
                    or self.date.currentIndex())

    def selected(self):
        return [Path(i.data(0, Qt.UserRole)) for i in self.results.selectedItems()]

    def run(self):
        self.results.setVisible(self.active())
        if not self.active():
            return
        found = self.index.search(self.text.text(), self.kind.currentText(), self.SIZES[self.size.currentText()],
                                  self.DATES[self.date.currentText()])
        self.results.setSortingEnabled(False)
        self.results.clear()
        for path, size, mtime, folder in found:
            p = Path(path)
            row = Row([p.name, str(p.parent), "" if folder else backend.human(size),
                       time.strftime("%d %b %Y %H:%M", time.localtime(mtime))])
            row.setData(0, Qt.UserRole, path)
            row.setData(2, Qt.UserRole + 1, size)
            row.setData(3, Qt.UserRole + 1, mtime)
            self.results.addTopLevelItem(row)
        self.results.setSortingEnabled(True)
        more = " (the 500 newest; narrow the search to see others)" if len(found) == 500 else ""
        self.note.setText(f"{len(found)} results{more}" + ("  ·  still indexing" if self.busy else ""))

    def reindex(self):
        if self.busy:
            self.again = True
            return
        self.busy = True
        self.note.setText("Indexing...")
        roots = self.roots()
        in_background(self, lambda: build_index(self.database, roots, self.stop), self.indexed)

    def indexed(self, result):
        self.busy = False
        self.note.setText(f"Indexing failed: {result}" if isinstance(result, Exception)
                          else f"{result:,} items indexed")
        if self.active():
            self.run()
        if self.again:
            self.again = False
            self.reindex()
