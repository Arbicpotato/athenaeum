"""Looks for a newer release on GitHub, shows what is new, and swaps in the new .exe."""
import glob, hashlib, json, os, subprocess, sys, threading, time, urllib.request
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QLinearGradient, QPainter
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QPushButton, QTextBrowser, QToolBar, QVBoxLayout,
                               QWidget)

from fx import Frost, pad_sprite, squircle, tween
from panels import in_background

VERSION = "3.6"  # raise this before every release; the tag must be "v" + VERSION
REPO = "Arbicpotato/athenaeum"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
PAGE = f"https://github.com/{REPO}/releases/latest"
HEADERS = {"User-Agent": "Athenaeum", "Accept": "application/vnd.github+json"}


def number(tag):
    return tuple(int(part) for part in tag.lstrip("vV").split("."))


def running(digest):
    """True when the .exe running now is the very file with this GitHub checksum."""
    if not (getattr(sys, "frozen", False) and digest):
        return False
    try:
        with open(sys.executable, "rb") as file:
            return "sha256:" + hashlib.sha256(file.read()).hexdigest() == digest
    except OSError:
        return False


def latest():
    """The newest release if it is newer than this app and carries an .exe, else None."""
    global VERSION
    with urllib.request.urlopen(urllib.request.Request(LATEST, headers=HEADERS), timeout=15) as reply:
        data = json.load(reply)
    if number(data["tag_name"]) <= number(VERSION):
        return None
    for asset in data["assets"]:
        if asset["name"] == "Athenaeum.exe":
            if running(asset.get("digest")):  # already this release, but built with an old number
                VERSION = data["tag_name"].lstrip("vV")
                return None
            return {"tag": data["tag_name"], "notes": data.get("body") or "", "url": asset["browser_download_url"],
                    "size": asset["size"], "digest": asset.get("digest") or ""}
    return None  # still uploading


def download(release, dest, progress, cancel):
    """Save the new .exe to dest. Anything incomplete or not matching GitHub's checksum is deleted."""
    good = False
    try:
        if not release["url"].startswith(f"https://github.com/{REPO}/"):
            raise ValueError("The download link does not point at the Athenaeum repository.")
        sha = hashlib.sha256()
        request = urllib.request.Request(release["url"], headers={"User-Agent": "Athenaeum"})
        with urllib.request.urlopen(request, timeout=30) as reply, open(dest, "wb") as file:
            while chunk := reply.read(65536):
                if cancel.is_set():
                    raise InterruptedError("Cancelled")
                file.write(chunk)
                sha.update(chunk)
                progress["done"] += len(chunk)
        if progress["done"] != release["size"] or "sha256:" + sha.hexdigest() != release["digest"]:
            raise ValueError("The download did not match the release checksum, so it was thrown away.")
        good = True
    finally:
        if not good:
            Path(dest).unlink(missing_ok=True)


def swap(exe, new):
    """Windows lets a running .exe be renamed, but not overwritten."""
    old = exe.with_name(f"{exe.name}.{os.getpid()}.old")
    os.replace(exe, old)
    try:
        os.replace(new, exe)
    except OSError:
        os.replace(old, exe)  # put the working app back
        raise


def cleanup(exe):
    for kind in ("old", "new"):
        for path in exe.parent.glob(f"{glob.escape(exe.name)}.*.{kind}"):
            try:
                path.unlink()
            except OSError:
                pass  # still in use; next start gets it


def highlights(notes, limit=4):
    """The first few features in the release notes, without headings or GitHub's changelog link."""
    lines = (line.strip() for line in notes.splitlines())
    keep = [line.lstrip("-*• ").replace("**", "").replace("`", "") for line in lines
            if line and not line.startswith(("#", "<!--")) and "Full Changelog" not in line]
    return keep[:limit]


class Card(Frost):
    """The notice in the bottom corner: a koi, the new version and what it brings."""
    def __init__(self, win, release, show):
        super().__init__(win)
        col = QVBoxLayout(self)
        col.setContentsMargins(18, 16, 18, 16)
        top = QHBoxLayout()
        koi = QLabel()
        koi.setPixmap(win.windowIcon().pixmap(44, 44))
        top.addWidget(koi)
        top.addWidget(QLabel(f"<b>A new release is available</b><br>{release['tag']} (you have v{VERSION})"), 1)
        col.addLayout(top)
        for line in highlights(release["notes"]):
            text = QLabel("🪷  " + line)
            text.setTextFormat(Qt.PlainText)
            text.setWordWrap(True)
            col.addWidget(text)
        row = QHBoxLayout()
        row.addStretch()
        later = QPushButton("Later")
        later.clicked.connect(self.hide)
        more = QPushButton("See and update")
        more.clicked.connect(lambda: (self.hide(), show()))
        row.addWidget(later)
        row.addWidget(more)
        col.addLayout(row)
        self.setFixedWidth(360)
        self.adjustSize()
        self.resize(360, col.totalHeightForWidth(360))
        x, y = win.width() - self.width() - 24, win.height() - self.height() - 40
        self.move(x + 60, y)
        self.show()
        self.raise_()
        tween(self, 60.0, 0.0, 400, lambda v: self.move(int(x + v), y))


class River(QWidget):
    """The progress bar: a koi swims along a channel towards a lily pad, which flowers on arrival."""
    def __init__(self, koi, dark):
        super().__init__()
        self.koi, self.dark, self.part = koi, dark, 0.0
        self.pads = [pad_sprite(24, 40, dark, flower) for flower in (False, True)]
        self.setFixedHeight(76)
        self.setAccessibleName("Update progress")

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        channel = QRectF(4, 24, self.width() - 80, 28)
        shape = squircle(channel, 12)
        p.fillPath(shape, QColor(10, 40, 48, 150) if self.dark else QColor(255, 255, 255, 190))
        p.save()
        p.setClipPath(shape)
        water = QLinearGradient(channel.topLeft(), channel.topRight())
        water.setColorAt(0, QColor("#3fa7a0"))
        water.setColorAt(1, QColor("#4b8fc4"))
        p.fillRect(QRectF(channel.left(), channel.top(), channel.width() * self.part, channel.height()), water)
        p.restore()
        pad = self.pads[self.part >= 1]
        p.drawPixmap(int(self.width() - 40 - pad.width() / 2), int(38 - pad.height() / 2), pad)
        body = self.koi.bend(self.koi.tick * 0.35).scaledToWidth(84, Qt.SmoothTransformation)
        p.drawPixmap(QPointF(channel.left() + (channel.width() - 84) * self.part, 38 - body.height() / 2), body)


class UpdateScreen(QDialog):
    """The pond, with what is new in front of it and the river below."""
    def __init__(self, win, release):
        super().__init__(win, Qt.Dialog | Qt.FramelessWindowHint)
        self.win, self.release, self.cancel = win, release, None
        self.dark, self.pond = win.dark, win.view.picture
        self.shoal = type(win.view.shoal)()  # our own koi, so the map's are left alone
        self.setModal(True)
        self.setFixedSize(min(720, win.width()), min(580, win.height()))
        col = QVBoxLayout(self)
        col.setContentsMargins(56, 44, 56, 44)
        self.title = QLabel(f"Athenaeum {release['tag']} is here", objectName="brand")
        col.addWidget(self.title)
        col.addWidget(QLabel(f"You have v{VERSION}. Here is what is new:"))
        notes = QTextBrowser(openExternalLinks=True)
        notes.setMarkdown(release["notes"] or "No release notes for this version.")
        notes.setStyleSheet("QTextBrowser { background:%s; border-radius:14px; padding:10px; border:0; }"
                            % ("rgba(23,38,45,215)" if self.dark else "rgba(255,255,255,215)"))
        col.addWidget(notes, 1)
        self.river = River(self.shoal, self.dark)
        self.river.hide()
        col.addWidget(self.river)
        self.status = QLabel(wordWrap=True)
        self.status.setTextFormat(Qt.PlainText)
        col.addWidget(self.status)
        row = QHBoxLayout()
        row.addStretch()
        self.later = QPushButton("Later")
        self.later.clicked.connect(self.reject)
        self.go = QPushButton("Update now" if getattr(sys, "frozen", False) else "Open download page")
        self.go.setDefault(True)
        self.go.clicked.connect(self.install)
        row.addWidget(self.later)
        row.addWidget(self.go)
        col.addLayout(row)
        self.timer = QTimer(self, interval=33, timeout=self.swim)
        self.timer.start()

    def swim(self):
        self.shoal.step(self.width(), self.height())
        if self.cancel and not self.cancel.is_set() and self.river.part < 1:
            done = self.progress["done"]
            self.river.part = min(done / max(self.release["size"], 1), 0.99)  # 1 only once it is checked
            self.status.setText(f"Downloading... {done / 1048576:.0f} of {self.release['size'] / 1048576:.0f} MB")
        self.river.update()
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.drawPixmap(self.rect(), self.pond)
        self.shoal.draw(p, self.rect(), self.dark)
        card = squircle(QRectF(self.rect()).adjusted(32, 24, -32, -24), 20)
        p.fillPath(card, QColor(20, 40, 48, 175) if self.dark else QColor(255, 255, 255, 165))

    def install(self):
        if not getattr(sys, "frozen", False):  # run from source: there is no .exe to replace
            QDesktopServices.openUrl(QUrl(PAGE))
            return self.accept()
        exe = Path(sys.executable)
        new = exe.with_name(f"{exe.name}.{time.time_ns()}.new")
        cancel, progress = threading.Event(), {"done": 0}
        self.cancel, self.progress, self.river.part = cancel, progress, 0.0
        self.go.hide()
        self.later.setText("Cancel")
        self.river.show()

        def finished(result):
            if cancel.is_set():
                return new.unlink(missing_ok=True)
            if not isinstance(result, Exception):
                try:
                    swap(exe, new)
                except OSError as error:
                    new.unlink(missing_ok=True)
                    result = error
            if isinstance(result, Exception):
                return self.failed(result)
            self.river.part = 1.0
            self.shoal.react("push")  # the koi jump
            self.later.hide()
            self.go.hide()
            self.title.setText("Updated!")
            self.status.setText(f"{self.release['tag']} is ready. Restarting...")
            QTimer.singleShot(2500, self, self.restart)

        in_background(self, lambda: download(self.release, new, progress, cancel), finished)

    def failed(self, error):
        self.cancel = None
        self.river.hide()
        self.status.setText(f"The update did not finish: {error}\nYour current version is unchanged. "
                            f"You can also download it from {PAGE}")
        self.go.setText("Try again")
        self.go.show()
        self.later.setText("Close")

    def restart(self):
        self.timer.stop()
        self.accept()
        if self.win.jobs or not self.win.close():  # never cut a file job short
            return self.win.statusBar().showMessage("Update installed. It starts the next time you open Athenaeum.")
        # without this, a one-file PyInstaller app reuses the old copy's temporary folder
        subprocess.Popen([sys.executable], env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))

    def reject(self):
        if self.river.part >= 1:
            return  # already installed; let the restart happen
        if self.cancel:
            self.cancel.set()
        self.timer.stop()
        super().reject()


class Updater:
    def __init__(self, win):
        self.win, self.release, self.card, self.button, self.told = win, None, None, None, None

    def start(self):
        if getattr(sys, "frozen", False):
            cleanup(Path(sys.executable))
        QTimer.singleShot(3000, self.win, self.check)
        QTimer(self.win, interval=6 * 3600 * 1000, timeout=self.check).start()

    def check(self, manual=False):
        if manual:
            self.win.statusBar().showMessage("Looking for a new release...")
        in_background(self.win, latest, lambda result: self.found(result, manual))

    def found(self, result, manual):
        if isinstance(result, Exception) or result is None:
            if manual:  # the automatic check stays quiet, for example when offline
                self.win.statusBar().showMessage(f"Could not check for updates: {result}" if result
                                                 else f"Athenaeum v{VERSION} is up to date.")
            return
        self.release = result
        if not self.button:
            self.button = QPushButton()
            self.button.clicked.connect(self.show)
            self.win.findChild(QToolBar).addWidget(self.button)
        self.button.setText(f"🪷 Update {result['tag']}")
        if manual:
            self.show()
        elif self.told != result["tag"]:  # one pop-up per release; the button stays
            self.told = result["tag"]
            if self.card:
                self.card.deleteLater()
            self.card = Card(self.win, result, self.show)

    def show(self):
        if self.card:
            self.card.hide()
        UpdateScreen(self.win, self.release).open()
