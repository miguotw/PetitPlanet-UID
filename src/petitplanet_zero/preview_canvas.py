"""Draw a privacy-filtered layout or an explicitly chosen local sample."""

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .gui_monitor import PreviewLayout


class PreviewCanvas(QWidget):
    selection_changed = Signal(object)

    def __init__(self, placeholder: str, *, editable: bool = False, parent=None):
        super().__init__(parent)
        self.setMinimumSize(180, 200 if editable else 138)
        self.placeholder = placeholder
        self.editable = editable
        self.source: QImage | PreviewLayout | None = None
        self.selection: tuple[float, float, float, float] | None = None
        self._anchor: QPointF | None = None
        self._drag: QRectF | None = None
        if editable:
            self.setCursor(Qt.CursorShape.CrossCursor)

    def set_source(self, source: QImage | PreviewLayout | None) -> None:
        self.source = source
        self._anchor = self._drag = None
        self.update()

    def set_selection(self, bounds: tuple[float, float, float, float] | None) -> None:
        self.selection = bounds
        self.update()

    def frame_rect(self) -> QRectF:
        if self.source is None:
            return QRectF()
        size = self.source.size() if isinstance(self.source, QImage) else QSize(*self.source.size)
        available = self.rect().adjusted(6, 6, -6, -6)
        fitted = size.scaled(available.size(), Qt.AspectRatioMode.KeepAspectRatio)
        x = available.x() + (available.width() - fitted.width()) / 2
        y = available.y() + (available.height() - fitted.height()) / 2
        return QRectF(x, y, fitted.width(), fitted.height())

    @staticmethod
    def _position(frame: QRectF, bounds: tuple[float, float, float, float]) -> QRectF:
        x, y, w, h = bounds
        return QRectF(frame.x() + x * frame.width(), frame.y() + y * frame.height(),
                      w * frame.width(), h * frame.height())

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#10141c"))
        frame = self.frame_rect()
        if frame.isEmpty():
            painter.setPen(QColor("#aab7c8"))
            painter.drawText(self.rect().adjusted(12, 6, -12, -6),
                             Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.placeholder)
            return
        painter.setClipRect(frame)
        if isinstance(self.source, QImage):
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(frame, self.source)
        else:
            painter.fillRect(frame, QColor("#202938"))
            badge = self._position(frame, self.source.bounds)
            painter.fillRect(badge, QColor("#30534f"))
            painter.setPen(QPen(QColor("#76dbc7"), 1))
            painter.drawRect(badge)
            font = QFont(painter.font())
            font.setPixelSize(12)
            painter.setFont(font)
            metrics = painter.fontMetrics()
            label_width = min(metrics.horizontalAdvance(self.source.phrase) + 12, max(0, int(frame.width()) - 8))
            label_height = metrics.height() + 4
            x = max(frame.left() + 4, min(badge.left(), frame.right() - label_width - 4))
            y = badge.top() - label_height - 2
            if y < frame.top() + 2:
                y = badge.bottom() + 2
            label = QRectF(x, y, label_width, label_height)
            painter.fillRect(label, QColor("#30534f"))
            painter.setPen(QColor("#dbfaf3"))
            text = metrics.elidedText(self.source.phrase, Qt.TextElideMode.ElideRight, max(0, label_width - 12))
            painter.drawText(label, Qt.AlignmentFlag.AlignCenter, text)

        box = self._drag if self._drag is not None else (
            self._position(frame, self.selection) if self.selection is not None else None)
        if box is not None:
            painter.fillRect(box, QColor(20, 172, 148, 42))
            painter.setPen(QPen(QColor("#34e5c8"), 2))
            painter.drawRect(box)

    def mousePressEvent(self, event) -> None:
        if self.editable and event.button() == Qt.MouseButton.LeftButton and self.frame_rect().contains(event.position()):
            self._anchor = event.position()
            self._drag = QRectF(self._anchor, self._anchor)
            self.update()

    def mouseMoveEvent(self, event) -> None:
        if self._anchor is not None:
            self._drag = QRectF(self._anchor, event.position()).normalized().intersected(self.frame_rect())
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._anchor is None:
            return
        frame = self.frame_rect()
        box = QRectF(self._anchor, event.position()).normalized().intersected(frame)
        self._anchor = self._drag = None
        if box.width() >= 3 and box.height() >= 3:
            left = round((box.left() - frame.left()) / frame.width(), 6)
            top = round((box.top() - frame.top()) / frame.height(), 6)
            width = min(round(box.width() / frame.width(), 6), 1 - left)
            height = min(round(box.height() / frame.height(), 6), 1 - top)
            self.set_selection((left, top, width, height))
            self.selection_changed.emit(self.selection)
        self.update()
