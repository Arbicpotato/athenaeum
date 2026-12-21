"""Glass pop-ups, the Ctrl+K menu, undo toasts, the sliding drawer and the lily pads."""
import math, random

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRect, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import *


def squircle(r, radius):
    """A rectangle whose corners ease into the sides, instead of a plain quarter circle."""
    k = min(radius * 1.5, r.width() / 2, r.height() / 2)
    c = k * 0.2
    l, t, rt, b = r.left(), r.top(), r.right(), r.bottom()
    p = QPainterPath(QPointF(l + k, t))
    p.lineTo(rt - k, t)
    p.cubicTo(rt - c, t, rt, t + c, rt, t + k)
    p.lineTo(rt, b - k)
    p.cubicTo(rt, b - c, rt - c, b, rt - k, b)
    p.lineTo(l + k, b)
    p.cubicTo(l + c, b, l, b - c, l, b - k)
    p.lineTo(l, t + k)
    p.cubicTo(l, t + c, l + c, t, l + k, t)
    return p


def tween(owner, start, end, ms, step, done=None, curve=QEasingCurve.OutCubic):
    a = QVariantAnimation(owner, startValue=start, endValue=end, duration=ms, easingCurve=curve)
    a.valueChanged.connect(step)
    if done:
        a.finished.connect(done)
    a.start()
    return a


class Frost(QWidget):
    """A floating glass panel: a blurred snapshot of whatever is behind it."""
    def __init__(self, win):
        shot = win.grab()
        super().__init__(win)
        self.win = win
        small = shot.scaledToWidth(max(shot.width() // 14, 1), Qt.SmoothTransformation)
        self.back = small.scaled(win.size(), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        shape = squircle(QRectF(self.rect()).adjusted(1, 1, -1, -1), 16)
        p.setClipPath(shape)
        p.drawPixmap(-self.pos(), self.back)
        p.fillRect(self.rect(), QColor(22, 42, 50, 190) if self.win.dark else QColor(255, 255, 255, 180))
        p.setPen(QPen(QColor(255, 255, 255, 90 if self.win.dark else 230), 1.5))
        p.drawPath(shape)


class Toast(Frost):
    """Says what just happened and offers Undo, instead of asking 'are you sure' first."""
    def __init__(self, win, text, undo):
        old = getattr(win, "toast", None)
        if old:
            old.hide()
            old.deleteLater()
        super().__init__(win)
        win.toast = self
        row = QHBoxLayout(self)
        row.addWidget(QLabel(text))
        button = QPushButton("Undo")
        button.clicked.connect(lambda: (self.hide(), undo()))
        row.addWidget(button)
        self.adjustSize()
        x, y = (win.width() - self.width()) // 2, win.height() - self.height() - 36
        tween(self, 40.0, 0.0, 300, lambda v: self.move(x, int(y + v)), curve=QEasingCurve.OutBack)
        self.move(x, y + 40)
        self.show()
        QTimer.singleShot(8000, self, self.hide)


class CommandMenu(Frost):
    """Ctrl+K: type to find any action. The keys shown on the right work without opening this."""
    def __init__(self, win, commands):
        super().__init__(win)
        col = QVBoxLayout(self)
        self.text = QLineEdit(placeholderText="Type a command or project name")
        self.list = QListWidget()
        col.addWidget(self.text)
        col.addWidget(self.list)
        self.commands = commands
        self.text.textChanged.connect(self.fill)
        self.text.installEventFilter(self)
        self.list.itemClicked.connect(self.run)
        self.fill("")
        w, h = 520, min(420, win.height() - 120)
        end = QRect((win.width() - w) // 2, 80, w, h)
        self.setGeometry(end)
        tween(self, end.adjusted(60, 0, -60, -h // 2), end, 220, self.setGeometry)
        self.show()
        self.text.setFocus()
        QApplication.instance().installEventFilter(self)

    def fill(self, typed):
        self.list.clear()
        for name, keys, fn in self.commands:
            if all(word in name.lower() for word in typed.lower().split()):
                item = QListWidgetItem(f"{name}    ({keys})" if keys else name)
                item.setData(Qt.UserRole, fn)
                self.list.addItem(item)
        self.list.setCurrentRow(0)

    def close_menu(self):
        QApplication.instance().removeEventFilter(self)
        self.hide()
        self.deleteLater()

    def run(self, item):
        fn = item.data(Qt.UserRole)
        self.close_menu()
        QTimer.singleShot(0, fn)

    def eventFilter(self, obj, e):
        if e.type() == QEvent.MouseButtonPress and isinstance(obj, QWidget):
            if obj is not self and not self.isAncestorOf(obj):
                self.close_menu()
        elif obj is self.text and e.type() == QEvent.KeyPress:
            key = e.key()
            if key == Qt.Key_Escape:
                self.close_menu()
            elif key in (Qt.Key_Return, Qt.Key_Enter):
                if self.list.currentItem():
                    self.run(self.list.currentItem())
            elif key in (Qt.Key_Up, Qt.Key_Down) and self.list.count():
                step = 1 if key == Qt.Key_Down else -1
                self.list.setCurrentRow((self.list.currentRow() + step) % self.list.count())
            else:
                return False
            return True
        return False


def drawer(panel, show, motion, width=300):
    """Slide a side panel in or out. Changing your mind mid-way continues from where it is."""
    if show == getattr(panel, "wanted", False):
        return
    panel.wanted = show
    if getattr(panel, "slide", None):
        panel.slide.stop()
    start = panel.width() if not panel.isHidden() else 0

    def done():
        panel.setVisible(show)
        panel.setMaximumWidth(16777215)

    if not motion or not panel.window().isVisible():
        return done()
    panel.setMinimumWidth(1)
    panel.setMaximumWidth(max(start, 1))
    panel.show()
    panel.slide = tween(panel, start, width if show else 0, 260, lambda v: panel.setMaximumWidth(max(v, 1)), done)


class Skeleton(QStyledItemDelegate):
    """A grey placeholder bar while a folder size is still being counted."""
    def paint(self, p, option, index):
        if index.data() != "counting...":
            return super().paint(p, option, index)
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(option.rect)
        p.fillPath(squircle(QRectF(r.left() + 6, r.center().y() - 5, min(r.width() - 16, 56), 10), 4),
                   QColor(128, 150, 160, 80))
        p.restore()


def lily_pad(p, x, y, size, turn, dark, rng):
    """One pad seen at an angle: shadow, wavy notched leaf, veins, a lit rim and water drops."""
    p.save()
    p.translate(x, y)
    p.scale(1, 0.68)
    shadow = QRadialGradient(size * 0.12, size * 0.25, size * 1.2)
    shadow.setColorAt(0.6, QColor(0, 25, 30, 90))
    shadow.setColorAt(1, QColor(0, 25, 30, 0))
    p.setPen(Qt.NoPen)
    p.setBrush(shadow)
    p.drawEllipse(QPointF(size * 0.12, size * 0.25), size * 1.2, size * 1.2)
    p.rotate(turn)
    leaf = QPainterPath(QPointF(0, 0))
    for i in range(73):
        a = 0.17 + i * (math.tau - 0.34) / 72
        r = size * (1 + 0.025 * math.sin(a * 7 + turn) + rng.uniform(-0.01, 0.01))
        leaf.lineTo(r * math.cos(a), r * math.sin(a))
    leaf.closeSubpath()
    skin = QRadialGradient(-size * 0.25, -size * 0.3, size * 1.5)
    for stop, shade in ((0, "#5d8f4e" if dark else "#a9cf6f"), (0.6, "#356b45" if dark else "#63a356"),
                        (1, "#20493a" if dark else "#3d7c4c")):
        skin.setColorAt(stop, QColor(shade))
    p.setBrush(skin)
    p.setPen(QPen(QColor(190, 215, 130, 110), 1.6))
    p.drawPath(leaf)
    for i in range(13):
        a = 0.4 + i * (math.tau - 0.8) / 12
        tip = QPointF(math.cos(a), math.sin(a)) * (size * 0.9)
        bend = QPointF(math.cos(a + 0.15), math.sin(a + 0.15)) * (size * 0.5)
        vein = QPainterPath(QPointF(0, 0))
        vein.quadTo(bend, tip)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(215, 235, 165, 75), max(size / 55, 0.8), Qt.SolidLine, Qt.RoundCap))
        p.drawPath(vein)
    p.setPen(Qt.NoPen)
    for _ in range(rng.randrange(1, 4)):
        d = QPointF(rng.uniform(-0.5, 0.5) * size, rng.uniform(-0.5, 0.5) * size)
        drop = QRadialGradient(d - QPointF(2, 2), 8)
        drop.setColorAt(0, QColor(255, 255, 255, 220))
        drop.setColorAt(1, QColor(200, 240, 230, 40))
        p.setBrush(drop)
        p.drawEllipse(d, 5, 5)
    p.restore()


def lotus(p, x, y, size):
    p.save()
    p.translate(x, y)
    p.setPen(QPen(QColor(190, 90, 130, 90), 1))
    for ring, count in ((1.0, 11), (0.7, 8), (0.45, 6)):
        for i in range(count):
            p.save()
            p.scale(1, 0.7)
            p.rotate(i * 360 / count + ring * 40)
            petal = QPainterPath(QPointF(0, 0))
            petal.cubicTo(size * ring * 0.4, -size * ring * 0.35, size * ring * 0.8, -size * ring * 0.2, size * ring, 0)
            petal.cubicTo(size * ring * 0.8, size * ring * 0.2, size * ring * 0.4, size * ring * 0.35, 0, 0)
            p.setBrush(QColor.fromHsv(335, int(40 + ring * 70), 250))
            p.drawPath(petal)
            p.restore()
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#f3c64e"))
    p.drawEllipse(QPointF(0, 0), size * 0.14, size * 0.1)
    p.restore()


def draw_lilies(p, dark):
    """Clusters near the edges of a 1600x900 pond, leaving the middle clear for work."""
    rng = random.Random(7)
    for cx, cy in ((120, 110), (1480, 140), (200, 800), (1400, 790), (820, 40)):
        for _ in range(4):
            lily_pad(p, cx + rng.randrange(-150, 150), cy + rng.randrange(-90, 90), rng.randrange(32, 80),
                     rng.randrange(360), dark, rng)
    for x, y in ((180, 130), (1390, 770), (1500, 170)):
        lotus(p, x, y, 34)


class Busy(Frost):
    """Stays in the top corner, counting the seconds, until the job it describes is over."""
    def __init__(self, win, text):
        super().__init__(win)
        col = QVBoxLayout(self)
        label = QLabel()
        col.addWidget(label)
        self.seconds = -1

        def count():
            self.seconds += 1
            label.setText(f"<b>{text}</b><br>{self.seconds} s. You can keep working.")
            self.adjustSize()

        count()
        QTimer(self, interval=1000, timeout=count).start()
        x, y = win.width() - self.width() - 24, 90
        tween(self, 60.0, 0.0, 300, lambda v: self.move(int(x + v), y), curve=QEasingCurve.OutBack)
        self.move(x + 60, y)
        self.show()

    def finish(self):
        self.hide()
        self.deleteLater()
