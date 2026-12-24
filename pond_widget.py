"""Pond Calendar: a desktop widget showing what Athenaeum saw you do each day.

Athenaeum starts it, and so does Windows at sign-in, while the Widget switch is on. Athenaeum's Calendar tab
shows the same calendar. Self-check: python pond_widget.py --selftest"""
import calendar, ctypes, datetime as dt, math, os, random, sqlite3, subprocess, sys, time
from collections import Counter
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QLockFile, QPointF, QRectF, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QAbstractButton, QApplication, QGridLayout, QHBoxLayout,
                               QMenu, QSizePolicy, QVBoxLayout, QWidget)

import activity
import pixel
from updater import VERSION

# Short on purpose: each message has to fit two lines of pixel text.
LINES = [["Fish thinks you died.", "The water is bored.", "Keyboard bite you?"],
         ["Calm down, hero.", "Singular. Wow.", "Back. Technically."],
         ["Koi looks surprised.", "Suspicious.", "Keyboard found!"],
         ["Who wrote it for you?", "Okay, show-off.", "Whose coffee was that?"]]
LAST = ["Last poked: {0}, {1}.", "Latest victim: {0}, {1}.", "You left {0} {1}."]
LOOKED = "Stared at {0}. Left. Art."


def names(projects):
    """The first project's name, cut short, and how many others there were."""
    first = os.path.basename(projects[0]) or projects[0]
    first = first if len(first) <= 14 else first[:12] + ".."
    return first + (f" +{len(projects) - 1}" if len(projects) > 1 else "")


def counted(number, word, plural):
    return f"{number} {word if number == 1 else plural}"


# ---- the Widget switch and starting with Windows

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "Athenaeum Pond"


def settings():
    return QSettings("Athenaeum", "PondCalendar")


def enabled():
    return settings().value("enabled", True, type=bool)


def command():
    """What starts the desktop widget: the .exe itself, or this script when run from source."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--pond"]
    python = Path(sys.executable)
    quiet = python.with_name("pythonw.exe")  # no console window at sign-in
    return [str(quiet if quiet.exists() else python), str(Path(__file__).resolve())]


def autostart(on):
    """Add or remove the widget from the programs Windows starts when you sign in."""
    if sys.platform != "win32":
        return
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(command()))
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def apply(on, dark=None):
    """Remember the switch. On: start with Windows and show the widget now. Off: a running one quits by itself."""
    store = settings()
    store.setValue("enabled", on)
    if dark is not None:
        store.setValue("dark", dark)
    store.setValue("version", VERSION)  # an older widget still running makes way for this one
    store.sync()
    autostart(on)
    if on:  # without the reset, a one-file .exe would borrow our temporary folder, which goes when we close
        subprocess.Popen(command(), env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))


def ago(when):
    days = (dt.date.today() - dt.date.fromtimestamp(when)).days
    return "today" if days <= 0 else "yesterday" if days == 1 else f"{days} days ago"


def events(after):
    """[(id, time, kind, project)] that Athenaeum added since id `after`. Empty if it has not written yet."""
    if not activity.PATH.exists():
        return []
    try:
        with closing(sqlite3.connect(activity.PATH, timeout=1)) as db:
            return db.execute("SELECT id, time, kind, project FROM events WHERE id > ? ORDER BY id", (after,)).fetchall()
    except sqlite3.Error:
        return []  # busy or half made: the next tick tries again


def level(count):
    return 0 if count == 0 else 1 if count < 3 else 2 if count < 8 else 3


def battery():
    if sys.platform != "win32":
        return "?"
    status = (ctypes.c_byte * 12)()
    ctypes.windll.kernel32.GetSystemPowerStatus(status)
    percent = status[2] & 255
    return f"{percent}%" if percent <= 100 else "AC"


def radios():
    wifi = bt = "?"
    if sys.platform == "win32":
        out = subprocess.run(["netsh", "wlan", "show", "interfaces"], capture_output=True, text=True,
                             errors="ignore", creationflags=subprocess.CREATE_NO_WINDOW).stdout
        wifi = "on" if " SSID" in out else "off"  # shortcut: reads netsh text, use the WLAN API if it misreports
    try:
        from PySide6.QtBluetooth import QBluetoothLocalDevice as Device
        device = Device()
        bt = "on" if device.isValid() and device.hostMode() != Device.HostMode.HostPoweredOff else "off"
    except ImportError:
        pass
    return wifi, bt


PAD = 2  # size of one art pixel on the calendar's lily pads


def lily(p, x, y, radius):
    """A pixel lily pad with its notch, centred on (x, y)."""
    for row in range(-radius, radius):
        for col in range(-radius, radius):
            dx, dy = col + .5, row + .5
            far = math.hypot(dx, dy)
            if far > radius or (dx > 0 and abs(dy) < dx * .36):
                continue
            color = "rim" if far > radius - 1.2 else "shine" if dx + dy < -radius * .5 else "leaf"
            p.fillRect(x + col * PAD, y + row * PAD, PAD, PAD, pixel.shade(color))


def blossom(p, x, y):
    art = (".oo.oo.", "ooooooo", ".ooyoo.", "ooooooo", ".oo.oo.")
    for row, line in enumerate(art):
        for col, dot in enumerate(line):
            if dot != ".":
                p.fillRect(x + col * PAD, y + row * PAD, PAD, PAD, QColor("#f48fb8" if dot == "o" else "#ffe08a"))


class Day(QAbstractButton):
    """One date. Not a QPushButton, so no style sheet can shrink it and cut its lily pad off."""
    def __init__(self, number, count, pick, stretch=False):
        super().__init__()
        self.number, self.level, self.beat = number, level(count), 0
        if stretch:  # in the tab the cells share the whole page
            self.setMinimumSize(40, 40)
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        else:
            self.setFixedSize(40, 40)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(f"Day {number}, {count} saves and commits")
        self.clicked.connect(lambda: pick(number))

    def bob(self, beat):
        if self.level:
            self.beat = beat
            self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        zoom = max(2, min(self.width(), self.height()) // 20) / 2  # half steps keep the art pixels square
        p.translate((self.width() - int(40 * zoom)) // 2, (self.height() - int(40 * zoom)) // 2)
        p.scale(zoom, zoom)
        if self.level:  # drifts one art pixel each way; every day at its own point in the wave
            wave = self.beat * .35 + self.number * 1.7
            dx, dy = round(math.sin(wave * .6)) * PAD, round(math.sin(wave)) * PAD
            lily(p, 20 + dx, 20 + dy, 5 + self.level)
            if self.level == 3:
                blossom(p, 24 + dx, 2 + dy)
        color = "text" if self.isEnabled() else "dim"
        pixel.draw(p, str(self.number), (40 - pixel.width(str(self.number))) // 2, 13, color)
        if self.hasFocus():
            p.setPen(pixel.shade("accent"))
            p.drawRect(0, 0, 39, 39)


class Splash(QWidget):
    """A see-through window over the widget, on top of everything, only while a fish is showing off."""
    SECONDS = 2.4

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.kind, self.start = "commit", 0
        self.timer = QTimer(self, interval=16, timeout=self.tick)

    def play(self, kind, area):
        self.kind, self.start = kind, time.monotonic()
        self.setGeometry(area)
        self.show()
        self.timer.start()

    def progress(self):
        return (time.monotonic() - self.start) / self.SECONDS

    def tick(self):
        if self.progress() >= 1:
            self.timer.stop()
            self.hide()
        self.update()

    def ripples(self, p, x, y, t):
        for i in range(3):
            age = t - i * .12
            if 0 < age < .6:
                p.setPen(QPen(QColor(143, 240, 228, int(255 * (1 - age / .6))), 2))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(x, y), age * 150, age * 60)

    def paintEvent(self, _):
        t = min(self.progress(), 1)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        if self.kind == "commit":  # food drops in, the pond ripples, a petal or two
            fall = min(t / .25, 1)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#f48fb8"))
            if fall < 1:
                p.drawEllipse(QPointF(w / 2, fall * fall * h / 2), 8, 8)
            else:
                self.ripples(p, w / 2, h / 2, t - .25)
            return
        water = h * .7  # push: the koi leaps across
        self.ripples(p, w * .18, water, t)
        self.ripples(p, w * .82, water, t - .6)
        jump = min(t / .7, 1)
        if jump >= 1:
            return
        x, y = w * (.18 + .64 * jump), water - math.sin(math.pi * jump) * h * .5
        p.translate(x, y)
        p.rotate(math.degrees(math.atan2(-math.cos(math.pi * jump) * math.pi * h * .5, w * .64)))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ff8a3d"))
        tail = math.sin(t * 40) * 7
        p.drawPolygon(QPolygonF([QPointF(-22, 0), QPointF(-46, -15 + tail), QPointF(-46, 15 + tail)]))
        p.drawEllipse(QRectF(-30, -13, 62, 26))
        p.setBrush(QColor("#fff6ec"))
        p.drawEllipse(QRectF(-10, -11, 22, 14))
        p.setBrush(QColor("#14232b"))
        p.drawEllipse(QPointF(21, -4), 3, 3)


class Pond(QWidget):
    def __init__(self, parent=None):
        """With a parent it is the Calendar tab inside Athenaeum, otherwise the widget on the desktop."""
        if parent is None:
            super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnBottomHint | Qt.Tool)
            self.setAttribute(Qt.WA_TranslucentBackground)
        else:
            super().__init__(parent)
        self.inside = parent is not None
        if not self.inside:
            self.setFixedWidth(340)
        text = self.text_scale = 3 if self.inside else 2
        self.settings = settings()
        if not self.inside:
            pixel.use(self.settings.value("dark", False, type=bool))
        self.events, self.seen, self.splash = [], 0, None if self.inside else Splash()
        today = dt.date.today()
        self.year, self.month, self.day, self.chart, self.beat = today.year, today.month, today.day, False, 0
        self.petals = [[random.random(), random.random(), random.uniform(.002, .006)] for _ in range(8)]
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 16)
        self.year_label = pixel.Label(scale=text, align=Qt.AlignCenter)
        self.month_button = pixel.Button("", "Switch between days and weekly totals", text)
        for middle, step in ((self.year_label, 12), (self.month_button, 1)):
            row = QHBoxLayout()
            for symbol, delta in (("<", -step), (">", step)):
                name = ("Previous " if delta < 0 else "Next ") + ("year" if step == 12 else "month")
                arrow = pixel.Button(symbol, name, self.text_scale)
                arrow.clicked.connect(lambda _=False, d=delta: self.shift(d))
                row.addWidget(arrow)
            row.insertWidget(1, middle, 1)
            root.addLayout(row)
        self.month_button.clicked.connect(self.flip)
        self.grid = QGridLayout()
        self.grid.setSpacing(2)
        root.addLayout(self.grid, 1 if self.inside else 0)
        self.message = pixel.Label(color="pink", scale=text)
        self.last = pixel.Label(color="accent", scale=text)
        self.status = QHBoxLayout() if self.inside else QVBoxLayout()  # one row when there is room
        self.time, self.date, self.device = pixel.Label(scale=text + 2), pixel.Label(scale=text), pixel.Label(scale=text, align=Qt.AlignCenter if self.inside else Qt.AlignLeft)
        for label in (self.message, self.last):
            root.addWidget(label)
        for label in (self.time, self.date, self.device):
            self.status.addWidget(label)
        root.addLayout(self.status)
        for ms, job in ((60, self.fall), (250, self.sway), (1000, self.clock), (30000, self.devices), (1000, self.poll)):
            timer = QTimer(self)
            timer.timeout.connect(job)
            timer.start(ms)
        if not self.inside:
            timer = QTimer(self)
            timer.timeout.connect(self.obey)
            timer.start(1000)
        self.devices()
        self.poll(animate=False)
        self.render()
        self.adjustSize()
        if not self.inside:
            screen = QApplication.primaryScreen().availableGeometry()
            self.move(self.settings.value("pos", QPointF(screen.right() - 360, screen.top() + 20)).toPoint())

    def obey(self):
        """Quit when the switch is turned off, or a newer Athenaeum wants its own widget here."""
        self.settings.sync()
        pixel.use(self.settings.value("dark", False, type=bool))  # follow Athenaeum's theme
        self.update()
        if not self.settings.value("enabled", True, type=bool) or self.settings.value("version", VERSION) != VERSION:
            QApplication.quit()

    def sway(self):
        self.beat += 1
        for day in self.findChildren(Day):
            day.bob(self.beat)

    def poll(self, animate=True):
        new = events(self.seen)
        if not new:
            return
        self.seen = new[-1][0]
        self.events += new
        # old commits picked up late are history, not news
        fresh = [kind for _, when, kind, _ in new if kind in ("commit", "push") and time.time() - when < 3600]
        if animate:
            self.render()
            if fresh and self.splash:
                self.splash.play("push" if "push" in fresh else "commit", self.frameGeometry())

    def render(self):
        while self.grid.count():
            old = self.grid.takeAt(0).widget()
            old.hide()
            old.setParent(None)
            old.deleteLater()
        self.year_label.setText(str(self.year))
        self.month_button.setText(calendar.month_name[self.month])
        days = calendar.monthrange(self.year, self.month)[1]
        self.counts = Counter(dt.date.fromtimestamp(when).isoformat()
                              for _, when, kind, _ in self.events if kind in ("commit", "save"))
        if self.events:
            _, when, _, project = max(self.events, key=lambda e: e[1])
            self.last.setText(LAST[dt.date.today().toordinal() % 3].format(names([project]), ago(when)))
        counts = [self.counts[f"{self.year}-{self.month:02}-{d:02}"] for d in range(1, days + 1)]
        if self.inside:
            last = 1 + (dt.date(self.year, self.month, 1).weekday() + days - 1) // 7
            for row in range(7):
                self.grid.setRowStretch(row, int(row == 0 if self.chart else 0 < row <= last))
            for col in range(7):
                self.grid.setColumnStretch(col, int(col < (len(range(0, days, 7)) if self.chart else 7)))
        if self.chart:
            weeks = [sum(counts[i:i + 7]) for i in range(0, days, 7)]
            top = max(weeks + [1])
            for i, total in enumerate(weeks):
                bar = QWidget()
                bar.setAttribute(Qt.WA_StyledBackground)
                bar.setFixedSize(34 * (self.text_scale - 1), 4 + total * (300 if self.inside else 120) // top)
                bar.setStyleSheet("background:#5cc4bd")
                self.grid.addWidget(bar, 0, i, Qt.AlignBottom | Qt.AlignHCenter)
                self.grid.addWidget(pixel.Label(str(total), scale=self.text_scale, align=Qt.AlignCenter), 1, i)
            self.message.setText(f"{counted(sum(counts), 'save', 'saves')} on "
                                 f"{counted(sum(map(bool, counts)), 'day', 'days')}. "
                                 + ("Nothing. Wow." if not sum(counts) else "Don't get smug."))
            return
        for col, name in enumerate(["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]):
            self.grid.addWidget(pixel.Label(name, color="accent", scale=self.text_scale, align=Qt.AlignCenter), 0, col)
        first, today = dt.date(self.year, self.month, 1).weekday(), dt.date.today()
        for number, count in enumerate(counts, 1):
            button = Day(number, count, self.pick, self.inside)
            button.setEnabled(dt.date(self.year, self.month, number) <= today)
            self.grid.addWidget(button, 1 + (first + number - 1) // 7, (first + number - 1) % 7)
        self.day = min(self.day, days)
        self.pick(self.day)

    def pick(self, number):
        self.day = number
        date = dt.date(self.year, self.month, number)
        if not self.events:
            text = "Open a project. I can't judge nothing."
        elif date > dt.date.today():
            text = "The future. Don't ruin it."
        else:
            text = self.story(date)
        self.message.setText(text)

    def story(self, date):
        day = [e for e in self.events if dt.date.fromtimestamp(e[1]) == date]
        worked = list(dict.fromkeys(p for _, _, kind, p in day if kind != "open"))
        turn = date.toordinal() % 3
        if not worked:
            opened = list(dict.fromkeys(e[3] for e in day))
            return LOOKED.format(names(opened)) if opened else LINES[0][turn]
        count, pushes = self.counts[date.isoformat()], sum(e[2] == "push" for e in day)
        done = counted(count, "save", "saves") + (f", {counted(pushes, 'push', 'pushes')}" if pushes else "")
        return f"{names(worked)}: {done}. {LINES[level(max(count, 1))][turn]}"

    def shift(self, months):
        year, month = divmod(self.year * 12 + self.month - 1 + months, 12)
        if 1 <= year <= 9999:
            self.year, self.month, self.day = year, month + 1, 1
            self.render()

    def flip(self):
        self.chart = not self.chart
        self.render()
        QTimer.singleShot(0, self, self.adjustSize)

    def devices(self):
        self.radio = radios()
        self.clock()

    def clock(self):
        now = dt.datetime.now()
        self.time.setText(f"{now:%H:%M}")
        self.date.setText(f"{now:%a %d %b}")
        self.device.setText(f"Wi-Fi {self.radio[0]}  BT {self.radio[1]}  {battery()}")

    def fall(self):
        for petal in self.petals:
            petal[1] = (petal[1] + petal[2]) % 1
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        w, h, step = self.width(), self.height(), 4  # corners are cut in steps, like the rest of the art
        for color, inset in ((pixel.theme["edge"], 0), (pixel.theme["panel"], 2)):
            if inset and not self.inside:  # see-through on the desktop
                p.setCompositionMode(QPainter.CompositionMode_Source)
            for i, cut in enumerate((4, 2, 1, 1)):
                for y in (i * step + inset, h - (i + 1) * step - inset):
                    p.fillRect(cut * step + inset, y, w - 2 * (cut * step + inset), step, QColor(color))
            p.fillRect(inset, 4 * step, w - 2 * inset, h - 8 * step, QColor(color))
        p.setCompositionMode(QPainter.CompositionMode_SourceOver)
        for x, y, _speed in self.petals:
            left, top = int(x * w) // step * step, int(y * h) // step * step
            p.fillRect(left, top, 2 * step, step, QColor(244, 143, 184, 110))
            p.fillRect(left + step, top + step, step, step, QColor(244, 143, 184, 80))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and not self.inside:
            self.windowHandle().startSystemMove()

    def moveEvent(self, _):
        if not self.inside:
            self.settings.setValue("pos", QPointF(self.pos()))

    def contextMenuEvent(self, event):
        if self.inside:
            return
        menu = QMenu(self)
        refresh, close = menu.addAction("Refresh"), menu.addAction("Turn off widget")
        choice = menu.exec(event.globalPos())
        if choice == close:
            apply(False)
            QApplication.quit()
        elif choice == refresh:
            self.events, self.seen = [], 0
            self.poll(animate=False)
            self.render()


def selftest():
    import tempfile
    assert [level(n) for n in (0, 1, 3, 8)] == [0, 1, 2, 3]
    app = QApplication([])
    with tempfile.TemporaryDirectory() as folder:
        activity.PATH = Path(folder) / "a.db"
        widget = Pond()
        for kind in ("open", "commit", "push"):
            activity.record(kind, "/x/athenaeum", kind)
        widget.poll()
        today = dt.date.today()
        assert widget.counts[today.isoformat()] == 1
        assert "athenaeum" in widget.story(today) and "athenaeum" in widget.last.text()
        assert widget.story(today).startswith("athenaeum: 1 save, 1 push.")
        assert widget.splash.kind == "push" and widget.splash.isVisible()
    widget.shift(-12)
    widget.flip()
    widget.flip()
    print("ok")


def main():
    app = QApplication(sys.argv)
    lock = QLockFile(str(Path.home() / ".athenaeum-pond.lock"))
    lock.setStaleLockTime(0)  # it runs for days: only a dead process makes the lock stale
    if not enabled():
        return 0
    if not lock.tryLock(3000):  # an older version takes a second to make way
        return 0  # already on the desktop
    widget = Pond()
    widget.show()
    return app.exec()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main())
