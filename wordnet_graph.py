"""Build and query the local Open English WordNet index for the vocabulary map."""

import argparse
import gzip
import json
import re
import sqlite3
import tarfile
from collections import defaultdict
from contextlib import closing, contextmanager
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree


DATABASE = Path(__file__).resolve().parent / "downloads" / "wordnet-graph.sqlite3"
STUDY_DATA = Path(__file__).resolve().parent / "vocabulary_data" / "ielts_graph_pilot.json"
ILI = re.compile(r"i[0-9]+")
HAN = re.compile(r"[\u3400-\u9fff]")


def word_key(word: str) -> str:
    return " ".join(word.replace("_", " ").casefold().split())


@lru_cache(maxsize=1)
def _study_index():
    with STUDY_DATA.open(encoding="utf-8") as stream:
        entries = json.load(stream)
    preferred = {}
    additions = defaultdict(list)
    phrases = defaultdict(list)
    sources = defaultdict(dict)
    for word, entry in entries.items():
        sense, source = entry["sense"], entry["source"]
        preferred[word_key(word)] = sense
        sources[sense][source] = None
        for expression, gloss in entry["collocations"].items():
            key = word_key(expression)
            target = f"study:{sense}:{key.replace(' ', '-')}"
            additions[sense].append(("collocation", expression, target, gloss))
            phrases[key].append((target, "phrase", gloss))
            sources[target][source] = None
        for node in entry.get("relations", ()):
            additions[sense].append((node["relation"], node["word"], node["sense"], node["gloss"]))
            sources[sense][node["source"]] = None
    return preferred, additions, phrases, sources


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


def build_index(source: Path, destination: Path, *, chinese: Path | None = None) -> None:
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
        return senses + _study_index()[2].get(key, [])

    def study_sense(self, word: str) -> str | None:
        return _study_index()[0].get(word_key(word))

    def study_sources(self, sense_id: str) -> list[str]:
        return list(_study_index()[3].get(sense_id, ()))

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
            if relation == "collocation" and "phrase" in groups:
                groups["phrase"] = [node for node in groups["phrase"] if word_key(node[0]) != key]
                if not groups["phrase"]:
                    del groups["phrase"]
            original = groups.get(relation, ())
            groups[relation] = [node for node in original if word_key(node[0]) != key]
            groups[relation].append((word, target, definition))
        return groups


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Open English WordNet WN-LMF XML (.xml or .xml.gz)")
    parser.add_argument("--chinese", type=Path, help="Chinese Open WordNet WN-LMF XML or .tar.xz release")
    args = parser.parse_args()
    build_index(args.source, DATABASE, chinese=args.chinese)
    print(DATABASE)
