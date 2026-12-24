"""Pixel lettering and the pixel-style controls, drawn in code so no font file has to ship."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

# 5 x 7 letters: one character per row, its value (0-V, base 32) being the five pixels of that row
_ROWS = """A EHHVHHH B UHHUHHU C EHGGGHE D UHHHHHU E VGGUGGV F VGGUGGG G EHGNHHF H HHHVHHH I E44444E
J 72222IC K HIKOKIH L GGGGGGV M HRLLHHH N HHPLJHH O EHHHHHE P UHHUGGG Q EHHHLID R UHHUKIH S FGGE11U
T V444444 U HHHHHHE V HHHHHA4 W HHHLLLA X HHA4AHH Y HHA4444 Z V1248GV 0 EHJLPHE 1 4C4444E 2 EH1248V
3 V2421HE 4 26AIV22 5 VGU11HE 6 68GUHHE 7 V124888 8 EHHEHHE 9 EHHF12C . 00000CC , 00000C8 : 0CC0CC0
' 4480000 ! 4444404 ? EH12404 - 000V000 + 044V440 / 01248G0 % OP248J3 < 248G842 > 8421248 _ 000000V
( 2488842 ) 8422248""".split()
GLYPHS = {char: [int(row, 32) for row in rows] for char, rows in zip(_ROWS[::2], _ROWS[1::2])}

# The calendar's colours, matched to Athenaeum's light (False) and dark (True) themes.
THEMES = {
    False: {"text": "#1d2b33", "accent": "#1c746e", "pink": "#a8336a", "dim": "#8fa8a6", "hover": "#0d3d3a",
            "edge": "#9cc5c1", "panel": "#e6f7fbfa", "rim": "#5aa878", "leaf": "#93d1a3", "shine": "#bce6c2",
            "glass": "#8cffffff", "line": "#cfe0de"},
    True: {"text": "#e6eef0", "accent": "#8ff0e4", "pink": "#ffc2d9", "dim": "#5d7c84", "hover": "#ffffff",
           "edge": "#35505a", "panel": "#e61f3138", "rim": "#24593f", "leaf": "#3f8f5e", "shine": "#57ad74",
           "glass": "#a51f3138", "line": "#35505a"},
}
theme = dict(THEMES[False])


def use(dark):
    theme.update(THEMES[bool(dark)])


def shade(name):
    """A colour by its name in the current theme, or any other colour as given."""
    return QColor(theme.get(name, name))


def width(text, scale=2):
    return max(0, len(text) * 6 - 1) * scale


def draw(p, text, x, y, color, scale=2):
    color = shade(color)
    for i, char in enumerate(text.upper()):
        if char == " ":
            continue
        for row, bits in enumerate(GLYPHS.get(char, GLYPHS["?"])):
            for col in range(5):
                if bits & (16 >> col):
                    p.fillRect(x + (i * 6 + col) * scale, y + row * scale, scale, scale, color)


def wrap(text, room, scale=2):
    """Break text into lines of at most `room` screen pixels, splitting a word only if it is too long alone."""
    most = max(1, (room // scale + 1) // 6)
    lines = [""]
    for word in text.split(" "):
        joined = f"{lines[-1]} {word}" if lines[-1] else word
        if len(joined) <= most:
            lines[-1] = joined
            continue
        if lines[-1]:
            lines.append("")
        while len(word) > most:
            lines[-1], word = word[:most], word[most:]
            lines.append("")
        lines[-1] = word
    return lines


class Label(QWidget):
    """Wrapped pixel text. It takes the width its layout gives it and grows downwards."""
    def __init__(self, text="", color="text", scale=2, align=Qt.AlignLeft):
        super().__init__()
        self.color, self.scale, self.align, self._text = color, scale, align, ""
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setText(text)

    def text(self):
        return self._text

    def setText(self, text):
        self._text = text
        self.setAccessibleName(text)
        self.fit()
        self.update()

    def lines(self):
        return wrap(self._text, max(self.width(), 6 * self.scale), self.scale) if self._wraps() else [self._text]

    def _wraps(self):
        return " " in self._text and self.align == Qt.AlignLeft

    def fit(self):
        self.setFixedHeight(len(self.lines()) * 9 * self.scale)

    def minimumSizeHint(self):
        return QSize(0 if self._wraps() else width(self._text, self.scale), self.height())

    sizeHint = minimumSizeHint

    def resizeEvent(self, _):
        self.fit()

    def paintEvent(self, _):
        p = QPainter(self)
        for i, line in enumerate(self.lines()):
            x = (self.width() - width(line, self.scale)) // 2 if self.align == Qt.AlignCenter else 0
            draw(p, line, x, i * 9 * self.scale + self.scale, self.color, self.scale)


class Button(QAbstractButton):
    """A borderless button with a pixel caption."""
    def __init__(self, text, name, scale=2):
        super().__init__()
        self.scale = scale
        self.setText(text)
        self.setAccessibleName(name)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.TabFocus)

    def sizeHint(self):
        return QSize(max(14 * self.scale, width(self.text(), self.scale) + 12), 13 * self.scale)

    def paintEvent(self, _):
        p = QPainter(self)
        color = "hover" if self.underMouse() or self.hasFocus() else "accent"
        x = (self.width() - width(self.text(), self.scale)) // 2
        draw(p, self.text(), x, (self.height() - 7 * self.scale) // 2, color, self.scale)


class Switch(QAbstractButton):
    """An on/off switch inside the same pill as Athenaeum's other toolbar buttons, in either theme."""
    def __init__(self, text, on=False):
        super().__init__()
        self.setText(text)
        self.setCheckable(True)
        self.setChecked(on)
        self.setCursor(Qt.PointingHandCursor)

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 84, 32)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        hot = self.underMouse() or self.hasFocus()
        p.setPen(QColor("#3fa7a0") if hot else shade("line"))
        p.setBrush(shade("glass"))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 15, 15)
        p.setPen(shade("text"))
        p.drawText(self.rect().adjusted(16, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, self.text())
        x, y = self.width() - 52, (self.height() - 22) // 2
        p.setPen(Qt.NoPen)
        fill = shade("dim")
        if self.isChecked():
            fill = QLinearGradient(x, y, x + 44, y + 22)
            fill.setColorAt(0, QColor("#3fa7a0"))
            fill.setColorAt(1, QColor("#4b8fc4"))
        p.setBrush(fill)
        p.drawRoundedRect(x, y, 44, 22, 11, 11)
        p.setRenderHint(QPainter.Antialiasing, False)
        knob = x + (25 if self.isChecked() else 3)
        p.fillRect(knob + 2, y + 3, 12, 16, QColor("#ffffff"))  # a square pixel knob with cut corners
        p.fillRect(knob, y + 5, 16, 12, QColor("#ffffff"))
