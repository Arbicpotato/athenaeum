"""Open a terminal or VS Code in a folder, run a project's commands, and find build clutter."""
import json, os, re, shutil, subprocess, sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QPushButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout)

from panels import in_background

CLUTTER = {"node_modules", "venv", ".venv", "build", "dist"}
NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)


def terminal(win, folder):
    try:
        if sys.platform != "win32":
            raise OSError("This works on Windows only.")
        if shutil.which("wt"):
            subprocess.Popen(["wt", "-d", "."], cwd=folder)
        else:
            subprocess.Popen(["powershell", "-NoExit"], cwd=folder, creationflags=NEW_CONSOLE)
    except OSError as e:
        win.statusBar().showMessage(f"Could not open a terminal: {e}")


def vscode(win, folder):
    exe = shutil.which("code")
    if not exe:
        return win.statusBar().showMessage("VS Code was not found. In VS Code, add the 'code' command to PATH.")
    try:  # the folder goes in as cwd, so odd characters in its name never reach cmd.exe
        subprocess.Popen([exe, "."], cwd=folder, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as e:
        win.statusBar().showMessage(f"Could not open VS Code: {e}")


def commands(folder):
    """[(command, what it really runs)] for the Node and Python files at the top of a project."""
    folder, found = Path(folder), []
    try:
        scripts = json.loads((folder / "package.json").read_text("utf-8-sig")).get("scripts", {})
        found.append(("npm install", "Downloads packages and runs their install scripts."))
        found += [(f"npm run {name}", str(body)) for name, body in scripts.items()
                  if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9:_.-]*", name)]  # nothing cmd.exe could misread
    except (OSError, ValueError, AttributeError):
        pass
    if (folder / "requirements.txt").is_file():
        found.append(("python -m pip install -r requirements.txt", "Installs the listed Python packages."))
    found += [(f"python {name}", f"Runs {name}.") for name in ("main.py", "app.py") if (folder / name).is_file()]
    return found


def confirm(win, folder, command, detail):
    """Show everything that will run, however long, and ask."""
    box = QDialog(win)
    box.setWindowTitle("Run command")
    box.resize(640, 360)
    col = QVBoxLayout(box)
    col.addWidget(QLabel(f"Run this in {folder}?\n{command}\n\nOnly run code you trust. It runs:",
                         textFormat=Qt.PlainText, wordWrap=True))
    text = QPlainTextEdit(detail, readOnly=True)
    col.addWidget(text)
    buttons = QDialogButtonBox(QDialogButtonBox.Yes | QDialogButtonBox.No)
    buttons.button(QDialogButtonBox.No).setDefault(True)
    buttons.accepted.connect(box.accept)
    buttons.rejected.connect(box.reject)
    col.addWidget(buttons)
    return box.exec() == QDialog.Accepted


def run(win, folder, command, detail):
    if not confirm(win, folder, command, detail):
        return
    if sys.platform != "win32":
        return win.statusBar().showMessage("This works on Windows only.")
    # without this, cmd.exe would run a python.bat or npm.cmd planted in the project folder
    env = {**os.environ, "NoDefaultCurrentDirectoryInExePath": "1"}
    try:
        subprocess.Popen(f"cmd /k {command}", cwd=folder, env=env, creationflags=NEW_CONSOLE)
    except OSError as e:
        win.statusBar().showMessage(f"Could not run it: {e}")


def linked(path):
    return os.path.islink(path) or getattr(os.path, "isjunction", lambda p: False)(path)


def size_of(folder):
    total = 0
    for here, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if not linked(os.path.join(here, d))]
        for name in names:
            try:
                total += os.lstat(os.path.join(here, name)).st_size
            except OSError:
                pass
    return total


def clutter(root):
    """[(folder, bytes)] of build folders under root, biggest first. Links are never followed."""
    found = []
    for here, dirs, _ in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git" and not linked(os.path.join(here, d))]
        for d in [d for d in dirs if d in CLUTTER]:
            dirs.remove(d)
            path = Path(here) / d
            found.append((path, size_of(path)))
    return sorted(found, key=lambda f: -f[1])


def clean_up(win, folder):
    win.statusBar().showMessage("Looking for build folders...")

    def done(found):
        if isinstance(found, Exception):
            return win.statusBar().showMessage(f"That did not work: {found}")
        if not found:
            return win.statusBar().showMessage("No build folders found.")
        win.statusBar().clearMessage()
        box = QDialog(win)
        box.setWindowTitle("Clean up build folders")
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.resize(820, 440)
        col, tree = QVBoxLayout(box), QTreeWidget()
        tree.setHeaderLabels(["Folder (check before ticking)", "Size"])
        tree.setColumnWidth(0, 640)
        for path, size in found:
            item = QTreeWidgetItem(tree, [str(path), f"{size / 1e6:,.1f} MB"])
            item.setData(0, Qt.UserRole, str(path))
            item.setCheckState(0, Qt.Unchecked)  # build and dist can hold files worth keeping
        send = QPushButton("Send ticked folders to Recycle Bin")

        def remove():
            rows = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
            picked = [Path(r.data(0, Qt.UserRole)) for r in rows if r.checkState(0) == Qt.Checked]
            if picked:
                box.accept()
                win.delete(picked)

        send.clicked.connect(remove)
        col.addWidget(tree)
        col.addWidget(send)
        box.show()

    in_background(win, lambda: clutter(folder), done)
