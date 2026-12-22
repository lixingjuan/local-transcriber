"""Vocabulary relation map for the desktop word detail pane."""

import sqlite3
from html import escape
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QTextOption
from PySide6.QtWidgets import (
    QComboBox, QFrame, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel,
    QPushButton, QVBoxLayout, QWidget,
)

from wordnet_graph import WordNetGraph


RELATIONS = (
    ("synonym", "同义词", "#676083", "#eeebf4", "#b8aecb"),
    ("similar", "近义词", "#806939", "#f4efe4", "#c5b48c"),
    ("antonym", "反义词", "#8a6462", "#f4eeee", "#cdb4b2"),
    ("derivation", "派生词", "#4d7163", "#eaf1ed", "#a9c1b6"),
    ("phrase", "词汇短语", "#4f6c82", "#eaf0f5", "#aebfd0"),
    ("family", "词族", "#287858", "#e5f4ec", "#a9cdb8"),
    ("spelling", "形近词", "#755493", "#f3ebf9", "#ccb6e0"),
    ("collocation", "搭配", "#226b96", "#e7f2fd", "#a9cce3"),
)
PARTS_OF_SPEECH = {"n": "名词", "v": "动词", "a": "形容词", "s": "形容词", "r": "副词", "phrase": "搭配"}
POS_ABBREVIATIONS = {"n": "n.", "v": "v.", "a": "adj.", "s": "adj.", "r": "adv."}


class VocabularyComboBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor("#696b73"), 1.3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        x, y = self.width() - 13, self.height() / 2
        path = QPainterPath(QPointF(x - 3.5, y - 1.5))
        path.lineTo(x, y + 2)
        path.lineTo(x + 3.5, y - 1.5)
        painter.drawPath(path)
        painter.end()


class InlineGraphView(QGraphicsView):
    width_changed = Signal()
    word_clicked = Signal(str)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self.width_changed.emit()

    def wheelEvent(self, event):
        if event.angleDelta().y() or event.pixelDelta().y():
            event.ignore()  # Let the word detail page scroll through the graph.
        else:
            super().wheelEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            for item in self.items(event.position().toPoint()):
                target = item.data(0)
                if target:
                    self.word_clicked.emit(target)
                    event.accept()
                    return
        super().mouseReleaseEvent(event)


class WordNetPane(QWidget):
    related_word_requested = Signal(str, str)
    back_requested = Signal()
    sense_changed = Signal()

    def __init__(self, dataset=None, *, show_heading=True):
        super().__init__()
        self.dataset = dataset if dataset is not None else WordNetGraph()
        self.eudic_wordmap = None
        self.word = ""
        self.sense_id = None
        self.targets = {}
        self.groups = {}
        self.dirty = True
        self.setObjectName("vocabMapCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4 if not show_heading else 14, 0, 4)
        layout.setSpacing(9)
        controls = QHBoxLayout()
        if show_heading:
            dictionary = QLabel("词典")
            dictionary.setObjectName("vocabSecondary")
            controls.addWidget(dictionary)
            heading = QLabel("联想图谱")
            heading.setObjectName("vocabSectionHeading")
            controls.addWidget(heading)
        controls.addStretch()
        self.back = QPushButton("‹  返回上一词")
        self.back.setObjectName("vocabSmallAction")
        self.back.clicked.connect(self.back_requested)
        self.back.hide()
        self.senses = VocabularyComboBox()
        self.senses.setObjectName("vocabSensePicker")
        self.senses.setAccessibleName("单词义项")
        self.senses.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.senses.currentIndexChanged.connect(self._draw)
        controls.addWidget(self.back)
        layout.addLayout(controls)
        layout.addWidget(self.senses)

        self.definition = QLabel()
        self.definition.setObjectName("vocabSecondary")
        self.definition.setTextFormat(Qt.TextFormat.PlainText)
        self.definition.setWordWrap(True)
        layout.addWidget(self.definition)
        self.scene = QGraphicsScene(self)
        self.view = InlineGraphView(self.scene)
        self.view.setObjectName("vocabGraph")
        self.view.setAccessibleName("词汇关系图")
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.view.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.word_clicked.connect(self._follow, Qt.ConnectionType.QueuedConnection)
        self.resize_timer = QTimer(self)
        self.resize_timer.setSingleShot(True)
        self.resize_timer.timeout.connect(self._draw_graph)
        self.view.width_changed.connect(lambda: self.resize_timer.start(0))
        layout.addWidget(self.view)

        self.study_sources = QLabel()
        self.study_sources.setObjectName("vocabSource")
        self.study_sources.setWordWrap(True)
        self.study_sources.setOpenExternalLinks(True)
        self.study_sources.hide()
        layout.addWidget(self.study_sources)

    def set_word(self, word: str, sense_id=None):
        self.word = word
        self.sense_id = sense_id
        self.dirty = True
        if self.isVisible():
            self.ensure_senses()

    def showEvent(self, event):
        super().showEvent(event)
        self.ensure_senses()

    def ensure_senses(self):
        if self.dirty:
            self._load_senses()

    def _follow(self, target: str):
        word = self.targets.get(target)
        if word:
            if self.eudic_wordmap is not None:
                word = self.eudic_wordmap.target_word(target) or word
            self.related_word_requested.emit(word, target)

    def _load_senses(self):
        self.dirty = False
        senses = []
        message = "从左侧选择单词"
        if self.word:
            message = f"WordNet 暂未收录「{self.word}」"
            if self.eudic_wordmap is not None:
                message = f"欧路联想图谱暂未收录「{self.word}」"
                try:
                    senses = self.eudic_wordmap.senses(self.word)
                except (OSError, ValueError):
                    message = "无法读取欧路图谱词库，请重新选择文件。"
            elif not self.dataset.path.is_file():
                message = "词汇图谱需要本地 WordNet 索引。可按项目 README 的步骤安装，单词释义仍可查看。"
            else:
                try:
                    senses = self.dataset.senses(self.word)
                except (OSError, sqlite3.Error):
                    message = "无法读取 WordNet 索引，请重新建立图谱索引。"
        self.senses.blockSignals(True)
        self.senses.clear()
        index = 0
        for offset, (sense, pos, definition) in enumerate(senses):
            label = PARTS_OF_SPEECH.get(pos, pos)
            self.senses.addItem(f"{label} · {definition}", (sense, definition, pos))
            if sense == self.sense_id:
                index = offset
        if senses:
            self.senses.setCurrentIndex(min(index, len(senses) - 1))
        self.senses.blockSignals(False)
        self.senses.setVisible(len(senses) > 1)
        self.definition.setText(message)
        self.definition.show()
        self._draw()

    def _draw(self):
        self.sense_changed.emit()
        self.groups = {}
        self.study_sources.hide()
        data = self.senses.currentData()
        if data is None:
            self._draw_graph()
            return
        sense, definition, pos = data
        try:
            graph = self.eudic_wordmap or self.dataset
            self.groups = graph.relations(sense)
        except (OSError, sqlite3.Error):
            self.definition.setText("无法读取此义项的词汇关系")
            self.definition.show()
        else:
            self.definition.setText(definition if self.groups else f"{definition}\n暂无可展示的词汇关系")
            self.definition.setVisible(pos != "phrase" and (not self.groups or self.senses.count() == 1))
            sources = self.dataset.study_sources(sense) if self.eudic_wordmap is None else ()
            if sources:
                links = [
                    f'<a style="color:#696b73" href="{escape(url)}">来源{i}</a>'
                    for i, url in enumerate(sources, 1)
                ]
                self.study_sources.setText("雅思词谱试点 · " + " · ".join(links))
                self.study_sources.show()
        self._draw_graph()

    def _draw_graph(self):
        self.scene.clear()
        self.targets.clear()
        active = [style for style in RELATIONS if style[0] in self.groups]
        if not active:
            self.view.hide()
            return
        font = self.font()
        width = max(240, min(720, self.view.viewport().width() - 2))
        gloss_font = QFont(font)
        gloss_font.setPointSizeF(max(9, font.pointSizeF() - 1))
        title_height = QFontMetrics(font).height()
        step = max(38, title_height + QFontMetrics(gloss_font).height() + 9)
        root_font = QFont(font)
        root_font.setBold(True)
        root_font.setPointSizeF(max(13, root_font.pointSizeF() + 2))
        compact = width < 365
        diameter = max(50, min(88, width * (0.19 if compact else 0.23)))
        preferred_width = QFontMetrics(root_font).horizontalAdvance(self.word) + 32
        # Reserve room for the label, connector and word on either side.
        branch_space = 91 if compact else 106
        width_limit = min(width * 0.48, width - 2 * branch_space)
        root_width = max(diameter, min(preferred_width, width_limit))
        space = (width - root_width) / 2
        gap = max(9, min(25, space * 0.10))
        reach = max(12, min(64, space * 0.22))
        sides = ([], [])
        heights = [0, 0]
        for style in sorted(active, key=lambda group: -len(self.groups[group[0]])):
            side = 0 if heights[0] <= heights[1] else 1
            sides[side].append(style)
            heights[side] += 14 + step * len(self.groups[style[0]])
        height = max(122, max(heights) + 24)
        root = QRectF((width - root_width) / 2, (height - diameter) / 2, root_width, diameter)
        self._shape(root, "#435269", diameter / 2)
        caption_font = QFont(font)
        caption_font.setPointSizeF(max(10, caption_font.pointSizeF() - 1))
        part_of_speech = self.senses.currentData()[2]
        pos = part_of_speech if self.eudic_wordmap is not None else POS_ABBREVIATIONS.get(part_of_speech, "")
        self._label(self.word, root.translated(0, -7 if pos else 0), root_font, "#ffffff")
        if pos:
            self._label(pos, root.translated(0, 12), caption_font, "#dce2ec")
        caption_metrics = QFontMetrics(caption_font)
        for index, side in enumerate(sides):
            is_left = index == 0
            root_edge = root.left() if is_left else root.right()
            y = (height - heights[index]) / 2
            for relation, label, ink, tint, line in side:
                words = self.groups[relation]
                start = y + title_height / 2
                branch_y = max(start, min(root.center().y(), start + step * (len(words) - 1)))
                caption = ("短语" if relation == "phrase" else label.removesuffix("词")) if compact else label
                badge_width = caption_metrics.horizontalAdvance(caption) + 15
                x = root_edge - gap - badge_width if is_left else root_edge + gap
                branch = QRectF(x, branch_y - 10, badge_width, 20)
                inner, outer = (branch.right(), branch.left()) if is_left else (branch.left(), branch.right())
                fan_width = min(reach, max(8, space - gap - badge_width - 66))
                dot_x = outer - fan_width if is_left else outer + fan_width
                self._connect_nodes(root_edge, root.center().y(), inner, branch_y, line, 1.5)
                self._shape(branch, tint, 10)
                self._label(caption, branch, caption_font, ink, tooltip=label)
                for row, (word, target, definition) in enumerate(words):
                    leaf_y = start + row * step
                    self._connect_nodes(outer, branch_y, dot_x, leaf_y, line, 1.1)
                    self._word_link(word, target, definition, dot_x, leaf_y, width, font, gloss_font, ink,
                                    is_left=is_left)
                y += 14 + step * len(words)
        self.scene.setSceneRect(0, 0, width, height)
        self.view.setFixedHeight(height)
        self.view.show()

    def _shape(self, rect, color, radius, border=None):
        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)
        pen = QPen(QColor(border)) if border else QPen(Qt.PenStyle.NoPen)
        return self.scene.addPath(path, pen, QBrush(QColor(color)))

    def _label(self, text, rect, font, color, *, tooltip=None):
        title = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, int(rect.width() - 12))
        label = self.scene.addSimpleText(title, font)
        label.setBrush(QBrush(QColor(color)))
        label.setToolTip(tooltip or text)
        label.setPos(rect.center() - label.boundingRect().center())

    def _word_link(self, word, target, definition, x, y, width, font, gloss_font, color, *, is_left):
        self.targets[target] = word
        start, end = (10, x - 8) if is_left else (x + 8, width - 10)
        alignment = "right" if is_left else "left"
        available = max(10, int(end - start))
        title = QFontMetrics(font).elidedText(word, Qt.TextElideMode.ElideRight, available)
        definition = " ".join(definition.split())
        gloss = QFontMetrics(gloss_font).elidedText(definition, Qt.TextElideMode.ElideRight, available)
        tooltip = f"<b>{escape(word)}</b><br>{escape(definition)}" if definition else escape(word)
        dot = self.scene.addEllipse(x - 2.5, y - 2.5, 5, 5,
                                    QPen(Qt.PenStyle.NoPen), QBrush(QColor(color)))
        dot.setData(0, target)
        dot.setToolTip(tooltip)
        dot.setCursor(Qt.CursorShape.PointingHandCursor)
        node = self.scene.addText("", font)
        document = node.document()
        document.setDocumentMargin(0)
        text_option = document.defaultTextOption()
        text_option.setWrapMode(QTextOption.WrapMode.NoWrap)
        document.setDefaultTextOption(text_option)
        node.setTextWidth(available)
        node.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        subtitle = f'<br><span style="color:#696b73;font-size:{gloss_font.pointSizeF():g}pt">{escape(gloss)}</span>' if gloss else ""
        node.setHtml(f'<p align="{alignment}"><a href="{escape(target)}" style="color:#34353b;text-decoration:none">'
                     f'{escape(title)}{subtitle}</a></p>')
        node.setData(0, target)
        node.setToolTip(tooltip)
        node.setCursor(Qt.CursorShape.PointingHandCursor)
        node.linkActivated.connect(self._follow, Qt.ConnectionType.QueuedConnection)
        node.setPos(end - available if is_left else start, y - QFontMetrics(font).height() / 2)

    def _connect_nodes(self, x1, y1, x2, y2, color, thickness):
        middle = (x1 + x2) / 2
        path = QPainterPath()
        path.moveTo(x1, y1)
        path.cubicTo(middle, y1, middle, y2, x2, y2)
        self.scene.addPath(path, QPen(QColor(color), thickness)).setZValue(-1)
