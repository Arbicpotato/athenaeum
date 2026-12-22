"""The Projects tab as flash cards: one big card per project, its neighbours peeking in at the sides."""
import os, time
from collections import Counter
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QFont, QImage, QImageReader, QPainter, QPainterPath, QPolygonF
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QMenu, QPushButton, QVBoxLayout, QWidget

import devtools, gitui
from panels import in_background

LANGUAGES = {".py": "Python", ".js": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".jsx": "JavaScript",
             ".java": "Java", ".c": "C", ".cpp": "C++", ".cs": "C#", ".go": "Go", ".rs": "Rust", ".rb": "Ruby",
             ".php": "PHP", ".html": "HTML", ".css": "CSS", ".ipynb": "Notebook", ".dart": "Dart", ".kt": "Kotlin"}


PICTURES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".ico", ".svg"}
LOGOS = ("logo", "app_icon", "app-icon", "appicon", "icon", "ic_launcher", "favicon")  # best first
SCENES = ("banner", "cover", "screenshot", "preview", "hero", "background", "splash", "opengraph", "og-image")


def load(path, side):
    """A small QImage (safe off the UI thread), or None when there is no readable picture."""
    if path is None:
        return None
    reader = QImageReader(str(path))
    size = reader.size()
    if size.isValid():
        reader.setScaledSize(size.scaled(QSize(side, side), Qt.KeepAspectRatio))
    image = reader.read()
    return None if image.isNull() else image


def pictures(found):
    """(logo, background) images picked from a project's picture files."""
    def weight(f):
        try:
            return f.stat().st_size
        except OSError:
            return 0

    logos = sorted((f for f in found if f.stem.lower().startswith(LOGOS)),
                   key=lambda f: (next(i for i, n in enumerate(LOGOS) if f.stem.lower().startswith(n)),
                                  len(f.parts), -weight(f)))
    scenes = [f for f in found if any(n in f.stem.lower() for n in SCENES)] or \
             [f for f in found if f not in logos and weight(f) > 20_000]
    logo = next(filter(None, (load(f, 128) for f in logos[:5])), None)
    scene = load(max(scenes, key=weight), 640) if scenes else None
    scene = scene or logo
    return logo, scene.scaledToWidth(96, Qt.SmoothTransformation) if scene else None  # few pixels: blocky backdrop


def facts(folder):
    """What a card shows. Read on a background thread; large projects are sampled."""
    folder, kinds, newest, seen, about, git = Path(folder), Counter(), 0, 0, "", "Not a Git project"
    images = []
    for here, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in devtools.CLUTTER | {".git", "__pycache__"}]
        for name in names:
            ext = os.path.splitext(name)[1].lower()
            kinds[LANGUAGES.get(ext)] += 1
            if ext in PICTURES:
                images.append(Path(here, name))
            try:
                newest = max(newest, os.stat(os.path.join(here, name)).st_mtime)
            except OSError:
                pass
        seen += len(names)
        if seen > 3000:
            break
    del kinds[None]
    try:
        with open(folder / "README.md", encoding="utf-8", errors="replace") as readme:
            about = next((s.strip() for s in readme.read(4000).splitlines()
                          if s.strip() and s.strip()[0] not in "#<![`|-="), "")
    except OSError:
        pass
    try:
        _, changed = gitui.changes(folder)
        branch = gitui.git(folder, "branch", "--show-current").strip() or "no branch"
        git = f"Branch {branch}  ·  {len(changed)} uncommitted"
    except Exception:  # no Git, or not a repository
        pass
    logo, back = pictures(images)
    return {"logo": logo, "back": back, "about": about, "git": git, "language": kinds.most_common(1)[0][0] if kinds else "No code found",
            "changed": time.strftime("Last changed %d %b %Y", time.localtime(newest)) if newest else ""}


PIXEL = 6  # size of one "pixel" of card art, to match the pond


def steps(r, s=PIXEL):
    """A rectangle whose corners are cut in two pixel steps."""
    l, t, rt, b = r.left(), r.top(), r.right(), r.bottom()
    return QPolygonF([QPointF(x, y) for x, y in (
        (l + 2 * s, t), (rt - 2 * s, t), (rt - 2 * s, t + s), (rt - s, t + s), (rt - s, t + 2 * s), (rt, t + 2 * s),
        (rt, b - 2 * s), (rt - s, b - 2 * s), (rt - s, b - s), (rt - 2 * s, b - s), (rt - 2 * s, b),
        (l + 2 * s, b), (l + 2 * s, b - s), (l + s, b - s), (l + s, b - 2 * s), (l, b - 2 * s),
        (l, t + 2 * s), (l + s, t + 2 * s), (l + s, t + s), (l + 2 * s, t + s))])


def block(p, r, fill, s=PIXEL):
    p.setPen(Qt.NoPen)
    p.setBrush(fill)
    p.drawPolygon(steps(r, s))


def pixel_text(p, r, words, color, size=10, scale=2, align=Qt.AlignLeft):
    """Draw small without smoothing, then enlarge, so the letters come out as blocks."""
    small = QImage(max(1, int(r.width() / scale)), max(1, int(r.height() / scale)), QImage.Format_ARGB32_Premultiplied)
    small.fill(Qt.transparent)
    q = QPainter(small)
    font = QFont("Segoe UI", size, QFont.Bold)
    font.setStyleStrategy(QFont.NoAntialias)
    q.setFont(font)
    q.setPen(color)
    q.drawText(small.rect(), align | Qt.AlignVCenter, q.fontMetrics().elidedText(words, Qt.ElideRight, small.width()))
    q.end()
    p.drawImage(QRectF(r.left(), r.top(), small.width() * scale, small.height() * scale), small)


class Stage(QWidget):
    """Paints the cards. Only this widget repaints while they move, which keeps it smooth."""
    def __init__(self, deck):
        super().__init__()
        self.deck, self.at, self.index = deck, 0.0, 0
        self.slide = QVariantAnimation(self, duration=230, easingCurve=QEasingCurve.OutCubic)
        self.slide.valueChanged.connect(self.moved)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(260)
        self.wheel = 0

    def moved(self, value):
        self.at = value
        self.update()

    def go(self, i, animate=True):
        if not self.deck.keys:
            self.index, self.at = 0, 0.0
        else:
            self.index = max(0, min(i, len(self.deck.keys) - 1))
            self.slide.stop()  # a fast scroll turns the cards from where they are, nothing queues up
            if animate and self.deck.win.motion and self.isVisible():
                self.slide.setStartValue(float(self.at))
                self.slide.setEndValue(float(self.index))
                self.slide.start()
            else:
                self.at = float(self.index)
        self.deck.changed()
        self.update()

    def rect_for(self, i):
        away = i - self.at
        w, h = min(620, self.width() * 0.62), min(380, self.height() - 20)
        k = 1 - 0.14 * min(abs(away), 1)
        x = self.width() / 2 + away * w * 0.94
        return QRectF(x - w * k / 2, self.height() / 2 - h * k / 2, w * k, h * k)

    def paintEvent(self, e):
        p = QPainter(self)  # no smoothing anywhere: hard pixel edges
        c, keys = self.deck.win.colors, self.deck.keys
        if not keys:
            p.setPen(QColor(c["text"]))
            return p.drawText(self.rect(), Qt.AlignCenter, "No projects match.")
        near = [i for i in range(int(self.at) - 2, int(self.at) + 3) if 0 <= i < len(keys)]
        for i in sorted(near, key=lambda i: -abs(i - self.at)):  # the middle card is painted last, on top
            self.card(p, self.rect_for(i), keys[i], c)

    def card(self, p, r, key, c):
        name, path, info, status = self.deck.describe(key)
        info, ink, solid = info if info is not None else {"about": "Reading..."}, QColor(c["text"]), p.opacity()
        chosen = key == self.deck.key()
        r = QRectF(r.toRect())  # whole pixels keep the steps crisp
        block(p, r.translated(8, 8), QColor(0, 0, 0, 55))
        block(p, r, QColor("#2f7f79" if chosen else "#7fa9a5"))  # the border is what shows round the inside
        face = r.adjusted(4, 4, -4, -4)
        back = info.get("back") or self.deck.win.view.picture  # no picture in the project: use the pond
        small = QSize(max(1, int(face.width() / PIXEL)), max(1, int(face.height() / PIXEL)))
        tiny = back.copy(self.crop(back.size(), face).toRect()).scaled(small, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        p.save()
        shape = QPainterPath()
        shape.addPolygon(steps(face))
        p.setClipPath(shape)
        (p.drawImage if isinstance(tiny, QImage) else p.drawPixmap)(face, tiny, QRectF(tiny.rect()))
        veil = QColor(c["panel"])
        for i, alpha in enumerate((110, 150, 185, 210)):  # a stepped fade keeps the text readable
            veil.setAlpha(alpha)
            top = int(face.top() + i * face.height() / 4)
            p.fillRect(QRectF(face.left(), top, face.width(), int(face.top() + (i + 1) * face.height() / 4) - top), veil)
        p.restore()

        def text(rect, words, size, bold=False, fade=1.0, elide=Qt.ElideRight, color=ink, align=Qt.AlignLeft):
            p.setFont(QFont("Segoe UI", size, QFont.Bold if bold else QFont.Normal))
            p.setPen(color)
            p.setOpacity(solid * fade)
            p.drawText(rect, align | Qt.AlignVCenter, p.fontMetrics().elidedText(words, elide, int(rect.width())))
            p.setOpacity(solid)

        inner = r.adjusted(28, 26, -28, -22)
        tile = QRectF(inner.left(), inner.top(), 66, 66)
        logo = info.get("logo")
        block(p, tile, QColor("#2f7f79"), 4)
        block(p, tile.adjusted(3, 3, -3, -3), QColor("white" if logo else "#3fa7a0"), 4)
        if logo:
            art = logo.scaled(24, 24, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            w, h = art.width() * 2, art.height() * 2
            p.drawImage(QRectF(int(tile.center().x() - w / 2), int(tile.center().y() - h / 2), w, h), art)
        else:  # no logo: the first letter
            pixel_text(p, tile, name[:1].upper(), QColor("white"), 14, 3, Qt.AlignHCenter)
        left = tile.right() + 16
        pixel_text(p, QRectF(left, tile.top(), inner.right() - left, 40), name, ink, 13, 2)
        text(QRectF(left, tile.top() + 40, inner.right() - left, 24), path, 9, fade=0.7, elide=Qt.ElideMiddle)

        def chips(y, items):
            x = inner.left()
            for words, fill in items:
                p.setFont(QFont("Segoe UI", 10))
                width = p.fontMetrics().horizontalAdvance(words) + 26
                if x + width > inner.right():
                    break
                block(p, QRectF(x, y, width, 28), fill, 3)
                text(QRectF(x, y, width, 28), words, 10, color=ink, align=Qt.AlignHCenter)
                x += width + 8

        teal = QColor(63, 167, 160, 90)
        y = tile.bottom() + 20
        if info.get("about"):
            text(QRectF(inner.left(), y, inner.width(), 26), info["about"], 12, fade=0.9)
        y += 40
        chips(y, [(status, teal), *((info[k], teal) for k in ("language",) if info.get(k))])
        foot = "   ·   ".join(info[k] for k in ("git", "changed") if info.get(k))
        if foot and inner.bottom() - 22 > y + 30:
            text(QRectF(inner.left(), inner.bottom() - 22, inner.width(), 22), foot, 10, fade=0.75)

    @staticmethod
    def crop(size, r):
        """The middle part of a picture that has the card's proportions."""
        k = min(size.width() / r.width(), size.height() / r.height())
        w, h = r.width() * k, r.height() * k
        return QRectF((size.width() - w) / 2, (size.height() - h) / 2, w, h)

    def keyPressEvent(self, e):
        step = {Qt.Key_Left: -1, Qt.Key_Right: 1}.get(e.key())
        if step:
            self.go(self.index + step)
        elif e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.deck.open()
        else:
            super().keyPressEvent(e)

    def wheelEvent(self, e):
        d = e.angleDelta()
        self.wheel += d.y() or d.x()
        steps = int(self.wheel / 120)  # touchpads send many small turns
        if steps:
            self.wheel -= steps * 120
            self.go(self.index - steps)

    def mousePressEvent(self, e):
        for i in (self.index - 1, self.index + 1):
            if 0 <= i < len(self.deck.keys) and self.rect_for(i).contains(e.position()) \
                    and not self.rect_for(self.index).contains(e.position()):
                self.go(i)

    def mouseDoubleClickEvent(self, e):
        if self.deck.keys and self.rect_for(self.index).contains(e.position()):
            self.deck.open()


class CardDeck(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win, self.keys, self.info = win, [], {}
        col, top = QVBoxLayout(self), QHBoxLayout()
        self.search = QLineEdit(placeholderText="Jump to a project...", clearButtonEnabled=True)
        self.search.textChanged.connect(lambda _: self.load())
        self.search.returnPressed.connect(self.open)
        top.addWidget(self.search)
        col.addLayout(top)
        self.stage = Stage(self)
        col.addWidget(self.stage, 1)
        row = QHBoxLayout()
        row.addStretch()
        self.needs_folder = []
        for text, fn in (("\u2190", lambda: self.stage.go(self.stage.index - 1)), ("Open", self.open),
                         ("Terminal", lambda: devtools.terminal(win, self.folder())),
                         ("VS Code", lambda: devtools.vscode(win, self.folder())),
                         ("Run...", self.run_menu), ("Clean up...", lambda: devtools.clean_up(win, self.folder())),
                         ("\u2192", lambda: self.stage.go(self.stage.index + 1))):
            button = QPushButton(text)
            button.clicked.connect(fn)
            row.addWidget(button)
            if text in ("Terminal", "VS Code", "Run...", "Clean up..."):
                self.needs_folder.append(button)
        row.addStretch()
        col.addLayout(row)
        self.setStyleSheet("QPushButton, QLineEdit { border-radius:0; border:2px solid #7fa9a5; }"
                           "QPushButton { border-bottom-width:5px; }"
                           "QPushButton:hover { border-color:#3fa7a0; }"
                           "QPushButton:pressed { border-bottom-width:2px; padding-top:10px; }")

    def key(self):
        return self.keys[self.stage.index] if self.keys else None

    def folder(self):
        key = self.key()
        return key if key and os.path.isdir(key) else None

    def load(self):
        """Rebuild the list of cards, staying on the same project if it is still there."""
        from filemap import VIRTUAL, project_name
        current, typed = self.key(), self.search.text().strip().lower()
        self.keys = [k for k in self.win.saved if (k.startswith(VIRTUAL) or os.path.isdir(k))
                     and typed in project_name(k).lower()]
        self.stage.go(self.keys.index(current) if current in self.keys else 0, animate=False)

    def describe(self, key):
        from filemap import VIRTUAL, project_name
        status = self.win.saved.get(key, {}).get("project_status", "No status")
        if key.startswith(VIRTUAL):
            return project_name(key), "Hand-picked files", {}, status
        if key not in self.info:
            self.info[key] = None
            in_background(self, lambda: facts(key), lambda result, k=key: self.arrived(k, result))
        return project_name(key), key, self.info[key], status

    def arrived(self, key, result):
        self.info[key] = {} if isinstance(result, Exception) else result
        self.stage.update()

    def changed(self):
        for button in self.needs_folder:
            button.setEnabled(bool(self.folder()))

    def open(self):
        if self.key():
            self.win.mode.setChecked(True)
            self.win.open_project(self.key())
            self.win.nav.setCurrentIndex(0)

    def run_menu(self):
        folder = self.folder()
        found = devtools.commands(folder) if folder else []
        if not found:
            return self.win.statusBar().showMessage("No package.json, requirements.txt, main.py or app.py here.")
        menu = QMenu(self)
        for command, detail in found:
            menu.addAction(command, lambda c=command, d=detail: devtools.run(self.win, folder, c, d))
        menu.exec(self.cursor().pos())

    def showEvent(self, e):
        self.info.clear()  # read again each time the tab is opened, so Git counts are current
        self.load()
        self.stage.setFocus()
        super().showEvent(e)
