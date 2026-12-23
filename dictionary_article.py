"""Render indexed dictionary HTML with resources supplied by the dictionary."""

from base64 import b64encode
from html import escape
from html.parser import HTMLParser
import json
import os
import re
from secrets import token_urlsafe
from pathlib import Path
import sys

from PySide6.QtCore import Qt

# PySide 6.12 otherwise prefers WebEngine on macOS even when only the
# lightweight system WebKit plug-in is installed. The backend must be selected
# before QtWebView itself is imported.
OFFSCREEN = os.environ.get("QT_QPA_PLATFORM") == "offscreen"
if sys.platform == "darwin" and not OFFSCREEN:
    os.environ.setdefault("QT_WEBVIEW_PLUGIN", "native")

from PySide6.QtWebView import QWebView, QWebViewSettings, QtWebView
from PySide6.QtWidgets import QVBoxLayout, QWidget


# Qt requires the WebView backend to be initialized before QApplication is
# created. This module is imported while the desktop application is starting.
if not OFFSCREEN:
    QtWebView.initialize()


TAGS = set("div p span b strong i em a ul ol li table tr td th thead tbody h1 h2 h3 h4 h5 br hr img sub sup small blockquote details summary dl dt dd".split())
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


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


INTERACTION = """
const icon = (node, name) => { if (node && icons[name]) node.src = icons[name]; };

// The dictionary normally expands these groups after a click. This article is
// display-only, so select the dictionary's own expanded-state classes up front.
for (const group of document.querySelectorAll('.sameRoot')) {
  const example = group.querySelector('.derivativeSent,.sameRootSent');
  if (!example) continue;
  example.classList.add(example.matches('.derivativeSent') ? 'activeDeriv' : 'activeSameWord');
  icon(group.querySelector('.expandIcon'), 'yellow-open.png');
}
for (const node of document.querySelectorAll('[hidden]')) node.hidden = false;
for (const tree of document.querySelectorAll('.etymologyTree')) {
  const rows = [...tree.querySelectorAll('.treePart')];
  icon(rows.at(-1)?.querySelector('.treeIcon'), 'min-oval.png');
}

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


def article_document(content, assets):
    parser = ArticleHTML(assets)
    parser.feed(content)
    parser.close()
    for name in ("min-oval.png", "yellow-open.png"):
        parser.image(name)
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
            + f'<script nonce="{nonce}">const icons={icons};{INTERACTION}</script></body></html>')


class NativeWebViewHost(QWidget):
    """Place a QWebView inside a native QWidget without QWindowContainer.

    QWindowContainer owns and destroys its QWindow, which currently crashes
    PySide 6.12 during macOS application shutdown. Direct parenting avoids that
    ownership conflict while keeping the system WebKit view clipped to this
    widget.
    """

    def __init__(self, web, parent=None):
        super().__init__(parent)
        self.web = web
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.winId()  # Ensure windowHandle() exists before parenting QWebView.
        self.web.setParent(self.windowHandle())
        self._sync_geometry()

    def _sync_geometry(self):
        self.web.setGeometry(0, 0, self.width(), self.height())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_geometry()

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
        layout.addWidget(self.container)
        self.setFixedHeight(40)

    def _resize_article(self, title):
        if title.isascii() and title.isdigit() and len(title) < 9:
            self.setFixedHeight(max(40, min(16_777_215, int(title))))

    def set_content(self, content):
        if content:
            self.web.loadHtml(article_document(content, self.assets))
