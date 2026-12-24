"""Athenaeum: a file manager with a project map.
Run: pip install PySide6, then python filemap.py  (self-check: python filemap.py --selftest)
Needs backend.py and panels.py beside this file.
Data: ~/.filemap.db (projects, notes, settings) and ~/.filemap-index.db (search; safe to delete).
Optional AI suggestions: install Ollama, then: ollama pull nomic-embed-text
"""
import base64, copy, math, os, random, subprocess, sys, tempfile
from pathlib import Path

from shiboken6 import isValid
from PySide6.QtCore import QEvent, QRect, QEasingCurve, QPropertyAnimation, QVariantAnimation, Qt, QTimer, QUrl, QProcess, QPoint, QPointF, QRectF
from PySide6.QtGui import (QRegion, QBrush, QPainterPathStroker, QColor, QDesktopServices, QFont, QIcon, QKeySequence, QLinearGradient, QPainter, QPainterPath,
                           QPen, QPixmap, QPolygonF, QShortcut)
from PySide6.QtWidgets import *
from PySide6.QtWidgets import QFileSystemModel

import activity, backend
import pixel, pond_widget
from explorer import Explorer
import ai
import devtools
import gitui
import history
import ports
import updater
import versions
from cards import CardDeck
from extras import Extras, Frame, folder_layout
from fileops import BinButton, FileOps
from fx import Busy, CommandMenu, Life, Skeleton, Toast, draw_lilies, drawer, squircle
from backend import CODE, CONFIG, IMAGES, LIMIT, find_links, scan
from panels import JOBS, suggest_links, MENU_DEFAULT, MenuEditor, MoveDialog, RenamePanel, SearchPanel, SizeProxy, build_index, folder_completer, in_background

DATA = Path(os.environ.get("FILEMAP_HOME", Path.home()))
VIRTUAL = "collection:"  # a project made of hand-picked files, with no folder of its own


def project_name(key):
    return key[len(VIRTUAL):] if key.startswith(VIRTUAL) else Path(key).name or key


HERE = Path(__file__).resolve().parent
STATUS = {"To do": "#6f95d6", "Doing": "#e8894a", "Done": "#4f9d69"}


def tick():
    """A white tick for ticked boxes, drawn once; style sheets can only load it from a file."""
    path = Path(tempfile.gettempdir()) / "athenaeum-tick.png"
    pm = QPixmap(16, 16)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QPen(QColor("white"), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawPolyline([QPointF(3, 8.5), QPointF(6.5, 12), QPointF(13, 4.5)])
    p.end()
    pm.save(str(path))
    return path.as_posix()


def theme(dark):
    bg, panel, text, edge, hi = (("#17262d", "#1f3138", "#e6eef0", "#35505a", "#2f4a54") if dark
                                 else ("#d8ecea", "#f7fbfa", "#1d2b33", "#cfe0de", "#dcefec"))
    glass = "rgba(31,49,56,165)" if dark else "rgba(255,255,255,140)"
    return dict(bg=bg, panel=panel, text=text, edge=edge), f"""
    QMainWindow, QDialog, QMenu, QToolTip, QComboBox QAbstractItemView {{ background:{bg}; }}
    QWidget {{ color:{text}; font-family:'Segoe UI'; font-size:10pt; }}
    QListView, QTreeView, QPlainTextEdit, QLineEdit, QComboBox, QGraphicsView {{
        background:{glass}; border:1px solid {edge}; border-radius:10px; padding:4px; }}
    QPushButton, QTabBar::tab {{ background:{glass}; border:1px solid {edge}; border-radius:15px; padding:7px 16px; }}
    QTabBar::tab {{ margin:0 6px 8px 0; }} QListWidget {{ border:0; }} QListWidget::item {{ padding:7px; border-radius:8px; }}
    QLabel#head {{ font-size:11pt; font-weight:600; padding:8px 4px 2px; }} QLabel#brand {{ font-size:15pt; font-weight:700; padding:0 18px 0 6px; }}
    QScrollBar:vertical {{ width:6px; background:transparent; }} QScrollBar::handle:vertical {{ background:{edge}; border-radius:3px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
    QScrollBar:horizontal {{ height:6px; background:transparent; }} QScrollBar::handle:horizontal {{ background:{edge}; border-radius:3px; }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width:0; }} QScrollBar::add-page, QScrollBar::sub-page {{ background:transparent; }}
    QSplitter::handle {{ background:transparent; width:8px; }} QStatusBar {{ font-size:9pt; }}
    QPushButton:hover, QPushButton:checked, QTabBar::tab:selected, QListWidget::item:selected {{ background:{hi}; color:{text}; }}
    QTabWidget::pane {{ border:0; }} QToolBar {{ background:{glass}; spacing:10px; padding:10px 14px; margin:8px 8px 0; border:1px solid {edge}; border-radius:18px; }}
    QHeaderView::section {{ background:{glass}; border:0; padding:6px; font-weight:600; }}
    QPushButton:hover {{ border:1px solid #3fa7a0; }} QPushButton:pressed {{ padding:8px 15px 6px 17px; }}
    QPushButton:checked {{ background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #3fa7a0,stop:1 #4b8fc4); color:white; border:0; }}
    QLineEdit, QComboBox {{ border-radius:14px; padding:6px 12px; }} QLineEdit:focus, QPlainTextEdit:focus {{ border:2px solid #3fa7a0; }}
    QTreeView::item {{ padding:6px 2px; }}
    QTreeView::item:hover, QListView::item:hover {{ background:rgba(63,167,160,45); }}
    QTreeView::item:selected, QListView::item:selected {{ background:rgba(63,167,160,95); color:{text}; }}
    QLabel#brand {{ color:#3fa7a0; font-size:18pt; }} QMenu {{ border:1px solid {edge}; padding:6px; }}
    QMenu::item {{ padding:7px 22px; }} QMenu::item:selected {{ background:#3fa7a0; color:white; }}
    QToolTip {{ border:1px solid {edge}; padding:5px; }}
    QListWidget::indicator, QTreeView::indicator {{ width:16px; height:16px; border-radius:4px;
        border:2px solid #6f8f8c; background:{panel}; }}
    QListWidget::indicator:checked, QTreeView::indicator:checked {{
        border:2px solid #3fa7a0; background:#3fa7a0; image:url("{tick()}"); }}"""


def cover(win, pm):
    """pm scaled to fill the window. Cached, because the pond repaints 30 times a second."""
    key = (pm.cacheKey(), win.width(), win.height())
    cache = win.__dict__.setdefault("scaled", {})
    if key not in cache:
        if len(cache) > 6:
            cache.clear()
        cache[key] = pm.scaled(win.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    return cache[key]


class Glass(QWidget):
    """Frosted panel: a blurred copy of the pond behind it, a tint and a light rim."""
    def paintEvent(self, e):
        win = self.window()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        shape = squircle(r, 16)
        p.setClipPath(shape)
        s = cover(win, win.blurred)
        at = self.mapFrom(win, QPoint((win.width() - s.width()) // 2, (win.height() - s.height()) // 2))
        p.drawPixmap(at, s)
        p.fillRect(self.rect(), QColor(20, 40, 48, 120) if win.dark else QColor(255, 255, 255, 115))
        rim = QLinearGradient(r.topLeft(), r.bottomRight())
        rim.setColorAt(0, QColor(255, 255, 255, 90 if win.dark else 240))
        rim.setColorAt(0.5, QColor(255, 255, 255, 20 if win.dark else 90))
        rim.setColorAt(1, QColor(255, 255, 255, 60 if win.dark else 180))
        p.setPen(QPen(QBrush(rim), 1.5))
        p.drawPath(shape)


def animate(item, prop, start, end, ms):
    a = QPropertyAnimation(item, prop, item)  # owned by the item, so it dies with it
    a.setStartValue(start)
    a.setEndValue(end)
    a.setDuration(ms)
    a.setEasingCurve(QEasingCurve.OutCubic)
    a.start(QPropertyAnimation.DeleteWhenStopped)


class Slide(QWidget):
    """Snapshots of the old and new screen: the new one fades and glides in over the old."""
    def __init__(self, parent, area, old, new, shift):
        super().__init__(parent)
        self.old, self.new, self.shift, self.t = old, new, shift, 0.0
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setGeometry(area)
        self.show()
        a = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=280, easingCurve=QEasingCurve.OutCubic)
        a.valueChanged.connect(lambda v: (setattr(self, "t", v), self.update()))
        a.finished.connect(self.stop)
        a.start()

    def stop(self):
        self.hide()
        self.deleteLater()

    def paintEvent(self, e):
        p = QPainter(self)
        p.drawPixmap(0, 0, self.old)
        p.setOpacity(self.t)
        p.drawPixmap(QPointF(self.shift * (1 - self.t), 0), self.new)


class SlideTabs(QTabBar):
    """Navigation with a pill that glides to the chosen tab."""
    def __init__(self):
        super().__init__(drawBase=False)
        self.pill = QRectF()
        self.glide = QVariantAnimation(self, duration=320, easingCurve=QEasingCurve.OutBack)
        self.glide.valueChanged.connect(lambda v: (setattr(self, "pill", v), self.update()))
        self.currentChanged.connect(self.slide)

    def target(self, i):
        return QRectF(self.tabRect(i)).adjusted(2, 2, -8, -10)

    def slide(self, i):
        if not self.isVisible():
            return
        self.glide.stop()
        self.glide.setStartValue(self.pill if not self.pill.isNull() else self.target(0))
        self.glide.setEndValue(self.target(i))
        self.glide.start()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pill = self.pill if self.glide.state() == QVariantAnimation.Running else self.target(self.currentIndex())
        g = QLinearGradient(pill.topLeft(), pill.bottomRight())
        g.setColorAt(0, QColor("#3fa7a0"))
        g.setColorAt(1, QColor("#4b8fc4"))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawRoundedRect(pill, 14, 14)
        for i in range(self.count()):
            p.setPen(QColor("white") if i == self.currentIndex() else self.palette().windowText().color())
            p.drawText(self.target(i), Qt.AlignCenter, self.tabText(i))


class Box(QGraphicsObject):
    def __init__(self, path, win):
        super().__init__()
        self.path, self.win, self.lines = path, win, []
        self.setFlags(QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable | QGraphicsItem.ItemSendsGeometryChanges)
        self.setZValue(2)
        self.setToolTip(str(path))
        self.setAcceptHoverEvents(True)
        self.setCacheMode(QGraphicsItem.DeviceCoordinateCache)  # koi frames reuse the drawn box

    def hoverEnterEvent(self, e):
        animate(self, b"scale", self.scale(), 1.08, 160)

    def hoverLeaveEvent(self, e):
        animate(self, b"scale", self.scale(), 1.0, 220)

    def boundingRect(self):
        return QRectF(-102, -50, 204, 98)

    def paint(self, p, option, widget=None):
        c, r = self.win.colors, QRectF(-90, -30, 180, 60)
        p.setPen(Qt.NoPen)
        for spread in range(1, 7):  # soft shadow
            p.setBrush(QColor(0, 30, 40, 9))
            p.drawRoundedRect(r.adjusted(-spread, -spread + 4, spread, spread + 4), 12 + spread, 12 + spread)
        if self.isSelected():
            glow = 70
            for spread in (3, 6, 9):
                p.setBrush(QColor(63, 167, 160, glow // (spread // 3 + 1)))
                p.drawRoundedRect(r.adjusted(-spread, -spread, spread, spread), 12 + spread, 12 + spread)
        p.setPen(QPen(QColor("#3fa7a0" if self.isSelected() else c["edge"]), 3 if self.isSelected() else 1))
        p.setBrush(QColor(c["panel"]))
        if not self.path.exists():
            p.setPen(QPen(QColor("#d9534f"), 2, Qt.DashLine))
        p.drawPath(squircle(r, 12))
        hue = sum(map(ord, self.path.suffix)) * 47 % 360
        p.setPen(Qt.NoPen)
        p.setBrush(QColor.fromHsv(hue, 150, 190))
        p.drawRoundedRect(QRectF(-80, -16, 32, 32), 7, 7)
        p.setPen(QColor("white"))
        p.drawText(QRectF(-80, -16, 32, 32), Qt.AlignCenter, self.path.suffix[1:4].upper())
        p.setPen(QColor(c["text"]))
        folder = self.path.parent.name + "/" if self.path.parent != self.win.root else ""
        p.drawText(QRectF(-40, -22, 116, 20), Qt.AlignVCenter, folder)
        name = p.fontMetrics().elidedText(self.path.name, Qt.ElideMiddle, 116)
        p.drawText(QRectF(-40, 0, 116, 20), Qt.AlignVCenter, name)
        status = self.win.data()["status"].get(str(self.path))
        if status in STATUS:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(STATUS[status]))
            pill = QRectF(36, -41, 50, 18)
            p.drawRoundedRect(pill, 9, 9)
            p.setPen(QColor("white"))
            p.drawText(pill, Qt.AlignCenter, status)

    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionHasChanged:
            for line in self.lines:
                line.place()
            if getattr(self, "frame", None):
                self.frame.fit()
        return super().itemChange(change, value)

    def contextMenuEvent(self, e):
        win, path, pos = self.win, self.path, e.screenPos()
        if not self.isSelected():
            self.scene().clearSelection()
            self.setSelected(True)
        picked = [i.path for i in self.scene().selectedItems()]
        # later: an action can rebuild the map and delete this box
        if path.exists():
            QTimer.singleShot(0, lambda: win.file_menu(picked, pos))
        else:
            QTimer.singleShot(0, lambda: win.missing_menu(path, pos))

    def mouseDoubleClickEvent(self, e):
        self.win.open_file(self.path)


class Line(QGraphicsPathItem):
    def __init__(self, a, b, manual, win, word=None, guess=None):
        super().__init__()
        self.a, self.b, self.win = a, b, win
        self.guess = guess
        if guess:
            word = f"guess: {guess}"
        elif not word:
            ext = a.path.suffix.lower()
            word = ("linked" if manual else "docs" if ext == ".md" else
                    "mentions" if ext in {".pdf", ".docx", ".txt"} else
                    "shows" if b.path.suffix.lower() in IMAGES else
                    {".css": "styles", ".scss": "styles", ".json": "config", ".yaml": "config",
                     ".toml": "config"}.get(b.path.suffix.lower(), "imports"))
        self.setPen(QPen(QColor("#e8894a" if manual else "#4a9aa8"), 2, Qt.DashLine if manual else Qt.SolidLine))
        pen = self.pen()
        pen.setDashPattern([1, 5] if guess else [2, 4] if manual else [7, 3])
        self.setPen(pen)
        self.label = QGraphicsRectItem(self)
        text = QGraphicsSimpleTextItem(word, self.label)
        text.setBrush(QColor(win.colors["text"]))
        self.label.setRect(text.boundingRect().adjusted(-7, -3, 7, 3))
        self.label.setBrush(QColor(win.colors["panel"]))
        self.label.setPen(QPen(QColor(win.colors["edge"])))
        a.lines.append(self)
        b.lines.append(self)
        self.place()

    def paint(self, p, option, widget=None):  # marching dashes, without rebuilding the line each frame
        pen = self.pen()
        pen.setDashOffset(-self.win.view.shoal.tick * 0.4)
        p.setPen(pen)
        p.drawPath(self.path())

    def shape(self):  # wider than the drawn line, so it is easy to right-click
        stroke = QPainterPathStroker()
        stroke.setWidth(14)
        return stroke.createStroke(self.path())

    def contextMenuEvent(self, e):
        menu, win, pair = QMenu(), self.win, [str(self.a.path), str(self.b.path)]
        if self.guess:
            accept, reject = menu.addAction("Accept guess"), menu.addAction("Reject guess")
            picked = menu.exec(e.screenPos())
            key = "links" if picked == accept else "rejected" if picked == reject else None
        else:
            label, remove = menu.addAction("Set label..."), menu.addAction("Remove line")
            picked = menu.exec(e.screenPos())
            key = "removed" if picked == remove else None
            if picked == label:
                text, ok = QInputDialog.getText(win, "Label", "Label (for example: design for, used by)")
                if ok:
                    win.data()["labels"] = [x for x in win.data()["labels"] if x[:2] != pair]
                    if text.strip():
                        win.data()["labels"].append(pair + [text.strip()])
                    QTimer.singleShot(0, win.changed)
        if key:
            win.data()[key].append(pair)
            if key == "removed":
                win.data()["links"] = [x for x in win.data()["links"] if x != pair]
            QTimer.singleShot(0, win.changed)  # later: rebuilding now would delete this line mid-event

    def place(self):
        a, b = self.a.pos(), self.b.pos()
        mid = (b.x() + a.x()) / 2
        path = QPainterPath(a)
        path.cubicTo(mid, a.y(), mid, b.y(), b.x(), b.y())
        self.curve = QPainterPath(path)
        centre = path.pointAtPercent(0.5)
        self.label.setPos(centre - self.label.rect().center() + QPointF(0, -14))
        angle = math.radians(-path.angleAtPercent(0.5))
        side = [centre - 10 * QPointF(math.cos(angle + d), math.sin(angle + d)) for d in (-0.5, 0.5)]
        path.addPolygon(QPolygonF([side[0], centre, side[1]]))
        self.setPath(path)

def make_pond(dark):
    """Drawn background, used when pond-light.png / pond-dark.png are missing."""
    img = QPixmap(1600, 900)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    g = QLinearGradient(0, 0, 1600, 900)
    g.setColorAt(0, QColor("#1b333d" if dark else "#e3f4f1"))
    g.setColorAt(1, QColor("#0e1c22" if dark else "#b4dad7"))
    p.fillRect(img.rect(), g)
    p.setPen(Qt.NoPen)
    draw_lilies(p, dark)
    p.end()
    return img


def load_koi():
    """The koi artwork, built into the script so it never gets replaced by a stand-in."""
    img = QPixmap()
    img.loadFromData(base64.b64decode(KOI), "PNG")
    return img


KOI = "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"


def load_logo():
    """logo.png beside the script; until there is one, a koi on a teal disc."""
    mark = QPixmap(str(HERE / "logo.png"))
    if not mark.isNull():
        return mark
    mark = QPixmap(128, 128)
    mark.fill(Qt.transparent)
    p = QPainter(mark)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#1f5f66"))
    p.drawEllipse(0, 0, 128, 128)
    p.translate(64, 64)
    p.rotate(-40)
    koi = load_koi().scaledToWidth(112, Qt.SmoothTransformation)
    p.drawPixmap(QPointF(-koi.width() / 2, -koi.height() / 2), koi)
    p.end()
    return mark


class Koi:
    """The fish and their ripples. The body bends are drawn once and reused, which keeps motion cheap."""
    FRAMES, frames, art = 32, {}, None
    LEAP = 36  # how many ticks one jump lasts

    def __init__(self):
        Koi.art = Koi.art or load_koi()
        self.tick, self.ripples, self.lure, self.jumped = 0, [], None, None
        self.life = Life()
        # each fish: x, y (fraction of the view), heading, speed
        self.fish = [[random.random(), random.random(), random.uniform(0, 6.3), random.uniform(0.7, 1.3)]
                     for _ in range(3)]

    def feed(self, x, y):
        self.lure = (x, y, self.tick)
        self.ripples.append(self.lure)

    def react(self, event):
        """Jump after a push, gather after a commit, scatter when something fails."""
        if event == "push":
            self.jumped = self.tick
        elif event == "commit":
            self.feed(0.5, 0.5)
        else:
            self.lure = None
            for f in self.fish:
                f[2] += math.pi
                self.ripples.append((f[0], f[1], self.tick))

    def leap(self, i):
        """How far through its jump fish i is, 0 to 1, or None while it swims. They take turns."""
        if self.jumped is None:
            return None
        age = self.tick - self.jumped - i * 9
        return age / self.LEAP if 0 <= age <= self.LEAP else None

    def step(self, w, h):
        self.tick += 1
        w, h = max(w, 1), max(h, 1)
        for f in self.fish:
            f[2] += random.uniform(-0.04, 0.04)
            if self.lure and self.tick - self.lure[2] < 150:
                want = math.atan2((self.lure[1] - f[1]) * h, (self.lure[0] - f[0]) * w)
                f[2] += math.remainder(want - f[2], math.tau) * 0.04
            f[0] = (f[0] + math.cos(f[2]) * f[3] / w + 0.1) % 1.2 - 0.1  # leave one edge, return at the other
            f[1] = (f[1] + math.sin(f[2]) * f[3] / h + 0.1) % 1.2 - 0.1
        for i, f in enumerate(self.fish):
            now, before = self.depth(i, self.tick), self.depth(i, self.tick - 1)
            crossed = (now < 0.35) != (before < 0.35)  # diving or surfacing
            splash = self.jumped is not None and self.tick - self.jumped - i * 9 in (0, self.LEAP)
            if splash or crossed or (now < 0.1 and (self.tick + i * 23) % 90 == 0):
                self.ripples.append((f[0], f[1], self.tick))
        if self.tick % 45 == 0:  # something touches the surface
            self.ripples.append((random.random(), random.random(), self.tick))
        self.life.step(w, h)
        self.ripples = [r for r in self.ripples if self.tick - r[2] < 75]

    def region(self, w, h):
        """Only these parts of a view change from one frame to the next."""
        area = self.life.region(w, h)
        for x, y, *_ in self.fish:
            area += QRect(int(x * w) - 130, int(y * h) - 230, 260, 360)  # room for a jump
        for x, y, _ in self.ripples:
            area += QRect(int(x * w) - 95, int(y * h) - 75, 190, 150)
        return area

    def draw(self, p, area, dark, opacity=1.0):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        ring = QColor("#b9dde0" if dark else "#4f9296")
        p.setBrush(Qt.NoBrush)
        for x, y, born in self.ripples:
            for delay in (0, 14):  # two rings, the second a little later
                age = self.tick - born - delay
                if 0 <= age < 60:
                    ring.setAlphaF(0.55 * (1 - age / 60))
                    p.setPen(QPen(ring, 1.5))
                    p.drawEllipse(QPointF(x * area.width(), y * area.height()), 8 + age * 1.1, 6 + age * 0.85)
        p.setOpacity(opacity)
        self.life.draw(p, area.width(), area.height(), dark)
        for i, (x, y, heading, speed) in enumerate(self.fish):
            p.save()
            jump = self.leap(i)
            height = 0 if jump is None else math.sin(math.pi * jump)
            p.translate(x * area.width(), y * area.height() - 90 * height)
            p.rotate(math.degrees(heading))
            if jump is not None:
                p.rotate(math.degrees(0.5 * math.cos(math.pi * jump)) * (1 if math.cos(heading) < 0 else -1))
                p.setOpacity(min(1.0, opacity + height))  # out of the water it shows clearly
            p.scale(0.8 + 0.25 * height, 0.8 + 0.25 * height)
            body = self.bend(self.tick * 0.2 * speed + i)
            p.drawPixmap(QPointF(-body.width() / 2, -body.height() / 2), body)
            p.restore()
        p.restore()

    def bend(self, phase):
        """The koi with a wave running head to tail, in one of FRAMES cached poses."""
        n = int(phase / math.tau * self.FRAMES) % self.FRAMES
        if n not in self.frames:
            width, height, pad = self.art.width(), self.art.height(), 16
            body = QPixmap(width, height + 2 * pad)
            body.fill(Qt.transparent)
            q = QPainter(body)
            q.setRenderHint(QPainter.SmoothPixmapTransform)
            for x in range(width):  # one pixel columns, so no visible strips
                tail = 1 - x / width  # 0 at the head, 1 at the tail tip
                y = pad + 14 * tail ** 2 * math.sin(n * math.tau / self.FRAMES + tail * 4)
                q.drawPixmap(QPointF(x, y), self.art, QRectF(x, 0, 1, height))
            q.end()
            self.frames[n] = body
        return self.frames[n]

    def depth(self, i, tick):
        return max(0.0, min(1.0, 0.4 + 0.8 * math.sin(tick * 0.012 * self.fish[i][3] + i * 1.7)))


class KoiTree(QTreeView):
    """The normal mode file list, with koi swimming underneath the names."""
    def __init__(self, **options):
        super().__init__(**options)
        self.shoal = Koi()
        self.timer = QTimer(self, interval=66, timeout=self.swim)
        if self.shoal.art:
            self.timer.start()

    def swim(self):
        if not self.isVisible() or self.window().isMinimized():
            return
        w, h = self.viewport().width(), self.viewport().height()
        before = self.shoal.region(w, h)
        self.shoal.step(w, h)
        self.shoal.step(w, h)
        self.viewport().update(before + self.shoal.region(w, h))

    def paintEvent(self, e):
        if self.shoal.art and self.timer.isActive():
            p = QPainter(self.viewport())
            self.shoal.draw(p, self.viewport().rect(), self.window().dark, 0.4)
            p.end()
        super().paintEvent(e)

    def mousePressEvent(self, e):
        if not self.indexAt(e.position().toPoint()).isValid():
            self.shoal.feed(e.position().x() / max(self.viewport().width(), 1),
                            e.position().y() / max(self.viewport().height(), 1))
        super().mousePressEvent(e)


class Pond(QGraphicsView):
    """Map canvas. Uses pond-light.png / pond-dark.png beside the script when present."""
    picture, color = None, None

    def drawBackground(self, p, rect):
        p.save()
        p.resetTransform()
        win = self.window()
        offset = self.viewport().mapTo(win, QPoint(0, 0))
        area = self.viewport().rect()
        full = win.rect().translated(-offset)
        if self.picture is None or self.picture.isNull():
            p.fillRect(area, self.color)
        else:
            s = cover(win, self.picture)
            p.fillRect(area, self.color)
            p.drawPixmap(full.x() + (full.width() - s.width()) // 2, full.y() + (full.height() - s.height()) // 2, s)
        if self.shoal.art and self.timer.isActive():
            self.shoal.draw(p, area, self.color.lightness() < 128)
        p.restore()

    def __init__(self, scene):
        super().__init__(scene)
        self.shoal = Koi()
        self.timer = QTimer(self, interval=66, timeout=self.swim)
        if self.shoal.art:
            self.timer.start()

    def swim(self):
        if not self.isVisible() or self.window().isMinimized():
            return
        w, h = self.viewport().width(), self.viewport().height()
        if len(self.window().boxes) > 200:  # big maps stay still, to keep dragging smooth
            return
        area = self.shoal.region(w, h)
        self.shoal.step(w, h)
        self.shoal.step(w, h)
        area += self.shoal.region(w, h)
        if self.shoal.tick % 4 == 0:  # dashed lines march more slowly than the fish
            for item in self.scene().items():
                if isinstance(item, Line):
                    area += self.mapFromScene(item.sceneBoundingRect()).boundingRect()
        self.viewport().update(area)

    pan = None

    def mouseMoveEvent(self, e):
        if self.pan is None:
            return super().mouseMoveEvent(e)
        move, self.pan = e.position() - self.pan, e.position()
        for bar, by in ((self.horizontalScrollBar(), move.x()), (self.verticalScrollBar(), move.y())):
            bar.setValue(bar.value() - round(by))

    def mouseReleaseEvent(self, e):
        if self.pan is None:
            return super().mouseReleaseEvent(e)
        self.pan = None
        self.viewport().setCursor(Qt.OpenHandCursor)

    def mousePressEvent(self, e):
        empty = self.itemAt(e.position().toPoint()) is None or isinstance(self.itemAt(e.position().toPoint()), Frame)
        select = e.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)
        if e.button() == Qt.MiddleButton or (e.button() == Qt.LeftButton and empty and not select):
            if e.button() == Qt.LeftButton:
                self.scene().clearSelection()
                if self.itemAt(e.position().toPoint()) is None:  # keep click-to-feed
                    self.shoal.feed(e.position().x() / max(self.viewport().width(), 1),
                                    e.position().y() / max(self.viewport().height(), 1))
            self.pan = e.position()
            self.viewport().setCursor(Qt.ClosedHandCursor)
            return
        if self.itemAt(e.position().toPoint()) is None:
            x = e.position().x() / max(self.viewport().width(), 1)
            y = e.position().y() / max(self.viewport().height(), 1)
            self.shoal.feed(x, y)
        super().mousePressEvent(e)

    def wheelEvent(self, e):
        """Glide to the new zoom. Notches that arrive mid-glide add to what is left."""
        glide = getattr(self, "glide", None)
        if not glide:
            glide = self.glide = QVariantAnimation(self, duration=180)
            glide.setEasingCurve(QEasingCurve.OutCubic)
            glide.valueChanged.connect(self.zoom_step)
            self.goal = self.gone = 0.0
        left = self.goal - self.gone if glide.state() == QVariantAnimation.Running else 0.0
        glide.stop()
        self.goal, self.gone = left + e.angleDelta().y() / 120, 0.0
        glide.setStartValue(0.0)
        glide.setEndValue(float(self.goal))
        glide.start()

    def zoom_step(self, value):
        if self.glide.state() != QVariantAnimation.Running:
            return
        k = 1.15 ** (value - self.gone)
        self.gone = value
        self.scale(k, k)
        self.window().roam()


class Window(Extras, FileOps, Explorer, QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(" ")  # a space: an empty title would show "python"
        self.motion, self.ghost, self.visited = True, None, []
        self.resize(1280, 760)
        self.root, self.dark, self.boxes, self.links, self.stamp = None, False, {}, set(), None
        self.kind, self.key, self.history, self.ai, self.thinking = None, None, [], {}, False
        self.analysed, self.analysing = {}, set()
        self.checking, self.keeping = False, False
        self.jobs, self.closing, self.bin_refresh = {}, False, None  # running file jobs: {cancel: paths}
        self.redos, self.redoing = [], None
        self.versions = DATA / ".athenaeum-history"
        self.database = DATA / ".filemap.db"
        activity.PATH = DATA / ".athenaeum-activity.db"
        self.syncing = False
        self.store = backend.Store(self.database, DATA / ".filemap.json")
        self.saved, self.prefs = self.store.projects, self.store.settings
        self.dark = self.prefs.get("dark", False)

        bar = self.addToolBar("Main")
        bar.setMovable(False)
        mark = load_logo()
        self.setWindowIcon(QIcon(mark))
        icon = QLabel()
        icon.setPixmap(mark.scaled(34, 34, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        bar.addWidget(icon)
        self.nav = SlideTabs()
        for name in ("Project Map", "Projects", "Side-by-Side", "Bulk Rename", "Tasks", "Calendar"):
            self.nav.addTab(name)
        self.nav.setStyleSheet("QTabBar::tab { padding:7px 10px; }")  # six tabs have to fit a laptop screen
        self.nav.setUsesScrollButtons(False)
        nav_action = bar.addWidget(self.nav)
        self.search = QLineEdit(placeholderText="Search files (Ctrl+P)")
        self.search.textChanged.connect(self.filter)
        QShortcut(QKeySequence("Ctrl+P"), self, self.search.setFocus)
        search_action = bar.addWidget(self.search)
        self.project_only = [nav_action, search_action]
        cloner = QPushButton("Clone...")
        cloner.clicked.connect(lambda: gitui.ask_clone(self))
        bar.addWidget(cloner)
        again = QPushButton("Refresh", toolTip="Show new and moved files (F5)")
        again.clicked.connect(self.refresh_now)
        bar.addWidget(again)
        calendar_button = QPushButton("Calendar", toolTip="Open the Calendar tab")
        calendar_button.clicked.connect(self.open_calendar)
        self.calendar_action = bar.addWidget(calendar_button)  # project mode has the tab instead
        QShortcut(QKeySequence("F5"), self, self.refresh_now)
        self.night = QPushButton("Dark theme", checkable=True, checked=self.dark)
        self.night.toggled.connect(self.set_theme)
        bar.addWidget(self.night)
        self.mode = QPushButton("Project mode", checkable=True)
        self.mode.toggled.connect(self.set_mode)
        bar.addWidget(self.mode)
        self.widget_switch = pixel.Switch("Widget", pond_widget.enabled())
        self.widget_switch.setToolTip("Desktop calendar widget. While on, it also starts with Windows.")
        self.widget_switch.clicked.connect(self.set_widget)
        bar.addWidget(self.widget_switch)

        self.list = QListWidget()
        self.list.itemClicked.connect(lambda i: self.focus(i.data(Qt.UserRole)))
        self.list.itemDoubleClicked.connect(lambda i: self.open_file(i.data(Qt.UserRole)))
        self.scene = QGraphicsScene()
        self.scene.selectionChanged.connect(self.show_details)
        self.view = Pond(self.scene)
        self.view.setRenderHint(QPainter.Antialiasing)
        self.view.setDragMode(QGraphicsView.RubberBandDrag)
        self.view.viewport().setCursor(Qt.OpenHandCursor)
        self.view.setToolTip("Drag to move the map. Ctrl+drag to select.")
        self.view.setViewportUpdateMode(QGraphicsView.MinimalViewportUpdate)

        tools = QHBoxLayout(self.view)
        tools.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        for text, fn in (("Auto-arrange", self.arrange), ("Fit to screen", self.fit),
                         ("Suggest links (local AI)", self.suggest)):
            button = QPushButton(text)
            button.clicked.connect(fn)
            tools.addWidget(button)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        dual = QSplitter()
        self.panes = []
        for _ in range(2):
            model = QFileSystemModel(self)
            model.setRootPath(str(Path.home()))
            tree = QTreeView(selectionMode=QAbstractItemView.ExtendedSelection)
            tree.setModel(model)
            tree.setContextMenuPolicy(Qt.CustomContextMenu)
            tree.customContextMenuRequested.connect(
                lambda pos, t=tree: self.file_menu(self.tree_paths(t), t.viewport().mapToGlobal(pos)))
            tree.setRootIndex(model.index(str(Path.home())))
            tree.header().setStretchLastSection(False)
            tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
            tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
            tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
            tree.setColumnHidden(3, True)
            self.panes.append((tree, model))
            box = QWidget()
            inner = QVBoxLayout(box)
            inner.addWidget(QLabel("Destination" if len(self.panes) == 2 else "Source", objectName="head"))
            inner.addWidget(tree)
            dual.addWidget(box)
        side = QWidget()
        col = QVBoxLayout(side)
        move = QPushButton("Move selected from left to right")
        move.clicked.connect(self.move_file)
        col.addWidget(dual)
        self.dest = QLineEdit(placeholderText="Move to... (folder path, or pick one on the right)")
        folder_completer(self.dest)
        self.dest.returnPressed.connect(self.move_file)
        QShortcut(QKeySequence("F6"), self, self.dest.setFocus)
        col.addWidget(self.dest)
        col.addWidget(move)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.view, "Project Map")
        self.overview = QTreeWidget()
        self.overview.setHeaderLabels(["Project / file", "Status", "Notes"])
        self.overview.setColumnWidth(0, 320)
        self.overview.setColumnWidth(1, 130)
        self.overview.itemExpanded.connect(self.fill_project)
        self.overview.itemDoubleClicked.connect(self.open_row)
        self.overview.setContextMenuPolicy(Qt.CustomContextMenu)
        self.overview.customContextMenuRequested.connect(self.overview_menu)
        self.deck = CardDeck(self)
        self.project_views = QStackedWidget()
        self.project_views.addWidget(self.deck)
        self.project_views.addWidget(self.overview)  # the list keeps files, statuses and notes
        switch = QPushButton("List view", checkable=True)
        switch.toggled.connect(lambda on: (self.project_views.setCurrentIndex(int(on)),
                                           switch.setText("Card view" if on else "List view")))
        page = QWidget()
        column = QVBoxLayout(page)
        column.addWidget(switch, 0, Qt.AlignRight)
        column.addWidget(self.project_views)
        self.tabs.addTab(page, "Projects")
        self.tabs.addTab(side, "Side-by-Side")
        self.renamer = RenamePanel(lambda: list(self.boxes), self.apply_names, self.undo_rename, self.rel)
        self.tabs.addTab(self.renamer, "Bulk Rename")
        page = QWidget()
        row = QHBoxLayout(page)
        self.board = {}
        for name in STATUS:
            col = QVBoxLayout()
            col.addWidget(QLabel(name, objectName="head"))
            self.board[name] = QListWidget()
            self.board[name].itemDoubleClicked.connect(lambda i: self.open_file(i.data(Qt.UserRole)))
            col.addWidget(self.board[name])
            row.addLayout(col)
        self.tabs.addTab(page, "Tasks")
        self.calendar_page = QScrollArea(widgetResizable=True, frameShape=QScrollArea.NoFrame)
        self.calendar_page.setStyleSheet("QScrollArea{background:transparent}")
        self.tabs.addTab(self.calendar_page, "Calendar")
        self.tabs.tabBar().hide()
        self.nav.currentChanged.connect(self.show_tab)

        self.details = Glass()
        col = QVBoxLayout(self.details)
        self.title = QLabel(wordWrap=True)
        self.status = QComboBox()
        self.status.addItems(["No status", *STATUS])
        self.status.currentTextChanged.connect(self.set_status)
        self.picture = QLabel(alignment=Qt.AlignCenter)
        self.info = QPlainTextEdit(readOnly=True)
        self.info.setFont(QFont("Consolas", 10))
        self.notes = QPlainTextEdit(placeholderText="Notes about this file")
        self.later_save = QTimer(self, singleShot=True, interval=500, timeout=self.save)
        self.notes.textChanged.connect(self.set_note)
        self.connections = QLabel(wordWrap=True)
        opener = QPushButton("Open file")
        opener.clicked.connect(lambda: self.current() and self.open_file(self.current()))
        close = QPushButton("✕", toolTip="Close (Esc)")
        close.setFixedSize(32, 32)
        close.setStyleSheet("padding:0;")
        close.clicked.connect(self.scene.clearSelection)  # nothing selected hides the panel
        head = QHBoxLayout()
        head.addWidget(self.title, 1)
        head.addWidget(close, 0, Qt.AlignTop)
        col.addLayout(head)
        for w in (opener, self.status, self.picture, self.info, QLabel("File notes", objectName="head"), self.notes,
                  QLabel("Connections", objectName="head"), self.connections):
            col.addWidget(w)
        self.details.hide()

        split = QSplitter()
        sidebar = Glass()
        col = QVBoxLayout(sidebar)
        col.addWidget(QLabel("Projects", objectName="head"))
        self.projects = QListWidget()
        self.shortcuts = QListWidget()
        add = QPushButton("+ Add project")
        add.clicked.connect(self.choose)
        col.addWidget(add)
        empty = QPushButton("+ New empty project")
        empty.clicked.connect(lambda: self.new_project([]))
        col.addWidget(empty)
        drop = QPushButton("Remove from list")
        drop.clicked.connect(self.remove_project)
        col.addWidget(drop)
        commit = QPushButton("Commit...")
        commit.clicked.connect(lambda: gitui.show(self))
        col.addWidget(commit)
        self.past = QPushButton("Version history", checkable=True)
        self.past.toggled.connect(lambda on: drawer(self.past_panel, on, self.motion, 280))
        col.addWidget(self.past)
        apps = QPushButton("Running apps...")
        apps.clicked.connect(lambda: ports.show(self))
        col.addWidget(apps)
        self.folders_head = QLabel("Folders", objectName="head")
        col.addWidget(self.folders_head)
        self.folders = QListWidget()
        self.folders.setMaximumHeight(110)
        self.folders.itemClicked.connect(lambda i: self.search.setText(i.text()))
        col.addWidget(self.folders)
        col.addWidget(QLabel("Filters and types", objectName="head"))
        kinds = QComboBox()
        kinds.addItems(["All files", "Code", "Assets", "Config", "Notes"])
        kinds.currentTextChanged.connect(self.set_kind)
        col.addWidget(kinds)
        col.addWidget(QLabel("Files", objectName="head"))
        col.addWidget(self.list)
        self.list_projects()
        self.past_panel = Glass()
        self.timeline = versions.Timeline(self, DATA)
        QVBoxLayout(self.past_panel).addWidget(self.timeline)
        self.past_panel.hide()
        for w in (sidebar, self.tabs, self.details, self.past_panel):
            split.addWidget(w)
        split.setSizes([230, 750, 300, 280])
        self.open_tabs = QTabBar(tabsClosable=True, expanding=False, drawBase=False)
        self.open_tabs.setStyleSheet("QTabBar::tab { padding:6px 12px 6px 18px; margin:0 8px 0 0; }")
        self.open_tabs.currentChanged.connect(self.switch_tab)
        self.open_tabs.tabCloseRequested.connect(self.close_tab)
        projects_page = QWidget()
        col = QVBoxLayout(projects_page)
        col.addWidget(self.open_tabs)
        col.addWidget(split, 1)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.build_explorer())
        self.stack.addWidget(projects_page)
        self.setCentralWidget(self.stack)
        QTimer(self, interval=3000, timeout=self.watch).start()
        QTimer(self, interval=30000, timeout=self.keep_versions).start()
        QTimer.singleShot(2000, self, self.keep_versions)
        Life.fireflies = self.prefs.get("fireflies", True)
        for keys, fn in (("Ctrl+Shift+M", lambda: self.move_to(self.selection())),
                         ("F2", lambda: self.rename_one(self.selection())),
                         ("Ctrl+F", self.focus_search),
                         ("Ctrl+K", self.command_menu), ("F11", self.full_screen), ("Alt+Left", self.back),
                         ("Alt+Right", self.forward), ("Alt+Up", lambda: self.go(self.folder.parent)),
                         ("Ctrl+Tab", lambda: self.nav.setCurrentIndex((self.nav.currentIndex() + 1) % self.nav.count())),
                         *((f"Ctrl+{n + 1}", lambda n=n: self.go_tab(n)) for n in range(6))):
            QShortcut(QKeySequence(keys), self, fn)
        self.apply_theme()
        self.set_mode(False)
        self.setup_fileops()
        self.setup_extras()
        self.setup_explorer()
        self.updates = updater.Updater(self)
        self.finder.reindex()

    def back(self):
        if self.visited and not self.stack.currentIndex():
            self.step(self.visited, self.ahead)

    def forward(self):
        if self.ahead and not self.stack.currentIndex():
            self.step(self.ahead, self.visited)

    def step(self, source, other):
        """Move through history. Deleted folders are skipped."""
        while source:
            target = source.pop()
            if target.is_dir():
                other.append(self.folder)
                self.go(target, remember=False)
                return

    def eventFilter(self, obj, e):
        if e.type() == QEvent.MouseButtonPress and e.button() == Qt.BackButton:
            self.back()
            return True
        if e.type() == QEvent.MouseButtonPress and e.button() == Qt.ForwardButton:
            self.forward()
            return True
        return super().eventFilter(obj, e)

    def go_tab(self, i):
        self.mode.setChecked(True)
        self.nav.setCurrentIndex(i)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape and self.current():
            return self.scene.clearSelection()
        super().keyPressEvent(e)

    def full_screen(self):
        self.showMaximized() if self.isFullScreen() else self.showFullScreen()

    def command_menu(self):
        commands = [(f"Go to {self.nav.tabText(i)}", f"Ctrl+{i + 1}", lambda i=i: self.go_tab(i))
                    for i in range(self.nav.count())]
        commands += [
            ("Search files", "Ctrl+F", self.focus_search),
            ("Switch between normal and project mode", "", self.mode.toggle),
            ("Switch light or dark theme", "", self.night.toggle),
            ("Add project folder", "", lambda: (self.mode.setChecked(True), self.choose())),
            ("Rename selected file", "F2", lambda: self.rename_one(self.selection())),
            ("Move selected files", "Ctrl+Shift+M", lambda: self.move_to(self.selection())),
            ("Undo last change", "Ctrl+Z", self.undo),
            *self.file_commands(),
            *self.extra_commands(),
            ("Commit project changes", "", lambda: gitui.show(self)),
            ("Running apps (dev server ports)", "", lambda: ports.show(self)),
            ("Turn late-night fireflies " + ("off" if Life.fireflies else "on"), "", self.toggle_fireflies),
            ("Clone from GitHub", "", lambda: gitui.ask_clone(self)),
            ("Refresh", "F5", self.refresh_now),
            ("Open terminal here", "", lambda: self.in_folder(devtools.terminal)),
            ("Open in VS Code", "", lambda: self.in_folder(devtools.vscode)),
            ("Clean up build folders", "", lambda: self.in_folder(devtools.clean_up)),
            ("Back to previous folder", "Alt+Left", self.back),
            ("Forward", "Alt+Right", self.forward),
            ("Up one folder", "Alt+Up", lambda: self.go(self.folder.parent)),
            ("Enter or leave full screen", "F11", self.full_screen),
            ("Check for updates", "", lambda: self.updates.check(manual=True)),
            ("Close the app", "Alt+F4", self.close),
        ]
        commands += [(f"Open project: {project_name(k)}", "", lambda k=k: (self.mode.setChecked(True), self.open_project(k)))
                     for k in self.saved]
        CommandMenu(self, commands)

    def build_explorer(self):
        page = QWidget()
        col = QVBoxLayout(page)
        row = QHBoxLayout()
        self.ahead = []  # folders to return to with Forward
        back = QPushButton("\u2190 Back", toolTip="Alt+Left")
        back.clicked.connect(self.back)
        forward = QPushButton("Forward \u2192", toolTip="Alt+Right")
        forward.clicked.connect(self.forward)
        self.address = QLineEdit()
        self.address.returnPressed.connect(lambda: self.go(Path(self.address.text())))
        add = QPushButton("Add this folder as project")
        add.clicked.connect(lambda: self.add_project(self.folder))
        for w in (back, forward, self.address, add):
            row.addWidget(w)
        col.addLayout(row)
        self.finder = SearchPanel(DATA / ".filemap-index.db", self.index_roots, self.show_path, self.file_menu, self.add_index_root)
        self.finder.results.hide()
        col.addWidget(self.finder)
        self.files = QFileSystemModel(self)
        self.files.setRootPath("")
        self.sizes = SizeProxy(self.files)
        self.tree = KoiTree(itemsExpandable=False, rootIsDecorated=False,
                              selectionMode=QAbstractItemView.ExtendedSelection)
        self.tree.setModel(self.sizes)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.AscendingOrder)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        for n in (1, 2, 3):
            self.tree.header().setSectionResizeMode(n, QHeaderView.Interactive)
        self.tree.setColumnWidth(3, 160)
        self.tree.activated.connect(self.activate)
        self.tree.setItemDelegateForColumn(1, Skeleton(self.tree))
        self.tree.viewport().installEventFilter(self)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(
            lambda pos: self.file_menu(self.tree_paths(self.tree), self.tree.viewport().mapToGlobal(pos)))
        self.finder.text.textChanged.connect(lambda _: self.show_file_view())
        for box in (self.finder.kind, self.finder.size, self.finder.date):
            box.currentIndexChanged.connect(lambda _: self.show_file_view())
        side = Glass()
        side.setFixedWidth(220)
        inner = QVBoxLayout(side)
        inner.addWidget(QLabel("Pinned folders", objectName="head"))
        pins = self.pins = QListWidget()
        for name in ("", "Desktop", "Documents", "Downloads", "Pictures"):
            path = Path.home() / name
            if path.is_dir():
                item = QListWidgetItem(name or "Home")
                item.setData(Qt.UserRole, path)
                pins.addItem(item)
        pins.itemClicked.connect(lambda i: self.go(i.data(Qt.UserRole)))
        inner.addWidget(pins)
        inner.addWidget(QLabel("Drives", objectName="head"))
        self.drives = QListWidget()
        self.drives.itemClicked.connect(lambda i: (self.finder.text.clear(), self.go(i.data(Qt.UserRole))))
        inner.addWidget(self.drives)
        inner.addWidget(BinButton(self))
        inner.addWidget(QLabel("Projects", objectName="head"))
        self.shortcuts.itemClicked.connect(lambda i: self.add_project(i.data(Qt.UserRole)))
        inner.addWidget(self.shortcuts)
        self.build_view_options(inner)
        body = QHBoxLayout()
        body.addWidget(side)
        body.addWidget(self.tree)
        body.addWidget(self.build_icons())
        body.addWidget(self.finder.results)
        col.addLayout(body, 1)
        self.go(Path.home())
        return page

    def go(self, folder, remember=True):
        if not folder.is_dir():
            return self.statusBar().showMessage("That folder does not exist.")
        try:
            os.scandir(folder).close()
        except OSError as e:
            return self.problems("Cannot open this folder", [(folder, e)])
        if remember and getattr(self, "folder", None) not in (None, folder):
            self.visited.append(self.folder)
            self.ahead = []
        self.folder = folder
        self.address.setText(str(folder))
        self.sizes.reset()
        self.files.index(str(folder))
        root = self.sizes.mapFromSource(self.files.index(str(folder)))
        self.tree.setRootIndex(root)
        self.icons.setRootIndex(root)

    def activate(self, index):
        path = Path(self.files.filePath(self.sizes.mapToSource(index)))
        self.show_path(path)

    def show_path(self, path):
        if path.is_dir():
            self.finder.text.clear()
            for box in (self.finder.kind, self.finder.size, self.finder.date):
                box.setCurrentIndex(0)
            self.finder.run()
            self.mode.setChecked(False)
            self.go(path)
        elif path.exists():
            self.open_file(path)
        else:
            self.statusBar().showMessage("That file is no longer there. Re-index to update the list.")

    # ---- search index

    def index_roots(self):
        """Home, project folders and folders added by hand, without repeats."""
        wanted = [Path.home(), *map(Path, self.prefs.get("index_roots", [])),
                  *(Path(k) for k in self.saved if not k.startswith(VIRTUAL))]
        roots = []
        for p in sorted({p for p in wanted if p.is_dir()}, key=lambda p: len(p.parts)):
            if not any(r == p or r in p.parents for r in roots):
                roots.append(p)
        return roots

    def add_index_root(self):
        folder = QFileDialog.getExistingDirectory(self, "Folder or drive to include in search")
        if folder:
            self.prefs.setdefault("index_roots", []).append(folder)
            self.write()
            self.finder.reindex()

    def focus_search(self):
        self.mode.setChecked(False)
        self.finder.text.setFocus()

    # ---- right-click menu and file actions

    def tree_paths(self, tree):
        model = tree.model()
        paths = []
        for index in dict.fromkeys(i.siblingAtColumn(0) for i in tree.selectionModel().selectedIndexes()):
            if model is self.sizes:
                index = self.sizes.mapToSource(index)
                paths.append(Path(self.files.filePath(index)))
            else:
                paths.append(Path(model.filePath(index)))
        return paths

    def selection(self):
        """The files the person has picked on whichever screen is showing."""
        if self.stack.currentIndex() == 0:
            return self.finder.selected() if self.finder.active() else self.tree_paths(self.tree)
        if self.tabs.currentWidget() is self.view:
            return [b.path for b in self.scene.selectedItems() if b.path.exists()]
        for tree, _ in self.panes:
            if tree.hasFocus():
                return self.tree_paths(tree)
        if self.overview.isVisible():
            item = self.overview.currentItem()
            data = item.data(0, Qt.UserRole) if item else None
            return [data[1]] if data and data[1] else []
        return []

    def build_menu(self, paths):
        menu, first = QMenu(self), paths[0]
        one = len(paths) == 1
        for name in self.prefs.get("menu", MENU_DEFAULT):
            if name == "Open" and one:
                menu.addAction(name, lambda: self.show_path(first))
            elif name == "Open containing folder" and one:
                menu.addAction(name, lambda: self.show_path(first.parent))
            elif name == "Add to project":
                sub = menu.addMenu(name)
                for key in self.saved:
                    sub.addAction(project_name(key), lambda k=key: self.add_to_project(k, paths))
                sub.addSeparator()
                sub.addAction("New project...", lambda: self.new_project(paths))
                if one and first.is_dir():
                    sub.addAction("Make this folder its own project", lambda: self.add_project(first))
            elif name == "Move to...":
                menu.addAction(name + "\tCtrl+Shift+M", lambda: self.move_to(paths))
            elif name == "Rename..." and one:
                menu.addAction(name + "\tF2", lambda: self.rename_one(paths))
            elif name == "Bulk rename...":
                menu.addAction(name, lambda: self.bulk_dialog(paths))
            elif name == "Copy path":
                menu.addAction(name, lambda: QApplication.clipboard().setText("\n".join(map(str, paths))))
            elif name == "Who is locking this?" and one and first.is_file():
                menu.addAction(name, lambda: self.who_locks(first))
        extra = self.saved.get(self.key, {}).get("extra", []) if self.stack.currentIndex() else []
        if any(str(p) in extra for p in paths):
            menu.addAction("Remove from this project", lambda: self.remove_from_project(self.key, paths))
        menu.addSeparator()
        if len(paths) == 1 and paths[0].is_file():
            menu.addAction("Explain this file", lambda: ai.explain(self, paths[0]))
        menu.addAction("Customise menu...", self.customise_menu)
        return menu

    def file_menu(self, paths, pos):
        if paths:
            menu = self.build_menu(paths)
        elif self.current_folder():
            menu = QMenu(self)
        else:
            return
        self.add_file_actions(menu, paths)
        if self.stack.currentIndex() and all(p in self.boxes for p in paths):
            self.add_line_actions(menu, paths)
        if len(paths) == 1 and paths[0].is_file() and not history.has_git(paths[0]):
            menu.addAction("Earlier versions...", lambda: self.show_versions(paths[0]))
        folder = (paths[0] if paths[0].is_dir() else paths[0].parent) if paths else self.current_folder()
        self.add_explorer_actions(menu, paths)
        menu.addAction("Open terminal here", lambda: devtools.terminal(self, folder))
        menu.addAction("Open in VS Code", lambda: devtools.vscode(self, folder))
        menu.exec(pos)

    # ---- lines the person draws or brings back

    def add_line_actions(self, menu, paths):
        if len(paths) == 2:
            for a, b in (paths, paths[::-1]):
                if (a, b) not in self.links:
                    menu.addAction(f"Draw line {a.name} \u2192 {b.name}".replace("&", "&&"),
                                   lambda a=a, b=b: self.add_line(a, b))
        if len(paths) == 1:
            path = str(paths[0])
            count = sum(path in pair for pair in self.data()["removed"])
            if count:
                menu.addAction(f"Show hidden lines ({count})", lambda: self.show_hidden(path))

    def add_line(self, a, b):
        d, pair = self.data(), [str(a), str(b)]
        d["removed"] = [x for x in d["removed"] if x != pair]
        d["rejected"] = [x for x in d["rejected"] if x not in (pair, pair[::-1])]
        if pair not in d["links"]:
            d["links"].append(pair)
        self.changed()

    def show_hidden(self, path):
        d = self.data()
        d["removed"] = [x for x in d["removed"] if path not in x]
        self.stamp = None
        self.changed()

    # ---- version snapshots, running apps and the pond's reactions

    def keep_versions(self):
        """Copy changed files of projects without Git, on a background thread."""
        if self.keeping:
            return
        self.keeping = True
        keys = [(k, list(d.get("extra", []))) for k, d in self.saved.items()]
        store = self.versions

        def work():
            for key, extra in keys:
                found = [] if key.startswith(VIRTUAL) or history.has_git(key) else scan(key)
                for f in found + backend.collect(extra):
                    if not history.has_git(f):
                        history.keep(store, f)

        def done(result):
            self.keeping = False
            if isinstance(result, Exception):
                self.statusBar().showMessage(f"Could not keep file versions: {result}")

        in_background(self, work, done)

    def show_versions(self, path):
        history.keep(self.versions, path)
        found = history.versions(self.versions, path)
        if not found:
            return self.statusBar().showMessage("No copies of this file: it is too large or not a text document.")
        box = QDialog(self)
        box.setWindowTitle(f"Earlier versions of {path.name}")
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.resize(900, 520)
        col, row = QVBoxLayout(box), QSplitter()
        times, view = QListWidget(), QPlainTextEdit(readOnly=True)
        for stamp, copy in found:
            item = QListWidgetItem(history.when(stamp), times)
            item.setData(Qt.UserRole, copy)

        def preview(item, _=None):
            if item:
                copy = item.data(Qt.UserRole)
                text = backend.read_text(copy) if copy.suffix.lower() == ".docx" else \
                    copy.read_bytes()[:100_000].decode("utf-8", "replace")
                view.setPlainText(text)

        def put_back():
            item = times.currentItem()
            try:
                history.restore(self.versions, path, item.data(Qt.UserRole))
            except OSError as e:
                return QMessageBox.warning(box, "Could not restore", str(e))
            box.accept()
            self.statusBar().showMessage(f"Restored {path.name}. The version you replaced was saved too.")

        times.currentItemChanged.connect(preview)
        times.setCurrentRow(0)
        row.addWidget(times)
        row.addWidget(view)
        row.setSizes([260, 640])
        restore = QPushButton("Restore this version")
        restore.clicked.connect(put_back)
        col.addWidget(row, 1)
        col.addWidget(restore)
        box.show()

    def sync_activity(self):
        """Keep Pond Calendar's data current, on a background thread."""
        self.widget_switch.setChecked(pond_widget.enabled())  # it can be turned off from the widget itself
        if self.syncing:
            return
        self.syncing = True
        folders = [k for k in self.saved if not k.startswith(VIRTUAL)]

        def done(result):
            self.syncing = False
            if isinstance(result, Exception):
                self.statusBar().showMessage(f"Could not update the calendar: {result}")

        in_background(self, lambda: activity.sync(folders, DATA), done)

    def open_calendar(self):
        """Go to the Calendar tab. The tabs live in project mode, so switch to it first."""
        self.mode.setChecked(True)
        self.nav.setCurrentIndex(self.tabs.indexOf(self.calendar_page))

    def fill_calendar(self):
        """Build the calendar the first time its tab is opened."""
        if not self.calendar_page.widget():
            holder = QWidget()
            QVBoxLayout(holder).addWidget(pond_widget.Pond(holder))
            self.calendar_page.setWidget(holder)
            holder.setAutoFillBackground(False)

    def set_widget(self, on):
        """Turn the desktop widget, and its start with Windows, on or off."""
        try:
            pond_widget.apply(on, self.dark)
        except OSError as e:
            return self.statusBar().showMessage(f"Could not change the widget: {e}")
        self.statusBar().showMessage("The widget is on and starts with Windows." if on else "The widget is off.")

    def cheer(self, event):
        for view in (self.view, self.tree):
            view.shoal.react(event)

    def toggle_fireflies(self):
        Life.fireflies = self.prefs["fireflies"] = not Life.fireflies
        self.write()

    def missing_menu(self, path, pos):
        menu = QMenu(self)
        locate, forget = menu.addAction("Locate missing file..."), menu.addAction("Forget this file")
        picked = menu.exec(pos)
        if picked == locate:
            self.relocate(path)
        elif picked == forget:
            self.forget(path)

    def forget(self, path):
        d, p, key = self.data(), str(path), self.key
        before = copy.deepcopy(d)
        for name in ("status", "notes", "pos"):
            d[name].pop(p, None)
        for name in ("links", "removed", "rejected", "labels"):
            d[name] = [x for x in d[name] if p not in x[:2]]
        d["extra"] = [x for x in d["extra"] if x != p]
        self.boxes.pop(path, None)
        self.changed()
        self.undo_project(f"Forgot {path.name}", key, before, lambda: self.forget(path))

    def customise_menu(self):
        editor = MenuEditor(self, self.prefs.get("menu", MENU_DEFAULT))
        if editor.exec():
            self.prefs["menu"] = editor.chosen()
            self.write()

    def move_to(self, paths):
        if not paths:
            return self.statusBar().showMessage("Select a file first.")
        dialog = MoveDialog(self, paths, self.prefs.get("recent", []), paths[0].parent)
        if dialog.exec() and dialog.folder():
            self.perform_move(paths, self.destination(dialog.folder(), paths))

    def destination(self, text, paths):
        """A typed folder. A relative one starts where the files are, not where the app was started."""
        return Path(os.path.normpath(paths[0].parent / Path(text).expanduser()))

    def perform_move(self, paths, folder, then=None):
        if folder.is_dir():
            recent = [str(folder)] + [r for r in self.prefs.get("recent", []) if r != str(folder)]
            self.prefs["recent"] = recent[:8]
        self.transfer(paths, folder, True, then=then)  # background thread, with undo

    def rename_one(self, paths):
        if len(paths) != 1 or not paths[0].exists():
            return self.statusBar().showMessage("Select one file to rename.")
        old = paths[0]
        name = old.name
        while True:  # a refused name comes back to be corrected
            stem = len(name) if old.is_dir() else len(Path(name).stem)
            QTimer.singleShot(0, lambda n=stem: self.select_in_dialog(n))  # runs once the box is open
            name, ok = QInputDialog.getText(self, "Rename", "New name", text=name)
            name = name.strip()
            if not ok or not name or name == old.name:
                return
            new = old.with_name(name)
            if backend.BAD_NAME.search(name) or not name.strip("."):
                self.problems("Not renamed", [(old, f"Windows does not allow the name {name}")])
            elif new.exists() and os.path.normcase(new) != os.path.normcase(old):
                self.problems("Not renamed", [(old, f"the name {name} is already taken")])
            elif old.is_dir() or new.suffix.lower() == old.suffix.lower() or QMessageBox.question(
                    self, "Change the extension?", f"The file may stop opening if {old.suffix or 'no extension'} "
                    f"becomes {new.suffix or 'no extension'}. Rename it?",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes:
                return self.apply_names([(old, new)])

    def select_in_dialog(self, length):
        box = QApplication.activeModalWidget()
        edit = box.findChild(QLineEdit) if box else None
        if edit:
            edit.setSelection(0, length)

    def bulk_dialog(self, paths):
        dialog = QDialog(self)
        dialog.setWindowTitle("Bulk rename")
        dialog.resize(560, 460)
        files = list(paths)

        def apply(pairs):
            self.apply_names(pairs)
            dialog.accept()

        QVBoxLayout(dialog).addWidget(RenamePanel(lambda: files, apply, self.undo_rename, lambda p: p.name))
        dialog.exec()

    def apply_names(self, pairs, remember=True):
        if self.in_use([p for pair in pairs for p in pair]):
            return []
        self.save()
        done, errors = backend.apply_rename(pairs)
        if done and remember:
            self.history.append(done)
            if self.redoing != "rename":
                self.redos.clear()
            self.redoing = None
        for old, new in done:  # shortcut: walks a renamed folder on the screen thread; move to a job if it lags
            history.moved(self.versions, old, new)
        self.paths_changed(done)
        if done and remember:
            Toast(self, f"Renamed {len(done)} file(s)", self.undo)
        if errors:
            self.problems("Could not rename everything", errors)
        return done

    def undo(self):
        if self.jobs:
            return self.statusBar().showMessage("Wait for the current file job to finish, then undo.")
        if not self.history:
            return self.statusBar().showMessage("Nothing to undo.")
        last = self.history[-1]
        if callable(last):  # delete, paste, new item: these know how to reverse themselves
            return last()
        self.undo_names(self.history.pop())

    def undo_rename(self):
        """The Bulk Rename button: the latest rename, even if other things happened since."""
        if self.jobs:
            return self.statusBar().showMessage("Wait for the current file job to finish, then undo.")
        for i in reversed(range(len(self.history))):
            if not callable(self.history[i]):
                return self.undo_names(self.history.pop(i))
        self.statusBar().showMessage("No rename to undo.")

    def redo(self):
        if self.jobs:
            return self.statusBar().showMessage("Wait for the current file job to finish, then redo.")
        if not self.redos:
            return self.statusBar().showMessage("Nothing to redo.")
        self.redoing, again = self.redos.pop()
        again()

    def undo_names(self, pairs):
        done = self.apply_names([(b, a) for a, b in pairs], remember=False)
        left = [(a, b) for a, b in pairs if (b, a) not in done]
        if left and not self.undo_blocked():
            self.history.append(left)
        if done and not left:
            self.redos.append(("rename", lambda: self.apply_names(pairs)))
            self.notice(f"Undid: renamed {len(pairs)} item(s)", self.redo)

    def paths_changed(self, pairs):
        """After a move or rename: carry notes, lines, projects, open tabs and the search index along."""
        if not pairs:
            return
        holder = {"key": {"extra": [self.key or ""], "virtual": True}}
        tabs = [{"extra": [self.open_tabs.tabData(i)], "virtual": True} for i in range(self.open_tabs.count())]
        for old, new in pairs:
            backend.remap(self.saved, old, new)
            backend.remap(holder, old, new)
            backend.remap(dict(enumerate(tabs)), old, new)
            self.finder.index.moved(old, new)
        follow = [{"extra": [str(p)], "virtual": True} for p in (self.folder, *self.visited, *self.ahead)]
        for old, new in pairs:
            backend.remap(dict(enumerate(follow)), old, new)
        folder, *past = [Path(d["extra"][0]) for d in follow]
        self.visited, self.ahead = past[:len(self.visited)], past[len(self.visited):]
        if folder != self.folder:
            self.go(folder, remember=False)
        for i, tab in enumerate(tabs):
            key = tab["extra"][0]
            self.open_tabs.setTabData(i, key)
            self.open_tabs.setTabText(i, project_name(key))
        if self.key:
            self.key = holder["key"]["extra"][0]
            self.root = self.root_of(self.key)
        self.boxes, self.stamp = {}, None
        self.write()
        self.refresh(force=True)
        self.list_projects()
        self.finder.run()

    def report(self, path, error):
        """Explain a failed change, naming the app that holds the file when Windows can."""
        self.problems("Could not change this item", [(path, error)])

    def who_locks(self, path):
        holders = backend.lockers(path)
        if holders is None:
            text = "Could not ask Windows about this file." if sys.platform == "win32" else "This works on Windows only."
        elif not holders:
            text = "Windows reports no app holding this file. Some services and drivers do not show up."
        else:
            text = "Open in:\n" + "\n".join(f"{name}  (process {pid})" for name, pid in holders)
        QMessageBox.information(self, path.name, text)

    def refresh_now(self):
        """Re-read what is on screen, and re-index only the open folder, which is far quicker than everything."""
        self.sizes.reset()  # count folder sizes again
        self.tree.viewport().update()
        in_project = bool(self.stack.currentIndex())
        folder = self.key if in_project else self.current_folder()
        if in_project:
            self.files_changed()
            self.list_projects()
            self.deck.info.clear()
            self.deck.stage.update()
        if not (folder and os.path.isdir(folder)) or Path(folder) in (Path.home(), *Path.home().parents):
            return self.finder.reindex()
        self.statusBar().showMessage("Refreshing...")

        def done(result):
            failed = isinstance(result, Exception)
            self.statusBar().showMessage(f"Refresh failed: {result}" if failed else "Refreshed.")
            self.finder.run()

        in_background(self, lambda: build_index(self.finder.database, [Path(folder)], self.finder.stop), done)

    def in_folder(self, action):
        """Run a folder action on the open project, or on the folder being browsed."""
        folder = self.key if self.stack.currentIndex() else self.current_folder()
        if not (folder and os.path.isdir(folder)):
            return self.statusBar().showMessage("Open a folder first.")
        action(self, folder)

    def add_project(self, folder):
        self.mode.setChecked(True)
        self.open_project(str(folder))

    def new_project(self, paths):
        name, ok = QInputDialog.getText(self, "New project", "Project name")
        name = name.strip()
        if not ok or not name:
            return
        key = VIRTUAL + name
        if key in self.saved:
            return self.statusBar().showMessage("A project with that name already exists.")
        self.save()
        self.saved[key] = {"virtual": True, "extra": []}
        self.add_to_project(key, paths)
        if not paths:
            self.mode.setChecked(True)
            self.open_project(key)

    def add_to_project(self, key, paths):
        """Only records membership. Nothing on disk is moved or changed."""
        self.save()
        extra = self.saved[key].setdefault("extra", [])
        extra += [str(p) for p in paths if str(p) not in extra]
        self.write()
        if key == self.key:
            self.root = self.root_of(key)
            self.refresh(force=True)
        self.list_projects()
        if paths:
            self.statusBar().showMessage(f"Added {len(paths)} item(s) to {project_name(key)}")

    def remove_from_project(self, key, paths):
        self.save()
        gone = {str(p) for p in paths}
        d = self.saved[key]
        before = copy.deepcopy(d)
        d["extra"] = [p for p in d.get("extra", []) if p not in gone]
        for name in ("status", "notes", "pos"):
            for p in gone & set(d.get(name, {})):
                del d[name][p]
        for name in ("links", "labels"):
            d[name] = [x for x in d.get(name, []) if not gone & set(x[:2])]
        self.boxes = {}
        self.write()
        if key == self.key:
            self.root = self.root_of(key)
            self.refresh(force=True)
        self.list_projects()
        self.undo_project(f"Removed {len(paths)} item(s) from {project_name(key)}", key, before,
                          lambda: self.remove_from_project(key, paths))

    def undo_project(self, message, key, before, again):
        """Offer to put a project's saved data back as it was."""
        def undo(finish):
            self.saved[key] = before
            if key == self.key:
                self.boxes, self.stamp, self.root = {}, None, self.root_of(key)
            self.write()
            if key == self.key:
                self.refresh(force=True)
            self.list_projects()
            finish(True)

        self.undoable(message, undo, again)

    def root_of(self, key):
        if not key.startswith(VIRTUAL):
            return Path(key)
        extra = self.saved.get(key, {}).get("extra", [])
        try:
            common = Path(os.path.commonpath(extra))
            return common if common.is_dir() else common.parent
        except ValueError:  # empty, or files on different drives
            return Path.home()

    def rel(self, f):
        try:
            return f.relative_to(self.root).as_posix()
        except (ValueError, TypeError):
            return str(f)

    def project_files(self, key):
        d = self.saved.get(key, {})
        found = [] if key.startswith(VIRTUAL) else scan(key)
        return list(dict.fromkeys(found + backend.collect(d.get("extra", []))))

    def switch_tab(self, i):
        key = self.open_tabs.tabData(i)
        if key and key != self.key:
            self.open_project(key)

    def close_tab(self, i):
        self.save()
        self.open_tabs.removeTab(i)
        if not self.open_tabs.count():
            self.clear_project()

    def clear_project(self):
        self.root, self.key, self.boxes, self.links, self.stamp = None, None, {}, set(), None
        self.scene.clear()
        for w in (self.list, self.folders, *self.board.values()):
            w.clear()
        self.renamer.show_plan()
        self.details.hide()

    def current_project(self):
        """The card on screen in the card view, otherwise the open project."""
        if self.tabs.currentIndex() == 1 and self.project_views.currentIndex() == 0:
            return self.deck.key()
        return self.key

    def remove_project(self, key=None):
        key = key or self.current_project()
        if not key:
            return self.statusBar().showMessage("Open a project or pick its card first.")
        for i in range(self.open_tabs.count()):
            if self.open_tabs.tabData(i) == key:
                self.close_tab(i)
                break
        self.save()
        data = self.saved.pop(key, None)
        self.write()
        self.list_projects()

        if data is not None:
            self.undo_project(f"Removed {project_name(key)}. Files on disk are untouched.", key, data,
                              lambda: self.remove_project(key))

    def set_project_status(self, key, value):
        self.saved[key]["project_status"] = value
        self.write()
        self.list_projects(overview=False)
        self.deck.stage.update()

    def fill_overview(self):
        open_keys = {self.overview.topLevelItem(i).data(0, Qt.UserRole)[0]
                     for i in range(self.overview.topLevelItemCount()) if self.overview.topLevelItem(i).isExpanded()}
        self.overview.clear()
        self.deck.load()
        for key, d in self.saved.items():
            top = QTreeWidgetItem([project_name(key)])
            top.setData(0, Qt.UserRole, (key, None))
            top.setToolTip(0, "Hand-picked files" if key.startswith(VIRTUAL) else key)
            top.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            self.overview.addTopLevelItem(top)
            combo = QComboBox()
            combo.setStyleSheet("padding:1px 8px; border-radius:8px;")
            combo.addItems(["No status", *STATUS])
            combo.setCurrentText(d.get("project_status", "No status"))
            combo.currentTextChanged.connect(lambda v, k=key: self.set_project_status(k, v))
            self.overview.setItemWidget(top, 1, combo)
            if key in open_keys:
                top.setExpanded(True)

    def fill_project(self, top):
        """Files are read only when a project is opened up, so many projects stay quick."""
        key, path = top.data(0, Qt.UserRole)
        if path or top.childCount():
            return
        d = self.saved.get(key, {})
        for f in self.project_files(key):
            note = d.get("notes", {}).get(str(f), "").strip().split("\n")[0]
            state = d.get("status", {}).get(str(f), "")
            try:
                name = f.relative_to(self.root_of(key)).as_posix()
            except ValueError:
                name = str(f)
            child = QTreeWidgetItem([name, state if state in STATUS else "", note])
            child.setData(0, Qt.UserRole, (key, f))
            child.setToolTip(0, str(f))
            top.addChild(child)

    def open_row(self, item, column):
        key, path = item.data(0, Qt.UserRole)
        if path:
            self.open_file(path)
        else:
            self.open_project(key)
            self.nav.setCurrentIndex(0)

    def overview_menu(self, pos):
        item = self.overview.itemAt(pos)
        if not item:
            return
        key, path = item.data(0, Qt.UserRole)
        where = self.overview.viewport().mapToGlobal(pos)
        if path:
            return self.file_menu([path], where)
        menu = QMenu(self)
        menu.addAction("Open map", lambda: self.open_row(item, 0))
        menu.addAction("Remove project", lambda: self.remove_project(key))
        if os.path.isdir(key):
            menu.addAction("Open terminal here", lambda: devtools.terminal(self, key))
            menu.addAction("Open in VS Code", lambda: devtools.vscode(self, key))
        menu.exec(where)

    def list_projects(self, overview=True):
        Life.blooms = sum(list(d.get("status", {}).values()).count("Done") + (d.get("project_status") == "Done")
                          for d in self.saved.values())
        item = self.projects.currentItem()
        chosen = item.data(Qt.UserRole) if item else None
        self.projects.clear()
        for key, d in self.saved.items():
            if key.startswith(VIRTUAL) or Path(key).is_dir():
                states = [v for v in d.get("status", {}).values() if v in STATUS]
                state = d.get("project_status") if d.get("project_status") in STATUS else \
                    next((n for n in ("Doing", "To do", "Done") if n in states), None)
                item = QListWidgetItem(project_name(key) + (f"  ·  {state}" if state else ""))
                if state:
                    dot = QPixmap(12, 12)
                    dot.fill(QColor(STATUS[state]))
                    item.setIcon(QIcon(dot))
                item.setData(Qt.UserRole, key)
                item.setToolTip(key)
                self.projects.addItem(item)
                if key == (self.key or chosen):  # rebuilding must not lose the selection
                    self.projects.setCurrentItem(item)
        self.shortcuts.clear()
        for i in range(self.projects.count()):
            self.shortcuts.addItem(self.projects.item(i).clone())
        if overview:
            self.fill_overview()

    def paintEvent(self, e):
        super().paintEvent(e)
        picture = self.view.picture
        if picture and not picture.isNull():
            s = cover(self, picture)
            QPainter(self).drawPixmap((self.width() - s.width()) // 2, (self.height() - s.height()) // 2, s)

    def apply_theme(self):
        pixel.use(self.dark)
        self.colors, sheet = theme(self.dark)
        self.setStyleSheet(sheet)
        self.view.color = QColor(self.colors["bg"])
        picture = QPixmap(str(HERE / ("pond-dark.png" if self.dark else "pond-light.png")))
        self.view.picture = make_pond(self.dark) if picture.isNull() else picture
        small = self.view.picture.scaledToWidth(110, Qt.SmoothTransformation)
        self.blurred = small.scaledToWidth(440, Qt.SmoothTransformation)
        self.view.viewport().update()
        self.update()

    def data(self):
        d = self.saved.setdefault(self.key, {})
        for key, empty in (("links", []), ("pos", {}), ("status", {}), ("notes", {}), ("removed", []), ("rejected", []), ("labels", []), ("extra", [])):
            d.setdefault(key, empty)
        return d

    def save(self):
        if self.key:
            self.data()["pos"].update({str(p): [b.x(), b.y()] for p, b in self.boxes.items()})
        self.write()

    def sync_edits(self):
        """Keep line edits in step with the project's .athenaeum.json."""
        if not self.key or self.key.startswith(VIRTUAL) or self.key not in self.saved:
            return
        try:
            if not backend.sync_shared(self.key, self.data()):
                self.statusBar().showMessage(f"{backend.SHARED} is not valid JSON, so it was left as it is.")
        except OSError as e:
            self.statusBar().showMessage(f"Could not save {backend.SHARED}: {e}")

    def write(self):
        self.sync_edits()
        self.prefs["dark"] = self.dark
        try:
            self.store.save()
        except backend.sqlite3.Error as e:
            self.statusBar().showMessage(f"Could not save: {e}")

    def choose(self):
        folder = QFileDialog.getExistingDirectory(self, "Open project folder")
        if folder:
            self.open_project(folder)

    def open_project(self, key):
        if not (key in self.saved if key.startswith(VIRTUAL) else Path(key).is_dir()):
            return self.statusBar().showMessage("That project folder no longer exists.")
        self.save()
        self.key, self.boxes, self.stamp = key, {}, None
        self.root = self.root_of(key)
        self.data()
        if not key.startswith(VIRTUAL):
            activity.record("open", key)
        tabs = self.open_tabs
        i = next((i for i in range(tabs.count()) if tabs.tabData(i) == key), None)
        tabs.blockSignals(True)
        if i is None:
            i = tabs.addTab(project_name(key))
            tabs.setTabData(i, key)
            tabs.setTabToolTip(i, key)
        tabs.setCurrentIndex(i)
        tabs.blockSignals(False)
        self.scene.clear()
        for tree, model in self.panes:
            tree.setRootIndex(model.index(str(self.root)))
        self.refresh()
        self.save()
        self.list_projects()
        self.fit()
        for box in self.boxes.values():  # entrance; positions stay put so nothing wrong gets saved
            animate(box, b"scale", 0.5, 1.0, 450)
            animate(box, b"opacity", 0.0, 1.0, 450)

    def refresh(self, force=False):
        if not self.key or QApplication.mouseButtons() != Qt.NoButton:
            return
        files, stamp = self.snapshot(self.key, self.remembered())
        if stamp == self.stamp and not force:
            return
        self.save()
        self.stamp = stamp
        selected = {b.path for b in self.scene.selectedItems()}
        self.scene.blockSignals(True)
        self.scene.clear()
        self.list.clear()
        self.boxes = {}
        manual = {(Path(a), Path(b)) for a, b in self.data()["links"]}
        pairs = lambda key: {(Path(x[0]), Path(x[1])) for x in self.data()[key]}
        done = self.analysed.get(self.key)
        if not done or done[0] != stamp:
            self.analyse(stamp, files, manual, pairs("removed"), pairs("rejected"))
        _, found, similar = done or (None, set(), {})  # old lines stay up while new ones are worked out
        self.links = (found - pairs("removed")) | manual
        skip = self.links | pairs("rejected") | pairs("removed")
        taken = {frozenset(p) for p in skip}
        guesses = {p: why for p, why in similar.items() if frozenset(p) not in taken}
        taken |= {frozenset(p) for p in guesses}
        for pair, why in self.ai.get(self.key, {}).items():
            if frozenset(pair) not in taken:
                guesses[pair] = why
        missing = {p for p in self.remembered() if not p.exists()}
        labels = {(Path(a), Path(b)): text for a, b, text in self.data()["labels"]}
        spots = folder_layout(files)
        saved_pos = self.data()["pos"]
        used = [saved_pos[str(f)] for f in files if str(f) in saved_pos]
        free = lambda p: all(abs(p[0] - x) > 200 or abs(p[1] - y) > 90 for x, y in used)
        for f in files:
            if str(f) not in saved_pos:  # a newcomer must not land on a box already placed
                x, y = spots[f]
                while not free((x, y)):
                    y += 100
                spots[f] = [x, y]
                used.append(spots[f])
            box = self.boxes[f] = Box(f, self)
            box.setPos(*saved_pos.get(str(f), spots[f]))
            self.scene.addItem(box)
            box.setSelected(f in selected)
            item = QListWidgetItem(self.rel(f))
            item.setData(Qt.UserRole, f)
            dot = QPixmap(12, 12)
            dot.fill(QColor.fromHsv(sum(map(ord, f.suffix)) * 47 % 360, 150, 190))
            item.setIcon(QIcon(dot))
            self.list.addItem(item)
        for i, f in enumerate(sorted(missing)):
            box = self.boxes[f] = Box(f, self)
            box.setPos(*self.data()["pos"].get(str(f), (i * 220, -320)))
            box.setToolTip(f"Missing: {f}\nRight-click to locate it")
            self.scene.addItem(box)
        folders = {}
        for f in files:
            folders.setdefault(f.parent, []).append(self.boxes[f])
        for folder, boxes in folders.items():
            self.scene.addItem(Frame(self.rel(folder) if folder != self.root else folder.name, boxes,
                                     self.colors["text"]))
        for a, b in self.links | set(guesses):
            if a in self.boxes and b in self.boxes:
                self.scene.addItem(Line(self.boxes[a], self.boxes[b], (a, b) in manual, self,
                                        labels.get((a, b)), guesses.get((a, b))))
        self.scene.blockSignals(False)
        self.roam()
        self.folders.clear()
        self.folders.addItems(sorted({self.rel(f.parent) + "/" for f in files
                                      if f.parent != self.root and self.root in f.parents}))
        for w in (self.folders, self.folders_head):
            w.setVisible(self.folders.count() > 0)
        self.fill_board()
        self.renamer.show_plan()
        self.filter(self.search.text())
        self.show_details()
        note = f" (showing the first {LIMIT})" if len(files) >= LIMIT else ""
        if self.key in self.analysing:
            note += ", finding connections..."
        self.statusBar().showMessage(f"{len(files)} files, {len(self.links)} connections{note}")

    def analyse(self, stamp, files, manual, removed, rejected):
        """Read the files and find links on a background thread, then redraw."""
        key, root = self.key, self.root
        if key in self.analysing:
            return
        self.analysing.add(key)

        def work():
            found = find_links(root, files) | backend.find_mentions(files)
            known = (found - removed) | manual | removed | rejected
            return found, backend.find_guesses(files, known)

        def finished(result):
            self.analysing.discard(key)
            failed = isinstance(result, Exception)
            self.analysed[key] = (stamp, *((set(), {}) if failed else result))
            if key == self.key:
                self.stamp = None  # if refresh has to skip now, the timer redraws later
                self.refresh(force=True)
                if failed:
                    self.statusBar().showMessage(f"Could not find connections: {result}")

        in_background(self, work, finished)

    def snapshot(self, key, remembered):
        files, stamp = self.project_files(key), []
        for f in files:
            try:
                stamp.append((f, f.stat().st_mtime))
            except OSError:
                continue
        if not key.startswith(VIRTUAL):  # redraw when a pull or an editor changes the shared edits
            try:
                stamp.append((Path(key, backend.SHARED), Path(key, backend.SHARED).stat().st_mtime))
            except OSError:
                pass
        return files, stamp + [(p, p.exists()) for p in remembered]

    def watch(self):
        """Every few seconds: rebuild the map only if something on disk really changed."""
        if self.checking or not self.key or not self.stack.currentIndex():
            return
        self.checking = True
        key, remembered = self.key, self.remembered()

        def checked(result):
            self.checking = False
            if not isinstance(result, Exception) and key == self.key and result[1] != self.stamp:
                self.refresh()

        in_background(self, lambda: self.snapshot(key, remembered), checked)

    def changed(self):
        self.save()
        self.refresh(force=True)

    def remembered(self):
        """Paths the person has attached something to; flagged on the map if they vanish."""
        d = self.data()
        paths = {x for pair in d["links"] for x in pair} | set(d["extra"])
        paths |= {p for p, note in d["notes"].items() if note.strip()}
        paths |= {p for p, state in d["status"].items() if state in STATUS}
        return sorted(map(Path, paths))

    def relocate(self, old):
        new = QFileDialog.getOpenFileName(self, f"Where is {old.name} now?", str(self.root))[0]
        if new:
            self.replace_path(old, Path(new))

    def replace_path(self, old, new):
        self.save()
        self.boxes.pop(old, None)
        backend.remap({self.key: self.data()}, old, new)
        if not self.key.startswith(VIRTUAL) and Path(self.key) not in new.parents and str(new) not in self.data()["extra"]:
            self.data()["extra"].append(str(new))  # outside the folder, so list it by hand
        self.root = self.root_of(self.key)
        self.refresh(force=True)

    def suggest(self):
        if not self.key or self.thinking:
            return
        self.thinking = True
        key, files, known = self.key, [f for f in self.boxes if f.exists()], set(self.links)
        self.statusBar().showMessage("Asking the local model. Files stay on this computer...")
        notice = Busy(self, "Local AI is looking for links...")

        def finished(result):
            self.thinking = False
            notice.finish()
            QApplication.alert(self)  # flashes the taskbar if you are in another app
            if isinstance(result, OSError):
                return QMessageBox.information(
                    self, "Local AI", f"No suggestions: {result}\n\nInstall Ollama from ollama.com, then run:\n"
                    "ollama pull nomic-embed-text")
            if isinstance(result, Exception):
                return self.statusBar().showMessage(f"Suggestions failed: {result}")
            self.ai[key] = result
            if key == self.key:
                self.refresh(force=True)
            self.statusBar().showMessage(f"{len(result)} suggestion(s), shown as dotted lines to accept or reject.")

        in_background(self, lambda: suggest_links(files, known), finished)

    def arrange(self):
        if self.key:
            self.save()
            key, before = self.key, dict(self.data()["pos"])
            self.data()["pos"].clear()
            self.boxes = {}
            self.refresh(force=True)
            self.fit()

            def undo(finish):
                if key in self.saved:
                    self.saved[key]["pos"] = before
                    if key == self.key:
                        self.boxes, self.stamp = {}, None
                        self.refresh(force=True)
                    self.write()
                finish(True)

            self.undoable("Rearranged the map", undo, self.arrange)

    def fit(self):
        area = self.scene.itemsBoundingRect().adjusted(-40, -80, 40, 30)
        self.scene.setSceneRect(area)
        self.view.resetTransform()
        self.view.fitInView(area, Qt.KeepAspectRatio)
        if self.view.transform().m11() > 1:
            self.view.resetTransform()
        self.roam()
        self.view.centerOn(area.center())

    def roam(self):
        """Leave a screen's width of water around the map, so it can always be dragged."""
        shown = self.view.mapToScene(self.view.viewport().rect()).boundingRect()
        middle = shown.center()
        w, h = shown.width(), shown.height()
        self.view.setSceneRect(self.scene.itemsBoundingRect().adjusted(-w, -h, w, h))
        self.view.centerOn(middle)

    def transition(self, change, area=None, shift=0):
        """Run change() and animate from how the area looked before to how it looks after."""
        running = self.ghost if self.ghost and isValid(self.ghost) else None
        area = area or self.rect()
        animate_it = self.isVisible() and self.motion
        old = self.grab(area) if animate_it else None
        if running:
            running.stop()
        if not animate_it:
            return change()
        change()
        self.ghost = Slide(self, area, old, self.grab(area), shift)

    def show_tab(self, i):
        if self.tabs.widget(i) is self.calendar_page:
            self.fill_calendar()
        if i != self.tabs.currentIndex():
            area = QRect(self.tabs.mapTo(self, QPoint()), self.tabs.size())
            self.transition(lambda: self.tabs.setCurrentIndex(i), area, 40 if i > self.tabs.currentIndex() else -40)

    def set_mode(self, on):
        def change():
            self.stack.setCurrentIndex(int(on))
            for action in self.project_only:
                action.setVisible(on)
            self.calendar_action.setVisible(not on)
            if on:
                self.refresh()
        self.transition(change, shift=60 if on else -60)
        self.statusBar().showMessage("Add a project to see how its files connect." if on
                                     else "Double-click to open. Right-click a folder to add it as a project.")

    def set_theme(self, on):
        def change():
            self.dark = on
            pond_widget.settings().setValue("dark", on)  # the desktop widget follows
            self.apply_theme()
            self.save()
            self.refresh(force=True)
        self.transition(change)

    def filter(self, text):
        for i in range(self.list.count()):
            item = self.list.item(i)
            f = item.data(Qt.UserRole)
            ext = f.suffix.lower()
            config = CONFIG
            kind = {None: True, "Code": ext in CODE - config - {".md"}, "Config": ext in config,
                    "Notes": ext in {".md", ".txt"}, "Assets": ext not in CODE | {".txt"}}[self.kind]
            hit = kind and text.lower() in self.rel(f).lower()
            item.setHidden(not hit)
            self.boxes[item.data(Qt.UserRole)].setOpacity(1 if hit else 0.2)

    def set_kind(self, name):
        self.kind = None if name == "All files" else name
        self.filter(self.search.text())

    def fill_board(self):
        for column in self.board.values():
            column.clear()
        for f in self.boxes:
            status = self.data()["status"].get(str(f))
            if status in self.board:
                item = QListWidgetItem(self.rel(f))
                item.setData(Qt.UserRole, f)
                self.board[status].addItem(item)

    def focus(self, path):
        self.scene.clearSelection()
        self.boxes[path].setSelected(True)
        self.view.centerOn(self.boxes[path])

    def current(self):
        picked = self.scene.selectedItems()
        return picked[0].path if picked else None

    def show_details(self):
        p = self.current()
        drawer(self.details, p is not None, self.motion)
        if p is None:
            return
        uses = [b.name for a, b in self.links if a == p]
        used_by = [a.name for a, b in self.links if b == p]
        preview = ""
        shot = QPixmap(str(p)) if p.suffix.lower() in IMAGES else QPixmap()
        self.picture.setVisible(not shot.isNull())
        if not shot.isNull():
            self.picture.setPixmap(shot.scaled(260, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        if p.suffix.lower() in {".pdf", ".docx", ".txt"}:
            preview = backend.read_text(p)[:4000]
        elif p.suffix.lower() in CODE:
            try:
                with p.open(encoding="utf-8", errors="ignore") as fh:
                    preview = "".join(f"{n:>3}  {line}" for n, line in enumerate(fh.read(4000).splitlines(True), 1))
            except OSError as e:
                preview = f"Cannot read this file: {e}"
        for w in (self.status, self.notes):
            w.blockSignals(True)
        size = p.stat().st_size / 1024 if p.exists() else 0
        self.title.setText(f"<b style='font-size:13pt'>{p.name}</b><br>{size:.1f} KB" if size >= 0.1 else f"<b>{p.name}</b><br>{round(size * 1024)} bytes")
        self.title.setToolTip(str(p))
        self.status.setCurrentText(self.data()["status"].get(str(p), "No status"))
        self.notes.setPlainText(self.data()["notes"].get(str(p), ""))
        self.info.setPlainText(preview or "No text preview for this file type.")
        self.connections.setText(f"{len(used_by)} incoming, {len(uses)} outgoing<br>Uses: {', '.join(uses) or 'nothing'}<br>Used by: {', '.join(used_by) or 'nothing'}")
        for w in (self.status, self.notes):
            w.blockSignals(False)

    def set_status(self, value):
        if self.current():
            self.data()["status"][str(self.current())] = value
            self.save()
            for box in self.scene.selectedItems():
                box.update()  # cached, so it must be told to redraw
            self.fill_board()
            self.list_projects()

    def set_note(self):
        if self.current():
            self.data()["notes"][str(self.current())] = self.notes.toPlainText()
            self.later_save.start()  # once typing pauses, not on every key

    def move_file(self):
        (left, lm), (right, rm) = self.panes
        paths = self.tree_paths(left)
        if not paths:
            return self.statusBar().showMessage("Select a file on the left first.")
        where = right.currentIndex() if right.currentIndex().isValid() else right.rootIndex()
        typed = self.dest.text().strip()
        folder = self.destination(typed, paths) if typed else Path(rm.filePath(where))
        if not typed and not folder.is_dir():
            folder = folder.parent
        self.perform_move(paths, folder, then=self.dest.clear)  # an old path must not catch the next move

    def open_file(self, path):
        if not path.exists():
            return self.problems("Could not open", [(path, "it is no longer there")])
        # Opening a script with its default app would run it, so code opens in Notepad.
        if path.suffix.lower() in CODE - {".html"}:
            opened = QProcess.startDetached("notepad.exe", [str(path)])[0]
        else:
            opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        if not opened:
            self.problems("Could not open", [(path, "Windows found no app that can open it")])

    def closeEvent(self, e):
        if self.jobs:
            if self.closing or QMessageBox.question(
                    self, "Files are still being worked on",
                    "Cancel the running job and close? Items already finished stay where they are.",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
                return e.ignore()
            self.closing = True  # closes by itself once the job has tidied up
            for cancel in self.jobs:
                cancel.set()
            if self.jobs:  # it may have finished while the question was open
                return e.ignore()
        self.scene.blockSignals(True)
        self.finder.stop.set()
        for job in list(JOBS):
            job.kill()
        self.sizes.close()
        self.save()


def selftest():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        r = Path(d)
        (r / "a.py").write_text("import b\n")
        (r / "b.py").write_text("")
        (r / "i.js").write_text("import x from './u'\n")
        (r / "u.ts").write_text("")
        got = {(a.name, b.name) for a, b in find_links(r, scan(r))}
        assert got == {("a.py", "b.py"), ("i.js", "u.ts")}, got
    print("ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    elif "--pond" in sys.argv:
        import pond_widget
        sys.exit(pond_widget.main())
    else:
        if sys.platform == "win32":  # own taskbar icon, not Python's
            __import__("ctypes").windll.shell32.SetCurrentProcessExplicitAppUserModelID("athenaeum")
        sys.setswitchinterval(0.001)  # background threads hand control back to the screen sooner
        app = QApplication(sys.argv)
        app.setStyle("Fusion")
        win = Window()
        win.showMaximized()  # fills the screen and keeps minimise, maximise and close
        win.updates.start()
        win.set_widget(pond_widget.enabled())  # the widget runs whenever it is switched on
        QTimer(win, interval=30_000, timeout=win.sync_activity).start()
        win.sync_activity()
        sys.exit(app.exec())
