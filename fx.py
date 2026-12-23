"""Glass pop-ups, the Ctrl+K menu, undo toasts, the sliding drawer and the lily pads."""
import math, random, time

from PySide6.QtCore import QEasingCurve, QEvent, QPointF, QRect, QRectF, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient, QRegion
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
    def __init__(self, win, text, undo, label="Undo"):
        old = getattr(win, "toast", None)
        if old:
            old.hide()
            old.deleteLater()
        super().__init__(win)
        win.toast = self
        row = QHBoxLayout(self)
        row.addWidget(QLabel(text))
        if undo:
            button = QPushButton(label)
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


def glow(p, x, y, radius, color):
    g = QRadialGradient(x, y, radius)
    g.setColorAt(0, color)
    g.setColorAt(1, QColor(color.red(), color.green(), color.blue(), 0))
    p.setPen(Qt.NoPen)
    p.setBrush(g)
    p.drawEllipse(QPointF(x, y), radius, radius)


PIXEL = 4  # size of one art pixel


def pixel_sprite(width, height, paint, step=24):
    """Paint small with hard edges and a few flat shades; drawing it PIXEL times larger gives pixel art."""
    img = QImage(width // PIXEL, height // PIXEL, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    q = QPainter(img)
    q.scale(1 / PIXEL, 1 / PIXEL)
    paint(q)
    q.end()
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if c.alpha() < 50:
                img.setPixelColor(x, y, QColor(0, 0, 0, 0))
                continue
            r, g, b = (min(255, v // step * step + step // 2) for v in (c.red(), c.green(), c.blue()))
            img.setPixelColor(x, y, QColor(r, g, b, 255 if c.alpha() > 180 else 110))
    return QPixmap.fromImage(img.scaled(img.width() * PIXEL, img.height() * PIXEL, Qt.IgnoreAspectRatio,
                                        Qt.FastTransformation))


def pad_sprite(size, turn, dark, flower):
    def paint(q):
        q.translate(size * 1.5, size * 1.2)
        lily_pad(q, 0, 0, size, turn, dark, random.Random(turn))
        if flower:
            lotus(q, -size * 0.1, -size * 0.15, size * 0.6)
    return pixel_sprite(int(size * 3), int(size * 2.4), paint)


def block(p, x, y, color, w=1, h=1):
    """One art pixel (or a few), snapped to the grid."""
    p.fillRect(int(x // PIXEL) * PIXEL, int(y // PIXEL) * PIXEL, w * PIXEL, h * PIXEL, color)


def lake_bed(p, dark, rng):
    """Deep and shallow water, with pebbles showing through."""
    for _ in range(16):
        deep = QColor(3, 20, 28, 75) if dark else QColor(60, 140, 150, 40)
        shallow = QColor(60, 130, 130, 35) if dark else QColor(255, 255, 240, 90)
        glow(p, rng.randrange(1600), rng.randrange(900), rng.randrange(120, 330), rng.choice((deep, shallow)))
    p.setPen(Qt.NoPen)
    for _ in range(70):  # pebbles lie in little heaps
        cx, cy = rng.randrange(1600), rng.randrange(900)
        for _ in range(rng.randrange(2, 8)):
            x, y, r = cx + rng.randrange(-28, 29), cy + rng.randrange(-18, 19), rng.uniform(3, 11)
            p.setBrush(QColor(0, 15, 20, 55 if dark else 22))
            p.drawEllipse(QPointF(x + 2, y + 3), r, r * 0.66)
            tone = rng.choice(((110, 130, 125), (135, 120, 100), (90, 115, 130)))
            p.setBrush(QColor(*tone, 65))
            p.drawEllipse(QPointF(x, y), r, r * 0.66)
            p.setBrush(QColor(255, 255, 255, 18 if dark else 70))
            p.drawEllipse(QPointF(x - r * 0.25, y - r * 0.2), r * 0.45, r * 0.25)


def water_light(p, dark, rng):
    """The wavering net of light on the surface, and a few still rings."""
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(150, 220, 220, 22) if dark else QColor(255, 255, 255, 115), 1.6, Qt.SolidLine, Qt.RoundCap))
    for _ in range(230):
        x, y, w = rng.randrange(1600), rng.randrange(900), rng.randrange(18, 70)
        line = QPainterPath(QPointF(x, y))
        line.cubicTo(x + w * 0.3, y - rng.randrange(4, 14), x + w * 0.7, y + rng.randrange(4, 14), x + w, y)
        p.drawPath(line)
    for _ in range(9):
        c = QPointF(rng.randrange(200, 1400), rng.randrange(120, 800))
        for ring in range(1, 4):
            p.setPen(QPen(QColor(170, 225, 225, 34 // ring) if dark else QColor(70, 140, 150, 60 // ring), 1.3))
            p.drawEllipse(c, ring * 17, ring * 11)


def floating_bits(p, dark, rng):
    """Duckweed in drifts."""
    p.setPen(Qt.NoPen)
    for _ in range(34):
        cx, cy = rng.randrange(1600), rng.randrange(900)
        for _ in range(rng.randrange(5, 20)):
            p.setBrush(QColor.fromHsv(rng.randrange(82, 112), 140, 120 if dark else 170, 170))
            p.drawEllipse(QPointF(cx + rng.gauss(0, 18), cy + rng.gauss(0, 10)), 3.4, 2.4)


def moon(p, dark):
    if dark:
        glow(p, 1060, 190, 130, QColor(215, 235, 220, 55))


def late(hour):
    """Working late: from 10 at night until 5 in the morning."""
    return hour >= 22 or hour < 5


class Life:
    """Everything that moves besides the koi: petals, fireflies or sparkles, and swaying reeds.
    Positions are fractions of the view, so it fits any window size."""
    blooms = 0  # pads in flower: one for each finished task
    fireflies = True  # switched off from the Ctrl+K menu

    def __init__(self):
        rng = random.Random()
        self.tick = 0
        # x, y, turn, size, drift speed
        self.petals = [[rng.random(), rng.random(), rng.uniform(0, 360), rng.uniform(5, 11), rng.uniform(0.25, 0.7)]
                       for _ in range(22)]
        self.motes = [(rng.random(), rng.random(), rng.uniform(0, math.tau), rng.uniform(0.6, 1.4))
                      for _ in range(24)]
        # floating pads in the order they bloom: x, y, size, turn
        self.pads = ((0.17, 0.2, 50, 40), (0.83, 0.74, 58, 310), (0.82, 0.24, 34, 260),
                     (0.21, 0.79, 36, 150), (0.23, 0.26, 28, 200), (0.76, 0.81, 30, 90))
        self.sprites = {}
        # each clump: place along the bottom edge, then blades of (offset, lean, height, shade, phase)
        self.clumps = [(x, [(rng.uniform(-60, 60), rng.uniform(-55, 55), rng.uniform(70, 210), rng.random(),
                             rng.uniform(0, 1.5)) for _ in range(18)]) for x in (0.07, 0.93)]

    def step(self, w, h):
        self.tick += 1
        for q in self.petals:
            q[0] = (q[0] + q[4] / w) % 1.0
            q[1] = (q[1] + (q[4] * 0.4 + 0.3 * math.sin(self.tick * 0.03 + q[3])) / h) % 1.0
            q[2] += q[4] * 0.8

    def spot(self, mote, w, h):
        """Where one firefly or sparkle is right now."""
        x, y, phase, speed = mote
        t = self.tick * 0.02 * speed + phase
        return QPointF(x * w + 30 * math.sin(t), y * h + 18 * math.sin(t * 1.7))

    def region(self, w, h):
        area = QRegion()
        for x, y, *_ in self.petals:
            area += QRect(int(x * w) - 16, int(y * h) - 16, 32, 32)
        for mote in self.motes:
            c = self.spot(mote, w, h)
            area += QRect(int(c.x()) - 20, int(c.y()) - 20, 40, 40)
        for x, y, size, *_ in self.pads:
            area += QRect(int(x * w - size * 1.5) - 12, int(y * h - size * 1.2) - 12, size * 3 + 24, int(size * 2.4) + 24)
        for x, _ in self.clumps:
            area += QRect(int(x * w) - 150, h - 270, 300, 270)
        return area

    def pad(self, i, dark):
        flower = i < self.blooms
        if (i, dark, flower) not in self.sprites:
            _, _, size, turn = self.pads[i]
            self.sprites[i, dark, flower] = pad_sprite(size, turn, dark, flower)
        return self.sprites[i, dark, flower]

    def petal(self, dark):
        if ("petal", dark) not in self.sprites:
            art = (".ooo..", "oolloo", "ollloo", ".ooooo", "..oo.o")  # o = petal, l = its lighter middle
            shade = {"o": "#c9809f" if dark else "#f28cb1", "l": "#e3adc4" if dark else "#ffc2d6"}
            pm = QPixmap(6 * PIXEL, 5 * PIXEL)
            pm.fill(Qt.transparent)
            q = QPainter(pm)
            for y, row in enumerate(art):
                for x, c in enumerate(row):
                    if c in shade:
                        block(q, x * PIXEL, y * PIXEL, QColor(shade[c]))
            q.end()
            self.sprites["petal", dark] = pm
        return self.sprites["petal", dark]

    def draw(self, p, w, h, dark):
        p.save()
        p.setRenderHint(QPainter.Antialiasing, False)
        p.setRenderHint(QPainter.SmoothPixmapTransform, False)
        for i, (x, y, size, turn) in enumerate(self.pads):  # bob and drift, one art pixel at a time
            sprite = self.pad(i, dark)
            dx = round(math.sin(self.tick * 0.018 + i * 2) * 2) * PIXEL
            dy = round(math.sin(self.tick * 0.05 + i) * 1.2) * PIXEL
            p.drawPixmap(int(x * w) - sprite.width() // 2 + dx, int(y * h) - sprite.height() // 2 + dy, sprite)
        petal = self.petal(dark)
        for x, y, turn, *_ in self.petals:
            p.save()
            p.translate(x * w, y * h)
            p.rotate(turn // 45 * 45)
            p.drawPixmap(-12, -10, petal)
            p.restore()
        night = self.fireflies and (dark or late(time.localtime().tm_hour))
        for mote in self.motes:
            c = self.spot(mote, w, h)
            shine = max(0.0, math.sin(self.tick * 0.05 * mote[3] + mote[2] * 3))
            if night:
                halo, core = ((255, 220, 70), (255, 250, 190)) if dark else ((255, 170, 0), (215, 110, 0))
                glow(p, c.x(), c.y(), 11, QColor(*halo, int(60 + 90 * shine)))
                block(p, c.x() - PIXEL, c.y() - PIXEL, QColor(*halo, int(50 + 90 * shine)), 3, 3)
                block(p, c.x(), c.y(), QColor(*core, int(160 + 95 * shine)))
            elif shine > 0.3:
                white = QColor(255, 255, 255, int(240 * shine))
                arm = 2 if shine > 0.75 else 1
                block(p, c.x() - arm * PIXEL, c.y(), white, 2 * arm + 1, 1)
                for k in range(1, arm + 1):
                    block(p, c.x(), c.y() - k * PIXEL, white)
                    block(p, c.x(), c.y() + k * PIXEL, white)
        for x, blades in self.clumps:
            for i, (offset, lean, height, shade, phase) in enumerate(blades):
                base = x * w + offset
                sway = math.sin(self.tick * 0.035 + phase + x * 6) * height * 0.07
                color = QColor.fromHsv(int(95 + 40 * shade), 130, int((65 if dark else 110) + 45 * shade))
                steps = int(height / PIXEL) + 1
                for k in range(steps + 1):  # a curve built from square blocks, thinner at the tip
                    t = k / steps
                    px = base + 2 * (1 - t) * t * sway * 0.25 + t * t * (lean + sway)
                    block(p, px, h - height * t, color, 2 if t < 0.55 else 1, 1)
                if i % 6 == 0:
                    block(p, base + lean + sway - PIXEL, h - height, QColor("#6d4a35" if dark else "#8a5a3c"), 2, 9)
        p.restore()


def draw_lilies(p, dark):
    """The still part of the 1600x900 pond, painted once in pixel art. Life draws what moves."""
    def still(q):
        rng = random.Random(7)
        lake_bed(q, dark, rng)
        water_light(q, dark, rng)
        floating_bits(q, dark, rng)
        moon(q, dark)

    small = QImage(1600 // PIXEL, 900 // PIXEL, QImage.Format_ARGB32_Premultiplied)
    small.fill(Qt.transparent)
    q = QPainter(small)
    q.scale(1 / PIXEL, 1 / PIXEL)
    still(q)
    q.end()
    p.save()
    p.setRenderHint(QPainter.SmoothPixmapTransform, False)
    p.drawImage(QRect(0, 0, 1600, 900), small)
    rng = random.Random(7)  # the frame of pads around the edges, mostly seen through the glass panels
    for cx, cy in ((120, 110), (1480, 140), (200, 800), (1400, 790), (820, 40)):
        for i in range(4):
            size = rng.randrange(32, 80)
            pad = pad_sprite(size, rng.randrange(360), dark, False)  # flowers are earned
            p.drawPixmap(cx + rng.randrange(-150, 150) - pad.width() // 2,
                         cy + rng.randrange(-90, 90) - pad.height() // 2, pad)
    p.restore()


class Busy(Frost):
    """Stays in the top corner, counting the seconds, until the job it describes is over."""
    def __init__(self, win, text, progress=None, cancel=None):
        super().__init__(win)
        col = QVBoxLayout(self)
        label = QLabel()
        col.addWidget(label)
        self.seconds = -1
        if cancel is not None:
            button = QPushButton("Cancel")
            button.clicked.connect(lambda: (cancel.set(), button.setEnabled(False)))
            col.addWidget(button)

        def count():
            self.seconds += 1
            part = ""
            if progress and progress.get("total"):
                part = f"{min(100, 100 * progress['done'] // progress['total'])}% of {progress['name']}<br>"
            label.setText(f"<b>{text}</b><br>{part}{self.seconds} s. You can keep working.")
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
