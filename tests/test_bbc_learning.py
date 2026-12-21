import io
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import HTTPHandler, HTTPSHandler, ProxyHandler, Request, build_opener
from urllib.response import addinfourl

from bbc_learning import (
    FEED_URL, PROGRAMME_URL, REAL_EASY_ENGLISH, Episode, _read, catalogue_programme, download_episode_audio, episode_id,
    fetch_catalog, parse_episode, resolve_episode,
)


EPISODE_URL = (
    "https://www.bbc.co.uk/learningenglish/english/features/6-minute-english_2026/ep-260910"
)
AUDIO_URL = "https://downloads.bbc.co.uk/learningenglish/example.mp3"
WORKSHEET_URL = "https://downloads.bbc.co.uk/learningenglish/example_worksheet.pdf"
CDN_URL = "http://bbc.pdn.tritondigital.com/audio/example.mp3"
REAL_EASY_URL = REAL_EASY_ENGLISH.url + "/261127"
PAGE = f"""
<meta property="og:title" content="BBC Learning English - 6 Minute English / Can apps teach you a language?">
<a href="{AUDIO_URL}">Audio</a>
<a href="{WORKSHEET_URL}?download=1"><span>Worksheet</span></a>
<a href="//downloads.bbc.co.uk/learningenglish/example_transcript.pdf">PDF</a>
<a href="https://downloads.bbc.co.uk/learningenglish/example.mp4">Video</a>
"""
FEED = f"""<rss><channel><item><title>Can apps teach you a language?</title>
<description><![CDATA[Find a transcript: <a href="{EPISODE_URL}">BBC</a>]]></description>
<enclosure url="{AUDIO_URL}" type="audio/mpeg"/>
</item></channel></rss>"""


class StubAudioTransport(HTTPHandler, HTTPSHandler):
    def __init__(self, responses):
        super().__init__()
        self.responses = responses
        self.visited = []

    def respond(self, request):
        url = request.full_url
        self.visited.append(url)
        code, headers, data = self.responses[url]
        message = Message()
        for key, value in headers.items():
            message[key] = value
        response = addinfourl(io.BytesIO(data), message, url, code)
        response.msg = "test response"
        return response

    http_open = https_open = respond


class BBCSourceTests(unittest.TestCase):
    def test_identity_handles_bbc_aliases_but_rejects_other_sites(self):
        self.assertEqual(episode_id(EPISODE_URL + "?ref=share"), "260910")
        self.assertEqual(episode_id(EPISODE_URL.replace("bbc.co.uk", "bbc.com")), "260910")
        self.assertIsNone(episode_id(EPISODE_URL.replace("bbc.co.uk", "bbc.co.uk.fake.net")))
        self.assertIsNone(episode_id(PROGRAMME_URL))

    def test_episode_links_distinguish_worksheet_and_transcript(self):
        episode = parse_episode(PAGE, EPISODE_URL, Episode("260910", "", EPISODE_URL))
        self.assertEqual(episode.title, "Can apps teach you a language?")
        self.assertEqual(episode.audio_url, AUDIO_URL)
        self.assertEqual(episode.worksheet_url, WORKSHEET_URL + "?download=1")
        self.assertTrue(episode.transcript_url.endswith("_transcript.pdf"))
        self.assertTrue(episode.video_url.endswith(".mp4"))
        self.assertEqual(episode.date_label, "2026-09-10")

    def test_catalog_sorts_and_deduplicates_site_entries(self):
        newer = EPISODE_URL.replace("260910", "261126")
        html = f'<a href="{EPISODE_URL}">September</a><a href="{newer}">November</a>'
        html += f'<a href="{EPISODE_URL}?ref=duplicate">Duplicate</a>'
        with patch("bbc_learning._read", return_value=html):
            self.assertEqual([item.id for item in fetch_catalog()], ["261126", "260910"])

    def test_catalog_does_not_discard_episodes_older_than_the_latest_twelve(self):
        links = "".join(
            f'<a href="{EPISODE_URL.replace("260910", f"26{month:02d}01")}">Month {month}</a>'
            for month in range(1, 13)
        )
        older = EPISODE_URL.replace("260910", "251201")
        with patch("bbc_learning._read", return_value=links + f'<a href="{older}">Older</a>'):
            catalog = fetch_catalog()
        self.assertEqual(len(catalog), 13)
        self.assertEqual(catalog[-1].id, "251201")

    def test_real_easy_uses_own_catalog_and_prefers_official_audio_to_video_or_feed(self):
        self.assertEqual(catalogue_programme(REAL_EASY_ENGLISH.url + "/?ref=share"), REAL_EASY_ENGLISH)
        self.assertIsNone(catalogue_programme(REAL_EASY_URL))
        html = f'<a href="{EPISODE_URL}">6 Minute English</a><a href="{REAL_EASY_URL}">Talking about tea</a>'
        with patch("bbc_learning._read", return_value=html):
            self.assertEqual([item.url for item in fetch_catalog(REAL_EASY_ENGLISH)], [REAL_EASY_URL])
        with patch("bbc_learning._read", return_value=PAGE) as read:
            result = resolve_episode(REAL_EASY_URL)
        self.assertEqual(result.audio_url, AUDIO_URL)
        self.assertTrue(result.video_url.endswith(".mp4"))
        self.assertEqual(result.folder, "BBC-REE-261127")
        self.assertEqual(result.metadata()["programme"], "real-easy-english")
        read.assert_called_once_with(REAL_EASY_URL)

    def test_real_easy_uses_its_own_rss_when_site_is_unavailable(self):
        feed = FEED.replace(EPISODE_URL, REAL_EASY_URL)
        with patch("bbc_learning._read", side_effect=[URLError("site unavailable"), feed]) as read:
            result = resolve_episode(REAL_EASY_URL)
        self.assertEqual(result.audio_url, AUDIO_URL)
        self.assertEqual(read.call_args.args, (REAL_EASY_ENGLISH.feed_url,))

    def test_rss_fallback_does_not_require_optional_resources(self):
        def read(url):
            if url == FEED_URL:
                return FEED
            raise URLError("page unavailable")

        with patch("bbc_learning._read", side_effect=read):
            catalog = fetch_catalog()
            notes = []
            episode = resolve_episode(EPISODE_URL, report=notes.append)
        self.assertEqual(catalog[0].id, episode.id)
        self.assertEqual(episode.audio_url, AUDIO_URL)
        self.assertFalse(episode.worksheet_url)
        self.assertTrue(notes[0].startswith("单集网页读取失败"))
        self.assertIn("改用 BBC 播客 RSS 音频", notes)

    def test_audio_accepts_bbc_triton_redirect_chain(self):
        secure_cdn = CDN_URL.replace("http:", "https:")
        transport = StubAudioTransport({
            AUDIO_URL: (302, {"Location": secure_cdn}, b""),
            secure_cdn: (302, {"Location": CDN_URL}, b""),
            CDN_URL: (200, {"Content-Type": "audio/mpeg"}, b"sample audio"),
        })
        with tempfile.TemporaryDirectory() as temp, patch(
            "bbc_learning.build_opener", side_effect=lambda redirects: build_opener(ProxyHandler({}), transport, redirects)
        ):
            episode = Episode("260910", "Title", EPISODE_URL, audio_url=AUDIO_URL)
            path = download_episode_audio(episode, Path(temp), lambda: False)
            self.assertEqual(path.name, "audio.mp3")
            self.assertEqual(path.read_bytes(), b"sample audio")
        self.assertEqual(transport.visited, [AUDIO_URL, secure_cdn, CDN_URL])

    def test_audio_blocks_untrusted_redirect_before_requesting_it(self):
        for other in (CDN_URL.replace(".com/", ".com.invalid/"), CDN_URL.replace(".com/", ".com:8080/")):
            with self.subTest(other=other):
                transport = StubAudioTransport({AUDIO_URL: (302, {"Location": other}, b"")})
                with tempfile.TemporaryDirectory() as temp, patch(
                    "bbc_learning.build_opener", side_effect=lambda redirects: build_opener(ProxyHandler({}), transport, redirects)
                ):
                    episode = Episode("260910", "Title", EPISODE_URL, audio_url=AUDIO_URL)
                    with self.assertRaisesRegex(ValueError, "未允许的域名"):
                        download_episode_audio(episode, Path(temp), lambda: False)
                self.assertEqual(transport.visited, [AUDIO_URL])

    def test_triton_response_must_be_audio_and_is_not_allowed_for_pages(self):
        transport = StubAudioTransport({
            AUDIO_URL: (302, {"Location": CDN_URL}, b""),
            CDN_URL: (200, {"Content-Type": "text/html"}, b"<html>Error</html>"),
        })
        with tempfile.TemporaryDirectory() as temp, patch(
            "bbc_learning.build_opener", side_effect=lambda redirects: build_opener(ProxyHandler({}), transport, redirects)
        ):
            episode = Episode("260910", "Title", EPISODE_URL, audio_url=AUDIO_URL)
            with self.assertRaisesRegex(RuntimeError, "没有返回可播放的音频"):
                download_episode_audio(episode, Path(temp), lambda: False)
            self.assertEqual(list(Path(temp).iterdir()), [])

        with patch("bbc_learning.urlopen", return_value=transport.respond(Request(CDN_URL))):
            with self.assertRaisesRegex(ValueError, "跳转到了 BBC 之外"):
                _read(EPISODE_URL)

    def test_cancelled_download_leaves_no_partial_file(self):
        episode = Episode("260910", "Title", EPISODE_URL, audio_url=AUDIO_URL)
        response = io.BytesIO(b"sample audio")
        response.headers = Message()
        response.headers["Content-Type"] = "audio/mpeg"
        with tempfile.TemporaryDirectory() as temp, patch("bbc_learning._open", return_value=response):
            directory = Path(temp)
            cancelled = iter((False, True)).__next__
            with self.assertRaisesRegex(RuntimeError, "取消"):
                download_episode_audio(episode, directory, cancelled)
            self.assertEqual(list(directory.iterdir()), [])
