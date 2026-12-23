"""Render indexed dictionary HTML with resources supplied by the dictionary."""

from base64 import b64encode
import ctypes
from datetime import datetime
from functools import lru_cache
from html import escape
from html.parser import HTMLParser
import json
import os
import re
from secrets import token_urlsafe
from pathlib import Path
import sys

from PySide6.QtCore import QPoint, QTimer, Qt, Signal
from PySide6.QtGui import QGuiApplication, QWindow

# PySide 6.12 otherwise prefers WebEngine on macOS even when only the
# lightweight system WebKit plug-in is installed. The backend must be selected
# before QtWebView itself is imported.
OFFSCREEN = os.environ.get("QT_QPA_PLATFORM") == "offscreen"
if sys.platform == "darwin" and not OFFSCREEN:
    os.environ.setdefault("QT_WEBVIEW_PLUGIN", "native")

from PySide6.QtWebView import QWebView, QWebViewSettings, QtWebView
from PySide6.QtWidgets import QAbstractScrollArea, QVBoxLayout, QWidget


# Qt requires the WebView backend to be initialized before QApplication is
# created. This module is imported while the desktop application is starting.
if not OFFSCREEN:
    QtWebView.initialize()


TAGS = set("div p span b strong i em a ul ol li table tr td th thead tbody h1 h2 h3 h4 h5 br hr img sub sup small blockquote details summary dl dt dd".split())
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
SCROLL_DIAGNOSTIC_PATH = Path("/tmp/local-transcriber-word-detail-scroll.log")
_scroll_diagnostic_started = False


def _write_scroll_diagnostic(message):
    global _scroll_diagnostic_started
    try:
        mode = "a" if _scroll_diagnostic_started else "w"
        with SCROLL_DIAGNOSTIC_PATH.open(mode, encoding="utf-8") as stream:
            if not _scroll_diagnostic_started:
                stream.write("Word detail scroll diagnostic\n")
            stream.write(f"{datetime.now().isoformat(timespec='milliseconds')} {message}\n")
        _scroll_diagnostic_started = True
    except OSError:
        pass


class ArticleHTML(HTMLParser):
    def __init__(self, assets):
        super().__init__()
        self.assets = assets
        self.parts = []
        self.skip = False
        self.icons = {}
        self.styles = []

    def image(self, name):
        mime = MIME.get(Path(name).suffix.lower())
        if mime and name in self.assets and name not in self.icons:
            self.icons[name] = f"data:{mime};base64," + b64encode(self.assets[name]).decode("ascii")
        return self.icons.get(name, "")

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in {"script", "style"}:
            self.skip = True
        if tag == "link" and attrs.get("rel") == "stylesheet":
            name = (attrs.get("href") or "").removeprefix("eures://")
            if name in self.assets and name.lower().endswith(".css"):
                css = self.assets[name].decode("utf-8-sig", errors="replace")
                css = re.sub(
                    r"""url\(\s*['"]?(?:eures://)?([\w./-]+)['"]?\s*\)""",
                    lambda match: "url(" + self.image(match[1]) + ")",
                    css,
                )
                self.styles.append(css.replace("<", r"\3c "))
        if self.skip or tag not in TAGS:
            return
        safe = {k: v for k, v in attrs.items() if k in {"class", "id", "alt", "colspan", "rowspan", "style"} and v}
        if tag == "img":
            safe["src"] = self.image((attrs.get("src") or "").removeprefix("eures://"))
        self.parts.append("<" + tag + "".join(f' {k}="{escape(v, quote=True)}"' for k, v in safe.items()) + ">")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.skip = False
        elif not self.skip and tag in TAGS:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(escape(data))


ARTICLE_EXPANSION = """
const icon = (node, name) => { if (node && icons[name]) node.src = icons[name]; };

// The dictionary normally expands these groups after a click. This article is
// display-only, so select the dictionary's own expanded-state classes up front.
for (const group of root.querySelectorAll('.sameRoot')) {
  const example = group.querySelector('.derivativeSent,.sameRootSent');
  if (!example) continue;
  example.classList.add(example.matches('.derivativeSent') ? 'activeDeriv' : 'activeSameWord');
  icon(group.querySelector('.expandIcon'), 'yellow-open.png');
}
for (const node of root.querySelectorAll('[hidden]')) node.hidden = false;
for (const tree of root.querySelectorAll('.etymologyTree')) {
  const rows = [...tree.querySelectorAll('.treePart')];
  icon(rows.at(-1)?.querySelector('.treeIcon'), 'min-oval.png');
}

"""

HEIGHT_REPORT = """
const reportHeight = () => {
  const top = document.body.getBoundingClientRect().top;
  const nodes = [document.body, ...document.body.querySelectorAll('*')];
  const contentHeight = nodes.reduce(
    (height, node) => Math.max(height, node.getBoundingClientRect().bottom - top),
    document.documentElement.scrollHeight,
  );
  const value = String(Math.ceil(Math.max(40, contentHeight + 8)));
  if (document.title !== value) document.title = value;
};
new ResizeObserver(reportHeight).observe(document.body);
new MutationObserver(reportHeight).observe(document.body, {
  subtree: true, childList: true, attributes: true,
});
addEventListener('load', reportHeight);
reportHeight();
"""


def parse_article(content, assets):
    parser = ArticleHTML(assets)
    parser.feed(content)
    parser.close()
    for name in ("min-oval.png", "yellow-open.png"):
        parser.image(name)
    return parser


def article_document(content, assets):
    parser = parse_article(content, assets)
    nonce = token_urlsafe(18)
    icons = json.dumps(parser.icons).replace("<", r"\u003c")
    return (f"""<!doctype html><html><head><meta charset="utf-8">
            <meta http-equiv="Content-Security-Policy" content="default-src 'none';
            style-src 'unsafe-inline'; img-src data:; script-src 'nonce-{nonce}';
            base-uri 'none'; form-action 'none'">
            <style>{''.join(parser.styles)}
            html,body{{min-height:0!important;height:auto!important;overflow:hidden!important;
            overscroll-behavior:none!important}}</style></head><body>"""
            + "".join(parser.parts)
            + f'<script nonce="{nonce}">const icons={icons};const root=document;{ARTICLE_EXPANSION}{HEIGHT_REPORT}</script></body></html>')


class _NSPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _NSSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


_ObjCPointer = ctypes.c_void_p


@ctypes.CFUNCTYPE(_ObjCPointer, _ObjCPointer, _ObjCPointer, _NSPoint)
def _skip_article_hit_test(_view, _selector, _point):
    return None


@ctypes.CFUNCTYPE(_ObjCPointer, _ObjCPointer, _ObjCPointer, _ObjCPointer)
def _skip_article_context_hit_test(_view, _selector, _context):
    """Keep newer AppKit contextual hit testing out of the embedded web view."""
    return None


@lru_cache(maxsize=1)
def _appkit_runtime():
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    pointer = _ObjCPointer
    signatures = {
        "objc_getClass": (pointer, [ctypes.c_char_p]),
        "sel_registerName": (pointer, [ctypes.c_char_p]),
        "class_getInstanceMethod": (pointer, [pointer, pointer]),
        "method_getTypeEncoding": (ctypes.c_char_p, [pointer]),
        "objc_allocateClassPair": (pointer, [pointer, ctypes.c_char_p, ctypes.c_size_t]),
        "class_addMethod": (ctypes.c_bool, [pointer, pointer, pointer, ctypes.c_char_p]),
        "objc_registerClassPair": (None, [pointer]),
        "objc_disposeClassPair": (None, [pointer]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(objc, name)
        function.restype = result
        function.argtypes = arguments
    return objc


@lru_cache(maxsize=1)
def _transparent_article_view_class():
    objc = _appkit_runtime()
    base = objc.objc_getClass(b"NSView")
    selector = objc.sel_registerName(b"hitTest:")
    method = objc.class_getInstanceMethod(base, selector)
    encoding = objc.method_getTypeEncoding(method)
    subclass = objc.objc_allocateClassPair(base, b"LocalTranscriberDictionaryHostView", 0)
    if not subclass:
        raise RuntimeError("Could not register the dictionary article's AppKit view")
    implementation = ctypes.cast(_skip_article_hit_test, _ObjCPointer)
    if not objc.class_addMethod(subclass, selector, implementation, encoding):
        objc.objc_disposeClassPair(subclass)
        raise RuntimeError("Could not set AppKit hit testing for the dictionary article")
    # macOS 27 uses this newer path for scroll-wheel events as well as mouse
    # input. Returning nil here, just as for hitTest:, leaves the gesture to
    # the outer Qt scroll area instead of the embedded WKWebView.
    context_selector = objc.sel_registerName(b"hitTestForContext:")
    context_method = objc.class_getInstanceMethod(base, context_selector)
    if context_method:
        context_encoding = objc.method_getTypeEncoding(context_method)
        context_implementation = ctypes.cast(_skip_article_context_hit_test, _ObjCPointer)
        if not objc.class_addMethod(
            subclass, context_selector, context_implementation, context_encoding,
        ):
            objc.objc_disposeClassPair(subclass)
            raise RuntimeError("Could not set contextual AppKit hit testing for the dictionary article")
    objc.objc_registerClassPair(subclass)
    return subclass


def _appkit_article_window(parent):
    objc = _appkit_runtime()
    send = ctypes.CFUNCTYPE(_ObjCPointer, _ObjCPointer, _ObjCPointer)(("objc_msgSend", objc))
    release = ctypes.CFUNCTYPE(None, _ObjCPointer, _ObjCPointer)(("objc_msgSend", objc))
    view = send(_transparent_article_view_class(), objc.sel_registerName(b"new"))
    window = QWindow.fromWinId(view)
    if window is None:
        release(view, objc.sel_registerName(b"release"))
        raise RuntimeError("Could not wrap the dictionary article's AppKit view")
    # A foreign QWindow borrows the NSView. Keep it alive until Qt destroys the wrapper.
    release_selector = objc.sel_registerName(b"release")
    window.destroyed.connect(lambda: release(view, release_selector))
    window.setParent(parent)
    return window


@lru_cache(maxsize=1)
def _appkit_resize_method():
    objc = _appkit_runtime()
    resize = ctypes.CFUNCTYPE(None, _ObjCPointer, _ObjCPointer, _NSSize)(("objc_msgSend", objc))
    return resize, objc.sel_registerName(b"setFrameSize:")


class NativeWebViewHost(QWidget):
    """Place a QWebView inside a native QWidget without QWindowContainer.

    QWindowContainer owns and destroys its QWindow, which currently crashes
    PySide 6.12 during macOS application shutdown. Direct parenting avoids that
    ownership conflict while keeping the system WebKit view clipped to this
    widget.
    """

    geometry_changed = Signal()

    def __init__(self, web, parent=None, *, interactive=False):
        super().__init__(parent)
        self.web = web
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not interactive)
        self.winId()
        parent_window = self.windowHandle()
        self._appkit_window = None
        if (
            not interactive
            and sys.platform == "darwin"
            and QGuiApplication.platformName() == "cocoa"
            and os.environ.get("QT_WEBVIEW_PLUGIN") == "native"
        ):
            # AppKit can still hit the embedded WKWebView despite the Qt flags.
            self._appkit_window = _appkit_article_window(parent_window)
            parent_window = self._appkit_window
        self.web.setParent(parent_window)
        self._sync_geometry()

    def _sync_geometry(self):
        if self._appkit_window is not None:
            resize, selector = _appkit_resize_method()
            resize(self._appkit_window.winId(), selector, _NSSize(self.width(), self.height()))
        self.web.setGeometry(0, 0, self.width(), self.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_geometry()
        self.geometry_changed.emit()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.geometry_changed.emit()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_geometry()
        self.web.show()

    def hideEvent(self, event):
        self.web.hide()
        super().hideEvent(event)


class DictionaryArticle(QWidget):
    def __init__(self, book):
        super().__init__()
        # This native web view is display-only. Make both its QWindow and host
        # widget transparent to input so the outer WordDetail owns
        # every wheel and trackpad gesture.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.diagnostic_name = str(getattr(book, "title", None) or getattr(book, "path", "dictionary"))
        self._diagnostic_scroll = None
        self._diagnostic_reason = ""
        self._diagnostic_sequence = 0
        self._diagnostic_timer = QTimer(self)
        self._diagnostic_timer.setSingleShot(True)
        self._diagnostic_timer.setInterval(120)
        self._diagnostic_timer.timeout.connect(self._record_scroll_diagnostic)
        self._clip_sync_timer = QTimer(self)
        self._clip_sync_timer.setSingleShot(True)
        self._clip_sync_timer.setInterval(0)
        self._clip_sync_timer.timeout.connect(self._sync_web_clip_offset)
        self.assets = book.assets()
        self.web = QWebView()
        self.web.setFlag(Qt.WindowType.WindowTransparentForInput, True)
        settings = self.web.settings()
        for attr in ("AllowFileAccess", "LocalContentCanAccessFileUrls", "LocalStorageEnabled"):
            settings.setAttribute(getattr(QWebViewSettings.WebAttribute, attr), False)
        settings.setAttribute(QWebViewSettings.WebAttribute.JavaScriptEnabled, True)
        self.web.titleChanged.connect(self._resize_article)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.container = NativeWebViewHost(self.web, self)
        self.container.geometry_changed.connect(self._queue_web_clip_sync)
        layout.addWidget(self.container)
        self.setFixedHeight(40)

    def _resize_article(self, title):
        if title.isascii() and title.isdigit() and len(title) < 9:
            self.setFixedHeight(max(40, min(16_777_215, int(title))))
            self._queue_scroll_diagnostic("article-height")

    def set_content(self, content):
        if content:
            self.web.loadHtml(article_document(content, self.assets))
            self._queue_web_clip_sync()

    def _queue_web_clip_sync(self):
        self._clip_sync_timer.start()

    def _sync_web_clip_offset(self):
        # Qt clips a native child window inside a scrolling widget by moving
        # its top edge down and reducing its height. WKWebView otherwise keeps
        # painting the document from y=0, which makes the article appear stuck
        # at the top of the viewport. Offset the document by the same amount so
        # the clipped native surface represents the correct part of the page.
        # WKWebView ignores window.scrollTo() while this document has hidden
        # overflow, so move only the painted body without changing its layout
        # height or introducing another user-scrollable surface.
        offset = max(0, self.container.y())
        try:
            self.web.runJavaScript(
                "document.body.style.transformOrigin = 'top left'; "
                f"document.body.style.transform = 'translateY(-{offset}px)'",
                lambda _result: None,
            )
        except (RuntimeError, TypeError):
            pass

    def showEvent(self, event):
        super().showEvent(event)
        self._install_scroll_diagnostic()
        self._queue_scroll_diagnostic("article-show")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._queue_scroll_diagnostic("article-resize")

    def _install_scroll_diagnostic(self):
        if self._diagnostic_scroll is not None:
            return
        ancestor = self.parentWidget()
        while ancestor is not None and not isinstance(ancestor, QAbstractScrollArea):
            ancestor = ancestor.parentWidget()
        if ancestor is None:
            return
        self._diagnostic_scroll = ancestor
        ancestor.verticalScrollBar().valueChanged.connect(self._diagnostic_scroll_changed)

    def _diagnostic_scroll_changed(self, _value):
        self._queue_scroll_diagnostic("outer-scroll")

    def _queue_scroll_diagnostic(self, reason):
        self._diagnostic_reason = reason
        self._diagnostic_timer.start()

    @staticmethod
    def _rect_text(rect):
        return f"{rect.x()},{rect.y()},{rect.width()},{rect.height()}"

    def _record_scroll_diagnostic(self):
        scroll = self._diagnostic_scroll
        if scroll is None:
            self._install_scroll_diagnostic()
            scroll = self._diagnostic_scroll
        if scroll is None:
            return
        bar = scroll.verticalScrollBar()
        viewport = scroll.viewport()
        top_left = self.mapTo(viewport, QPoint(0, 0))
        bottom_right = self.mapTo(viewport, QPoint(self.width(), self.height()))
        native = self.container._appkit_window
        native_geometry = self._rect_text(native.geometry()) if native is not None else "none"
        self._diagnostic_sequence += 1
        sequence = self._diagnostic_sequence
        state = (
            f"#{sequence} {self._diagnostic_reason} dictionary={self.diagnostic_name!r} "
            f"outer={bar.value()}/{bar.maximum()} page={bar.pageStep()} "
            f"viewport={self._rect_text(viewport.rect())} "
            f"article={self._rect_text(self.geometry())} "
            f"article_in_viewport={top_left.x()},{top_left.y()}..{bottom_right.x()},{bottom_right.y()} "
            f"container={self._rect_text(self.container.geometry())} "
            f"host_window={self._rect_text(self.container.windowHandle().geometry())} "
            f"appkit_window={native_geometry} web={self._rect_text(self.web.geometry())}"
        )
        _write_scroll_diagnostic(state)
        script = """JSON.stringify({
            scrollX: window.scrollX, scrollY: window.scrollY,
            innerHeight: window.innerHeight,
            documentHeight: document.documentElement.scrollHeight,
            bodyTop: document.body.getBoundingClientRect().top,
            bodyBottom: document.body.getBoundingClientRect().bottom
        })"""
        try:
            self.web.runJavaScript(
                script,
                lambda result, number=sequence: _write_scroll_diagnostic(
                    f"#{number} javascript={result}"
                ),
            )
        except (RuntimeError, TypeError):
            _write_scroll_diagnostic(f"#{sequence} javascript=unavailable")
