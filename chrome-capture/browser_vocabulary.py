"""Desktop dictionary and pronunciation data for Chrome's lookup bubble."""

import base64
import io
import plistlib
import re
import sqlite3
import subprocess
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from dictionary_library import DictionaryLibrary, exchange_items
from eudic_wordmap import EudicWordMap
from vocabulary_store import DATA, local_recordings, wiktionary_pronunciations


PREFERENCES = Path.home() / "Library/Preferences/com.localtranscriber.LocalTranscriber.plist"
VOICES = {"en-GB": ("英音", "Daniel"), "en-US": ("美音", "Samantha")}
MAX_AUDIO_BYTES = 560 * 1024
AUDIO_TYPES = {
    ".flac": "audio/flac", ".m4a": "audio/mp4", ".mp3": "audio/mpeg",
    ".ogg": "audio/ogg", ".wav": "audio/wav",
}


def preferences():
    try:
        with PREFERENCES.open("rb") as stream:
            return plistlib.load(stream)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return {}


def primary_library(database):
    preferred = preferences().get("vocabulary.primaryLibrary")
    libraries = database.with_name(f"{database.name}.dictionaries")
    fallback = None
    for path in sorted(libraries.glob("*.library.sqlite")):
        try:
            library = DictionaryLibrary(path)
        except (OSError, ValueError, sqlite3.Error):
            continue
        if library.id == preferred:
            return library
        if fallback is None:
            fallback = library
    return fallback


def word_map(word):
    saved = preferences().get("vocabulary.wordmapPath")
    project = DATA.parent
    paths = [DATA / "local/en_wordmap.eudic", project / "downloads/en_wordmap.eudic",
             project.parent / "en_wordmap.eudic"]
    if saved and Path(saved).expanduser() != paths[-1]:
        paths.insert(0, Path(saved).expanduser())
    try:
        path = next((path for path in paths if path.is_file()), None)
        if path is None:
            return []
        graph = EudicWordMap(path)
        senses = []
        for sense, pos, meaning in graph.senses(word):
            groups = {
                kind: [[label, gloss] for label, _, gloss in nodes]
                for kind, nodes in graph.relations(sense).items()
            }
            if groups:
                senses.append({"label": f"{pos} {meaning}".strip(), "groups": groups})
        return senses
    except (OSError, ValueError):
        return []


def lookup(database, word):
    library = primary_library(database)
    entries = library.lookup(word) if library else []
    lines = []
    lemmas = []
    phonetics = []
    parts_of_speech = []
    for entry in entries:
        for section in (entry.translation, entry.definition):
            lines.extend(line.strip()[:500] for line in section.replace(r"\n", "\n").splitlines() if line.strip())
        lemmas.extend(form for key, form in exchange_items(entry.exchange) if key == "0" and form.casefold() != word)
        parts_of_speech.extend(re.findall(r"([a-z]+):\d+", entry.pos))
        if ipa := entry.phonetic.strip():
            phonetics.append(ipa if "/" in ipa or ipa.startswith("[") else f"/{ipa}/")
    regional = {}
    for (_, _, accent, _), ipa in wiktionary_pronunciations(word):
        if ipa:
            regional.setdefault(accent, ipa)
    return {
        "definitions": list(dict.fromkeys(lines))[:40],
        "wordMap": word_map(word),
        "lemmas": list(dict.fromkeys(lemmas))[:5],
        "partsOfSpeech": list(dict.fromkeys(parts_of_speech))[:5],
        "phonetic": " · ".join(dict.fromkeys(phonetics))[:200],
        "accents": {code: regional.get(name, "") for code, (name, _) in VOICES.items()},
        "lookupStatus": "" if lines else (
            f"{library.title}暂无此词的释义。" if library else "请先在声迹设置主词库。"
        ),
    }


def pronunciation(word, accent):
    if not isinstance(accent, str) or accent not in VOICES:
        raise ValueError("无法识别发音口音。")
    name, voice = VOICES[accent]
    try:
        recordings = [recording for recording, _ in wiktionary_pronunciations(word)]
    except (sqlite3.Error, OSError):
        recordings = []
    try:
        recordings.extend(local_recordings(word))
    except (OSError, ImportError):
        pass
    with TemporaryDirectory() as directory:
        root = Path(directory)
        output = root / "word.wav"
        for url, _, recording_accent, _ in recordings:
            if recording_accent != name:
                continue
            address = urlsplit(url)
            if address.scheme == "file" and not address.netloc:
                try:
                    return audio_reply(Path(unquote(address.path)), "真人发音")
                except (OSError, ValueError, wave.Error):
                    continue
        try:
            return synthesize(word, accent, voice, output)
        except (OSError, ValueError, wave.Error, subprocess.SubprocessError) as error:
            raise ValueError("无法播放发音，请检查 macOS 的英语语音。") from error


def synthesize(word, accent, voice, destination):
    destination.unlink(missing_ok=True)
    command = ["/usr/bin/say", "-o", str(destination), "--file-format=WAVE", "--data-format=LEI16@24000"]
    try:
        subprocess.run([*command, "-v", voice, "--", word], check=True, capture_output=True, timeout=8)
        return audio_reply(destination, "系统发音")
    except (OSError, ValueError, wave.Error, subprocess.CalledProcessError):
        destination.unlink(missing_ok=True)
        voices = subprocess.run(
            ["/usr/bin/say", "-v", "?"], capture_output=True, check=True, timeout=5, text=True,
        ).stdout
        # The voice list prints each name followed by a locale and a sample sentence.
        candidates = re.findall(r"^(.+?)\s+(en_[A-Z]{2})\s+#", voices, re.MULTILINE)
        alternate = next((name.strip() for name, locale in candidates if locale == accent.replace("-", "_")
                          and name.strip() != voice), None)
        if alternate is None:
            raise
        subprocess.run([*command, "-v", alternate, "--", word], check=True, capture_output=True, timeout=8)
        return audio_reply(destination, "系统发音")


def audio_reply(path, source):
    mime = AUDIO_TYPES.get(path.suffix.lower())
    if not mime or not 44 < path.stat().st_size <= MAX_AUDIO_BYTES:
        raise ValueError("发音长度不符合要求。")
    data = path.read_bytes()
    if mime == "audio/wav":
        with wave.open(io.BytesIO(data)) as track:
            if not track.getnframes():
                raise ValueError("发音音频为空。")
    return {"audio": base64.b64encode(data).decode("ascii"), "mime": mime, "audioSource": source}
