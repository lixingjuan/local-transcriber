"""Small, safe EPUB reader used by the desktop notes workspace."""

from __future__ import annotations

import hashlib
import html
import posixpath
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree


MAX_ENTRIES = 20_000
MAX_TOTAL_SIZE = 48 * 1024 * 1024
MAX_DOCUMENT_SIZE = 8 * 1024 * 1024


class EPUBError(ValueError):
    pass


@dataclass(frozen=True)
class EPUBTOCEntry:
    title: str
    anchor: str
    depth: int


@dataclass(frozen=True)
class EPUBSegment:
    index: int
    text: str


@dataclass(frozen=True)
class EPUBBook:
    title: str
    language: str | None
    source_id: str
    html_template: str
    toc: tuple[EPUBTOCEntry, ...]
    resources: dict[str, bytes]
    segments: tuple[EPUBSegment, ...]
    chapters: tuple[EPUBTOCEntry, ...]

    @property
    def html(self) -> str:
        return self.render({})

    def render(self, translations: dict[str, str], *, show_translations: bool = True) -> str:
        result = self.html_template
        for segment in self.segments:
            translation = translations.get(str(segment.index), "").strip() if show_translations else ""
            rendered = (
                f'<div class="translation" id="epub-translation-{segment.index}">{html.escape(translation)}</div>'
                if translation else ""
            )
            result = result.replace(_translation_marker(segment.index), rendered)
        return result


def _local_name(value: str) -> str:
    return value.rsplit("}", 1)[-1].casefold()


def _clean_text(element: ElementTree.Element) -> str:
    return " ".join("".join(element.itertext()).split())


def _archive_path(href: str, relative_to: str) -> tuple[str, str] | None:
    parts = urlsplit(href)
    if parts.scheme or parts.netloc:
        return None
    path = unquote(parts.path)
    if path.startswith("/"):
        return None
    normalized = posixpath.normpath(posixpath.join(posixpath.dirname(relative_to), path))
    if normalized in {"", ".", ".."} or normalized.startswith("../"):
        return None
    return normalized, unquote(parts.fragment)


class _Archive:
    def __init__(self, path: Path) -> None:
        try:
            self.file = zipfile.ZipFile(path)
        except (OSError, zipfile.BadZipFile) as exc:
            raise EPUBError("这不是有效的 EPUB 文件。") from exc
        infos = self.file.infolist()
        if len(infos) > MAX_ENTRIES or sum(info.file_size for info in infos) > MAX_TOTAL_SIZE:
            self.close()
            raise EPUBError("这本 EPUB 超过了当前的读取大小限制。")
        self.entries = {
            info.filename: info for info in infos
            if not info.is_dir() and not info.filename.startswith("/")
            and ".." not in Path(info.filename).parts
        }

    def close(self) -> None:
        self.file.close()

    def read(self, name: str, *, limit: int = MAX_DOCUMENT_SIZE) -> bytes:
        info = self.entries.get(name)
        if info is None:
            raise EPUBError("EPUB 缺少必要的内容文件。")
        if info.file_size > limit:
            raise EPUBError("EPUB 中有内容超过了当前的读取大小限制。")
        try:
            data = self.file.read(info)
        except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
            raise EPUBError("EPUB 内容损坏或受到密码保护。") from exc
        if len(data) > limit:
            raise EPUBError("EPUB 中有内容超过了当前的读取大小限制。")
        return data

    def xml(self, name: str) -> ElementTree.Element:
        try:
            return ElementTree.fromstring(self.read(name))
        except ElementTree.ParseError as exc:
            raise EPUBError("EPUB 中包含无法读取的文档。") from exc


def read_epub(path: Path) -> EPUBBook:
    archive = _Archive(path)
    try:
        container = archive.xml("META-INF/container.xml")
        package_path = next(
            (element.attrib.get("full-path", "") for element in container.iter()
             if _local_name(element.tag) == "rootfile" and element.attrib.get("full-path")),
            "",
        )
        if not package_path or package_path not in archive.entries:
            raise EPUBError("EPUB 缺少书籍清单。")
        package = archive.xml(package_path)
        metadata = next((element for element in package if _local_name(element.tag) == "metadata"), None)
        title = ""
        language = None
        if metadata is not None:
            title = next((_clean_text(element) for element in metadata
                          if _local_name(element.tag) == "title" and _clean_text(element)), "")
            language = next((_clean_text(element) for element in metadata
                             if _local_name(element.tag) == "language" and _clean_text(element)), None)
        title = title or path.stem

        manifest: dict[str, tuple[str, str, str]] = {}
        spine_ids: list[str] = []
        spine_toc = ""
        for section in package:
            name = _local_name(section.tag)
            if name == "manifest":
                for item in section:
                    if _local_name(item.tag) != "item":
                        continue
                    identifier = item.attrib.get("id", "")
                    href = item.attrib.get("href", "")
                    resolved = _archive_path(href, package_path)
                    if identifier and resolved:
                        manifest[identifier] = (
                            resolved[0], item.attrib.get("media-type", ""), item.attrib.get("properties", "")
                        )
            elif name == "spine":
                spine_toc = section.attrib.get("toc", "")
                spine_ids = [item.attrib.get("idref", "") for item in section
                             if _local_name(item.tag) == "itemref" and item.attrib.get("linear", "yes") != "no"]

        chapter_paths = [manifest[item][0] for item in spine_ids
                         if item in manifest and manifest[item][1] == "application/xhtml+xml"
                         and "nav" not in manifest[item][2].split()]
        if not chapter_paths:
            raise EPUBError("这本 EPUB 没有可显示的流式正文。")
        chapter_index = {chapter_path: index for index, chapter_path in enumerate(chapter_paths)}
        resources: dict[str, bytes] = {}
        resource_paths: dict[str, str] = {}
        segments: list[EPUBSegment] = []
        fallback_toc: list[EPUBTOCEntry] = []
        chapter_html: list[str] = []
        source_digest = hashlib.sha256(title.encode("utf-8"))

        for index, chapter_path in enumerate(chapter_paths):
            document = archive.xml(chapter_path)
            body = next((element for element in document.iter() if _local_name(element.tag) == "body"), None)
            if body is None:
                continue
            source_digest.update(b"\0")
            source_digest.update(ElementTree.tostring(body, encoding="utf-8"))
            heading = next((_clean_text(element) for element in body.iter()
                            if _local_name(element.tag) in {"h1", "h2", "h3", "h4", "h5", "h6"}
                            and _clean_text(element)), "")
            document_title = next((_clean_text(element) for element in document.iter()
                                   if _local_name(element.tag) == "title" and _clean_text(element)), "")
            chapter_title = heading or document_title or f"第 {index + 1} 章"
            fallback_toc.append(EPUBTOCEntry(chapter_title, f"chapter-{index}", 0))
            rendered = "".join(
                _render_element(child, chapter_path, index, chapter_index, archive, manifest,
                                resources, resource_paths, segments)
                for child in body
            )
            if body.text and body.text.strip():
                rendered = html.escape(body.text) + rendered
            if heading == "":
                rendered = f"<h2>{html.escape(chapter_title)}</h2>" + rendered
            chapter_html.append(f'<div class="epub-chapter" id="chapter-{index}">{rendered}</div>')

        if not chapter_html:
            raise EPUBError("这本 EPUB 没有可显示的流式正文。")
        toc = _read_toc(archive, manifest, spine_toc, package_path, chapter_index)
        if not toc:
            toc = tuple(fallback_toc)
        stylesheet = """
            body { color: #25272a; font-size: 15px; line-height: 1.65; margin: 20px 34px 60px; }
            .epub-chapter { margin: 0 auto 44px; max-width: 760px; }
            h1, h2, h3 { margin-top: 1.4em; margin-bottom: .65em; }
            p { margin: .7em 0; }
            .translation { color: #64707a; margin: -.25em 0 .95em; }
            blockquote { color: #58616a; margin-left: 1.5em; }
            img { max-width: 100%; }
            hr { margin: 2em 0; }
        """
        document_html = (
            "<!doctype html><html><head><meta charset=\"utf-8\"><style>" + stylesheet
            + "</style></head><body>" + "".join(chapter_html) + "</body></html>"
        )
        return EPUBBook(title=title, language=language, source_id=source_digest.hexdigest(),
                        html_template=document_html, toc=toc,
                        resources=resources, segments=tuple(segments), chapters=tuple(fallback_toc))
    finally:
        archive.close()


_ALLOWED_TAGS = {
    "a", "b", "blockquote", "br", "cite", "code", "dd", "div", "dl", "dt", "em", "figcaption",
    "figure", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "img", "li", "ol", "p", "pre",
    "q", "small", "span", "strong", "sub", "sup", "table", "tbody", "td", "tfoot", "th", "thead",
    "tr", "u", "ul",
}
_SKIPPED_TAGS = {"audio", "canvas", "iframe", "object", "script", "style", "svg", "video"}
_TRANSLATABLE_TAGS = {"figcaption", "h1", "h2", "h3", "h4", "h5", "h6", "li", "p", "td", "th"}


def _translation_marker(index: int) -> str:
    return f"<!--shengji-translation-{index}-->"


def _render_element(
    element: ElementTree.Element,
    document_path: str,
    chapter: int,
    chapter_index: dict[str, int],
    archive: _Archive,
    manifest: dict[str, tuple[str, str, str]],
    resources: dict[str, bytes],
    resource_paths: dict[str, str],
    segments: list[EPUBSegment],
) -> str:
    tag = _local_name(element.tag)
    if tag in _SKIPPED_TAGS:
        return html.escape(element.tail or "")
    content = html.escape(element.text or "") + "".join(
        _render_element(child, document_path, chapter, chapter_index, archive, manifest,
                        resources, resource_paths, segments)
        for child in element
    )
    if tag not in _ALLOWED_TAGS:
        return content + html.escape(element.tail or "")
    attributes: list[str] = []
    if identifier := element.attrib.get("id"):
        attributes.append(f'id="chapter-{chapter}--{html.escape(identifier, quote=True)}"')
    if tag == "a" and (href := element.attrib.get("href")):
        resolved = _archive_path(href, document_path)
        if resolved and resolved[0] in chapter_index:
            target = chapter_index[resolved[0]]
            anchor = f"chapter-{target}" + (f"--{resolved[1]}" if resolved[1] else "")
            attributes.append(f'href="#{html.escape(anchor, quote=True)}"')
    elif tag == "img" and (source := element.attrib.get("src")):
        resolved = _archive_path(source, document_path)
        media_by_path = {value[0]: value[1] for value in manifest.values()}
        if resolved and resolved[0] in archive.entries and media_by_path.get(resolved[0], "").startswith("image/"):
            resource_url = resource_paths.get(resolved[0])
            if resource_url is None:
                resource_url = f"epub-resource:/{len(resource_paths)}"
                resource_paths[resolved[0]] = resource_url
                resources[resource_url] = archive.read(resolved[0])
            attributes.append(f'src="{resource_url}"')
            if alt := element.attrib.get("alt"):
                attributes.append(f'alt="{html.escape(alt, quote=True)}"')
    for name in ("colspan", "rowspan"):
        if element.attrib.get(name, "").isdigit():
            attributes.append(f'{name}="{element.attrib[name]}"')
    attribute_text = (" " + " ".join(attributes)) if attributes else ""
    if tag in {"br", "hr", "img"}:
        rendered = f"<{tag}{attribute_text}>"
    else:
        marker = ""
        has_nested_segment = any(
            descendant is not element and _local_name(descendant.tag) in _TRANSLATABLE_TAGS
            for descendant in element.iter()
        )
        if tag in _TRANSLATABLE_TAGS and not has_nested_segment and (text := _clean_text(element)):
            segment = EPUBSegment(len(segments), text)
            segments.append(segment)
            marker = _translation_marker(segment.index)
        if tag in {"li", "td", "th"}:
            rendered = f"<{tag}{attribute_text}>{content}{marker}</{tag}>"
        else:
            rendered = f"<{tag}{attribute_text}>{content}</{tag}>{marker}"
    return rendered + html.escape(element.tail or "")


def _read_toc(
    archive: _Archive,
    manifest: dict[str, tuple[str, str, str]],
    spine_toc: str,
    package_path: str,
    chapter_index: dict[str, int],
) -> tuple[EPUBTOCEntry, ...]:
    nav = next((item for item in manifest.values() if "nav" in item[2].split()), None)
    if nav:
        root = archive.xml(nav[0])
        toc_nav = next((element for element in root.iter() if _local_name(element.tag) == "nav"
                        and any(_local_name(name) == "type" and "toc" in value.split()
                                for name, value in element.attrib.items())), None)
        if toc_nav is not None:
            entries: list[EPUBTOCEntry] = []
            _append_nav_entries(toc_nav, nav[0], chapter_index, entries, -1)
            if entries:
                return tuple(entries)
    ncx = manifest.get(spine_toc)
    if ncx:
        root = archive.xml(ncx[0])
        entries = []
        nav_map = next((element for element in root.iter() if _local_name(element.tag) == "navmap"), None)
        if nav_map is not None:
            _append_ncx_entries(nav_map, ncx[0], chapter_index, entries, -1)
        if entries:
            return tuple(entries)
    return ()


def _toc_target(href: str, document_path: str, chapter_index: dict[str, int]) -> str | None:
    resolved = _archive_path(href, document_path)
    if not resolved or resolved[0] not in chapter_index:
        return None
    anchor = f"chapter-{chapter_index[resolved[0]]}"
    return anchor + (f"--{resolved[1]}" if resolved[1] else "")


def _append_nav_entries(
    element: ElementTree.Element,
    document_path: str,
    chapter_index: dict[str, int],
    entries: list[EPUBTOCEntry],
    depth: int,
) -> None:
    next_depth = depth + 1 if _local_name(element.tag) == "ol" else depth
    if _local_name(element.tag) == "a" and (target := _toc_target(
        element.attrib.get("href", ""), document_path, chapter_index
    )):
        label = _clean_text(element)
        if label:
            entries.append(EPUBTOCEntry(label, target, max(0, depth)))
    for child in element:
        _append_nav_entries(child, document_path, chapter_index, entries, next_depth)


def _append_ncx_entries(
    element: ElementTree.Element,
    document_path: str,
    chapter_index: dict[str, int],
    entries: list[EPUBTOCEntry],
    depth: int,
) -> None:
    is_point = _local_name(element.tag) == "navpoint"
    next_depth = depth + 1 if is_point else depth
    if is_point:
        label_element = next((item for item in element.iter() if _local_name(item.tag) == "navlabel"), None)
        content = next((item for item in element if _local_name(item.tag) == "content"), None)
        target = _toc_target(content.attrib.get("src", ""), document_path, chapter_index) if content is not None else None
        label = _clean_text(label_element) if label_element is not None else ""
        if target and label:
            entries.append(EPUBTOCEntry(label, target, max(0, next_depth)))
    for child in element:
        if _local_name(child.tag) == "navpoint":
            _append_ncx_entries(child, document_path, chapter_index, entries, next_depth)
