"""Pond Calendar: a desktop widget showing what Athenaeum saw you do each day.

Opened by Athenaeum's Calendar button. Self-check: python pond_widget.py --selftest"""
import calendar, ctypes, datetime as dt, math, os, random, sqlite3, subprocess, sys, time
from collections import Counter
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QLockFile, QPointF, QRectF, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QApplication, QGridLayout, QHBoxLayout, QLabel,
                               QMenu, QPushButton, QVBoxLayout, QWidget)

import activity

LINES = [["The fish thought you died.", "Zero. The water is bored.", "Did the keyboard bite you?"],
         ["One lily pad. Calm down, hero.", "You did a thing. Singular.", "Back. Technically."],
         ["A koi. Even it looks surprised.", "Suspiciously competent.", "Look who found the keyboard."],
         ["Full blossom. Who wrote it for you?", "Okay, show-off.", "Who gave you the coffee?"]]


LAST = ["Last seen poking {0}, {1}. It may never recover.",
        "{0}, {1}. Your most recent victim.",
        "You left {0} {1}. It noticed."]
WORKED = [["You bothered {0}.", "{0} had to put up with you.", "Today’s casualty: {0}."],
          ["{n} projects: {0}. Commitment issues?", "{0}. Finishing one was too easy?",
           "You juggled {0}. Badly, probably."]]
LOOKED = "You opened {0}, stared at it, and left. Beautiful work."


def names(projects):
    return ", ".join(os.path.basename(p) or p for p in projects)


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


class Day(QPushButton):
    def __init__(self, number, count, pick):
        super().__init__(str(number))
        self.level = level(count)
        self.setFixedSize(38, 34)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(f"Day {number}, {count} saves and commits")
        self.clicked.connect(lambda: pick(number))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        if self.level:
            r = 9 + self.level * 2.5
            p.setBrush(QColor("#3f8f5e"))
            p.drawPie(int(19 - r), int(17 - r), int(2 * r), int(2 * r), 20 * 16, 320 * 16)
        if self.level == 3:
            p.setBrush(QColor("#f48fb8"))
            for dx, dy in ((0, -5), (5, -1), (3, 5), (-3, 5), (-5, -1)):
                p.drawEllipse(QPointF(30 + dx * .8, 8 + dy * .8), 3.5, 3.5)
        p.setPen(QColor("#eefaf8" if self.isEnabled() else "#55757c"))
        p.drawText(self.rect(), Qt.AlignCenter, self.text())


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
    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnBottomHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedWidth(340)
        self.settings = QSettings("Athenaeum", "PondCalendar")
        self.events, self.seen, self.splash = [], 0, Splash()
        today = dt.date.today()
        self.year, self.month, self.day, self.chart = today.year, today.month, today.day, False
        self.petals = [[random.random(), random.random(), random.uniform(.002, .006)] for _ in range(8)]
        self.setStyleSheet("QLabel{color:#eefaf8} QPushButton{border:0;background:transparent;color:#8ff0e4;"
                           "font-size:15px;min-height:28px} QPushButton:focus{border:1px solid #8ff0e4}")
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 16)
        self.year_label, self.month_button, self.message = QLabel(), QPushButton(), QLabel()
        self.last = QLabel(wordWrap=True)
        self.last.setStyleSheet("color:#8ff0e4;font-size:13px")
        for middle, step in ((self.year_label, 12), (self.month_button, 1)):
            row = QHBoxLayout()
            for text, delta in (("‹", -step), ("›", step)):
                arrow = QPushButton(text)
                arrow.setAccessibleName(("Previous " if delta < 0 else "Next ") + ("year" if step == 12 else "month"))
                arrow.clicked.connect(lambda _=False, d=delta: self.shift(d))
                row.addWidget(arrow)
            row.insertWidget(1, middle, 1, Qt.AlignCenter)
            root.addLayout(row)
        self.month_button.clicked.connect(self.flip)
        self.grid = QGridLayout()
        self.grid.setSpacing(3)
        root.addLayout(self.grid)
        self.message.setWordWrap(True)
        self.message.setMinimumHeight(44)
        self.message.setStyleSheet("color:#ffc2d9;font-size:15px")
        root.addWidget(self.message)
        root.addWidget(self.last)
        self.status = QLabel()
        root.addWidget(self.status)
        for ms, job in ((60, self.fall), (1000, self.clock), (30000, self.devices), (1000, self.poll)):
            timer = QTimer(self)
            timer.timeout.connect(job)
            timer.start(ms)
        self.devices()
        self.poll(animate=False)
        self.render()
        screen = QApplication.primaryScreen().availableGeometry()
        self.move(self.settings.value("pos", QPointF(screen.right() - 360, screen.top() + 20)).toPoint())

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
            if fresh:
                self.splash.play("push" if "push" in fresh else "commit", self.frameGeometry())

    def render(self):
        while self.grid.count():
            self.grid.takeAt(0).widget().deleteLater()
        self.year_label.setText(str(self.year))
        self.month_button.setText(calendar.month_name[self.month])
        days = calendar.monthrange(self.year, self.month)[1]
        self.counts = Counter(dt.date.fromtimestamp(when).isoformat()
                              for _, when, kind, _ in self.events if kind in ("commit", "save"))
        if self.events:
            _, when, _, project = max(self.events, key=lambda e: e[1])
            self.last.setText(LAST[dt.date.today().toordinal() % 3].format(names([project]), ago(when)))
        counts = [self.counts[f"{self.year}-{self.month:02}-{d:02}"] for d in range(1, days + 1)]
        if self.chart:
            weeks = [sum(counts[i:i + 7]) for i in range(0, days, 7)]
            top = max(weeks + [1])
            for i, total in enumerate(weeks):
                bar = QLabel()
                bar.setFixedSize(34, 4 + total * 120 // top)
                bar.setStyleSheet("background:#5cc4bd;border-radius:6px")
                self.grid.addWidget(bar, 0, i, Qt.AlignBottom)
                self.grid.addWidget(QLabel(str(total)), 1, i, Qt.AlignCenter)
            self.message.setText(f"{sum(counts)} saves and commits on {sum(map(bool, counts))} days. "
                                 + ("Impressive. Nothing." if not sum(counts) else "Don’t get smug."))
            return
        for col, name in enumerate(["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]):
            self.grid.addWidget(QLabel(name), 0, col, Qt.AlignCenter)
        first, today = dt.date(self.year, self.month, 1).weekday(), dt.date.today()
        for number, count in enumerate(counts, 1):
            button = Day(number, count, self.pick)
            button.setEnabled(dt.date(self.year, self.month, number) <= today)
            self.grid.addWidget(button, 1 + (first + number - 1) // 7, (first + number - 1) % 7)
        self.day = min(self.day, days)
        self.pick(self.day)

    def pick(self, number):
        self.day = number
        date = dt.date(self.year, self.month, number)
        if not self.events:
            text = "Open a project in Athenaeum. I can’t judge nothing."
        elif date > dt.date.today():
            text = "The future. Don’t ruin it yet."
        else:
            text = self.story(date)
        self.message.setText(f"{date:%a} {number}: {text}")

    def story(self, date):
        day = [e for e in self.events if dt.date.fromtimestamp(e[1]) == date]
        worked = list(dict.fromkeys(p for _, _, kind, p in day if kind != "open"))
        turn = date.toordinal() % 3
        if not worked:
            opened = list(dict.fromkeys(e[3] for e in day))
            return LOOKED.format(names(opened)) if opened else LINES[0][turn]
        count, pushes = self.counts[date.isoformat()], sum(e[2] == "push" for e in day)
        line = WORKED[len(worked) > 1][turn].format(names(worked), n=len(worked))
        return f"{line} {count} saves and commits, {pushes} push{"es" * (pushes != 1)}. {LINES[level(max(count, 1))][turn]}"

    def shift(self, months):
        year, month = divmod(self.year * 12 + self.month - 1 + months, 12)
        if 1 <= year <= 9999:
            self.year, self.month, self.day = year, month + 1, 1
            self.render()

    def flip(self):
        self.chart = not self.chart
        self.render()
        self.adjustSize()

    def devices(self):
        self.radio = radios()
        self.clock()

    def clock(self):
        now = dt.datetime.now()
        self.status.setText(f"<span style='font-size:24px'>{now:%H:%M}</span>  {now:%a %d %b}<br>"
                            f"Wi-Fi {self.radio[0]}  ·  Bluetooth {self.radio[1]}  ·  Battery {battery()}")

    def fall(self):
        for petal in self.petals:
            petal[1] = (petal[1] + petal[2]) % 1
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QColor("#3d7a80"))
        p.setBrush(QColor(13, 42, 54, 225))
        p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 26, 26)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(244, 143, 184, 90))
        for x, y, _speed in self.petals:
            p.drawEllipse(QPointF(x * self.width(), y * self.height()), 4, 2.5)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.windowHandle().startSystemMove()

    def moveEvent(self, _):
        self.settings.setValue("pos", QPointF(self.pos()))

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        refresh, close = menu.addAction("Refresh"), menu.addAction("Quit")
        choice = menu.exec(event.globalPos())
        if choice == close:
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
        assert widget.splash.kind == "push" and widget.splash.isVisible()
    widget.shift(-12)
    widget.flip()
    widget.flip()
    print("ok")


def main():
    app = QApplication(sys.argv)
    lock = QLockFile(str(Path.home() / ".athenaeum-pond.lock"))
    lock.setStaleLockTime(0)  # it runs for days: only a dead process makes the lock stale
    if not lock.tryLock(0):
        return 0  # already on the desktop
    widget = Pond()
    widget.show()
    return app.exec()


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        sys.exit(main())
