"""Embed the macOS PDFKit reader in the Qt notes workspace."""

import ctypes
import os
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from weakref import WeakValueDictionary

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import QWidget


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _Rect(ctypes.Structure):
    _fields_ = [(name, ctypes.c_double) for name in ("x", "y", "width", "height")]


_ID = ctypes.c_void_p
_BOOL = ctypes.c_bool
_INTEGER = ctypes.c_long
_STRING = ctypes.c_char_p
_KEY_DOWN = 10  # NSEventTypeKeyDown
_SHORTCUT_MODIFIERS = (1 << 17) | (1 << 18) | (1 << 19) | (1 << 20)  # Shift, Control, Option, Command
_COMMAND = 1 << 20
_CASE_INSENSITIVE = 1  # NSCaseInsensitiveSearch
_readers = WeakValueDictionary()
_event_monitor = None


@lru_cache(maxsize=1)
def _runtime():
    ctypes.CDLL("/System/Library/Frameworks/PDFKit.framework/PDFKit")
    return ctypes.CDLL("/usr/lib/libobjc.A.dylib")


@lru_cache(maxsize=None)
def _selector(name):
    register = ctypes.CFUNCTYPE(_ID, _STRING)(("sel_registerName", _runtime()))
    return register(name)


@lru_cache(maxsize=None)
def _messenger(result, arguments):
    return ctypes.CFUNCTYPE(result, _ID, _ID, *arguments)(("objc_msgSend", _runtime()))


def _send(receiver, selector, result=None, arguments=(), *values):
    return _messenger(result, arguments)(receiver, _selector(selector), *values)


def _class(name):
    get_class = ctypes.CFUNCTYPE(_ID, _STRING)(("objc_getClass", _runtime()))
    return get_class(name)


@ctypes.CFUNCTYPE(_ID, _ID, _ID)
def _observe_event(_block, event):
    if _send(event, b"type", _INTEGER) == _KEY_DOWN:
        return _observe_find_shortcut(event)
    if _send(event, b"clickCount", _INTEGER) != 2:
        return event
    window = _send(event, b"window", _ID)
    if not window:
        return event
    location = _send(event, b"locationInWindow", _Point)
    content = _send(window, b"contentView", _ID)
    parent = _send(content, b"superview", _ID)
    if parent:
        location_in_parent = _send(
            parent, b"convertPoint:fromView:", _Point, (_Point, _ID), location, None
        )
    else:
        location_in_parent = location
    hit = _send(content, b"hitTest:", _ID, (_Point,), location_in_parent)
    if hit:
        for view, reader in list(_readers.items()):
            if reader.isVisible() and _send(hit, b"isDescendantOf:", _BOOL, (_ID,), view):
                point = _send(view, b"convertPoint:fromView:", _Point, (_Point, _ID), location, None)
                reader._lookup_at(point)
                break
    return event  # Let PDFKit handle its normal selection gesture.


def _observe_find_shortcut(event):
    # The embedded AppKit view can receive keys before Qt's shortcuts do.
    if (_send(event, b"modifierFlags", _INTEGER) & _SHORTCUT_MODIFIERS) != _COMMAND:
        return event
    key = _send(event, b"charactersIgnoringModifiers", _ID)
    if (_send(key, b"UTF8String", _STRING) or b"").lower() != b"f":
        return event
    window = _send(event, b"window", _ID)
    responder = _send(window, b"firstResponder", _ID)
    if not _send(responder, b"isKindOfClass:", _BOOL, (_ID,), _class(b"NSView")):
        return event
    for view, reader in list(_readers.items()):
        if reader.isVisible() and (
            responder == view or _send(responder, b"isDescendantOf:", _BOOL, (_ID,), view)
        ):
            reader.find_requested.emit()
            return None
    return event


class _BlockDescriptor(ctypes.Structure):
    _fields_ = [("reserved", ctypes.c_ulong), ("size", ctypes.c_ulong)]


class _Block(ctypes.Structure):
    _fields_ = [
        ("isa", _ID), ("flags", ctypes.c_int), ("reserved", ctypes.c_int),
        ("invoke", _ID), ("descriptor", ctypes.POINTER(_BlockDescriptor)),
    ]


@lru_cache(maxsize=1)
def _event_handler():
    # A global Objective-C block has no captures. Keep its storage alive as
    # long as AppKit can call it, including after AppKit copies the block.
    descriptor = _BlockDescriptor(0, ctypes.sizeof(_Block))
    isa = ctypes.addressof(ctypes.c_char.in_dll(ctypes.CDLL(None), "_NSConcreteGlobalBlock"))
    return _Block(isa, 1 << 28, 0, ctypes.cast(_observe_event, _ID), ctypes.pointer(descriptor))


def _remove_reader(view, matches):
    global _event_monitor
    _readers.pop(view, None)
    _send(matches, b"release")
    if not _readers and _event_monitor:
        _send(_class(b"NSEvent"), b"removeMonitor:", None, (_ID,), _event_monitor)
        _event_monitor = None


class PDFPreview(QWidget):
    word_lookup_requested = Signal(str, QPoint)
    find_requested = Signal()

    def __init__(self, parent=None):
        global _event_monitor
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self._view = _send(
            _send(_class(b"PDFView"), b"alloc", _ID), b"initWithFrame:", _ID,
            (_Rect,), _Rect(0, 0, self.width(), self.height()),
        )
        if not self._view:
            raise RuntimeError("Could not create the PDF view")
        view = self._view
        # The Qt host NSView retains its AppKit child and manages its lifetime.
        _send(int(self.winId()), b"addSubview:", None, (_ID,), view)
        _send(view, b"release")
        _send(view, b"setAutoresizingMask:", None, (_INTEGER,), (1 << 1) | (1 << 4))
        _send(view, b"setDisplayMode:", None, (_INTEGER,), 1)  # kPDFDisplaySinglePageContinuous
        _send(view, b"setAutoScales:", None, (_BOOL,), True)
        matches = _send(_send(_class(b"NSMutableArray"), b"alloc", _ID), b"init", _ID)
        self._find_matches = matches
        _readers[view] = self
        self.destroyed.connect(lambda: _remove_reader(view, matches))
        if _event_monitor is None:
            _event_monitor = _send(
                _class(b"NSEvent"), b"addLocalMonitorForEventsMatchingMask:handler:",
                _ID, (_INTEGER, _ID), (1 << 1) | (1 << _KEY_DOWN), ctypes.byref(_event_handler()),
            )

    def load(self, path: Path) -> str | None:
        self.clear()
        url = _send(
            _class(b"NSURL"), b"fileURLWithFileSystemRepresentation:isDirectory:relativeToURL:",
            _ID, (_STRING, _BOOL, _ID), os.fsencode(path), False, None,
        )
        document = _send(
            _send(_class(b"PDFDocument"), b"alloc", _ID),
            b"initWithURL:", _ID, (_ID,), url,
        )
        try:
            if document and _send(document, b"isLocked", _BOOL):
                return "这份 PDF 有密码保护。请用系统应用打开。"
            if not document or not _send(document, b"pageCount", _INTEGER):
                return "暂时无法读取这份 PDF。请确认文件完整且已从 iCloud 下载。"
            _send(self._view, b"setDocument:", None, (_ID,), document)
        finally:
            if document:
                _send(document, b"release")
        return None

    def clear(self) -> None:
        self.clear_find()
        _send(self._view, b"setDocument:", None, (_ID,), None)

    def find_matches(self, query: str) -> int:
        self.clear_find()
        document = _send(self._view, b"document", _ID)
        if not document or not query:
            return 0
        needle = _send(_class(b"NSString"), b"stringWithUTF8String:", _ID, (_STRING,), query.encode("utf-8"))
        matches = _send(document, b"findString:withOptions:", _ID, (_ID, _INTEGER), needle, _CASE_INSENSITIVE)
        _send(self._find_matches, b"setArray:", None, (_ID,), matches)
        return _send(self._find_matches, b"count", _INTEGER)

    def show_find_match(self, index: int) -> None:
        match = _send(self._find_matches, b"objectAtIndex:", _ID, (_INTEGER,), index)
        color = _send(_class(b"NSColor"), b"systemOrangeColor", _ID)
        _send(match, b"setColor:", None, (_ID,), color)
        highlighted = _send(_class(b"NSArray"), b"arrayWithObject:", _ID, (_ID,), match)
        _send(self._view, b"setHighlightedSelections:", None, (_ID,), highlighted)
        _send(self._view, b"goToSelection:", None, (_ID,), match)

    def clear_find(self) -> None:
        _send(self._view, b"setHighlightedSelections:", None, (_ID,), None)
        _send(self._find_matches, b"removeAllObjects")

    def outline(self) -> Iterator[tuple[str, int, tuple[int, ...] | None]]:
        document = _send(self._view, b"document", _ID)
        root = _send(document, b"outlineRoot", _ID)
        if not root:
            return
        page_count = _send(document, b"pageCount", _INTEGER)

        def entries(parent, parent_path):
            depth = len(parent_path)
            if depth > 32:
                return
            for index in range(_send(parent, b"numberOfChildren", _INTEGER)):
                path = (*parent_path, index)
                child = _send(parent, b"childAtIndex:", _ID, (_INTEGER,), index)
                destination = _send(child, b"destination", _ID)
                page = _send(destination, b"page", _ID)
                page_index = _send(document, b"indexForPage:", _INTEGER, (_ID,), page) if page else -1
                label = _send(child, b"label", _ID)
                title = (_send(label, b"UTF8String", _STRING) or b"").decode("utf-8").strip()
                if 0 <= page_index < page_count:
                    yield title or f"第 {page_index + 1} 页", depth, path
                elif _send(child, b"numberOfChildren", _INTEGER):
                    yield title or "未命名章节", depth, None
                yield from entries(child, path)

        yield from entries(root, ())

    def jump_to_outline(self, path: tuple[int, ...]) -> None:
        document = _send(self._view, b"document", _ID)
        node = _send(document, b"outlineRoot", _ID)
        for index in path:
            if not node or not 0 <= index < _send(node, b"numberOfChildren", _INTEGER):
                return
            node = _send(node, b"childAtIndex:", _ID, (_INTEGER,), index)
        destination = _send(node, b"destination", _ID)
        if destination:
            _send(self._view, b"goToDestination:", None, (_ID,), destination)

    def _lookup_at(self, point: _Point) -> None:
        view = self._view
        page = _send(view, b"pageForPoint:nearest:", _ID, (_Point, _BOOL), point, False)
        if not page:
            return
        page_point = _send(view, b"convertPoint:toPage:", _Point, (_Point, _ID), point, page)
        selection = _send(page, b"selectionForWordAtPoint:", _ID, (_Point,), page_point)
        if not selection:
            return
        string = _send(selection, b"string", _ID)
        if not string:
            return
        word = _send(string, b"UTF8String", _STRING)
        if word:
            y = point.y if _send(view, b"isFlipped", _BOOL) else self.height() - point.y
            self.word_lookup_requested.emit(word.decode("utf-8").strip(), self.mapToGlobal(
                QPoint(round(point.x), round(y))
            ))
