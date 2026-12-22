"""Render indexed dictionary HTML with resources supplied by the dictionary."""

from base64 import b64encode
from html import escape
from html.parser import HTMLParser
import json
import re
from secrets import token_urlsafe
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWebView import QWebView, QWebViewSettings
from PySide6.QtWidgets import QVBoxLayout, QWidget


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
                css = re.sub(r"""url\(\s*['"]?(?:eures://)?([\w./-]+)['"]?\s*\)""",
                             lambda match: "url(" + self.image(match[1]) + ")", css)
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
for (const tree of document.querySelectorAll('.etymologyTree')) {
  const rows = [...tree.querySelectorAll('.treePart')];
  icon(rows.at(-1)?.querySelector('.treeIcon'), 'min-oval.png');
}
const reportHeight = () => {
  const top = document.body.getBoundingClientRect().top;
  const nodes = [document.body, ...document.body.querySelectorAll('*')];
  const contentHeight = nodes.reduce(
    (height, node) => Math.max(height, node.getBoundingClientRect().bottom - top), 40
  );
  const height = Math.ceil(contentHeight + 8);
  const value = String(height);
  if (document.title !== value) document.title = value;
};
new ResizeObserver(reportHeight).observe(document.body);
new MutationObserver(reportHeight).observe(document.body, {subtree:true, childList:true, attributes:true});
addEventListener('load', reportHeight);
"""


def article_document(content, assets):
    parser = ArticleHTML(assets)
    parser.feed(content)
    parser.close()
    for name in ("min-oval.png", "tree-open.png", "tree-close.png", "yellow-open.png", "grey-close.png"):
        parser.image(name)
    nonce = token_urlsafe(18)
    icons = json.dumps(parser.icons).replace("<", r"\u003c")
    return (f"""<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy"
            content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; script-src 'nonce-{nonce}'; base-uri 'none'; form-action 'none'">
            <style>body{{margin:0;font:15px -apple-system,sans-serif;color:#303136;overflow-wrap:anywhere;display:flow-root}}
            {''.join(parser.styles)}
            html,body{{min-height:0!important;height:auto!important;overflow:hidden!important;overscroll-behavior:none!important}}
            .derivativeSent,.sameRootSent{{display:block!important;max-height:none!important;height:auto!important;overflow:visible!important}}
            [hidden]{{display:block!important}}</style>"""
            + "".join(parser.parts) + f'<script nonce="{nonce}">const icons={icons};{INTERACTION}</script>')


class DictionaryArticle(QWidget):
    def __init__(self, book):
        super().__init__()
        self.assets = book.assets()
        self.web = QWebView()
        # Dictionary articles are part of the detail page, not independent
        # browser panes. Let the native window system deliver all pointer and
        # trackpad input to the containing WordDetail scroll area.
        self.web.setFlag(Qt.WindowType.WindowTransparentForInput, True)
        settings = self.web.settings()
        for attr in ("AllowFileAccess", "LocalContentCanAccessFileUrls", "LocalStorageEnabled"):
            settings.setAttribute(getattr(QWebViewSettings.WebAttribute, attr), False)
        settings.setAttribute(QWebViewSettings.WebAttribute.JavaScriptEnabled, True)
        self.web.titleChanged.connect(self._resize_article)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.container = QWidget.createWindowContainer(self.web, self)
        layout.addWidget(self.container)
        self.setFixedHeight(180)

    def _resize_article(self, title):
        if title.isascii() and title.isdigit() and len(title) < 9:
            self.setFixedHeight(max(40, min(16_777_215, int(title))))

    def set_content(self, content):
        if content:
            self.web.loadHtml(article_document(content, self.assets))
