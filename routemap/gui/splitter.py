"""
A splitter whose handles can be seen and grabbed on every platform.

The native handles are a hairline on macOS and nearly invisible on Windows; on
ODIN nobody could find the one between the route summary and the hop table.
These are 8 pixels wide with a short grip of dots in the middle, drawn in the
palette's mid colour so they follow light and dark mode.
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import QSplitter, QSplitterHandle

HANDLE_WIDTH = 8
DOTS, GAP, RADIUS = 5, 5.0, 1.3


class GripHandle(QSplitterHandle):
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self.palette().color(QPalette.Mid))
        centre = QPointF(self.width() / 2, self.height() / 2)
        horizontal = self.orientation() == Qt.Horizontal      # handle between left and right panes
        for i in range(DOTS):
            offset = (i - (DOTS - 1) / 2) * GAP
            point = centre + (QPointF(0, offset) if horizontal else QPointF(offset, 0))
            painter.drawEllipse(point, RADIUS, RADIUS)
        painter.end()


class GripSplitter(QSplitter):
    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self.setHandleWidth(HANDLE_WIDTH)
        self.setChildrenCollapsible(False)

    def createHandle(self):
        handle = GripHandle(self.orientation(), self)
        handle.setAccessibleName("Resize")
        return handle
