"""Build and query the local Open English WordNet index for the vocabulary map."""

import argparse
import gzip
import json
import re
import sqlite3
import tarfile
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from xml.etree import ElementTree


DATABASE = Path(__file__).resolve().parent / "downloads" / "wordnet-graph.sqlite3"
STUDY_DATA = Path(__file__).resolve().parent / "vocabulary_data" / "ielts_graph_pilot.json"
COLLOCATION_DATA = Path(__file__).resolve().parent / "vocabulary_data" / "collocations.jsonl"
SOURCE_CATALOG = Path(__file__).resolve().parent / "vocabulary_data" / "sources.json"
ILI = re.compile(r"i[0-9]+")
HAN = re.compile(r"[\u3400-\u9fff]")
COLLOCATION_PATTERNS = frozenset({
    "adjective_noun", "adverb_adjective", "fixed_phrase", "noun_noun",
    "noun_preposition", "prepositional_phrase", "verb_adverb", "verb_noun",
    "verb_noun_preposition", "verb_preposition", "other",
})
COLLOCATION_STATUSES = frozenset({"generated", "verified", "reviewed", "published", "pilot"})
COLLOCATION_FREQUENCIES = frozenset({"", "high", "medium", "low"})
COLLOCATION_REGISTERS = frozenset({
    "", "neutral", "formal", "informal", "academic", "literary", "technical",
})
COLLOCATION_ROLES = frozenset({"head", "dependent", "other"})


@dataclass(frozen=True)
class Collocation:
    text: str
    translation: str
    pattern: str
    register: str
    frequency: str
    example: str
    example_translation: str
    sources: tuple[str, ...]
    meaning_en: str = ""


@dataclass(frozen=True)
class CollocationValidationIssue:
    level: str
    line: int
    message: str


@dataclass(frozen=True)
class CollocationValidationReport:
    total: int
    headwords: int
    with_translation: int
    with_sense: int
    with_examples: int
    with_frequency: int
    with_register: int
    with_sources: int
    with_license: int
    with_redistributable_source: int
    statuses: tuple[tuple[str, int], ...]
    issues: tuple[CollocationValidationIssue, ...]

    @property
    def errors(self) -> tuple[CollocationValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.level == "error")

    @property
    def warnings(self) -> tuple[CollocationValidationIssue, ...]:
        return tuple(issue for issue in self.issues if issue.level == "warning")


def word_key(word: str) -> str:
    return " ".join(word.replace("_", " ").casefold().split())


@lru_cache(maxsize=4)
def load_source_catalog(path: Path = SOURCE_CATALOG) -> dict[str, dict]:
    with path.open(encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(item, dict) for key, item in value.items()
    ):
        raise ValueError("数据源目录必须是以 source_key 为键的 JSON 对象。")
    return value


def _resolved_source(item: dict, catalog: dict[str, dict]) -> dict:
    key = str(item.get("source_key", "")).strip()
    return {**catalog.get(key, {}), **item}


def validate_collocations(
    source: Path, db: sqlite3.Connection | None = None,
) -> CollocationValidationReport:
    issues = []
    seen = {}
    headwords = set()
    statuses = Counter()
    total = with_translation = with_sense = with_examples = 0
    with_frequency = with_register = with_sources = with_license = 0
    with_redistributable_source = 0
    catalog = load_source_catalog()
    can_check_senses = bool(db is not None and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='senses'"
    ).fetchone())

    def issue(level: str, line: int, message: str) -> None:
        issues.append(CollocationValidationIssue(level, line, message))

    with source.open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as error:
                issue("error", line_number, f"JSON 格式错误：{error.msg}")
                continue
            if not isinstance(row, dict):
                issue("error", line_number, "每行必须是一个 JSON 对象")
                continue
            total += 1
            text = " ".join(str(row.get("text", "")).split())
            normalized = word_key(text)
            if not text:
                issue("error", line_number, "缺少 text")
            elif normalized in seen:
                issue("error", line_number, f"与第 {seen[normalized]} 行重复：{text}")
            else:
                seen[normalized] = line_number

            translation = str(row.get("translation_zh", "")).strip()
            if translation:
                with_translation += 1
            else:
                issue("warning", line_number, "缺少中文解释 translation_zh")

            pattern = str(row.get("pattern_type", "")).strip()
            if pattern not in COLLOCATION_PATTERNS:
                issue("error", line_number, f"未知搭配类型 pattern_type：{pattern or '空'}")
            status = str(row.get("status", "")).strip()
            statuses[status or "空"] += 1
            if status not in COLLOCATION_STATUSES:
                issue("error", line_number, f"未知审核状态 status：{status or '空'}")
            frequency = str(row.get("frequency_band", "")).strip()
            if frequency not in COLLOCATION_FREQUENCIES:
                issue("error", line_number, f"未知频率 frequency_band：{frequency}")
            elif frequency:
                with_frequency += 1
            register = str(row.get("register", "")).strip()
            if register not in COLLOCATION_REGISTERS:
                issue("error", line_number, f"未知语域 register：{register}")
            elif register:
                with_register += 1

            targets = row.get("targets")
            if not isinstance(targets, list) or not targets:
                issue("error", line_number, "targets 必须是非空数组")
                targets = []
            target_keys = set()
            linked = False
            target_words = []
            for target in targets:
                if not isinstance(target, dict):
                    issue("error", line_number, "target 必须是对象")
                    continue
                word = " ".join(str(target.get("lemma", "")).split())
                role = str(target.get("role", "head"))
                sense_id = str(target.get("sense_source_key", "")).strip()
                if not word:
                    issue("error", line_number, "target 缺少 lemma")
                else:
                    headwords.add(word_key(word))
                    target_words.append(word_key(word))
                if role not in COLLOCATION_ROLES:
                    issue("error", line_number, f"未知 target role：{role}")
                key = (word_key(word), role)
                if key in target_keys:
                    issue("error", line_number, f"重复 target：{word} / {role}")
                target_keys.add(key)
                if sense_id:
                    linked = True
                    if can_check_senses and not db.execute(
                        "SELECT 1 FROM senses WHERE id = ?", (sense_id,)
                    ).fetchone():
                        issue("error", line_number, f"引用了不存在的义项：{sense_id}")
                else:
                    issue("warning", line_number, f"target {word or '空'} 尚未关联 WordNet 义项")
            if linked:
                with_sense += 1

            members = row.get("members")
            if members is not None:
                if not isinstance(members, list) or not members:
                    issue("error", line_number, "members 必须是非空数组")
                else:
                    positions = set()
                    for fallback, member in enumerate(members, 1):
                        if not isinstance(member, dict):
                            issue("error", line_number, "member 必须是对象")
                            continue
                        surface = str(member.get("surface") or member.get("lemma") or "").strip()
                        position = member.get("position", fallback)
                        if not surface:
                            issue("error", line_number, "member 缺少 surface 或 lemma")
                        if not isinstance(position, int) or position < 1 or position in positions:
                            issue("error", line_number, f"member position 无效或重复：{position}")
                        positions.add(position)

            sources = row.get("sources")
            if not isinstance(sources, list) or not sources:
                issue("warning", line_number, "缺少数据来源 sources")
                sources = []
            valid_source = False
            resolved_sources = []
            for item in sources:
                if not isinstance(item, dict):
                    issue("error", line_number, "source 必须是对象")
                    continue
                source_key = str(item.get("source_key", "")).strip()
                if source_key and source_key not in catalog:
                    issue("error", line_number, f"未知数据源 source_key：{source_key}")
                resolved = _resolved_source(item, catalog)
                resolved_sources.append(resolved)
                url = str(resolved.get("url") or resolved.get("homepage") or "").strip()
                address = urlsplit(url)
                if address.scheme not in {"http", "https"} or not address.netloc:
                    issue("error", line_number, f"来源 URL 无效：{url or '空'}")
                else:
                    valid_source = True
            licensed_source = bool(resolved_sources) and all(
                str(item.get("license", "")).strip() for item in resolved_sources
            )
            redistributable_source = bool(resolved_sources) and all(
                item.get("redistributable") is True for item in resolved_sources
            )
            if valid_source:
                with_sources += 1
            if licensed_source:
                with_license += 1
            elif sources:
                issue("warning", line_number, "来源尚未填写 license")
            if redistributable_source:
                with_redistributable_source += 1
            elif sources:
                issue("warning", line_number, "来源尚未确认可再分发，仅可用于试点")

            examples = row.get("examples")
            if examples is not None and not isinstance(examples, list):
                issue("error", line_number, "examples 必须是数组")
                examples = []
            examples = examples or []
            if examples:
                with_examples += 1
            example_sources_ready = bool(examples)
            for example in examples:
                if not isinstance(example, dict):
                    issue("error", line_number, "example 必须是对象")
                    example_sources_ready = False
                    continue
                example_text = word_key(str(example.get("text_en", "")))
                example_status = str(example.get("status", "generated")).strip()
                if example_status not in COLLOCATION_STATUSES:
                    issue("error", line_number, f"未知例句审核状态 status：{example_status or '空'}")
                if not example_text:
                    issue("error", line_number, "example 缺少 text_en")
                elif target_words and not any(word in example_text for word in target_words):
                    issue("warning", line_number, "例句中未找到目标词，请人工确认词形变化")
                example_source = example.get("source")
                if not isinstance(example_source, dict):
                    example_sources_ready = False
                    issue("warning", line_number, "例句缺少可追溯来源 source")
                    continue
                source_key = str(example_source.get("source_key", "")).strip()
                if source_key and source_key not in catalog:
                    example_sources_ready = False
                    issue("error", line_number, f"例句引用了未知数据源 source_key：{source_key}")
                    continue
                resolved = _resolved_source(example_source, catalog)
                url = str(resolved.get("url") or resolved.get("homepage") or "").strip()
                address = urlsplit(url)
                ready = (
                    address.scheme in {"http", "https"} and bool(address.netloc)
                    and bool(str(resolved.get("license", "")).strip())
                    and resolved.get("redistributable") is True
                )
                if not ready:
                    example_sources_ready = False
                    issue("warning", line_number, "例句来源缺少有效 URL、授权或再分发许可")

            if status == "published":
                requirements = (
                    (bool(translation), "中文解释"), (linked, "WordNet 义项"),
                    (valid_source, "数据来源"), (licensed_source, "来源授权"),
                    (redistributable_source, "可再分发来源"), (bool(examples), "例句"),
                    (example_sources_ready, "可追溯且可再分发的例句来源"),
                )
                missing = "、".join(label for present, label in requirements if not present)
                if missing:
                    issue("error", line_number, f"published 数据缺少：{missing}")

    return CollocationValidationReport(
        total, len(headwords), with_translation, with_sense, with_examples,
        with_frequency, with_register, with_sources, with_license,
        with_redistributable_source, tuple(sorted(statuses.items())), tuple(issues),
    )


def format_collocation_report(report: CollocationValidationReport) -> str:
    def ratio(value: int) -> str:
        percent = value / report.total * 100 if report.total else 0
        return f"{value}/{report.total}（{percent:.0f}%）"

    status_text = "、".join(f"{name} {count}" for name, count in report.statuses) or "无"
    lines = [
        "搭配数据质量报告",
        f"搭配数量：{report.total}",
        f"目标词数量：{report.headwords}",
        f"中文解释：{ratio(report.with_translation)}",
        f"关联义项：{ratio(report.with_sense)}",
        f"包含例句：{ratio(report.with_examples)}",
        f"标注频率：{ratio(report.with_frequency)}",
        f"标注语域：{ratio(report.with_register)}",
        f"包含来源：{ratio(report.with_sources)}",
        f"明确授权：{ratio(report.with_license)}",
        f"可再分发来源：{ratio(report.with_redistributable_source)}",
        f"审核状态：{status_text}",
        f"错误：{len(report.errors)}；警告：{len(report.warnings)}",
    ]
    for item in report.issues[:20]:
        label = "错误" if item.level == "error" else "警告"
        lines.append(f"- 第 {item.line} 行 [{label}] {item.message}")
    if len(report.issues) > 20:
        lines.append(f"- 其余 {len(report.issues) - 20} 项已省略")
    return "\n".join(lines)


def _create_collocation_schema(db: sqlite3.Connection) -> None:
    db.executescript("""
        CREATE TABLE IF NOT EXISTS dictionary_metadata (
            key TEXT PRIMARY KEY, value TEXT NOT NULL
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS sources (
            id INTEGER PRIMARY KEY, source_key TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL, url TEXT NOT NULL UNIQUE,
            license TEXT NOT NULL DEFAULT '', attribution TEXT NOT NULL DEFAULT '',
            retrieved_at TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS collocations (
            id INTEGER PRIMARY KEY, text TEXT NOT NULL, normalized TEXT NOT NULL UNIQUE,
            translation_zh TEXT NOT NULL DEFAULT '', pattern_type TEXT NOT NULL DEFAULT '',
            register TEXT NOT NULL DEFAULT '', frequency_band TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'generated', note TEXT NOT NULL DEFAULT '',
            meaning_en TEXT NOT NULL DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS collocation_targets (
            collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
            word TEXT NOT NULL, lookup TEXT NOT NULL, sense_id TEXT,
            role TEXT NOT NULL DEFAULT 'head',
            PRIMARY KEY (collocation_id, lookup, role)
        ) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS collocation_targets_lookup
            ON collocation_targets(lookup, sense_id);
        CREATE TABLE IF NOT EXISTS collocation_members (
            collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
            position INTEGER NOT NULL, surface TEXT NOT NULL, lookup TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'other',
            PRIMARY KEY (collocation_id, position)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS collocation_sources (
            collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
            source_id INTEGER NOT NULL REFERENCES sources(id),
            source_record_key TEXT NOT NULL DEFAULT '', confidence TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (collocation_id, source_id)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS examples (
            id INTEGER PRIMARY KEY, text_en TEXT NOT NULL, translation_zh TEXT NOT NULL DEFAULT '',
            source_id INTEGER REFERENCES sources(id), source_record_key TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'generated'
        );
        CREATE TABLE IF NOT EXISTS collocation_examples (
            collocation_id INTEGER NOT NULL REFERENCES collocations(id) ON DELETE CASCADE,
            example_id INTEGER NOT NULL REFERENCES examples(id) ON DELETE CASCADE,
            position INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (collocation_id, example_id)
        ) WITHOUT ROWID;
        CREATE VIRTUAL TABLE IF NOT EXISTS collocation_search USING fts5(
            collocation_id UNINDEXED, text, translation_zh, example_text,
            tokenize='unicode61'
        );
    """)
    columns = {row[1] for row in db.execute("PRAGMA table_info(sources)")}
    if "source_key" not in columns:
        db.execute("ALTER TABLE sources ADD COLUMN source_key TEXT NOT NULL DEFAULT ''")
    if not db.execute("SELECT 1 FROM pragma_table_info('collocations') WHERE name = 'meaning_en'").fetchone():
        db.execute("ALTER TABLE collocations ADD COLUMN meaning_en TEXT NOT NULL DEFAULT ''")


def _load_collocations(db: sqlite3.Connection, source: Path) -> None:
    report = validate_collocations(source, db)
    if report.errors:
        details = "\n".join(f"第 {item.line} 行：{item.message}" for item in report.errors)
        raise ValueError(f"搭配数据校验失败：\n{details}")
    catalog = load_source_catalog()
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        DELETE FROM collocation_search;
        DELETE FROM collocation_examples;
        DELETE FROM examples;
        DELETE FROM collocation_sources;
        DELETE FROM collocation_members;
        DELETE FROM collocation_targets;
        DELETE FROM collocations;
    """)

    def upsert_source(item: dict) -> int | None:
        resolved = _resolved_source(item, catalog)
        url = str(resolved.get("url") or resolved.get("homepage") or "").strip()
        if not url:
            return None
        db.execute(
            """INSERT INTO sources
               (source_key, name, url, license, attribution, retrieved_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(url) DO UPDATE SET
                   source_key=excluded.source_key, name=excluded.name, license=excluded.license,
                   attribution=excluded.attribution, retrieved_at=excluded.retrieved_at""",
            (str(item.get("source_key", "")), str(resolved.get("name", "来源")), url,
             str(resolved.get("license", "")), str(resolved.get("attribution", "")),
             str(resolved.get("retrieved_at", ""))),
        )
        return db.execute("SELECT id FROM sources WHERE url = ?", (url,)).fetchone()[0]

    with source.open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError(f"搭配 JSONL 第 {line_number} 行不是对象。")
            text = " ".join(str(row.get("text", "")).split())
            normalized = word_key(text)
            targets = row.get("targets") or []
            if not text or not targets:
                raise ValueError(f"搭配 JSONL 第 {line_number} 行缺少 text 或 targets。")
            cursor = db.execute(
                """INSERT INTO collocations
                   (text, normalized, translation_zh, pattern_type, register,
                    frequency_band, status, note, meaning_en)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (text, normalized, str(row.get("translation_zh", "")),
                 str(row.get("pattern_type", "")), str(row.get("register", "")),
                 str(row.get("frequency_band", "")), str(row.get("status", "generated")),
                 str(row.get("note", "")), str(row.get("meaning_en", ""))),
            )
            collocation_id = cursor.lastrowid
            for target in targets:
                word = " ".join(str(target.get("lemma", "")).split())
                sense_id = str(target.get("sense_source_key", "")).strip() or None
                if not word:
                    raise ValueError(f"搭配 JSONL 第 {line_number} 行包含空目标词。")
                if sense_id and not db.execute("SELECT 1 FROM senses WHERE id = ?", (sense_id,)).fetchone():
                    raise ValueError(f"搭配 {text!r} 引用了不存在的义项 {sense_id!r}。")
                db.execute(
                    "INSERT INTO collocation_targets VALUES (?, ?, ?, ?, ?)",
                    (collocation_id, word, word_key(word), sense_id, target.get("role", "head")),
                )
            members = row.get("members") or [
                {"surface": token, "position": position}
                for position, token in enumerate(text.split(), 1)
            ]
            for position, member in enumerate(members, 1):
                surface = " ".join(str(member.get("surface") or member.get("lemma") or "").split())
                if not surface:
                    raise ValueError(f"搭配 {text!r} 包含空组成部分。")
                db.execute(
                    "INSERT INTO collocation_members VALUES (?, ?, ?, ?, ?)",
                    (collocation_id, int(member.get("position", position)), surface, word_key(surface),
                     str(member.get("role", "other"))),
                )
            for item in row.get("sources") or []:
                source_id = upsert_source(item)
                if source_id is None:
                    continue
                db.execute(
                    "INSERT INTO collocation_sources VALUES (?, ?, ?, ?, ?)",
                    (collocation_id, source_id, str(item.get("record_key", "")),
                     str(item.get("confidence", "")), str(item.get("note", ""))),
                )
            example_texts = []
            for position, example in enumerate(row.get("examples") or []):
                example_text = " ".join(str(example.get("text_en", "")).split())
                if not example_text:
                    continue
                example_source = example.get("source")
                example_source_id = upsert_source(example_source) if isinstance(example_source, dict) else None
                source_record_key = (
                    str(example_source.get("record_key", ""))
                    if isinstance(example_source, dict)
                    else str(example.get("source_record_key", ""))
                )
                example_cursor = db.execute(
                    """INSERT INTO examples
                       (text_en, translation_zh, source_id, source_record_key, status)
                       VALUES (?, ?, ?, ?, ?)""",
                    (example_text, str(example.get("translation_zh", "")),
                     example_source_id, source_record_key, str(example.get("status", "generated"))),
                )
                db.execute(
                    "INSERT INTO collocation_examples VALUES (?, ?, ?)",
                    (collocation_id, example_cursor.lastrowid, position),
                )
                example_texts.append(example_text)
            db.execute(
                "INSERT INTO collocation_search VALUES (?, ?, ?, ?)",
                (collocation_id, text, str(row.get("translation_zh", "")), " ".join(example_texts)),
            )
    db.execute("INSERT OR REPLACE INTO dictionary_metadata VALUES ('collocation_schema_version', '3')")


def install_collocations(destination: Path, source: Path = COLLOCATION_DATA) -> None:
    """Atomically refresh collocation tables in an existing local dictionary index."""
    if not destination.is_file():
        raise FileNotFoundError(destination)
    with TemporaryDirectory(dir=destination.parent) as temp:
        target = Path(temp) / destination.name
        with closing(sqlite3.connect(destination)) as existing, closing(sqlite3.connect(target)) as db:
            existing.backup(db)
            with db:
                _create_collocation_schema(db)
                _load_collocations(db, source)
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("搭配数据包含无效的数据库引用。")
        target.replace(destination)


@lru_cache(maxsize=1)
def _study_index():
    with STUDY_DATA.open(encoding="utf-8") as stream:
        entries = json.load(stream)
    preferred = {}
    additions = defaultdict(list)
    sources = defaultdict(dict)
    for word, entry in entries.items():
        sense = entry["sense"]
        preferred[word_key(word)] = sense
        for node in entry.get("relations", ()):
            additions[sense].append((node["relation"], node["word"], node["sense"], node["gloss"]))
            sources[sense][node["source"]] = None
    return preferred, additions, sources


@contextmanager
def _xml_stream(source: Path):
    if source.name.endswith(".tar.xz"):
        with tarfile.open(source, "r:xz") as archive:
            members = [member for member in archive if member.isfile() and member.name.endswith(".xml")]
            if len(members) != 1:
                raise ValueError("词网压缩包应包含一份 WN-LMF XML 文件。")
            with archive.extractfile(members[0]) as stream:
                yield stream
    else:
        opener = gzip.open if source.suffix == ".gz" else open
        with opener(source, "rb") as stream:
            yield stream


def _chinese_glosses(source: Path) -> dict[str, str]:
    words = defaultdict(list)
    glosses = {}
    with _xml_stream(source) as stream:
        for _, element in ElementTree.iterparse(stream):
            if element.tag == "LexicalEntry":
                lemma = element.find("Lemma")
                word = lemma.get("writtenForm", "").strip() if lemma is not None else ""
                if HAN.search(word):
                    for sense in element.findall("Sense"):
                        words[sense.attrib["synset"]].append(word)
                element.clear()
            elif element.tag == "Synset":
                ili = element.get("ili", "")
                if ILI.fullmatch(ili):
                    definition = next((
                        text for item in element.findall("Definition")
                        if HAN.search(text := " ".join("".join(item.itertext()).split()))
                    ), "")
                    terms = sorted(set(words.get(element.attrib["id"], ())), key=lambda term: (len(term), term))
                    if definition or terms:
                        glosses[ili] = definition or "、".join(terms[:3])
                element.clear()
    return glosses


def build_index(
    source: Path, destination: Path, *, chinese: Path | None = None,
    collocations: Path | None = None,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temp:
        target = Path(temp) / destination.name
        with closing(sqlite3.connect(target)) as db, db:
            db.executescript("""
                CREATE TABLE synsets (id TEXT PRIMARY KEY, definition TEXT NOT NULL);
                CREATE TABLE chinese_glosses (synset TEXT PRIMARY KEY, gloss TEXT NOT NULL) WITHOUT ROWID;
                CREATE TABLE senses (
                    id TEXT PRIMARY KEY, word TEXT NOT NULL, lookup TEXT NOT NULL,
                    pos TEXT NOT NULL, synset TEXT NOT NULL
                );
                CREATE TABLE links (
                    source TEXT NOT NULL, relation TEXT NOT NULL, target TEXT NOT NULL,
                    PRIMARY KEY (source, relation, target)
                ) WITHOUT ROWID;
            """)
            chinese_glosses = _chinese_glosses(chinese) if chinese is not None else {}
            with _xml_stream(source) as stream:
                for _, element in ElementTree.iterparse(stream):
                    if element.tag == "LexicalEntry":
                        lemma = element.find("Lemma")
                        word, pos = lemma.attrib["writtenForm"], lemma.attrib["partOfSpeech"]
                        for sense in element.findall("Sense"):
                            identifier = sense.attrib["id"]
                            db.execute("INSERT INTO senses VALUES (?, ?, ?, ?, ?)",
                                       (identifier, word, word_key(word), pos, sense.attrib["synset"]))
                            for link in sense.findall("SenseRelation"):
                                relation, target_id = link.attrib["relType"], link.attrib["target"]
                                if relation in {"antonym", "derivation", "similar"}:
                                    db.executemany("INSERT OR IGNORE INTO links VALUES (?, ?, ?)", (
                                        (identifier, relation, target_id), (target_id, relation, identifier),
                                    ))
                        element.clear()
                    elif element.tag == "Synset":
                        identifier = element.attrib["id"]
                        db.execute("INSERT INTO synsets VALUES (?, ?)",
                                   (identifier, (element.findtext("Definition") or "").strip()))
                        gloss = chinese_glosses.get(element.get("ili"))
                        if gloss:
                            db.execute("INSERT INTO chinese_glosses VALUES (?, ?)", (identifier, gloss))
                        for link in element.findall("SynsetRelation"):
                            if link.attrib["relType"] == "similar":
                                target_id = link.attrib["target"]
                                db.executemany("INSERT OR IGNORE INTO links VALUES (?, 'similar_synset', ?)", (
                                    (identifier, target_id), (target_id, identifier),
                                ))
                        element.clear()
            db.execute("CREATE INDEX senses_lookup ON senses(lookup)")
            db.execute("CREATE INDEX senses_synset ON senses(synset)")
            _create_collocation_schema(db)
            if collocations is not None:
                _load_collocations(db, collocations)
            if not db.execute("SELECT 1 FROM senses JOIN synsets ON synsets.id = senses.synset LIMIT 1").fetchone():
                raise ValueError("文件没有可索引的 WordNet 词条和义项。")
            if chinese is not None and not db.execute("SELECT 1 FROM chinese_glosses LIMIT 1").fetchone():
                raise ValueError("没有找到可通过 ILI 编号匹配的中文义项。")
        target.replace(destination)


class WordNetGraph:
    def __init__(self, path: Path = DATABASE):
        self.path = path

    def _connect(self):
        return closing(sqlite3.connect(f"{self.path.resolve().as_uri()}?mode=ro", uri=True))

    def senses(self, word: str) -> list[tuple[str, str, str]]:
        key = word_key(word)
        with self._connect() as db:
            senses = db.execute("""
                SELECT senses.id, senses.pos, synsets.definition
                FROM senses JOIN synsets ON synsets.id = senses.synset
                WHERE senses.lookup = ? ORDER BY senses.rowid
            """, (key,)).fetchall()
        return senses

    def search_words(self, query: str, limit: int = 50) -> list[str]:
        key = word_key(query)
        if not key or not self.path.is_file():
            return []
        with self._connect() as db:
            return [word for (word,) in db.execute(
                """SELECT MIN(word) FROM senses
                   WHERE lookup >= ? AND lookup < ?
                   GROUP BY lookup ORDER BY lookup = ? DESC, lookup LIMIT ?""",
                (key, key + "\uffff", key, limit),
            )]

    def study_sense(self, word: str) -> str | None:
        return _study_index()[0].get(word_key(word))

    def study_sources(self, sense_id: str) -> list[str]:
        return list(_study_index()[2].get(sense_id, ()))

    def collocation_headwords(self) -> set[str] | None:
        if not self.path.is_file():
            return None
        with self._connect() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'collocation_targets'"
            ).fetchone():
                return None
            return {lookup for (lookup,) in db.execute("SELECT DISTINCT lookup FROM collocation_targets")}

    def collocations(self, word: str, sense_id: str | None = None) -> list[Collocation]:
        key = word_key(word)
        with self._connect() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'collocations'"
            ).fetchone():
                return []
            has_meaning = db.execute(
                "SELECT 1 FROM pragma_table_info('collocations') WHERE name = 'meaning_en'"
            ).fetchone()
            meaning = "collocations.meaning_en" if has_meaning else "''"
            rows = db.execute(f"""
                SELECT collocations.text, collocations.translation_zh,
                       collocations.pattern_type, collocations.register,
                       collocations.frequency_band,
                       COALESCE((SELECT examples.text_en FROM collocation_examples
                           JOIN examples ON examples.id = collocation_examples.example_id
                           WHERE collocation_examples.collocation_id = collocations.id
                           ORDER BY collocation_examples.position LIMIT 1), ''),
                       COALESCE((SELECT examples.translation_zh FROM collocation_examples
                           JOIN examples ON examples.id = collocation_examples.example_id
                           WHERE collocation_examples.collocation_id = collocations.id
                           ORDER BY collocation_examples.position LIMIT 1), ''),
                       COALESCE((SELECT GROUP_CONCAT(url) FROM (
                           SELECT sources.url AS url
                           FROM collocation_sources
                           JOIN sources ON sources.id = collocation_sources.source_id
                           WHERE collocation_sources.collocation_id = collocations.id
                           UNION
                           SELECT sources.url AS url
                           FROM collocation_examples
                           JOIN examples ON examples.id = collocation_examples.example_id
                           JOIN sources ON sources.id = examples.source_id
                           WHERE collocation_examples.collocation_id = collocations.id
                       )), ''), {meaning}
                FROM collocations
                WHERE collocations.id IN (
                    SELECT collocation_id FROM collocation_targets
                    WHERE lookup = ? AND (? IS NULL OR sense_id IS NULL OR sense_id = ?)
                )
                ORDER BY collocations.status = 'generated',
                    CASE collocations.frequency_band
                    WHEN 'high' THEN 0 WHEN 'medium' THEN 1 WHEN 'low' THEN 2 ELSE 3 END,
                    collocations.text
            """, (key, sense_id, sense_id)).fetchall()
        return [
            Collocation(text, translation, pattern, register, frequency, example,
                        example_translation, tuple(filter(None, source_urls.split(","))), meaning_en)
            for text, translation, pattern, register, frequency, example,
                        example_translation, source_urls, meaning_en in rows
        ]

    def search_collocations(self, query: str, limit: int = 50) -> list[tuple[str, Collocation]]:
        key = word_key(query)
        if not key or not self.path.is_file():
            return []
        prefix = key.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with self._connect() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'collocations'"
            ).fetchone():
                return []
            has_meaning = db.execute(
                "SELECT 1 FROM pragma_table_info('collocations') WHERE name = 'meaning_en'"
            ).fetchone()
            meaning = "collocations.meaning_en" if has_meaning else "''"
            rows = db.execute(f"""
                SELECT collocations.text, collocations.translation_zh,
                       collocations.pattern_type, collocations.register,
                       collocations.frequency_band,
                       COALESCE((SELECT examples.text_en FROM collocation_examples
                           JOIN examples ON examples.id = collocation_examples.example_id
                           WHERE collocation_examples.collocation_id = collocations.id
                           ORDER BY collocation_examples.position LIMIT 1), ''),
                       COALESCE((SELECT examples.translation_zh FROM collocation_examples
                           JOIN examples ON examples.id = collocation_examples.example_id
                           WHERE collocation_examples.collocation_id = collocations.id
                           ORDER BY collocation_examples.position LIMIT 1), ''),
                       {meaning},
                       COALESCE((SELECT word FROM collocation_targets
                           WHERE collocation_id = collocations.id
                           ORDER BY role = 'head' DESC, lookup LIMIT 1), '')
                FROM collocations
                WHERE normalized LIKE ? ESCAPE '\\'
                ORDER BY normalized = ? DESC, normalized LIMIT ?
            """, (prefix, key, limit)).fetchall()
        return [
            (headword, Collocation(
                text, translation, pattern, register, frequency, example,
                example_translation, (), meaning_en,
            ))
            for text, translation, pattern, register, frequency, example,
                example_translation, meaning_en, headword in rows
        ]

    def relations(self, sense_id: str) -> dict[str, list[tuple[str, str, str]]]:
        with self._connect() as db:
            has_chinese_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chinese_glosses'"
            ).fetchone()
            # Existing English-only indexes still work without a rebuild.
            gloss = (
                "COALESCE(chinese_glosses.gloss, synsets.definition, '')"
                if has_chinese_table else "COALESCE(synsets.definition, '')"
            )
            chinese_join = "LEFT JOIN chinese_glosses ON chinese_glosses.synset = related.synset" if has_chinese_table else ""
            rows = db.execute(f"""
                WITH neighbors(relation, word, sense_id) AS (
                    SELECT 'synonym', related.word, related.id
                    FROM senses AS current JOIN senses AS related ON related.synset = current.synset
                    WHERE current.id = ? AND related.lookup <> current.lookup
                    UNION ALL
                    SELECT links.relation, related.word, related.id
                    FROM links JOIN senses AS related ON related.id = links.target
                    JOIN senses AS current ON current.id = links.source
                    WHERE current.id = ? AND related.lookup <> current.lookup
                    UNION ALL
                    SELECT 'similar', related.word, related.id
                    FROM senses AS current JOIN links ON links.source = current.synset
                    JOIN senses AS related ON related.synset = links.target
                    WHERE current.id = ? AND links.relation = 'similar_synset' AND related.lookup <> current.lookup
                ), display_links AS (
                    SELECT CASE WHEN INSTR(word, ' ') > 0 OR INSTR(word, '_') > 0
                                THEN 'phrase' ELSE relation END AS branch,
                           word, MIN(sense_id) AS target
                    FROM neighbors GROUP BY branch, word
                )
                SELECT display_links.branch, display_links.word, display_links.target, {gloss}
                FROM display_links JOIN senses AS related ON related.id = display_links.target
                LEFT JOIN synsets ON synsets.id = related.synset
                {chinese_join}
                ORDER BY display_links.branch, display_links.word
            """, (sense_id, sense_id, sense_id))
            groups = {}
            for relation, word, target, definition in rows:
                groups.setdefault(relation, []).append((word, target, definition))
        for relation, word, target, definition in _study_index()[1].get(sense_id, ()):
            key = word_key(word)
            original = groups.get(relation, ())
            groups[relation] = [node for node in original if word_key(node[0]) != key]
            groups[relation].append((word, target, definition))
        return groups


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", type=Path, help="Open English WordNet WN-LMF XML (.xml or .xml.gz)")
    parser.add_argument("--chinese", type=Path, help="Chinese Open WordNet WN-LMF XML or .tar.xz release")
    parser.add_argument("--collocations", type=Path, default=COLLOCATION_DATA, help="搭配 JSONL 数据")
    parser.add_argument("--install-collocations", action="store_true", help="仅刷新现有索引中的搭配数据")
    parser.add_argument("--validate-collocations", action="store_true", help="校验搭配 JSONL 并输出质量报告")
    args = parser.parse_args()
    if args.validate_collocations:
        db = sqlite3.connect(f"{DATABASE.resolve().as_uri()}?mode=ro", uri=True) if DATABASE.is_file() else None
        try:
            report = validate_collocations(args.collocations, db)
        finally:
            if db is not None:
                db.close()
        print(format_collocation_report(report))
        if report.errors:
            raise SystemExit(1)
    elif args.install_collocations:
        install_collocations(DATABASE, args.collocations)
    else:
        if args.source is None:
            parser.error("构建索引时需要提供 WordNet XML；也可使用 --install-collocations。")
        build_index(args.source, DATABASE, chinese=args.chinese, collocations=args.collocations)
    if not args.validate_collocations:
        print(DATABASE)
