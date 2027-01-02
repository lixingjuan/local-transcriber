#!/usr/bin/env python3
"""Desktop interface for the local audio/video transcriber."""

from __future__ import annotations

import contextlib
import ctypes
from bisect import bisect_left, bisect_right
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor, wait
from functools import lru_cache
import io
import json
import logging
import os
import shutil
import sqlite3
import sys
import threading
import traceback
from weakref import ref
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
from hashlib import sha256
from itertools import chain
from math import ceil, isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import TYPE_CHECKING, Callable
from urllib.parse import parse_qs, urlparse
from uuid import NAMESPACE_URL, uuid4, uuid5

# Qt must choose the macOS system WebKit backend before any PySide module is
# imported; otherwise Qt WebView may try the optional WebEngine backend.
if sys.platform == "darwin" and os.environ.get("QT_QPA_PLATFORM") != "offscreen":
    os.environ.setdefault("QT_WEBVIEW_PLUGIN", "native")

from PySide6.QtCore import (
    QEvent,
    QEasingCurve,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSettings,
    QSize,
    QStandardPaths,
    Qt,
    QThread,
    QThreadPool,
    QTimer,
    QUrl,
    QVariantAnimation,
    Signal,
    Slot,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDesktopServices,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QIcon,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QRadialGradient,
    QShortcut,
)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from desktop_notes import NotesWorkspace
from desktop_dictionary import DictionaryLookupWorkspace
from desktop_tree import (
    SIDEBAR_LAYOUT_MARGINS, SIDEBAR_LAYOUT_SPACING, TREE_ANIMATION_MS, SidebarSplitter,
    SidebarSplitterHandle, StickySectionList, TreeDisclosureButton, draw_disclosure_chevron,
    draw_tree_row_background,
)
from desktop_vocabulary import VocabularyWorkspace, WordDetailDialog
from history_store import HistoryStore, TranscriptionRecord
from listening_favorite_store import ListeningFavoriteStore
from listening_library import MEDIA_EXTENSIONS, cloud_package_dirs, cloud_tree
from vocabulary_context import VocabularyContext
from vocabulary_store import FavoriteSource, VocabularyStore
import cloud_marks
import listening_status
from transcript_marks import SelectableSubtitles, SubtitleDelegate, subtitle_excerpt, utf16_length
from mac_translation import CloudTranslationSync, MacTranslation, TranslationCache, supported as mac_translation_supported
from bbc_learning import (
    BBC_PROGRAMMES, SIX_MINUTE_ENGLISH, BBCProgramme, Episode, catalogue_programme, download_episode_audio,
    episode_date, episode_id, episode_key, fetch_catalog, is_bbc_url, resolve_episode,
)

from transcribe import (
    TranscriptChapter,
    build_dialogue,
    diarize,
    download_audio,
    extract_listening_audio,
    fetch_media_title,
    format_clock,
    is_url,
    load_whisper_model,
    transcribe,
    write_dialogue_outputs,
    write_outputs,
)

if TYPE_CHECKING:
    from faster_whisper import WhisperModel


MEDIA_FILTER = (
    "音视频文件 (*.mp3 *.m4a *.wav *.flac *.aac *.ogg *.mp4 *.mov *.mkv *.webm *.avi);;"
    "所有文件 (*)"
)
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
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
PLAYBACK_SPEEDS = {
    "0.5×": 0.5,
    "0.75×": 0.75,
    "1.0×": 1.0,
    "1.25×": 1.25,
    "1.5×": 1.5,
    "2.0×": 2.0,
}
SEGMENT_REPEAT_COUNTS: dict[str, int | None] = {
    "1 遍": 1,
    "2 遍": 2,
    "3 遍": 3,
    "5 遍": 5,
    "无限": None,
}
SEGMENT_REPEAT_TOLERANCE_MS = 120
MARK_LEAD_IN_MS = 200
MARK_TAIL_MS = 300
TRANSCRIPT_FOLLOW_DELAY_MS = 5_000
APP_DISPLAY_NAME = "声迹"
INTERNAL_APP_NAME = "本地音视频转文字"
DESKTOP_LANGUAGE = "en"
LIBRARY_DIR = Path(__file__).resolve().parent / "output"
RECORDINGS_DIR = LIBRARY_DIR / "转写资料"
CLOUD_ROOT = Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/声迹"
CLOUD_RECORDINGS_DIR = CLOUD_ROOT / "转写资料"
SIDEBAR_ANIMATION_MS = TREE_ANIMATION_MS


def is_cloud_record_file(path: Path) -> bool:
    parent = path.parent.resolve()
    return parent.is_relative_to(CLOUD_RECORDINGS_DIR.resolve()) or parent.parent == CLOUD_ROOT.resolve()


def relocated_cloud_record_file(path: Path) -> Path:
    """Resolve an indexed file after its iCloud package moves in Finder."""
    if not path.is_file() and is_cloud_record_file(path):
        matches = [folder / path.name for folder in cloud_package_dirs(CLOUD_ROOT, CLOUD_RECORDINGS_DIR, path.parent.name)
                   if (folder / path.name).is_file()]
        if len(matches) == 1:
            return matches[0]
    return path


def programme_details(metadata: dict[str, object]) -> tuple[str, str]:
    episode = metadata.get("bbc_episode")
    if isinstance(episode, dict):
        published = episode_date(str(episode.get("id", "")))
        return str(episode.get("programme") or SIX_MINUTE_ENGLISH.slug), published.isoformat() if published else ""
    for key in ("published_date", "published_at"):
        value = metadata.get(key)
        if isinstance(value, str):
            try:
                return "", datetime.fromisoformat(value).date().isoformat()
            except ValueError:
                continue
    return "", ""


@dataclass(frozen=True)
class ListeningTranscript:
    metadata: dict
    segment_count: int
    duration: float
    segments_digest: bytes
    has_word_timings: bool | None


def valid_word_timings(words: object, text: str, segment_end: float) -> list[dict]:
    if not isinstance(words, list) or not words:
        return []
    length = utf16_length(text)
    return [
        word for word in words
        if isinstance(word, dict)
        and type(word.get("offset")) is int and type(word.get("length")) is int
        and 0 <= word["offset"] < word["offset"] + word["length"] <= length
        and type(word.get("start")) in (int, float)
        and type(word.get("end")) in (int, float)
        and 0 <= word["start"] <= min(word["end"], segment_end) and isfinite(word["end"])
    ]


def word_playback_start(segment: dict, start: int, end: int) -> int | None:
    word = min(
        (word for word in segment.get("words", ())
         if word["offset"] < end and start < word["offset"] + word["length"]),
        key=lambda word: word["offset"],
        default=None,
    )
    if word is None:
        return None
    gap = subtitle_excerpt(str(segment["text"]), start, max(start, word["offset"]))
    if any(character.isalnum() for character in gap):
        return None
    return round(max(float(segment["start"]), word["start"]) * 1000)


def marked_audio_range(part: dict, segment: dict, *, whole_sentence: bool = False) -> tuple[int, int] | None:
    source = str(segment.get("text" if part["type"] == "original" else "translation", "")).strip()
    start = part["start"]
    end = start + utf16_length(part["text"])
    if subtitle_excerpt(source, start, end) != part["text"]:
        return None
    audio_start, audio_end = float(segment["start"]), float(segment["end"])
    if not whole_sentence and (start != 0 or end != utf16_length(source)):
        if part["type"] != "original":
            return None
        words = sorted(segment.get("words", ()), key=lambda word: word["offset"])
        covered = start
        times = []
        for word in words:
            left, right = word["offset"], word["offset"] + word["length"]
            if left >= end or right <= start:
                continue
            # Word timestamps cannot isolate a selection that cuts through a word.
            outside = subtitle_excerpt(source, left, max(left, start))
            outside += subtitle_excerpt(source, min(right, end), right)
            gap = subtitle_excerpt(source, covered, max(covered, left))
            if any(character.isalnum() for character in outside + gap):
                return None
            if min(audio_end, word["end"]) <= max(audio_start, word["start"]):
                return None
            times.append(word)
            covered = max(covered, right)
        if not times or any(character.isalnum() for character in subtitle_excerpt(source, covered, max(covered, end))):
            return None
        audio_start = max(audio_start, min(word["start"] for word in times))
        audio_end = min(audio_end, max(word["end"] for word in times))
    bounds = round(audio_start * 1000), round(audio_end * 1000)
    return bounds if 0 <= bounds[0] < bounds[1] else None


@dataclass
class MarkPlaybackEntry:
    mark: list[dict]
    spans: list[tuple[int, int]]
    lead_in: int
    tail: int


@dataclass
class MarkPlayback:
    entries: list[MarkPlaybackEntry]
    count: int
    index: int = 0
    span: int = 0
    iteration: int = 1

    @property
    def current(self) -> MarkPlaybackEntry:
        return self.entries[self.index]

    @property
    def bounds(self) -> tuple[int, int]:
        return self.current.spans[self.span]

    def advance(self) -> bool:
        self.span += 1
        if self.span == len(self.current.spans):
            self.span = 0
            self.iteration += 1
            if self.iteration > self.count:
                self.iteration = 1
                self.index += 1
        return self.index < len(self.entries)


@lru_cache(maxsize=512)
def listening_transcript(path: Path, modified_ns: int, size: int) -> ListeningTranscript | None:
    # The file stat in the cache key invalidates the summary when iCloud updates a transcript.
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    segments = payload.get("segments") if isinstance(payload, dict) else payload
    if not isinstance(segments, list) or not segments:
        return None
    metadata = payload.get("metadata") if isinstance(payload, dict) else None
    duration = max((item["end"] for item in segments
                    if isinstance(item, dict) and isinstance(item.get("end"), (int, float))), default=0.0)
    try:
        has_word_timings = any(
            valid_word_timings(item["words"], str(item.get("text", "")).strip(), float(item["end"]))
            for item in segments
            if isinstance(item, dict) and isinstance(item.get("words"), list) and item["words"]
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        has_word_timings = None
    digest = sha256(json.dumps(segments, sort_keys=True).encode()).digest()
    return ListeningTranscript(
        metadata if isinstance(metadata, dict) else {}, len(segments), duration, digest, has_word_timings,
    )


def listening_identity(result: Path) -> tuple[bytes, str] | None:
    if result.name.endswith(".dialogue.json"):
        result = result.with_name(result.name.removesuffix(".dialogue.json") + ".json")
    try:
        info = result.stat()
        transcript = listening_transcript(result, info.st_mtime_ns, info.st_size)
    except OSError:
        return None
    if transcript is None:
        return None
    return transcript.segments_digest, str(transcript.metadata.get("transcript_revision") or "")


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


class SplitBackground(QWidget):
    """Paint the sidebar, workspace, and their dividers in window coordinates."""

    def __init__(self) -> None:
        super().__init__()
        self._rail_width = 0
        self._rail_top = 0
        self._workspace_start: int | None = None
        self._task_divider: int | None = None

    def set_columns(
        self, rail_width: int, rail_top: int, workspace_start: int | None,
        task_divider: int | None,
    ) -> None:
        columns = (rail_width, rail_top, workspace_start, task_divider)
        if columns == (self._rail_width, self._rail_top, self._workspace_start, self._task_divider):
            return
        self._rail_width, self._rail_top, self._workspace_start, self._task_divider = columns
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#fbfbfb"))
        start = self._workspace_start
        if start is not None and start < self.width():
            painter.fillRect(self.rect().adjusted(start, 0, 0, 0), Qt.GlobalColor.white)
        if self._task_divider is not None:
            painter.fillRect(self.rect().adjusted(self._task_divider, 0, 0, 0), QColor("#fbfbfb"))
        for divider in (start, self._task_divider):
            if divider is not None and self._rail_width < divider < self.width():
                painter.fillRect(divider, 0, 1, self.height(), QColor("#e6e6e6"))
        if self._rail_width:
            painter.fillRect(self._rail_width - 1, self._rail_top, 1,
                             self.height() - self._rail_top, QColor("#eaeaea"))


@lru_cache(maxsize=1)
def _mac_objc_runtime() -> ctypes.CDLL:
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    pointer = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = pointer
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.objc_getClass.restype = pointer
    return objc


def _mac_native_window(widget: QWidget) -> int | None:
    objc = _mac_objc_runtime()
    pointer = ctypes.c_void_p
    send = ctypes.CFUNCTYPE(pointer, pointer, pointer)(("objc_msgSend", objc))
    # Qt exposes the Cocoa content NSView as the widget's window ID.
    return send(int(widget.winId()), objc.sel_registerName(b"window"))


def mac_title_bar_double_click_action() -> str:
    objc = _mac_objc_runtime()
    pointer = ctypes.c_void_p
    register = objc.sel_registerName
    get_class = objc.objc_getClass

    send = ctypes.CFUNCTYPE(pointer, pointer, pointer)(("objc_msgSend", objc))
    make_string = ctypes.CFUNCTYPE(pointer, pointer, pointer, ctypes.c_char_p)(("objc_msgSend", objc))
    get_string = ctypes.CFUNCTYPE(pointer, pointer, pointer, pointer)(("objc_msgSend", objc))
    as_utf8 = ctypes.CFUNCTYPE(ctypes.c_char_p, pointer, pointer)(("objc_msgSend", objc))
    defaults = send(get_class(b"NSUserDefaults"), register(b"standardUserDefaults"))
    key = make_string(get_class(b"NSString"), register(b"stringWithUTF8String:"), b"AppleActionOnDoubleClick")
    value = get_string(defaults, register(b"stringForKey:"), key)
    return (as_utf8(value, register(b"UTF8String")) or b"Zoom").decode("utf-8")


class _MacWindowFrame(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double),
                ("width", ctypes.c_double), ("height", ctypes.c_double)]


def _set_mac_window_frame(widget: QWidget, target: QRect) -> None:
    native_window = _mac_native_window(widget)
    if not native_window:
        widget.setGeometry(target)
        return

    # AppKit measures Y from the bottom of the primary screen; Qt from the top.
    primary_bottom = QApplication.primaryScreen().geometry().bottom() + 1
    frame = _MacWindowFrame(target.x(), primary_bottom - target.bottom() - 1,
                            target.width(), target.height())
    objc = _mac_objc_runtime()
    pointer = ctypes.c_void_p
    register = objc.sel_registerName
    send = ctypes.CFUNCTYPE(pointer, pointer, pointer)(("objc_msgSend", objc))
    get_flag = ctypes.CFUNCTYPE(ctypes.c_bool, pointer, pointer)(("objc_msgSend", objc))
    workspace = send(objc.objc_getClass(b"NSWorkspace"), register(b"sharedWorkspace"))
    reduce_motion = get_flag(workspace, register(b"accessibilityDisplayShouldReduceMotion"))
    set_frame = ctypes.CFUNCTYPE(None, pointer, pointer, _MacWindowFrame,
                                 ctypes.c_bool, ctypes.c_bool)(("objc_msgSend", objc))
    set_frame(native_window, register(b"setFrame:display:animate:"), frame, True, not reduce_motion)


class MacTitleBar(QWidget):
    """Navigation over the native window frame, with its own draggable space."""

    def __init__(self) -> None:
        super().__init__()
        self._drag_origin = None
        self._double_click_pending = False
        self._fill_geometry: tuple[QRect, QRect] | None = None

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.globalPosition()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self._drag_origin is not None and event.buttons() & Qt.MouseButton.LeftButton:
            distance = (event.globalPosition() - self._drag_origin).manhattanLength()
            if distance >= QApplication.startDragDistance():
                self._drag_origin = None
                self.window().windowHandle().startSystemMove()
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        self._drag_origin = None
        if self._double_click_pending:
            self._double_click_pending = False
            self._run_double_click_action()
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if event.button() != Qt.MouseButton.LeftButton or self.window().isFullScreen():
            super().mouseDoubleClickEvent(event)
            return

        self._drag_origin = None
        self._double_click_pending = True
        event.accept()

    def _run_double_click_action(self) -> None:
        window = self.window()
        action = mac_title_bar_double_click_action()
        if action == "Minimize":
            window.showMinimized()
        elif action in {"Maximize", "Fill"}:
            self._toggle_fill()
        elif action == "Zoom":
            if window.isMaximized():
                window.showNormal()
            else:
                window.showMaximized()

    def _toggle_fill(self) -> None:
        window = self.window()
        current = window.geometry()
        if self._fill_geometry is not None:
            previous, filled = self._fill_geometry
            if current == filled:
                self._fill_geometry = None
                _set_mac_window_frame(window, previous)
                return

        # A fill uses the screen work area directly. Cocoa's zoom state can
        # differ from the actual bounds, especially around the Dock.
        available = window.screen().availableGeometry()
        self._fill_geometry = (current, available)
        _set_mac_window_frame(window, available)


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

    def __init__(self, *, arrow_width: int = 36) -> None:
        super().__init__()
        self.arrow_width = arrow_width
        self.arrow_label = QLabel("⌄", self)
        self.arrow_label.setObjectName("comboArrow")
        self.arrow_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.arrow_label.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(event)
        self.arrow_label.setGeometry(
            self.width() - self.arrow_width, 0, self.arrow_width - 4, self.height()
        )
        self.arrow_label.raise_()


class PlayerOptionComboBox(QComboBox):
    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("playerOption")
        view = QListView()
        view.setTextElideMode(Qt.TextElideMode.ElideNone)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setView(view)
        self.setItemDelegate(QStyledItemDelegate(view))

    def showPopup(self) -> None:
        view = self.view()
        width = view.sizeHintForColumn(self.modelColumn()) + 2 * view.frameWidth()
        view.setMinimumWidth(max(self.width(), width))
        super().showPopup()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        arrow = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxArrow, self,
        )
        center = QRectF(arrow).center()
        chevron = QPainterPath(center + QPointF(-2.75, -1.25))
        chevron.lineTo(center + QPointF(0, 1.5))
        chevron.lineTo(center + QPointF(2.75, -1.25))
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(
                QColor("#536476"), 1.25, Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin,
            ))
            painter.drawPath(chevron)


class PlayerPanel(QFrame):
    def __init__(
        self, context: QHBoxLayout, timeline: QHBoxLayout, transport: QHBoxLayout, options: QHBoxLayout,
        divider: QWidget,
    ) -> None:
        super().__init__()
        self.setObjectName("playerPanel")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 6, 12, 6)
        layout.setSpacing(4)
        layout.addLayout(context)

        self._controls = QGridLayout()
        self._controls.setHorizontalSpacing(12)
        self._controls.setVerticalSpacing(2)
        self._controls.setColumnStretch(0, 1)
        self._transport = transport
        self._timeline = timeline
        self._options = options
        self._stacked: bool | None = None
        layout.addLayout(self._controls)

        # Fill the workspace half of the splitter's drag area up to its center line.
        extension = QVBoxLayout(divider)
        extension.setContentsMargins(divider.sizeHint().width() // 2 + 1, 0, 0, 0)
        extension.setSpacing(0)
        extension.addStretch()
        self._edge = QFrame(divider)
        self._edge.setObjectName("playerPanelEdge")
        self._edge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        extension.addWidget(self._edge)
        self._arrange_controls()

    def event(self, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            self._arrange_controls()
        if event.type() == QEvent.Type.Resize:
            self._edge.setFixedHeight(self.height())
        return super().event(event)

    def _arrange_controls(self) -> None:
        groups = (self._timeline, self._transport, self._options)
        timeline_width, transport_width, options_width = (group.minimumSize().width() for group in groups)
        spacing = self._controls.horizontalSpacing()
        required_width = timeline_width + transport_width + options_width + 2 * spacing
        margins = self.layout().contentsMargins()
        # Allow the splitter to shrink the player to its two-row layout.
        self.setMinimumWidth(max(timeline_width, transport_width + options_width + spacing)
                             + margins.left() + margins.right())
        stacked = self.contentsRect().width() - margins.left() - margins.right() < required_width
        if stacked == self._stacked:
            return
        self._stacked = stacked
        for group in groups:
            self._controls.removeItem(group)
        if stacked:
            self._controls.addLayout(self._timeline, 0, 0, 1, 3)
            self._controls.addLayout(self._transport, 1, 0, 1, 2, Qt.AlignmentFlag.AlignRight)
            self._controls.addLayout(self._options, 1, 2)
        else:
            for column, group in enumerate(groups):
                self._controls.addLayout(group, 0, column)


class WrappingActions(QLayout):
    """Lay out visible buttons in order, wrapping only when they do not fit."""

    def __init__(self) -> None:
        super().__init__()
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(8)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < self.count() else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < self.count() else None

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), place=False)

    def minimumSize(self) -> QSize:
        size = QSize(0, 0)
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        return size

    def sizeHint(self) -> QSize:
        widths = [item.sizeHint().width() for item in self._items if not item.isEmpty()]
        width = sum(widths) + self.spacing() * max(0, len(widths) - 1)
        return QSize(width, self.heightForWidth(width))

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, place=True)

    def _arrange(self, rect: QRect, *, place: bool) -> int:
        x, y = rect.x(), rect.y()
        row_height = 0
        for item in self._items:
            if item.isEmpty():
                continue
            size = item.sizeHint()
            if x > rect.x() and x + size.width() > rect.x() + rect.width():
                x = rect.x()
                y += row_height + self.spacing()
                row_height = 0
            if place:
                item.setGeometry(QRect(x, y, size.width(), size.height()))
            x += size.width() + self.spacing()
            row_height = max(row_height, size.height())
        return y - rect.y() + row_height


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


class ElidedLabel(QLabel):
    """Single-line label that elides and restores text as its width changes."""

    def __init__(
        self, text: str = "", parent: QWidget | None = None
    ) -> None:
        super().__init__("", parent)
        self._full_text = ""
        self.setMinimumWidth(0)
        self.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full_text = text
        self.setToolTip(text)
        self._sync_text()

    def fullText(self) -> str:
        return self._full_text

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(event)
        self._sync_text()

    def _sync_text(self) -> None:
        width = max(0, self.contentsRect().width())
        visible = self.fontMetrics().elidedText(
            self._full_text,
            Qt.TextElideMode.ElideRight,
            width,
        )
        super().setText(visible)


class ReaderTitleButton(PointerButton):
    """Keep the record title and its menu together as the reader narrows."""

    _icon_spacing = 8

    def fullText(self) -> str:
        return self.text()

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(text)

    def minimumSizeHint(self) -> QSize:
        return QSize(38, self.sizeHint().height())

    def sizeHint(self) -> QSize:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        width = option.fontMetrics.horizontalAdvance(option.text) + self._icon_spacing + option.iconSize.width()
        return self.style().sizeFromContents(
            QStyle.ContentsType.CT_PushButton, option,
            QSize(width, max(option.fontMetrics.height(), option.iconSize.height())), self,
        )

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        option = QStyleOptionButton()
        self.initStyleOption(option)
        style = self.style()
        contents = style.subElementRect(QStyle.SubElement.SE_PushButtonContents, option, self)
        icon_width = option.iconSize.width()
        label = option.fontMetrics.elidedText(
            option.text, Qt.TextElideMode.ElideRight,
            max(0, contents.width() - icon_width - self._icon_spacing),
        )
        label_width = option.fontMetrics.horizontalAdvance(label)
        spacing = self._icon_spacing if label else 0
        x = contents.x() + (contents.width() - label_width - spacing - icon_width) // 2
        label_rect = QRect(x, contents.y(), label_width, contents.height())
        icon_rect = QRect(x + label_width + spacing,
                          contents.y() + (contents.height() - option.iconSize.height()) // 2,
                          icon_width, option.iconSize.height())

        option.text = ""
        option.icon = QIcon()
        painter = QPainter(self)
        style.drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self)
        painter.setPen(option.palette.color(QPalette.ColorRole.ButtonText))
        painter.drawText(label_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
        self.icon().paint(painter, icon_rect)


class LinkMetadataWorker(QObject):
    resolved = Signal(str, str)
    failed = Signal(str)
    finished = Signal(str)

    def __init__(self, url: str) -> None:
        super().__init__()
        self.url = url

    def run(self) -> None:
        try:
            self.resolved.emit(self.url, fetch_media_title(self.url))
        except Exception:
            self.failed.emit(self.url)
        finally:
            self.finished.emit(self.url)


PreparedBBCAudio = tuple[Episode, Path, list[str]]


class BBCDownloadError(RuntimeError):
    """An expected download failure with details for the task log."""


def _prepare_bbc_audio(source: str, episode: Episode | None, cancelled: Callable[[], bool]) -> PreparedBBCAudio:
    if cancelled():
        raise RuntimeError("操作已取消。")
    notes: list[str] = []
    try:
        resolved = resolve_episode(source, episode, report=notes.append)
        if cancelled():
            raise RuntimeError("操作已取消。")
        path = download_episode_audio(resolved, Path("downloads") / resolved.folder, cancelled)
        return resolved, path.resolve(), notes
    except (OSError, RuntimeError, ValueError) as exc:
        if cancelled():
            raise
        message = str(exc)
        if notes:
            message += f"\n{'；'.join(notes)}"
        raise BBCDownloadError(message) from exc


@dataclass(frozen=True)
class Retranscription:
    record_id: str
    result: Path
    previous_result: Path
    metadata: dict[str, object]
    cloud_result: Path | None = None


def replace_transcript_files(
    task: Retranscription, generated: list[Path], media: Path, begin_install: Callable[[], None],
) -> list[Path]:
    """Install all exports after generation, with rollback on a write failure."""
    result = task.result
    destinations = {result.parent / path.name: path for path in generated}
    changes: dict[Path, Path | None] = dict(destinations)
    for suffix in (".dialogue.json", ".dialogue.txt", ".dialogue.md"):
        stale = result.with_name(result.stem + suffix)
        if stale not in changes and stale.is_file():
            changes[stale] = None

    cloud_result = task.cloud_result
    if cloud_result:
        with TemporaryDirectory(prefix=".retranscribe-cloud-", dir=result.parent) as directory:
            pending = Path(directory) / "transcript.json"
            payload = json.loads(destinations[result].read_text(encoding="utf-8"))
            old_payload = json.loads(cloud_result.read_text(encoding="utf-8"))
            old_metadata = old_payload.get("metadata") or {}
            payload["metadata"]["source"] = old_metadata.get("source") or media.name
            pending.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            changes[cloud_result] = pending
            install_record_files(result, changes, begin_install)
    else:
        install_record_files(result, changes, begin_install)
    return list(destinations)


def install_record_files(
    result: Path, changes: dict[Path, Path | None], begin_install: Callable[[], None],
) -> None:
    """Publish a record's files together, restoring any previous files on failure."""
    with contextlib.ExitStack() as stack:
        directories = {}
        operations = []
        for target, source in changes.items():
            if target.parent not in directories:
                directories[target.parent] = Path(stack.enter_context(
                    TemporaryDirectory(prefix=".install-record-", dir=target.parent)
                ))
            staging = directories[target.parent]
            backup = None
            if target.is_file():
                backup = staging / ("previous-" + target.name)
                shutil.copy2(target, backup)
            pending = staging / ("new-" + target.name) if source is not None else None
            if pending is not None:
                shutil.copy2(source, pending)
            operations.append((target, pending, backup))

        begin_install()
        installed = []
        try:
            # Publish the primary JSON last so readers see the new revision after its exports.
            for target, pending, backup in sorted(operations, key=lambda item: item[0] == result):
                if pending is None:
                    target.unlink()
                else:
                    pending.replace(target)
                installed.append((target, backup))
        except OSError:
            for target, backup in reversed(installed):
                if backup is None:
                    target.unlink(missing_ok=True)
                else:
                    backup.replace(target)
            raise


class TranscriptionWorker(QObject):
    log = Signal(str)
    stage = Signal(str)
    completed = Signal(list, str, str, list)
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
        output_name: str | None = None,
        bbc_episode: Episode | None = None,
        bbc_download: Future[PreparedBBCAudio] | None = None,
        model_loader: Callable[[str], WhisperModel] | None = None,
        retranscription: Retranscription | None = None,
        *,
        keep_audio_only: bool = False,
    ) -> None:
        super().__init__()
        self.source = source
        self.model = model
        self.language = language
        self.output_dir = output_dir
        self.dialogue = dialogue
        self.speakers = speakers
        self.output_name = output_name
        self.bbc_episode = bbc_episode
        self.bbc_download = bbc_download
        self.model_loader = model_loader
        self.retranscription = retranscription
        self.keep_audio_only = keep_audio_only
        self._cancel_event = threading.Event()
        self._installing = False

    def request_cancel(self) -> None:
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def _ensure_active(self) -> None:
        if self.is_cancelled():
            raise RuntimeError("操作已取消。")

    def _begin_retranscription_install(self) -> None:
        self._ensure_active()
        self._installing = True
        self.stage.emit("正在替换旧稿…")

    @Slot()
    def run(self) -> None:
        writer = SignalWriter(self.log)
        try:
            with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer), contextlib.ExitStack() as staging:
                self.stage.emit("正在准备素材…")
                media_path = self._resolve_media()
                self._ensure_active()
                output_stem = self.output_name or _clean_default_output_name(media_path.stem) or "转写"
                result_dir = self.output_dir / output_stem
                task = self.retranscription
                audio_target = None
                if self.keep_audio_only and task is None:
                    self.stage.emit("正在准备听读音频…")
                    self.output_dir.mkdir(parents=True, exist_ok=True)
                    audio_staging = Path(staging.enter_context(
                        TemporaryDirectory(prefix=".listening-audio-", dir=self.output_dir)
                    ))
                    audio_target = result_dir / f"{output_stem}.m4a"
                    staged_audio = audio_staging / audio_target.name
                    extract_listening_audio(media_path, staged_audio, self.is_cancelled)
                    media_path = staged_audio
                    self._ensure_active()
                self.stage.emit("正在识别语音…")
                segments, words, metadata = transcribe(
                    media_path=media_path,
                    model_name=self.model,
                    language=self.language,
                    task="transcribe",
                    cancel_check=self.is_cancelled,
                    model_loader=self.model_loader,
                )
                self._ensure_active()
                if not segments:
                    raise RuntimeError("没有识别到语音内容。")

                self.stage.emit("正在写入结果…")
                if self.bbc_episode is not None:
                    output_stem = "transcript"
                    result_dir = self.output_dir / self.bbc_episode.folder
                    metadata["bbc_episode"] = self.bbc_episode.metadata()
                write_dir = result_dir
                if audio_target is not None:
                    write_dir = audio_staging
                    metadata["source"] = str(audio_target.resolve())
                if task is not None:
                    result_dir = task.result.parent
                    output_stem = task.result.stem
                    write_dir = Path(staging.enter_context(
                        TemporaryDirectory(prefix=".retranscribe-", dir=result_dir)
                    ))
                    metadata = task.metadata | metadata | {"transcript_revision": uuid4().hex}
                paths = write_outputs(
                    segments=segments,
                    metadata=metadata,
                    output_dir=write_dir,
                    stem=output_stem,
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
                            turns, write_dir, output_stem
                        )
                    )
                writer.flush()
                self._ensure_active()
                if task is not None:
                    paths = replace_transcript_files(task, paths, media_path, self._begin_retranscription_install)
                elif audio_target is not None:
                    result_dir.mkdir(parents=True, exist_ok=True)
                    changes = {result_dir / path.name: path for path in paths}
                    result = result_dir / f"{output_stem}.json"
                    install_record_files(result, changes | {audio_target: media_path}, self._ensure_active)
                    paths = list(changes)
                    media_path = audio_target
                transcript_items = []
                for segment in segments:
                    item = {"start": segment.start, "end": segment.end, "text": segment.text}
                    if segment.words:
                        item["words"] = [asdict(word) for word in segment.words]
                    transcript_items.append(item)
                self.completed.emit(
                    [str(path) for path in paths],
                    str(result_dir),
                    str(media_path),
                    transcript_items,
                )
        except Exception as exc:  # Keep third-party model errors visible in the UI.
            writer.flush()
            if self.is_cancelled() and not self._installing:
                self.cancelled.emit()
            else:
                if not isinstance(exc, BBCDownloadError):
                    self.log.emit(traceback.format_exc())
                self.failed.emit(str(exc))
        finally:
            self.finished.emit()

    def _resolve_media(self) -> Path:
        if episode_id(self.source):
            self.stage.emit("正在下载 BBC 音频…")
            if self.bbc_download is None:
                self.bbc_episode, path, notes = _prepare_bbc_audio(self.source, self.bbc_episode, self.is_cancelled)
            else:
                while not self.bbc_download.done():
                    self._ensure_active()
                    wait((self.bbc_download,), timeout=0.1)
                self._ensure_active()
                self.bbc_episode, path, notes = self.bbc_download.result()
            for note in notes:
                self.log.emit(f"• {note}")
            return path
        if is_url(self.source):
            self.stage.emit("正在下载链接内容…")
            return download_audio(
                self.source, Path("downloads"), cancel_check=self.is_cancelled
            ).resolve()
        path = Path(self.source).expanduser().resolve()
        if not path.is_file():
            raise RuntimeError(f"找不到文件：{path}")
        return path


def _clean_default_output_name(value: str) -> str:
    cleaned = "".join(
        "_" if char in "/\\:" or ord(char) < 32 else char
        for char in value.strip()
    )
    if Path(cleaned).suffix.lower() in {".txt", ".srt", ".vtt", ".json", ".md"}:
        cleaned = str(Path(cleaned).with_suffix(""))
    return cleaned.strip(" .")


class DropArea(QFrame):
    file_selected = Signal(str)
    link_requested = Signal()
    source_cleared = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setAcceptDrops(True)
        self.setFixedHeight(244)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._drag_active = False
        self._hover_active = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 22, 28, 22)
        self.stack = QStackedWidget()
        layout.addWidget(self.stack)

        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.setSpacing(7)
        title = QLabel("添加音频或视频")
        title.setObjectName("dropTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        drop_hint = QLabel("拖放文件到这里，或从本地选择")
        drop_hint.setObjectName("secondaryText")
        drop_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        formats = QLabel("支持 MP3、M4A、WAV、FLAC、MP4、MOV、WebM 等")
        formats.setObjectName("tertiaryText")
        formats.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.choose_file_button = PointerButton("选择本地文件")
        self.choose_file_button.setObjectName("homePrimaryButton")
        self.choose_file_button.setMinimumHeight(40)
        self.choose_file_button.setMinimumWidth(132)
        self.choose_file_button.clicked.connect(self.choose_file)
        link_button = PointerButton("粘贴视频链接")
        link_button.setObjectName("homeSecondaryButton")
        link_button.setMinimumHeight(40)
        link_button.clicked.connect(self.link_requested.emit)
        action_row = QHBoxLayout()
        action_row.setContentsMargins(0, 0, 0, 0)
        action_row.setSpacing(10)
        action_row.addStretch()
        action_row.addWidget(self.choose_file_button)
        action_row.addWidget(link_button)
        action_row.addStretch()
        privacy_note = QLabel("识别语言：英语   ·   文件仅在本机处理")
        privacy_note.setObjectName("privacyNote")
        privacy_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(title)
        empty_layout.addWidget(drop_hint)
        empty_layout.addWidget(formats)
        empty_layout.addSpacing(3)
        empty_layout.addLayout(action_row)
        empty_layout.addWidget(
            privacy_note, alignment=Qt.AlignmentFlag.AlignHCenter
        )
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
        self._set_hover_active(False)
        self.source_name.setText(name)
        self.source_name.setToolTip(tooltip or name)
        self.source_detail.setText(detail)
        self.stack.setCurrentIndex(1)

    def clear_source(self) -> None:
        self.stack.setCurrentIndex(0)

    def _set_hover_active(self, active: bool) -> None:
        active = active and self.stack.currentIndex() == 0
        if self._hover_active == active:
            return
        self._hover_active = active
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if active
            else Qt.CursorShape.ArrowCursor
        )
        self.update()

    def enterEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._set_hover_active(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._set_hover_active(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self.stack.currentIndex() == 0
        ):
            self.choose_file()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        if self._drag_active:
            border = QColor("#2787e3")
        elif self._hover_active:
            border = QColor("#9bcaf0")
        else:
            border = QColor("#dfe6ec")
        background = (
            QColor(248, 252, 255, 246)
            if self._hover_active or self._drag_active
            else QColor(255, 255, 255, 238)
        )
        painter.setBrush(background)
        pen = QPen(border, 2 if self._drag_active else 1)
        if not self._drag_active:
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setDashPattern([5, 4])
        painter.setPen(pen)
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
            self._set_hover_active(False)
            self.update()
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self._drag_active = False
        self._set_hover_active(self.underMouse())
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        self._drag_active = False
        self._set_hover_active(False)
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


class BbcCatalogDialog(QDialog):
    catalog_ready = Signal(object)
    catalog_failed = Signal(str)

    def __init__(self, parent, is_imported, programme: BBCProgramme = SIX_MINUTE_ENGLISH) -> None:
        super().__init__(parent)
        self.programme = programme
        self.setWindowTitle(f"BBC · {programme.title}")
        self.setMinimumSize(520, 420)
        self.is_imported = is_imported
        self.loading = False
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.list = QListWidget()
        self.list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        selection_hint = QLabel("按住 ⌘ 点选多期，或按住 Shift 连选。")
        selection_hint.setObjectName("secondaryText")
        self.refresh_button = PointerButton("刷新列表")
        self.refresh_button.setObjectName("dialogSecondaryButton")
        self.refresh_button.clicked.connect(self.refresh)
        self.open_button = PointerButton("选择此集")
        self.open_button.setObjectName("dialogPrimaryButton")
        self.open_button.setAutoDefault(True)
        self.open_button.setDefault(True)
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self.accept)
        self.list.itemSelectionChanged.connect(self.update_selection)
        self.list.itemDoubleClicked.connect(self._open_double_clicked_episode)
        layout = QVBoxLayout(self)
        layout.addWidget(self.status)
        layout.addWidget(self.list)
        layout.addWidget(selection_hint)
        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addWidget(self.refresh_button)
        self.source_button = PointerButton("打开 BBC 官网")
        self.source_button.setObjectName("dialogSecondaryButton")
        self.source_button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.programme.url)))
        actions.addWidget(self.source_button)
        actions.addStretch()
        actions.addWidget(self.open_button)
        for button in (self.refresh_button, self.source_button):
            button.setAutoDefault(False)
        for button in (self.refresh_button, self.source_button, self.open_button):
            button.setFixedHeight(38)
        self.open_button.setMinimumWidth(104)
        layout.addLayout(actions)
        self.catalog_ready.connect(self.show_episodes)
        self.catalog_failed.connect(self.show_error)

    def selected_episodes(self) -> list[Episode]:
        return [
            item.data(Qt.ItemDataRole.UserRole)
            for item in sorted(self.list.selectedItems(), key=self.list.row)
        ]

    def update_selection(self) -> None:
        selected = self.selected_episodes()
        pending = sum(not self.is_imported(episode.id) for episode in selected)
        self.open_button.setEnabled(bool(pending) or len(selected) == 1)
        if len(selected) > 1:
            self.open_button.setText(f"准备导入 {pending} 期" if pending else "所选节目均已导入")
        else:
            self.open_button.setText("打开听读" if selected and not pending else "选择此集")

    def accept(self) -> None:
        if self.open_button.isEnabled():
            super().accept()

    def _open_double_clicked_episode(self, item: QListWidgetItem) -> None:
        if len(self.selected_episodes()) == 1 and item.isSelected():
            self.accept()

    def refresh(self) -> None:
        if self.loading:
            return
        self.loading = True
        self.refresh_button.setEnabled(False)
        self.status.setText("正在读取 BBC 节目列表…")
        threading.Thread(target=self.load_catalog, daemon=True).start()

    def load_catalog(self) -> None:
        try:
            episodes = fetch_catalog(self.programme)
        except RuntimeError as exc:
            self.catalog_failed.emit(str(exc))
        else:
            self.catalog_ready.emit(episodes)

    @Slot(object)
    def show_episodes(self, episodes: list[Episode]) -> None:
        selected = {episode.id for episode in self.selected_episodes()}
        self.list.clear()
        for episode in episodes:
            state = "已加入听读" if self.is_imported(episode.id) else "未导入"
            item = QListWidgetItem(f"{episode.title or episode.date_label}\n{episode.date_label} · {state}")
            item.setData(Qt.ItemDataRole.UserRole, episode)
            self.list.addItem(item)
            item.setSelected(episode.id in selected)
        self.status.setText(f"全部可用节目 · 共 {len(episodes)} 期")
        self.loading = False
        self.refresh_button.setEnabled(True)
        if not selected:
            self.list.setCurrentRow(0)
        self.update_selection()

    @Slot(str)
    def show_error(self, message: str) -> None:
        self.status.setText(message)
        self.loading = False
        self.refresh_button.setEnabled(True)


class LinkImportDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("从链接导入")
        self.setModal(True)
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        title = QLabel("从链接导入")
        title.setObjectName("dialogTitle")
        intro = QLabel("粘贴 BBC 单集链接或 YouTube 等支持的视频网址")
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


def sidebar_icon(*, integrated: bool = False) -> QIcon:
    icon = QIcon()
    for state, color in ((QIcon.State.Off, "#526273"), (QIcon.State.On, "#394b5a" if integrated else "#216da9")):
        pixmap = QPixmap(36, 36)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(color), 1.3))
        painter.drawRoundedRect(QRectF(1.75, 3, 14.5, 12), 2, 2)
        painter.drawLine(QPointF(6.25, 3.5), QPointF(6.25, 14.5))
        painter.end()
        icon.addPixmap(pixmap, QIcon.Mode.Normal, state)
    return icon


def workspace_icon(workspace: str) -> QIcon:
    icon = QIcon()
    active_color = "#303a45" if workspace == "tasks" else "#1c5883"
    for state, color in ((QIcon.State.Off, "#536270"), (QIcon.State.On, active_color)):
        pixmap = QPixmap(40, 40)
        pixmap.setDevicePixelRatio(2)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(color), 1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        if workspace == "notes":
            painter.drawRoundedRect(QRectF(4, 2.5, 12, 15), 2, 2)
            painter.drawLine(QPointF(7, 7), QPointF(13, 7))
            painter.drawLine(QPointF(7, 10.5), QPointF(12, 10.5))
        elif workspace == "vocabulary":
            painter.drawRoundedRect(QRectF(3, 4, 14, 12), 2, 2)
            painter.drawLine(QPointF(6.5, 8), QPointF(13.5, 8))
            painter.drawLine(QPointF(6.5, 12), QPointF(11, 12))
        elif workspace == "dictionary":
            painter.drawEllipse(QRectF(3, 3, 10.5, 10.5))
            painter.drawLine(QPointF(12, 12), QPointF(17, 17))
        elif workspace == "tasks":
            for y in (5, 10, 15):
                painter.drawPoint(QPointF(4, y))
                painter.drawLine(QPointF(8, y), QPointF(16, y))
        else:
            arch = QPainterPath(QPointF(3.5, 12))
            arch.cubicTo(3.5, 1.5, 16.5, 1.5, 16.5, 12)
            painter.drawPath(arch)
            painter.drawRoundedRect(QRectF(3, 10.5, 3.5, 6), 1.5, 1.5)
            painter.drawRoundedRect(QRectF(13.5, 10.5, 3.5, 6), 1.5, 1.5)
        painter.end()
        icon.addPixmap(pixmap, QIcon.Mode.Normal, state)
    return icon


def transport_icon(action: str, *, color: str | None = None) -> QIcon:
    pixmap = QPixmap(36, 36)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    primary = action in ("play", "pause")
    painter.setBrush(QColor(color or ("#ffffff" if primary else "#34404d")))
    if action == "settings":
        for x in (4, 9, 14):
            painter.drawEllipse(QPointF(x, 9), 1.25, 1.25)
    elif action == "pause":
        for x in (4.5, 10.5):
            painter.drawRoundedRect(QRectF(x, 3.5, 3, 11), 0.8, 0.8)
    elif action == "stop":
        painter.drawRoundedRect(QRectF(4.5, 4.5, 9, 9), 1.2, 1.2)
    else:
        if action == "previous":
            painter.translate(18, 0)
            painter.scale(-1, 1)
        path = QPainterPath(QPointF(5.5 if primary else 3.5, 3.5))
        path.lineTo(14 if primary else 12, 9)
        path.lineTo(5.5 if primary else 3.5, 14.5)
        path.closeSubpath()
        painter.drawPath(path)
        if not primary:
            painter.drawRoundedRect(QRectF(12.5, 3.5, 2, 11), 0.6, 0.6)
    painter.end()
    return QIcon(pixmap)


def reader_outline_icon(points: tuple[tuple[float, float], ...]) -> QIcon:
    pixmap = QPixmap(32, 32)
    pixmap.setDevicePixelRatio(2)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#515960"), 1.4, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        path = QPainterPath(QPointF(*points[0]))
        for x, y in points[1:]:
            path.lineTo(x, y)
        path.closeSubpath()
        painter.drawPath(path)
    return QIcon(pixmap)


@lru_cache(maxsize=3)
def learning_status_icon(status: str) -> QIcon:
    colors = {"unmarked": "#90969c", "review": "#c98c13", "mastered": "#308858"}
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colors[status]))
        painter.drawEllipse(QRectF(1, 1, 14, 14))
    return QIcon(pixmap)


class HistoryRowDelegate(QStyledItemDelegate):
    """Give titles and metadata separate space even when titles are long."""

    metadata_role = Qt.ItemDataRole.UserRole + 1
    group_role = Qt.ItemDataRole.UserRole + 2
    expansion_role = Qt.ItemDataRole.UserRole + 3
    opacity_role = Qt.ItemDataRole.UserRole + 4
    depth_role = Qt.ItemDataRole.UserRole + 5
    mark_count_role = Qt.ItemDataRole.UserRole + 6
    learning_status_role = Qt.ItemDataRole.UserRole + 7

    @staticmethod
    def _font(option, role: str) -> QFont:
        font = QFont(option.font)
        font.setPixelSize(13 if role == "title" else 11)
        font.setWeight(QFont.Weight.DemiBold if role in {"title", "heading"} else QFont.Weight.Normal)
        return font

    def _row_height(self, option, index) -> int:
        if index.data(Qt.ItemDataRole.UserRole):
            return sum(QFontMetrics(self._font(option, role)).height() for role in ("title", "detail")) + 16
        return QFontMetrics(self._font(option, "heading")).height() + 16

    def sizeHint(self, option, index) -> QSize:
        height = self._row_height(option, index)
        expansion = index.data(self.expansion_role)
        return QSize(1, height if expansion is None else round(height * expansion))

    def paint(self, painter, option, index) -> None:
        if index.data(self.group_role):
            return  # The section heading is drawn by its disclosure button.
        painter.save()
        try:
            opacity = index.data(self.opacity_role)
            if opacity is not None:
                painter.setOpacity(float(opacity))
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setClipRect(option.rect)
            row = QRect(option.rect)
            row.setHeight(self._row_height(option, index))
            row.adjust(3, 1, -5, -1)
            depth = index.data(self.depth_role) or 0
            body = row.adjusted(10 + 16 * depth, 0, -10, 0)
            display = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
            if not index.data(Qt.ItemDataRole.UserRole):
                centered = index.data(Qt.ItemDataRole.TextAlignmentRole) == Qt.AlignmentFlag.AlignCenter
                self._draw_text(painter, body, display, self._font(option, "heading"),
                                "#646f7a", Qt.AlignmentFlag.AlignHCenter if centered else Qt.AlignmentFlag.AlignLeft)
                return

            selected = bool(option.state & QStyle.StateFlag.State_Selected)
            hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
            draw_tree_row_background(painter, row, selected=selected, hovered=hovered)

            title = display.partition("\n")[0]
            title_font = self._font(option, "title")
            detail_font = self._font(option, "detail")
            title_height = QFontMetrics(title_font).height()
            detail_height = QFontMetrics(detail_font).height()
            top = row.y() + (row.height() - title_height - detail_height - 2) // 2
            date_label, duration, note, (badge, badge_color) = index.data(self.metadata_role)
            badge_width = QFontMetrics(detail_font).horizontalAdvance(badge)
            self._draw_text(painter, QRect(body.x(), top, body.width() - badge_width - 8, title_height),
                            title, title_font, "#202831")
            self._draw_text(
                painter, QRect(body.right() - badge_width + 1, top, badge_width, title_height),
                badge, detail_font, badge_color, Qt.AlignmentFlag.AlignRight,
            )

            detail_y = top + title_height + 2
            metrics = QFontMetrics(detail_font)
            duration_width = metrics.horizontalAdvance(duration) + (4 if duration else 0)
            available = max(0, body.width() - duration_width - (10 if duration else 0))
            mark_count = index.data(self.mark_count_role)
            gap = 6
            dot_size = 8
            tag_width = max(detail_height, metrics.horizontalAdvance(str(mark_count)) + 10) if mark_count else 0
            reserved = dot_size + gap + (tag_width + gap if mark_count else 0)
            # Rounding down a fractional glyph width can make Qt elide the whole day.
            full_date_width = ceil(QFontMetricsF(detail_font).horizontalAdvance(date_label))
            date_width = min(full_date_width, max(0, available - reserved))
            date_rect = QRect(body.x(), detail_y, date_width, detail_height)
            self._draw_text(painter, date_rect, date_label, detail_font, "#5c6a77")

            x = body.x() + date_width + (gap if date_width else 0)
            end_x = body.x() + available
            if x + dot_size <= end_x:
                icon = learning_status_icon(index.data(self.learning_status_role))
                icon.paint(painter, QRect(x, detail_y + (detail_height - dot_size) // 2, dot_size, dot_size))
                x += dot_size + gap
            if mark_count and x + tag_width <= end_x:
                tag = QRectF(x, detail_y, tag_width, detail_height)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#e2ece9"))
                painter.drawRoundedRect(tag, detail_height / 2, detail_height / 2)
                self._draw_text(painter, tag.toRect(), str(mark_count), detail_font, "#28635b",
                                Qt.AlignmentFlag.AlignHCenter)
                x += tag_width + gap
            self._draw_text(painter, QRect(x, detail_y, end_x - x, detail_height), note, detail_font, "#5c6a77")
            if duration:
                duration_rect = QRect(body.right() + 1 - duration_width, detail_y, duration_width, detail_height)
                painter.setFont(detail_font)
                painter.setPen(QColor("#5c6a77"))
                painter.drawText(duration_rect, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, duration)
        finally:
            painter.restore()

    @staticmethod
    def _draw_text(painter, rect: QRect, text: str, font: QFont, color: str,
                   alignment: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft) -> None:
        if rect.width() < 1:
            return
        painter.setFont(font)
        painter.setPen(QColor(color))
        visible = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, rect.width())
        painter.drawText(rect, alignment | Qt.AlignmentFlag.AlignVCenter, visible)


class InteractiveHistoryList(StickySectionList):
    """Use a pointing cursor only over history rows that respond to clicks."""

    def mouseMoveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        item = self.itemAt(event.position().toPoint())
        clickable = item is not None and item.data(Qt.ItemDataRole.UserRole) is not None
        self.viewport().setCursor(
            Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor
        )
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        self.viewport().setCursor(Qt.CursorShape.ArrowCursor)
        super().leaveEvent(event)


def show_when_scrolled(view: QListWidget, decoration: QWidget) -> None:
    scrollbar = view.verticalScrollBar()

    def update_visibility() -> None:
        decoration.setVisible(scrollbar.value() > scrollbar.minimum())

    scrollbar.valueChanged.connect(update_visibility)
    scrollbar.rangeChanged.connect(update_visibility)
    update_visibility()


def scroll_top_separator(view: QListWidget) -> QFrame:
    separator = QFrame()
    separator.setObjectName("scrollTopSeparator")
    separator.setFixedHeight(1)
    policy = separator.sizePolicy()
    policy.setRetainSizeWhenHidden(True)
    separator.setSizePolicy(policy)
    show_when_scrolled(view, separator)
    return separator


class HistoryLibrary(QWidget):
    open_requested = Signal(str)
    retranscribe_requested = Signal(str)
    rename_requested = Signal(str)
    remove_requested = Signal(str)
    collapsed_groups_changed = Signal(list)

    def __init__(
        self, records: list[TranscriptionRecord], parent: QWidget | None = None, *,
        collapsed_groups: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._collapsed_groups = set(collapsed_groups or ())
        self._search_collapsed_groups: set[str] = set()
        self._group_animations: list[QVariantAnimation] = []
        self._mark_counts: dict[str, int] = {}
        self._learning_statuses: dict[str, str] = {}
        self._records: list[TranscriptionRecord] = []
        layout = QVBoxLayout(self)
        left, top, right, bottom = SIDEBAR_LAYOUT_MARGINS
        layout.setContentsMargins(0, top, 0, bottom)
        layout.setSpacing(0)
        history_controls = QVBoxLayout()
        history_controls.setContentsMargins(left, 0, right, SIDEBAR_LAYOUT_SPACING - 1)
        history_controls.setSpacing(SIDEBAR_LAYOUT_SPACING)
        layout.addLayout(history_controls)
        title = QLabel("转写记录")
        title.setObjectName("historyHeading")
        self.new_transcription_button = PointerButton("新建转写")
        self.new_transcription_button.setObjectName("historyNewButton")
        icon = QPixmap(28, 28)
        icon.setDevicePixelRatio(2)
        icon.fill(Qt.GlobalColor.transparent)
        painter = QPainter(icon)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor("#526273"), 1.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawLine(3, 7, 11, 7)
        painter.drawLine(7, 3, 7, 11)
        painter.end()
        self.new_transcription_button.setIcon(QIcon(icon))
        self.new_transcription_button.setIconSize(QSize(14, 14))
        heading = QHBoxLayout()
        heading.addWidget(title)
        heading.addStretch()
        heading.addWidget(self.new_transcription_button)
        history_controls.addLayout(heading)
        self._records: list[TranscriptionRecord] = []
        self._cloud_folders: dict[str, Path] = {}
        self._folders: set[tuple[str, ...]] = set()
        self.search = QLineEdit()
        self.search.setObjectName("historySearch")
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索节目或文件")
        self.search.setAccessibleName("搜索转写记录")
        self.search.textChanged.connect(self._search_changed)
        history_controls.addWidget(self.search)
        self.source_filter = CleanComboBox()
        self.source_filter.setObjectName("historyFilter")
        self.source_filter.setAccessibleName("按节目筛选")
        self.source_filter.addItem("全部记录", None)
        for programme in BBC_PROGRAMMES:
            self.source_filter.addItem(f"BBC · {programme.title}", programme.slug)
        self.source_filter.addItem("其他转写", "other")
        self.source_filter.currentIndexChanged.connect(self._filter_records)
        self.review_filter = QCheckBox("待复习")
        self.review_filter.setAccessibleName("只显示待复习的记录")
        self.review_filter.toggled.connect(self._filter_records)
        self.all_favorites_button = PointerButton("全部收藏")
        self.all_favorites_button.setObjectName("historyNewButton")
        filters = QHBoxLayout()
        filters.addWidget(self.source_filter, 1)
        filters.addWidget(self.review_filter)
        filters.addWidget(self.all_favorites_button)
        history_controls.addLayout(filters)

        self.record_list = InteractiveHistoryList()
        self.record_list.setObjectName("historyList")
        self.record_list.setViewportMargins(left, 0, 12, 0)
        self.record_list.setAlternatingRowColors(False)
        self.record_list.setMouseTracking(True)
        self.record_list.setItemDelegate(HistoryRowDelegate(self.record_list))
        self.record_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.record_list.itemClicked.connect(self._open_item)
        self.record_list.itemActivated.connect(self._open_item)
        self.record_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.record_list.customContextMenuRequested.connect(self._record_menu)
        layout.addWidget(scroll_top_separator(self.record_list))
        layout.addWidget(self.record_list, 1)
        self.set_records(records)

    @staticmethod
    def _format_duration(seconds: float) -> str:
        total = max(0, round(seconds))
        hours, remainder = divmod(total, 3600)
        minutes, secs = divmod(remainder, 60)
        return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"

    @staticmethod
    def _format_date(value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value)
            return parsed.astimezone().date().isoformat()
        except ValueError:
            return value

    @staticmethod
    def _added_order(record: TranscriptionRecord) -> tuple[float, str]:
        try:
            added = datetime.fromisoformat(record.created_at).timestamp()
        except (ValueError, OverflowError, OSError):
            added = float("-inf")
        return added, record.id

    def set_records(
        self, records: list[TranscriptionRecord], *,
        cloud_folders: dict[str, Path] | None = None,
        folders: set[tuple[str, ...]] | None = None,
        learning_statuses: dict[str, str] | None = None,
    ) -> None:
        previous_paths = {record.id: record.result_path for record in self._records}
        self._mark_counts = {
            record.id: self._mark_counts[record.id] for record in records
            if record.id in self._mark_counts and previous_paths.get(record.id) == record.result_path
        }
        self._records = records
        self._cloud_folders = cloud_folders or {}
        self._folders = folders or set()
        self._learning_statuses = learning_statuses or {}
        self._filter_records()

    def set_learning_statuses(self, statuses: dict[str, str]) -> None:
        if self._learning_statuses != statuses:
            self._learning_statuses = statuses
            self._filter_records()

    def set_mark_counts(self, counts: dict[str, int], *, replace: bool = False) -> None:
        if replace:
            self._mark_counts.clear()
        self._mark_counts.update(counts)
        for index in range(self.record_list.count()):
            item = self.record_list.item(index)
            record_id = item.data(Qt.ItemDataRole.UserRole)
            if record_id is not None and (replace or record_id in counts):
                self._apply_mark_count(item, self._mark_counts.get(record_id, 0))

    @staticmethod
    def _apply_mark_count(item: QListWidgetItem, count: int) -> None:
        item.setData(HistoryRowDelegate.mark_count_role, count or None)
        item.setData(Qt.ItemDataRole.AccessibleDescriptionRole, f"{count} 条标记" if count else None)

    def cloud_folder(self, record_id: str) -> Path | None:
        return self._cloud_folders.get(record_id)

    def _category(self, record: TranscriptionRecord) -> tuple[str, ...]:
        folder = self.cloud_folder(record.id)
        if folder is not None and folder.is_relative_to(CLOUD_RECORDINGS_DIR):
            return folder.parent.relative_to(CLOUD_RECORDINGS_DIR).parts
        return ()

    @staticmethod
    def _record_date(record: TranscriptionRecord) -> tuple[str, date | None]:
        if record.published_on:
            try:
                return record.programme or "other", date.fromisoformat(record.published_on)
            except ValueError:
                pass
        folder = Path(record.result_path).parent.name
        for programme in BBC_PROGRAMMES:
            prefix = programme.folder_prefix + "-"
            if folder.startswith(prefix):
                return programme.slug, episode_date(folder.removeprefix(prefix))
        return record.programme or "other", None

    def _record_order(self, entry: tuple[TranscriptionRecord, date | None]) -> tuple:
        record, published = entry
        added, identity = self._added_order(record)
        effective = datetime.combine(published, datetime.min.time()).timestamp() if published else added
        return effective, added, identity

    @Slot()
    def _search_changed(self) -> None:
        # Searching opens matching groups without changing the normal browsing layout.
        self._search_collapsed_groups.clear()
        self._filter_records()

    @Slot()
    def _filter_records(self) -> None:
        query = self.search.text().strip().casefold()
        collapsed = self._search_collapsed_groups if query else self._collapsed_groups
        source = self.source_filter.currentData()
        review_only = self.review_filter.isChecked()
        current_id = self._current_record_id()
        offset = self.record_list.verticalScrollBar().value()
        for animation in self._group_animations:
            animation.stop()
            animation.valueChanged.disconnect()
            animation.finished.disconnect()
            animation.parent().toggled.disconnect()
        self._group_animations.clear()
        self.record_list.clear()
        grouped: dict[tuple[str, ...], list[tuple[TranscriptionRecord, date | None]]] = {}
        visible_folders = {
            folder for folder in self._folders
            if not review_only and source is None and (not query or query in "/".join(folder).casefold())
        }
        for record in self._records:
            if review_only and self._learning_statuses.get(record.id) != "review":
                continue
            programme, published = self._record_date(record)
            category = self._category(record)
            if source is not None and source != programme:
                continue
            if query not in record.title.casefold() and query not in "/".join(category).casefold():
                continue
            grouped.setdefault(() if review_only else category, []).append((record, published))
            if category and not review_only:
                visible_folders.add(category)
        folders_by_parent: dict[tuple[str, ...], set[tuple[str, ...]]] = {}
        for folder in visible_folders:
            for depth in range(1, len(folder) + 1):
                folders_by_parent.setdefault(folder[:depth - 1], set()).add(folder[:depth])

        first_item = selected_item = None

        def add_rows(
            category: tuple[str, ...], ancestors: tuple[str, ...], parent_row: int | None,
        ) -> list[tuple[QListWidgetItem, tuple[str, ...]]]:
            nonlocal first_item, selected_item
            entries = []
            for folder in sorted(folders_by_parent.get(category, ()), key=lambda path: (path[-1].casefold(), path[-1])):
                entries.extend(add_folder(folder, ancestors, parent_row))
            hidden = any(group in collapsed for group in ancestors)
            for record, published in sorted(grouped.get(category, ()), key=self._record_order, reverse=True):
                item = self._record_item(record, published)
                item.setData(HistoryRowDelegate.depth_role, len(category))
                item.setData(StickySectionList.parent_section_role, parent_row)
                self.record_list.addItem(item)
                item.setHidden(hidden)
                entries.append((item, ancestors))
                if not hidden:
                    first_item = first_item or item
                    if record.id == current_id:
                        selected_item = item
            return entries

        def add_folder(
            category: tuple[str, ...], ancestors: tuple[str, ...], parent_row: int | None,
        ) -> list[tuple[QListWidgetItem, tuple[str, ...]]]:
            group = "folder/" + "/".join(category)
            title = category[-1]
            heading = QListWidgetItem(title)
            heading.setFlags(Qt.ItemFlag.ItemIsEnabled)
            heading.setData(HistoryRowDelegate.group_role, group)
            heading.setData(StickySectionList.parent_section_role, parent_row)
            self.record_list.addItem(heading)
            heading.setHidden(any(folder in collapsed for folder in ancestors))
            toggle = TreeDisclosureButton(title, depth=len(category) - 1)
            toggle.setObjectName("historyDisclosure")
            toggle.setAccessibleName(title)
            self.record_list.setItemWidget(heading, toggle)
            entries = add_rows(category, (*ancestors, group), self.record_list.row(heading))
            animated_rows: list[QListWidgetItem] = []

            def update_heading(expanded: bool) -> None:
                toggle.setToolTip("收起文件夹" if expanded else "展开文件夹")

            animation = QVariantAnimation(toggle)
            animation.setDuration(SIDEBAR_ANIMATION_MS)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            animation.setStartValue(0.0)
            animation.setEndValue(1.0)
            self._group_animations.append(animation)

            def resize_rows(fraction: float) -> None:
                for item in animated_rows:
                    item.setData(HistoryRowDelegate.expansion_role, fraction)
                    item.setData(HistoryRowDelegate.opacity_role, fraction)
                self.record_list.doItemsLayout()

            def finish_expansion() -> None:
                if not toggle.isChecked():
                    for item in animated_rows:
                        item.setHidden(True)

            animation.valueChanged.connect(resize_rows)
            animation.finished.connect(finish_expansion)

            def toggle_group(expanded: bool) -> None:
                for other in self._group_animations:
                    if other is not animation and other.state() == QVariantAnimation.State.Running:
                        end = other.duration() if other.direction() == QVariantAnimation.Direction.Forward else 0
                        other.setCurrentTime(end)
                if expanded:
                    collapsed.discard(group)
                else:
                    collapsed.add(group)
                update_heading(expanded)
                was_running = animation.state() == QVariantAnimation.State.Running
                if not was_running:
                    animated_rows[:] = [item for item, parents in entries
                                        if all(parent == group or parent not in collapsed for parent in parents)]
                if expanded and not was_running:
                    for item in animated_rows:
                        item.setData(HistoryRowDelegate.expansion_role, 0.0)
                        item.setData(HistoryRowDelegate.opacity_role, 0.0)
                        item.setHidden(False)
                animation.setDirection(
                    QVariantAnimation.Direction.Forward if expanded else QVariantAnimation.Direction.Backward
                )
                if not was_running:
                    animation.start()
                if not query:
                    self.collapsed_groups_changed.emit(sorted(self._collapsed_groups))

            expanded = group not in collapsed
            toggle.setChecked(expanded)
            update_heading(expanded)
            toggle.toggled.connect(toggle_group)
            return [(heading, ancestors), *entries]

        add_rows((), (), None)
        # Release the recursive closures before Qt destroys rows on the next refresh.
        del add_rows, add_folder
        if item := selected_item or first_item:
            self.record_list.setCurrentItem(item)
        elif self.record_list.count() == 0:
            message = "暂无转写记录"
            if query or source:
                message = "没有匹配的记录"
            elif review_only:
                message = "没有待复习的记录"
            empty_item = QListWidgetItem(message)
            empty_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.record_list.addItem(empty_item)
        if selected_item is not None:
            self.record_list.verticalScrollBar().setValue(offset)

    def _record_item(self, record: TranscriptionRecord, published: date | None) -> QListWidgetItem:
        date_label = published.isoformat() if published else self._format_date(record.created_at)
        status = self._learning_statuses.get(record.id, "unmarked")
        status_label = f"学习状态 · {listening_status.LABELS[status]}"
        duration = self._format_duration(record.duration_seconds) if record.duration_seconds else ""
        result = Path(record.result_path)
        note = ""
        if not result.is_file():
            note = "结果文件已移动"
        elif not Path(record.media_path).is_file():
            note = "源媒体已移动"
        try:
            info = result.stat()
            summary = listening_transcript(result, info.st_mtime_ns, info.st_size)
        except OSError:
            summary = None
        if summary is None or summary.has_word_timings is None:
            badge = ("词级未知", "#5c6a77")
        elif summary.has_word_timings:
            badge = ("有词级", "#28736a")
        else:
            badge = ("无词级", "#9a570c")
        details = [value for value in (date_label, duration, note, badge[0]) if value]
        item = QListWidgetItem(f"{record.title}\n{'  ·  '.join(details)}")
        item.setData(Qt.ItemDataRole.UserRole, record.id)
        item.setData(HistoryRowDelegate.learning_status_role, status)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{item.text()}，{status_label}")
        item.setData(HistoryRowDelegate.metadata_role, (date_label, duration, note, badge))
        self._apply_mark_count(item, self._mark_counts.get(record.id, 0))
        item.setToolTip(f"{record.title}\n{status_label}\n{' · '.join(details)}\n{record.result_path}")
        return item

    def _current_record_id(self) -> str | None:
        item = self.record_list.currentItem()
        if item is None:
            return None
        value = item.data(Qt.ItemDataRole.UserRole)
        return str(value) if value else None

    def _open_item(self, item: QListWidgetItem) -> None:
        record_id = item.data(Qt.ItemDataRole.UserRole)
        if record_id is not None:
            self.open_requested.emit(str(record_id))

    def _record_menu(self, position) -> None:
        item = self.record_list.itemAt(position)
        record_id = item.data(Qt.ItemDataRole.UserRole) if item else None
        if record_id is None:
            return
        menu = QMenu(self)
        retranscribe = menu.addAction("重新转写…")
        rename = menu.addAction("修改标题…")
        menu.addSeparator()
        folder = self.cloud_folder(record_id)
        location = menu.addAction("在 Finder 中显示" if folder is not None else "移除记录…")
        action = menu.exec(self.record_list.viewport().mapToGlobal(position))
        if action == retranscribe:
            self.retranscribe_requested.emit(str(record_id))
        elif action == rename:
            self.rename_requested.emit(str(record_id))
        elif action == location:
            if folder is not None:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
            else:
                self.remove_requested.emit(str(record_id))


@dataclass
class BbcBatch:
    total: int
    remaining: list[Episode]
    completed: int = 0
    failures: list[str] = field(default_factory=list)
    stopping: bool = False
    model_loader: Callable[[str], WhisperModel] = field(
        default_factory=lambda: lru_cache(maxsize=1)(load_whisper_model), init=False, repr=False
    )
    _download_pool: ThreadPoolExecutor | None = field(default=None, init=False)
    _downloads: dict[str, Future[PreparedBBCAudio]] = field(default_factory=dict, init=False)
    _cancel_downloads: threading.Event = field(default_factory=threading.Event, init=False)

    def prepare_download(self, current: Episode) -> Future[PreparedBBCAudio]:
        if self._download_pool is None:
            self._download_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="bbc-audio")
        episodes = [current, *self.remaining[:2]]
        folders = {episode.folder for episode in episodes}
        for folder in self._downloads.keys() - folders:
            self._downloads.pop(folder).cancel()
        for episode in episodes:
            if episode.folder not in self._downloads:
                self._downloads[episode.folder] = self._download_pool.submit(
                    _prepare_bbc_audio, episode.url, episode, self._cancel_downloads.is_set
                )
        return self._downloads[current.folder]

    @property
    def current_number(self) -> int:
        return self.total - len(self.remaining)

    @property
    def active_prefetch_numbers(self) -> list[int]:
        return [
            number
            for number, episode in enumerate(self.remaining[:2], start=self.current_number + 1)
            if (future := self._downloads.get(episode.folder)) is not None and future.running()
        ]

    def close_downloads(self) -> None:
        self._cancel_downloads.set()
        if self._download_pool is not None:
            self._download_pool.shutdown(wait=False, cancel_futures=True)


class MainWindow(QMainWindow):
    _library_marks_ready = Signal(int, dict)
    _learning_status_ready = Signal(dict)

    def __init__(
        self,
        history_store: HistoryStore | None = None,
        settings: QSettings | None = None,
    ) -> None:
        super().__init__()
        self.thread: QThread | None = None
        self.worker: TranscriptionWorker | None = None
        self._retranscription: Retranscription | None = None
        self._retranscription_queue: deque[str] = deque()
        self.last_output_dir: Path | None = None
        self._reader_output_dir: Path | None = None
        self._preview_media: str | None = None
        self._preview_items: list[dict[str, object]] = []
        self._preview_chapters: tuple[TranscriptChapter, ...] = ()
        self._preview_key: str | None = None
        self._playing_key: str | None = None
        self._playing_revision: str | None = None
        self._preview_revision: str | None = None
        self._library_width = 265
        self._library_expanded = True
        self._library_animation: QPropertyAnimation | None = None
        self._preview_translation_path: Path | None = None
        self._preview_inline_translations: set[int] = set()
        self._deferred_preview_translations: dict[str, str] = {}
        self._preview_cloud_record: Path | None = None
        self._preview_source_language: str | None = None
        self._translation_path: Path | None = None
        self._translation_cloud_record: Path | None = None
        self._translation_pending: set[str] = set()
        self._translation_total = 0
        self._translation_feedback = ""
        self._translation_feedback_path: Path | None = None
        self._translation_cache_failed = False
        self._cloud_translation_running: set[tuple[Path, Path]] = set()
        self._cloud_translation_repeat: set[tuple[Path, Path]] = set()
        self.restart_requested = False
        self._close_after_cancel = False
        self._task_outcome: str | None = None
        self._bbc_batch: BbcBatch | None = None
        self._bbc_progress_timer = QTimer(self)
        self._bbc_progress_timer.setInterval(250)
        self._bbc_progress_timer.timeout.connect(self._update_bbc_batch_progress)
        self._metadata_workers: dict[str, LinkMetadataWorker] = {}
        self._bbc_catalog_dialogs: dict[BBCProgramme, BbcCatalogDialog] = {}
        self._output_name_user_edited = False
        self._transcript_items: list[dict[str, object]] = []
        self._transcript_starts: list[int] = []
        self._transcript_ends: list[int] = []
        self._active_transcript_row = -1
        self._transcript_following = True
        self._transcript_follow_timer = QTimer(self)
        self._transcript_follow_timer.setSingleShot(True)
        self._transcript_follow_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._transcript_follow_timer.setInterval(TRANSCRIPT_FOLLOW_DELAY_MS)
        self._transcript_follow_timer.timeout.connect(self._auto_resume_transcript_follow)
        self._player_duration = 0
        self._pending_seek_position: int | None = None
        self._play_after_pending_seek = False
        self._repeat_segment_row = -1
        self._repeat_start: int | None = None
        self._repeat_iteration = 1
        self._repeat_seek_in_progress = False
        self._mark_playback: MarkPlayback | None = None
        self._mark_boundary_timer = QTimer(self)
        self._mark_boundary_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._mark_boundary_timer.setInterval(10)
        self._mark_boundary_timer.timeout.connect(self._check_mark_boundary)
        self._user_seeking = False
        self.settings = settings or QSettings("LocalTranscriber", "LocalTranscriber")
        history_root = Path(
            QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.AppDataLocation
            )
        )
        self.history_store = history_store or HistoryStore(
            history_root / "transcription_history.json"
        )
        self.translation_cache = TranslationCache(self.history_store.path.parent / "Translations")
        self.listening_favorite_store = ListeningFavoriteStore(self.history_store.path.parent / "listening-favorites.sqlite3")
        self._learning_entries: dict[str, listening_status.StatusEntry] = {}
        self._learning_sync_running = False
        self._learning_sync_again = False
        self._learning_status_ready.connect(self._receive_learning_statuses)
        self._learning_timer = QTimer(self)
        self._learning_timer.setInterval(15000)
        self._learning_timer.timeout.connect(self._sync_learning_statuses)
        self.mark_sync = cloud_marks.MarkSync(self)
        self.mark_sync.finished.connect(self._marks_received)
        self._mark_state = cloud_marks.merge()
        self._library_marks_generation = 0
        self._library_marks_running = False
        self._library_marks_ready.connect(self._apply_library_mark_counts)
        QApplication.instance().applicationStateChanged.connect(self._marks_foreground)
        self.cloud_translation = CloudTranslationSync()
        self.cloud_translation.finished.connect(self._finish_cloud_translation_sync)
        self.cloud_translation_timer = QTimer(self)
        self.cloud_translation_timer.timeout.connect(self._sync_marks)
        self.cloud_translation_timer.setInterval(15000)
        self.cloud_translation_timer.timeout.connect(self._sync_preview_translations)
        self.mac_translation = MacTranslation(self)
        self.mac_translation.status_changed.connect(self._set_translation_status)
        self.mac_translation.batch_ready.connect(self._receive_translation_batch)
        self.mac_translation.finished.connect(self._finish_translation)

        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(1.0)
        self.media_player = QMediaPlayer(self)
        self.media_player.setAudioOutput(self.audio_output)

        # macOS already presents the app through its native chrome and menu bar;
        # keeping this empty matches modern Mac apps without changing the app's
        # display name in Finder, the Dock, or menus.
        self.setWindowTitle("" if sys.platform == "darwin" else APP_DISPLAY_NAME)
        expanded_area = getattr(Qt.WindowType, "ExpandedClientAreaHint", None)
        self._integrated_mac_title_bar = QApplication.platformName() == "cocoa" and expanded_area is not None
        if self._integrated_mac_title_bar:
            self.setWindowFlags(self.windowFlags() | expanded_area | Qt.WindowType.NoTitleBarBackgroundHint)
            self.setAttribute(Qt.WidgetAttribute.WA_ContentsMarginsRespectsSafeArea, False)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setProperty("macSplitBackground", True)
        icon_path = (
            Path(__file__).resolve().parent / "macos" / "assets" / "AppIcon.png"
        )
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setMinimumSize(900, 620)
        self.resize(1180, 740)
        self._build_ui()
        self.media_player.positionChanged.connect(self._on_player_position_changed)
        self.media_player.durationChanged.connect(self._on_player_duration_changed)
        self.media_player.playbackStateChanged.connect(self._on_playback_state_changed)
        self.media_player.mediaStatusChanged.connect(self._apply_pending_seek, Qt.ConnectionType.QueuedConnection)
        self.media_player.mediaStatusChanged.connect(self._check_mark_boundary, Qt.ConnectionType.QueuedConnection)
        self.media_player.seekableChanged.connect(self._apply_pending_seek)
        self.media_player.errorOccurred.connect(self._on_player_error)
        self._restore_settings()
        self._refresh_library()
        self._learning_timer.start()

    def _build_ui(self) -> None:
        file_menu = self.menuBar().addMenu("文件")
        self.open_result_action = file_menu.addAction("打开已有转写…", self.open_existing_result)
        self.open_result_action.setShortcut(QKeySequence.StandardKey.Open)

        restart_action = QAction("重启", self)
        restart_action.setMenuRole(QAction.MenuRole.ApplicationSpecificRole)
        restart_action.triggered.connect(self._request_restart)
        file_menu.addAction(restart_action)

        playback_menu = self.menuBar().addMenu("播放")
        self.play_from_word_action = playback_menu.addAction("点击单词从该词播放")
        self.play_from_word_action.setCheckable(True)
        self.play_from_word_action.setChecked(self.settings.value("playFromClickedWord", True, type=bool))
        self.play_from_word_action.toggled.connect(
            lambda enabled: self.settings.setValue("playFromClickedWord", enabled)
        )

        central = SplitBackground() if self._integrated_mac_title_bar else SoftBackground()
        if self._integrated_mac_title_bar:
            central.setAttribute(Qt.WidgetAttribute.WA_ContentsMarginsRespectsSafeArea, False)
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        self._set_workspace_margins(listening=True)

        self.library_splitter = SidebarSplitter(Qt.Orientation.Horizontal)
        self.library_splitter.setChildrenCollapsible(False)
        self.library = HistoryLibrary(
            [],
            collapsed_groups=self.settings.value("historyCollapsedGroups", [], type=list),
        )
        self.library.collapsed_groups_changed.connect(
            lambda groups: self.settings.setValue("historyCollapsedGroups", groups)
        )
        self.library.open_requested.connect(self._play_history_record)
        self.library.retranscribe_requested.connect(self._request_retranscription)
        self.library.rename_requested.connect(self._rename_history_record)
        self.library.remove_requested.connect(self._remove_history_record)
        self.library.all_favorites_button.clicked.connect(self._show_all_listening_favorites)
        self.library_splitter.addWidget(self.library)
        self.main_area = QWidget()
        main_layout = QVBoxLayout(self.main_area)
        main_layout.setContentsMargins(0, 0, 0, 0)
        self.library_splitter.addWidget(self.main_area)
        self.library_splitter.setStretchFactor(1, 1)
        self.library_splitter.setSizes([self._library_width, 850])

        navigation = QHBoxLayout()
        self.library_toggle = PointerButton()
        self.library_toggle.setObjectName("sidebarToggle")
        self.library_toggle.setIcon(sidebar_icon(integrated=self._integrated_mac_title_bar))
        self.library_toggle.setIconSize(QSize(18, 18))
        self.library_toggle.setFixedSize(34, 32)
        self.library_toggle.setCheckable(True)
        self._update_library_toggle()
        self.library_toggle.clicked.connect(self._toggle_library)
        self.new_transcription_button = self.library.new_transcription_button
        self.new_transcription_button.clicked.connect(self._show_new_transcription)
        self.task_button = PointerButton("转写任务")
        self.task_button.setObjectName("taskToggle")
        self.task_button.setAccessibleName("转写任务")
        self.task_button.setToolTip("转写任务")
        self.task_button.setIcon(workspace_icon("tasks"))
        self.task_button.setIconSize(QSize(16, 16))
        self.task_button.setFixedHeight(28)
        self.task_button.setCheckable(True)
        self.task_button.clicked.connect(self._set_details_visible)
        self.header_title = ElidedLabel()
        self.header_title.setObjectName("sourceName")
        self.header_title.setTextFormat(Qt.TextFormat.PlainText)
        title_policy = self.header_title.sizePolicy()
        title_policy.setRetainSizeWhenHidden(True)
        self.header_title.setSizePolicy(title_policy)
        navigation.addWidget(self.library_toggle)
        if self._integrated_mac_title_bar:
            header = MacTitleBar()
            header.setObjectName("macTitleBar")
            header.setFixedHeight(34)
            header.setLayout(navigation)
            navigation.setContentsMargins(76, 0, 16, 0)
            navigation.setSpacing(0)
            self._header_title_inset = QWidget()
            navigation.addWidget(self._header_title_inset)
            self.header_title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            outer.insertWidget(0, header)
        else:
            navigation.setContentsMargins(0, 0, 16, 0)
            main_layout.addLayout(navigation)
        navigation.addWidget(self.header_title, 1)
        if self._integrated_mac_title_bar:
            navigation.addStretch(0)
        navigation.addWidget(self.task_button)
        self._build_workspace_navigation(outer)

        self.page_stack = QStackedWidget()
        self.page_stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.task_splitter = SidebarSplitter(Qt.Orientation.Horizontal)
        self.task_splitter.setChildrenCollapsible(False)
        content_column = QWidget()
        content_layout = QVBoxLayout(content_column)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        content_layout.addWidget(self.page_stack, 1)
        self.task_splitter.addWidget(content_column)
        main_layout.addWidget(self.task_splitter, 1)
        self.library_splitter.splitterMoved.connect(self._update_home_layout)
        self.task_splitter.splitterMoved.connect(self._update_home_layout)

        # Initial state: one clear entry point and no premature settings.
        self.initial_page = QWidget()
        initial_layout = QVBoxLayout(self.initial_page)
        initial_layout.setContentsMargins(0, 0, 0, 0)
        initial_layout.addStretch()

        self.initial_content = QWidget()
        self.initial_content.setFixedWidth(760)
        self.initial_content.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        initial_content_layout = QVBoxLayout(self.initial_content)
        initial_content_layout.setContentsMargins(0, 0, 0, 0)
        initial_content_layout.setSpacing(14)

        self.home_header = QWidget()
        home_header_layout = QVBoxLayout(self.home_header)
        home_header_layout.setContentsMargins(0, 0, 0, 0)
        home_header_layout.setSpacing(4)
        self.home_brand_icon = QLabel()
        self.home_brand_icon.setObjectName("homeBrandIcon")
        self.home_brand_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.home_brand_icon.setFixedSize(50, 50)
        self.home_brand_icon.setPixmap(
            self.windowIcon().pixmap(46, 46)
        )
        self.home_heading = QLabel(APP_DISPLAY_NAME)
        self.home_heading.setObjectName("heading")
        self.home_heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        intro = QLabel("把声音变成可读、可定位的文字")
        intro.setObjectName("secondaryText")
        intro.setAlignment(Qt.AlignmentFlag.AlignCenter)
        home_header_layout.addWidget(
            self.home_brand_icon, alignment=Qt.AlignmentFlag.AlignHCenter
        )
        home_header_layout.addWidget(self.home_heading)
        home_header_layout.addWidget(intro)
        initial_content_layout.addWidget(self.home_header)
        initial_content_layout.addSpacing(4)

        self.drop_area_reveal = QWidget()
        drop_area_reveal_layout = QVBoxLayout(self.drop_area_reveal)
        drop_area_reveal_layout.setContentsMargins(0, 0, 0, 0)
        self.drop_area = DropArea()
        self.drop_area.file_selected.connect(self.set_source)
        self.drop_area.link_requested.connect(self._show_link_dialog)
        self.drop_area.source_cleared.connect(self._clear_source)
        drop_area_reveal_layout.addWidget(self.drop_area)
        initial_content_layout.addWidget(self.drop_area_reveal)
        self.home_footer = QWidget()
        home_footer_layout = QVBoxLayout(self.home_footer)
        home_footer_layout.setContentsMargins(0, 0, 0, 0)
        home_footer_layout.setSpacing(12)
        programme_buttons = QHBoxLayout()
        for programme in BBC_PROGRAMMES:
            button = PointerButton(f"BBC · {programme.title}")
            button.setObjectName("softButton")
            button.clicked.connect(lambda checked=False, item=programme: self._show_bbc_catalog(item))
            programme_buttons.addWidget(button)
        home_footer_layout.addLayout(programme_buttons)

        initial_content_layout.addWidget(self.home_footer)
        initial_layout.addWidget(
            self.initial_content, 0, Qt.AlignmentFlag.AlignHCenter
        )
        initial_layout.addStretch()
        self.page_stack.addWidget(self.initial_page)

        self.source_edit = QLineEdit(self)
        self.source_edit.setVisible(False)

        # Configuration state: one focused column after the source is selected.
        self.workspace_page = QWidget()
        workspace_layout = QVBoxLayout(self.workspace_page)
        workspace_layout.setContentsMargins(0, 0, 0, 0)
        workspace_layout.addStretch()

        self.control_panel = QFrame()
        self.control_panel.setObjectName("controlPanel")
        self.control_panel.setFixedWidth(760)
        control_layout = QVBoxLayout(self.control_panel)
        control_layout.setContentsMargins(24, 22, 24, 22)
        control_layout.setSpacing(13)

        self.config_title = QLabel("准备转写")
        self.config_title.setObjectName("workspaceHeading")
        self.config_intro = QLabel("确认素材和转写设置，然后开始处理。")
        self.config_intro.setObjectName("secondaryText")
        control_layout.addWidget(self.config_title)
        control_layout.addWidget(self.config_intro)
        control_layout.addSpacing(3)

        source_card = QFrame()
        source_card.setObjectName("sourceCard")
        source_layout = QVBoxLayout(source_card)
        source_layout.setContentsMargins(12, 11, 12, 10)
        source_layout.setSpacing(4)
        source_header = QHBoxLayout()
        self.workspace_source_name = QLabel()
        self.workspace_source_name.setObjectName("sourceName")
        self.workspace_source_name.setWordWrap(True)
        remove_source = PointerButton("更换")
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
        settings_layout.setSpacing(12)
        settings_title = QLabel("转写设置")
        settings_title.setObjectName("sectionTitle")
        settings_layout.addWidget(settings_title)

        settings_grid = QGridLayout()
        settings_grid.setContentsMargins(0, 0, 0, 0)
        settings_grid.setHorizontalSpacing(24)
        settings_grid.setVerticalSpacing(6)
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
        self.speaker_count.setObjectName("speakerCount")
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

        settings_grid.setRowMinimumHeight(6, 8)
        output_name_label = QLabel("输出文件名（可选）")
        self.output_name_edit = QLineEdit()
        self.output_name_edit.setAccessibleName("输出文件名")
        self.output_name_edit.setPlaceholderText("自动使用原文件名或视频标题")
        self.output_name_edit.textChanged.connect(self._validate_output_name)
        self.output_name_edit.textEdited.connect(self._mark_output_name_edited)
        self.output_name_hint = QLabel("留空时自动命名；请勿填写 .txt 等扩展名。")
        self.output_name_hint.setObjectName("tertiaryText")
        self.output_name_error = QLabel()
        self.output_name_error.setObjectName("errorText")
        self.output_name_error.setVisible(False)
        settings_grid.addWidget(output_name_label, 7, 0, 1, 2)
        settings_grid.addWidget(self.output_name_edit, 8, 0, 1, 2)
        settings_grid.addWidget(self.output_name_hint, 9, 0, 1, 2)
        settings_grid.addWidget(self.output_name_error, 10, 0, 1, 2)
        settings_grid.setRowMinimumHeight(11, 8)

        output_row = QHBoxLayout()
        output_row.setContentsMargins(0, 0, 0, 0)
        self.output_edit = QLineEdit(self)
        self.output_edit.setVisible(False)
        self.output_summary = QLabel()
        self.output_summary.setObjectName("outputSummary")
        self.output_summary.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.choose_output = PointerButton("更改…")
        self.choose_output.setObjectName("linkButton")
        self.choose_output.setFlat(True)
        self.choose_output.clicked.connect(self.choose_output_dir)
        output_row.addWidget(self.output_summary, 1)
        output_row.addWidget(self.choose_output)
        output_widget = QWidget()
        output_widget.setLayout(output_row)
        output_label = QLabel("保存位置")
        settings_grid.addWidget(output_label, 12, 0, 1, 2)
        settings_grid.addWidget(output_widget, 13, 0, 1, 2)
        self.keep_audio_only_check = QCheckBox("仅保留音频")
        self.keep_audio_only_check.setToolTip("声迹保存用于听读的音频副本，原视频仍在原位置。")
        self.keep_audio_only_check.hide()
        settings_grid.addWidget(self.keep_audio_only_check, 14, 0, 1, 2)
        settings_layout.addLayout(settings_grid)
        control_layout.addWidget(self.settings_box)
        control_layout.addStretch()

        self.start_button = PointerButton("开始转写")
        self.start_button.setObjectName("startButton")
        self.start_button.setDefault(True)
        self.start_button.setAutoDefault(True)
        self.start_button.setMinimumWidth(104)
        self.start_button.setEnabled(False)
        self.start_button.clicked.connect(self.start_transcription)

        self.cancel_setup_button = PointerButton("取消")
        self.cancel_setup_button.setObjectName("secondaryButton")
        self.cancel_setup_button.setMinimumWidth(88)
        self.cancel_setup_button.clicked.connect(self._clear_source)

        self.cancel_button = PointerButton("停止转写")
        self.cancel_button.setObjectName("taskAction")
        self.cancel_button.setVisible(False)
        self.cancel_button.clicked.connect(self.cancel_transcription)

        self.progress = QProgressBar()
        self.progress.setFixedHeight(5)
        self.progress.setRange(0, 0)
        self.progress.setVisible(False)

        self.status_label = QLabel("准备转写")
        self.status_label.setObjectName("feedbackText")
        self.status_label.setWordWrap(True)
        self.status_label.setVisible(False)
        control_layout.addWidget(self.status_label)

        action_row = QHBoxLayout()
        action_row.addStretch()
        action_row.setSpacing(10)
        action_row.addWidget(self.cancel_setup_button)
        action_row.addWidget(self.start_button)
        control_layout.addLayout(action_row)

        workspace_layout.addWidget(
            self.control_panel, 0, Qt.AlignmentFlag.AlignHCenter
        )
        workspace_layout.addStretch()

        self.open_output_button = PointerButton("在 Finder 中显示")
        self.open_output_button.setObjectName("taskAction")
        self.open_output_button.setVisible(False)
        self.open_output_button.clicked.connect(self.open_output_dir)

        self.stage_timeline = QLabel()
        self.stage_timeline.setObjectName("stageTimeline")
        self.stage_timeline.setWordWrap(True)
        self.log_edit = QPlainTextEdit()
        self.log_edit.setObjectName("taskLog")
        self.log_edit.setReadOnly(True)
        self.log_edit.setPlaceholderText("开始后将在这里显示处理状态…")
        self.page_stack.addWidget(self.workspace_page)

        self.execution_page = QFrame()
        self.execution_page.setObjectName("executionPanel")
        panel_layout = QVBoxLayout(self.execution_page)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(0)
        panel_heading = QLabel("转写任务")
        panel_heading.setObjectName("taskPanelHeading")
        panel_layout.addWidget(panel_heading)
        self.task_pages = QStackedWidget()
        panel_layout.addWidget(self.task_pages, 1)
        self.empty_task_page = QLabel("暂无转写任务")
        self.empty_task_page.setObjectName("taskEmpty")
        self.empty_task_page.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.task_pages.addWidget(self.empty_task_page)
        self.task_details = QWidget()
        execution_layout = QVBoxLayout(self.task_details)
        execution_layout.setContentsMargins(16, 12, 16, 12)
        execution_layout.setSpacing(9)

        self.execution_source_name = QLabel()
        self.execution_source_name.setObjectName("sourceName")
        self.execution_source_name.setTextFormat(Qt.TextFormat.PlainText)
        self.execution_source_name.setWordWrap(True)
        self.execution_title = QLabel("正在准备")
        self.execution_title.setObjectName("sectionTitle")
        self.execution_title.setWordWrap(True)
        self.execution_description = QLabel("请保持应用运行；所有语音识别均在本机完成。")
        self.execution_description.setObjectName("secondaryText")
        self.execution_description.setTextFormat(Qt.TextFormat.PlainText)
        self.execution_description.setWordWrap(True)
        self.execution_config_summary = QLabel()
        self.execution_config_summary.setObjectName("tertiaryText")
        self.execution_config_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.execution_config_summary.setWordWrap(True)
        execution_layout.addWidget(self.execution_source_name)
        execution_layout.addWidget(self.execution_title)
        execution_layout.addWidget(self.execution_description)
        execution_layout.addWidget(self.execution_config_summary)
        execution_layout.addWidget(self.progress)
        execution_layout.addWidget(self.stage_timeline)

        self.back_to_settings_button = PointerButton("调整设置")
        self.back_to_settings_button.setObjectName("taskAction")
        self.back_to_settings_button.setVisible(False)
        self.back_to_settings_button.clicked.connect(self._return_to_settings)
        self.new_task_button = PointerButton("转写其他文件")
        self.new_task_button.setObjectName("taskAction")
        self.new_task_button.setVisible(False)
        self.new_task_button.clicked.connect(self._show_new_transcription)
        execution_actions = QGridLayout()
        execution_actions.setSpacing(6)
        left_aligned = Qt.AlignmentFlag.AlignLeft
        execution_actions.addWidget(self.cancel_button, 0, 0, 1, 2, left_aligned)
        execution_actions.addWidget(self.back_to_settings_button, 0, 0, alignment=left_aligned)
        execution_actions.addWidget(self.new_task_button, 0, 1, alignment=left_aligned)
        execution_actions.addWidget(self.open_output_button, 1, 0, 1, 2, left_aligned)
        execution_actions.setColumnStretch(2, 1)
        execution_layout.addLayout(execution_actions)

        self.task_queue_heading = QLabel("排队中")
        self.task_queue_heading.setObjectName("taskSectionHeading")
        self.task_queue_heading.hide()
        execution_layout.addWidget(self.task_queue_heading)
        self.task_queue = QListWidget()
        self.task_queue.setObjectName("taskQueue")
        self.task_queue.setAccessibleName("排队中的转写任务")
        self.task_queue.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.task_queue.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.task_queue.hide()
        execution_layout.addWidget(self.task_queue)

        log_title = QLabel("处理记录")
        log_title.setObjectName("taskSectionHeading")
        execution_layout.addWidget(log_title)
        execution_layout.addWidget(self.log_edit, 1)
        self.task_pages.addWidget(self.task_details)
        self.task_splitter.addWidget(self.execution_page)
        self.task_splitter.setStretchFactor(0, 1)
        self.execution_page.hide()
        if self._integrated_mac_title_bar:
            self._register_mac_divider(self.task_splitter)

        # Completed state: read the transcript and navigate the original audio.
        self.reader_page = QFrame()
        library_layout = QHBoxLayout(self.reader_page)
        library_layout.setContentsMargins(0, 0, 0, 0)
        self.reader_stack = QStackedWidget()
        library_layout.addWidget(self.reader_stack)
        welcome = QLabel("选择一条转写记录开始听读")
        welcome.setObjectName("secondaryText")
        welcome.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.reader_stack.addWidget(welcome)
        self.reader_content = QFrame()
        self.reader_content.setObjectName("readerContent")
        self.reader_stack.addWidget(self.reader_content)
        reader_layout = QVBoxLayout(self.reader_content)
        reader_layout.setContentsMargins(0, 18, 0, 8)
        reader_layout.setSpacing(0)
        reader_controls = QVBoxLayout()
        reader_controls.setContentsMargins(22, 0, 22, 8)
        reader_controls.setSpacing(9)
        reader_layout.addLayout(reader_controls)

        self.reader_title = ReaderTitleButton("转写结果")
        self.reader_title.setObjectName("readerTitle")
        self.reader_description = QLabel()
        self.reader_description.setObjectName("secondaryText")
        self.reader_description.setWordWrap(True)
        self.reader_description.hide()
        reader_heading = QHBoxLayout()
        reader_heading.addWidget(self.reader_title)
        reader_heading.addStretch(1)
        reader_controls.addLayout(reader_heading)
        reader_controls.addWidget(self.reader_description)

        self.reader_play_button = PointerButton("播放此记录")
        self.reader_play_button.setObjectName("readerPlayButton")
        self.reader_play_button.clicked.connect(self._play_preview)
        reader_actions = WrappingActions()
        self.learning_status_button = PointerButton("学习状态")
        self.learning_status_button.setObjectName("readerAction")
        self.learning_status_button.setStyleSheet(
            "QPushButton::menu-indicator { image: none; width: 0; height: 0; }"
        )
        self.learning_status_button.setIconSize(QSize(8, 8))
        status_menu = QMenu(self.learning_status_button)
        self.learning_status_actions = {}
        for status, label in listening_status.LABELS.items():
            action = status_menu.addAction(label)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, value=status: self._set_learning_status(value))
            self.learning_status_actions[status] = action
        self.learning_status_button.setMenu(status_menu)
        self.learning_status_button.hide()
        self.translation_button = PointerButton("翻译本篇")
        self.translation_button.setObjectName("readerAction")
        self.translation_button.clicked.connect(self._translate_preview)
        self.translation_button.hide()
        reader_actions.addWidget(self.translation_button)
        self.favorites_button = PointerButton("收藏 (0)")
        self.favorites_button.setObjectName("readerAction")
        self.favorites_button.setCheckable(True)
        self.favorites_button.setIcon(reader_outline_icon((
            (8, 1.3), (10.1, 5.7), (15, 6.4), (11.4, 9.8), (12.3, 14.6),
            (8, 12.3), (3.7, 14.6), (4.6, 9.8), (1, 6.4), (5.9, 5.7),
        )))
        self.favorites_button.setIconSize(QSize(16, 16))
        chevron = QPixmap(20, 20)
        chevron.setDevicePixelRatio(2)
        chevron.fill(Qt.GlobalColor.transparent)
        painter = QPainter(chevron)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        draw_disclosure_chevron(painter, QPointF(5, 5), expanded=True)
        painter.end()
        self.reader_title.setIcon(QIcon(chevron))
        self.reader_title.setIconSize(QSize(10, 10))
        reader_more_menu = QMenu(self.reader_title)
        self.reader_title.setMenu(reader_more_menu)
        self.bbc_resource_actions = {}
        for key, label in (
            ("worksheet_url", "BBC 练习题"), ("transcript_url", "英文原稿"),
            ("video_url", "视频"), ("url", "BBC 单集页面"),
        ):
            action = reader_more_menu.addAction(label)
            action.triggered.connect(
                lambda checked=False, item=action: QDesktopServices.openUrl(item.data())
            )
            action.setVisible(False)
            self.bbc_resource_actions[key] = action
        self.reader_resource_separator = reader_more_menu.addSeparator()
        self.reader_resource_separator.setVisible(False)
        self.reader_output_action = reader_more_menu.addAction("在 Finder 中显示", self._open_reader_output_dir)
        self.reader_output_action.setEnabled(False)
        reader_controls.addLayout(reader_actions)
        self.translation_status = QLabel()
        self.translation_status.setObjectName("secondaryText")
        self.translation_status.setWordWrap(True)
        self.translation_status.hide()
        reader_controls.addWidget(self.translation_status)

        self.transcript_list = SelectableSubtitles()
        self.transcript_list.setObjectName("transcriptList")
        self.transcript_list.setViewportMargins(22, 0, 12, 0)
        self.transcript_list.setWordWrap(True)
        self.transcript_list.setSelectionMode(
            QListWidget.SelectionMode.SingleSelection
        )
        self.transcript_list.itemClicked.connect(self._on_transcript_item_clicked)
        self.transcript_list.text_clicked.connect(self._on_transcript_text_clicked)
        self.transcript_list.mark_requested.connect(self._mark_selection)
        self.transcript_list.favorite_requested.connect(self._favorite_selection)
        self.transcript_list.word_lookup_requested.connect(self._open_transcript_word)
        self.transcript_list.selection_finished.connect(self._on_transcript_selection_finished)
        self.transcript_list.manual_scroll.connect(self._pause_transcript_follow)
        self.transcript_list.scroll_finished.connect(self._schedule_transcript_follow)
        self._transcript_marks: list[list[dict[str, object]]] = []
        self._displayed_transcript_marks: list[list[dict[str, object]]] | None = None
        self._transcript_favorites: list[list[dict]] = []

        self.marks_button = PointerButton("标记 (0)")
        self.marks_button.setObjectName("readerAction")
        self.marks_button.setCheckable(True)
        self.marks_button.setIcon(reader_outline_icon(((3.5, 2), (12.5, 2), (12.5, 14), (8, 11), (3.5, 14))))
        self.marks_button.setIconSize(QSize(16, 16))
        self.chapters_button = PointerButton("章节")
        self.chapters_button.setObjectName("readerAction")
        self.chapters_menu = QMenu(self.chapters_button)
        self.chapters_menu.aboutToShow.connect(self._update_chapter_menu)
        self.chapters_button.setMenu(self.chapters_menu)
        self.chapters_button.hide()
        reader_heading.addWidget(self.chapters_button)
        reader_heading.addWidget(self.learning_status_button)
        reader_heading.addWidget(self.favorites_button)
        reader_heading.addWidget(self.marks_button)
        self.return_to_playback_button = PointerButton("回到播放位置")
        self.return_to_playback_button.setObjectName("returnToPlayback")
        self.return_to_playback_button.clicked.connect(self._return_to_playback)
        self.return_to_playback_button.hide()
        self.marks_panel = QFrame()
        self.marks_panel.setMinimumWidth(244)
        self.marks_panel.setMaximumWidth(300)
        marks_layout = QVBoxLayout(self.marks_panel)
        marks_layout.setContentsMargins(0, 0, 0, 0)
        marks_layout.setSpacing(8)
        scope_layout = QHBoxLayout()
        scope_label = QLabel("播放范围")
        scope_label.setObjectName("secondaryText")
        self.mark_scope = CleanComboBox()
        self.mark_scope.addItem("仅听标记", False)
        self.mark_scope.addItem("听所在整句", True)
        self.mark_scope.setCurrentIndex(int(self.settings.value("markWholeSentence", False, type=bool)))
        self.mark_scope.currentIndexChanged.connect(
            lambda _: self.settings.setValue("markWholeSentence", self.mark_scope.currentData())
        )
        self.mark_scope.setAccessibleName(scope_label.text())
        scope_label.setBuddy(self.mark_scope)
        scope_layout.addWidget(scope_label)
        scope_layout.addWidget(self.mark_scope)
        scope_layout.addStretch(1)
        marks_layout.addLayout(scope_layout)
        mark_options = QHBoxLayout()
        mark_options.setSpacing(6)
        mark_count_label = QLabel("单句播放次数")
        mark_count_label.setObjectName("secondaryText")
        repeat_field = QFrame()
        repeat_field.setObjectName("markRepeatField")
        repeat_field.setFixedSize(44, 28)
        repeat_layout = QHBoxLayout(repeat_field)
        repeat_layout.setContentsMargins(2, 1, 2, 1)
        self.mark_repeat_count = QSpinBox()
        self.mark_repeat_count.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.mark_repeat_count.setFrame(False)
        repeat_editor = self.mark_repeat_count.lineEdit()
        repeat_editor.setFrame(False)
        repeat_editor.setStyleSheet("""
            QLineEdit {
                color: #30343a; background: transparent; border: none; padding: 0; font-size: 12px;
            }
            QLineEdit:disabled { color: #858991; }
        """)
        self.mark_repeat_count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.mark_repeat_count.setRange(1, 99)
        self.mark_repeat_count.setValue(self.settings.value("markRepeatCount", 3, type=int))
        self.mark_repeat_count.setAccessibleName(mark_count_label.text())
        self.mark_repeat_count.setToolTip("输入 1 到 99，也可用上下方向键调整")
        self.mark_repeat_count.valueChanged.connect(lambda count: self.settings.setValue("markRepeatCount", count))
        repeat_layout.addWidget(self.mark_repeat_count)
        mark_count_label.setBuddy(self.mark_repeat_count)
        self.play_marks_button = PointerButton("播放所有标记")
        self.play_marks_button.setObjectName("playMarksButton")
        self.play_marks_button.setIcon(transport_icon("play", color="#34404d"))
        self.play_marks_button.setIconSize(QSize(14, 14))
        self.play_marks_button.setFixedHeight(28)
        self.play_marks_button.setEnabled(False)
        self.play_marks_button.clicked.connect(self._toggle_mark_playback)
        mark_options.addWidget(mark_count_label)
        mark_options.addWidget(repeat_field)
        mark_options.addWidget(self.play_marks_button)
        mark_options.addStretch(1)
        marks_layout.addLayout(mark_options)
        self.mark_playback_notice = QLabel()
        self.mark_playback_notice.setObjectName("secondaryText")
        self.mark_playback_notice.setWordWrap(True)
        self.mark_playback_notice.hide()
        marks_layout.addWidget(self.mark_playback_notice)
        self.marks_empty = QLabel("拖选字幕文字即可标记")
        self.marks_empty.setObjectName("secondaryText")
        self.marks_empty.setWordWrap(True)
        marks_layout.addWidget(self.marks_empty)
        self.marks_list = QListWidget()
        self.marks_list.setObjectName("transcriptMarksList")
        self.marks_list.setWordWrap(True)
        self.marks_list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.marks_list.itemClicked.connect(self._on_mark_clicked)
        self.marks_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.marks_list.customContextMenuRequested.connect(self._show_mark_menu)
        marks_layout.addWidget(self.marks_list, 1)
        self.marks_panel.hide()
        self.marks_button.toggled.connect(self.marks_panel.setVisible)
        transcript_pane = QGridLayout()
        transcript_pane.addWidget(self.transcript_list, 0, 0)
        scroll_fade = QFrame()
        scroll_fade.setObjectName("transcriptScrollFade")
        scroll_fade.setFixedHeight(25)
        scroll_fade.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        fade_overlay = QVBoxLayout()
        fade_overlay.setContentsMargins(0, 0, 8, 0)
        fade_overlay.addWidget(scroll_fade)
        fade_overlay.addStretch()
        transcript_pane.addLayout(fade_overlay, 0, 0)
        show_when_scrolled(self.transcript_list, scroll_fade)
        # Overlay the follow control so showing it leaves both columns in place.
        transcript_pane.addWidget(self.return_to_playback_button, 0, 0,
                                  Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)
        subtitles_layout = QHBoxLayout()
        subtitles_layout.setSpacing(5)
        subtitles_layout.addLayout(transcript_pane, 1)
        subtitles_layout.addWidget(self.marks_panel)
        self.favorites_panel = self._create_listening_favorites_panel()
        subtitles_layout.addWidget(self.favorites_panel)
        self.favorites_panel.hide()
        self.favorites_button.toggled.connect(self.favorites_panel.setVisible)

        def update_panel_margin() -> None:
            panel_open = self.marks_button.isChecked() or self.favorites_button.isChecked()
            subtitles_layout.setContentsMargins(0, 0, 22 if panel_open else 0, 0)

        self.marks_button.toggled.connect(
            lambda visible: visible and self.favorites_button.setChecked(False)
        )
        self.favorites_button.toggled.connect(
            lambda visible: visible and self.marks_button.setChecked(False)
        )
        self.marks_button.toggled.connect(update_panel_margin)
        self.favorites_button.toggled.connect(update_panel_margin)
        reader_layout.addLayout(subtitles_layout, 1)

        self.playing_title = ElidedLabel("未载入音频")
        self.playing_title.setObjectName("secondaryText")
        self.playing_title.hide()
        self.reader_play_button.hide()
        self.repeat_status_label = QLabel()
        self.repeat_status_label.setObjectName("repeatStatus")
        self.repeat_status_label.hide()
        playback_context = QHBoxLayout()
        playback_context.addWidget(self.playing_title, 1)
        playback_context.addWidget(self.reader_play_button)
        playback_context.addWidget(self.repeat_status_label, 0, Qt.AlignmentFlag.AlignRight)

        self.play_button = PointerButton()
        self.play_button.setObjectName("playButton")
        self.play_button.setFixedSize(30, 30)
        self.play_button.setIcon(transport_icon("play"))
        self.play_button.setIconSize(QSize(16, 16))
        self.play_button.setAccessibleName("播放")
        self.play_button.setToolTip("播放/暂停（空格键）")
        self.play_button.setEnabled(False)
        self.play_button.clicked.connect(self._toggle_playback)
        self.previous_sentence_button = self._make_sentence_button("上一句", -1)
        self.next_sentence_button = self._make_sentence_button("下一句", 1)
        self.current_time_label = QLabel("00:00")
        self.current_time_label.setObjectName("playerTime")
        self.player_slider = QSlider(Qt.Orientation.Horizontal)
        self.player_slider.setObjectName("playerProgress")
        self.player_slider.setFixedHeight(24)
        self.player_slider.setMinimumWidth(56)
        self.player_slider.setRange(0, 0)
        self.player_slider.setAccessibleName("播放进度")
        self.player_slider.sliderMoved.connect(self.media_player.setPosition)
        self.player_slider.sliderPressed.connect(self._on_seek_started)
        self.player_slider.sliderReleased.connect(self._on_seek_finished)
        self.duration_label = QLabel("00:00")
        self.duration_label.setObjectName("playerTime")
        transcript_scrollbar = self.transcript_list.verticalScrollBar()
        transcript_scrollbar.valueChanged.connect(self._update_return_to_playback)
        transcript_scrollbar.rangeChanged.connect(self._update_return_to_playback)
        self.playback_settings_button = QToolButton()
        self.playback_settings_button.setObjectName("playerSettings")
        self.playback_settings_button.setFixedSize(28, 26)
        self.playback_settings_button.setIcon(transport_icon("settings"))
        self.playback_settings_button.setIconSize(QSize(16, 16))
        self.playback_settings_button.setAccessibleName("播放设置")
        self.playback_settings_button.setToolTip("播放设置")
        self.playback_settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.playback_settings_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        playback_settings = QMenu(self.playback_settings_button)
        playback_settings.addAction(self.play_from_word_action)
        self.playback_settings_button.setMenu(playback_settings)

        self.speed_combo = PlayerOptionComboBox()
        self.speed_combo.addItems(PLAYBACK_SPEEDS.keys())
        self.speed_combo.setCurrentText("1.0×")
        self.speed_combo.setFixedSize(64, 26)
        self.speed_combo.setAccessibleName("播放速度")
        self.speed_combo.setToolTip("播放速度")
        self.speed_combo.currentTextChanged.connect(self._on_speed_changed)
        self.repeat_combo = PlayerOptionComboBox()
        self.repeat_combo.addItems(SEGMENT_REPEAT_COUNTS.keys())
        self.repeat_combo.setCurrentText("1 遍")
        self.repeat_combo.setFixedSize(58, 26)
        self.repeat_combo.setAccessibleName("每段播放次数")
        self.repeat_combo.setToolTip("每段播放次数")
        self.repeat_combo.currentTextChanged.connect(self._on_repeat_count_changed)

        transport = QHBoxLayout()
        transport.setSpacing(2)
        transport.addWidget(self.previous_sentence_button)
        transport.addWidget(self.play_button)
        transport.addWidget(self.next_sentence_button)
        timeline = QHBoxLayout()
        timeline.setSpacing(7)
        timeline.addWidget(self.current_time_label)
        timeline.addWidget(self.player_slider, 1)
        timeline.addWidget(self.duration_label)
        options = QHBoxLayout()
        options.setSpacing(4)
        options.addWidget(self.speed_combo)
        options.addWidget(self.repeat_combo)
        options.addWidget(self.playback_settings_button)
        content_layout.addWidget(PlayerPanel(
            playback_context, timeline, transport, options, self.library_splitter.handle(1),
        ))
        self.play_pause_shortcut = QShortcut(
            QKeySequence(Qt.Key.Key_Space), self.reader_page
        )
        self.play_pause_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self.play_pause_shortcut.setAutoRepeat(False)
        self.play_pause_shortcut.activated.connect(self._toggle_playback)
        self.history_play_pause_shortcut = QShortcut(
            QKeySequence(Qt.Key.Key_Space), self.library.record_list
        )
        self.history_play_pause_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        self.history_play_pause_shortcut.setAutoRepeat(False)
        self.history_play_pause_shortcut.activated.connect(self._toggle_playback)
        self.page_stack.addWidget(self.reader_page)
        self.all_favorites_page = self._create_all_listening_favorites_page()
        self.page_stack.addWidget(self.all_favorites_page)
        self.page_stack.setCurrentWidget(self.reader_page)
        self.page_stack.currentChanged.connect(self._update_reader_playback_context)

        self._set_stage_state("ready")

        self.setStyleSheet(
            """
            QMainWindow { background: #fafaf9; }
            QMainWindow[macSplitBackground="true"] { background: transparent; }
            QWidget#macTitleBar QPushButton#sidebarToggle { background: transparent; }
            QWidget#macTitleBar QPushButton#sidebarToggle:hover { background: #e6f0f8; }
            QToolButton#workspaceButton {
                background: transparent; color: #536270; border: 1px solid transparent;
                border-radius: 9px; font-size: 11px; padding: 3px 0;
            }
            QToolButton#workspaceButton:hover { background: rgba(32, 73, 100, 13); }
            QToolButton#workspaceButton:checked { background: rgba(45, 114, 160, 28); color: #1c5883; }
            QToolButton#workspaceButton:focus { border-color: #7daed6; }
            QWidget#workspaceRail { border-right: 1px solid rgba(43, 58, 68, 20); }
            QMainWindow[macSplitBackground="true"] QWidget#workspaceRail { border: none; }
            QLabel#notesHeading { color: #202831; font-size: 17px; font-weight: 600; padding: 0 3px 3px; }
            QPushButton#notesRefresh {
                background: transparent; color: #626262; border: 1px solid transparent;
                border-radius: 5px; padding: 3px 6px; font-size: 11px;
            }
            QPushButton#notesRefresh:hover { background: rgba(0,0,0,12); }
            QPushButton#notesRefresh:focus { border-color: #929292; }
            QLineEdit#notesSearch {
                background: rgba(255,255,255,106); color: #333; border: 1px solid rgba(0,0,0,22);
                border-radius: 7px; padding: 5px 8px; font-size: 12px;
            }
            QLineEdit#notesSearch:focus { border-color: #929292; }
            QTreeWidget#notesList, QTreeWidget#notesContents {
                background: transparent; border: none; outline: none;
                color: #292929; font-size: 13px;
            }
            QTreeWidget#notesList::item, QTreeWidget#notesContents::item { height: 28px; }
            QTextBrowser#notesPreview { background: white; border: none; color: #25272a; font-size: 14px; }
            QLabel#heading { color: #1d1d1f; font-size: 25px; font-weight: 600; }
            QLabel#workspaceHeading { color: #1d1d1f; font-size: 22px; font-weight: 600; }
            QLabel#secondaryText { color: #696c72; font-size: 12px; }
            QLabel#tertiaryText { color: #858991; font-size: 11px; }
            QLabel#privacyNote {
                color: #596b78; background: #f2f7fa; border-radius: 8px;
                padding: 5px 10px; font-size: 11px;
            }
            QLabel#errorText { color: #c62828; font-size: 12px; }
            QLabel#feedbackText {
                color: #4a6578; background: #edf6fc; border-radius: 8px;
                padding: 8px 10px; font-size: 12px;
            }
            QLabel#sectionTitle { color: #2d2e31; font-size: 14px; font-weight: 600; }
            QLabel#dropTitle { color: #1d1d1f; font-size: 17px; font-weight: 600; }
            QLabel#selectedIcon {
                color: #2787e3; background: #e8f3fc; border-radius: 16px;
                font-size: 27px; font-weight: 500;
            }
            QLabel#selectedIcon { font-size: 22px; }
            QLabel#sourceName { color: #1d1d1f; font-size: 14px; font-weight: 600; }
            QLabel#stageTimeline {
                color: #555b62; font-size: 12px;
            }
            QLabel#outputSummary {
                color: #55575c; background: #f7f9fb; border-radius: 8px;
                padding: 7px 10px;
            }
            QFrame#controlPanel {
                background: rgba(255,255,255,0.88); border: 1px solid #e6ebef;
                border-radius: 16px;
            }
            QFrame#executionPanel { background: #fbfbfb; border: none; }
            QLabel#taskPanelHeading {
                color: #202831; font-size: 16px; font-weight: 600;
                padding: 12px 16px 9px; border-bottom: 1px solid #e6e6e6;
            }
            QLabel#taskEmpty { color: #696c72; font-size: 12px; padding: 13px 16px; }
            QLabel#taskSectionHeading {
                color: #4a5057; font-size: 12px; font-weight: 600;
                padding-top: 6px; border-top: 1px solid #e6e6e6;
            }
            QListWidget#taskQueue { color: #30343a; background: transparent; border: none; }
            QListWidget#taskQueue::item { padding: 4px 2px; min-height: 17px; }
            QPlainTextEdit#taskLog {
                color: #535960; background: transparent; border: 1px solid transparent;
                border-radius: 5px; padding: 0 2px; font-size: 12px;
            }
            QPlainTextEdit#taskLog:focus { border-color: #b7c1cc; }
            QFrame#sourceCard {
                background: #f7f9fb; border: 1px solid #e8edf1; border-radius: 10px;
            }
            QFrame#playerPanel, QFrame#playerPanelEdge {
                background: #f7f8fa; border: none; border-top: 1px solid #e1e5ea;
            }
            QFrame#readerContent { background: #fff; border: none; }
            QPushButton#readerTitle {
                color: #202325; background: transparent; border: 1px solid transparent;
                border-radius: 6px; padding: 3px 8px; font-size: 18px; font-weight: 600;
            }
            QPushButton#readerTitle:hover, QPushButton#readerTitle:pressed { background: #f0f1f2; }
            QPushButton#readerTitle:focus { border-color: #9cabb8; }
            QPushButton#readerTitle::menu-indicator { image: none; width: 0; height: 0; }
            QListWidget#transcriptList {
                color: #25272a; background: transparent; border: none; outline: none;
            }
            QFrame#transcriptScrollFade {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
                    stop:0 rgba(255,255,255,245), stop:0.45 rgba(255,255,255,165),
                    stop:1 rgba(255,255,255,0));
                border: none;
            }
            QListWidget#transcriptMarksList, QListWidget#transcriptFavoritesList {
                color: #25272a; background: rgba(255,255,255,0.82);
                border: 1px solid #e3e9ee; border-radius: 12px;
                padding: 6px; outline: none;
            }
            QListWidget#transcriptMarksList::item, QListWidget#transcriptFavoritesList::item {
                border: none; border-radius: 9px; padding: 12px 14px;
                margin: 2px 1px; font-size: 14px;
            }
            QListWidget#transcriptMarksList::item:hover, QListWidget#transcriptFavoritesList::item:hover {
                background: #f2f7fb;
            }
            QListWidget#transcriptMarksList::item:selected, QListWidget#transcriptFavoritesList::item:selected {
                color: #155d9c; background: #e3f1fc;
            }
            QLabel#historyHeading { color: #202831; font-size: 17px; font-weight: 600; padding: 0 3px 3px; }
            QPushButton#historyNewButton {
                color: #526273; background: transparent; border: none;
                border-radius: 6px; padding: 4px 7px; font-size: 12px;
            }
            QPushButton#historyNewButton:hover, QPushButton#historyNewButton:focus {
                background: #eaf0f5;
            }
            QPushButton#historyNewButton:pressed { background: #dceaf5; }
            QPushButton#historyNewButton:disabled { color: #8a949e; background: transparent; }
            QPushButton#historyDisclosure {
                text-align: left; color: #303030; background: transparent;
                border: none; padding: 0;
            }
            QLineEdit#historySearch, QComboBox#historyFilter { font-size: 12px; padding-top: 5px; padding-bottom: 5px; }
            QListWidget#historyList { background: transparent; border: none; outline: none; }
            QFrame#scrollTopSeparator { background: #e6e6e6; border: none; }
            QScrollBar { background: transparent; }
            QScrollBar:vertical { width: 8px; margin: 2px 0; }
            QScrollBar:horizontal { height: 8px; margin: 0 2px; }
            QScrollBar::handle { background: #dedfe0; border-radius: 3px; }
            QScrollBar::handle:vertical { min-height: 24px; margin: 0 1px; }
            QScrollBar::handle:horizontal { min-width: 24px; margin: 1px 0; }
            QScrollBar::handle:hover { background: #b7babd; }
            QScrollBar::handle:pressed { background: #a6aaae; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
            QScrollBar::add-page, QScrollBar::sub-page, QAbstractScrollArea::corner {
                background: transparent;
            }
            QLabel#playerTime { color: #55616e; font-size: 11px; }
            QLabel#repeatStatus {
                color: #42586e; background: #e9eef4; border-radius: 5px;
                font-size: 11px; padding: 3px 7px;
            }
            QPushButton#readerAction, QPushButton#readerPlayButton {
                color: #515960; background: transparent; border: 1px solid transparent;
                border-radius: 6px; padding: 4px 8px;
            }
            QPushButton#readerAction:hover, QPushButton#readerAction:checked,
            QPushButton#readerPlayButton:hover { background: #edf0f2; color: #232a31; }
            QPushButton#readerAction:focus, QPushButton#readerPlayButton:focus { border-color: #9cabb8; }
            QPushButton#readerAction:disabled { color: #8c9095; }
            QPushButton#sentenceButton, QToolButton#playerSettings {
                background: transparent; border: 1px solid transparent; border-radius: 7px;
            }
            QPushButton#sentenceButton:hover:enabled, QToolButton#playerSettings:hover,
            QToolButton#playerSettings:pressed { background: #e8edf2; }
            QPushButton#sentenceButton:focus, QToolButton#playerSettings:focus { border-color: #9cabb8; }
            QToolButton#playerSettings::menu-indicator { image: none; width: 0; }
            QPushButton#playButton {
                background: #27333f; border: 1px solid transparent; border-radius: 15px;
            }
            QPushButton#playButton:hover { background: #3d4c5c; }
            QPushButton#playButton:focus { border-color: #778da3; }
            QPushButton#playButton:disabled { background: #b7bec4; }
            QSlider::groove:horizontal {
                background: #dce4ea; height: 5px; border-radius: 2px;
            }
            QSlider::sub-page:horizontal {
                background: #2787e3; height: 5px; border-radius: 2px;
            }
            QSlider::handle:horizontal {
                background: #2787e3; width: 14px; margin: -5px 0;
                border-radius: 7px;
            }
            QSlider#playerProgress::groove:horizontal {
                background: #dce2e8; height: 4px; border-radius: 2px;
            }
            QSlider#playerProgress::sub-page:horizontal {
                background: #597795; height: 4px; border-radius: 2px;
            }
            QSlider#playerProgress::handle:horizontal {
                background: #597795; width: 10px; margin: -3px 0; border-radius: 5px;
            }
            QSlider#playerProgress::handle:horizontal:hover,
            QSlider#playerProgress::handle:horizontal:focus { background: #354e68; }
            QGroupBox {
                color: #3a3a3c; background: rgba(255,255,255,0.78);
                border: 1px solid #e6ebef; border-radius: 13px;
                margin-top: 8px; padding-top: 7px; font-weight: 600;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 13px; padding: 0 5px; }
            QLineEdit, QComboBox, QSpinBox#speakerCount, QPlainTextEdit {
                color: #1d1d1f; background: #fbfcfd; border: 1px solid #dce2e7;
                border-radius: 8px; padding: 6px 8px; selection-background-color: #2787e3;
            }
            QComboBox { padding-right: 36px; }
            QComboBox::drop-down {
                subcontrol-origin: padding; subcontrol-position: top right;
                width: 34px; border: none;
            }
            QComboBox#playerOption {
                color: #3c4b5a; background: #edf0f4; border: 1px solid transparent;
                border-radius: 6px; padding: 0 2px 0 8px; font-size: 11px;
                combobox-popup: 0;
            }
            QComboBox#playerOption:hover, QComboBox#playerOption:on { background: #e3e9ef; }
            QComboBox#playerOption:focus { border-color: #9cabb8; }
            QComboBox#playerOption::drop-down {
                subcontrol-origin: border; subcontrol-position: center right; width: 20px;
            }
            QComboBox#playerOption::down-arrow { image: none; width: 0; height: 0; }
            QComboBox#playerOption QListView {
                color: #3c4b5a; background: #ffffff; border: 1px solid #dce2e8; padding: 2px;
                outline: none; font-size: 11px;
            }
            QComboBox#playerOption QListView::item { min-height: 23px; padding: 0 4px 0 1px; }
            QComboBox#playerOption QListView::item:selected {
                color: #263d54; background: #e3eaf3; border-radius: 4px;
            }
            QLabel#comboArrow {
                color: #34363a; background: transparent;
                font-size: 18px; font-weight: 600;
            }
            QLineEdit:focus, QComboBox:focus, QSpinBox#speakerCount:focus { border: 1px solid #2787e3; }
            QSpinBox#speakerCount:disabled { color: #9a9da3; background: #f1f3f5; }
            QFrame#markRepeatField {
                background: #f7f8f9; border: 1px solid #e1e5e9; border-radius: 6px;
            }
            QPushButton#playMarksButton, QPushButton#returnToPlayback {
                color: #41474e; background: #edf0f2; border: 1px solid transparent;
                border-radius: 6px; padding: 0 8px; font-size: 12px;
            }
            QPushButton#returnToPlayback {
                padding: 5px 9px; margin: 0 16px 8px 0; border-color: #dce2e7;
            }
            QPushButton#playMarksButton:hover:enabled, QPushButton#returnToPlayback:hover {
                background: #e4e9ed;
            }
            QPushButton#playMarksButton:pressed, QPushButton#returnToPlayback:pressed { background: #dde4ea; }
            QPushButton#playMarksButton:focus, QPushButton#returnToPlayback:focus { border-color: #9cabb8; }
            QPushButton#playMarksButton:disabled { color: #858991; background: #f4f4f5; }
            QPushButton { color: #1d1d1f; }
            QPushButton#softButton {
                color: #176fbd; background: #f3f9fe; border: 1px solid #bddcf5;
                border-radius: 8px; padding: 7px 15px; font-weight: 500;
            }
            QPushButton#softButton:hover { background: #e8f4fd; }
            QPushButton#sidebarToggle {
                background: transparent; border: 1px solid transparent; border-radius: 7px;
            }
            QPushButton#sidebarToggle:checked { background: #e6f0f8; }
            QPushButton#sidebarToggle:hover { background: #dceaf5; }
            QPushButton#sidebarToggle:focus { border-color: #7daed6; }
            QPushButton#taskToggle, QPushButton#taskAction {
                color: #41474e; background: transparent; border: 1px solid transparent;
                border-radius: 6px; padding: 3px 8px; font-size: 12px;
            }
            QPushButton#taskToggle:hover, QPushButton#taskAction:hover { background: #efeff0; }
            QPushButton#taskToggle:checked { background: #e8eaec; color: #303a45; }
            QPushButton#taskToggle:focus, QPushButton#taskAction:focus { border-color: #a4afbb; }
            QPushButton#taskAction { background: #f2f3f4; }
            QPushButton#taskAction:disabled { color: #858991; }
            QPushButton#homePrimaryButton {
                color: white; background: #2787e3; border: none;
                border-radius: 9px; padding: 8px 18px; font-weight: 600;
            }
            QPushButton#homePrimaryButton:hover { background: #1779d2; }
            QPushButton#homeSecondaryButton {
                color: #176fbd; background: #ffffff; border: 1px solid #bddcf5;
                border-radius: 9px; padding: 8px 16px; font-weight: 500;
            }
            QPushButton#homeSecondaryButton:hover { background: #f3f9fe; }
            QPushButton#backButton {
                color: #176fbd; background: #f3f9fe; border: 1px solid #bddcf5;
                border-radius: 8px; padding: 0; font-size: 19px; font-weight: 600;
            }
            QPushButton#backButton:hover { background: #e8f4fd; }
            QPushButton#secondaryButton {
                color: #34363a; background: #ffffff; border: 1px solid #d8dde2;
                border-radius: 9px; padding: 8px 17px; font-weight: 500;
            }
            QPushButton#secondaryButton:hover { background: #f4f6f8; }
            QPushButton#linkButton {
                color: #2787e3; background: transparent; border: none; padding: 5px 8px;
            }
            QPushButton#linkButton:hover { color: #176fbd; }
            QPushButton#startButton {
                color: white; background: #2787e3; border: none;
                border-radius: 9px; padding: 8px 17px; font-weight: 600;
            }
            QPushButton#startButton:hover { background: #1779d2; }
            QPushButton#startButton:disabled {
                background: #b5cde2; color: #f5f8fa;
            }
            QDialogButtonBox QPushButton,
            QPushButton#dialogPrimaryButton,
            QPushButton#dialogSecondaryButton {
                color: #34363a; background: #ffffff; border: 1px solid #d8dde2;
                border-radius: 9px; padding: 8px 17px; min-height: 18px; font-weight: 500;
            }
            QDialogButtonBox QPushButton:hover,
            QPushButton#dialogSecondaryButton:hover { background: #f4f6f8; }
            QDialogButtonBox QPushButton:focus { border-color: #2787e3; }
            QDialogButtonBox QPushButton:disabled,
            QPushButton#dialogSecondaryButton:disabled {
                color: #757b82; background: #f3f5f7; border-color: #e2e6ea;
            }
            QDialogButtonBox QPushButton:default,
            QPushButton#dialogPrimaryButton {
                color: white; background: #2787e3; border-color: #2787e3;
            }
            QDialogButtonBox QPushButton:default:hover,
            QPushButton#dialogPrimaryButton:hover {
                background: #1779d2; border-color: #1779d2;
            }
            QDialogButtonBox QPushButton:default:disabled,
            QPushButton#dialogPrimaryButton:disabled {
                background: #b5cde2; border-color: #b5cde2; color: #f5f8fa;
            }
            QPushButton:flat { color: #2787e3; }
            QProgressBar { border: none; background: #e6eaee; border-radius: 2px; }
            QProgressBar::chunk { background: #597795; border-radius: 2px; }
            QLabel#dialogTitle { color: #1d1d1f; font-size: 19px; font-weight: 600; }
            QLabel#dialogNote {
                color: #4a6578; background: #edf6fc; border-radius: 8px;
                padding: 9px; font-size: 12px;
            }
            """
        )

    def _build_workspace_navigation(self, outer: QVBoxLayout) -> None:
        self._workspace_stack = QStackedWidget()
        self._workspace_stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self._compact_vocabulary = False
        self._wide_workspace_width = self.width()
        self.vocabulary_context = VocabularyContext(
            VocabularyStore(self.history_store.path.parent / "vocabulary.sqlite3"), self.settings,
        )
        self._browser_favorite_ids = {}
        self._notes_workspace = (
            NotesWorkspace(CLOUD_ROOT / "英语笔记", vocabulary=self.vocabulary_context)
            if QApplication.platformName() == "cocoa" else None
        )
        self.vocabulary_workspace = VocabularyWorkspace(self.vocabulary_context)
        self.vocabulary_workspace.play_requested.connect(self.media_player.pause)
        self.vocabulary_workspace.lookup_mode_changed.connect(self._sync_workspace_width)
        self.dictionary_workspace = DictionaryLookupWorkspace(self.vocabulary_context)
        self.vocabulary_workspace.register_detail(self.dictionary_workspace.detail)
        self.dictionary_workspace.play_requested.connect(self.media_player.pause)
        self.reader_word_dialog: WordDetailDialog | None = None
        if self._notes_workspace is not None:
            self._notes_workspace.word_lookup_requested.connect(self._open_note_word)
            self.vocabulary_workspace.favorite_changed.connect(self._notes_workspace.refresh_favorite_highlights)
        self._workspace_buttons = QButtonGroup(self)
        rail = self._workspace_rail = QWidget()
        rail.setObjectName("workspaceRail")
        rail.setFixedWidth(58)
        layout = QVBoxLayout(rail)
        layout.setContentsMargins(7, 8, 7, 0)
        layout.setSpacing(5)
        for key, label, page in (
            ("notes", "笔记", self._notes_workspace),
            ("listening", "听力", self.library_splitter),
            ("vocabulary", "背单词", self.vocabulary_workspace),
            ("dictionary", "查词", self.dictionary_workspace),
        ):
            if page is None:
                continue
            if self._integrated_mac_title_bar:
                self._register_mac_divider(page)
            self._workspace_stack.addWidget(page)
            button = QToolButton()
            button.setObjectName("workspaceButton")
            button.setProperty("workspace", key)
            button.setText(label)
            button.setToolTip(label)
            button.setAccessibleName(label)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIcon(workspace_icon(key))
            button.setIconSize(QSize(19, 19))
            button.setFixedSize(44, 44)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setCheckable(True)
            self._workspace_buttons.addButton(button, self._workspace_stack.indexOf(page))
            layout.addWidget(button)
        layout.addStretch()
        workspaces = QHBoxLayout()
        workspaces.setContentsMargins(0, 0, 0, 0)
        workspaces.setSpacing(0)
        workspaces.addWidget(rail)
        workspaces.addWidget(self._workspace_stack, 1)
        outer.addLayout(workspaces, 1)
        self._workspace_buttons.idClicked.connect(self._workspace_stack.setCurrentIndex)
        self._workspace_stack.currentChanged.connect(self._workspace_changed)
        self._workspace_stack.setCurrentWidget(self.library_splitter)
        self._workspace_buttons.button(self._workspace_stack.currentIndex()).setChecked(True)
        if QApplication.platformName() == "cocoa":
            QApplication.instance().applicationStateChanged.connect(self._refresh_browser_favorites)

    def _refresh_browser_favorites(self, state) -> None:
        if state != Qt.ApplicationState.ApplicationActive:
            return
        store = self.vocabulary_context.store
        try:
            current = {word: id_ for word, id_, _, _ in store.browser_favorites()}
            changed = {
                word: store.is_favorite(word)
                for word in current.keys() | self._browser_favorite_ids.keys()
                if current.get(word) != self._browser_favorite_ids.get(word)
            }
        except (OSError, sqlite3.Error):
            return
        if changed:
            self.vocabulary_workspace.refresh_external_favorites(changed)
            if self._workspace_stack.currentWidget() is self.dictionary_workspace:
                self.dictionary_workspace.refresh_favorites()
            if self._notes_workspace is not None and self._workspace_stack.currentWidget() is self._notes_workspace:
                self._notes_workspace.refresh_favorite_highlights()
        self._browser_favorite_ids = current

    def _set_workspace_margins(self, *, listening: bool) -> None:
        left, top = (0, 0) if self._integrated_mac_title_bar else (16, 14)
        bottom = 0 if listening else 14
        self.centralWidget().layout().setContentsMargins(left, top, 0, bottom)

    def _workspace_changed(self, index: int) -> None:
        self._workspace_buttons.button(index).setChecked(True)
        page = self._workspace_stack.currentWidget()
        listening = page is self.library_splitter
        self._set_workspace_margins(listening=listening)
        if listening:
            self._refresh_library()
        self.library_toggle.setVisible(listening)
        if hasattr(self, "reader_play_button"):
            self._update_reader_playback_context()
        else:
            self.header_title.setVisible(listening)
        self.task_button.setVisible(listening)
        if page is self.vocabulary_workspace:
            self.vocabulary_workspace.ensure_loaded()
        else:
            self.vocabulary_workspace.stop_playback()
        if page is self.dictionary_workspace:
            self.dictionary_workspace.ensure_loaded()
        else:
            self.dictionary_workspace.stop_playback()
        if self.vocabulary_workspace.word_dialog is not None:
            self.vocabulary_workspace.word_dialog.close()
        if self.reader_word_dialog is not None:
            self.reader_word_dialog.close()
        if page is self._notes_workspace:
            self._notes_workspace.ensure_loaded()
            self._notes_workspace.refresh_favorite_highlights()
        self._sync_workspace_width()
        if self._integrated_mac_title_bar:
            self._align_mac_title()

    def _open_transcript_word(self, word: str, position: QPoint, sentence: str, timestamp_ms: int) -> None:
        source: FavoriteSource = {"kind": "transcript", "title": self.reader_title.fullText()}
        if self._preview_key:
            source["path"] = self._preview_key
        if timestamp_ms >= 0:
            source["timestamp_ms"] = timestamp_ms
        if url := self.bbc_resource_actions["url"].data():
            source["url"] = url.toString()
        self._open_reader_word(word, position, sentence, source=source)

    def _open_note_word(self, word: str, position: QPoint) -> None:
        source = self._notes_workspace.lookup_source(word) if self._notes_workspace is not None else None
        self._open_reader_word(word, position, source.get("sentence", "") if source else "", source=source)

    def _open_reader_word(
        self, word: str, position: QPoint, sentence: str = "", *, source: FavoriteSource | None = None,
    ) -> None:
        if self.reader_word_dialog is None:
            self.reader_word_dialog = WordDetailDialog(self.vocabulary_context, self)
            self.vocabulary_workspace.register_detail(self.reader_word_dialog.detail)
            self.reader_word_dialog.detail.play_requested.connect(self.media_player.pause)
        dialog = self.reader_word_dialog
        dialog.open_word(word, None, None, None, sentence=sentence, favorite_source=source)
        screen = QApplication.screenAt(position) or QApplication.primaryScreen()
        if screen is None:
            dialog.move(position + QPoint(12, 12))
            return
        available = screen.availableGeometry()
        frame = dialog.frameGeometry()
        margin = 12
        x = position.x() + margin
        y = position.y() + margin
        if x + frame.width() > available.right() + 1:
            x = position.x() - frame.width() - margin
        if y + frame.height() > available.bottom() + 1:
            y = position.y() - frame.height() - margin
        x = max(available.left(), min(x, available.right() - frame.width() + 1))
        y = max(available.top(), min(y, available.bottom() - frame.height() + 1))
        dialog.move(x, y)

    def _sync_workspace_width(self) -> None:
        compact = (
            self._workspace_stack.currentWidget() is self.vocabulary_workspace
            and self.vocabulary_workspace.uses_external_lookup()
        )
        if compact == self._compact_vocabulary:
            return
        self._compact_vocabulary = compact
        can_resize = not (self.isMaximized() or self.isFullScreen())
        geometry = self.geometry()
        if compact:
            if can_resize:
                self._wide_workspace_width = geometry.width()
            margins = self.centralWidget().layout().contentsMargins()
            chrome_width = self._workspace_rail.width() + margins.left() + margins.right()
            list_width = self.vocabulary_workspace.detail_split_sizes[0]
            min_list_width = self.vocabulary_workspace.widget(0).minimumWidth()
            self.setMinimumWidth(chrome_width + min_list_width)
            if can_resize:
                geometry.setWidth(chrome_width + max(list_width, min_list_width))
                self.setGeometry(geometry)
        else:
            self.setMinimumWidth(900)
            if can_resize:
                geometry.setWidth(self._wide_workspace_width)
                self.setGeometry(geometry)
        if self._integrated_mac_title_bar:
            self._align_mac_title()

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        if QApplication.platformName() == "cocoa":
            self._hide_mac_title_bar_separator()
            if self._integrated_mac_title_bar:
                self._align_mac_title()
        self._update_home_layout()

    def _register_mac_divider(self, splitter: SidebarSplitter) -> None:
        splitter.draw_handle_divider = False
        splitter.handle(1).installEventFilter(self)
        splitter.splitterMoved.connect(self._align_mac_title)

    def eventFilter(self, watched, event) -> bool:
        # Sample the handle after Qt applies its new geometry.
        if isinstance(watched, SidebarSplitterHandle) and event.type() in (
            QEvent.Type.Move, QEvent.Type.Show, QEvent.Type.Hide,
        ):
            QTimer.singleShot(0, self, self._align_mac_title)
        return super().eventFilter(watched, event)

    def _align_mac_title(self) -> None:
        navigation = self.library_toggle.parentWidget().layout()
        toggle_end = navigation.contentsMargins().left() + self.library_toggle.width()
        central = self.centralWidget()
        page = self._workspace_stack.currentWidget()
        listening = page is self.library_splitter
        rail_width = self._workspace_rail.width()
        rail_top = self._workspace_rail.mapTo(central, QPoint()).y()
        if self._compact_vocabulary:
            workspace_start = None
        elif listening and self.library.isHidden():
            workspace_start = rail_width
        else:
            workspace_start = page.mapTo(central, QPoint(page.divider_position(), 0)).x()
        task_divider = None
        execution_page = getattr(self, "execution_page", None)
        if listening and execution_page is not None and not execution_page.isHidden():
            task_divider = self.task_splitter.mapTo(
                central, QPoint(self.task_splitter.divider_position(), 0),
            ).x()
        title_start = self.main_area.mapTo(central, QPoint()).x() if listening else 0
        title_inset = max(10, title_start - toggle_end) if listening else 0
        self._header_title_inset.setFixedWidth(title_inset)
        title_width = (
            max(0, task_divider - toggle_end - title_inset - 12) if task_divider is not None
            else 16777215
        )
        self.header_title.setMaximumWidth(title_width)
        central.set_columns(rail_width, rail_top, workspace_start, task_divider)

    def _hide_mac_title_bar_separator(self) -> None:
        objc = _mac_objc_runtime()
        pointer = ctypes.c_void_p
        selector = objc.sel_registerName
        window = _mac_native_window(self)
        set_separator = selector(b"setTitlebarSeparatorStyle:")
        responds = ctypes.CFUNCTYPE(ctypes.c_bool, pointer, pointer, pointer)(("objc_msgSend", objc))
        if window and responds(window, selector(b"respondsToSelector:"), set_separator):
            set_style = ctypes.CFUNCTYPE(None, pointer, pointer, ctypes.c_long)(("objc_msgSend", objc))
            no_separator = 1  # NSTitlebarSeparatorStyleNone
            set_style(window, set_separator, no_separator)

    def resizeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().resizeEvent(event)
        if hasattr(self, "control_panel"):
            self._update_home_layout()

    def _update_home_layout(self) -> None:
        available_width = self.page_stack.contentsRect().width()
        if available_width > 0:
            width = min(760, available_width)
            self.initial_content.setFixedWidth(width)
            self.control_panel.setFixedWidth(width)

    @Slot()
    def _toggle_library(self) -> None:
        self._library_expanded = not self._library_expanded
        self._animate_library(self._library_expanded)
        self._update_library_toggle()

    def _animate_library(self, expanded: bool) -> None:
        previous = self._library_animation
        if previous is not None:
            previous.stop()
        elif not expanded:
            self._library_width = max(1, self.library.width())

        if expanded:
            self.library.show()
            start_width = self.library.width() if previous is not None else 0
            if previous is None:
                self.library.setMaximumWidth(0)
        else:
            start_width = self.library.width()

        animation = QPropertyAnimation(self.library, b"maximumWidth", self)
        self._library_animation = animation
        animation.setDuration(SIDEBAR_ANIMATION_MS)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.setStartValue(start_width)
        animation.setEndValue(self._library_width if expanded else 0)

        def finish() -> None:
            if self._library_animation is not animation:
                return
            if not self._library_expanded:
                self.library.hide()
            self.library.setMaximumWidth(16777215)
            self._library_animation = None
            self._update_home_layout()

        animation.finished.connect(finish)
        animation.valueChanged.connect(lambda _value: self._update_home_layout())
        animation.start()

    def _update_library_toggle(self) -> None:
        expanded = self._library_expanded
        label = "收起转写记录" if expanded else "展开转写记录"
        self.library_toggle.setChecked(expanded)
        self.library_toggle.setAccessibleName(label)
        self.library_toggle.setToolTip(label)

    @Slot(str)
    def set_source(
        self, source: str, *, bbc_episode: Episode | None = None, navigate: bool = True
    ) -> None:
        if self.thread is not None:
            return
        if navigate:
            self._clear_bbc_batch()
        self._reset_retranscription()
        self._reset_task_feedback(keep_log=not navigate)
        self.source_edit.setText(source)
        self.keep_audio_only_check.setChecked(True)
        self.keep_audio_only_check.setVisible(
            not is_url(source) and Path(source).suffix.lower() in VIDEO_EXTENSIONS
        )
        self._selected_bbc_episode = bbc_episode
        self._output_name_user_edited = False
        bbc_key = episode_key(source)
        self.output_name_edit.setReadOnly(bbc_key is not None)
        self.start_button.setText("加入听读" if bbc_key else "开始转写")
        if bbc_key:
            programme, identity = bbc_key
            title = (bbc_episode.title if bbc_episode else "") or f"BBC · {programme.title} · {identity}"
            self.workspace_source_name.setText(title)
            self.workspace_source_name.setToolTip(source)
            self.workspace_source_detail.setText("BBC 节目 · 下载音频后在本机转写")
            self.execution_source_name.setText(title)
            self.execution_source_name.setToolTip(source)
            self.output_name_edit.setText(programme.episode_folder(identity))
            self.output_name_hint.setText("按 BBC 单集编号保存，重复导入会打开已有记录。")
        elif is_url(source):
            parsed = urlparse(source)
            host = parsed.netloc.removeprefix("www.")
            identity = f"{host}{parsed.path}".rstrip("/") or "视频链接"
            self.drop_area.show_source(
                identity, "视频链接 · 需要联网下载", tooltip=source
            )
            self.workspace_source_name.setText(identity)
            self.workspace_source_name.setToolTip(source)
            self.workspace_source_detail.setText("视频链接 · 需要联网下载")
            self.execution_source_name.setText(identity)
            self.execution_source_name.setToolTip(source)
            self.output_name_edit.setText(self._default_output_name(source))
            self.output_name_hint.setText("正在获取视频名称…")
            self._load_link_title(source)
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
            kind = "视频" if path.suffix.lower() in VIDEO_EXTENSIONS else "音频"
            self.drop_area.show_source(
                path.name, f"{kind}文件 · {size_text}", tooltip=str(path)
            )
            self.workspace_source_name.setText(path.name)
            self.workspace_source_name.setToolTip(str(path))
            self.workspace_source_detail.setText(f"{kind}文件 · {size_text}")
            self.execution_source_name.setText(path.name)
            self.execution_source_name.setToolTip(str(path))
            self.output_name_edit.setText(_clean_default_output_name(path.stem) or "转写")
            self.output_name_hint.setText("已使用原文件名作为默认名称，可直接修改。")
        if navigate:
            self.page_stack.setCurrentWidget(self.workspace_page)
        self._validate_output_name(self.output_name_edit.text())

    def _default_output_name(self, source: str) -> str:
        parsed = urlparse(source)
        query = parse_qs(parsed.query)
        candidate = (query.get("v") or query.get("id") or [""])[0]
        if not candidate:
            path_parts = [part for part in parsed.path.split("/") if part]
            candidate = path_parts[-1] if path_parts else parsed.netloc
        if candidate.lower() in {"watch", "video", "videos"}:
            candidate = parsed.netloc.removeprefix("www.") or "视频转写"
        return _clean_default_output_name(candidate) or "视频转写"

    def _load_link_title(self, url: str) -> None:
        if url in self._metadata_workers:
            return
        worker = LinkMetadataWorker(url)
        worker.resolved.connect(self._apply_link_title)
        worker.failed.connect(self._on_link_title_failed)
        worker.finished.connect(
            lambda finished_url: self._metadata_workers.pop(finished_url, None)
        )
        self._metadata_workers[url] = worker
        threading.Thread(target=worker.run, daemon=True).start()

    @Slot(str, str)
    def _apply_link_title(self, url: str, title: str) -> None:
        if self.source_edit.text().strip() != url:
            return
        cleaned = _clean_default_output_name(title)
        if not cleaned:
            self._on_link_title_failed(url)
            return
        self.workspace_source_name.setText(title)
        self.workspace_source_name.setToolTip(url)
        self.execution_source_name.setText(title)
        self.execution_source_name.setToolTip(url)
        if not self._output_name_user_edited:
            self.output_name_edit.setText(cleaned)
        self.output_name_hint.setText("已使用视频标题作为默认名称，可直接修改。")

    @Slot(str)
    def _on_link_title_failed(self, url: str) -> None:
        if self.source_edit.text().strip() == url:
            self.output_name_hint.setText("未能读取视频标题，已使用视频 ID，可直接修改。")

    @Slot(str)
    def _mark_output_name_edited(self, _text: str) -> None:
        self._output_name_user_edited = True
        self.output_name_hint.setText("将使用此名称生成所有输出格式。")

    @Slot()
    def _clear_source(self) -> None:
        if self.thread is not None:
            return
        self._clear_bbc_batch()
        self._reset_retranscription()
        self.source_edit.clear()
        self.keep_audio_only_check.hide()
        self.drop_area.clear_source()
        self.start_button.setEnabled(False)
        self._reset_task_feedback()
        self._set_details_visible(False)
        self.show_history()

    @Slot()
    def _show_new_transcription(self) -> None:
        if self.thread is not None:
            return
        self._set_details_visible(False)
        self.page_stack.setCurrentWidget(self.initial_page)

    def _reset_task_feedback(self, *, keep_log: bool = False) -> None:
        if not keep_log:
            self.log_edit.clear()
        self.output_name_edit.clear()
        self._output_name_user_edited = False
        self.output_name_hint.setText("留空时自动命名；请勿填写 .txt 等扩展名。")
        self.status_label.setText("准备转写")
        self.status_label.setVisible(False)
        self.config_title.setText("准备转写")
        self.config_intro.setText("确认素材和转写设置，然后开始处理。")
        self.execution_title.setText("正在准备")
        self.execution_description.setText("请保持应用运行；所有语音识别均在本机完成。")
        self._set_stage_state("ready")
        self._task_outcome = None
        self.last_output_dir = None
        self.open_output_button.setVisible(False)
        self.back_to_settings_button.setVisible(False)
        self.new_task_button.setVisible(False)
        self._update_task_button()

    @Slot()
    def _show_link_dialog(self) -> None:
        dialog = LinkImportDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        url = dialog.url_edit.text().strip()
        if programme := catalogue_programme(url):
            self._show_bbc_catalog(programme)
        elif episode_id(url):
            self._select_bbc_episode(url)
        else:
            self.set_source(url)

    def _show_bbc_catalog(self, programme: BBCProgramme) -> None:
        dialog = self._bbc_catalog_dialogs.get(programme)
        if dialog is None:
            window = ref(self)

            def is_imported(identity: str) -> bool:
                owner = window()
                return owner is not None and owner._bbc_result(identity, programme) is not None

            dialog = BbcCatalogDialog(self, is_imported, programme)
            self._bbc_catalog_dialogs[programme] = dialog
        dialog.update_selection()
        dialog.refresh()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._prepare_bbc_selection(dialog.selected_episodes())

    def _prepare_bbc_selection(self, episodes: list[Episode]) -> None:
        if self.thread is not None:
            return
        self._clear_bbc_batch()
        if len(episodes) == 1:
            episode = episodes[0]
            self._select_bbc_episode(episode.url, episode)
            return
        pending = [episode for episode in episodes if not self._bbc_result(episode.id, episode.programme)]
        if not pending:
            return
        first, *remaining = pending
        self.set_source(first.url, bbc_episode=first)
        if remaining:
            self._bbc_batch = BbcBatch(len(pending), remaining)
            self.config_title.setText(f"准备导入 {len(pending)} 期 BBC 节目")
            self.config_intro.setText("后台预下载后续节目，按列表顺序转写，统一使用下面的设置。")
            self.start_button.setText(f"导入 {len(pending)} 期")

    def _bbc_result(self, identity: str, programme: BBCProgramme = SIX_MINUTE_ENGLISH) -> Path | None:
        folder = programme.episode_folder(identity)
        published = episode_date(identity)
        candidates = [
            Path(record.result_path) for record in self._history_catalog.values()
            if HistoryLibrary._record_date(record) == (programme.slug, published)
        ]
        candidates.extend(
            Path(record.result_path) for record in self.history_store.list_records()
            if Path(record.result_path).parent.name == folder
        )
        candidates.extend(root / folder / "transcript.json" for root in (
            Path(self.output_edit.text()).expanduser(), RECORDINGS_DIR, CLOUD_RECORDINGS_DIR
        ))
        nested = (directory / "transcript.json" for directory in cloud_package_dirs(CLOUD_ROOT, CLOUD_RECORDINGS_DIR, folder))
        visited: set[Path] = set()
        for path in chain(candidates, nested):
            if path in visited:
                continue
            visited.add(path)
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                metadata = payload.get("metadata") if isinstance(payload, dict) else None
                episode = metadata.get("bbc_episode") if isinstance(metadata, dict) else None
                if not isinstance(episode, dict) or episode.get("id") != identity:
                    continue
                if episode.get("programme", SIX_MINUTE_ENGLISH.slug) != programme.slug:
                    continue
                _, source = self._parse_transcript_payload(payload)
                if self._resolve_record_media(source, path, None):
                    return path
            except (OSError, ValueError):
                continue
        return None

    def _select_bbc_episode(self, url: str, episode: Episode | None = None) -> None:
        key = episode_key(url)
        if key and (result := self._bbc_result(key[1], key[0])):
            try:
                if self._open_existing_result_path(result):
                    indexed = next((record for record in self.history_store.list_records()
                                    if Path(record.result_path) == result.resolve()), None)
                    if not is_cloud_record_file(result) and (
                        indexed is None or self.library.cloud_folder(indexed.id) is None
                    ):
                        media = Path(self.media_player.source().toLocalFile())
                        self._sync_bbc_record_in_reader(result, media)
                        self._refresh_library()
                    return
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "无法打开 BBC 听读", str(exc))
        self.set_source(url, bbc_episode=episode)

    def _set_bbc_reader_resources(self, metadata: dict[str, object], default_title: str) -> None:
        episode = metadata.get("bbc_episode")
        episode = episode if isinstance(episode, dict) else {}
        title = episode.get("title")
        self.reader_title.setText(title if isinstance(title, str) and title.strip() else default_title)
        for key, action in self.bbc_resource_actions.items():
            url = episode.get(key)
            available = isinstance(url, str) and is_bbc_url(url)
            action.setData(QUrl(url) if available else None)
            action.setVisible(available)
        self.reader_resource_separator.setVisible(any(action.isVisible() for action in self.bbc_resource_actions.values()))

    @Slot()
    def show_history(self) -> None:
        self.page_stack.setCurrentWidget(self.reader_page)
        self._update_reader_playback_context()

    def _history_record(self, record_id: str) -> TranscriptionRecord | None:
        return self._history_catalog.get(record_id) or self.history_store.get(record_id)

    @Slot(str)
    def _play_history_record(self, record_id: str) -> None:
        self._open_history_record(record_id, autoplay=True)

    @Slot(str)
    def _open_history_record(self, record_id: str, *, autoplay: bool = False) -> None:
        previously_loaded = self._playing_key
        record = self._history_record(record_id)
        if record is None:
            self._refresh_library()
            return

        result_path = relocated_cloud_record_file(Path(record.result_path))
        if str(result_path.resolve()) == self._preview_key:
            self.show_history()
            self._sync_preview_translations()
            if autoplay and self._preview_key != previously_loaded:
                self._play_preview()
            return
        if not result_path.is_file():
            replacement, _ = QFileDialog.getOpenFileName(
                self,
                "重新选择这条记录的转写 JSON",
                str(result_path.parent),
                "转写结果 (*.json);;所有文件 (*)",
            )
            if not replacement:
                return
            result_path = Path(replacement)
        try:
            opened = self._open_existing_result_path(
                result_path, fallback_media=Path(record.media_path), title=record.title, record_id=record.id
            )
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            QMessageBox.critical(self, "无法打开转写记录", str(exc))
            return
        if opened and autoplay and self._preview_key != previously_loaded:
            self._play_preview()

    @Slot(str)
    def _request_retranscription(self, record_id: str) -> None:
        if self._close_after_cancel:
            return
        if record_id in self._retranscription_queue:
            self.statusBar().showMessage("这条记录已在重新转写队列中。", 5000)
            return
        if self.thread is None:
            self._prepare_retranscription(record_id)
            return
        if self._retranscription and self._retranscription.record_id == record_id:
            self.statusBar().showMessage("这条记录正在重新转写。", 5000)
            return
        record = self._history_record(record_id)
        if record is None:
            return
        answer = QMessageBox.question(
            self, "加入重新转写队列？",
            f"「{record.title}」轮到后会自动开始转写。"
            "转写成功后将覆盖旧稿，并重置这条记录的标记、译文和播放进度。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer == QMessageBox.StandardButton.Yes and not self._close_after_cancel:
            self._retranscription_queue.append(record_id)
            self.statusBar().showMessage(f"已将「{record.title}」加入重新转写队列。", 5000)
            self._update_task_button()
            self._start_next_retranscription()

    def _start_next_retranscription(self) -> None:
        while self.thread is None and self._retranscription_queue:
            record_id = self._retranscription_queue.popleft()
            if self._prepare_retranscription(record_id, queued=True):
                self.start_transcription(queued_retranscription=True)
        self._update_task_button()

    def _prepare_retranscription(self, record_id: str, *, queued: bool = False) -> bool:
        if self.thread is not None or (record := self._history_record(record_id)) is None:
            return False
        previous = relocated_cloud_record_file(Path(record.result_path)).resolve()
        result = previous.with_name(self._result_title(previous) + ".json")
        try:
            payload = json.loads(result.read_text(encoding="utf-8")) if result.is_file() else None
            metadata = payload.get("metadata") if isinstance(payload, dict) else None
            metadata = metadata if isinstance(metadata, dict) else {}
            media = self._resolve_record_media(metadata.get("source"), result, Path(record.media_path))
            cloud_result = None
            if payload is not None and not is_cloud_record_file(result):
                items, _ = self._parse_transcript_payload(payload)
                cache_path = self.translation_cache.path_for(items, metadata.get("transcript_revision"))
                match = CloudTranslationSync.match_record(
                    result, cache_path, self.translation_cache, CLOUD_ROOT, CLOUD_RECORDINGS_DIR,
                    self._parse_transcript_payload,
                )
                if match:
                    folder, fingerprint, _ = match
                    cloud_result = next(
                        path for name in dict.fromkeys(("transcript.json", result.name))
                        if (path := folder / name).is_file() and sha256(path.read_bytes()).hexdigest() == fingerprint
                    )
                    if media is None:
                        cloud_payload = json.loads(cloud_result.read_text(encoding="utf-8"))
                        _, cloud_source = self._parse_transcript_payload(cloud_payload)
                        media = self._resolve_record_media(cloud_source, cloud_result, None)
            if media is None:
                if queued:
                    raise ValueError("找不到源音视频")
                selected, _ = QFileDialog.getOpenFileName(
                    self, "选择这条记录的源音视频", str(result.parent), MEDIA_FILTER,
                )
                if not selected:
                    return False
                media = Path(selected).resolve()
        except (OSError, ValueError, StopIteration) as exc:
            message = str(exc) or "找不到对应的 iCloud 转写稿。"
            if queued:
                skipped = f"已跳过「{record.title}」的重新转写：{message}"
                self.log_edit.appendPlainText(skipped)
                self.statusBar().showMessage(skipped, 10000)
            else:
                QMessageBox.warning(self, "无法准备重新转写", message)
            return False

        self.set_source(str(media), navigate=not queued)
        self._retranscription = Retranscription(record_id, result, previous, metadata, cloud_result)
        self.keep_audio_only_check.hide()
        self.workspace_source_name.setText(record.title)
        self.execution_source_name.setText(record.title)
        self.config_title.setText("准备重新转写")
        self.config_intro.setText("转写成功后将覆盖旧稿，并重置这条记录的标记、译文和播放进度。")
        self.output_name_edit.setReadOnly(True)
        self.output_name_edit.setText(result.stem)
        self.output_name_hint.setText("使用原转写稿的文件名和保存位置。")
        self.choose_output.setEnabled(False)
        self._update_output_summary(result.parent)
        self.dialogue_check.setChecked(True)
        self.start_button.setText("重新转写")
        return True

    def _reset_retranscription(self) -> None:
        if self._retranscription is None:
            return
        self._retranscription = None
        self.choose_output.setEnabled(True)
        self._update_output_summary(Path(self.output_edit.text()))

    @Slot(str)
    def _rename_history_record(self, record_id: str) -> None:
        record = self._history_record(record_id)
        if record is None:
            self._refresh_library()
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("修改标题")
        layout = QVBoxLayout(dialog)
        title_edit = QLineEdit(record.title)
        title_edit.setAccessibleName("记录标题")
        layout.addWidget(title_edit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
        save_button.setText("保存")
        save_button.setEnabled(bool(title_edit.text().strip()))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        title_edit.textChanged.connect(lambda text: save_button.setEnabled(bool(text.strip())))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        title_edit.setFocus()
        title_edit.selectAll()
        if dialog.exec() != QDialog.DialogCode.Accepted:
            dialog.deleteLater()
            return
        title = title_edit.text().strip()
        dialog.deleteLater()
        if not title or title == record.title:
            return

        try:
            if self.history_store.get(record_id) is None:
                self.history_store.upsert(
                    title=record.title, result_path=Path(record.result_path), media_path=Path(record.media_path),
                    record_id=record.id, created_at=record.created_at, duration_seconds=record.duration_seconds,
                    segment_count=record.segment_count, programme=record.programme, published_on=record.published_on,
                )
            updated = self.history_store.rename_title(record_id, title)
        except OSError as exc:
            QMessageBox.critical(self, "无法修改标题", str(exc))
            return
        self._refresh_library()
        if updated is not None:
            result = relocated_cloud_record_file(Path(updated.result_path)).resolve()
            self._update_record_title(result, updated.title)

    def _update_record_title(self, result: Path, title: str) -> None:
        if str(result) == self._preview_key:
            self.reader_title.setText(title)
        if str(result) == self._playing_key:
            self._set_playing_title(title)

    @Slot(str)
    def _remove_history_record(self, record_id: str) -> None:
        if record_id in self._retranscription_queue:
            self.statusBar().showMessage("这条记录正在排队等待重新转写。", 5000)
            return
        if self.thread and self._retranscription and record_id == self._retranscription.record_id:
            self.statusBar().showMessage("请等待这条记录重新转写完成。", 5000)
            return
        prompt = QMessageBox(self)
        prompt.setWindowTitle("移除转写记录？")
        prompt.setText("只会移除应用中的记录，不会删除音视频或转写结果文件。")
        remove_button = prompt.addButton(
            "移除记录", QMessageBox.ButtonRole.DestructiveRole
        )
        cancel_button = prompt.addButton(
            "取消", QMessageBox.ButtonRole.RejectRole
        )
        prompt.setDefaultButton(cancel_button)
        prompt.exec()
        if prompt.clickedButton() is not remove_button:
            return
        self.history_store.remove(record_id)
        self._refresh_library()

    def _refresh_library(self) -> None:
        indexed = self.history_store.list_records()
        folders: set[tuple[str, ...]] = set()
        packages: dict[Path, tuple[Path, list[Path]]] = {}
        packages_by_name: dict[str, list[Path]] = {}
        packages_by_content: dict[tuple[tuple[bytes, str], str], list[Path]] = {}
        for directory, package in cloud_tree(CLOUD_ROOT, CLOUD_RECORDINGS_DIR):
            if package is not None:
                packages[directory] = package
                packages_by_name.setdefault(directory.name, []).append(directory)
                result, media = package
                if identity := listening_identity(result):
                    for audio in media:
                        packages_by_content.setdefault((identity, audio.name), []).append(directory)
            elif directory != CLOUD_RECORDINGS_DIR:
                folders.add(directory.relative_to(CLOUD_RECORDINGS_DIR).parts)

        catalog: dict[str, TranscriptionRecord] = {}
        locations: dict[str, Path] = {}
        claimed: set[Path] = set()
        # A record already indexed at the package's current path takes precedence.
        indexed.sort(key=lambda record: Path(record.result_path).parent not in packages)
        for record in indexed:
            result = Path(record.result_path)
            media = Path(record.media_path)
            folder = result.parent
            package = packages.get(folder)
            if package is None:
                matches = packages_by_name.get(folder.name, ())
                if len(matches) == 1:
                    candidate = matches[0]
                    if is_cloud_record_file(result) or (
                        is_cloud_record_file(media) and media.parent.name == candidate.name
                    ):
                        folder, package = candidate, packages[candidate]
                if package is None and packages_by_content and (identity := listening_identity(result)):
                    copies = packages_by_content.get((identity, media.name), ())
                    if len(copies) == 1:
                        folder = copies[0]
                        package = packages[folder]
            if package is None:
                if not is_cloud_record_file(result) or result.is_file():
                    catalog[record.id] = record
                continue
            if folder in claimed:
                continue
            claimed.add(folder)
            locations[record.id] = folder
            cloud_result, cloud_media = package
            if not result.is_file() or folder.name != result.parent.name:
                relocated = folder / result.name
                result = relocated if is_cloud_record_file(result) and relocated.is_file() else cloud_result
            if not media.is_file():
                media = next((path for path in cloud_media if path.name == media.name), cloud_media[0])
            discovered = self._cloud_history_record(cloud_result, cloud_media)
            catalog[record.id] = replace(
                record, result_path=str(result), media_path=str(media),
                programme=record.programme or (discovered.programme if discovered else ""),
                published_on=record.published_on or (discovered.published_on if discovered else ""),
            )

        for folder, (result, media) in packages.items():
            if folder not in claimed and (record := self._cloud_history_record(result, media)) is not None:
                catalog[record.id] = record
                locations[record.id] = folder
        self._history_catalog = catalog
        for record_id in catalog.keys() - self._learning_entries.keys():
            if saved := self.settings.value(f"learningStatus/{record_id}"):
                try:
                    self._learning_entries[record_id] = listening_status.StatusEntry.from_data(json.loads(saved))
                except (TypeError, ValueError):
                    logging.warning("Invalid learning status for record %s", record_id)
        self.library.set_records(list(catalog.values()), cloud_folders=locations, folders=folders,
                                 learning_statuses=self._library_learning_statuses())
        self._update_reader_learning_status()
        self._sync_learning_statuses(repeat_if_running=True)
        self._library_marks_generation += 1
        self._load_library_mark_counts()

    def _library_learning_statuses(self) -> dict[str, str]:
        return {key: entry.status for key, entry in self._learning_entries.items()
                if key in self._history_catalog and entry.status != "unmarked"}

    def _update_reader_learning_status(self) -> None:
        record_id = next(self._preview_history_ids(), None)
        entry = self._learning_entries.get(record_id)
        status = entry.status if entry is not None else "unmarked"
        self.learning_status_button.setVisible(record_id is not None)
        self.learning_status_button.setText(f"学习状态 {listening_status.LABELS[status]}")
        self.learning_status_button.setIcon(learning_status_icon(status))
        self.learning_status_button.setAccessibleName(self.learning_status_button.text())
        for value, action in self.learning_status_actions.items():
            action.setChecked(value == status)

    def _set_learning_status(self, status: str) -> None:
        record_id = next(self._preview_history_ids(), None)
        if record_id is None:
            return
        previous = self._learning_entries.get(record_id)
        if status != (previous.status if previous is not None else "unmarked"):
            try:
                device = self.translation_cache.device_id()
            except (OSError, ValueError) as exc:
                self._update_reader_learning_status()
                self._set_reader_status(f"无法保存学习状态：{exc}")
                return
            self._save_learning_entry(record_id, listening_status.StatusEntry.change(status, device, previous))
            self.library.set_learning_statuses(self._library_learning_statuses())
            self._sync_learning_statuses(repeat_if_running=True)
        self._update_reader_learning_status()

    def _save_learning_entry(self, record_id: str, entry: listening_status.StatusEntry) -> None:
        self._learning_entries[record_id] = entry
        self.settings.setValue(f"learningStatus/{record_id}", json.dumps(entry.to_data()))

    def _sync_learning_statuses(self, *, repeat_if_running: bool = False) -> None:
        if self._learning_sync_running:
            self._learning_sync_again |= repeat_if_running
            return
        jobs = [(record_id, folder, self._learning_entries.get(record_id)) for record_id in self._history_catalog
                if (folder := self.library.cloud_folder(record_id)) is not None]
        if not jobs:
            return
        self._learning_sync_running = True
        cache = self.translation_cache

        def work() -> None:
            results = {}
            try:
                device = cache.device_id()
                for record_id, folder, local in jobs:
                    try:
                        if incoming := listening_status.synchronize(folder, device, local):
                            results[record_id] = (folder, incoming)
                    except (OSError, ValueError) as exc:
                        logging.warning("Learning status sync failed for %s: %s", folder, exc)
            except (OSError, ValueError) as exc:
                logging.warning("Learning status sync failed: %s", exc)
            finally:
                self._learning_status_ready.emit(results)

        QThreadPool.globalInstance().start(work)

    @Slot(dict)
    def _receive_learning_statuses(self, results: dict) -> None:
        self._learning_sync_running = False
        for record_id, (folder, incoming) in results.items():
            if self.library.cloud_folder(record_id) != folder:
                continue
            previous = self._learning_entries.get(record_id)
            if listening_status.latest(previous, incoming) != previous:
                self._save_learning_entry(record_id, incoming)
        self.library.set_learning_statuses(self._library_learning_statuses())
        self._update_reader_learning_status()
        if self._learning_sync_again:
            self._learning_sync_again = False
            self._sync_learning_statuses()

    def _load_library_mark_counts(self) -> None:
        if self._library_marks_running or not self._history_catalog:
            return
        generation = self._library_marks_generation
        jobs = []
        for record in self._history_catalog.values():
            path = Path(record.result_path).resolve()
            setting = self._marks_setting_for(str(path))
            legacy = [] if self.settings.contains(setting + "-migrated") else self.settings.value(setting, [], type=list)
            jobs.append((record.id, path, setting, legacy, self.library.cloud_folder(record.id)))
        self._library_marks_running = True
        cache = self.translation_cache
        root, grouped = CLOUD_ROOT, CLOUD_RECORDINGS_DIR

        def work() -> None:
            results = {}
            try:
                for record_id, path, setting, legacy, folder in jobs:
                    try:
                        items, _, metadata, _ = self._read_transcript_result(path)
                        revision = metadata.get("transcript_revision")
                        cache_path = cache.path_for(items, revision)
                        key = f"{setting}-v2/{cache_path.stem}"
                        state = cloud_marks.merge()
                        if folder is not None and (folder / "标记").is_dir():
                            match = CloudTranslationSync.match_record(
                                path, cache_path, cache, root, grouped, self._parse_transcript_payload,
                                known_folder=folder,
                            )
                            if match:
                                _, fingerprint, _ = match
                                state, _ = cloud_marks.read_directory(folder / "标记" / fingerprint, state)
                        migrated = []
                        if not (isinstance(revision, str) and revision):
                            migrated = [parts for mark in legacy if (parts := self._relative_mark_parts(mark, items))]
                        results[record_id] = (key, state, migrated)
                    except (OSError, ValueError, TypeError, KeyError, OverflowError):
                        continue
            finally:
                self._library_marks_ready.emit(generation, results)

        QThreadPool.globalInstance().start(work)

    @Slot(int, dict)
    def _apply_library_mark_counts(self, generation: int, results: dict) -> None:
        self._library_marks_running = False
        if generation != self._library_marks_generation:
            self._load_library_mark_counts()
            return
        counts = {}
        for record_id, (key, cloud_state, legacy) in results.items():
            saved = self.settings.value(key)
            if saved:
                try:
                    cloud_state = cloud_marks.merge(json.loads(saved), cloud_state)
                except (TypeError, ValueError):
                    pass
            elif legacy and not self.settings.contains(key.partition("-v2/")[0] + "-migrated"):
                cloud_state = cloud_marks.reconcile(cloud_state, cloud_marks.visible_marks(cloud_state) + legacy)
            counts[record_id] = len(cloud_marks.visible_marks(cloud_state))
        self.library.set_mark_counts(counts, replace=True)

    @staticmethod
    def _cloud_history_record(result: Path, media: list[Path]) -> TranscriptionRecord | None:
        try:
            info = result.stat()
            summary = listening_transcript(result, info.st_mtime_ns, info.st_size)
        except OSError:
            return None
        if summary is None:
            return None
        metadata = summary.metadata
        programme, published_on = programme_details(metadata)
        episode = metadata.get("bbc_episode")
        title = episode.get("title") if isinstance(episode, dict) else metadata.get("title")
        source = metadata.get("source")
        source_name = Path(source).name if isinstance(source, str) else ""
        audio = next((path for path in media if path.name == source_name), media[0])
        added = datetime.fromtimestamp(getattr(info, "st_birthtime", info.st_mtime)).astimezone().isoformat()
        return TranscriptionRecord(
            id=uuid5(NAMESPACE_URL, result.as_uri()).hex,
            title=title.strip() if isinstance(title, str) and title.strip() else result.parent.name,
            result_path=str(result), media_path=str(audio), created_at=added, last_opened_at=added,
            duration_seconds=summary.duration, segment_count=summary.segment_count,
            programme=programme, published_on=published_on,
        )

    def _register_history_record(
        self,
        result_path: Path,
        media_path: Path,
        transcript_items: list[dict[str, object]],
        metadata: dict[str, object] | None = None,
        *,
        title: str | None = None,
        record_id: str | None = None,
    ) -> TranscriptionRecord | None:
        metadata = metadata or {}
        duration = metadata.get("duration_seconds", 0.0)
        try:
            duration_seconds = float(duration)
        except (TypeError, ValueError):
            duration_seconds = 0.0
        if not duration_seconds and transcript_items:
            duration_seconds = max(float(item["end"]) for item in transcript_items)
        episode = metadata.get("bbc_episode")
        if title is None and isinstance(episode, dict):
            title = episode.get("title")
        if not isinstance(title, str) or not title.strip():
            title = self._result_title(result_path)
        try:
            programme, published_on = programme_details(metadata)
            previous = self._history_catalog.get(record_id) if record_id is not None else None
            if previous is None and record_id is None and is_cloud_record_file(result_path):
                previous = next((record for record in self._history_catalog.values()
                                 if Path(record.result_path).resolve() == result_path), None)
                if previous is not None:
                    record_id = previous.id
            record = self.history_store.upsert(
                title=title,
                result_path=result_path,
                media_path=media_path,
                duration_seconds=duration_seconds,
                segment_count=len(transcript_items),
                language=str(metadata.get("language", "")),
                model=str(metadata.get("model", "")),
                record_id=record_id,
                created_at=previous.created_at if previous else None,
                programme=programme,
                published_on=published_on,
            )
            self._refresh_library()
            return record
        except OSError as exc:
            self.log_edit.appendPlainText(f"无法保存转写记录：{exc}")
            return None

    @staticmethod
    def _result_title(result_path: Path) -> str:
        if result_path.name.endswith(".dialogue.json"):
            return result_path.name.removesuffix(".dialogue.json")
        return result_path.stem

    @Slot()
    def open_existing_result(self) -> None:
        result_file, _ = QFileDialog.getOpenFileName(
            self,
            "打开已有转写结果",
            self.output_edit.text(),
            "转写结果 (*.json);;所有文件 (*)",
        )
        if not result_file:
            return
        try:
            self._open_existing_result_path(Path(result_file))
            if hasattr(self, "_workspace_stack"):
                self._workspace_stack.setCurrentWidget(self.library_splitter)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            QMessageBox.critical(self, "无法打开转写结果", str(exc))

    @staticmethod
    def _parse_transcript_payload(
        payload: object,
    ) -> tuple[list[dict[str, object]], str | None]:
        recorded_source: str | None = None
        if isinstance(payload, dict):
            raw_items = payload.get("segments")
            metadata = payload.get("metadata")
            if isinstance(metadata, dict) and isinstance(metadata.get("source"), str):
                recorded_source = metadata["source"]
        elif isinstance(payload, list):
            raw_items = payload
        else:
            raise ValueError("这不是本应用生成的转写 JSON 文件。")

        if not isinstance(raw_items, list):
            raise ValueError("转写结果中缺少 segments 列表。")

        transcript_items: list[dict[str, object]] = []
        for index, raw_item in enumerate(raw_items, start=1):
            if not isinstance(raw_item, dict):
                raise ValueError(f"第 {index} 个文本段格式无效。")
            try:
                start = float(raw_item["start"])
                end = float(raw_item["end"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(f"第 {index} 个文本段缺少有效时间信息。") from exc
            text = str(raw_item.get("text", "")).strip()
            if not text or start < 0 or end < start:
                raise ValueError(f"第 {index} 个文本段内容或时间范围无效。")
            speaker = str(raw_item.get("speaker", "")).strip()
            prefix = f"{speaker}：" if speaker else ""
            original_text = text
            if speaker:
                text = prefix + text
            item = {"start": start, "end": end, "text": text}
            words = raw_item.get("words")
            if isinstance(words, list):
                prefix_length = utf16_length(prefix)
                item["words"] = [
                    dict(word, offset=word["offset"] + prefix_length)
                    for word in valid_word_timings(words, original_text, end)
                ]
            translation = raw_item.get("translation", "")
            if isinstance(translation, str) and translation.strip():
                item["translation"] = translation.strip()
            transcript_items.append(item)

        if not transcript_items:
            raise ValueError("转写结果中没有可显示的文本段。")
        return transcript_items, recorded_source

    @staticmethod
    def _parse_transcript_chapters(payload: object) -> tuple[TranscriptChapter, ...]:
        raw_chapters = payload.get("chapters") if isinstance(payload, dict) else None
        if not isinstance(raw_chapters, list):
            return ()
        chapters = []
        for item in raw_chapters:
            if not isinstance(item, dict):
                continue
            title = item.get("title")
            start, end = item.get("start"), item.get("end")
            if not isinstance(title, str) or not title.strip():
                continue
            if type(start) not in (int, float) or type(end) not in (int, float):
                continue
            # Keep chapter timestamps within Qt's signed millisecond range.
            if 0 <= start < end < (2**63 - 1) // 1000:
                chapters.append(TranscriptChapter(title.strip(), float(start), float(end)))
        return tuple(sorted(chapters, key=lambda chapter: chapter.start))

    @staticmethod
    def _find_recorded_media(
        recorded_source: str | None, result_path: Path
    ) -> Path | None:
        if not isinstance(recorded_source, str) or not recorded_source or is_url(recorded_source):
            return None
        source_path = Path(recorded_source).expanduser()
        candidates = [result_path.parent / source_path.name]
        if not source_path.is_absolute():
            candidates.insert(0, result_path.parent / source_path)
        for candidate in candidates:
            if candidate.is_file():
                return candidate.resolve()
        candidate = relocated_cloud_record_file(source_path)
        if candidate.is_file():
            return candidate.resolve()
        return None

    def _resolve_record_media(
        self, recorded_source: str | None, result_path: Path, fallback_media: Path | None,
    ) -> Path | None:
        media_path = self._find_recorded_media(recorded_source, result_path)
        if media_path is None and fallback_media is not None:
            candidate = relocated_cloud_record_file(fallback_media)
            if candidate.is_file():
                media_path = candidate.resolve()
        if media_path is None and is_cloud_record_file(result_path):
            candidates = [file for file in result_path.parent.iterdir()
                          if file.is_file() and file.suffix.lower() in MEDIA_EXTENSIONS]
            if len(candidates) == 1:
                media_path = candidates[0].resolve()
        return media_path

    def _read_transcript_result(
        self, result_path: Path,
    ) -> tuple[list[dict[str, object]], str | None, dict[str, object], tuple[TranscriptChapter, ...]]:
        payload = json.loads(result_path.read_text(encoding="utf-8"))
        transcript_items, recorded_source = self._parse_transcript_payload(payload)
        chapters = self._parse_transcript_chapters(payload)
        history_metadata: dict[str, object] = {}
        if isinstance(payload, dict) and isinstance(payload.get("metadata"), dict):
            history_metadata = dict(payload["metadata"])

        if recorded_source is None and result_path.name.endswith(".dialogue.json"):
            base_name = result_path.name.removesuffix(".dialogue.json") + ".json"
            base_path = result_path.with_name(base_name)
            if base_path.is_file():
                base_payload = json.loads(base_path.read_text(encoding="utf-8"))
                if isinstance(base_payload, dict):
                    chapters = chapters or self._parse_transcript_chapters(base_payload)
                    metadata = base_payload.get("metadata")
                    if isinstance(metadata, dict):
                        history_metadata = dict(metadata)
                        if isinstance(metadata.get("source"), str):
                            recorded_source = metadata["source"]
        return transcript_items, recorded_source, history_metadata, chapters

    def _open_existing_result_path(
        self, result_path: Path, *, fallback_media: Path | None = None,
        title: str | None = None, record_id: str | None = None,
    ) -> bool:
        result_path = relocated_cloud_record_file(result_path.expanduser().resolve())
        transcript_items, recorded_source, history_metadata, chapters = self._read_transcript_result(result_path)

        media_path = self._resolve_record_media(recorded_source, result_path, fallback_media)
        if media_path is None:
            selected_media, _ = QFileDialog.getOpenFileName(
                self,
                "选择这份转写对应的源音视频",
                str(result_path.parent),
                MEDIA_FILTER,
            )
            if not selected_media:
                return False
            media_path = Path(selected_media).expanduser().resolve()

        record = self._register_history_record(
            result_path,
            media_path,
            transcript_items,
            history_metadata,
            title=title,
            record_id=record_id,
        )
        if record is not None and record.title_is_custom:
            title = record.title
        self._show_record_preview(
            result_path, str(media_path), transcript_items, history_metadata, title=title, chapters=chapters,
        )
        return True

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

    @Slot(str)
    def _validate_output_name(self, text: str) -> bool:
        value = text.strip()
        error = ""
        if self._retranscription is not None:
            value = ""
        if value in {".", ".."}:
            error = "请输入有效的文件名。"
        elif any(char in value for char in "/\\:") or any(
            ord(char) < 32 for char in value
        ):
            error = "文件名不能包含 /、\\、: 或控制字符。"
        elif Path(value).suffix.lower() in {".txt", ".srt", ".vtt", ".json", ".md"}:
            error = "无需填写扩展名，应用会自动生成多种格式。"
        self.output_name_error.setText(error)
        self.output_name_error.setVisible(bool(error))
        source_ready = bool(self.source_edit.text().strip())
        running = bool(self.thread and self.thread.isRunning())
        self.start_button.setEnabled(source_ready and not error and not running)
        return not error

    @Slot(bool)
    def _set_details_visible(self, visible: bool) -> None:
        self.execution_page.setVisible(visible)
        self.task_button.setChecked(visible)
        if visible:
            width = self.task_splitter.width()
            self.task_splitter.setSizes([max(1, width - 340), 340])
        if self._integrated_mac_title_bar:
            self._align_mac_title()
        self._update_home_layout()

    @Slot()
    def _return_to_settings(self) -> None:
        if self.thread is not None:
            return
        self._set_details_visible(False)
        self.page_stack.setCurrentWidget(self.workspace_page)
        self.config_title.setText("准备重新转写")
        self.config_intro.setText(
            "转写成功后将覆盖旧稿，并重置这条记录的标记、译文和播放进度。"
            if self._retranscription else "调整设置后，可以使用当前素材重新转写。"
        )
        self.status_label.setVisible(False)
        self.open_output_button.setVisible(False)
        self.back_to_settings_button.setVisible(False)
        self.new_task_button.setVisible(False)

    def _update_execution_summary(self) -> None:
        dialogue = "区分说话人" if self.dialogue_check.isChecked() else "不区分说话人"
        output = self.output_summary.text().removeprefix("保存到 ")
        output_name = self.output_name_edit.text().strip() or "自动命名"
        self.execution_config_summary.setText(
            f"{self.model_combo.currentText()}  ·  {dialogue}  ·  "
            f"{output_name}  ·  保存到 {output}"
        )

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
            f"{preparing}\u00a0准备  ·  "
            f"{transcribing}\u00a0识别  ·  "
            f"{writing}\u00a0生成"
        )

    @Slot(str)
    def _on_stage(self, stage: str) -> None:
        self.status_label.setText(stage)
        title = stage.rstrip("…")
        if self._bbc_batch:
            if title == "正在下载 BBC 音频":
                title = "正在准备音频"
            title = f"第 {self._bbc_batch.current_number} 期 · {title}"
        self.execution_title.setText(title)
        if "准备" in stage or "下载" in stage:
            self._set_stage_state("preparing")
        elif "识别" in stage or "说话人" in stage:
            self._set_stage_state("transcribing")
        elif "替换旧稿" in stage:
            self.cancel_button.setEnabled(False)
            self.cancel_button.setText("正在替换旧稿…")
            self._set_stage_state("writing")
        elif "写入" in stage or "生成" in stage:
            self._set_stage_state("writing")

    @Slot()
    def start_transcription(
        self, *, continuing_batch: bool = False, queued_retranscription: bool = False,
    ) -> None:
        if self.thread is not None:
            return
        source = self.source_edit.text().strip()
        if not source:
            QMessageBox.information(self, "请选择文件", "请先选择音视频文件或粘贴视频网址。")
            return
        if (key := episode_key(source)) and self._bbc_result(key[1], key[0]):
            if self._bbc_batch:
                self._finish_bbc_batch_episode("complete")
            else:
                self._select_bbc_episode(source, self._selected_bbc_episode)
            return
        if not is_url(source) and not Path(source).expanduser().is_file():
            QMessageBox.warning(self, "文件不存在", "选择的文件不存在，请重新选择。")
            return
        if not self._validate_output_name(self.output_name_edit.text()):
            self.output_name_edit.setFocus()
            return

        task = self._retranscription
        output_dir = task.result.parent if task else Path(self.output_edit.text()).expanduser().resolve()
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            if self._bbc_batch and len(self._bbc_batch.remaining) + 1 < self._bbc_batch.total:
                self._bbc_batch.stopping = True
                self._on_failed(f"无法创建结果目录：{exc}")
                self._finish_bbc_batch_episode("failed")
            else:
                QMessageBox.critical(self, "无法创建目录", str(exc))
            return

        if task is None:
            self.settings.setValue("output_dir", str(output_dir))
        self._task_outcome = None
        self._update_execution_summary()
        if continuing_batch:
            self.log_edit.appendPlainText(f"\n第 {self._bbc_batch.current_number} 期 · {self.execution_source_name.text()}")
        elif queued_retranscription:
            self.log_edit.appendPlainText(f"\n重新转写 · {self.execution_source_name.text()}")
        else:
            self.log_edit.clear()
        if is_url(source):
            self.log_edit.appendPlainText("正在联网下载链接内容；转写将在本机完成。")
        else:
            self.log_edit.appendPlainText("准备开始，本次转写全部在本机完成。")
        self.start_button.setEnabled(False)
        self.start_button.setText("正在转写…")
        self.start_button.setVisible(False)
        self.cancel_button.setVisible(True)
        self.cancel_button.setText("停止批量导入" if self._bbc_batch else "停止转写")
        self.remove_source_button.setEnabled(False)
        self.settings_box.setEnabled(False)
        self.progress.setVisible(True)
        self.open_output_button.setVisible(False)
        self.status_label.setText("正在处理…")
        self.status_label.setVisible(False)
        self.execution_title.setText("正在准备")
        self.execution_description.setText("请保持应用运行；所有语音识别均在本机完成。")
        self.back_to_settings_button.setVisible(False)
        self.new_task_button.setVisible(False)
        self._set_stage_state("preparing")
        self.new_transcription_button.setEnabled(False)
        if not continuing_batch and not queued_retranscription:
            self.show_history()

        speakers = None
        if self.dialogue_check.isChecked() and not self.auto_speakers.isChecked():
            speakers = self.speaker_count.value()

        batch = self._bbc_batch
        episode = self._selected_bbc_episode if episode_id(source) else None
        download = batch.prepare_download(episode) if batch and episode else None
        if batch:
            self.execution_title.setText(f"第 {batch.current_number} 期 · 正在准备")
            self._update_bbc_batch_progress()
            self._bbc_progress_timer.start()

        self.thread = QThread(self)
        self.worker = TranscriptionWorker(
            source=source,
            model=MODEL_LABELS[self.model_combo.currentText()],
            language=DESKTOP_LANGUAGE,
            output_dir=output_dir,
            dialogue=self.dialogue_check.isChecked(),
            speakers=speakers,
            output_name=self.output_name_edit.text().strip() or None,
            bbc_episode=episode,
            bbc_download=download,
            model_loader=batch.model_loader if batch else None,
            retranscription=task,
            keep_audio_only=(
                not self.keep_audio_only_check.isHidden() and self.keep_audio_only_check.isChecked()
            ),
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
        self._update_task_button()
        self.thread.start()

    @Slot()
    def cancel_transcription(self) -> None:
        if not self.worker or not self.thread or not self.thread.isRunning():
            return
        self.cancel_button.setEnabled(False)
        if self._bbc_batch:
            self._bbc_batch.stopping = True
        self.cancel_button.setText("正在停止…")
        self._update_task_button()
        self.status_label.setText("正在停止，请稍候…")
        self.worker.request_cancel()
        if self._bbc_batch:
            self._bbc_batch.close_downloads()
            self._bbc_progress_timer.stop()

    def _update_bbc_batch_progress(self) -> None:
        batch = self._bbc_batch
        if batch is None:
            return
        summary = f"已完成 {batch.completed} 期，共 {batch.total} 期"
        if numbers := batch.active_prefetch_numbers:
            episodes = "、".join(f"第 {number} 期" for number in numbers)
            summary += f"\n后台正在准备 {episodes}的音频"
        self.execution_description.setText(summary)
        if not batch.stopping:
            self._update_task_button()

    def _update_task_button(self) -> None:
        if self.thread is not None:
            if not self.cancel_button.isEnabled() and self.cancel_button.text() == "正在停止…":
                label = "正在停止…"
            elif batch := self._bbc_batch:
                label = f"导入中 · {batch.completed}/{batch.total}"
            else:
                label = "转写进行中"
        else:
            label = {"complete": "任务已完成", "failed": "任务失败", "cancelled": "任务已停止"}.get(
                self._task_outcome, "转写任务"
            )
        titles = [
            record.title if (record := self._history_record(record_id)) else "重新转写"
            for record_id in self._retranscription_queue
        ]
        if self._bbc_batch and not self._bbc_batch.stopping:
            titles[:0] = [episode.title for episode in self._bbc_batch.remaining]
        queued = len(titles)
        active = self.thread is not None or self._bbc_batch is not None
        count = queued + int(active)
        self.task_button.setText(f"转写任务  {count}" if count else "转写任务")
        status = f"{label} · 排队 {queued}" if queued else label
        self.task_button.setToolTip(status)
        self.task_button.setAccessibleDescription(status if status != "转写任务" else "")
        self.task_queue_heading.setVisible(bool(queued))
        self.task_queue.setVisible(bool(queued))
        if titles != [self.task_queue.item(row).text() for row in range(self.task_queue.count())]:
            self.task_queue.clear()
            for title in titles:
                item = QListWidgetItem(title)
                item.setToolTip(title)
                self.task_queue.addItem(item)
            if queued:
                self.task_queue.setFixedHeight(
                    self.task_queue.sizeHintForRow(0) * min(queued, 3)
                )
        has_tasks = active or self._task_outcome is not None or queued
        self.task_pages.setCurrentWidget(self.task_details if has_tasks else self.empty_task_page)

    def _clear_bbc_batch(self) -> None:
        self._bbc_progress_timer.stop()
        if self._bbc_batch:
            self._bbc_batch.close_downloads()
            self._bbc_batch = None

    @staticmethod
    def _format_player_time(milliseconds: int) -> str:
        total_seconds = max(0, milliseconds // 1000)
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours:
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"

    def _segment_row_at_position(self, position: int) -> int:
        row = bisect_right(self._transcript_starts, position) - 1
        if row < 0 or position > self._transcript_ends[row]:
            return -1
        return row

    def _repeat_target(self) -> int | None:
        return SEGMENT_REPEAT_COUNTS[self.repeat_combo.currentText()]

    def _update_repeat_status(self) -> None:
        if (queue := self._mark_playback) is not None:
            self.repeat_status_label.setText(
                f"标记 {queue.index + 1}/{len(queue.entries)} · 第 {queue.iteration}/{queue.count} 遍"
            )
            self.repeat_status_label.show()
            return
        target = self._repeat_target()
        if target == 1:
            text = "正常播放"
        elif target is None:
            text = f"第 {self._repeat_iteration} 遍 · 无限循环"
        else:
            text = f"第 {self._repeat_iteration} / {target} 遍"
        self.repeat_status_label.setText(text)
        self.repeat_status_label.setVisible(target != 1)

    def _reset_repeat_progress(self, row: int = -1, start: int | None = None) -> None:
        self._repeat_segment_row = row
        self._repeat_start = start
        self._repeat_iteration = 1
        self._repeat_seek_in_progress = False
        self._update_repeat_status()

    def _handle_segment_repeat(self, position: int) -> bool:
        target = self._repeat_target()
        row = self._repeat_segment_row
        if (
            target == 1
            or self._user_seeking
            or row < 0
            or row >= len(self._transcript_starts)
            or self.media_player.playbackState()
            != QMediaPlayer.PlaybackState.PlayingState
        ):
            return False

        boundary = max(
            self._transcript_starts[row],
            self._transcript_ends[row] - SEGMENT_REPEAT_TOLERANCE_MS,
        )
        if self._repeat_seek_in_progress:
            if position < boundary:
                self._repeat_seek_in_progress = False
            else:
                return True
        if position < boundary:
            return False
        if target is not None and self._repeat_iteration >= target:
            return False

        self._repeat_iteration += 1
        self._repeat_seek_in_progress = True
        self._update_repeat_status()
        self.media_player.setPosition(
            self._transcript_starts[row] if self._repeat_start is None else self._repeat_start
        )
        self.media_player.play()
        return True

    @Slot(str)
    def _on_speed_changed(self, label: str) -> None:
        self.media_player.setPlaybackRate(PLAYBACK_SPEEDS[label])

    @Slot(str)
    def _on_repeat_count_changed(self, _label: str) -> None:
        row = self._segment_row_at_position(self.media_player.position())
        self._reset_repeat_progress(row)

    @Slot()
    def _on_seek_started(self) -> None:
        self._stop_mark_playback()
        self._user_seeking = True

    @Slot()
    def _on_seek_finished(self) -> None:
        self._user_seeking = False
        row = self._segment_row_at_position(self.media_player.position())
        self._reset_repeat_progress(row)

    def _show_record_preview(
        self, result: Path, media: str, items: list[dict[str, object]],
        metadata: dict[str, object], *, title: str | None = None,
        chapters: tuple[TranscriptChapter, ...] = (),
    ) -> None:
        self._reader_output_dir = result.parent
        self.reader_output_action.setEnabled(True)
        self._set_bbc_reader_resources(metadata, self._result_title(result))
        if title is not None:
            self.reader_title.setText(title)
        self._show_transcript_result(
            media, items, record_key=str(result), source_language="en" if metadata.get("bbc_episode") else None,
            cloud_record=result, revision=metadata.get("transcript_revision"), chapters=chapters,
        )

    def _set_reader_chapters(self, chapters: tuple[TranscriptChapter, ...]) -> None:
        self._preview_chapters = chapters
        self.chapters_menu.clear()
        for chapter in chapters:
            timestamp = self._format_player_time(round(chapter.start * 1000))
            action = self.chapters_menu.addAction(f"{timestamp}    {chapter.title.replace('&', '&&')}")
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, item=chapter: self._jump_to_chapter(item))
        self.chapters_button.setVisible(bool(chapters))

    def _update_chapter_menu(self) -> None:
        loaded = self._playing_key == self._preview_key
        duration = self._player_duration if loaded else 0
        position = self.media_player.position() if loaded else -1
        actions = self.chapters_menu.actions()
        current = None
        for action, chapter in zip(actions, self._preview_chapters):
            start = round(chapter.start * 1000)
            playable = not duration or start < duration
            action.setEnabled(playable)
            if playable and start <= position < round(chapter.end * 1000):
                current = action
        for action in actions:
            action.setChecked(action is current)

    def _jump_to_chapter(self, chapter: TranscriptChapter) -> None:
        self._load_preview_audio(restore_position=False)
        position = round(chapter.start * 1000)
        if self._player_duration and position >= self._player_duration:
            return
        self._stop_mark_playback()
        self.transcript_list.cancel_selection()
        self._resume_transcript_follow()
        row = self._segment_row_at_position(position)
        self._reset_repeat_progress(row, position if row >= 0 else None)
        self._pending_seek_position = position
        self._play_after_pending_seek = False
        self._highlight_transcript_row(row, follow=False)
        scroll_row = row if row >= 0 else bisect_left(self._transcript_starts, position)
        if scroll_row < len(self._transcript_starts):
            self.transcript_list.center_playback_row(scroll_row)
        self._apply_pending_seek()

    def _show_transcript_result(
        self, media_path: str, transcript_items: list[dict[str, object]], *,
        record_key: str | None = None, source_language: str | None = None, cloud_record: Path | None = None,
        revision: object = None, chapters: tuple[TranscriptChapter, ...] = (),
    ) -> None:
        self._stop_mark_playback(pause=True)
        self._displayed_transcript_marks = None
        self.transcript_list.cancel_selection()
        self._preview_media = media_path
        self._preview_items = transcript_items
        self._preview_key = record_key or media_path
        self._set_reader_chapters(chapters)
        self._preview_revision = revision if isinstance(revision, str) and revision else None
        self._preview_source_language = source_language
        self._preview_cloud_record = cloud_record
        self._update_reader_learning_status()
        self._preview_inline_translations = {index for index, item in enumerate(transcript_items) if item.get("translation")}
        self._preview_translation_path = self.translation_cache.path_for(transcript_items, self._preview_revision) if record_key else None
        if self._preview_translation_path is not None:
            cached = self.translation_cache.read(self._preview_translation_path)
            for index, item in enumerate(transcript_items):
                if not item.get("translation") and (text := cached.get(str(index))):
                    item["translation"] = text
        self._active_transcript_row = -1
        self._transcript_following = True
        self._transcript_follow_timer.stop()
        self.transcript_list.cancel_playback_scroll()
        self.return_to_playback_button.hide()
        self.transcript_list.clear()
        for item_data in transcript_items:
            start = float(item_data["start"])
            item = QListWidgetItem(self._transcript_row_text(item_data))
            item.setData(Qt.ItemDataRole.UserRole, round(start * 1000))
            item.setData(SubtitleDelegate.source_length_role, utf16_length(str(item_data["text"]).strip()))
            self.transcript_list.addItem(item)
        key = self._marks_setting()
        saved = self.settings.value(self._mark_state_key())
        if saved:
            try:
                self._mark_state = cloud_marks.merge(json.loads(saved))
            except (TypeError, ValueError):
                self.settings.setValue(self._mark_state_key() + "-backup", saved)
                self._mark_state = cloud_marks.merge()
                self.log_edit.appendPlainText("本地标记格式异常，已备份。将尝试从 iCloud 恢复。")
        else:
            migrated_key = key + "-migrated"
            legacy = (
                [] if self._preview_revision or self.settings.contains(migrated_key)
                else self.settings.value(key, [], type=list)
            )
            migrated = [self._relative_parts(mark) for mark in legacy]
            self._mark_state = cloud_marks.reconcile(cloud_marks.merge(), list(filter(None, migrated)))
            if legacy:
                self._persist_marks()
                if self.settings.status() == QSettings.Status.NoError:
                    self.settings.setValue(migrated_key, True)
        self._show_mark_state()
        self._sync_marks()
        self._refresh_listening_favorites()

        self._set_reader_status()
        self.reader_stack.setCurrentWidget(self.reader_content)
        self._update_translation_controls()
        if self._playing_key is None:
            self._load_preview_audio()
        elif self._playing_key == self._preview_key:
            self._highlight_transcript_row(self._segment_row_at_position(self.media_player.position()))
        self.show_history()
        if cloud_record is not None:
            self._sync_preview_translations()
            self.cloud_translation_timer.start()
        else:
            self.cloud_translation_timer.stop()

    @staticmethod
    def _transcript_row_text(item: dict[str, object]) -> str:
        start = float(item["start"])
        original = f'{format_clock(start)}    {str(item["text"]).strip()}'
        translation = str(item.get("translation", "")).strip()
        return f"{original}\n{translation}" if translation else original

    def _set_reader_status(self, message: str = "") -> None:
        self.reader_description.setText(message)
        self.reader_description.setVisible(bool(message))

    def _marks_setting(self) -> str:
        return self._marks_setting_for(self._preview_key)

    @staticmethod
    def _marks_setting_for(record_key: str) -> str:
        return f"transcriptMarks/{sha256(record_key.encode()).hexdigest()}"

    def _mark_state_key(self) -> str:
        # Keep a revised transcript at the same path separate from its predecessor.
        version = self._preview_translation_path.stem if self._preview_translation_path else "local"
        return self._marks_setting() + "-v2/" + version

    def _relative_parts(self, selection):
        return self._relative_mark_parts(selection, self._preview_items)

    @staticmethod
    def _relative_mark_parts(selection, items):
        # Qt offsets include the timestamp, padding and (for translations) original.
        result = []
        for part in selection:
            row = part.get("row")
            for item in items if row is None else items[row:row + 1]:
                if round(float(item["start"]) * 1000) != part["time"]:
                    continue
                prefix = len(format_clock(float(item["start"]))) + 4
                boundary = utf16_length(str(item["text"]).strip())
                offset = part["start"] - prefix
                text = part["text"]
                if offset < boundary:
                    original = subtitle_excerpt(text, 0, boundary - offset).rstrip()
                    if original:
                        result.append(dict(time=part["time"], type="original", text=original, start=offset))
                if offset + utf16_length(text) > boundary + 1:
                    tail = subtitle_excerpt(text, max(0, boundary + 1 - offset), utf16_length(text))
                    if tail.strip():
                        start = max(0, offset - boundary - 1) + utf16_length(tail) - utf16_length(tail.lstrip())
                        result.append(dict(time=part["time"], type="translation", text=tail.strip(), start=start))
                break
        return result

    def _mark_selection(self, selection):
        if parts := self._relative_parts(selection):
            self._add_transcript_mark(parts)

    def _create_listening_favorites_panel(self) -> QFrame:
        panel = QFrame()
        panel.setMinimumWidth(244)
        panel.setMaximumWidth(300)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        self.favorites_status = QLabel()
        self.favorites_status.setObjectName("secondaryText")
        self.favorites_status.setWordWrap(True)
        layout.addWidget(self.favorites_status)
        self.favorites_list = QListWidget()
        self.favorites_list.setObjectName("transcriptFavoritesList")
        self.favorites_list.setAccessibleName("收藏")
        self.favorites_list.setWordWrap(True)
        self.favorites_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.favorites_list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.favorites_list.itemClicked.connect(self._jump_to_listening_favorite)
        self.favorites_list.itemActivated.connect(self._jump_to_listening_favorite)
        layout.addWidget(self.favorites_list, 1)
        self.remove_favorite_button = PointerButton("取消收藏")
        self.remove_favorite_button.setObjectName("readerAction")
        self.remove_favorite_button.setEnabled(False)
        self.remove_favorite_button.clicked.connect(self._remove_listening_favorite)
        self.favorites_list.currentItemChanged.connect(
            lambda item, _previous: self.remove_favorite_button.setEnabled(item is not None)
        )
        layout.addWidget(self.remove_favorite_button, alignment=Qt.AlignmentFlag.AlignRight)
        return panel

    def _refresh_listening_favorites(self) -> None:
        self.favorites_list.clear()
        self._transcript_favorites = []
        message = "还没有收藏。选中字幕后，点「收藏所选文字」。"
        try:
            if self._preview_key is not None:
                self._transcript_favorites = self.listening_favorite_store.list(self._preview_key)
        except (OSError, sqlite3.Error, ValueError):
            message = "暂时无法读取收藏。"
        for parts in self._transcript_favorites:
            timestamp = format_clock(parts[0]["time"] / 1000)
            excerpt = "\n".join(part["text"] for part in parts)
            item = QListWidgetItem(f"{timestamp}\n{excerpt}")
            item.setData(Qt.ItemDataRole.UserRole, parts)
            self.favorites_list.addItem(item)
        self.favorites_button.setText(f"收藏 ({len(self._transcript_favorites)})")
        self.favorites_status.setText(message)
        self.favorites_status.setVisible(not self._transcript_favorites)
        self.favorites_list.setVisible(bool(self._transcript_favorites))
        self._highlight_transcript_marks()

    def _favorite_selection(self, selection: list[dict]) -> None:
        if self._preview_key is None or not (parts := self._relative_parts(selection)):
            return
        try:
            self.listening_favorite_store.save(self._preview_key, parts)
        except (OSError, sqlite3.Error):
            QMessageBox.warning(self, "收藏未保存", "无法保存收藏，请重试。")
            return
        self._refresh_listening_favorites()

    def _jump_to_listening_favorite(self, item: QListWidgetItem) -> None:
        if not self._reveal_listening_favorite(item.data(Qt.ItemDataRole.UserRole)):
            self.favorites_status.setText("暂时无法定位这条收藏的字幕。")
            self.favorites_status.show()
        else:
            self.favorites_status.hide()

    def _reveal_listening_favorite(self, parts: list[dict]) -> bool:
        match = next(self._transcript_excerpt_ranges(parts, self._transcript_rows_by_time()), None)
        if match is None:
            return False
        self.transcript_list.center_playback_row(match[0])
        self._pause_transcript_follow()
        return True

    def _remove_listening_favorite(self) -> None:
        item = self.favorites_list.currentItem()
        if self._preview_key is None or item is None:
            return
        try:
            self.listening_favorite_store.remove(self._preview_key, item.data(Qt.ItemDataRole.UserRole))
        except (OSError, sqlite3.Error):
            self.favorites_status.setText("未能取消收藏，请重试。")
            self.favorites_status.show()
            return
        self._refresh_listening_favorites()

    def _create_all_listening_favorites_page(self) -> QFrame:
        page = QFrame()
        page.setObjectName("readerContent")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 18, 22, 18)
        heading = QLabel("全部收藏")
        heading.setObjectName("workspaceHeading")
        layout.addWidget(heading)
        self.all_favorites_status = QLabel()
        self.all_favorites_status.setObjectName("secondaryText")
        self.all_favorites_status.setWordWrap(True)
        layout.addWidget(self.all_favorites_status)
        self.all_favorites_list = QListWidget()
        self.all_favorites_list.setObjectName("transcriptFavoritesList")
        self.all_favorites_list.setAccessibleName("全部收藏")
        self.all_favorites_list.setWordWrap(True)
        self.all_favorites_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.all_favorites_list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.all_favorites_list.itemClicked.connect(self._open_all_listening_favorite)
        self.all_favorites_list.itemActivated.connect(self._open_all_listening_favorite)
        layout.addWidget(self.all_favorites_list, 1)
        return page

    def _show_all_listening_favorites(self) -> None:
        self.all_favorites_list.clear()
        records = {record.result_path: record.title for record in self._history_catalog.values()}
        message = "还没有收藏。选中字幕后，点「收藏所选文字」。"
        try:
            favorites = self.listening_favorite_store.list_all()
        except (OSError, sqlite3.Error, ValueError):
            favorites = []
            message = "暂时无法读取全部收藏。"
        for record_key, parts in favorites:
            title = records.get(record_key) or self._result_title(Path(record_key))
            timestamp = format_clock(parts[0]["time"] / 1000)
            excerpt = "\n".join(part["text"] for part in parts)
            item = QListWidgetItem(f"{title} · {timestamp}\n{excerpt}")
            item.setData(Qt.ItemDataRole.UserRole, (record_key, parts))
            self.all_favorites_list.addItem(item)
        self.all_favorites_status.setText(message)
        self.all_favorites_status.setVisible(not favorites)
        self.all_favorites_list.setVisible(bool(favorites))
        self.page_stack.setCurrentWidget(self.all_favorites_page)

    def _open_all_listening_favorite(self, item: QListWidgetItem) -> None:
        record_key, parts = item.data(Qt.ItemDataRole.UserRole)
        result = relocated_cloud_record_file(Path(record_key)).resolve()
        if record_key == self._preview_key or str(result) == self._preview_key:
            self.show_history()
        else:
            record = next((record for record in self._history_catalog.values()
                           if record.result_path == str(result)), None)
            try:
                if not self._open_existing_result_path(
                    result,
                    fallback_media=Path(record.media_path) if record is not None else None,
                    title=record.title if record is not None else None,
                    record_id=record.id if record is not None else None,
                ):
                    return
            except (OSError, ValueError):
                self.all_favorites_status.setText("暂时无法打开这条收藏的转写记录。")
                self.all_favorites_status.show()
                return
        if str(result) == self._preview_key and str(result) != record_key:
            try:
                self.listening_favorite_store.relocate(record_key, str(result))
            except (OSError, sqlite3.Error):
                self._set_reader_status("暂时无法更新这篇收藏的来源位置。")
            else:
                self._refresh_listening_favorites()
        if not self._reveal_listening_favorite(parts):
            self._set_reader_status("暂时无法定位这条收藏的字幕。")

    def _marks_foreground(self, state):
        if state == Qt.ApplicationState.ApplicationActive:
            self._refresh_library()
            self._sync_marks()

    def _sync_marks(self):
        if self._preview_cloud_record and self._preview_translation_path:
            folder = next((folder for record_id in self._preview_history_ids()
                           if (folder := self.library.cloud_folder(record_id)) is not None), None)
            self.mark_sync.sync(self._mark_state_key(), self._mark_state,
                                self._preview_cloud_record, self._preview_translation_path,
                                self.translation_cache, CLOUD_ROOT, CLOUD_RECORDINGS_DIR,
                                self._parse_transcript_payload, known_folder=folder)

    def _preview_history_ids(self):
        return (record.id for record in self._history_catalog.values()
                if str(Path(record.result_path).resolve()) == self._preview_key)

    def _marks_received(self, key, incoming):
        if not self._preview_key or key != self._mark_state_key():
            return
        merged = cloud_marks.merge(self._mark_state, incoming)
        if merged != self._mark_state:
            self._mark_state = merged
            self._persist_marks()
            self._show_mark_state()

    def _show_mark_state(self):
        self._transcript_marks = cloud_marks.visible_marks(self._mark_state)
        self._refresh_transcript_marks()

    @staticmethod
    def _transcript_mark_contains(outer: list, inner: list) -> bool:
        """Return whether every selected range in inner is covered by outer."""
        for inner_part in inner:
            inner_start = inner_part["start"]
            inner_end = inner_start + utf16_length(inner_part["text"])
            if not any(
                outer_part["time"] == inner_part["time"]
                and outer_part.get("type") == inner_part.get("type")
                and outer_part["start"] <= inner_start
                and outer_part["start"] + utf16_length(outer_part["text"]) >= inner_end
                and subtitle_excerpt(outer_part["text"], inner_start - outer_part["start"],
                                     inner_end - outer_part["start"]) == inner_part["text"]
                for outer_part in outer
            ):
                return False
        return True

    def _add_transcript_mark(self, parts: list) -> None:
        if any(self._transcript_mark_contains(mark, parts) for mark in self._transcript_marks):
            return
        self._transcript_marks = [
            mark for mark in self._transcript_marks
            if not self._transcript_mark_contains(parts, mark)
        ]
        self._transcript_marks.append(parts)
        self._save_transcript_marks()

    def _save_transcript_marks(self) -> None:
        self._mark_state = cloud_marks.reconcile(self._mark_state, self._transcript_marks)
        self._persist_marks()
        self._refresh_transcript_marks()
        self._sync_marks()

    def _persist_marks(self):
        self.settings.setValue(self._mark_state_key(), json.dumps(self._mark_state, ensure_ascii=False))
        self.settings.sync()
        if self.settings.status() != QSettings.Status.NoError:
            QMessageBox.warning(self, "标记未保存", "无法将标记保存到本机。")
        count = len(cloud_marks.visible_marks(self._mark_state))
        self.library.set_mark_counts({record_id: count for record_id in self._preview_history_ids()})

    def _refresh_transcript_marks(self) -> None:
        self._transcript_marks.sort(key=lambda mark: (mark[0]["time"], mark[0]["type"], mark[0]["start"]))
        if self._transcript_marks == self._displayed_transcript_marks:
            return
        self._stop_mark_playback(pause=True)
        self.mark_playback_notice.hide()
        self._displayed_transcript_marks = self._transcript_marks.copy()
        self.marks_list.clear()
        for mark in self._transcript_marks:
            excerpt = " ".join(part["text"] for part in mark)
            time = format_clock(mark[0]["time"] / 1000)
            item = QListWidgetItem(f"{time}\n{excerpt}")
            self.marks_list.addItem(item)
        self.marks_button.setText(f"标记 ({len(self._transcript_marks)})")
        self.play_marks_button.setEnabled(bool(self._transcript_marks))
        self.marks_empty.setVisible(not self._transcript_marks)
        self.marks_list.setVisible(bool(self._transcript_marks))
        self._highlight_transcript_marks()

    def _toggle_mark_playback(self) -> None:
        if self._mark_playback is not None:
            self._stop_mark_playback(pause=True)
            return
        segments_by_time = {}
        for segment in self._preview_items:
            segments_by_time.setdefault(round(float(segment["start"]) * 1000), []).append(segment)
        def resolve_spans(mark, whole_sentence):
            spans = []
            for part in mark:
                matches = [
                    bounds for segment in segments_by_time.get(part["time"], ())
                    if (bounds := marked_audio_range(part, segment, whole_sentence=whole_sentence)) is not None
                ]
                if len(matches) != 1:
                    return None
                spans.append(matches[0])
            return spans

        entries = []
        selected = self.marks_list.selectedItems()
        start_row = self.marks_list.row(selected[0]) if selected else 0
        start_index = 0
        whole_sentence = self.mark_scope.currentData()
        for row, mark in enumerate(self._transcript_marks):
            spans = resolve_spans(mark, whole_sentence)
            use_sentence = whole_sentence and spans is not None
            if spans is None and whole_sentence:
                spans = resolve_spans(mark, False)
            if not spans:
                continue
            lead_in = 0 if use_sentence else MARK_LEAD_IN_MS
            tail = 0 if use_sentence else MARK_TAIL_MS
            merged = []
            for start, end in sorted(spans):
                if merged and start - lead_in <= merged[-1][1] + tail:
                    merged[-1] = merged[-1][0], max(end, merged[-1][1])
                else:
                    merged.append((start, end))
            if row < start_row:
                start_index += 1
            entries.append(MarkPlaybackEntry(mark, merged, lead_in, tail))
        skipped = len(self._transcript_marks) - len(entries)
        self.mark_playback_notice.setText(f"{skipped} 条标记缺少精确的播放范围，已跳过。")
        self.mark_playback_notice.setVisible(skipped > 0)
        if start_index >= len(entries):
            return
        self._load_preview_audio(restore_position=False)
        self._mark_playback = MarkPlayback(entries, self.mark_repeat_count.value(), index=start_index)
        self.play_marks_button.setText("停止标记播放")
        self.play_marks_button.setIcon(transport_icon("stop"))
        self.mark_scope.setEnabled(False)
        self.mark_repeat_count.setEnabled(False)
        self._play_mark_span()

    def _play_mark_span(self) -> None:
        queue = self._mark_playback
        if queue is None:
            return
        self.marks_list.setCurrentRow(self._transcript_marks.index(queue.current.mark))
        start, _ = queue.bounds
        self._play_loaded_transcript_position(
            max(0, start - queue.current.lead_in), self._segment_row_at_position(start),
            follow=True, mark_playback=True,
        )

    def _stop_mark_playback(self, *, pause: bool = False) -> None:
        if self._mark_playback is None:
            return
        self._mark_playback = None
        self._mark_boundary_timer.stop()
        self._pending_seek_position = None
        self._play_after_pending_seek = False
        self.play_marks_button.setText("播放所有标记")
        self.play_marks_button.setIcon(transport_icon("play", color="#34404d"))
        self.mark_scope.setEnabled(True)
        self.mark_repeat_count.setEnabled(True)
        self.marks_list.setCurrentRow(-1)
        self._update_repeat_status()
        if pause:
            self.media_player.pause()

    @Slot()
    def _check_mark_boundary(self) -> None:
        queue = self._mark_playback
        if queue is None or self._pending_seek_position is not None:
            return
        _, end = queue.bounds
        end += queue.current.tail
        duration = self._player_duration
        if duration:
            end = min(end, duration)
        if (self.media_player.mediaStatus() != QMediaPlayer.MediaStatus.EndOfMedia
                and (self.media_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
                     or self.media_player.position() < end)):
            return
        self.media_player.pause()
        if queue.advance():
            self._play_mark_span()
        else:
            self._stop_mark_playback()
            self.media_player.setPosition(end)

    def _transcript_rows_by_time(self) -> dict[int, list[int]]:
        view = self.transcript_list
        rows_by_time = {}
        for row in range(view.count()):
            time = view.item(row).data(Qt.ItemDataRole.UserRole)
            rows_by_time.setdefault(time, []).append(row)
        return rows_by_time

    def _transcript_excerpt_ranges(self, parts: list[dict], rows_by_time: dict[int, list[int]]):
        view = self.transcript_list
        for part in parts:
            matches = []
            for row in rows_by_time.get(part["time"], ()):
                item = view.item(row)
                start = view._text_start(item) + part["start"]
                if part["type"] == "translation":
                    start += item.data(SubtitleDelegate.source_length_role) + 1
                end = start + utf16_length(part["text"])
                if subtitle_excerpt(item.text(), start, end) == part["text"]:
                    matches.append((row, start, end))
            if len(matches) == 1:
                yield matches[0]

    def _highlight_transcript_marks(self) -> None:
        view = self.transcript_list
        rows_by_time = self._transcript_rows_by_time()
        for excerpts, highlights in ((self._transcript_marks, view.marked_ranges),
                                    (self._transcript_favorites, view.favorite_ranges)):
            highlights.clear()
            for parts in excerpts:
                for row, start, end in self._transcript_excerpt_ranges(parts, rows_by_time):
                    highlights[row].append((start, end))
        view.viewport().update()

    def _on_mark_clicked(self, item: QListWidgetItem) -> None:
        self._stop_mark_playback(pause=True)
        self.marks_list.setCurrentItem(item)
        part = self._transcript_marks[self.marks_list.row(item)][0]
        time = part["time"]
        self._load_preview_audio(restore_position=False)
        row = self._segment_row_at_position(time)
        word_start = None
        if row >= 0 and self.play_from_word_action.isChecked() and part["type"] == "original":
            segment = self._preview_items[row]
            start = part["start"]
            end = start + utf16_length(part["text"])
            if subtitle_excerpt(str(segment["text"]).strip(), start, end) == part["text"]:
                word_start = word_playback_start(segment, start, end)
        if word_start is None:
            self._play_transcript_position(time, row)
        else:
            self._play_transcript_position(word_start, row, repeat_from_position=True)
        if row >= 0:
            self.transcript_list.scrollToItem(
                self.transcript_list.item(row), QListWidget.ScrollHint.PositionAtCenter
            )

    def _show_mark_menu(self, point) -> None:
        item = self.marks_list.itemAt(point)
        if item is None:
            return
        row = self.marks_list.row(item)
        key = self._preview_key
        mark = self._transcript_marks[row]
        menu = QMenu(self.marks_list)
        remove = menu.addAction("取消标记")
        if menu.exec(self.marks_list.viewport().mapToGlobal(point)) == remove and key == self._preview_key and mark in self._transcript_marks:
            self._transcript_marks.remove(mark)
            self._save_transcript_marks()

    def _on_transcript_selection_finished(self) -> None:
        translations = self._deferred_preview_translations
        self._deferred_preview_translations = {}
        if translations:
            self._display_synced_translations(translations)
            self._update_translation_controls()
        if (
            self._playing_key is not None
            and self._playing_key == self._preview_key
            and self._pending_seek_position is None
        ):
            self._highlight_transcript_row(self._segment_row_at_position(self.media_player.position()))
        self._schedule_transcript_follow()

    def _pause_transcript_follow(self) -> None:
        self.transcript_list.cancel_playback_scroll()
        self._transcript_following = False
        self._update_return_to_playback()
        self._schedule_transcript_follow()

    def _can_resume_transcript_follow(self) -> bool:
        return (
            not self._transcript_following
            and not self.transcript_list.browsing
            and self._playing_key is not None
            and self._playing_key == self._preview_key
            and self.media_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        )

    def _schedule_transcript_follow(self) -> None:
        self._transcript_follow_timer.stop()
        if self._can_resume_transcript_follow():
            self._transcript_follow_timer.start()

    def _auto_resume_transcript_follow(self) -> None:
        if not self._can_resume_transcript_follow():
            return
        row = self._active_transcript_row
        self._resume_transcript_follow()
        if row >= 0:
            self.transcript_list.center_playback_row(row, animated=True)

    def _update_return_to_playback(self) -> None:
        row = self._active_transcript_row
        self.return_to_playback_button.setVisible(
            not self._transcript_following
            and row >= 0
            and not self.transcript_list.playback_row_is_visible(row)
        )

    def _resume_transcript_follow(self) -> None:
        self._transcript_follow_timer.stop()
        self._transcript_following = True
        self.return_to_playback_button.hide()

    def _return_to_playback(self) -> None:
        self._resume_transcript_follow()
        if self._active_transcript_row >= 0:
            self.transcript_list.center_playback_row(self._active_transcript_row)

    @Slot()
    def _translate_preview(self) -> None:
        path = self._preview_translation_path
        if self._translation_path is not None:
            if self._translation_path == path:
                self.mac_translation.cancel()
            return
        if path is None or not mac_translation_supported():
            return
        pending = [
            {"index": index, "text": str(item["text"])}
            for index, item in enumerate(self._preview_items)
            if not item.get("translation")
        ]
        if not pending:
            return
        self._translation_path = path
        self._translation_cloud_record = self._preview_cloud_record
        self._translation_pending = {str(item["index"]) for item in pending}
        self._translation_total = len(pending)
        self._translation_cache_failed = False
        self._set_translation_status("正在准备系统翻译…")
        self.mac_translation.start({
            "sourceLanguage": self._preview_source_language,
            "sample": " ".join(str(item["text"]) for item in self._preview_items[:24]),
            "segments": pending,
        })

    @Slot(str)
    def _set_translation_status(self, text: str) -> None:
        self._translation_feedback_path = self._translation_path
        self._translation_feedback = text
        self._update_translation_controls()

    @Slot(dict)
    def _receive_translation_batch(self, translations: dict[str, str]) -> None:
        path = self._translation_path
        if path is None:
            return
        received = {
            key: text.strip() for key, text in translations.items()
            if key in self._translation_pending and isinstance(text, str) and text.strip()
        }
        if not received:
            return
        cached = self.translation_cache.read(path)
        new_entries = {key: text for key, text in received.items() if key not in cached}
        try:
            # A reply can arrive after the same segment has synced from another device.
            if new_entries:
                self.translation_cache.write(path, new_entries)
        except OSError:
            self._translation_cache_failed = True
        if path == self._preview_translation_path:
            self._display_synced_translations({key: cached.get(key, text) for key, text in received.items()})
        self._translation_pending.difference_update(received)
        if new_entries and self._translation_cloud_record is not None:
            self._sync_cloud_translations(self._translation_cloud_record, path, repeat_if_running=True)
        completed = self._translation_total - len(self._translation_pending)
        self._set_translation_status(f"正在翻译 {completed} / {self._translation_total} 段…")

    @Slot(str)
    def _finish_translation(self, error: str) -> None:
        message = error or ("部分段落未返回译文，可以补译。" if self._translation_pending else "已翻译为简体中文。")
        if self._translation_cache_failed:
            message += " 部分译文未能保存到本地。"
        self._translation_feedback_path = self._translation_path
        self._translation_feedback = message
        self._translation_path = None
        self._translation_cloud_record = None
        self._translation_pending.clear()
        self._update_translation_controls()

    def _display_synced_translations(self, translations: dict[str, str]) -> None:
        if self.transcript_list.holding_selection:
            self._deferred_preview_translations.update(translations)
            return
        changed = False
        for key, text in translations.items():
            index = int(key)
            if index in self._preview_inline_translations or not 0 <= index < len(self._preview_items):
                continue
            item = self._preview_items[index]
            if item.get("translation") != text:
                item["translation"] = text
                self.transcript_list.item(index).setText(self._transcript_row_text(item))
                changed = True
        if changed:
            self._highlight_transcript_marks()

    @Slot()
    def _sync_preview_translations(self) -> None:
        if self._preview_cloud_record is not None and self._preview_translation_path is not None:
            self._sync_cloud_translations(self._preview_cloud_record, self._preview_translation_path)

    def _sync_cloud_translations(self, record: Path, path: Path, *, repeat_if_running: bool = False) -> None:
        job = (record, path)
        if job in self._cloud_translation_running:
            if repeat_if_running:
                self._cloud_translation_repeat.add(job)
            return
        self._cloud_translation_running.add(job)
        self.cloud_translation.sync(
            record, path, self.translation_cache, CLOUD_ROOT, CLOUD_RECORDINGS_DIR, self._parse_transcript_payload
        )

    @Slot(object, object, dict)
    def _finish_cloud_translation_sync(self, record: Path, path: Path, incoming: dict[str, str]) -> None:
        job = (record, path)
        self._cloud_translation_running.discard(job)
        if incoming:
            cached = self.translation_cache.read(path)
            changed = {key: text for key, text in incoming.items() if cached.get(key) != text}
            try:
                if changed:
                    self.translation_cache.write(path, changed)
            except OSError:
                pass
            if path == self._preview_translation_path:
                self._display_synced_translations(incoming)
                self._update_translation_controls()
            if path == self._translation_path:
                self._translation_pending.difference_update(incoming)
        if job in self._cloud_translation_repeat:
            self._cloud_translation_repeat.discard(job)
            self._sync_cloud_translations(record, path)

    def _update_translation_controls(self) -> None:
        path = self._preview_translation_path
        matching_job = path is not None and path == self._translation_path
        missing = path is not None and any(not item.get("translation") for item in self._preview_items)
        self.translation_button.setVisible(mac_translation_supported() and (missing or matching_job))
        self.translation_button.setEnabled(self._translation_path is None or matching_job)
        self.translation_button.setText("取消翻译" if matching_job else "翻译本篇")
        if path is not None and path == self._translation_feedback_path:
            status = self._translation_feedback
        elif missing and self._translation_path is not None:
            status = "正在翻译另一篇逐字稿…"
        else:
            status = ""
        self.translation_status.setText(status)
        self.translation_status.setVisible(bool(status))

    def _set_playing_title(self, title: str) -> None:
        self.playing_title.setText(title)
        self.header_title.setText(title)

    def _update_reader_playback_context(self) -> None:
        showing_reader = self.page_stack.currentWidget() is self.reader_page
        self.history_play_pause_shortcut.setEnabled(showing_reader)
        showing_transcript = (
            showing_reader and self.reader_stack.currentWidget() is self.reader_content
        )
        self.header_title.setVisible(
            self._workspace_stack.currentWidget() is self.library_splitter and not showing_transcript
        )
        different_record = showing_transcript and self._preview_key != self._playing_key
        self.playing_title.setVisible(different_record)
        self.reader_play_button.setVisible(different_record)

    def _make_sentence_button(self, label: str, step: int) -> PointerButton:
        button = PointerButton()
        button.setObjectName("sentenceButton")
        button.setFixedSize(26, 26)
        button.setIcon(transport_icon("previous" if step < 0 else "next"))
        button.setIconSize(QSize(16, 16))
        button.setAccessibleName(label)
        button.setToolTip(label)
        button.setEnabled(False)
        button.clicked.connect(lambda: self._step_sentence(step))
        return button

    @staticmethod
    def _playback_position_setting(record_key: str, revision: str | None = None) -> str:
        identity = f"{record_key}\0{revision}" if revision else record_key
        return f"playbackPositions/{sha256(identity.encode()).hexdigest()}"

    def _save_playback_position(self) -> None:
        if self._playing_key is None:
            return
        position = self._pending_seek_position
        if position is None:
            if not self.media_player.isSeekable():
                return
            position = self.media_player.position()
        if self._player_duration and position >= self._player_duration:
            position = 0
        self.settings.setValue(self._playback_position_setting(self._playing_key, self._playing_revision), position)

    def _load_preview_audio(self, *, restore_position: bool = True) -> None:
        if self._preview_media is None or self._playing_key == self._preview_key:
            return
        self._save_playback_position()
        self._stop_mark_playback()
        self.media_player.stop()
        self._playing_revision = self._preview_revision
        self._set_playing_title(self.reader_title.fullText())
        self._transcript_items = self._preview_items
        self._transcript_starts = [round(float(item["start"]) * 1000) for item in self._transcript_items]
        self._transcript_ends = [round(float(item["end"]) * 1000) for item in self._transcript_items]
        self._active_transcript_row = -1
        self._pending_seek_position = None
        self._play_after_pending_seek = False
        self._user_seeking = False
        self._reset_repeat_progress()
        self._on_player_duration_changed(0)
        self.current_time_label.setText("00:00")
        source = QUrl.fromLocalFile(self._preview_media)
        if self.media_player.source() == source:
            if restore_position:
                self.media_player.setPosition(0)
            self._on_player_duration_changed(self.media_player.duration())
        else:
            self.media_player.setSource(source)
        self._playing_key = self._preview_key
        self.play_button.setEnabled(True)
        self._update_reader_playback_context()
        self.previous_sentence_button.setEnabled(bool(self._transcript_starts))
        self.next_sentence_button.setEnabled(bool(self._transcript_starts))
        if not restore_position:
            return
        position = self.settings.value(
            self._playback_position_setting(self._playing_key, self._playing_revision), 0, type=int,
        )
        if position > 0:
            self._pending_seek_position = position
            self._apply_pending_seek()

    @Slot()
    def _play_preview(self) -> None:
        self._load_preview_audio()
        if self._playing_key is not None:
            if self._pending_seek_position is not None:
                self._play_after_pending_seek = True
                self._apply_pending_seek()
                return
            if self.media_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                self._toggle_playback()

    @Slot(QListWidgetItem)
    def _on_transcript_item_clicked(self, item: QListWidgetItem) -> None:
        row = self.transcript_list.row(item)
        self._pause_transcript_follow()
        if (
            self._mark_playback is None
            and not self._preview_items[row].get("words")
            and self._playing_key == self._preview_key
            and row == self._active_transcript_row
        ):
            self._toggle_playback()
            return
        self._play_transcript_position(int(item.data(Qt.ItemDataRole.UserRole) or 0), row)

    @Slot(QListWidgetItem, int)
    def _on_transcript_text_clicked(self, item: QListWidgetItem, offset: int) -> None:
        if not self.play_from_word_action.isChecked():
            self._on_transcript_item_clicked(item)
            return
        row = self.transcript_list.row(item)
        position = word_playback_start(self._preview_items[row], offset, offset + 1)
        if position is None:
            self._on_transcript_item_clicked(item)
            return
        self._pause_transcript_follow()
        self._play_transcript_position(position, row, repeat_from_position=True)

    def _play_transcript_position(self, position: int, row: int, *, repeat_from_position: bool = False) -> None:
        self._load_preview_audio(restore_position=False)
        self._play_loaded_transcript_position(position, row, repeat_from_position=repeat_from_position)

    def _step_sentence(self, step: int) -> None:
        if self._playing_key is None or not self._transcript_starts:
            return
        position = self._pending_seek_position
        if position is None:
            position = self.media_player.position()
        if step > 0:
            row = bisect_right(self._transcript_starts, position)
        else:
            row = bisect_right(self._transcript_starts, position) - 1
            if self._segment_row_at_position(position) >= 0:
                row -= 1
        if not 0 <= row < len(self._transcript_starts):
            return
        start = self._transcript_starts[row]
        if self._player_duration and start >= self._player_duration:
            return
        if self._playing_key == self._preview_key:
            self.transcript_list.cancel_selection()
            self._resume_transcript_follow()
        self._play_loaded_transcript_position(start, row, follow=True)

    def _play_loaded_transcript_position(
        self, position: int, row: int, *, repeat_from_position: bool = False, follow: bool = False,
        mark_playback: bool = False,
    ) -> None:
        if not mark_playback:
            self._stop_mark_playback()
        self._reset_repeat_progress(row, position if repeat_from_position else None)
        self._pending_seek_position = position
        self._play_after_pending_seek = True
        if self._playing_key == self._preview_key:
            self._highlight_transcript_row(row, follow=follow)
        self._apply_pending_seek()

    @Slot()
    def _toggle_playback(self) -> None:
        if self._playing_key is None:
            return
        if self._pending_seek_position is not None:
            self._play_after_pending_seek = not self._play_after_pending_seek
            self._apply_pending_seek()
            return
        if (
            self.media_player.playbackState()
            == QMediaPlayer.PlaybackState.PlayingState
        ):
            self.media_player.pause()
            return
        if (
            self._player_duration
            and self.media_player.position() >= self._player_duration
        ):
            self._reset_repeat_progress(0 if self._transcript_starts else -1)
            self.media_player.setPosition(0)
        self.media_player.play()

    @Slot(int)
    def _on_player_position_changed(self, position: int) -> None:
        if not self.player_slider.isSliderDown():
            self.player_slider.setValue(position)
        self.current_time_label.setText(self._format_player_time(position))
        if self.chapters_menu.isVisible():
            self._update_chapter_menu()
        if self._pending_seek_position is not None:
            return
        if self._mark_playback is not None:
            return
        if self._handle_segment_repeat(position):
            return
        row = self._segment_row_at_position(position)
        if row >= 0 and row != self._repeat_segment_row:
            self._reset_repeat_progress(row)
        if self._playing_key == self._preview_key:
            self._highlight_transcript_row(row)

    def _highlight_transcript_row(self, row: int, *, follow: bool = True) -> None:
        if self.transcript_list.holding_selection or row == self._active_transcript_row:
            return
        self._active_transcript_row = row
        self.transcript_list.set_playback_row(row)
        if row >= 0 and follow and self._transcript_following:
            self.transcript_list.center_playback_row(row)
        self._update_return_to_playback()

    @Slot(int)
    def _on_player_duration_changed(self, duration: int) -> None:
        self._player_duration = max(0, duration)
        self.player_slider.setRange(0, self._player_duration)
        self.duration_label.setText(self._format_player_time(self._player_duration))

    @Slot(QMediaPlayer.PlaybackState)
    def _on_playback_state_changed(
        self, state: QMediaPlayer.PlaybackState
    ) -> None:
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.play_button.setIcon(transport_icon("pause" if playing else "play"))
        self.play_button.setAccessibleName("暂停" if playing else "播放")
        if playing and self._mark_playback is not None:
            self._mark_boundary_timer.start()
        else:
            self._mark_boundary_timer.stop()
        self._schedule_transcript_follow()

    @Slot()
    def _apply_pending_seek(self) -> None:
        if self._pending_seek_position is None:
            return
        if self.media_player.mediaStatus() not in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
            QMediaPlayer.MediaStatus.EndOfMedia,
        ):
            return
        position = self._pending_seek_position
        if self._mark_playback is not None:
            if not self.media_player.isSeekable():
                return
            duration = self.media_player.duration()
            if duration and self._mark_playback.bounds[0] >= duration:
                self._stop_mark_playback(pause=True)
                self.mark_playback_notice.setText("标记时间超出源文件范围。")
                self.mark_playback_notice.show()
                return
        self._pending_seek_position = None
        duration = self.media_player.duration()
        if self.media_player.isSeekable():
            self.media_player.setPosition(0 if duration and position >= duration else position)
        if self._play_after_pending_seek:
            self._play_after_pending_seek = False
            self.media_player.play()
            if self._mark_playback is not None:
                self._mark_boundary_timer.start()

    def _on_player_error(
        self, error: QMediaPlayer.Error, message: str
    ) -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        self._stop_mark_playback()
        self._pending_seek_position = None
        self._play_after_pending_seek = False
        error_text = f"无法播放源文件：{message or '未知错误'}"
        self.statusBar().showMessage(error_text, 8000)
        if self._playing_key == self._preview_key:
            self._set_reader_status(error_text)

    @Slot(list, str, str, list)
    def _on_completed(
        self,
        paths: list[str],
        output_dir: str,
        media_path: str,
        transcript_items: list[dict[str, object]],
    ) -> None:
        self.last_output_dir = Path(output_dir)
        self.log_edit.appendPlainText("\n转写完成：")
        for path in paths:
            self.log_edit.appendPlainText(f"• {path}")
        self.open_output_button.setVisible(True)
        self.status_label.setText("转写完成")
        self.execution_title.setText("转写完成")
        self.execution_description.setText(f"已生成 {len(paths)} 个结果文件，可以在 Finder 中查看。")
        self._task_outcome = "complete"
        self.back_to_settings_button.setVisible(True)
        self.new_task_button.setVisible(True)
        self._set_stage_state("complete")
        result_path = next(
            (
                Path(path)
                for path in paths
                if path.endswith(".json") and not path.endswith(".dialogue.json")
            ),
            None,
        )
        if self._bbc_batch and self._bbc_batch.remaining and not self._bbc_batch.stopping:
            self.back_to_settings_button.hide()
            self.new_task_button.hide()
            self.open_output_button.hide()
        if task := self._retranscription:
            self._finish_retranscription(task, Path(media_path), transcript_items)
            return
        if result_path is not None:
            metadata: dict[str, object] = {}
            chapters = ()
            try:
                payload = json.loads(result_path.read_text(encoding="utf-8"))
                chapters = self._parse_transcript_chapters(payload)
                if isinstance(payload, dict) and isinstance(
                    payload.get("metadata"), dict
                ):
                    metadata = dict(payload["metadata"])
            except (OSError, json.JSONDecodeError):
                pass
            if (
                self._preview_key is None
                and self.page_stack.currentWidget() is self.reader_page
                and (not self._bbc_batch or not self._bbc_batch.remaining)
            ):
                self._show_record_preview(result_path, media_path, transcript_items, metadata, chapters=chapters)
            mobile_media_path = Path(media_path)
            if metadata.get("bbc_episode"):
                self._sync_bbc_record_in_reader(result_path, mobile_media_path)
            else:
                try:
                    mobile_media_path = self._sync_mobile_record(
                        result_path,
                        mobile_media_path,
                        move_media=is_url(self.source_edit.text().strip()),
                    )
                    self.log_edit.appendPlainText(
                        f"• 手机听读文件已同步到 iCloud Drive/声迹/转写资料/{mobile_media_path.parent.name}"
                    )
                except OSError as exc:
                    self.log_edit.appendPlainText(f"• iCloud 手机听读副本创建失败：{exc}")
            record = self._register_history_record(
                result_path,
                mobile_media_path,
                transcript_items,
                metadata,
            )
            if record is not None and record.title_is_custom:
                self._update_record_title(result_path, record.title)

    def _finish_retranscription(
        self, task: Retranscription, media: Path, items: list[dict[str, object]],
    ) -> None:
        payload = json.loads(task.result.read_text(encoding="utf-8"))
        metadata = payload["metadata"]
        keys = {str(task.previous_result), str(task.result)}
        if task.cloud_result:
            keys.add(str(task.cloud_result))
        if self._playing_key in keys:
            self._stop_mark_playback()
            self._playing_key = None
            self.media_player.stop()
        previous_revision = task.metadata.get("transcript_revision")
        for key in keys:
            self.settings.remove(self._playback_position_setting(key))
            if isinstance(previous_revision, str) and previous_revision:
                self.settings.remove(self._playback_position_setting(key, previous_revision))
            mark_key = f"transcriptMarks/{sha256(key.encode()).hexdigest()}"
            self.settings.remove(mark_key)
            self.settings.remove(mark_key + "-v2")
            self.settings.setValue(mark_key + "-migrated", True)
        self._deferred_preview_translations.clear()
        old_record = self._history_record(task.record_id)
        title = old_record.title if old_record else None
        self._register_history_record(
            task.result, media, items, metadata, title=title, record_id=task.record_id,
        )
        self._show_record_preview(
            task.result, str(media), items, metadata, title=title, chapters=self._parse_transcript_chapters(payload),
        )
        self.execution_description.setText("已覆盖旧稿，并重置这条记录的听读状态。")

    def _sync_bbc_record_in_reader(self, result_path: Path, media_path: Path) -> None:
        viewing_result = self._preview_key == str(result_path)
        try:
            self._sync_bbc_record(result_path, media_path)
        except OSError as exc:
            if viewing_result:
                self._set_reader_status(f"可在 Mac 听读。iCloud 副本保存失败：{exc}")
            self.log_edit.appendPlainText(f"iCloud 副本保存失败：{exc}")
            if self._bbc_batch:
                self._bbc_batch.failures.append(f"{self.execution_source_name.text()}：iCloud 副本保存失败（{exc}）")
        else:
            if viewing_result:
                self._set_reader_status("已保存到 iCloud Drive。可在 iPhone 的转写记录中刷新查看。")

    @staticmethod
    def _sync_bbc_record(result_path: Path, media_path: Path) -> None:
        if not CLOUD_ROOT.parent.is_dir():
            raise OSError("未找到已启用的 iCloud Drive 文件夹")
        result_dir = CLOUD_RECORDINGS_DIR / result_path.parent.name
        result_dir.mkdir(parents=True, exist_ok=True)
        audio_target = result_dir / media_path.name
        json_target = result_dir / "transcript.json"
        for source, target in ((media_path, audio_target), (result_path, json_target)):
            if source.resolve() == target.resolve():
                continue
            with NamedTemporaryFile(dir=result_dir, prefix=".", delete=False) as staging:
                temporary = Path(staging.name)
            try:
                if target == json_target:
                    payload = json.loads(source.read_text(encoding="utf-8"))
                    payload["metadata"]["source"] = media_path.name
                    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                else:
                    shutil.copyfile(source, temporary)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)

    @staticmethod
    def _sync_mobile_record(
        result_path: Path, media_path: Path, *, move_media: bool
    ) -> Path:
        """Create a compact iCloud folder containing only JSON and source audio."""
        if not CLOUD_ROOT.parent.is_dir():
            raise OSError("未找到已启用的 iCloud Drive 文件夹")
        result_dir = CLOUD_RECORDINGS_DIR / result_path.parent.name
        result_dir.mkdir(parents=True, exist_ok=True)
        source = media_path.expanduser().resolve()
        audio_target = result_dir / source.name
        json_target = result_dir / "transcript.json"
        if source != audio_target.resolve():
            if move_media:
                shutil.move(source, audio_target)
            else:
                with NamedTemporaryFile(dir=result_dir, prefix=".", delete=False) as staging:
                    temporary = Path(staging.name)
                try:
                    shutil.copy2(source, temporary)
                    temporary.replace(audio_target)
                finally:
                    temporary.unlink(missing_ok=True)
        if result_path.resolve() != json_target.resolve():
            shutil.copy2(result_path, json_target)
        try:
            for json_file in (result_path, json_target):
                payload = json.loads(json_file.read_text(encoding="utf-8"))
                metadata = payload.get("metadata")
                if isinstance(metadata, dict):
                    metadata["source"] = str(audio_target.resolve())
                    json_file.write_text(
                        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
        except (OSError, json.JSONDecodeError):
            pass
        return audio_target

    @Slot(str)
    def _on_failed(self, message: str) -> None:
        self.log_edit.appendPlainText(f"\n处理失败：{message}")
        self.status_label.setText(f"转写失败：{message}")
        self.execution_title.setText("转写失败")
        self.execution_description.setText(message)
        self.status_label.setVisible(True)
        self._task_outcome = "failed"
        self.config_title.setText("重新配置任务")
        self.config_intro.setText("调整素材或设置后，可以重新开始转写。")
        if self._bbc_batch:
            self._bbc_batch.failures.append(f"{self.execution_source_name.text()}：{message}")
        self.back_to_settings_button.show()

    @Slot()
    def _on_cancelled(self) -> None:
        self.log_edit.appendPlainText("\n转写已停止。")
        self.status_label.setText("转写已停止，可以调整设置后重新开始。")
        self.execution_title.setText("转写已停止")
        self.execution_description.setText("可以调整设置后重新开始。")
        self.status_label.setVisible(True)
        self._task_outcome = "cancelled"
        self.config_title.setText("重新配置任务")
        self.config_intro.setText("当前素材和设置已保留。")
        self.back_to_settings_button.show()

    @Slot()
    def _on_thread_finished(self) -> None:
        self.progress.setVisible(False)
        self.remove_source_button.setEnabled(True)
        self.settings_box.setEnabled(True)
        self.start_button.setEnabled(bool(self.source_edit.text().strip()))
        self.start_button.setText(
            "重新转写" if self._retranscription else
            ("加入听读" if episode_id(self.source_edit.text()) else "开始转写")
        )
        self.start_button.setVisible(True)
        self.cancel_button.setVisible(False)
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("停止转写")
        self.thread = None
        self.worker = None
        if self._close_after_cancel:
            self._close_after_cancel = False
            self._retranscription_queue.clear()
            self._clear_bbc_batch()
            self.close()
        elif self._bbc_batch:
            self._finish_bbc_batch_episode(self._task_outcome)
        elif self._retranscription_queue:
            self.new_transcription_button.setEnabled(True)
            self._start_next_retranscription()
        else:
            self.new_transcription_button.setEnabled(True)
            self._update_task_button()

    def _finish_bbc_batch_episode(self, outcome: str | None) -> None:
        batch = self._bbc_batch
        if batch is None:
            return
        if outcome == "complete":
            batch.completed += 1
        if batch.remaining and not batch.stopping and outcome in {"complete", "failed"}:
            episode = batch.remaining.pop(0)
            self.set_source(episode.url, bbc_episode=episode, navigate=False)
            self.start_transcription(continuing_batch=True)
            return
        self._clear_bbc_batch()
        stopped = batch.stopping or outcome == "cancelled"
        summary = f"已生成 {batch.completed} / {batch.total} 期听读记录。"
        self.execution_title.setText("BBC 批量导入已停止" if stopped else "BBC 批量导入结束")
        self.execution_description.setText(summary)
        if batch.failures:
            self.log_edit.appendPlainText("\n需要处理的节目\n" + "\n".join(batch.failures))
        self._task_outcome = "cancelled" if stopped else "complete"
        self.new_transcription_button.setEnabled(True)
        self._update_task_button()
        if self._retranscription_queue:
            self._start_next_retranscription()

    @Slot()
    def open_output_dir(self) -> None:
        if self.last_output_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.last_output_dir)))

    @Slot()
    def _open_reader_output_dir(self) -> None:
        if self._reader_output_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._reader_output_dir)))

    def _restore_settings(self) -> None:
        default_output = RECORDINGS_DIR
        stored_output = self.settings.value("output_dir")
        old_cloud_outputs = {
            Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/声迹",
            Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/声迹测试",
            LIBRARY_DIR,
        }
        if stored_output is None or Path(str(stored_output)).expanduser() in old_cloud_outputs:
            output_dir = default_output
        else:
            output_dir = Path(str(stored_output))
        self.output_edit.setText(str(output_dir))
        self._update_output_summary(output_dir)

        geometry = self.settings.value("windowGeometry")
        if geometry is not None:
            self.restoreGeometry(geometry)

        workspace = str(self.settings.value("selectedWorkspace", "listening"))
        for button in self._workspace_buttons.buttons():
            if button.property("workspace") == workspace:
                self._workspace_stack.setCurrentIndex(self._workspace_buttons.id(button))
                break

    def _save_ui_state(self) -> None:
        current_button = self._workspace_buttons.button(
            self._workspace_stack.currentIndex()
        )
        if current_button is not None:
            self.settings.setValue(
                "selectedWorkspace", current_button.property("workspace")
            )
        self.settings.setValue("windowGeometry", self.saveGeometry())
        self.settings.sync()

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

    def _request_restart(self) -> None:
        self.restart_requested = True
        self.close()

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        if self.thread and self.thread.isRunning():
            prompt = QMessageBox(self)
            operation = "重启" if self.restart_requested else "退出"
            prompt.setWindowTitle(f"停止转写并{operation}？")
            message = "当前转写仍在进行。停止后，本次尚未生成的结果不会保存。"
            if self._retranscription_queue:
                message += "排队中的重新转写任务也会清空。"
            prompt.setText(message)
            stop_button = prompt.addButton(
                f"停止并{operation}", QMessageBox.ButtonRole.DestructiveRole
            )
            wait_button = prompt.addButton(
                "继续等待", QMessageBox.ButtonRole.RejectRole
            )
            prompt.setDefaultButton(wait_button)
            prompt.exec()
            if prompt.clickedButton() is stop_button:
                self._close_after_cancel = True
                self.cancel_transcription()
            elif not self._close_after_cancel:
                self.restart_requested = False
            event.ignore()
            return
        self._retranscription_queue.clear()
        self._clear_bbc_batch()
        self.cloud_translation_timer.stop()
        self._learning_timer.stop()
        self._cloud_translation_repeat.clear()
        self.mac_translation.close()
        if self._notes_workspace is not None:
            self._notes_workspace.close_reading()
            self._notes_workspace.mac_translation.close()
        self._save_playback_position()
        self.media_player.stop()
        if self.vocabulary_workspace.word_dialog is not None:
            self.vocabulary_workspace.word_dialog.close()
        if self.reader_word_dialog is not None:
            self.reader_word_dialog.close()
        self._save_ui_state()
        event.accept()


def main() -> int:
    app = QApplication(sys.argv)
    # Keep the internal name stable so existing history and settings stay put.
    app.setApplicationName(INTERNAL_APP_NAME)
    app.setApplicationDisplayName(APP_DISPLAY_NAME)
    window = MainWindow()
    window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    if len(sys.argv) > 1:
        initial_source = sys.argv[1]
        if is_url(initial_source) or Path(initial_source).expanduser().is_file():
            window.set_source(initial_source)
    window.show()
    exit_code = app.exec()
    if window.restart_requested:
        os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
