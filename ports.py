"""Running apps: which ports dev servers are listening on, with a Stop button. Windows only."""
import csv, os, subprocess, sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout)

from panels import in_background

DEV = {"node", "python", "pythonw", "py", "deno", "bun", "java", "javaw", "ruby", "php", "go", "dotnet",
       "nginx", "httpd", "uvicorn", "cargo"}


def listening(netstat):
    """{(pid, port)} from 'netstat -ano'. A listener has no remote end; the state word is translated."""
    found = set()
    for line in netstat.splitlines():
        part = line.split()
        if len(part) == 5 and part[0] == "TCP" and part[2] in ("0.0.0.0:0", "[::]:0") and part[4].isdigit():
            found.add((int(part[4]), int(part[1].rsplit(":", 1)[1])))
    return found


def names(tasklist):
    """{pid: program name} from 'tasklist /FO CSV /NH'."""
    return {int(row[1]): row[0] for row in csv.reader(tasklist.splitlines()) if len(row) > 1 and row[1].isdigit()}


def is_dev(program):
    stem = program.lower().removesuffix(".exe")
    return stem.rstrip("0123456789.") in DEV


def _run(*command):
    done = subprocess.run(command, capture_output=True, timeout=30,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise OSError((done.stderr or done.stdout).decode("oem" if sys.platform == "win32" else "utf-8",
                                                         "replace").strip())
    return done.stdout.decode("oem" if sys.platform == "win32" else "utf-8", "replace")


def running(everything=False):
    """[(program, pid, [ports])], without this app."""
    if sys.platform != "win32":
        raise OSError("This works on Windows only.")
    who, ports = names(_run("tasklist", "/FO", "CSV", "/NH")), {}
    for pid, port in listening(_run("netstat", "-ano")):
        if pid not in (0, 4, os.getpid()):
            ports.setdefault(pid, set()).add(port)
    found = [(who.get(pid, "unknown"), pid, sorted(p)) for pid, p in ports.items()]
    return sorted((f for f in found if everything or is_dev(f[0])), key=lambda f: f[2])


def stop(program, pid):
    """End the process and whatever it started, only if that number still belongs to the same program."""
    if names(_run("tasklist", "/FO", "CSV", "/NH")).get(pid) != program:
        raise OSError("It has already stopped.")
    _run("taskkill", "/PID", str(pid), "/T", "/F")


def show(win):
    box = QDialog(win)
    box.setWindowTitle("Running apps")
    box.setAttribute(Qt.WA_DeleteOnClose)
    box.resize(620, 420)
    col, tree, note = QVBoxLayout(box), QTreeWidget(), QLabel(wordWrap=True)
    tree.setHeaderLabels(["Port", "Program", "Process"])
    tree.setRootIsDecorated(False)
    everything = QCheckBox("Show every app with an open port")
    refresh, end = QPushButton("Refresh"), QPushButton("Stop selected")

    def fill(found):
        try:
            tree.clear()
            if isinstance(found, Exception):
                return note.setText(str(found))
            for program, pid, ports in found:
                item = QTreeWidgetItem(tree, [", ".join(map(str, ports)), program, str(pid)])
                item.setData(0, Qt.UserRole, (program, pid))
            note.setText("" if found else "No dev servers are listening right now.")
        except RuntimeError:  # window already closed
            pass

    def load():
        note.setText("Looking...")
        every = everything.isChecked()
        in_background(win, lambda: running(every), fill)

    def end_selected():
        item = tree.currentItem()
        if not item:
            return note.setText("Select an app first.")
        program, pid = item.data(0, Qt.UserRole)
        ask = f"Stop {program} (process {pid}) on port {item.text(0)}? Unsaved work in it is lost."
        if QMessageBox.question(box, "Stop app", ask) != QMessageBox.Yes:
            return
        try:
            stop(program, pid)
        except (OSError, subprocess.SubprocessError) as e:
            QMessageBox.warning(box, "Could not stop it", str(e))
        load()

    refresh.clicked.connect(load)
    end.clicked.connect(end_selected)
    everything.toggled.connect(load)
    row = QHBoxLayout()
    for w in (everything, refresh, end):
        row.addWidget(w)
    col.addWidget(tree)
    col.addWidget(note)
    col.addLayout(row)
    box.show()
    load()
