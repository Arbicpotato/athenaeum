"""Drag a box to select several rows. Dragging a file's name still drags the file."""
from PySide6.QtCore import QEvent, QItemSelection, QItemSelectionModel, QObject, QPoint, QRect, Qt
from PySide6.QtWidgets import QApplication, QRubberBand


class Band(QObject):
    def __init__(self, view):
        super().__init__(view)
        self.view, self.start, self.base = view, None, QItemSelection()
        self.box = QRubberBand(QRubberBand.Rectangle, view.viewport())
        view.viewport().installEventFilter(self)

    def on_name(self, pos):
        """True when the pointer is on a row's icon or name."""
        index = self.view.indexAt(pos)
        if not index.isValid() or index.column() != 0:
            return False
        width = self.view.fontMetrics().horizontalAdvance(str(index.data())) + 40  # icon and padding
        return pos.x() <= self.view.visualRect(index).left() + width

    def eventFilter(self, obj, e):
        kind = e.type()
        if kind == QEvent.MouseButtonPress and e.button() == Qt.LeftButton:
            pos = e.position().toPoint()
            self.start = None if self.on_name(pos) else pos
            keep = e.modifiers() & Qt.ControlModifier
            self.base = QItemSelection(self.view.selectionModel().selection()) if keep else QItemSelection()
        elif kind == QEvent.MouseMove and self.start is not None and e.buttons() & Qt.LeftButton:
            pos = e.position().toPoint()
            if self.box.isVisible() or (pos - self.start).manhattanLength() >= QApplication.startDragDistance():
                area = QRect(self.start, pos).normalized()
                self.box.setGeometry(area)
                self.box.show()
                self.select(area)
                return True
        elif kind == QEvent.MouseButtonRelease:
            self.start = None
            self.box.hide()
        return False

    def select(self, area):
        view, model = self.view, self.view.model()
        picked = QItemSelection()
        index = view.indexAt(QPoint(1, max(area.top(), 0)))
        while index.isValid() and view.visualRect(index).top() <= area.bottom():
            picked.select(index, index.siblingAtColumn(model.columnCount(index.parent()) - 1))
            index = view.indexBelow(index)
        flags = QItemSelectionModel.ClearAndSelect
        picked.merge(self.base, QItemSelectionModel.Select)
        view.selectionModel().select(picked, flags)
