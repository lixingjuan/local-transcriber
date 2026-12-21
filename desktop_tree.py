"""Shared Codex tree visuals and motion for desktop sidebars."""

from PySide6.QtCore import QByteArray, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QPushButton, QStyle, QStyleOptionButton


TREE_ANIMATION_MS = 220
TREE_ROW_HEIGHT = 28
ROW_RADIUS = 10
ROW_HOVER = QColor(0, 0, 0, 13)
ROW_SELECTED = QColor(0, 0, 0, 20)
ROW_FOCUS = QColor(0, 0, 0, 54)
TEXT_PRIMARY = QColor("#303030")
TEXT_SECONDARY = QColor("#5f6368")

# These are the original 16 px folder assets bundled with Codex/ChatGPT.
_FOLDER_CLOSED_SVG = b'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">
<path fill="#5f6368" fill-rule="evenodd" d="M5.6 2.2c0.35 0 0.7 0.1 1 0.3l1.325 0.8875c0.1375 0.1 0.3125 0.15 0.475 0.15h3.8c1.25 0 2.2625 1.0125 2.2625 2.2625v5.6625c0 1.2875-1.0375 2.3375-2.325 2.3375h-8.275c-1.2875 0-2.325-1.05-2.325-2.3375v-6.925c0-1.2875 1.0375-2.3375 2.325-2.3375h1.7375zM13.5375 7.8h-11.075v3.6625c0 0.775 0.625 1.4 1.4 1.4h8.275c0.775 0 1.4-0.625 1.4-1.4v-3.6625zM2.4625 6.8625h11.075v-1.0625c0-0.7375-0.6-1.3375-1.3375-1.3375h-3.8c-0.35 0-0.7-0.1-1-0.3l-1.325-0.8875c-0.1375-0.0875-0.3125-0.1375-0.475-0.1375h-1.7375c-0.775 0-1.4 0.625-1.4 1.4v2.325z"/>
</svg>'''
_FOLDER_OPEN_SVG = b'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">
<path fill="#5f6368" fill-rule="evenodd" d="M4.8125 2.1375c0.5 0 1 0.1625 1.4125 0.4625l0.85 0.6125c0.225 0.175 0.5 0.2625 0.7875 0.2625h3.525c0.625 0 1.175 0.2 1.5875 0.5875 0.4 0.3875 0.6375 0.9125 0.75 1.4875 0.05 0.2125 0.125 0.5375 0.1875 0.8125 0.0125 0.0625 0.025 0.125 0.0375 0.175h0.1625c0.9375 0 1.55 0.9875 1.1125 1.825l-1.95 3.8125c-0.4125 0.8-1.225 1.3-2.125 1.3h-7.65c-1.2 0-2.075-0.9625-2.125-2.025l0 0-0.65-6.8625 0-0.025v-0.025c0-1.325 1.075-2.4 2.3875-2.4h1.7zM5.1625 7.5875c-0.4875 0-0.9375 0.2625-1.175 0.6875l-1.425 2.55c-0.4 0.7125 0.1125 1.6 0.9375 1.6h7.65c0.5 0 0.9625-0.2875 1.1875-0.725l1.9625-3.8125c0.0625-0.1375-0.0375-0.3-0.1875-0.3h-8.95zM3.1125 3.1875c-0.725 0-1.325 0.6-1.3375 1.3375l0.45 4.75 0.85-1.525c0.425-0.75 1.225-1.2125 2.0875-1.2125h7.7125c-0.0625-0.2625-0.125-0.5625-0.175-0.775-0.0875-0.4375-0.25-0.7375-0.45-0.9375-0.2-0.175-0.4625-0.3-0.8625-0.3h-3.525c-0.5125 0-1-0.1625-1.4125-0.4625l-0.85-0.6125c-0.225-0.175-0.5-0.2625-0.7875-0.2625h-1.7z"/>
</svg>'''
_FOLDER_RENDERERS = {
    False: QSvgRenderer(QByteArray(_FOLDER_CLOSED_SVG)),
    True: QSvgRenderer(QByteArray(_FOLDER_OPEN_SVG)),
}


def draw_tree_row_background(
    painter: QPainter, rect: QRect, *, selected: bool = False,
    hovered: bool = False, focused: bool = False,
) -> None:
    """Paint the quiet, full-row feedback used by Codex sidebars."""
    if selected or hovered:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ROW_SELECTED if selected else ROW_HOVER)
        painter.drawRoundedRect(rect, ROW_RADIUS, ROW_RADIUS)
    if focused:
        painter.setPen(QPen(ROW_FOCUS, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(rect.adjusted(0, 0, -1, -1), ROW_RADIUS, ROW_RADIUS)


def draw_disclosure_chevron(
    painter: QPainter, center: QPointF, expanded: bool, *, rtl: bool = False,
) -> None:
    painter.setPen(QPen(TEXT_SECONDARY, 1.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    x, y = center.x(), center.y()
    if expanded:
        points = [QPointF(x - 3, y - 1.5), QPointF(x, y + 1.5), QPointF(x + 3, y - 1.5)]
    else:
        direction = -1 if rtl else 1
        points = [
            QPointF(x - 1.5 * direction, y - 3), QPointF(x + 1.5 * direction, y),
            QPointF(x - 1.5 * direction, y + 3),
        ]
    painter.drawPolyline(points)


def draw_folder_icon(painter: QPainter, rect: QRectF, *, expanded: bool = False) -> None:
    """Render Codex's bundled closed/open folder asset at its native geometry."""
    _FOLDER_RENDERERS[expanded].render(painter, rect)


class TreeDisclosureButton(QPushButton):
    """A full-width Codex folder row used by the listening tree."""

    def __init__(self, title: str = "", parent=None) -> None:
        super().__init__(parent)
        self._title = title
        self._show_focus_ring = False
        self.setCheckable(True)
        self.setFlat(True)
        # Match CSS :focus-visible: mouse clicks do not leave a focus ring,
        # while keyboard tab navigation can still expose one.
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(TREE_ROW_HEIGHT)
        self.setText(title)  # Keep the accessible/native text API meaningful.

    def setTitle(self, title: str) -> None:
        self._title = title
        self.setText(title)
        self.update()

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(hint.width(), TREE_ROW_HEIGHT)

    def focusInEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._show_focus_ring = event.reason() in {
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        }
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._show_focus_ring = False
        super().focusOutEvent(event)

    def paintEvent(self, _event) -> None:  # type: ignore[no-untyped-def]
        option = QStyleOptionButton()
        self.initStyleOption(option)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            row = self.rect().adjusted(3, 1, -5, -1)
            draw_tree_row_background(
                painter, row,
                hovered=bool(option.state & QStyle.StateFlag.State_MouseOver),
                focused=self._show_focus_ring,
            )
            rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            icon_x = row.right() - 23 if rtl else row.left() + 8
            draw_folder_icon(
                painter, QRectF(icon_x, row.center().y() - 8, 16, 16), expanded=self.isChecked(),
            )
            label = row.adjusted(32 if not rtl else 8, 0, -8 if not rtl else -32, 0)
            font = QFont(self.font())
            font.setPixelSize(13)
            font.setWeight(QFont.Weight.Normal)
            painter.setFont(font)
            painter.setPen(TEXT_PRIMARY)
            visible = painter.fontMetrics().elidedText(
                self._title, Qt.TextElideMode.ElideRight, label.width()
            )
            alignment = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
            painter.drawText(label, alignment | Qt.AlignmentFlag.AlignVCenter, visible)
        finally:
            painter.end()
