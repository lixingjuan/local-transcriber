"""Desktop vocabulary browser and pronunciation player."""

from pathlib import Path
import csv
import re
import sqlite3
from sys import platform
from urllib.parse import quote

from PySide6.QtCore import QEvent, QObject, QPointF, QProcess, QRunnable, QSettings, QSize, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHeaderView, QInputDialog, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QScrollArea, QSizeGrip, QSizePolicy,
    QToolTip, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from desktop_tree import SIDEBAR_LAYOUT_MARGINS, SIDEBAR_LAYOUT_SPACING, SidebarSplitter, SidebarTree
from desktop_wordmap import VocabularyComboBox, WordMapPane
from dictionary_article import DictionaryArticle
from eudic_etymology import EtymologyDictionary
from eudic_wordmap import EudicWordMap
from vocabulary_context import VocabularyContext, WordDetailRequest
from vocabulary_store import DATA, Textbook, VocabularyStore, local_recordings, pronunciation_credit
from word_utils import word_key


def open_eudic(word, parent, on_failure):
    if platform != "darwin" or not word:
        return
    process = QProcess(parent)

    def finish(failed):
        if failed:
            on_failure("无法打开 EuDic 2，请确认已安装。")
        process.deleteLater()

    process.finished.connect(
        lambda code, status: finish(code != 0 or status != QProcess.ExitStatus.NormalExit)
    )
    process.errorOccurred.connect(
        lambda error: finish(True) if error == QProcess.ProcessError.FailedToStart else None
    )
    # Both installed editions register eudic://. Target the EuDic 2 bundle explicitly.
    process.start("/usr/bin/open", ["-b", "eusoft.eudic.ip", "eudic://dict/" + quote(word, safe="")])


VOCABULARY_STYLE = """
    QDialog#vocabWordDialog { background: #ffffff; }
    QScrollArea#vocabDetail, QWidget#vocabContent { background: #ffffff; }
    QWidget#vocabDictionarySections { border-top: 1px solid #ececef; }
    QGraphicsView#vocabGraph { background: #f8f8f9; border: 1px solid #ededf0; border-radius: 10px; }
    QLabel#vocabTitle { color: #202124; }
    QLabel#vocabSectionHeading {
        color: #202831; font-size: 17px; font-weight: 600; padding: 0 3px 3px;
    }
    QLabel#vocabMeaning { color: #303136; font-size: 14px; }
    QFrame#vocabDefinition {
        background: transparent; border: none;
    }
    QLabel#vocabDefinitionEyebrow {
        color: #6f7078; font-size: 10px; font-weight: 600; letter-spacing: 1px;
    }
    QLabel#vocabDefinitionSource, QLabel#vocabDefinitionChip {
        background: #ececef; color: #55565d; border-radius: 7px;
        font-size: 10px; padding: 3px 7px;
    }
    QLabel#vocabDefinitionTranslation { color: #202124; font-size: 15px; font-weight: 500; }
    QLabel#vocabDefinitionEnglish { color: #4b4c53; font-size: 13px; }
    QLabel#vocabDefinitionPos {
        background: #e8e8eb; color: #55565d; border-radius: 6px;
        font-size: 10px; font-weight: 600; padding: 2px 6px;
    }
    QLabel#vocabDefinitionMetaKey { color: #777880; font-size: 10px; }
    QLabel#vocabDefinitionMetaValue { color: #3f4046; font-size: 11px; font-weight: 500; }
    QLabel#vocabDefinitionStars { color: #202124; font-size: 12px; letter-spacing: 1px; }
    QFrame#vocabDefinitionDivider { background: #e3e3e6; border: none; max-height: 1px; }
    QFrame#vocabDefinitionForms { background: transparent; border: none; }
    QLabel#vocabSecondary, QLabel#vocabStatus { color: #666871; font-size: 12px; }
    QLabel#vocabSource { color: #8a8c94; font-size: 9px; }
    QComboBox#vocabPicker, QLineEdit#vocabSearch, QComboBox#vocabSensePicker {
        background: #ffffff; color: #303136; border: 1px solid #e5e5e8;
        border-radius: 8px; padding: 6px 9px;
    }
    QComboBox#vocabPicker, QComboBox#vocabSensePicker { padding-right: 24px; }
    QComboBox#vocabPicker::drop-down, QComboBox#vocabSensePicker::drop-down {
        width: 23px; border: none; background: transparent;
    }
    QComboBox#vocabPicker::down-arrow, QComboBox#vocabSensePicker::down-arrow { width: 0; height: 0; }
    QComboBox#vocabPicker:focus, QLineEdit#vocabSearch:focus,
    QComboBox#vocabSensePicker:focus { border-color: #9a9da6; }
    QListWidget#vocabWords {
        background: transparent; border: none; outline: none; color: #303136;
    }
    QListWidget#vocabWords::item { border-radius: 7px; padding: 6px 9px; }
    QListWidget#vocabWords::item:hover { background: #efeff1; }
    QListWidget#vocabWords::item:selected {
        background: #e8e8ec; color: #202124;
    }
    QTreeWidget#vocabChapterTree {
        background: transparent; border: none; outline: none;
        color: #292929; font-size: 13px;
    }
    QPushButton#vocabAccent, QPushButton#vocabSmallAction, QPushButton#vocabSideAction {
        background: #ffffff; color: #3c3d44; border: 1px solid #e5e5e8;
        border-radius: 8px; padding: 5px 10px;
    }
    QPushButton#vocabSmallAction { background: transparent; border-color: transparent; padding: 4px 7px; }
    QPushButton#vocabAccent:hover, QPushButton#vocabSmallAction:hover,
    QPushButton#vocabSideAction:hover { background: #f2f2f4; border-color: #dcdce1; }
    QPushButton#vocabAccent:focus, QPushButton#vocabSmallAction:focus,
    QPushButton#vocabSideAction:focus { border-color: #9a9da6; }
    QPushButton#vocabSmallAction:disabled { color: #8c8d95; }
"""


def speaker_icon(color, waves):
    pixmap = QPixmap(48, 48)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color, 1.8)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in (
        (2, 9), (6, 9), (11, 5), (11, 19), (6, 15), (2, 15)
    )]))
    for radius in (4, 7, 10)[:waves]:
        painter.drawArc(11 - radius, 12 - radius, radius * 2, radius * 2, -45 * 16, 90 * 16)
    painter.end()
    return QIcon(pixmap)


class DefinitionCard(QFrame):
    """A quiet, structured rendering of otherwise flat dictionary text."""

    _META_KEYS = {
        "词性分布": "词性",
        "柯林斯": "柯林斯",
        "标签": "标签",
        "BNC 词频": "BNC",
        "当代词频": "当代",
        "词形": "词形变化",
    }
    _FORM_KEYS = {
        "i": "现在分词",
        "3": "第三人称",
        "p": "过去式",
        "d": "过去分词",
        "r": "比较级",
        "t": "最高级",
        "s": "复数",
    }

    def __init__(self):
        super().__init__()
        self.setObjectName("vocabDefinition")
        self.content_layout = QVBoxLayout(self)
        self.content_layout.setContentsMargins(16, 14, 16, 15)
        self.content_layout.setSpacing(10)

    @staticmethod
    def _label(text, object_name, *, wrap=False):
        label = QLabel(text)
        label.setObjectName(object_name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setWordWrap(wrap)
        return label

    @staticmethod
    def _clear(layout):
        while layout.count():
            item = layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
            elif item.layout() is not None:
                DefinitionCard._clear(item.layout())

    def set_entries(self, entries):
        self._clear(self.content_layout)
        for index, (source, meaning) in enumerate(entries):
            if index:
                divider = QFrame()
                divider.setObjectName("vocabDefinitionDivider")
                divider.setFixedHeight(1)
                self.content_layout.addWidget(divider)
            self._add_entry(source, meaning)

    def _add_entry(self, source, meaning):
        header = QHBoxLayout()
        header.setSpacing(8)
        header.addWidget(self._label("释义", "vocabDefinitionEyebrow"))
        if source:
            header.addWidget(self._label(source, "vocabDefinitionSource"))
        header.addStretch()
        self.content_layout.addLayout(header)

        sections = [section.strip() for section in re.split(r"\n\s*\n", meaning) if section.strip()]
        body_sections, metadata = [], []
        for section in sections:
            lines = [line.strip() for line in section.splitlines() if line.strip()]
            body = []
            for line in lines:
                if line == "牛津核心词" or any(line.startswith(key + "：") for key in self._META_KEYS):
                    metadata.append(line)
                else:
                    body.append(line)
            if body:
                body_sections.append(body)

        for section_index, lines in enumerate(body_sections):
            for line in lines:
                self._add_definition_line(line, english=section_index > 0)

        if metadata:
            divider = QFrame()
            divider.setObjectName("vocabDefinitionDivider")
            divider.setFixedHeight(1)
            self.content_layout.addWidget(divider)
            self._add_metadata(metadata)

    def _add_definition_line(self, text, *, english):
        match = re.match(r"^([a-z]+(?:\.[a-z]+)*\.)\s*(.+)$", text, re.IGNORECASE)
        if match:
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(self._label(match.group(1), "vocabDefinitionPos"), 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(self._label(match.group(2), "vocabDefinitionTranslation", wrap=True), 1)
            self.content_layout.addLayout(row)
            return
        object_name = "vocabDefinitionEnglish" if english else "vocabDefinitionTranslation"
        self.content_layout.addWidget(self._label(text, object_name, wrap=True))

    def _add_metadata(self, lines):
        badges = QHBoxLayout()
        badges.setSpacing(7)
        stats = QHBoxLayout()
        stats.setSpacing(14)
        has_badges = has_stats = False
        forms = ""
        for line in lines:
            if line == "牛津核心词":
                badges.addWidget(self._label("牛津核心", "vocabDefinitionChip"))
                has_badges = True
                continue
            key, value = line.split("：", 1)
            if key == "词形":
                forms = value
                continue
            if key == "柯林斯":
                match = re.search(r"(\d+)", value)
                stars = min(int(match.group(1)), 5) if match else 0
                badges.addWidget(self._label("★" * stars + "☆" * (5 - stars), "vocabDefinitionStars"))
                has_badges = True
                continue
            if key == "标签":
                tags = " · ".join(tag.upper() for tag in value.split())
                badges.addWidget(self._label(tags, "vocabDefinitionChip"))
                has_badges = True
                continue
            item = QVBoxLayout()
            item.setSpacing(1)
            item.addWidget(self._label(self._META_KEYS.get(key, key), "vocabDefinitionMetaKey"))
            item.addWidget(self._label(value, "vocabDefinitionMetaValue"))
            stats.addLayout(item)
            has_stats = True
        if has_badges:
            badges.addStretch()
            self.content_layout.addLayout(badges)
        if has_stats:
            stats.addStretch()
            self.content_layout.addLayout(stats)
        if forms:
            panel = QFrame()
            panel.setObjectName("vocabDefinitionForms")
            panel_layout = QVBoxLayout(panel)
            panel_layout.setContentsMargins(10, 8, 10, 8)
            panel_layout.setSpacing(4)
            panel_layout.addWidget(self._label("词形变化", "vocabDefinitionMetaKey"))
            rendered = []
            for item in forms.split("/"):
                code, separator, value = item.partition(":")
                rendered.append(f"{self._FORM_KEYS.get(code, code)}  {value}" if separator else item)
            panel_layout.addWidget(self._label("  ·  ".join(rendered), "vocabDefinitionMetaValue", wrap=True))
            self.content_layout.addWidget(panel)


class ImportSignals(QObject):
    finished = Signal(object, str)


class DictionaryImport(QRunnable):
    def __init__(self, store: VocabularyStore, path: Path):
        super().__init__()
        self.store = store
        self.path = path
        self.signals = ImportSignals()

    def run(self):
        try:
            dictionary_id = self.store.import_file(self.path)
        except (csv.Error, OSError, EOFError, ValueError, TypeError, AttributeError, sqlite3.Error) as error:
            self.signals.finished.emit(None, str(error))
        else:
            self.signals.finished.emit(dictionary_id, "")


class ExtensionImport(QRunnable):
    def __init__(self, path, directory, title):
        super().__init__()
        self.path = path
        self.directory = directory
        self.title = title
        self.signals = ImportSignals()

    def run(self):
        try:
            graph = EudicWordMap(self.path)
            try:
                graph.word_count()
            except ValueError:
                result = EtymologyDictionary.import_file(self.path, self.directory, self.title)
            else:
                result = graph
        except (ValueError, OSError, sqlite3.Error) as error:
            self.signals.finished.emit(None, str(error))
        else:
            self.signals.finished.emit(result, "")


class DictionarySectionToggle(QPushButton):
    """Compact, consistently sized disclosure heading independent of native styles."""

    def __init__(self, title: str):
        super().__init__(title)
        self.setObjectName("vocabDictionaryToggle")
        self.setCheckable(True)
        self.setChecked(True)
        self.setFlat(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        font = self.font()
        font.setPointSize(15)
        font.setBold(True)
        self.setFont(font)

    def sizeHint(self):
        metrics = self.fontMetrics()
        return QSize(metrics.horizontalAdvance(self.text()) + 34, max(32, metrics.height() + 10))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = QColor("#4a5669" if self.underMouse() else "#303238")
        pen = QPen(ink, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        x, y = 5.0, self.height() / 2
        if self.isChecked():
            points = (QPointF(x, y - 2), QPointF(x + 4, y + 2), QPointF(x + 8, y - 2))
        else:
            points = (QPointF(x + 2, y - 4), QPointF(x + 6, y), QPointF(x + 2, y + 4))
        painter.drawPolyline(QPolygonF(points))
        painter.setFont(self.font())
        painter.drawText(
            self.rect().adjusted(22, 0, -4, 0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self.text(),
        )
        if self.hasFocus():
            focus_pen = QPen(QColor("#aeb4bf"), 1)
            focus_pen.setStyle(Qt.PenStyle.DotLine)
            painter.setPen(focus_pen)
            painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 4, 4)
        painter.end()


class WordTitle(QLabel):
    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        policy = self.sizePolicy()
        policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        self.setSizePolicy(policy)
        self.set_word("")

    def set_word(self, word: str):
        self.word = word
        self.setText(word or "背单词")
        self.setToolTip("双击复制" if word else "")
        self.setCursor(Qt.CursorShape.PointingHandCursor if word else Qt.CursorShape.ArrowCursor)

    def mouseDoubleClickEvent(self, event):
        if self.word and event.button() == Qt.MouseButton.LeftButton:
            QApplication.clipboard().setText(self.word)
            QToolTip.showText(event.globalPosition().toPoint(), "已复制", self)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


WORDMAP_EXTENSION = "wordmap"
FAVORITES_SOURCE = "favorites"


class ExtensionDisplayDialog(QDialog):
    def __init__(self, rows, hidden, parent):
        super().__init__(parent)
        self.setWindowTitle("扩充词典")
        self.resize(420, 290)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("勾选要展示的词典，并调整它们的顺序。"))
        self.items = QListWidget()
        self.items.setAccessibleName("扩充词典展示顺序")
        for key, title in rows:
            item = QListWidgetItem(title, self.items)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setCheckState(Qt.CheckState.Unchecked if key in hidden else Qt.CheckState.Checked)
        if not rows:
            layout.addWidget(QLabel("暂无扩充词典。"))
        layout.addWidget(self.items, 1)
        controls = QHBoxLayout()
        self.up = QPushButton("上移")
        self.down = QPushButton("下移")
        for button, step in ((self.up, -1), (self.down, 1)):
            controls.addWidget(button)
            button.clicked.connect(lambda checked=False, delta=step: self._move(delta))
        controls.addStretch()
        layout.addLayout(controls)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.items.currentRowChanged.connect(self._update_moves)
        self.items.setCurrentRow(0)
        self._update_moves(self.items.currentRow())

    def _update_moves(self, row):
        self.up.setEnabled(row > 0)
        self.down.setEnabled(0 <= row < self.items.count() - 1)

    def _move(self, step):
        row = self.items.currentRow()
        item = self.items.takeItem(row)
        self.items.insertItem(row + step, item)
        self.items.setCurrentItem(item)

    def preferences(self):
        order, hidden = [], []
        for row in range(self.items.count()):
            item = self.items.item(row)
            key = item.data(Qt.ItemDataRole.UserRole)
            order.append(key)
            if item.checkState() == Qt.CheckState.Unchecked:
                hidden.append(key)
        return order, hidden


class WordDetail(QScrollArea):
    play_requested = Signal()
    favorite_changed = Signal(str, bool)

    def __init__(self, context: VocabularyContext):
        super().__init__()
        self.context = context
        self.store = context.store
        self.setObjectName("vocabDetail")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("vocabContent")
        right = self.detail_layout = QVBoxLayout(content)
        right.setContentsMargins(30, 24, 30, 18)
        right.setSpacing(11)
        self.setWidget(content)
        self.heading = WordTitle()
        self.heading.setObjectName("vocabTitle")
        font = self.heading.font()
        font.setPointSize(26)
        font.setBold(True)
        self.heading.setFont(font)
        heading_row = QHBoxLayout()
        heading_row.addWidget(self.heading, 1)
        self.favorite_button = QPushButton("☆ 加入生词本")
        self.favorite_button.setObjectName("vocabSmallAction")
        self.favorite_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.favorite_button.setAccessibleName("加入生词本")
        self.favorite_button.clicked.connect(self._toggle_favorite)
        self.favorite_button.hide()
        heading_row.addWidget(self.favorite_button, 0, Qt.AlignmentFlag.AlignTop)
        self.dictionary_button = QPushButton("查词")
        self.dictionary_button.setObjectName("vocabSmallAction")
        self.dictionary_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.dictionary_button.setToolTip("在 EuDic 2 中查看")
        self.dictionary_button.setAccessibleName("在 EuDic 2 中查看")
        self.dictionary_button.clicked.connect(self._open_eudic)
        self.dictionary_button.hide()
        heading_row.addWidget(self.dictionary_button, 0, Qt.AlignmentFlag.AlignTop)
        self.extension_button = QPushButton("扩充词典")
        self.extension_button.setObjectName("vocabSmallAction")
        heading_row.addWidget(self.extension_button, 0, Qt.AlignmentFlag.AlignTop)
        right.addLayout(heading_row)
        accents = QHBoxLayout()
        self.accent_buttons = {}
        self.accent_indices = {}
        self.idle_speaker = speaker_icon(self.palette().buttonText().color(), 2)
        self.speaker_frames = [speaker_icon(QColor("#a3a3a3"), n) for n in (1, 2, 3)]
        self.speaker_timer = QTimer(self)
        self.speaker_timer.setInterval(140)
        self.speaker_timer.timeout.connect(self._advance_speaker)
        self.active_speaker = None
        self.speaker_frame = 0
        for accent in ("英音", "美音"):
            button = QPushButton()
            button.setObjectName("vocabAccent")
            button.setIcon(self.idle_speaker)
            button.clicked.connect(lambda checked=False, a=accent: self._play_accent(a))
            self.accent_buttons[accent] = button
            accents.addWidget(button)
        right.addLayout(accents)
        self.phonetic = QLabel()
        self.phonetic.setTextFormat(Qt.TextFormat.PlainText)
        self.phonetic.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.phonetic.setWordWrap(True)
        self.pronunciation_details = QWidget()
        pronunciation_layout = QVBoxLayout(self.pronunciation_details)
        pronunciation_layout.setContentsMargins(0, 0, 0, 0)
        pronunciation_layout.setSpacing(3)
        pronunciation_layout.addWidget(self.phonetic)
        self.definition_card = DefinitionCard()
        self.meaning = QLabel(self)
        self.meaning.setObjectName("vocabMeaning")
        self.meaning.setTextFormat(Qt.TextFormat.PlainText)
        self.meaning.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.meaning.setWordWrap(True)
        self.meaning.setAccessibleName("单词释义")
        # Retain the flat text model for accessibility and compatibility while the
        # visible card presents the same data with useful visual hierarchy.
        self.meaning.hide()
        pronunciation_layout.addWidget(self.definition_card)
        right.addWidget(self.pronunciation_details)
        self.playback_row = QWidget()
        playback = QHBoxLayout(self.playback_row)
        playback.setContentsMargins(0, 0, 0, 0)
        self.recordings = QComboBox()
        self.recordings.setAccessibleName("真人录音")
        self.recordings.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.recordings.setMinimumContentsLength(12)
        playback.addWidget(self.recordings, 1)
        self.play_button = QPushButton("播放发音")
        self.play_button.clicked.connect(self._play)
        self.credit = QPushButton("录音来源")
        self.credit.setObjectName("vocabSmallAction")
        self.credit.clicked.connect(self._open_credit)
        accents.addStretch()
        accents.addWidget(self.credit)
        playback.addWidget(self.play_button)
        right.addWidget(self.playback_row)
        self.status = QLabel()
        self.status.setObjectName("vocabStatus")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        right.addWidget(self.status)
        self.dictionary_sections = QWidget()
        self.dictionary_sections.setObjectName("vocabDictionarySections")
        dictionary_layout = QVBoxLayout(self.dictionary_sections)
        dictionary_layout.setContentsMargins(0, 10, 0, 0)
        dictionary_layout.setSpacing(5)
        self.extensions = {}
        self.hidden_extensions = set()
        self.current_word = ""
        self.word_map = WordMapPane(show_heading=False)
        self.graph_toggle = self._dictionary_toggle("联想图谱", self.word_map)
        dictionary_layout.addWidget(self.graph_toggle)
        dictionary_layout.addWidget(self.word_map)
        right.addWidget(self.dictionary_sections)
        right.addStretch()
        self.sources = QLabel(
            '<a style="color:#8a8c94;text-decoration:none" href="https://github.com/skywind3000/ECDICT">ECDICT</a>'
        )
        self.sources.setObjectName("vocabSource")
        self.sources.setWordWrap(True)
        self.sources.setOpenExternalLinks(True)
        right.addWidget(self.sources)
        self.output = QAudioOutput(self)
        self.player = None
        self.speech = None
        self.pending_accents = []

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Reclaim horizontal space instead of letting the content push past the viewport.
        padding = 12 if event.size().width() < 340 else 30
        if self.detail_layout.contentsMargins().left() != padding:
            self.detail_layout.setContentsMargins(padding, 24, padding, 18)

    def _set_status(self, message):
        self.status.setText(message)
        self.status.setVisible(bool(message))

    def _open_eudic(self):
        open_eudic(self.current_word, self, self._set_status)

    def _toggle_favorite(self):
        if not self.current_word:
            return
        try:
            favorite = self.store.set_favorite(
                self.current_word, not self.store.is_favorite(self.current_word),
            )
        except (OSError, sqlite3.Error) as error:
            self._set_status(f"无法更新生词本：{error}")
            return
        self.set_favorite_state(self.current_word, favorite)
        self.favorite_changed.emit(self.current_word, favorite)

    def set_favorite_state(self, word: str, favorite: bool) -> None:
        if word_key(word) != word_key(self.current_word):
            return
        self.favorite_button.setText("★ 已加入" if favorite else "☆ 加入生词本")
        self.favorite_button.setToolTip("移出生词本" if favorite else "加入生词本")
        self.favorite_button.setAccessibleName("移出生词本" if favorite else "加入生词本")

    def _dictionary_toggle(self, title, body):
        toggle = DictionarySectionToggle(title)
        toggle.setAccessibleName(f"{title}，点击收起")
        toggle.toggled.connect(
            lambda expanded, button=toggle, section=body:
            self._toggle_dictionary_section(button, section, expanded)
        )
        return toggle

    @staticmethod
    def _toggle_dictionary_section(toggle, section, expanded):
        section.setVisible(expanded)
        toggle.setAccessibleName(f"{toggle.text()}，点击{'收起' if expanded else '展开'}")
        toggle.update()

    def add_extension(self, book):
        layout = self.dictionary_sections.layout()
        if book.path in self.extensions:
            _, toggle, body = self.extensions[book.path]
            toggle.setText(book.title)
            body.assets = book.assets()
        else:
            body = DictionaryArticle(book)
            toggle = self._dictionary_toggle(book.title, body)
            layout.insertWidget(2, toggle)
            layout.insertWidget(3, body)
        self.extensions[book.path] = book, toggle, body
        self._refresh_extension(book, toggle, body)

    def _refresh_extension(self, book, toggle, body):
        enabled = book.path.name not in self.hidden_extensions
        content = book.lookup(self.current_word) if self.current_word and enabled else ""
        body.set_content(content)
        toggle.setVisible(bool(content))
        body.setVisible(bool(content) and toggle.isChecked())

    def set_extension_display(self, order, hidden):
        self.hidden_extensions = set(hidden)
        sections = {book.path.name: (toggle, body) for book, toggle, body in self.extensions.values()}
        index = 2  # The built-in graph stays above the extension dictionaries.
        if self.word_map.eudic_wordmap is not None:
            sections[WORDMAP_EXTENSION] = (self.graph_toggle, self.word_map)
            index = 0
        layout = self.dictionary_sections.layout()
        for key in order:
            if key not in sections:
                continue
            for widget in sections[key]:
                layout.removeWidget(widget)
                layout.insertWidget(index, widget)
                index += 1
        for extension in self.extensions.values():
            self._refresh_extension(*extension)
        self._update_graph_visibility(self.current_word)

    def _update_graph_visibility(self, word):
        graph = self.word_map.eudic_wordmap
        if graph is not None:
            present = False
            if word and WORDMAP_EXTENSION not in self.hidden_extensions:
                try:
                    present = bool(graph.senses(word))
                except (OSError, ValueError):
                    present = True  # The graph pane displays its load error.
            self.graph_toggle.setVisible(present)
            self.word_map.setVisible(present and self.graph_toggle.isChecked())

    def set_graph_word(self, word, sense_id=None):
        self._update_graph_visibility(word)
        self.word_map.set_word(word, sense_id)

    def show_request(self, request: WordDetailRequest):
        self.current_request = request
        word = request.word
        source = request.source
        self.stop_playback()
        self.recordings.clear()
        self.current_word = word
        for extension in self.extensions.values():
            self._refresh_extension(*extension)
        self.heading.set_word(word)
        self.favorite_button.setVisible(bool(word))
        if word:
            try:
                self.set_favorite_state(word, self.store.is_favorite(word))
            except (OSError, sqlite3.Error):
                self.set_favorite_state(word, False)
        self.dictionary_button.setVisible(bool(word) and platform == "darwin")
        self.definition_card.hide()
        self.set_graph_word(word, request.sense_id)
        self.dictionary_sections.setVisible(bool(word))
        self.verticalScrollBar().setValue(0)
        self.accent_indices.clear()
        for button in self.accent_buttons.values():
            button.hide()
        self.phonetic.hide()
        self.phonetic.clear()
        self.meaning.clear()
        self._set_status("从左侧选择单词" if source is not None else "输入单词开始查询")
        self.play_button.setEnabled(False)
        self.play_button.hide()
        self.playback_row.hide()
        self.credit.setEnabled(False)
        self.credit.hide()
        self.recordings.setEnabled(False)
        self.recordings.hide()
        if not word:
            return
        regional, entries, recordings, display_entries = {}, [], [], []
        try:
            if isinstance(source, Textbook):
                book = source
                matches = ([request.source_entry] if request.source_entry is not None
                           else book.by_word.get(word.casefold(), []))
                entries = [(item.get("phonetic", ""), item.get("gloss", "")) for item in matches]
                display_entries = [("", meaning) for _, meaning in entries if meaning]
                recordings = local_recordings(word)
            elif source is not None:
                regional = self.store.regional_ipa(source, word)
                entries, recordings = self.store.details(source, word, chapter=request.chapter)
                if request.fallback_to_global and not entries and request.chapter is not None:
                    entries, recordings = self.store.details(source, word)
                display_entries = [("", meaning) for _, meaning in entries if meaning]
            else:
                global_entries, recordings = self.context.search.word_details(word)
                entries = [
                    (phonetic, "\n".join(filter(None, (name, meaning))))
                    for name, phonetic, meaning in global_entries
                ]
                display_entries = [(name, meaning) for name, _, meaning in global_entries if meaning]
        except (OSError, sqlite3.Error) as error:
            self._set_status(f"无法读取词条：{error}")
            return
        self.phonetic.setText("   ".join(dict.fromkeys(ipa for ipa, _ in entries if ipa)))
        self.meaning.setText("\n\n".join(dict.fromkeys(meaning for _, meaning in entries)))
        self.definition_card.set_entries(display_entries)
        self.definition_card.setVisible(bool(display_entries))
        for url, filename, accent, note in recordings:
            self.recordings.addItem(" · ".join(filter(None, (accent, note))), (url, filename))
            self.recordings.setItemData(self.recordings.count() - 1, accent, Qt.ItemDataRole.UserRole + 1)
            self.accent_indices.setdefault(accent, self.recordings.count() - 1)
        for accent, button in self.accent_buttons.items():
            ipa = regional.get(accent, "")
            source = "真人发音" if accent in self.accent_indices else "系统发音"
            button.setText(f"{accent}  {ipa}" if ipa else accent)
            button.setToolTip(f"播放{accent}（{source}）")
            button.setAccessibleName(f"播放{accent}（{source}）")
            button.show()
        self.phonetic.setVisible(not regional and bool(self.phonetic.text()))
        extra = any(r[2] not in self.accent_buttons for r in recordings) or len(recordings) > len(self.accent_indices)
        self.recordings.setVisible(extra)
        self.play_button.setVisible(extra)
        self.playback_row.setVisible(extra)
        self.play_button.setEnabled(bool(recordings))
        self.credit.setEnabled(bool(recordings))
        self.credit.setVisible(bool(recordings))
        self.recordings.setEnabled(bool(recordings))
        if self.context.primary_library is not None and not entries:
            self._set_status(f"{self.context.primary_library.title}暂未收录「{word}」")
        else:
            self._set_status("")
        if request.autoplay:
            self.pending_accents = ["英音", "美音"]
            self._next_accent()

    def _advance_speaker(self):
        if self.active_speaker is not None:
            self.speaker_frame = (self.speaker_frame + 1) % len(self.speaker_frames)
            self.active_speaker.setIcon(self.speaker_frames[self.speaker_frame])

    def _indicate_playback(self, accent=None):
        self.speaker_timer.stop()
        self.active_speaker = self.accent_buttons.get(accent)
        self.speaker_frame = 0
        if self.active_speaker is not None:
            self.speaker_timer.start()
        for name, button in self.accent_buttons.items():
            active = name == accent
            button.setIcon(self.speaker_frames[0] if active else self.idle_speaker)

    def _next_accent(self):
        if self.pending_accents:
            accent = self.pending_accents.pop(0)
            index = self.accent_indices.get(accent)
            if index is None:
                self._speak(accent)
            else:
                self.recordings.setCurrentIndex(index)
                self._start_recording(accent)

    def _play_accent(self, accent):
        self.stop_playback()
        self.pending_accents = [accent]
        self._next_accent()

    def _play(self):
        self.stop_playback()
        self._start_recording(None)

    def _start_recording(self, accent):
        recording = self.recordings.currentData()
        if not recording:
            return
        display_accent = accent or self.recordings.currentData(Qt.ItemDataRole.UserRole + 1)
        player = QMediaPlayer(self)
        self.player = player
        player.setAudioOutput(self.output)

        def finish(failed=False):
            if self.player is not player:
                return
            self.player = None
            self._indicate_playback()
            player.stop()
            player.setAudioOutput(None)
            player.deleteLater()
            if failed and accent:
                self.accent_indices.pop(accent, None)
                button = self.accent_buttons[accent]
                button.setText(button.text().replace("真人发音", "系统发音"))
                button.setToolTip(f"播放{accent}（系统发音）")
                self._set_status(f"{accent}录音无法播放，使用系统发音")
                self._speak(accent)
            else:
                if failed:
                    self._set_status("无法播放录音")
                self._next_accent()

        def update_indicator(state):
            if self.player is player:
                playing = state == QMediaPlayer.PlaybackState.PlayingState
                self._indicate_playback(display_accent if playing else None)

        player.playbackStateChanged.connect(update_indicator)
        player.mediaStatusChanged.connect(lambda status: finish() if status == QMediaPlayer.MediaStatus.EndOfMedia else None)
        player.errorOccurred.connect(lambda error, message: finish(True))
        self.play_requested.emit()
        player.setSource(QUrl(recording[0]))
        if self.player is player:
            player.play()

    def _speak(self, accent):
        voice = "Daniel" if accent == "英音" else "Samantha"
        process = QProcess(self)
        self.speech = process

        def finish(failed):
            if self.speech is not process:
                return
            self.speech = None
            self._indicate_playback()
            process.deleteLater()
            if failed:
                self._set_status(f"{accent}系统朗读失败，请检查 macOS 的英语语音")
            self._next_accent()

        process.started.connect(lambda: self._indicate_playback(accent) if self.speech is process else None)
        process.finished.connect(lambda code, status: finish(code != 0))
        process.errorOccurred.connect(lambda err: finish(True) if err == QProcess.ProcessError.FailedToStart else None)
        self.play_requested.emit()
        process.start("/usr/bin/say", ["-v", voice, "--", self.heading.text()])

    def stop_playback(self):
        self._indicate_playback()
        self.pending_accents.clear()
        if self.player is not None:
            player, self.player = self.player, None
            player.stop()
            player.setAudioOutput(None)
            player.deleteLater()
        if self.speech is not None:
            process, self.speech = self.speech, None
            process.finished.connect(process.deleteLater)
            process.kill()

    def _open_credit(self):
        recording = self.recordings.currentData()
        if recording:
            QDesktopServices.openUrl(QUrl(pronunciation_credit(recording[1])))


class WordDetailDialog(QDialog):
    def __init__(self, context: VocabularyContext, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("vocabWordDialog")
        self.setStyleSheet(VOCABULARY_STYLE)
        self.setWindowTitle("单词详情")
        self.setMinimumSize(380, 300)
        self.resize(630, 600)
        self.context = context
        self.detail = WordDetail(context)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 3, 3)
        layout.setSpacing(0)
        layout.addWidget(self.detail, 1)
        grip = QSizeGrip(self)
        grip.setAccessibleName("调整单词详情窗口大小")
        layout.addWidget(grip, 0, Qt.AlignmentFlag.AlignRight)
        self.detail.word_map.related_word_requested.connect(self._follow)
        self.detail.word_map.back_requested.connect(self._go_back)
        self.finished.connect(self.detail.stop_playback)
        self.history = []

    def open_word(self, word: str, sense_id: str, source, chapter):
        self.history.clear()
        self.source = source
        self.chapter = chapter
        self._show_word(word, sense_id)
        self.show()
        self.raise_()
        self.activateWindow()

    def _show_word(self, word: str, sense_id: str):
        self.detail.show_request(WordDetailRequest(
            word=word, source=self.source, chapter=self.chapter, sense_id=sense_id,
            fallback_to_global=True,
        ))
        self.detail.word_map.back.setVisible(bool(self.history))

    def _follow(self, word: str, sense_id: str):
        current = self.detail.word_map.senses.currentData()
        self.history.append((self.detail.heading.text(), current[0] if current else None))
        self._show_word(word, sense_id)

    def _go_back(self):
        if self.history:
            self._show_word(*self.history.pop())


class VocabularyWorkspace(SidebarSplitter):
    play_requested = Signal()
    lookup_mode_changed = Signal()
    BATCH_SIZE = 300
    MAX_LOADED_WORDS = BATCH_SIZE * 3
    FILTER_DEBOUNCE_MS = 180
    BOOK_POSITION_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self, context: VocabularyContext):
        super().__init__(Qt.Orientation.Horizontal)
        self.context = context
        self.store = context.store
        self.settings = context.settings
        self.book = None
        self.loaded = False
        self._import = None
        self._loading_words = False
        self._has_previous_words = False
        self._has_next_words = False
        self.word_dialog = None
        self.additional_details = []
        self.setChildrenCollapsible(False)
        self.setStyleSheet(VOCABULARY_STYLE)

        sidebar = QWidget()
        sidebar.setObjectName("vocabSidebar")
        sidebar.setMinimumWidth(210)
        left = QVBoxLayout(sidebar)
        left.setContentsMargins(*SIDEBAR_LAYOUT_MARGINS)
        left.setSpacing(SIDEBAR_LAYOUT_SPACING)
        textbooks_heading = QLabel("词库")
        textbooks_heading.setObjectName("vocabSectionHeading")
        left.addWidget(textbooks_heading)
        self.textbooks = VocabularyComboBox()
        self.textbooks.setObjectName("vocabPicker")
        self.textbooks.setAccessibleName("词库")
        self.textbooks.setPlaceholderText("选择词库")
        self.textbooks.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        left.addWidget(self.textbooks)
        self.external_lookup = QCheckBox("用 EuDic 2 查词")
        self.external_lookup.setVisible(platform == "darwin")
        self.external_lookup.setChecked(
            platform == "darwin" and self.settings is not None
            and self.settings.value("vocabulary/externalLookup", False, type=bool)
        )
        self.external_lookup.setToolTip("勾选后，点击单词或按回车可在 EuDic 2 中查词")
        left.addWidget(self.external_lookup)
        self.lookup_status = QLabel()
        self.lookup_status.setObjectName("vocabStatus")
        self.lookup_status.setWordWrap(True)
        self.lookup_status.hide()
        left.addWidget(self.lookup_status)
        self.search = QLineEdit()
        self.search.setObjectName("vocabSearch")
        self.search.setPlaceholderText("按单词开头筛选")
        self.search.setClearButtonEnabled(True)
        search_row = QHBoxLayout()
        search_row.addWidget(self.search, 1)
        self.chapter_order = VocabularyComboBox()
        self.chapter_order.setObjectName("vocabPicker")
        self.chapter_order.setAccessibleName("章内单词排序")
        self.chapter_order.addItem("字母顺序", "alphabetical")
        self.chapter_order.addItem("课本顺序", "textbook")
        self.chapter_order.hide()
        search_row.addWidget(self.chapter_order)
        left.addLayout(search_row)
        self.words = QListWidget()
        self.words.setObjectName("vocabWords")
        self.words.setAccessibleName("单词列表")
        self.words.setUniformItemSizes(True)
        left.addWidget(self.words, 1)
        self.chapter_tree = SidebarTree()
        self.chapter_tree.setObjectName("vocabChapterTree")
        self.chapter_tree.setAccessibleName("章节单词列表")
        self.chapter_tree.setColumnCount(2)
        header = self.chapter_tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.chapter_tree.hide()
        left.addWidget(self.chapter_tree, 1)
        self.import_button = QPushButton("导入课本…")
        self.import_button.setObjectName("vocabSideAction")
        self.import_button.clicked.connect(self._choose_file)
        left.addWidget(self.import_button)
        self.addWidget(sidebar)

        self.detail = WordDetail(context)
        self.extension_directory = self.store.path.parent / (self.store.path.name + ".dictionaries")
        self.extension_settings = self.settings if self.settings is not None else QSettings(
            str(self.extension_directory.with_suffix(".extensions.ini")), QSettings.Format.IniFormat
        )
        self.extension_order = self.extension_settings.value("vocabulary/extensionOrder", [], type=list)
        self.hidden_extensions = self.extension_settings.value("vocabulary/hiddenExtensions", [], type=list)
        self.extension_import = None
        self._attach_extension_menu(self.detail)
        for cache in sorted(self.extension_directory.glob("*.sqlite")):
            if cache.name.endswith(".library.sqlite"):
                continue
            self.detail.add_extension(EtymologyDictionary(cache))
        self.detail.play_requested.connect(self.play_requested)
        self.detail.favorite_changed.connect(self._favorite_changed)
        self.detail.word_map.related_word_requested.connect(self._open_related_word)
        self.addWidget(self.detail)
        self.detail.setHidden(self.uses_external_lookup())
        self.setStretchFactor(1, 1)
        self.detail_split_sizes = [252, 700]
        self.setSizes(self.detail_split_sizes)

        self.filter_timer = QTimer(self)
        self.filter_timer.setSingleShot(True)
        self.filter_timer.setInterval(self.FILTER_DEBOUNCE_MS)
        self.filter_timer.timeout.connect(self._reset_words)
        self.search.textChanged.connect(self._schedule_filter)
        self.textbooks.currentIndexChanged.connect(self._refresh_chapters)
        self.chapter_order.currentIndexChanged.connect(self._change_chapter_order)
        self.chapter_tree.currentItemChanged.connect(self._show_tree_word)
        self.chapter_tree.itemClicked.connect(lambda item, _column: self._lookup_tree_word(item))
        self.words.currentTextChanged.connect(self._show_word)
        self.words.itemClicked.connect(lambda item: self._lookup_word(item.text()))
        self.words.installEventFilter(self)
        self.chapter_tree.installEventFilter(self)
        self.external_lookup.toggled.connect(self._change_lookup_mode)
        self.words.verticalScrollBar().valueChanged.connect(self._load_words_near_edge)
        saved_path = self.settings.value("vocabulary/wordmapPath", "", type=str) if self.settings is not None else ""
        project = Path(__file__).resolve().parent
        old_path = project.parent / "en_wordmap.eudic"
        candidates = [
            project / "vocabulary_data" / "local" / "en_wordmap.eudic",
            project / "downloads" / "en_wordmap.eudic",
            old_path,
        ]
        if saved_path and Path(saved_path).expanduser().resolve() != old_path:
            candidates.insert(0, Path(saved_path).expanduser())
        self.graph_title = self.settings.value("vocabulary/wordmapTitle", "欧路联想图谱", type=str) if self.settings is not None else "欧路联想图谱"
        for path in candidates:
            if path.is_file():
                self._set_wordmap(EudicWordMap(path))
                break
        self._apply_extension_display()
        self._show_word("")

    def _set_wordmap(self, wordmap):
        for detail in self._details():
            detail.word_map.eudic_wordmap = wordmap
            detail.graph_toggle.setText(self.graph_title)
            detail.graph_toggle.setAccessibleName(self.graph_title)
            detail.set_graph_word(detail.current_word)

    def _details(self):
        yield self.detail
        if self.word_dialog is not None:
            yield self.word_dialog.detail
        yield from self.additional_details

    def register_detail(self, detail: WordDetail) -> None:
        """Keep another workspace's shared detail component in dictionary sync."""
        if detail in self.additional_details:
            return
        self.additional_details.append(detail)
        self._attach_extension_menu(detail)
        for book, _, _ in self.detail.extensions.values():
            detail.add_extension(book)
        detail.word_map.eudic_wordmap = self.detail.word_map.eudic_wordmap
        detail.graph_toggle.setText(self.graph_title)
        detail.graph_toggle.setAccessibleName(self.graph_title)
        detail.set_extension_display(self.extension_order, self.hidden_extensions)
        detail.play_requested.connect(self.detail.stop_playback)
        self.detail.play_requested.connect(detail.stop_playback)
        detail.favorite_changed.connect(self._favorite_changed)

    def _attach_extension_menu(self, detail):
        menu = QMenu(detail.extension_button)
        manage = menu.addAction("管理展示…")
        manage.triggered.connect(lambda: self._manage_extensions(detail.window()))
        detail.import_extension_action = menu.addAction("导入词典…")
        detail.import_extension_action.setEnabled(self.extension_import is None)
        detail.import_extension_action.triggered.connect(self._choose_extension)
        detail.extension_button.setMenu(menu)

    def _extension_rows(self):
        titles = {}
        if self.detail.word_map.eudic_wordmap is not None:
            titles[WORDMAP_EXTENSION] = self.graph_title
        titles.update((book.path.name, book.title) for book, _, _ in self.detail.extensions.values())
        # Retain saved positions and append newly discovered dictionaries.
        order = dict.fromkeys([*self.extension_order, *titles])
        return [(key, titles[key]) for key in order if key in titles]

    def _apply_extension_display(self):
        order = [key for key, _ in self._extension_rows()]
        for detail in self._details():
            detail.set_extension_display(order, self.hidden_extensions)

    def _manage_extensions(self, parent):
        dialog = ExtensionDisplayDialog(self._extension_rows(), self.hidden_extensions, parent)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.extension_order, self.hidden_extensions = dialog.preferences()
                self.extension_settings.setValue("vocabulary/extensionOrder", self.extension_order)
                self.extension_settings.setValue("vocabulary/hiddenExtensions", self.hidden_extensions)
                self._apply_extension_display()
        finally:
            dialog.deleteLater()

    def _choose_extension(self):
        if self.extension_import is not None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "导入扩充词典", "", "欧路词典 (*.eudic)"
        )
        if not path:
            return
        source = Path(path)
        default = (
            "欧路联想图谱" if source.stem == "en_wordmap"
            else {"cigen_en_new": "英语词根词缀记忆词典"}.get(source.stem, source.stem)
        )
        title, ok = QInputDialog.getText(self, "导入扩充词典", "词典名称", text=default)
        if not ok:
            return
        self.extension_import = ExtensionImport(source, self.extension_directory, title.strip() or default)
        for detail in self._details():
            detail.import_extension_action.setEnabled(False)
            detail.import_extension_action.setText("正在导入…")
        self.extension_import.signals.finished.connect(self._extension_finished, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(self.extension_import)

    def _extension_finished(self, result, error):
        title = self.extension_import.title
        self.extension_import = None
        for detail in self._details():
            detail.import_extension_action.setEnabled(True)
            detail.import_extension_action.setText("导入词典…")
        if error:
            QMessageBox.warning(self, "扩充词典导入失败", error)
        elif isinstance(result, EudicWordMap):
            self.graph_title = title
            if self.settings is not None:
                self.settings.setValue("vocabulary/wordmapPath", str(result.path))
                self.settings.setValue("vocabulary/wordmapTitle", title)
            self._set_wordmap(result)
        else:
            for detail in self._details():
                detail.add_extension(result)
        if not error:
            self._apply_extension_display()

    def uses_external_lookup(self):
        return platform == "darwin" and self.external_lookup.isChecked()

    def _change_lookup_mode(self, _checked):
        external = self.uses_external_lookup()
        if self.settings is not None:
            self.settings.setValue("vocabulary/externalLookup", external)
        self.lookup_status.hide()
        if external:
            self.detail_split_sizes = self.sizes()
        self.detail.setHidden(external)
        if external:
            self.stop_playback()
            if self.word_dialog is not None:
                self.word_dialog.close()
        else:
            item = self.chapter_tree.currentItem() if not self.chapter_tree.isHidden() else self.words.currentItem()
            if not self.chapter_tree.isHidden():
                self._show_tree_word(item, None)
            else:
                self._show_word(item.text() if item is not None else "")
        self.lookup_mode_changed.emit()
        if not external:
            self.setSizes(self.detail_split_sizes)

    def _lookup_word(self, word):
        if self.uses_external_lookup() and word:
            self.lookup_status.hide()
            open_eudic(word, self, self._lookup_failed)

    def _lookup_failed(self, message):
        if self.uses_external_lookup():
            self.lookup_status.setText(message)
            self.lookup_status.show()

    def _lookup_tree_word(self, item):
        if item is not None and item.parent() is not None:
            self._lookup_word(item.text(0))

    def eventFilter(self, watched, event):
        if (
            self.uses_external_lookup()
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not event.isAutoRepeat()
        ):
            item = watched.currentItem()
            if watched is self.chapter_tree:
                self._lookup_tree_word(item)
            elif watched is self.words and item is not None:
                self._lookup_word(item.text())
            return True
        return super().eventFilter(watched, event)

    def _schedule_filter(self, _text):
        self.filter_timer.start()

    def ensure_loaded(self):
        if self.loaded:
            return
        try:
            if not any(library.id == "ielts-zhenjing" for library in self.context.libraries):
                self.book = Textbook(DATA / "ielts-zhenjing.json")
            self._refresh_textbooks()
        except (OSError, sqlite3.Error) as error:
            self.detail._set_status(f"无法打开课本：{error}")
        else:
            self.loaded = True

    def _refresh_textbooks(self, selected_id=None):
        textbooks = self.store.dictionaries()
        word_counts = self.store.dictionary_word_counts()
        textbooks = [
            row for row in textbooks
            if row[1] not in {"ECDICT 精选", "Wiktionary 精选", "雅思词汇真经-刘洪波"}
        ]
        self.textbooks.blockSignals(True)
        self.textbooks.clear()
        self.textbooks.addItem(f"生词本（{self.store.favorite_count():,} 词）", FAVORITES_SOURCE)
        libraries = sorted(
            self.context.libraries,
            key=lambda library: (library is not self.context.primary_library, library.title.casefold()),
        )
        for library in libraries:
            count = int(library.metadata.get("distinct_word_count", "0"))
            self.textbooks.addItem(f"{library.title}（{count:,} 词）", f"library:{library.id}")
            if library is self.context.primary_library:
                self.textbooks.setItemData(
                    self.textbooks.count() - 1, "主要词库", Qt.ItemDataRole.ToolTipRole,
                )
        if self.book is not None:
            self.textbooks.addItem(f"《{self.book.title}》（{len(self.book.by_word):,} 词）", self.book.id)
        for dictionary_id, name, _ in textbooks:
            title = name
            self.textbooks.addItem(f"{title}（{word_counts.get(dictionary_id, 0):,} 词）", dictionary_id)
            self.textbooks.setItemData(self.textbooks.count() - 1, name, Qt.ItemDataRole.ToolTipRole)
        if selected_id is None:
            ielts_library = next(
                (library for library in libraries if library.id == "ielts-zhenjing"), None,
            )
            if ielts_library is not None:
                selected_id = f"library:{ielts_library.id}"
            elif self.book is not None:
                selected_id = self.book.id
            elif libraries:
                selected_id = f"library:{libraries[0].id}"
            elif textbooks:
                selected_id = textbooks[0][0]
            else:
                selected_id = FAVORITES_SOURCE
        index = self.textbooks.findData(selected_id)
        self.textbooks.setCurrentIndex(max(0, index) if self.textbooks.count() else -1)
        self.textbooks.blockSignals(False)
        self._refresh_chapters()

    def _selected_book(self):
        if self.book is not None and self.textbooks.currentData() == self.book.id:
            return self.book
        return None

    def _selected_library(self):
        selected = self.textbooks.currentData()
        return next(
            (library for library in self.context.libraries if selected == f"library:{library.id}"),
            None,
        )

    def _refresh_chapters(self):
        dictionary_id = self.textbooks.currentData()
        chapters = {}
        error = None
        book = self._selected_book()
        library = self._selected_library()
        if library is not None:
            try:
                chapters = library.chapter_words()
            except (OSError, sqlite3.Error) as read_error:
                error = read_error
        elif book:
            chapters = {title: [entry["term"] for entry in entries]
                        for title, entries in book.by_chapter.items()}
        elif dictionary_id is not None and dictionary_id != FAVORITES_SOURCE:
            try:
                chapters = self.store.chapter_words(dictionary_id)
            except (OSError, sqlite3.Error) as read_error:
                error = read_error
        order = "textbook" if book or (library is not None and library.has_chapters) else "alphabetical"
        if self.settings is not None:
            order = self.settings.value(self._chapter_order_key(), order)
        self.chapter_order.blockSignals(True)
        self.chapter_order.setCurrentIndex(max(0, self.chapter_order.findData(order)))
        self.chapter_order.blockSignals(False)
        self.chapter_order.setVisible(bool(chapters))
        self.chapter_tree.stop_tree_animations()
        self.chapter_tree.blockSignals(True)
        self.chapter_tree.clear()
        for chapter, words in chapters.items():
            title = chapter or "未分章"
            group = QTreeWidgetItem(self.chapter_tree, [title, f"{len(words):,} 词"])
            group.setFlags(group.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            group.setData(0, Qt.ItemDataRole.UserRole, chapter)
            group.setToolTip(0, f"{title}（{len(words):,} 词）")
            word_positions = enumerate(words)
            if self.chapter_order.currentData() == "alphabetical":
                word_positions = sorted(word_positions, key=lambda entry: entry[1].casefold())
            for position, word in word_positions:
                item = QTreeWidgetItem(group, [word])
                item.setData(0, Qt.ItemDataRole.UserRole, word)
                item.setData(0, self.BOOK_POSITION_ROLE, position)
        self.chapter_tree.blockSignals(False)
        self.chapter_tree.setVisible(bool(chapters))
        self.words.setVisible(not chapters)
        self._reset_words()
        if error is not None:
            self.detail._set_status(f"无法读取章节：{error}")

    def _chapter_order_key(self):
        return f"vocabulary/chapterOrder/{self.textbooks.currentData()}"

    def _change_chapter_order(self):
        order = self.chapter_order.currentData()
        if self.settings is not None:
            self.settings.setValue(self._chapter_order_key(), order)
        tree = self.chapter_tree
        tree.finish_tree_animations()
        current = tree.currentItem()
        tree.blockSignals(True)
        for index in range(tree.topLevelItemCount()):
            group = tree.topLevelItem(index)
            expanded = group.isExpanded()
            hidden = [group.child(row) for row in range(group.childCount()) if group.child(row).isHidden()]
            items = group.takeChildren()
            if order == "alphabetical":
                items.sort(key=lambda item: (item.text(0).casefold(), item.data(0, self.BOOK_POSITION_ROLE)))
            else:
                items.sort(key=lambda item: item.data(0, self.BOOK_POSITION_ROLE))
            group.addChildren(items)
            for item in hidden:
                item.setHidden(True)
            group.setExpanded(expanded)
        tree.setCurrentItem(current)
        tree.blockSignals(False)

    def _choose_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "导入课本", "", "英语词表 (*.csv *.jsonl *.jsonl.gz)"
        )
        if path:
            self.import_file(Path(path))

    def import_file(self, path: Path):
        if self._import is not None:
            return
        self.import_button.setEnabled(False)
        self.import_button.setText("正在导入…")
        self._import = DictionaryImport(self.store, path)
        self._import.signals.finished.connect(self._import_finished, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(self._import)

    def _import_finished(self, dictionary_id, error):
        self._import = None
        self.import_button.setEnabled(True)
        self.import_button.setText("导入课本…")
        if error:
            QMessageBox.warning(self, "课本导入失败", error)
            return
        self.search.clear()
        try:
            self._refresh_textbooks(dictionary_id)
        except (OSError, sqlite3.Error) as read_error:
            self.detail._set_status(f"课本已导入，但无法刷新列表：{read_error}")

    def _reset_words(self):
        self.filter_timer.stop()
        if self.chapter_tree.topLevelItemCount():
            self._filter_chapter_tree()
            return
        previous = self.words.currentItem()
        selected = previous.text() if previous else ""
        self.words.clear()
        self._has_previous_words = False
        self._has_next_words = False
        self._show_word("")
        self._append_words()
        matches = self.words.findItems(selected, Qt.MatchFlag.MatchExactly)
        if matches:
            self.words.setCurrentItem(matches[0])
        elif self.words.count():
            self.words.setCurrentRow(0)

    def _filter_chapter_tree(self):
        self.chapter_tree.finish_tree_animations()
        prefix = self.search.text().strip().casefold()
        current = self.chapter_tree.currentItem()
        any_matches = False
        for index in range(self.chapter_tree.topLevelItemCount()):
            group = self.chapter_tree.topLevelItem(index)
            has_matches = False
            for row in range(group.childCount()):
                item = group.child(row)
                matches = item.text(0).casefold().startswith(prefix)
                item.setHidden(not matches)
                has_matches |= matches
            group.setHidden(not has_matches)
            if prefix and has_matches:
                group.setExpanded(True)
            any_matches |= has_matches
        if current is not None and current.isHidden():
            self.chapter_tree.setCurrentItem(None)
        if self.chapter_tree.currentItem() is None:
            self._show_word("")
        if not any_matches:
            self.detail._set_status("没有匹配的单词")

    def _show_tree_word(self, item, _previous):
        self._show_word(item.text(0) if item is not None and item.parent() is not None else "")

    def _append_words(self):
        dictionary_id = self.textbooks.currentData()
        if self._loading_words or dictionary_id is None or (self.words.count() and not self._has_next_words):
            return
        last = self.words.item(self.words.count() - 1)
        anchor = self._visible_anchor()
        selected = self.words.currentItem()
        selected_word = selected.text() if selected is not None else None
        self._loading_words = True
        signals_were_blocked = self.words.blockSignals(True)
        try:
            library = self._selected_library()
            if dictionary_id == FAVORITES_SOURCE:
                words = self.store.favorite_words(
                    self.search.text().strip(), last.text() if last else "", self.BATCH_SIZE + 1,
                )
            elif library is not None:
                words = library.words(
                    self.search.text().strip(), last.text() if last else "", self.BATCH_SIZE + 1,
                )
            else:
                words = self.store.words(
                    dictionary_id, self.search.text().strip(), last.text() if last else "", self.BATCH_SIZE + 1,
                )
            self._has_next_words = len(words) > self.BATCH_SIZE
            self.words.addItems(words[:self.BATCH_SIZE])
            overflow = self.words.count() - self.MAX_LOADED_WORDS
            if overflow > 0:
                for _ in range(overflow):
                    self.words.takeItem(0)
                self._has_previous_words = True
                self._restore_anchor(anchor)
        except (OSError, sqlite3.Error) as error:
            self.detail._set_status(f"无法读取单词：{error}")
            return
        finally:
            self.words.blockSignals(signals_were_blocked)
            self._loading_words = False
        self._refresh_removed_selection(selected_word, signals_were_blocked)
        if not self.words.count():
            self.detail._set_status("没有匹配的单词")

    def _prepend_words(self):
        dictionary_id = self.textbooks.currentData()
        if self._loading_words or dictionary_id is None or not self._has_previous_words or not self.words.count():
            return
        first = self.words.item(0)
        anchor = self._visible_anchor() or first.text()
        selected = self.words.currentItem()
        selected_word = selected.text() if selected is not None else None
        self._loading_words = True
        signals_were_blocked = self.words.blockSignals(True)
        try:
            library = self._selected_library()
            if dictionary_id == FAVORITES_SOURCE:
                words = self.store.favorite_words_before(
                    self.search.text().strip(), first.text(), self.BATCH_SIZE + 1,
                )
            elif library is not None:
                words = library.words_before(
                    self.search.text().strip(), first.text(), self.BATCH_SIZE + 1,
                )
            else:
                words = self.store.words_before(
                    dictionary_id, self.search.text().strip(), first.text(), self.BATCH_SIZE + 1,
                )
            self._has_previous_words = len(words) > self.BATCH_SIZE
            self.words.insertItems(0, words[-self.BATCH_SIZE:])
            overflow = self.words.count() - self.MAX_LOADED_WORDS
            if overflow > 0:
                for _ in range(overflow):
                    self.words.takeItem(self.words.count() - 1)
                self._has_next_words = True
            self._restore_anchor(anchor)
        except (OSError, sqlite3.Error) as error:
            self.detail._set_status(f"无法读取单词：{error}")
            return
        finally:
            self.words.blockSignals(signals_were_blocked)
            self._loading_words = False
        self._refresh_removed_selection(selected_word, signals_were_blocked)

    def _visible_anchor(self):
        item = self.words.itemAt(self.words.viewport().rect().topLeft())
        return item.text() if item is not None else None

    def _restore_anchor(self, word):
        if not word:
            return
        matches = self.words.findItems(word, Qt.MatchFlag.MatchExactly)
        if matches:
            self.words.scrollToItem(matches[0], QListWidget.ScrollHint.PositionAtTop)

    def _refresh_removed_selection(self, selected_word, signals_were_blocked):
        if signals_were_blocked or not selected_word:
            return
        if self.words.findItems(selected_word, Qt.MatchFlag.MatchExactly):
            return
        current = self.words.currentItem()
        if current is None and self.words.count():
            self.words.setCurrentRow(0)
        elif current is not None:
            self._show_word(current.text())

    def _load_words_near_edge(self, value):
        if self._loading_words or self.words.isHidden() or not self.words.count():
            return
        scrollbar = self.words.verticalScrollBar()
        margin = max(scrollbar.pageStep() // 3, scrollbar.singleStep() * 3)
        if value <= scrollbar.minimum() + margin and self._has_previous_words:
            self._prepend_words()
        elif value >= scrollbar.maximum() - margin and self._has_next_words:
            self._append_words()

    def _show_word(self, word: str):
        if self.uses_external_lookup():
            return
        if self.context.primary_library is not None:
            self.detail.show_request(WordDetailRequest(word=word, autoplay=True))
            return
        if self.textbooks.currentData() == FAVORITES_SOURCE:
            self.detail.show_request(WordDetailRequest(word=word, autoplay=True))
            return
        sense_id = None
        book = self._selected_book()
        chapter = self._selected_chapter()
        if book:
            item = self.chapter_tree.currentItem()
            entry = None
            if word and chapter is not None and item is not None:
                entry = book.by_chapter[chapter][item.data(0, self.BOOK_POSITION_ROLE)]
            self.detail.show_request(WordDetailRequest(
                word=word, source=book, chapter=chapter, source_entry=entry,
                sense_id=sense_id, autoplay=True,
            ))
        else:
            self.detail.show_request(WordDetailRequest(
                word=word, source=self.textbooks.currentData(), chapter=chapter,
                sense_id=sense_id, autoplay=True,
            ))

    def _favorite_changed(self, word: str, favorite: bool) -> None:
        for detail in self._details():
            detail.set_favorite_state(word, favorite)
        index = self.textbooks.findData(FAVORITES_SOURCE)
        if index >= 0:
            self.textbooks.setItemText(index, f"生词本（{self.store.favorite_count():,} 词）")
        if self.textbooks.currentData() == FAVORITES_SOURCE:
            self._reset_words()

    def _selected_chapter(self):
        item = self.chapter_tree.currentItem()
        if item is not None and item.parent() is not None:
            return item.parent().data(0, Qt.ItemDataRole.UserRole)
        return None

    def _open_related_word(self, word: str, sense_id: str):
        self.detail.stop_playback()
        if self.word_dialog is None:
            self.word_dialog = WordDetailDialog(self.context, self)
            self._attach_extension_menu(self.word_dialog.detail)
            for book, _, _ in self.detail.extensions.values():
                self.word_dialog.detail.add_extension(book)
            if self.detail.word_map.eudic_wordmap is not None:
                self._set_wordmap(self.detail.word_map.eudic_wordmap)
            self._apply_extension_display()
            self.word_dialog.detail.play_requested.connect(self.play_requested)
            self.word_dialog.detail.play_requested.connect(self.detail.stop_playback)
            self.detail.play_requested.connect(self.word_dialog.detail.stop_playback)
            self.word_dialog.detail.favorite_changed.connect(self._favorite_changed)
        source = self._selected_book() or self.textbooks.currentData()
        if source == FAVORITES_SOURCE:
            source = None
        self.word_dialog.open_word(word, sense_id, source, self._selected_chapter())

    def stop_playback(self):
        for detail in self._details():
            detail.stop_playback()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self.word_dialog is not None:
            self.word_dialog.close()
