"""Render indexed dictionary HTML with resources supplied by the dictionary."""

from base64 import b64encode
from html import escape
from html.parser import HTMLParser
from math import ceil
import re
from pathlib import Path

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QAbstractScrollArea, QFrame, QSizePolicy, QTextBrowser, QVBoxLayout, QWidget,
)


TAGS = set("div p span b strong i em a ul ol li table tr td th thead tbody h1 h2 h3 h4 h5 br hr img sub sup small blockquote details summary dl dt dd".split())
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}

ARTICLE_FALLBACK_STYLE = """
body { margin: 0; color: #303136; font-family: sans-serif; font-size: 15px; }
/* The source uses these icons as disclosure buttons. The static article is
   always expanded, so keeping them would be misleading. */
.expandIcon { display: none !important; }
.derivativeSent, .sameRootSent { display: block !important; }
.nameBox .name { margin-left: 0 !important; }
.sameRootInfo .smLine { display: none !important; }
"""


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
            classes = set(attrs.get("class", "").split())
            if "expandIcon" in classes:
                return
            safe["src"] = self.image((attrs.get("src") or "").removeprefix("eures://"))
            size = 9 if "smLineIcon" in classes else 13
            safe["width"] = safe["height"] = str(size)
        self.parts.append("<" + tag + "".join(f' {k}="{escape(v, quote=True)}"' for k, v in safe.items()) + ">")

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.skip = False
        elif not self.skip and tag in TAGS:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(escape(data))


def article_document(content, assets):
    parser = ArticleHTML(assets)
    parser.feed(content)
    parser.close()
    return (f"""<!doctype html><html><head><meta charset="utf-8">
            <style>{''.join(parser.styles)}\n{ARTICLE_FALLBACK_STYLE}</style></head><body>"""
            + "".join(parser.parts) + "</body></html>")


class ExpandingArticleView(QTextBrowser):
    """Static rich text that expands to its document instead of scrolling."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizeAdjustPolicy(QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        # Skip this child during hit testing so wheel and trackpad gestures go
        # straight to the one scroll area owned by WordDetail.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.document().setDocumentMargin(0)
        self.document().documentLayout().documentSizeChanged.connect(self._queue_height_update)
        self.setFixedHeight(40)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self._queue_height_update()

    def set_document(self, document):
        self.setHtml(document)
        self._queue_height_update()

    def _queue_height_update(self, *_args):
        QTimer.singleShot(0, self._update_height)

    def _update_height(self):
        width = max(1, self.viewport().width())
        self.document().setTextWidth(width)
        height = max(40, min(16_777_215, ceil(self.document().size().height())))
        if self.height() != height:
            self.setFixedHeight(height)


class DictionaryArticle(QWidget):
    def __init__(self, book):
        super().__init__()
        # The whole article is display-only. Excluding its wrapper as well as
        # its text viewport from hit testing prevents either layer from ever
        # becoming the wheel target.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.assets = book.assets()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.article = ExpandingArticleView(self)
        layout.addWidget(self.article)

    def set_content(self, content):
        if content:
            self.article.set_document(article_document(content, self.assets))
