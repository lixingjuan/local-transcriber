#!/usr/bin/env python3
"""Desktop interface for the local audio/video transcriber."""

from __future__ import annotations

import contextlib
import io
import sys
import threading
import traceback
from pathlib import Path
from urllib.parse import urlparse

from PySide6.QtCore import QEvent, QObject, QPointF, QSettings, Qt, QThread, QUrl, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QPainter,
    QPalette,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from transcribe import (
    build_dialogue,
    diarize,
    download_audio,
    is_url,
    transcribe,
    write_dialogue_outputs,
    write_outputs,
)


MEDIA_FILTER = (
    "音视频文件 (*.mp3 *.m4a *.wav *.flac *.aac *.ogg *.mp4 *.mov *.mkv *.webm *.avi);;"
    "所有文件 (*)"
)
MEDIA_EXTENSIONS = {
    ".mp3",
    ".m4a",
    ".wav",
    ".flac",
    ".aac",
    ".ogg",
    ".mp4",
    ".mov",
    ".mkv",
    ".webm",
    ".avi",
}
MODEL_LABELS = {
    "快速（base）": "base",
    "标准（small，推荐）": "small",
    "高精度（medium）": "medium",
    "最高精度（large-v3）": "large-v3",
}
MODEL_DETAILS = {
    "快速（base）": "速度最快，占用较少，适合快速整理。",
    "标准（small，推荐）": "速度与准确率较均衡，推荐大多数场景。",
    "高精度（medium）": "准确率更高，但耗时和内存占用明显增加。",
    "最高精度（large-v3）": "效果最好，下载体积、耗时和内存占用最高。",
}
DESKTOP_LANGUAGE = "en"
class SoftBackground(QWidget):
    """Warm app background with a restrained blue glow."""

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#fafaf9"))
        radius = max(self.width(), self.height()) * 0.72
        glow = QRadialGradient(QPointF(self.width() * 0.5, -40), radius)
        glow.setColorAt(0.0, QColor(211, 234, 250, 120))
        glow.setColorAt(0.52, QColor(231, 243, 251, 48))
        glow.setColorAt(1.0, QColor(250, 250, 249, 0))
        painter.fillRect(self.rect(), glow)
        super().paintEvent(event)


class SignalWriter(io.TextIOBase):
    """Send print output from the worker to the UI log."""

    def __init__(self, signal: Signal) -> None:
        super().__init__()
        self.signal = signal
        self._pending = ""

    def write(self, value: str) -> int:
        self._pending += value
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            if line.strip():
                self.signal.emit(line)
        return len(value)

    def flush(self) -> None:
        if self._pending.strip():
            self.signal.emit(self._pending.rstrip())
        self._pending = ""


class CleanComboBox(QComboBox):
    """Combo box with a predictable arrow that does not overlap its border."""

    def __init__(self) -> None:
        super().__init__()
        self.arrow_label = QLabel("⌄", self)
        self.arrow_label.setObjectName("comboArrow")
        self.arrow_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.arrow_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(event)
        self.arrow_label.setGeometry(self.width() - 36, 0, 32, self.height())
        self.arrow_label.raise_()


class PointerButton(QPushButton):
    """Use a hand cursor only while the button can be clicked."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._sync_cursor()

    def changeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            self._sync_cursor()

    def _sync_cursor(self) -> None:
        shape = (
            Qt.CursorShape.PointingHandCursor
            if self.isEnabled()
            else Qt.CursorShape.ArrowCursor
        )
        self.setCursor(shape)


class TranscriptionWorker(QObject):
    log = Signal(str)
    stage = Signal(str)
    completed = Signal(list, str)
    failed = Signal(str)
    cancelled = Signal()
    finished = Signal()

    def __init__(
        self,
        source: str,
        model: str,
        language: str | None,
        output_dir: Path,
        dialogue: bool,
        speakers: int | None,
    ) -> None:
        super().__init__()
        self.source = source
        self.model = model
        self.language = language
        self.output_dir = output_dir
        self.dialogue = dialogue
        self.speakers = speakers
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def _ensure_active(self) -> None:
        if self.is_cancelled():
            raise RuntimeError("操作已取消。")

    @Slot()
    def run(self) -> None:
        writer = SignalWriter(self.log)
        try:
            with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
                self.stage.emit("正在准备素材…")
                media_path = self._resolve_media()
                self._ensure_active()
                self.stage.emit("正在识别语音…")
                segments, words, metadata = transcribe(
                    media_path=media_path,
                    model_name=self.model,
                    language=self.language,
                    task="transcribe",
                    cancel_check=self.is_cancelled,
                )
                self._ensure_active()
                if not segments:
                    raise RuntimeError("没有识别到语音内容。")

                self.stage.emit("正在写入结果…")
                paths = write_outputs(
                    segments=segments,
                    metadata=metadata,
                    output_dir=self.output_dir,
                    stem=media_path.stem,
                )
                if self.dialogue:
                    self._ensure_active()
                    if not words:
                        raise RuntimeError("没有获得词级时间信息，无法生成对话稿。")
                    self.stage.emit("正在识别不同说话人…")
                    spans = diarize(
                        media_path, self.speakers, cancel_check=self.is_cancelled
                    )
                    self._ensure_active()
                    turns = build_dialogue(words, spans)
                    if not turns:
                        raise RuntimeError("无法把转写内容匹配到说话人。")
                    paths.extend(
                        write_dialogue_outputs(
                            turns, self.output_dir, media_path.stem
                        )
                    )
                writer.flush()
                self._ensure_active()
                self.completed.emit([str(path) for path in paths], str(self.output_dir))
        except Exception as exc:  # Keep third-party model errors visible in the UI.
            writer.flush()
            if self.is_cancelled():
                self.cancelled.emit()
            else:
                self.log.emit(traceback.format_exc())
                self.failed.emit(str(exc))
        finally:
            self.finished.emit()

    def _resolve_media(self) -> Path:
        if is_url(self.source):
            self.stage.emit("正在下载链接内容…")
            return download_audio(
                self.source, Path("downloads"), cancel_check=self.is_cancelled
            ).resolve()
        path = Path(self.source).expanduser().resolve()
        if not path.is_file():
            raise RuntimeError(f"找不到文件：{path}")
        return path


class DropArea(QFrame):
    file_selected = Signal(str)
    link_requested = Signal()
    source_cleared = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)
        self.setFixedHeight(300)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._drag_active = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack)

        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.setSpacing(8)
        icon = QLabel("≋")
        icon.setObjectName("waveIcon")
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setFixedSize(52, 52)
        title = QLabel("添加音频或视频")
        title.setObjectName("dropTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drop_hint = QLabel("将本地文件拖放到这里")
        drop_hint.setObjectName("secondaryText")
        drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        formats = QLabel("支持 MP3、M4A、WAV、FLAC、MP4、MOV、WebM 等")
        formats.setObjectName("tertiaryText")
        formats.setAlignment(Qt.AlignmentFlag.AlignCenter)
        button = PointerButton("选择本地文件")
        button.setObjectName("softButton")
        button.clicked.connect(self.choose_file)
        link_button = PointerButton("粘贴视频链接")
        link_button.setObjectName("linkButton")
        link_button.setFlat(True)
        link_button.clicked.connect(self.link_requested.emit)
        empty_layout.addWidget(icon, alignment=Qt.AlignmentFlag.AlignCenter)
        empty_layout.addSpacing(4)
        empty_layout.addWidget(title)
        empty_layout.addWidget(drop_hint)
        empty_layout.addWidget(formats)
        empty_layout.addSpacing(4)
        empty_layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(link_button, alignment=Qt.AlignmentFlag.AlignCenter)
        self.stack.addWidget(empty)

        selected = QWidget()
        selected_layout = QHBoxLayout(selected)
        selected_layout.setContentsMargins(18, 16, 18, 16)
        selected_layout.setSpacing(14)
        selected_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        selected_icon = QLabel("♪")
        selected_icon.setObjectName("selectedIcon")
        selected_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        selected_icon.setFixedSize(48, 48)
        selected_copy = QVBoxLayout()
        selected_copy.setSpacing(4)
        self.source_name = QLabel()
        self.source_name.setObjectName("sourceName")
        self.source_name.setWordWrap(True)
        self.source_detail = QLabel()
        self.source_detail.setObjectName("secondaryText")
        selected_copy.addWidget(self.source_name)
        selected_copy.addWidget(self.source_detail)
        selected_copy_widget = QWidget()
        selected_copy_widget.setLayout(selected_copy)
        selected_copy_widget.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        remove_button = PointerButton("移除")
        remove_button.setObjectName("linkButton")
        remove_button.setFlat(True)
        remove_button.clicked.connect(self.source_cleared.emit)
        selected_layout.addWidget(selected_icon)
        selected_layout.addWidget(selected_copy_widget, 1)
        selected_layout.addWidget(remove_button)
        self.stack.addWidget(selected)

    def show_source(self, name: str, detail: str, tooltip: str = "") -> None:
        self.source_name.setText(name)
        self.source_name.setToolTip(tooltip or name)
        self.source_detail.setText(detail)
        self.stack.setCurrentIndex(1)

    def clear_source(self) -> None:
        self.stack.setCurrentIndex(0)

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        border = QColor("#2787e3") if self._drag_active else QColor("#dfe6ec")
        painter.setBrush(QColor(255, 255, 255, 238))
        painter.setPen(QPen(border, 2 if self._drag_active else 1))
        painter.drawRoundedRect(rect, 18, 18)
        super().paintEvent(event)

    @Slot()
    def choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择音频或视频", "", MEDIA_FILTER)
        if path:
            self.file_selected.emit(path)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            self._drag_active = True
            self.update()
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._drag_active = False
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        self._drag_active = False
        self.update()
        if urls and urls[0].isLocalFile():
            path = urls[0].toLocalFile()
            if Path(path).suffix.lower() not in MEDIA_EXTENSIONS:
                QMessageBox.warning(
                    self,
                    "不支持的文件",
                    "请选择常见的音频或视频文件。支持 MP3、M4A、WAV、FLAC、"
                    "AAC、OGG、MP4、MOV、MKV、WebM 和 AVI。",
                )
                event.acceptProposedAction()
                return
            self.file_selected.emit(path)
            event.acceptProposedAction()


class LinkImportDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("从视频链接导入")
        self.setModal(True)
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        title = QLabel("从视频链接导入")
        title.setObjectName("dialogTitle")
        intro = QLabel("粘贴 YouTube 等支持的视频网址")
        intro.setObjectName("secondaryText")
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://…")
        self.url_edit.setAccessibleName("视频网址")
        self.url_edit.setMinimumWidth(410)
        self.error_label = QLabel("请输入以 http:// 或 https:// 开头的完整网址。")
        self.error_label.setObjectName("errorText")
        self.error_label.setVisible(False)
        note = QLabel("链接内容需要联网下载，下载完成后仍在本机进行转写。")
        note.setObjectName("dialogNote")
        note.setWordWrap(True)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.Ok
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("导入")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        self.import_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
        self.import_button.setObjectName("dialogPrimaryButton")
        self.cancel_button.setObjectName("dialogSecondaryButton")
        self.import_button.setDefault(True)
        self.import_button.setAutoDefault(True)
        self.cancel_button.setAutoDefault(False)
        self.import_button.setEnabled(False)
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_button.setCursor(Qt.CursorShape.ArrowCursor)
        for button in (self.cancel_button, self.import_button):
            button.setMinimumSize(88, 38)
        buttons.layout().setSpacing(10)
        self.url_edit.textChanged.connect(self._validate_url)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(title)
        layout.addWidget(intro)
        layout.addWidget(self.url_edit)
        layout.addWidget(self.error_label)
        layout.addWidget(note)
        layout.addSpacing(4)
        layout.addWidget(buttons)

    @Slot(str)
    def _validate_url(self, text: str) -> None:
        value = text.strip()
        valid = is_url(value)
        self.import_button.setEnabled(valid)
        self.import_button.setCursor(
            Qt.CursorShape.PointingHandCursor
            if valid
            else Qt.CursorShape.ArrowCursor
        )
        self.error_label.setVisible(bool(value) and not valid)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.thread: QThread | None = None
        self.worker: TranscriptionWorker | None = None
        self.last_output_dir: Path | None = None
        self._height_before_details: int | None = None
        self._close_after_cancel = False
        self.settings = QSettings("LocalTranscriber", "LocalTranscriber")

        self.setWindowTitle("本地音视频转文字")
        self.setMinimumSize(900, 620)
        self.resize(1040, 700)
        self._build_ui()
        self._restore_settings()

    def _build_ui(self) -> None:
        central = SoftBackground()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(24, 22, 24, 24)

        self.page_stack = QStackedWidget()
        outer.addWidget(self.page_stack)

        # Initial state: one clear entry point and no premature settings.
        self.initial_page = QWidget()
        initial_layout = QVBoxLayout(self.initial_page)
        initial_layout.setContentsMargins(0, 0, 0, 0)
        initial_layout.addStretch(2)

        self.initial_content = QWidget()
        self.initial_content.setFixedWidth(820)
        self.initial_content.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        initial_content_layout = QVBoxLayout(self.initial_content)
        initial_content_layout.setContentsMargins(0, 0, 0, 0)
        initial_content_layout.setSpacing(12)

        heading = QLabel("让声音变成文字")
        heading.setObjectName("heading")
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        intro = QLabel("添加音频或视频，转写将在本机完成")
        intro.setObjectName("secondaryText")
        intro.setAlignment(Qt.AlignmentFlag.AlignCenter)
        initial_content_layout.addWidget(heading)
        initial_content_layout.addWidget(intro)
        initial_content_layout.addSpacing(10)

        self.drop_area = DropArea()
        self.drop_area.file_selected.connect(self.set_source)
        self.drop_area.link_requested.connect(self._show_link_dialog)
        self.drop_area.source_cleared.connect(self._clear_source)
        initial_content_layout.addWidget(self.drop_area)
        drop_shadow = QGraphicsDropShadowEffect(self.drop_area)
        drop_shadow.setBlurRadius(30)
        drop_shadow.setOffset(0, 8)
        drop_shadow.setColor(QColor(36, 72, 104, 24))
        self.drop_area.setGraphicsEffect(drop_shadow)

        capability = QLabel("支持常见音视频格式  ·  当前仅支持英语  ·  文件不会上传")
        capability.setObjectName("tertiaryText")
        capability.setAlignment(Qt.AlignmentFlag.AlignCenter)
        initial_content_layout.addWidget(capability)
        initial_layout.addWidget(
            self.initial_content, 0, Qt.AlignmentFlag.AlignHCenter
        )
        initial_layout.addStretch(3)
        self.page_stack.addWidget(self.initial_page)

        self.source_edit = QLineEdit(self)
        self.source_edit.setVisible(False)

        # Workspace state: stable task controls on the left, status and results on the right.
        self.workspace_page = QWidget()
        workspace_layout = QHBoxLayout(self.workspace_page)
        workspace_layout.setContentsMargins(0, 0, 0, 0)
        workspace_layout.setSpacing(18)

        self.control_panel = QFrame()
        self.control_panel.setObjectName("controlPanel")
        self.control_panel.setFixedWidth(360)
        control_layout = QVBoxLayout(self.control_panel)
        control_layout.setContentsMargins(18, 18, 18, 18)
        control_layout.setSpacing(13)

        task_title = QLabel("当前任务")
        task_title.setObjectName("sectionTitle")
        control_layout.addWidget(task_title)

        source_card = QFrame()
        source_card.setObjectName("sourceCard")
        source_layout = QVBoxLayout(source_card)
        source_layout.setContentsMargins(12, 11, 12, 10)
        source_layout.setSpacing(4)
        source_header = QHBoxLayout()
        self.workspace_source_name = QLabel()
        self.workspace_source_name.setObjectName("sourceName")
        self.workspace_source_name.setWordWrap(True)
        remove_source = PointerButton("移除")
        remove_source.setObjectName("linkButton")
        remove_source.setFlat(True)
        remove_source.clicked.connect(self._clear_source)
        self.remove_source_button = remove_source
        source_header.addWidget(self.workspace_source_name, 1)
        source_header.addWidget(remove_source)
        self.workspace_source_detail = QLabel()
        self.workspace_source_detail.setObjectName("secondaryText")
        source_layout.addLayout(source_header)
        source_layout.addWidget(self.workspace_source_detail)
        control_layout.addWidget(source_card)

        self.settings_box = QFrame()
        self.settings_box.setObjectName("settingsPanel")
        settings_layout = QVBoxLayout(self.settings_box)
        settings_layout.setContentsMargins(0, 2, 0, 0)
        settings_layout.setSpacing(10)
        settings_title = QLabel("转写设置")
        settings_title.setObjectName("sectionTitle")
        settings_layout.addWidget(settings_title)

        settings_grid = QGridLayout()
        settings_grid.setContentsMargins(0, 0, 0, 0)
        settings_grid.setHorizontalSpacing(24)
        settings_grid.setVerticalSpacing(8)
        settings_grid.setColumnStretch(0, 1)
        settings_grid.setColumnStretch(1, 1)

        self.model_combo = CleanComboBox()
        self.model_combo.addItems(MODEL_LABELS.keys())
        self.model_combo.setAccessibleName("识别精度")
        self.model_combo.setCurrentText("标准（small，推荐）")
        model_label = QLabel("识别精度")
        model_label.setBuddy(self.model_combo)
        settings_grid.addWidget(model_label, 0, 0, 1, 2)
        settings_grid.addWidget(self.model_combo, 1, 0, 1, 2)

        self.model_detail = QLabel(MODEL_DETAILS[self.model_combo.currentText()])
        self.model_detail.setObjectName("secondaryText")
        self.model_detail.setWordWrap(True)
        self.model_combo.currentTextChanged.connect(
            lambda text: self.model_detail.setText(MODEL_DETAILS[text])
        )
        settings_grid.addWidget(self.model_detail, 2, 0, 1, 2)

        language_note = QLabel("当前仅支持英语音频")
        language_note.setObjectName("tertiaryText")
        settings_grid.addWidget(language_note, 3, 0, 1, 2)

        self.dialogue_check = QCheckBox("区分不同说话人并生成对话稿")
        self.dialogue_check.toggled.connect(self._toggle_speakers)
        settings_grid.addWidget(self.dialogue_check, 4, 0, 1, 2)

        speaker_row = QHBoxLayout()
        speaker_row.setContentsMargins(0, 0, 0, 0)
        speaker_label = QLabel("人数")
        self.auto_speakers = QCheckBox("自动判断")
        self.auto_speakers.setChecked(True)
        self.auto_speakers.toggled.connect(self._toggle_speaker_count)
        self.speaker_count = QSpinBox()
        self.speaker_count.setAccessibleName("说话人数")
        speaker_label.setBuddy(self.speaker_count)
        self.speaker_count.setRange(1, 20)
        self.speaker_count.setValue(2)
        self.speaker_count.setSuffix(" 人")
        self.speaker_count.setEnabled(False)
        speaker_row.addWidget(speaker_label)
        speaker_row.addWidget(self.auto_speakers)
        speaker_row.addWidget(self.speaker_count)
        speaker_row.addStretch()
        self.speaker_widget = QWidget()
        self.speaker_widget.setLayout(speaker_row)
        self.speaker_widget.setVisible(False)
        settings_grid.addWidget(self.speaker_widget, 5, 0, 1, 2)

        output_row = QHBoxLayout()
        output_row.setContentsMargins(0, 0, 0, 0)
        self.output_edit = QLineEdit(self)
        self.output_edit.setVisible(False)
        self.output_summary = QLabel()
        self.output_summary.setObjectName("outputSummary")
        self.output_summary.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        choose_output = PointerButton("更改…")
        choose_output.setObjectName("linkButton")
        choose_output.setFlat(True)
        choose_output.clicked.connect(self.choose_output_dir)
        output_row.addWidget(self.output_summary, 1)
        output_row.addWidget(choose_output)
        output_widget = QWidget()
        output_widget.setLayout(output_row)
        output_label = QLabel("保存位置")
        settings_grid.addWidget(output_label, 6, 0, 1, 2)
        settings_grid.addWidget(output_widget, 7, 0, 1, 2)
        settings_layout.addLayout(settings_grid)
        control_layout.addWidget(self.settings_box)
        control_layout.addStretch()

        self.start_button = PointerButton("开始转写")
        self.start_button.setDefault(True)
        self.start_button.setAutoDefault(True)
        self.start_button.setMinimumWidth(104)
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self.start_transcription)

        self.cancel_button = PointerButton("停止转写")
        self.cancel_button.setVisible(False)
        self.cancel_button.clicked.connect(self.cancel_transcription)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setVisible(False)
        control_layout.addWidget(self.progress)

        self.status_label = QLabel("准备转写")
        self.status_label.setObjectName("secondaryText")
        control_layout.addWidget(self.status_label)

        action_row = QHBoxLayout()
        action_row.addStretch()
        action_row.addWidget(self.cancel_button)
        action_row.addWidget(self.start_button)
        control_layout.addLayout(action_row)

        workspace_layout.addWidget(self.control_panel)

        self.detail_panel = QFrame()
        self.detail_panel.setObjectName("detailPanel")
        detail_layout = QVBoxLayout(self.detail_panel)
        detail_layout.setContentsMargins(28, 26, 28, 24)
        detail_layout.setSpacing(14)

        detail_header = QHBoxLayout()
        detail_heading_box = QVBoxLayout()
        self.detail_title = QLabel("准备转写")
        self.detail_title.setObjectName("workspaceHeading")
        self.detail_description = QLabel("确认左侧设置后即可开始，转写过程将在这里显示。")
        self.detail_description.setObjectName("secondaryText")
        self.detail_description.setWordWrap(True)
        detail_heading_box.addWidget(self.detail_title)
        detail_heading_box.addWidget(self.detail_description)
        detail_header.addLayout(detail_heading_box, 1)
        self.open_output_button = PointerButton("在 Finder 中显示")
        self.open_output_button.setObjectName("softButton")
        self.open_output_button.setVisible(False)
        self.open_output_button.clicked.connect(self.open_output_dir)
        detail_header.addWidget(self.open_output_button)
        detail_layout.addLayout(detail_header)

        self.detail_stack = QStackedWidget()
        detail_layout.addWidget(self.detail_stack, 1)

        ready_page = QWidget()
        ready_layout = QVBoxLayout(ready_page)
        ready_layout.addStretch()
        ready_icon = QLabel("✓")
        ready_icon.setObjectName("readyIcon")
        ready_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ready_icon.setFixedSize(58, 58)
        ready_copy = QLabel("素材已就绪")
        ready_copy.setObjectName("readyTitle")
        ready_copy.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ready_hint = QLabel("选择左侧识别精度、说话人和保存位置，然后开始转写。")
        ready_hint.setObjectName("secondaryText")
        ready_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ready_hint.setWordWrap(True)
        ready_layout.addWidget(ready_icon, 0, Qt.AlignmentFlag.AlignHCenter)
        ready_layout.addWidget(ready_copy)
        ready_layout.addWidget(ready_hint)
        ready_layout.addStretch()
        self.detail_stack.addWidget(ready_page)

        self.activity_page = QWidget()
        activity_layout = QVBoxLayout(self.activity_page)
        activity_layout.setContentsMargins(0, 4, 0, 0)
        activity_layout.setSpacing(14)
        stage_title = QLabel("处理进度")
        stage_title.setObjectName("sectionTitle")
        self.stage_timeline = QLabel()
        self.stage_timeline.setObjectName("stageTimeline")
        self.stage_timeline.setWordWrap(True)
        activity_layout.addWidget(stage_title)
        activity_layout.addWidget(self.stage_timeline)

        log_title = QLabel("处理记录")
        log_title.setObjectName("sectionTitle")
        activity_layout.addWidget(log_title)

        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setPlaceholderText("开始后将在这里显示处理状态…")
        activity_layout.addWidget(self.log_edit, 1)
        self.detail_stack.addWidget(self.activity_page)
        workspace_layout.addWidget(self.detail_panel, 1)
        self.page_stack.addWidget(self.workspace_page)

        # Compatibility alias for the previous details visibility helpers.
        self.log_box = self.activity_page
        self.details_button = PointerButton()
        self.details_button.setVisible(False)
        self._set_stage_state("ready")

        self.setStyleSheet(
            """
            QMainWindow { background: #fafaf9; }
            QLabel#heading { color: #1d1d1f; font-size: 25px; font-weight: 600; }
            QLabel#workspaceHeading { color: #1d1d1f; font-size: 22px; font-weight: 600; }
            QLabel#secondaryText { color: #7b7c82; font-size: 12px; }
            QLabel#tertiaryText { color: #96989d; font-size: 11px; }
            QLabel#errorText { color: #c62828; font-size: 12px; }
            QLabel#sectionTitle { color: #2d2e31; font-size: 14px; font-weight: 600; }
            QLabel#dropTitle { color: #1d1d1f; font-size: 17px; font-weight: 600; }
            QLabel#waveIcon, QLabel#selectedIcon {
                color: #2787e3; background: #e8f3fc; border-radius: 16px;
                font-size: 27px; font-weight: 500;
            }
            QLabel#selectedIcon { font-size: 22px; }
            QLabel#sourceName { color: #1d1d1f; font-size: 14px; font-weight: 600; }
            QLabel#readyIcon {
                color: #2787e3; background: #e8f3fc; border-radius: 20px;
                font-size: 27px; font-weight: 600;
            }
            QLabel#readyTitle { color: #2d2e31; font-size: 17px; font-weight: 600; }
            QLabel#stageTimeline {
                color: #3f444a; background: #f7f9fb; border-radius: 10px;
                padding: 13px 15px; font-size: 13px;
            }
            QLabel#outputSummary {
                color: #55575c; background: #f7f9fb; border-radius: 8px;
                padding: 7px 10px;
            }
            QFrame#controlPanel, QFrame#detailPanel {
                background: rgba(255,255,255,0.88); border: 1px solid #e6ebef;
                border-radius: 16px;
            }
            QFrame#sourceCard {
                background: #f7f9fb; border: 1px solid #e8edf1; border-radius: 10px;
            }
            QGroupBox {
                color: #3a3a3c; background: rgba(255,255,255,0.78);
                border: 1px solid #e6ebef; border-radius: 13px;
                margin-top: 8px; padding-top: 7px; font-weight: 600;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 13px; padding: 0 5px; }
            QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
                color: #1d1d1f; background: #fbfcfd; border: 1px solid #dce2e7;
                border-radius: 8px; padding: 6px 8px; selection-background-color: #2787e3;
            }
            QComboBox { padding-right: 36px; }
            QComboBox::drop-down {
                subcontrol-origin: padding; subcontrol-position: top right;
                width: 34px; border: none;
            }
            QLabel#comboArrow {
                color: #34363a; background: transparent;
                font-size: 18px; font-weight: 600;
            }
            QLineEdit:focus, QComboBox:focus, QSpinBox:focus { border: 1px solid #2787e3; }
            QSpinBox:disabled { color: #9a9da3; background: #f1f3f5; }
            QPushButton { color: #1d1d1f; }
            QPushButton#softButton {
                color: #176fbd; background: #f3f9fe; border: 1px solid #bddcf5;
                border-radius: 8px; padding: 7px 15px; font-weight: 500;
            }
            QPushButton#softButton:hover { background: #e8f4fd; }
            QPushButton#linkButton {
                color: #2787e3; background: transparent; border: none; padding: 5px 8px;
            }
            QPushButton#linkButton:hover { color: #176fbd; }
            QPushButton#dialogPrimaryButton {
                color: white; background: #2787e3; border: none;
                border-radius: 9px; padding: 8px 17px; font-weight: 600;
            }
            QPushButton#dialogPrimaryButton:hover { background: #1779d2; }
            QPushButton#dialogPrimaryButton:disabled {
                background: #b5cde2; color: #f5f8fa;
            }
            QPushButton#dialogSecondaryButton {
                color: #34363a; background: #ffffff; border: 1px solid #d8dde2;
                border-radius: 9px; padding: 8px 17px; font-weight: 500;
            }
            QPushButton#dialogSecondaryButton:hover { background: #f4f6f8; }
            QPushButton:default {
                color: white; background: #2787e3; border: none;
                border-radius: 9px; padding: 8px 17px; font-weight: 600;
            }
            QPushButton:default:hover { background: #1779d2; }
            QPushButton:default:disabled { background: #b5cde2; color: #f5f8fa; }
            QPushButton:flat { color: #2787e3; }
            QProgressBar { border: none; background: #dfe7ee; border-radius: 3px; height: 6px; }
            QProgressBar::chunk { background: #2787e3; border-radius: 3px; }
            QLabel#dialogTitle { color: #1d1d1f; font-size: 19px; font-weight: 600; }
            QLabel#dialogNote {
                color: #4a6578; background: #edf6fc; border-radius: 8px;
                padding: 9px; font-size: 12px;
            }
            """
        )

    @Slot(str)
    def set_source(self, source: str) -> None:
        self._reset_task_feedback()
        self.source_edit.setText(source)
        if is_url(source):
            parsed = urlparse(source)
            host = parsed.netloc.removeprefix("www.")
            identity = f"{host}{parsed.path}".rstrip("/") or "视频链接"
            self.drop_area.show_source(
                identity, "视频链接 · 需要联网下载", tooltip=source
            )
            self.workspace_source_name.setText(identity)
            self.workspace_source_name.setToolTip(source)
            self.workspace_source_detail.setText("视频链接 · 需要联网下载")
        else:
            path = Path(source).expanduser()
            try:
                size = path.stat().st_size
                size_text = (
                    f"{size / (1024 * 1024):.1f} MB"
                    if size >= 1024 * 1024
                    else f"{size / 1024:.0f} KB"
                )
            except OSError:
                size_text = "本地文件"
            kind = (
                "视频"
                if path.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm", ".avi"}
                else "音频"
            )
            self.drop_area.show_source(
                path.name, f"{kind}文件 · {size_text}", tooltip=str(path)
            )
            self.workspace_source_name.setText(path.name)
            self.workspace_source_name.setToolTip(str(path))
            self.workspace_source_detail.setText(f"{kind}文件 · {size_text}")
        self.page_stack.setCurrentWidget(self.workspace_page)
        self.start_button.setEnabled(True)

    @Slot()
    def _clear_source(self) -> None:
        self.source_edit.clear()
        self.drop_area.clear_source()
        self.start_button.setEnabled(False)
        self._reset_task_feedback()
        self.page_stack.setCurrentWidget(self.initial_page)

    def _reset_task_feedback(self) -> None:
        self.log_edit.clear()
        self.detail_stack.setCurrentIndex(0)
        self.detail_title.setText("准备转写")
        self.detail_description.setText("确认左侧设置后即可开始，转写过程将在这里显示。")
        self.status_label.setText("准备转写")
        self._set_stage_state("ready")
        self.last_output_dir = None
        self.open_output_button.setVisible(False)

    @Slot()
    def _show_link_dialog(self) -> None:
        dialog = LinkImportDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        url = dialog.url_edit.text().strip()
        self.set_source(url)

    @Slot()
    def choose_output_dir(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "选择结果保存位置", self.output_edit.text()
        )
        if directory:
            self.output_edit.setText(directory)
            self._update_output_summary(Path(directory))

    @Slot(bool)
    def _toggle_speakers(self, checked: bool) -> None:
        self.speaker_widget.setVisible(checked)

    @Slot(bool)
    def _toggle_speaker_count(self, automatic: bool) -> None:
        self.speaker_count.setEnabled(not automatic)

    @Slot()
    def _toggle_details(self) -> None:
        self.detail_stack.setCurrentIndex(1 - self.detail_stack.currentIndex())

    def _set_details_visible(self, visible: bool) -> None:
        self.detail_stack.setCurrentIndex(1 if visible else 0)

    def _set_stage_state(self, state: str) -> None:
        markers = {
            "ready": ("○", "○", "○"),
            "preparing": ("●", "○", "○"),
            "transcribing": ("✓", "●", "○"),
            "writing": ("✓", "✓", "●"),
            "complete": ("✓", "✓", "✓"),
        }
        preparing, transcribing, writing = markers.get(state, markers["ready"])
        self.stage_timeline.setText(
            f"{preparing}  准备素材\n\n"
            f"{transcribing}  识别语音\n\n"
            f"{writing}  生成结果"
        )

    @Slot(str)
    def _on_stage(self, stage: str) -> None:
        self.status_label.setText(stage)
        self.detail_title.setText(stage.rstrip("…"))
        if "准备" in stage or "下载" in stage:
            self._set_stage_state("preparing")
        elif "识别" in stage or "说话人" in stage:
            self._set_stage_state("transcribing")
        elif "写入" in stage or "生成" in stage:
            self._set_stage_state("writing")

    @Slot()
    def start_transcription(self) -> None:
        source = self.source_edit.text().strip()
        if not source:
            QMessageBox.information(self, "请选择文件", "请先选择音视频文件或粘贴视频网址。")
            return
        if not is_url(source) and not Path(source).expanduser().is_file():
            QMessageBox.warning(self, "文件不存在", "选择的文件不存在，请重新选择。")
            return

        output_dir = Path(self.output_edit.text()).expanduser().resolve()
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.critical(self, "无法创建目录", str(exc))
            return

        self.settings.setValue("output_dir", str(output_dir))
        self.log_edit.clear()
        if is_url(source):
            self.log_edit.appendPlainText("正在联网下载链接内容；转写将在本机完成。")
        else:
            self.log_edit.appendPlainText("准备开始，本次转写全部在本机完成。")
        self.start_button.setEnabled(False)
        self.start_button.setText("正在转写…")
        self.start_button.setVisible(False)
        self.cancel_button.setVisible(True)
        self.remove_source_button.setEnabled(False)
        self.settings_box.setEnabled(False)
        self.progress.setVisible(True)
        self.open_output_button.setVisible(False)
        self.status_label.setText("正在处理…")
        self.detail_title.setText("正在准备")
        self.detail_description.setText("请保持应用运行；所有语音识别均在本机完成。")
        self._set_stage_state("preparing")
        self._set_details_visible(True)

        speakers = None
        if self.dialogue_check.isChecked() and not self.auto_speakers.isChecked():
            speakers = self.speaker_count.value()

        self.thread = QThread(self)
        self.worker = TranscriptionWorker(
            source=source,
            model=MODEL_LABELS[self.model_combo.currentText()],
            language=DESKTOP_LANGUAGE,
            output_dir=output_dir,
            dialogue=self.dialogue_check.isChecked(),
            speakers=speakers,
        )
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.log.connect(self.log_edit.appendPlainText)
        self.worker.stage.connect(self._on_stage)
        self.worker.completed.connect(self._on_completed)
        self.worker.failed.connect(self._on_failed)
        self.worker.cancelled.connect(self._on_cancelled)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.thread.deleteLater)
        self.thread.finished.connect(self._on_thread_finished)
        self.thread.start()

    @Slot()
    def cancel_transcription(self) -> None:
        if not self.worker or not self.thread or not self.thread.isRunning():
            return
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText("正在停止…")
        self.status_label.setText("正在停止，请稍候…")
        self.worker.request_cancel()

    @Slot(list, str)
    def _on_completed(self, paths: list[str], output_dir: str) -> None:
        self.last_output_dir = Path(output_dir)
        self.log_edit.appendPlainText("\n转写完成：")
        for path in paths:
            self.log_edit.appendPlainText(f"• {path}")
        self.open_output_button.setVisible(True)
        self.status_label.setText("转写完成")
        self.detail_title.setText("转写完成")
        self.detail_description.setText(f"已生成 {len(paths)} 个结果文件，可以在 Finder 中查看。")
        self._set_stage_state("complete")
        QMessageBox.information(self, "转写完成", f"已生成 {len(paths)} 个结果文件。")

    @Slot(str)
    def _on_failed(self, message: str) -> None:
        self.log_edit.appendPlainText(f"\n处理失败：{message}")
        self.status_label.setText("转写失败")
        self.detail_title.setText("转写失败")
        self.detail_description.setText("请查看下方处理记录了解原因，然后调整素材或设置后重试。")
        QMessageBox.critical(self, "转写失败", message)

    @Slot()
    def _on_cancelled(self) -> None:
        self.log_edit.appendPlainText("\n转写已停止。")
        self.status_label.setText("已停止")
        self.detail_title.setText("转写已停止")
        self.detail_description.setText("本次任务已停止，可以调整设置后重新开始。")

    @Slot()
    def _on_thread_finished(self) -> None:
        self.progress.setVisible(False)
        self.remove_source_button.setEnabled(True)
        self.settings_box.setEnabled(True)
        self.start_button.setEnabled(bool(self.source_edit.text().strip()))
        self.start_button.setText("开始转写")
        self.start_button.setVisible(True)
        self.cancel_button.setVisible(False)
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("停止转写")
        self.thread = None
        self.worker = None
        if self._close_after_cancel:
            self._close_after_cancel = False
            self.close()

    @Slot()
    def open_output_dir(self) -> None:
        if self.last_output_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.last_output_dir)))

    def _restore_settings(self) -> None:
        default_output = Path(__file__).resolve().parent / "output"
        output_dir = Path(str(self.settings.value("output_dir", default_output)))
        self.output_edit.setText(str(output_dir))
        self._update_output_summary(output_dir)

    def _update_output_summary(self, output_dir: Path) -> None:
        resolved = output_dir.expanduser()
        try:
            relative = resolved.relative_to(Path.home())
            parts = relative.parts
            display = "~/" + str(relative)
            if len(parts) > 3:
                display = "…/" + "/".join(parts[-3:])
        except ValueError:
            display = str(resolved)
            if len(resolved.parts) > 4:
                display = "…/" + "/".join(resolved.parts[-3:])
        self.output_summary.setText(f"保存到 {display}")
        self.output_summary.setToolTip(str(resolved))

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self.thread and self.thread.isRunning():
            prompt = QMessageBox(self)
            prompt.setWindowTitle("停止转写并退出？")
            prompt.setText("当前转写仍在进行。停止后，本次尚未生成的结果不会保存。")
            stop_button = prompt.addButton(
                "停止并退出", QMessageBox.ButtonRole.DestructiveRole
            )
            wait_button = prompt.addButton(
                "继续等待", QMessageBox.ButtonRole.RejectRole
            )
            prompt.setDefaultButton(wait_button)
            prompt.exec()
            if prompt.clickedButton() is stop_button:
                self._close_after_cancel = True
                self.cancel_transcription()
            event.ignore()
            return
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("本地音视频转文字")
    app.setApplicationDisplayName("本地音视频转文字")
    window = MainWindow()
    if len(sys.argv) > 1:
        initial_source = sys.argv[1]
        if is_url(initial_source) or Path(initial_source).expanduser().is_file():
            window.set_source(initial_source)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
