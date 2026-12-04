"""BBC Learning English episode discovery and audio import."""

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from typing import Callable
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
from xml.etree import ElementTree


PROGRAMME_URL = "https://www.bbc.co.uk/learningenglish/features/6-minute-english"
FEED_URL = "https://podcasts.files.bbci.co.uk/p02pc9tn.rss"
BBC_DOMAINS = ("bbc.co.uk", "bbc.com", "bbci.co.uk")
BBC_AUDIO_CDN = "bbc.pdn.tritondigital.com"
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".aac"}
AUDIO_CONTENT_TYPES = {
    "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a", "audio/aac": ".aac", "audio/x-aac": ".aac",
}
FEATURES_PATH = r"/learningenglish/(?:english/)?features/"


@dataclass(frozen=True)
class BBCProgramme:
    slug: str
    title: str
    url: str
    feed_url: str
    folder_prefix: str
    episode_path: re.Pattern[str]

    def episode_folder(self, identity: str) -> str:
        return f"{self.folder_prefix}-{identity}"


SIX_MINUTE_ENGLISH = BBCProgramme(
    "6-minute-english", "6 Minute English", PROGRAMME_URL, FEED_URL, "BBC-6ME",
    re.compile(FEATURES_PATH + r"6-minute-english(?:[_-]\d{4})?/ep-(\d{6})/?", re.IGNORECASE),
)
REAL_EASY_ENGLISH = BBCProgramme(
    "real-easy-english", "Real Easy English",
    "https://www.bbc.co.uk/learningenglish/english/features/real-easy-english",
    "https://podcasts.files.bbci.co.uk/p0hsrwv5.rss", "BBC-REE",
    re.compile(FEATURES_PATH + r"real-easy-english/(?:ep-)?(\d{6})/?", re.IGNORECASE),
)
BBC_PROGRAMMES = (SIX_MINUTE_ENGLISH, REAL_EASY_ENGLISH)


def is_bbc_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and any(
        host == domain or host.endswith("." + domain) for domain in BBC_DOMAINS
    )


def episode_key(url: str) -> tuple[BBCProgramme, str] | None:
    if not is_bbc_url(url):
        return None
    path = urlsplit(url).path
    for programme in BBC_PROGRAMMES:
        if match := programme.episode_path.fullmatch(path):
            return programme, match[1]
    return None


def episode_id(url: str) -> str | None:
    key = episode_key(url)
    return key[1] if key else None


def catalogue_programme(url: str) -> BBCProgramme | None:
    if not is_bbc_url(url):
        return None
    path = urlsplit(url).path.lower().rstrip("/").replace("/english/features/", "/features/", 1)
    return next((programme for programme in BBC_PROGRAMMES
                 if path == f"/learningenglish/features/{programme.slug}"), None)


def episode_date(identity: str) -> date | None:
    if len(identity) != 6 or not identity.isascii() or not identity.isdecimal():
        return None
    try:
        return datetime.strptime(identity, "%y%m%d").date()
    except ValueError:
        return None


@dataclass(frozen=True)
class Episode:
    id: str
    title: str
    url: str
    audio_url: str = ""
    worksheet_url: str = ""
    transcript_url: str = ""
    video_url: str = ""

    @property
    def date_label(self) -> str:
        published = episode_date(self.id)
        return published.isoformat() if published is not None else self.id

    @property
    def programme(self) -> BBCProgramme:
        key = episode_key(self.url)
        return key[0] if key else SIX_MINUTE_ENGLISH

    @property
    def folder(self) -> str:
        return self.programme.episode_folder(self.id)

    def metadata(self) -> dict[str, str]:
        return {**asdict(self), "programme": self.programme.slug}


class _Page(HTMLParser):
    def __init__(self, html: str, url: str) -> None:
        super().__init__()
        self.url = url
        self.title = ""
        self.links: list[tuple[str, str]] = []
        self._anchor: str | None = None
        self._text: list[str] = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "meta" and attributes.get("property") == "og:title":
            self.title = attributes.get("content") or ""
        elif tag == "a":
            self._anchor = attributes.get("href")
            self._text = []
        elif tag in {"audio", "video", "source"} and attributes.get("src"):
            self.links.append((urljoin(self.url, attributes["src"]), tag))

    def handle_data(self, data):
        if self._anchor is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._anchor is not None:
            self.links.append((urljoin(self.url, self._anchor), " ".join(" ".join(self._text).split())))
            self._anchor = None


def _is_bbc_audio_cdn(url: str) -> bool:
    try:
        address = urlsplit(url)
        return (
            address.hostname == BBC_AUDIO_CDN
            and address.scheme in {"http", "https"}
            and address.port in (None, 443 if address.scheme == "https" else 80)
            and address.username is None and address.password is None
        )
    except ValueError:
        return False


def _validate_audio_redirect(url: str) -> None:
    if not (is_bbc_url(url) or _is_bbc_audio_cdn(url)):
        try:
            host = urlsplit(url).hostname or "未知地址"
        except ValueError:
            host = "未知地址"
        raise ValueError(f"BBC 音频跳转到了未允许的域名：{host}。")


class _BBCAudioRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_audio_redirect(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, *, audio: bool = False):
    if not is_bbc_url(url):
        raise ValueError("资源地址不是 BBC 链接。")
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    if audio:
        response = build_opener(_BBCAudioRedirects()).open(request, timeout=8)
        try:
            _validate_audio_redirect(response.geturl())
        except ValueError:
            response.close()
            raise
        return response
    response = urlopen(request, timeout=8)
    if not is_bbc_url(response.geturl()):
        response.close()
        raise ValueError("资源链接跳转到了 BBC 之外。")
    return response


def _read(url: str) -> str:
    with _open(url) as response:
        body = response.read(8_000_001)
        if len(body) > 8_000_000:
            raise ValueError("BBC 页面或节目列表超出大小限制。")
        return body.decode("utf-8-sig", errors="replace")


def parse_episode(html: str, url: str, fallback: Episode) -> Episode:
    page = _Page(html, url)
    resources: dict[str, str] = {}
    for link, label in page.links:
        if not is_bbc_url(link):
            continue
        path = urlsplit(link).path.lower()
        suffix = Path(path).suffix
        hint = f"{path} {label.lower()}"
        if suffix in AUDIO_EXTENSIONS:
            resources.setdefault("audio_url", link)
        elif suffix == ".pdf":
            if re.search(r"work\s*sheet|activity|exercise", hint):
                resources.setdefault("worksheet_url", link)
            elif re.search(r"transcript|script", hint):
                resources.setdefault("transcript_url", link)
        elif suffix in {".mp4", ".mov", ".webm"}:
            resources.setdefault("video_url", link)
    title = re.sub(r"^BBC Learning English\s*[-–—]\s*", "", page.title.strip())
    if " / " in title:
        title = title.rsplit(" / ", 1)[-1].strip()
    return Episode(fallback.id, title or fallback.title, url, **{
        key: resources.get(key) or getattr(fallback, key)
        for key in ("audio_url", "worksheet_url", "transcript_url", "video_url")
    })


def parse_catalog(html: str, url: str, programme: BBCProgramme = SIX_MINUTE_ENGLISH) -> list[Episode]:
    episodes = {}
    for link, title in _Page(html, url).links:
        key = episode_key(link)
        if key is None or key[0] != programme:
            continue
        identity = key[1]
        if identity not in episodes or not episodes[identity].title:
            episodes[identity] = Episode(identity, title, link)
    return list(episodes.values())


def parse_feed(xml: str, programme: BBCProgramme = SIX_MINUTE_ENGLISH) -> list[Episode]:
    episodes = []
    for item in ElementTree.fromstring(xml).findall("./channel/item"):
        description = item.findtext("description", "")
        candidates = [item.findtext("link", "")]
        candidates.extend(url.rstrip(").,;") for url in re.findall(r'https?://[^\s<>"\']+', description))
        link = next((url for url in candidates if (key := episode_key(url)) and key[0] == programme), "")
        identity = episode_id(link)
        if not identity:
            continue
        enclosure = item.find("enclosure")
        audio = enclosure.get("url", "") if enclosure is not None else ""
        episodes.append(Episode(identity, item.findtext("title", "").strip(), link,
                                audio_url=audio if is_bbc_url(audio) else ""))
    return episodes


def fetch_catalog(programme: BBCProgramme = SIX_MINUTE_ENGLISH) -> list[Episode]:
    try:
        html = _read(programme.url)
        episodes = parse_catalog(html, programme.url, programme)
        if not episodes and programme == SIX_MINUTE_ENGLISH:
            annual = sorted({link for link, _ in _Page(html, programme.url).links
                             if is_bbc_url(link) and re.fullmatch(
                                 r"/learningenglish/(?:english/)?features/6-minute-english[_-]\d{4}/?",
                                 urlsplit(link).path,
                             )}, key=lambda url: urlsplit(url).path.rstrip("/")[-4:], reverse=True)
            if annual:
                episodes = parse_catalog(_read(annual[0]), annual[0], programme)
        if episodes:
            return sorted(episodes, key=lambda item: item.id, reverse=True)[:12]
    except (OSError, ValueError):
        pass
    try:
        episodes = parse_feed(_read(programme.feed_url), programme)
    except (OSError, ValueError, ElementTree.ParseError) as exc:
        raise RuntimeError("无法读取 BBC 节目列表，请稍后刷新或粘贴单集链接。") from exc
    if not episodes:
        raise RuntimeError("BBC 节目列表中没有找到单集链接。")
    unique = {episode.id: episode for episode in episodes}
    return sorted(unique.values(), key=lambda item: item.id, reverse=True)[:12]


def resolve_episode(
    url: str, selected: Episode | None = None, *, report: Callable[[str], None] | None = None,
) -> Episode:
    key = episode_key(url)
    if not key:
        raise ValueError("请使用受支持的 BBC Learning English 单集链接。")
    programme, identity = key
    episode = selected if selected and episode_key(selected.url) == key else Episode(
        identity, f"{programme.title} · {identity}", url
    )
    def note(message: str) -> None:
        if report is not None:
            report(message)

    try:
        # Distinguish a webpage audio link from a URL inherited from the catalogue.
        page = parse_episode(_read(url), url, replace(episode, audio_url=""))
    except (OSError, ValueError) as exc:
        note(f"单集网页读取失败：{exc}")
    else:
        if page.audio_url:
            return page
        episode = replace(page, audio_url=episode.audio_url)
        note("单集网页未找到音频直链")
    if episode.audio_url:
        note("改用节目列表中的音频链接")
        return episode
    try:
        feed = parse_feed(_read(programme.feed_url), programme)
        match = next((item for item in feed if item.id == identity), None)
    except (OSError, ValueError, ElementTree.ParseError) as exc:
        note(f"BBC 播客 RSS 读取失败：{exc}")
        match = None
    if match and match.audio_url:
        note("改用 BBC 播客 RSS 音频")
        return replace(episode, audio_url=match.audio_url,
                       title=match.title if episode.title.endswith(f"· {identity}") and match.title else episode.title)
    raise RuntimeError("未找到本期可下载的 BBC 音频。可打开官网获取音频后使用本地文件导入。")


def download_episode_audio(episode: Episode, directory: Path, cancelled) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    suffix = Path(urlsplit(episode.audio_url).path).suffix.lower()
    with _open(episode.audio_url, audio=True) as response:
        content_type = response.headers.get_content_type()
        if not (audio_suffix := AUDIO_CONTENT_TYPES.get(content_type)):
            # BBC's own downloads can send a generic binary content type.
            if content_type == "application/octet-stream" and is_bbc_url(response.geturl()) and suffix in AUDIO_EXTENSIONS:
                audio_suffix = suffix
        if not audio_suffix:
            raise RuntimeError("BBC 链接没有返回可播放的音频文件。")
        target = directory / f"audio{audio_suffix}"
        temporary = None
        try:
            with NamedTemporaryFile(dir=directory, delete=False) as output:
                temporary = Path(output.name)
                while True:
                    if cancelled():
                        raise RuntimeError("操作已取消。")
                    chunk = response.read(128 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
                if not output.tell():
                    raise RuntimeError("BBC 返回了空音频文件。")
            temporary.replace(target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return target
