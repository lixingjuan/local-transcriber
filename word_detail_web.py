"""The scrollable portion of a word detail page."""

from html import escape
import json
import re
from secrets import token_urlsafe

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QVBoxLayout, QWidget

from dictionary_article import (
    ARTICLE_EXPANSION, OFFSCREEN, NativeWebViewHost, QWebView, QWebViewSettings,
    parse_article,
)
from dictionary_library import exchange_items
from word_utils import word_key

STYLE = """
body {
  margin: 0; color: #303136; background: white;
  font: 14px/1.45 -apple-system, BlinkMacSystemFont, sans-serif;
  overflow-wrap: anywhere;
}
main { padding: 0 30px 18px; min-width: 0; }
@media (max-width: 339px) { main { padding-inline: 12px; } }
main, .definition { display: flow-root; }
.definition { padding: 8px 16px 12px; }
.definition + .definition { border-top: 1px solid #e3e3e6; }
.definition p { margin: 0 0 5px; }
.definition .word-forms { font-size: 12px; color: #5f6068; }
.word-forms .lemma {
  border: 0; padding: 0; background: transparent; color: #175a9f;
  font: inherit; text-decoration: underline; cursor: pointer;
}
.definition .word-forms + p:not(.word-forms) { margin-top: 8px; }
.definition .english { font-size: 13px; color: #4b4c53; }
.chip, .pos {
  display: inline-block; background: #ececef; color: #55565d; border-radius: 6px;
  font-size: 11px; padding: 2px 6px; margin-right: 6px;
}
.metadata { color: #5f6068; font-size: 12px; margin-top: 10px; }
details.section { border-top: 1px solid #ececef; padding: 3px 0; }
details.section > summary { cursor: pointer; font-size: 17px; font-weight: 600; padding: 4px 0; }
.dictionary-article { display: block; overflow-x: clip; }
.graph-options { display: flex; flex-wrap: wrap; gap: 8px; margin-block: 3px 7px; }
.graph-options select { font: inherit; min-width: 0; max-width: 100%; flex: 1; }
.graph-definition { margin: 4px 0; white-space: pre-line; color: #666871; }
.graph { position: relative; margin: 4px auto 8px; background: #f8f8f9;
  border-radius: 10px; box-shadow: 0 0 0 1px #ededf0; }
.graph img { display: block; width: 100%; }
.graph button {
  position: absolute; border: 0; border-radius: 4px; padding: 0;
  background: transparent; cursor: pointer;
}
.graph button:hover, .graph button:focus-visible { background: #43526919; }
"""

INTERACTION = r"""
for (const [id, html, css, icons] of articles) {
  const root = document.getElementById(id).attachShadow({mode: 'open'});
  const style = document.createElement('style');
  style.textContent = css;
  const article = document.createElement('div');
  article.className = 'dictionary-html';
  article.innerHTML = '<div class="dictionary-body"></div>';
  article.firstChild.innerHTML = html;
  root.append(style, article);

  // Some books put their page defaults on html and body. Keep those rules
  // inside this book along with its class and ID selectors.
  const scope = rules => {
    for (const rule of rules) {
      if (rule.selectorText) {
        rule.selectorText = rule.selectorText
          .replace(/(^|[\s,(>+~])html(?=[\s.#:[>,)+~]|$)/gi, '$1.dictionary-html')
          .replace(/(^|[\s,(>+~])body(?=[\s.#:[>,)+~]|$)/gi, '$1.dictionary-body');
      } else if (rule.cssRules) {
        scope(rule.cssRules);
      }
    }
  };
  scope(style.sheet.cssRules);
  EXPAND_ARTICLE
}

let sequence = 0;
function send(action, value) {
  document.title = token + JSON.stringify([++sequence, action, value]);
}

document.addEventListener('keydown', event => {
  if (event.defaultPrevented || !event.isTrusted || !event.metaKey ||
      event.ctrlKey || event.altKey || event.shiftKey || event.key.toLowerCase() !== 'c') return;
  if (!window.getSelection()?.toString()) return;
  // The embedded WebView receives Command-C without a native menu action.
  // Run WebKit's copy command while the key gesture is still active.
  if (document.execCommand('copy')) event.preventDefault();
});

document.addEventListener('click', event => {
  const button = event.target.closest('button[data-action]');
  if (button) send(button.dataset.action, button.dataset.value || '');
});
document.addEventListener('change', event => {
  if (event.target.id === 'graph-sense') send('sense', event.target.value);
});
for (const section of document.querySelectorAll('details[data-section]')) {
  section.addEventListener('toggle', () => {
    const open = String(section.open);
    if (open === section.dataset.open) return;
    section.dataset.open = open;
    send('toggle', [section.dataset.section, section.open]);
  });
}
window.updateWordGraph = (page, markup) => {
  const drawing = document.getElementById('graph-drawing');
  if (page === token && drawing) drawing.innerHTML = markup;
};
""".replace("EXPAND_ARTICLE", ARTICLE_EXPANSION)

META_KEYS = {
    "词性分布": "词性", "柯林斯": "柯林斯", "标签": "标签",
    "BNC 词频": "BNC", "当代词频": "当代",
}
FORM_KEYS = {
    "i": "现在分词", "3": "第三人称单数", "p": "过去式", "d": "过去分词",
    "r": "比较级", "t": "最高级", "s": "复数",
}
FORM_ALIASES = {"b": "r", "z": "t", "f": "s"}


def _exchange_html(value, *, word=""):
    items = list(exchange_items(value))
    lemmas = dict.fromkeys(form for code, form in items if code == "0")
    kinds = dict.fromkeys(
        FORM_KEYS.get(FORM_ALIASES.get(character, character), character)
        for code, form in items if code == "1"
        for character in form
    )
    forms = []
    current_key = word_key(word)
    for lemma in lemmas:
        label = escape(lemma)
        lemma_key = word_key(lemma)
        if current_key and lemma_key and lemma_key != current_key:
            label = (f'<button type="button" class="lemma" data-action="lemma"'
                     f' data-value="{label}" aria-label="查询原形 {label}">{label}</button>')
        forms.append(f"原形 {label}")
    if kinds:
        forms.append(f"当前词形 {escape('、'.join(kinds))}")
    for code, form in items:
        if code in {"0", "1"}:
            continue
        kind = FORM_ALIASES.get(code, code)
        label = FORM_KEYS.get(kind, kind)
        forms.append(escape(f"{label} {form}" if label else form))
    return "  ·  ".join(dict.fromkeys(forms))


def definition_html(entries, *, word=""):
    result = []
    for _, meaning in entries:
        result.append('<section class="definition">')
        forms = []
        paragraphs = []
        metadata = []
        blocks = re.split(r"\n\s*\n", meaning.strip())
        for index, block in enumerate(blocks):
            for line in filter(None, map(str.strip, block.splitlines())):
                key, _, value = line.partition("：")
                if key in {"词形", "原形词形"}:
                    if formatted := _exchange_html(value, word=word if key == "词形" else ""):
                        forms.append(f'<p class="word-forms">{formatted}</p>')
                    continue
                if key in META_KEYS or line == "牛津核心词":
                    metadata.append((key, value))
                    continue
                match = re.match(r"^([a-z]+(?:\.[a-z]+)*\.)\s*(.+)$", line, re.IGNORECASE)
                if match:
                    pos, translation = map(escape, match.groups())
                    paragraphs.append(f'<p><span class="pos">{pos}</span>{translation}</p>')
                else:
                    style = ' class="english"' if index else ""
                    paragraphs.append(f'<p{style}>{escape(line)}</p>')
        result.extend(forms)
        result.extend(paragraphs)
        if metadata:
            result.append('<div class="metadata">')
            for key, value in metadata:
                if key in {"标签", "柯林斯", "牛津核心词"}:
                    if key == "标签":
                        label = " · ".join(tag.upper() for tag in value.split())
                    elif key == "柯林斯":
                        match = re.search(r"\d+", value)
                        stars = min(int(match[0]), 5) if match else 0
                        label = "★" * stars + "☆" * (5 - stars)
                    else:
                        label = "牛津核心"
                    result.append(f'<span class="chip">{escape(label)}</span> ')
                else:
                    result.append(f'<p>{META_KEYS[key]} {escape(value)}</p>')
            result.append("</div>")
        result.append("</section>")
    return "".join(result)


def script_json(value):
    return json.dumps(value, ensure_ascii=False).replace("<", r"\u003c")


def detail_document(entries, sections, token, *, word=""):
    articles = []
    markup = [definition_html(entries, word=word)]
    for key, title, expanded, content, assets in sections:
        if assets is not None:
            article = parse_article(content, assets)
            article_id = f"article-{len(articles)}"
            articles.append((article_id, "".join(article.parts), "\n".join(article.styles), article.icons))
            content = f'<div id="{article_id}" class="dictionary-article"></div>'
        open_attribute = " open" if expanded else ""
        markup.append(
            f'<details class="section" data-section="{escape(key)}" data-open="{str(expanded).lower()}"'
            f'{open_attribute}><summary>{escape(title)}</summary>{content}</details>'
        )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';
  style-src 'unsafe-inline'; img-src data:; script-src 'nonce-{token}';
  base-uri 'none'; form-action 'none'">
<style>{STYLE}</style></head><body><main>{''.join(markup)}</main>
<script nonce="{token}">
const token = {script_json(token)};
const articles = {script_json(articles)};
{INTERACTION}
</script></body></html>"""


class WordDetailWeb(QWidget):
    action_requested = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.web = None
        self.token = ""
        if OFFSCREEN:
            return
        self.web = QWebView()
        settings = self.web.settings()
        for name in ("AllowFileAccess", "LocalContentCanAccessFileUrls", "LocalStorageEnabled"):
            settings.setAttribute(getattr(QWebViewSettings.WebAttribute, name), False)
        settings.setAttribute(QWebViewSettings.WebAttribute.JavaScriptEnabled, True)
        self.web.titleChanged.connect(self._receive_action)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(NativeWebViewHost(self.web, self, interactive=True))

    def show_content(self, entries, sections, *, word=""):
        self.token = token_urlsafe(18)
        if self.web is not None:
            self.web.loadHtml(detail_document(entries, sections, self.token, word=word))

    def update_graph(self, markup):
        if self.web is not None:
            self.web.runJavaScript(
                f"window.updateWordGraph?.({script_json(self.token)}, {script_json(markup)})", lambda _: None,
            )

    def _receive_action(self, title):
        if not self.token or not title.startswith(self.token):
            return
        try:
            _, action, value = json.loads(title[len(self.token):])
        except (TypeError, ValueError):
            return
        if isinstance(action, str):
            self.action_requested.emit(action, value)
