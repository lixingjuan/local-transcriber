"""Shared Codex tree visuals and motion for desktop sidebars."""

from PySide6.QtCore import (
    QByteArray, QCoreApplication, QEasingCurve, QModelIndex, QPersistentModelIndex, QPoint, QPointF,
    QRect, QRectF, QSize, Qt, QVariantAnimation,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QWheelEvent
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractScrollArea, QListWidget, QPushButton, QSplitter, QSplitterHandle, QStyle,
    QStyledItemDelegate, QStyleOptionButton, QStyleOptionViewItem, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)


TREE_ANIMATION_MS = 220
TREE_ROW_HEIGHT = 28
SIDEBAR_LAYOUT_MARGINS = (12, 12, 12, 8)
SIDEBAR_LAYOUT_SPACING = 7
SIDEBAR_HANDLE_WIDTH = 1
ROW_RADIUS = 10
ROW_HOVER = QColor(0, 0, 0, 13)
ROW_SELECTED = QColor(0, 0, 0, 20)
ROW_FOCUS = QColor(0, 0, 0, 54)
TEXT_PRIMARY = QColor("#303030")
TEXT_SECONDARY = QColor("#5f6368")


class SidebarLayout(QVBoxLayout):
    """Inset controls and list content while letting scrollbars reach the divider."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        _, top, _, bottom = SIDEBAR_LAYOUT_MARGINS
        self.setContentsMargins(0, top, 0, bottom)
        self.setSpacing(SIDEBAR_LAYOUT_SPACING)

    def add_controls(self) -> QVBoxLayout:
        left, _, right, _ = SIDEBAR_LAYOUT_MARGINS
        controls = QVBoxLayout()
        controls.setContentsMargins(left, 0, right, 0)
        controls.setSpacing(self.spacing())
        self.addLayout(controls)
        return controls

    def add_view(self, view: QAbstractScrollArea) -> None:
        left, _, right, _ = SIDEBAR_LAYOUT_MARGINS
        view.setViewportMargins(left, 0, right, 0)
        self.addWidget(view, 1)


class SidebarSplitterHandle(QSplitterHandle):
    """Keep the visible divider centered in its larger drag target."""

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if not self.splitter().draw_handle_divider:
            return
        painter = QPainter(self)
        painter.fillRect(self.width() // 2, 0, 1, self.height(), QColor("#cbd2d6"))


class SidebarSplitter(QSplitter):
    """Shared sidebar/content splitter with an honest, easy-to-hit divider."""

    def __init__(self, orientation: Qt.Orientation, parent=None) -> None:
        super().__init__(orientation, parent)
        self.setHandleWidth(SIDEBAR_HANDLE_WIDTH)
        self.draw_handle_divider = True

    def createHandle(self) -> QSplitterHandle:
        return SidebarSplitterHandle(self.orientation(), self)

    def divider_position(self) -> int:
        """Return the visible divider position in splitter coordinates."""
        handle = self.handle(1)
        return handle.geometry().x() + handle.width() // 2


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


TREE_ANIMATION_ROLE = Qt.ItemDataRole.UserRole + 10


class StickySectionHeader(QWidget):
    """Keep the innermost scrolled section visible until its rows leave the viewport."""

    def __init__(self, view) -> None:
        super().__init__(view.viewport())
        self.view = view
        self.index = QPersistentModelIndex()
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.hide()

    def sync(self) -> None:
        top = self.view.indexAt(QPoint()).siblingAtColumn(0)
        for heading in self.view.section_path(top):
            rect = self.view.visualRect(heading)
            if rect.isEmpty() or rect.top() >= 0:
                continue
            height = rect.height()
            y = self.view.visualRect(top).bottom() + 1
            offset = 0
            while 0 < y < min(height, self.parentWidget().height()):
                next_row = self.view.indexAt(QPoint(0, y)).siblingAtColumn(0)
                if not next_row.isValid() or heading not in self.view.section_path(next_row):
                    offset = y - height
                    break
                next_y = self.view.visualRect(next_row).bottom() + 1
                if next_y <= y:
                    break
                y = next_y
            self.index = QPersistentModelIndex(heading)
            self.setGeometry(0, offset, self.parentWidget().width(), height)
            self.setCursor(
                Qt.CursorShape.PointingHandCursor if self.view.section_is_clickable(heading)
                else Qt.CursorShape.ArrowCursor
            )
            if self.isHidden():
                self.show()
            self.raise_()
            self.update()
            return
        self.index = QPersistentModelIndex()
        self.hide()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#fafaf9"))
        if self.index.isValid():
            option = QStyleOptionViewItem()
            self.view.initViewItemOption(option)
            option.rect = self.rect()
            self.view.draw_section_header(painter, option, QModelIndex(self.index))
        painter.fillRect(0, self.height() - 1, self.width(), 1, QColor(0, 0, 0, 20))

    def mousePressEvent(self, event) -> None:
        event.accept()
        if self.index.isValid() and event.button() == Qt.MouseButton.LeftButton:
            self.view.activate_section_header(QModelIndex(self.index))

    def wheelEvent(self, event) -> None:
        viewport = self.parentWidget()
        forwarded = QWheelEvent(
            self.mapToParent(event.position()), event.globalPosition(), event.pixelDelta(),
            event.angleDelta(), event.buttons(), event.modifiers(), event.phase(), event.inverted(),
            event.source(), event.pointingDevice(),
        )
        QCoreApplication.sendEvent(viewport, forwarded)
        event.setAccepted(forwarded.isAccepted())


class StickySectionList(QListWidget):
    """A flat list whose rows can refer to an enclosing heading by row number."""

    section_role = Qt.ItemDataRole.UserRole + 11
    parent_section_role = Qt.ItemDataRole.UserRole + 12

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.sticky_header = StickySectionHeader(self)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        self.sticky_header.sync()

    def section_path(self, index):
        while index.isValid():
            button = self.indexWidget(index)
            if index.data(self.section_role) or (
                isinstance(button, TreeDisclosureButton) and button.isChecked()
            ):
                yield index
            parent_row = index.data(self.parent_section_role)
            if parent_row is None:
                break
            index = self.model().index(parent_row, 0)

    def section_is_clickable(self, index) -> bool:
        return isinstance(self.indexWidget(index), TreeDisclosureButton)

    def draw_section_header(self, painter, option, index) -> None:
        button = self.indexWidget(index)
        if isinstance(button, TreeDisclosureButton):
            button.draw(painter, option.rect)
        else:
            self.itemDelegateForIndex(index).paint(painter, option, index)

    def activate_section_header(self, index) -> None:
        button = self.indexWidget(index)
        if isinstance(button, TreeDisclosureButton):
            button.click()


class SidebarTreeDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index) -> QSize:
        progress = index.data(TREE_ANIMATION_ROLE)
        height = TREE_ROW_HEIGHT if progress is None else round(TREE_ROW_HEIGHT * float(progress))
        return QSize(super().sizeHint(option, index).width(), max(0, height))


class SidebarTree(QTreeWidget):
    """Keep row highlights continuous across the disclosure control and title."""

    animation_role = TREE_ANIMATION_ROLE

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setIndentation(16)
        self.setRootIsDecorated(False)
        self.setMouseTracking(True)
        self.setExpandsOnDoubleClick(False)
        self.setVerticalScrollMode(QTreeWidget.ScrollMode.ScrollPerPixel)
        self.setItemDelegate(SidebarTreeDelegate(self))
        self._animations: dict[int, QVariantAnimation] = {}
        self._target_expanded: dict[int, bool] = {}
        self._hovered_item: QTreeWidgetItem | None = None
        self.sticky_header = StickySectionHeader(self)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        self.sticky_header.sync()

    def section_path(self, index):
        while index.isValid():
            if self.isExpanded(index) and self.model().hasChildren(index):
                yield index
            index = index.parent()

    def section_is_clickable(self, index) -> bool:
        return True

    def draw_section_header(self, painter, option, index) -> None:
        self.drawRow(painter, option, index)

    def activate_section_header(self, index) -> None:
        item = self.itemFromIndex(index)
        self.set_item_expanded(item, False)

    def updateGeometries(self) -> None:
        super().updateGeometries()
        # QTreeView resets the viewport margins when it lays out its header.
        left, _, right, _ = SIDEBAR_LAYOUT_MARGINS
        self.setViewportMargins(left, 0, right, 0)

    def drawRow(self, painter, option, index):
        row = option.rect.adjusted(3, 1, -5, -1)
        row.setLeft(3)
        row.setRight(self.viewport().width() - 5)
        selected = self.selectionModel().isSelected(index)
        item = self.itemFromIndex(index)
        painter.save()
        progress = index.data(self.animation_role)
        if progress is not None:
            painter.setOpacity(float(progress))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_tree_row_background(
            painter, row, selected=selected,
            hovered=item is self._hovered_item,
        )

        folder = self.model().hasChildren(index)
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        depth = 0
        parent = index.parent()
        while parent.isValid():
            depth += 1
            parent = parent.parent()
        leading = row.left() + 8 + depth * self.indentation()
        if folder:
            icon_x = row.right() - 23 - depth * self.indentation() if rtl else leading
            expanded = self._target_expanded.get(id(item), self.isExpanded(index))
            draw_folder_icon(
                painter, QRectF(icon_x, row.center().y() - 8, 16, 16), expanded=expanded,
            )

        # Codex aligns a folder's immediate leaf children with the folder title.
        # Root leaves use that same title column; deeper levels add one indent.
        text_depth = depth if folder else max(0, depth - 1)
        text_leading = row.left() + 32 + text_depth * self.indentation()
        if rtl:
            label = QRectF(row.left() + 8, row.top(),
                           row.right() - 32 - text_depth * self.indentation() - row.left(), row.height())
        else:
            label = QRectF(text_leading, row.top(), row.right() - text_leading - 8, row.height())
        if index.data(Qt.ItemDataRole.CheckStateRole) is not None:
            check = QStyleOptionViewItem(option)
            self.itemDelegateForIndex(index).initStyleOption(check, index)
            check.rect = self.visualRect(index)
            check.rect = self.style().subElementRect(
                QStyle.SubElement.SE_ItemViewItemCheckIndicator, check, self,
            )
            check.state &= ~QStyle.StateFlag.State_HasFocus
            check.state |= (
                QStyle.StateFlag.State_On if check.checkState == Qt.CheckState.Checked
                else QStyle.StateFlag.State_Off
            )
            self.style().drawPrimitive(
                QStyle.PrimitiveElement.PE_IndicatorItemViewItemCheck, check, painter, self,
            )
            if rtl:
                label.setRight(min(label.right(), check.rect.left() - 6))
            else:
                label.setLeft(max(label.left(), check.rect.right() + 6))
        font = QFont(option.font)
        font.setWeight(QFont.Weight.DemiBold if selected else QFont.Weight.Normal)
        painter.setFont(font)
        painter.setPen(TEXT_PRIMARY if selected or folder else QColor("#494949"))
        trailing = index.siblingAtColumn(1).data()
        alignment = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        if trailing:
            width = painter.fontMetrics().horizontalAdvance(trailing)
            edge = row.left() + 8 if rtl else row.right() - 8 - width
            count = QRectF(edge, row.top(), width, row.height())
            painter.setPen(TEXT_SECONDARY)
            painter.drawText(count, Qt.AlignmentFlag.AlignCenter, trailing)
            if rtl:
                label.setLeft(count.right() + 8)
            else:
                label.setRight(count.left() - 8)
            painter.setPen(TEXT_PRIMARY if selected or folder else QColor("#494949"))
        title = painter.fontMetrics().elidedText(index.data(), Qt.TextElideMode.ElideRight, max(0, int(label.width())))
        painter.drawText(label, alignment | Qt.AlignmentFlag.AlignVCenter, title)
        painter.restore()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        item = self.itemAt(event.position().toPoint())
        if item is not self._hovered_item:
            self._hovered_item = item
            self.viewport().update()
        clickable = item is not None and (
            item.childCount() > 0 or item.data(0, Qt.ItemDataRole.UserRole) is not None
        )
        self.viewport().setCursor(
            Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor
        )
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._hovered_item = None
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        self.viewport().update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        item = self.itemAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and item is not None and item.childCount():
            current = self._target_expanded.get(id(item), item.isExpanded())
            self.set_item_expanded(item, not current, animated=True)
            event.accept()
            return
        super().mousePressEvent(event)

    def stop_tree_animations(self) -> None:
        for animation in self._animations.values():
            animation.stop()
            animation.deleteLater()
        self._animations.clear()
        self._target_expanded.clear()
        self._hovered_item = None

    def finish_tree_animations(self) -> None:
        for animation in list(self._animations.values()):
            animation.setCurrentTime(animation.duration())

    def set_item_expanded(
        self, item: QTreeWidgetItem, expanded: bool, *, animated: bool = True,
    ) -> None:
        """Toggle a folder with Codex's simultaneous height/opacity transition."""
        key = id(item)
        previous = self._animations.pop(key, None)
        if previous is not None:
            previous.stop()
            previous.deleteLater()

        was_expanded = item.isExpanded()
        if expanded:
            item.setExpanded(True)
        descendants = self._visible_descendants(item)
        current = 1.0 if was_expanded else 0.0
        if descendants:
            stored = descendants[0].data(0, self.animation_role)
            if stored is not None:
                current = float(stored)
        target = 1.0 if expanded else 0.0
        self._target_expanded[key] = expanded
        self.viewport().update(self.visualItemRect(item))

        if not animated or not descendants or abs(target - current) < 0.001:
            item.setExpanded(expanded)
            for child in descendants:
                child.setData(0, self.animation_role, None)
                child.setSizeHint(0, QSize())
            self._target_expanded.pop(key, None)
            self.doItemsLayout()
            return

        animation = QVariantAnimation(self)
        animation.setStartValue(current)
        animation.setEndValue(target)
        animation.setDuration(max(1, round(TREE_ANIMATION_MS * abs(target - current))))
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animations[key] = animation

        def resize_rows(value: float) -> None:
            fraction = float(value)
            for child in descendants:
                child.setData(0, self.animation_role, fraction)
                child.setSizeHint(0, QSize(-1, max(0, round(TREE_ROW_HEIGHT * fraction))))
            self.doItemsLayout()
            self.viewport().update()

        def finish() -> None:
            if not expanded:
                item.setExpanded(False)
            for child in descendants:
                child.setData(0, self.animation_role, None)
                child.setSizeHint(0, QSize())
            self._animations.pop(key, None)
            self._target_expanded.pop(key, None)
            self.doItemsLayout()
            self.viewport().update()
            animation.deleteLater()

        animation.valueChanged.connect(resize_rows)
        animation.finished.connect(finish)
        resize_rows(current)
        animation.start()

    @staticmethod
    def _visible_descendants(item: QTreeWidgetItem) -> list[QTreeWidgetItem]:
        result: list[QTreeWidgetItem] = []

        def collect(parent: QTreeWidgetItem) -> None:
            for index in range(parent.childCount()):
                child = parent.child(index)
                if child.isHidden():
                    continue
                result.append(child)
                if child.isExpanded():
                    collect(child)

        collect(item)
        return result


class TreeDisclosureButton(QPushButton):
    """A full-width Codex folder row used by the listening tree."""

    def __init__(self, title: str = "", parent=None, *, depth: int = 0) -> None:
        super().__init__(parent)
        self._title = title
        self._indent = depth * 16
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
            self.draw(
                painter, self.rect(), hovered=bool(option.state & QStyle.StateFlag.State_MouseOver),
                focused=self._show_focus_ring,
            )
        finally:
            painter.end()

    def draw(self, painter, rect, *, hovered: bool = False, focused: bool = False) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        row = rect.adjusted(3, 1, -5, -1)
        draw_tree_row_background(painter, row, hovered=hovered, focused=focused)
        rtl = self.layoutDirection() == Qt.LayoutDirection.RightToLeft
        icon_x = row.right() - 23 - self._indent if rtl else row.left() + 8 + self._indent
        draw_folder_icon(
            painter, QRectF(icon_x, row.center().y() - 8, 16, 16), expanded=self.isChecked(),
        )
        label = row.adjusted(32 + self._indent if not rtl else 8, 0,
                             -8 if not rtl else -32 - self._indent, 0)
        font = QFont(self.font())
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.Normal)
        painter.setFont(font)
        painter.setPen(TEXT_PRIMARY)
        visible = painter.fontMetrics().elidedText(
            self._title, Qt.TextElideMode.ElideRight, max(0, label.width())
        )
        alignment = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        painter.drawText(label, alignment | Qt.AlignmentFlag.AlignVCenter, visible)
